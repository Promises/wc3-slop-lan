"""Lists the wc3-slop-lan host's game in a 3.0.1.24371 client's LOOP provider via AddOrUpdateGame.

A 24371 port of harness/loop_listing.py (which was for 24342). The AddOrUpdateGame signature CHANGED
by 24371 (confirmed from disasm 2026-10-20, captures/MECHANISM.md "AddOrUpdateGame 24371 signature"):

  AddOrUpdateGame(rdi=this, rsi=nameKey(ptr 16B -> entry+0x30), rdx=gameKey(ptr 16B -> entry+0x20),
                  ecx=gameId(-> +0x40), r8d=flags(-> +0x44), r9d=product(== [this+0x28]),
                  [+0x10]=proto(== [this+0x2c]), [+0x18]=infoStruct(0x178, memcpy -> entry+0x54, needs
                  [+0x170] <= 0x1c), [+0x20]->+0x48, [+0x28]->+0x4c, [+0x30]->+0x50,
                  [+0x38]=gameName std::string(-> +0x1d0), [+0x40]=std::string(-> +0x1f8), [+0x48]->+0x220)

The address + embedded provider ride INSIDE the 0x178 infoStruct (addr at info+0x144 = entry+0x198,
embedded-provider vtable at info+0x12c = entry+0x180) rather than as separate args. For the LISTING
test (does the game show the game in GetGameList?) the shim/addr are not needed; pass shim_vtable to
also wire the join target.

Run inside lldb attached to the game:  loop_listing_301.run(debugger, gameinfo_hex[, ip, port, shim_vtable])
"""
import os
import struct
import time

import lldb

BUILD_UUID = '33F72782-9152-3526-A9BB-6A8293C0D5DC'  # 3.0.1.24371 macOS x86_64
PROVIDER_LIST = 0x102295978
LOOP_VTABLE = 0x102249910
ADD_OR_UPDATE_GAME = 0x101113b70
# For the TCP shim (install so the join's NetConnect dials the slop host). From loop_lan_mac.py.
PARSE_ADDR, TCP_CONNECT = 0x101b41490, 0x101b407d0
# The 3.0.0.24268 macOS binary the TCP shim's NetConnect bytes come from (SHIM_OFF/SHIM_LEN below):
# ".../Warcraft III.app/Contents/MacOS/Warcraft III". Not shipped (Blizzard's code): the harness
# passes it as run(shim_source=...) from [game] shim_source / $WC3_300_MACOS; run by hand, it is
# read from $WC3_300_MACOS.


def ltcp_archive(path=None):
    """The 3.0.0 binary to copy the shim from: `path`, else $WC3_300_MACOS; an error if neither."""
    path = path or os.environ.get('WC3_300_MACOS')
    if not path:
        raise RuntimeError('the TCP shim needs the Warcraft III 3.0.0.24268 macOS binary: set WC3_300_MACOS '
                           '(or [game] shim_source) to its "Warcraft III.app/Contents/MacOS/Warcraft III"')
    if not os.path.isfile(path):
        raise RuntimeError(f'no 3.0.0 binary for the TCP shim at {path}')
    return path


SHIM_OFF, SHIM_LEN, CALL_PARSE, CALL_TCP = 0x112d460, 0x50, 0x22, 0x39
SLOTS, NETCONNECT_SLOT = 0x34, 0x10
PRODUCT_OFFSET, VERSION_OFFSET = 0x28, 0x2c
INFO_SIZE, NAME_SIZE, PASSWORD_SIZE, SETTINGS_SIZE = 0x178, 0x20, 0x10, 0x140
EMBED_PROV_OFF, ADDR_OFF, GAMETYPE_OFF = 0x12c, 0x144, 0x170  # inside the infoStruct
PING = 999
# The game-start clock latch (wc3-re, live 2026-10-22). The game object is go = *(NET_GLOBAL+slide) +
# 0x1100; go+0x2a74 is its game state and go+0x4870 its game clock (ms). The step function @0x10123a063
# (r12 = go) only advances the clock in state 4 (running) or 5; state 5 takes one step and is then set
# to 6 by one of two `mov dword [r12+0x2a74], 6` (12 bytes each), and a client left in 6 never advances
# again — on one machine the second client latched there at game start (clock frozen at 25 ms, no Lua
# beat). Writing 4 there instead makes it run from t0 with the other client.
NET_GLOBAL, GAME_OBJECT = 0x102456fa8, 0x1100
GAME_STATE, GAME_CLOCK, STATE_RUNNING = 0x2a74, 0x4870, 4
STATE6_WRITES, STATE6_WRITE_LEN = (0x10123a1d7, 0x10123a3e6), 12
# State 6 is the game paused (a pause action, e.g. the first tick's below). Writing RUNNING over it
# kept game time going under a paused UI (no world input): off, so a pause shows; on only to get
# the October behaviour back
OVERRIDE_PAUSE_LATCH = False
GUARD_POLL = 2.0  # seconds between looks at a client that never hits the latch (it reached 4 itself)
# State 4 right at the start can still be followed by 5 and the latch; a client counts as running
# on its own only once its clock is this far on (the latch comes within the first steps, ~25 ms).
RUNNING_CLOCK_MS = 2000
# Action routing (wc3-re, live 2026-10-22). go+0xc8e0 is the game's provider tag, and the turn flush in
# the step function (0x101239daa) and the action-submit overflow flush (0x10123ef61) read it every
# time: LOOP or NONE -> 0x101236710, which runs the turn's own actions locally; anything else -> the
# network flush that sends them to the host as OutgoingAction. Left at LOOP, a LOOP-as-LAN client never
# sends an action, so the clients never see each other's. Stamping TCPN (what W3C's networked games
# carry) routes them to the host. The guard stamps it at the first of those reads, which only run once
# the game is on (state >= 4) - so before the first action is flushed, and never in the lobby: the tag
# also steers the lobby, and stamped there it can keep a client from finishing the lobby handshake.
PROVIDER_TAG, TAG_NETWORKED = 0xc8e0, 0x5443504e  # 'TCPN'
TAG_READS = (0x101239daa, 0x10123ef61)  # the turn flush, the submit overflow flush
# The first game tick (measured 2026-11-23): FUN_100a5d1b0 ("EnableSoundOnFirstGameTick")
# sends a pause (0x01, command 0xa0001) when the game's window is not active and the game is not
# networked (FUN_10123b480: provider tag LOOP or NONE), whatever -nowfpause says. It runs before the
# first turn flush, so a client whose window is not in front (the second, every run) paused the game
# at its start: the step function then set state 6, which the latch below wrote over, and the game
# ran with its UI paused (no world clicks, orders, hotkeys or camera). So the guard stamps TCPN in
# that tick, where the game reads the tag: FIRST_TICK arms a breakpoint on FUN_10123b480's read of
# it, at which rax is the game object as the game itself finds it.
FIRST_TICK, NETWORKED_TAG_READ = 0x100a5d1b0, 0x10123b49e
# stamp_at_load (measured 2026-11-24): the read armed at the map's load instead, its
# before-config point (STAMP_LOAD_POINT, after the lobby), so the game is networked by its own test
# (FUN_10123b480) for the whole game, as a real LAN game is from the start: the UI made in the
# load reads it too (the top bar's Chat/Log, FUN_100c1aad0; the chat or log dialog, FUN_100ac1a60).
# Its first read after that point is stamped, the first tick's arming then not needed.
STAMP_LOAD_POINT = 0x100921ca0
# The register holding go at each guarded site (the step function's r12; the submit path's r15), and
# what a real game object shows there: a known provider tag, and state 5 at a latch write
GO_REGISTER = {0x10123a1d7: 'r12', 0x10123a3e6: 'r12', 0x101239daa: 'r12', 0x10123ef61: 'r15'}
KNOWN_TAGS = (0x4c4f4f50, 0x5443504e, 0x4e4f4e45)  # 'LOOP', 'TCPN', 'NONE'
STATE_STEPPING = 5
ROUTING_GRACE = 60.0  # seconds to wait for the first flush once the clock is handled, then give up
# Who sends a pause (measured 2026-11-23). Every action a client sends goes through the
# submit at 0x10123edf0 (rdi = the action's data store; its bytes at [rdi+8], the action id first).
# The app (de)activate handler FUN_100b0ce10 sends 0x01 (pause, command 0xa0001) on deactivate and
# 0x02 (resume, 0xa0002) on activate unless CmdLineGetBool(0xe) (-nowfpause) or FUN_10123b480 holds.
# With trace_pauses the guard reports each 0x01/0x02 submitted: its backtrace, the -nowfpause
# value read live (the SCmd registry, as diagnostics/nowfpause_301.py walks it), the provider tag,
# the game state and clock.
SUBMIT = 0x10123edf0
# The object registry: the next birth tag at [BIRTH_GLOBAL]+0x70, its count at +0x2c
BIRTH_GLOBAL, NEXT_BIRTH, REGISTRY_COUNT = 0x1022c68a8, 0x70, 0x2c
PAUSE_ACTIONS = {0x01: 'pause', 0x02: 'resume'}
SCMD_REGISTRY, SCMD_HEADS, SCMD_NEXT, SCMD_ID, SCMD_VALUE, NOWFPAUSE_ID = (
    0x102336900, (0x10, 0x28), 0x08, 0x14, 0x60, 0xe)


def parse_gameinfo(packet):
    if packet[:2] != b'\xf7\x30':
        raise ValueError('not a GameInfo (F7 30)')
    body = packet[4:]
    product, version, host_counter, entry_key = struct.unpack_from('<4sIII', body, 0)
    rest = body[16:]
    name_end = rest.index(0)
    name = rest[:name_end]
    password_end = rest.index(0, name_end + 1)
    tail = rest[password_end + 1:]
    slots, flags, _one, open_slots, _uptime, port = struct.unpack_from('<IIIIIH', tail, len(tail) - 22)
    settings = tail[:len(tail) - 22]
    return {'product': product, 'version': version, 'host_counter': host_counter, 'entry_key': entry_key,
            'name': name, 'settings': settings, 'slots': slots, 'flags': flags, 'open': open_slots, 'port': port}


def info_block(game, embed_vtable=None, addr_ptr=None):
    """The 0x178 infoStruct AddOrUpdateGame memcpy's to entry+0x54. Name/settings/slots as the 24342
    layout had them (slots at +0x170 doubles as the <=0x1c game-type gate: 24 = 0x18 passes). The
    embedded-provider vtable (+0x12c) and host sockaddr pointer (+0x144) are set only for the join."""
    if len(game['name']) >= NAME_SIZE or len(game['settings']) >= SETTINGS_SIZE:
        raise ValueError('name or settings too long')
    block = bytearray(INFO_SIZE)
    block[0:len(game['name'])] = game['name']
    start = NAME_SIZE + PASSWORD_SIZE
    block[start:start + len(game['settings'])] = game['settings']
    struct.pack_into('<II', block, GAMETYPE_OFF, game['slots'], game['flags'])
    if embed_vtable is not None:
        struct.pack_into('<Q', block, EMBED_PROV_OFF, embed_vtable)
    if addr_ptr is not None:
        struct.pack_into('<Q', block, ADDR_OFF, addr_ptr)
    return bytes(block)


def std_string(at, text):
    """A libc++-style long-rep std::string whose data points to its own inline bytes at `at`+0x18
    (so it is self-contained when copied): data ptr, size, capacity|long-flag, then the bytes."""
    data = text + b'\x00'
    cap = (len(text) | (1 << 63)) if len(text) < 0x10 else (0x1f | (1 << 63))
    header = struct.pack('<QQQ', at + 0x18, len(text), cap)
    return header + data + bytes(max(0, 0x20 - len(data)))


def sockaddr_in(ip, port):
    parts = [int(x) for x in ip.split('.')]
    return struct.pack('>BBH', 16, 2, port) + bytes(parts) + bytes(8)


def find_loop(process, slide):
    """Scan read+write heap regions for an object whose first qword is the LOOP provider vtable — the
    same heap scan loop_lan_mac.find_provider uses (reliable, unlike walking PROVIDER_LIST on 24371)."""
    import struct as _struct
    want = _struct.pack('<Q', LOOP_VTABLE + slide)
    regions = process.GetMemoryRegions()
    region = lldb.SBMemoryRegionInfo()
    error = lldb.SBError()
    for i in range(regions.GetSize()):
        regions.GetMemoryRegionAtIndex(i, region)
        base, end = region.GetRegionBase(), region.GetRegionEnd()
        if not region.IsReadable() or not region.IsWritable() or end - base > 0x8000000:
            continue
        data = process.ReadMemory(base, end - base, error)
        if not error.Success() or not data:
            continue
        j = data.find(want)
        if j >= 0:
            return base + j
    raise RuntimeError('no LOOP provider (send InitializeLocalNetProvider first)')


def _shim_for(slide, site, source=None):
    """The 3.0.0 LTCP NetConnect (80 B) relinked to 24371 parse_addr/tcp_connect, with data/len forced
    to 0 — same as loop_lan_mac._shim_for (duplicated here to avoid cross-module import under lldb)."""
    with open(ltcp_archive(source), 'rb') as f:
        f.seek(SHIM_OFF)
        shim = bytearray(f.read(SHIM_LEN))
    assert shim[CALL_PARSE] == 0xE8 and shim[CALL_TCP] == 0xE8, 'shim calls moved'
    for off, tgt in ((CALL_PARSE, PARSE_ADDR), (CALL_TCP, TCP_CONNECT)):
        shim[off + 1:off + 5] = struct.pack('<i', (tgt + slide) - (site + off + 5))
    assert bytes(shim[0x33:0x39]) == bytes.fromhex('4d89f84589f1'), 'shim data/len setup moved'
    shim[0x33:0x36] = bytes.fromhex('4531c0')  # xor r8d,r8d
    shim[0x36:0x39] = bytes.fromhex('4531c9')  # xor r9d,r9d
    return bytes(shim)


def install_shim(process, slide, provider, source=None):
    """Alloc RWX; write the TCP shim + a copy of the LOOP vtable whose +0x80 -> shim; point the
    standalone provider at the copy. Returns the vtable-copy address (also used as the entry's
    embedded-provider vtable), so whichever provider the join uses dials TCP."""
    error = lldb.SBError()
    block = process.AllocateMemory(0x400, lldb.ePermissionsReadable | lldb.ePermissionsWritable |
                                   lldb.ePermissionsExecutable, error)
    if not error.Success():
        raise RuntimeError(f'shim alloc failed: {error}')
    shim, vt_copy = block, block + 0x80
    process.WriteMemory(shim, _shim_for(slide, shim, source), error)
    orig = process.ReadMemory(LOOP_VTABLE + slide, SLOTS * 8, error)
    process.WriteMemory(vt_copy, orig, error)
    process.WriteMemory(vt_copy + NETCONNECT_SLOT * 8, struct.pack('<Q', shim), error)
    process.WriteMemory(provider, struct.pack('<Q', vt_copy), error)  # swap standalone provider vptr
    print(f'shim {shim:#x}; vtable copy {vt_copy:#x} (NetConnect slot -> shim); standalone provider swapped')
    return vt_copy


# The slot log (SLOP_SLOT_LOG=N, a diagnostic): every birth's tag and slot and every
# release's slot, logged by the game itself into a buffer, no stop each (lldb under Rosetta crashes
# after a few hundred to ~1300 stops). Two jumps patched in: BeBorn's epilogue (FUN_100325cd0, at
# SLOT_BIRTH_AT, just after its MOV [R14+0x24],ECX: R14 the object, +0x24 its birth tag, +0x20 its
# slot) to a stub that logs and runs the epilogue itself; BeDead's entry (FUN_100325d80, RDI the
# object) to one that logs [RDI+0x20], runs the six instructions it replaced and jumps back to its
# JE. Entries 16 bytes from buffer+16: kind (1 birth, 2 release), tag, slot; the count at buffer+0
# (LOCK XADD). Dumped, and the code put back, once the next birth tag reaches N (looked at every
# SLOT_POLL s) or at detach; to SLOP_WATCH_DIR/slots-<pid>.txt as "B tag slot" and "D slot".
SLOT_BIRTH_AT, SLOT_RELEASE_AT, SLOT_RELEASE_BACK = 0x100325d6c, 0x100325d80, 0x100325d8f
SLOT_BIRTH_ORIGINAL = bytes.fromhex('4883c4085b415e415f5dc3')  # add rsp,8; pop rbx/r14/r15/rbp; ret
SLOT_RELEASE_ORIGINAL = bytes.fromhex('554889e553504889fb8b772083feff')  # to the CMP before the JE
SLOT_CAP = 400000
SLOT_POLL = 5.0
# SLOP_SLOT_STACK=1: each birth also with 8 return addresses, walked in the stub along the frame
# pointers (BeBorn's own return at [RSP+0x28] at the site, its saved RBP at [RSP+0x20]; each next
# one [RBP+8], [RBP]), a frame pointer taken only within 1 MB above RSP, the walk stopped otherwise.
# Entries 80 bytes (kind, tag, slot, pad, 8 addresses). The stubs' bytes are clang's assembly of the
# intended code (2026-11-24): the header's imm64 at STACK_HDR_AT, the cap's
# imm32 at STACK_CAP_AT, and the release stub's last 8 bytes the address it jumps back to.
SLOT_STACK_CAP, SLOT_STACK_ENTRY = 200000, 80
SLOT_STACK_BIRTH = bytes.fromhex(
    '505152565748b88877665544332211b901000000f00fc10881f9f0ffff7f0f83ee000000486bc9504801c148'
    '83c110c70101000000418b5624895104418b562089510848ba00ffeeddccbbaa99488b124885d274098b9270'
    '59000089510c488b54245048895110488b7424484889e7488d8424000010004839fe0f82920000004839c60f'
    '8389000000488b560848895118488b364839fe72794839c67374488b560848895120488b364839fe72644839'
    'c6735f488b560848895128488b364839fe724f4839c6734a488b560848895130488b364839fe723a4839c673'
    '35488b560848895138488b364839fe72254839c67320488b560848895140488b364839fe72104839c6730b48'
    '8b560848895148488b365f5e5a59584883c4085b415e415f5dc3')
SLOT_STACK_RELEASE = bytes.fromhex(
    '50515248b88877665544332211b901000000f00fc10881f9f0ffff7f7339486bc9504801c14883c110c70102'
    '000000c74104000000008b572089510848ba00ffeeddccbbaa99488b124885d274098b927059000089510c5a'
    '5958554889e553504889fb8b772083feffff25000000008f5d320001000000')
STACK_HDR_AT = {'birth': 7, 'release': 5}
STACK_CAP_AT = {'birth': 26, 'release': 24}
# (and the game time, ms, in each entry's spare 4 bytes: the game object's clock, [NET_GLOBAL] +
# GAME_OBJECT + GAME_CLOCK, 0 while there is none; NET_GLOBAL's slid address at STACK_NET_AT)
STACK_NET_AT = {'birth': 69, 'release': 62}


def _abs_jump(target):
    """JMP [RIP+0] and the 8-byte target: 14 bytes, any distance."""
    return bytes.fromhex('ff2500000000') + struct.pack('<Q', target)


def _slot_stub(header, kind, read_slot):
    """PUSH RAX/RCX/RDX; the entry's index by LOCK XADD on the count; kind, tag and slot written
    unless the buffer is full; POP. `read_slot` writes +4 (tag) and +8 (slot) from the object."""
    body = (bytes.fromhex('48c1e104' '4801c1' '4883c110')  # rcx = header + 16 + index * 16
            + bytes.fromhex('c701') + struct.pack('<I', kind) + read_slot)
    return (bytes.fromhex('505152' '48b8') + struct.pack('<Q', header)
            + bytes.fromhex('b901000000' 'f00fc108' '81f9') + struct.pack('<I', SLOT_CAP)
            + bytes([0x73, len(body)]) + body + bytes.fromhex('5a5958'))


class SlotLog:
    def __init__(self, process, slide, limit, folder):
        self.process, self.slide, self.limit = process, slide, limit
        self.path = os.path.join(folder, f'slots-{process.GetProcessID()}.txt')
        self.active = False
        self.stack = os.environ.get('SLOP_SLOT_STACK') == '1'
        self.entry, self.cap = (SLOT_STACK_ENTRY, SLOT_STACK_CAP) if self.stack else (16, SLOT_CAP)
        # (SLOP_SLOT_CAP=N: N entries instead, for a log to reach further into a busy game; the
        # buffer is N times the entry's size)
        if os.environ.get('SLOP_SLOT_CAP'):
            self.cap = int(os.environ['SLOP_SLOT_CAP'])
        self.frames = (self.entry - 16) // 8
        error = lldb.SBError()
        perms = lldb.ePermissionsReadable | lldb.ePermissionsWritable
        self.header = process.AllocateMemory(16 + self.entry * self.cap, perms, error)
        if not error.Success():
            print(f'SLOT LOG: no buffer ({error})', flush=True)
            return
        process.WriteMemory(self.header, bytes(16), error)
        self.code = process.AllocateMemory(4096, perms | lldb.ePermissionsExecutable, error)
        if not error.Success():
            print(f'SLOT LOG: no code memory ({error})', flush=True)
            return
        if self.stack:
            def patched(blob, kind):
                out = bytearray(blob)
                out[STACK_HDR_AT[kind]:STACK_HDR_AT[kind] + 8] = struct.pack('<Q', self.header)
                out[STACK_CAP_AT[kind]:STACK_CAP_AT[kind] + 4] = struct.pack('<I', self.cap)
                out[STACK_NET_AT[kind]:STACK_NET_AT[kind] + 8] = struct.pack('<Q', NET_GLOBAL + slide)
                return out
            birth = bytes(patched(SLOT_STACK_BIRTH, 'birth'))
            release = patched(SLOT_STACK_RELEASE, 'release')
            release[-8:] = struct.pack('<Q', SLOT_RELEASE_BACK + slide)
            release = bytes(release)
        else:
            birth = _slot_stub(self.header, 1, bytes.fromhex('418b5624' '895104' '418b5620' '895108'))
            birth += SLOT_BIRTH_ORIGINAL
            release = _slot_stub(self.header, 2, bytes.fromhex('c7410400000000' '8b5720' '895108'))
            release += SLOT_RELEASE_ORIGINAL + _abs_jump(SLOT_RELEASE_BACK + slide)
        self.birth_stub, self.release_stub = self.code, self.code + 2048
        process.WriteMemory(self.birth_stub, birth, error)
        process.WriteMemory(self.release_stub, release, error)
        # (the bytes there checked first: a build whose code differs is left alone)
        at_birth = process.ReadMemory(SLOT_BIRTH_AT + slide, len(SLOT_BIRTH_ORIGINAL), error)
        at_release = process.ReadMemory(SLOT_RELEASE_AT + slide, len(SLOT_RELEASE_ORIGINAL), error)
        if at_birth != SLOT_BIRTH_ORIGINAL or at_release != SLOT_RELEASE_ORIGINAL:
            print('SLOT LOG: the code at the sites is not the expected; nothing patched', flush=True)
            return
        # (the 14 bytes each jump covers, to put back as they were)
        self.saved = {at: process.ReadMemory(at + slide, 14, error)
                      for at in (SLOT_BIRTH_AT, SLOT_RELEASE_AT)}
        process.WriteMemory(SLOT_BIRTH_AT + slide, _abs_jump(self.birth_stub), error)
        ok1 = error.Success()
        process.WriteMemory(SLOT_RELEASE_AT + slide, _abs_jump(self.release_stub), error)
        self.active = ok1 and error.Success()
        self.next_look = time.time() + SLOT_POLL
        print(f'SLOT LOG: patched ({"ok" if self.active else error}), buffer {self.header:#x}, to tag '
              f'{limit}{", with stacks" if self.stack else ""}', flush=True)

    def tag(self):
        error = lldb.SBError()
        base = self.process.ReadPointerFromMemory(BIRTH_GLOBAL + self.slide, error)
        if not error.Success() or not base:
            return 0
        return self.process.ReadUnsignedFromMemory(base + NEXT_BIRTH, 4, error)

    def check(self):
        """On a stop: dumped once the tag reaches the limit."""
        if self.active and self.tag() >= self.limit:
            self.finish()

    def finish(self):
        """The code put back, the buffer dumped (process stopped)."""
        if not self.active:
            return
        self.active = False
        error = lldb.SBError()
        # (the jump at the release site goes first: a thread mid-stub still finds the stub)
        for at in (SLOT_RELEASE_AT, SLOT_BIRTH_AT):
            self.process.WriteMemory(at + self.slide, self.saved[at], error)
        count = self.process.ReadUnsignedFromMemory(self.header, 4, error)
        n = min(count, self.cap)
        data = self.process.ReadMemory(self.header + 16, self.entry * n, error) if n else b''
        image = (0x100000000 + self.slide, 0x103000000 + self.slide)  # (the binary's span, unslid below)
        with open(self.path, 'w') as f:
            f.write(f'# {count} entries{" (buffer full)" if count > self.cap else ""}, to tag {self.tag()}'
                    f'{f"; B lines: tag slot t=game ms and {self.frames} return addresses (unslid); D lines: slot t=game ms" if self.stack else ""}\n')
            for i in range(n):
                kind, tag, slot, clock = struct.unpack_from('<IIII', data, self.entry * i)
                if kind == 1 and self.stack:
                    frames = struct.unpack_from(f'<{self.frames}Q', data, self.entry * i + 16)
                    shown = [f'{a - self.slide:#x}' if image[0] <= a < image[1] else f'{a:#x}'
                             for a in frames if a]
                    f.write(f'B {tag} {slot} t={clock} {" ".join(shown)}\n')
                elif kind == 1:
                    f.write(f'B {tag} {slot}\n')
                elif kind == 2 and slot != 0xffffffff:
                    f.write(f'D {slot}{f" t={clock}" if self.stack else ""}\n')
        print(f'SLOT LOG: {count} entries to {self.path} ({"ok" if error.Success() else error})', flush=True)



class StartGuard:
    """Holds a client through game start with software breakpoints (no code patch, and reliable under
    Rosetta, where hardware watchpoints are not):
      - the first game tick: it stamps TCPN where the tick reads the provider tag, so the tick does
        not pause the game (FIRST_TICK);
      - the clock latch: a state-6 write (the game paused) is reported, and written over with
        STATE_RUNNING only with OVERRIDE_PAUSE_LATCH; a client that reaches STATE_RUNNING by itself
        is seen by a periodic look;
      - with force_networked, action routing: at the first in-game read of the provider tag it stamps
        TCPN, so every turn flushes the client's own actions to the host.
    Done once the clock is handled and, with force_networked, the tag was stamped (or no flush came
    within ROUTING_GRACE)."""

    def __init__(self, target, process, slide, force_networked=False, trace_pauses=False,
                 stamp_at_load=False):
        self.process, self.slide, self.target = process, slide, target
        self.force_networked = force_networked
        self.submit_breakpoint = None
        # A stop is told apart by the breakpoint id it reports, and its PC is not trusted: under Rosetta
        # a breakpoint hit within moments of the last stop can come back with that stop's frame, so the
        # latch's skip goes to the known address after the write. The game object is checked before
        # anything is written to it (_game_at).
        self.sites = {}  # breakpoint id -> unslid address
        self.breakpoints, self.latch_breakpoints, self.tag_breakpoints = [], [], []
        for address in STATE6_WRITES + (TAG_READS if force_networked else ()):
            bp = target.BreakpointCreateByAddress(address + slide)
            self.sites[bp.GetID()] = address
            self.breakpoints.append(bp)
            (self.tag_breakpoints if address in TAG_READS else self.latch_breakpoints).append(bp)
        self.first_tick_breakpoint = self.networked_read_breakpoint = None
        if force_networked:
            self.first_tick_breakpoint = target.BreakpointCreateByAddress(FIRST_TICK + slide)
            self.networked_read_breakpoint = target.BreakpointCreateByAddress(NETWORKED_TAG_READ + slide)
            self.networked_read_breakpoint.SetEnabled(False)
            for bp, address in ((self.first_tick_breakpoint, FIRST_TICK),
                                (self.networked_read_breakpoint, NETWORKED_TAG_READ)):
                self.sites[bp.GetID()] = address
                self.breakpoints.append(bp)
        self.stamp_pending = bool(force_networked and stamp_at_load)
        self.stamp_breakpoint = None
        if self.stamp_pending:
            self.stamp_breakpoint = target.BreakpointCreateByAddress(STAMP_LOAD_POINT + slide)
            self.sites[self.stamp_breakpoint.GetID()] = ('stamp', STAMP_LOAD_POINT)
            self.breakpoints.append(self.stamp_breakpoint)
        if trace_pauses:
            self.submit_breakpoint = target.BreakpointCreateByAddress(SUBMIT + slide)
            self.sites[self.submit_breakpoint.GetID()] = SUBMIT
            self.breakpoints.append(self.submit_breakpoint)
        self.slot_log = None
        if os.environ.get('SLOP_SLOT_LOG'):
            self.slot_log = SlotLog(process, slide, int(os.environ['SLOP_SLOT_LOG']),
                                    os.environ.get('SLOP_WATCH_DIR') or '/tmp')
        self.frame_log = None
        if os.environ.get('SLOP_FRAME_LOG') == '1':
            self.frame_log = FrameLog(process, slide, os.environ.get('SLOP_WATCH_DIR') or '/tmp')
        self.hits = 0
        self.clock_done = False
        self.routed = False
        self.clock_done_at = None
        self.next_look = time.time() + GUARD_POLL

    @property
    def done(self):
        if self.slot_log is not None and self.slot_log.active:
            return False
        # (the frame log: held attached till the harness's teardown, dumped at the disarm then)
        if self.frame_log is not None and self.frame_log.active:
            return False
        if not self.clock_done:
            return False
        if not self.force_networked or self.routed:
            return True
        if time.time() - self.clock_done_at > ROUTING_GRACE:
            print('START GUARD: no action flush came; the provider tag is left as it is', flush=True)
            return True
        return False

    def _clock_handled(self):
        if not self.clock_done:
            self.clock_done, self.clock_done_at = True, time.time()

    def service(self):
        """Call often from the hold loop (async mode): handles a stop, or makes a periodic look."""
        process = self.process
        state = process.GetState()
        # (after a continue the state can still read stopped for a moment, and a breakpoint soon
        # after another (a short call between two) stops it again before the running state is
        # ever seen: a stop is taken as it reads, a one-shot site already handled (its
        # breakpoint disabled) skipped, so one read twice does nothing and none is missed)
        if state == lldb.eStateStopped:
            error = lldb.SBError()
            for thread in process:
                if thread.GetStopReason() != lldb.eStopReasonBreakpoint:
                    continue
                bp_id = thread.GetStopReasonDataAtIndex(0)
                site = self.sites.get(bp_id)
                bp = self.target.FindBreakpointByID(bp_id)
                if site is not None and site != SUBMIT and bp.IsValid() and not bp.IsEnabled():
                    continue
                if site == SUBMIT:
                    self._report_submit(thread)
                    continue
                if site == ('stamp', STAMP_LOAD_POINT):
                    self.stamp_breakpoint.SetEnabled(False)
                    self._arm_stamp()
                    continue
                if site == FIRST_TICK:
                    self.first_tick_breakpoint.SetEnabled(False)
                    if not self.routed:
                        self.networked_read_breakpoint.SetEnabled(True)
                    continue
                if site == NETWORKED_TAG_READ:
                    self._stamp_first_tick(thread)
                    continue
                if site is None or (site in STATE6_WRITES and self.hits) or (site in TAG_READS and self.routed):
                    continue
                game = self._game_at(thread, site)
                if game is None:
                    print(f'START GUARD: no game object found at {site:#x}; nothing written', flush=True)
                    continue
                if site in STATE6_WRITES:
                    for latch_bp in self.latch_breakpoints:
                        latch_bp.SetEnabled(False)  # a client latches once, at the start
                    self.hits += 1
                    self._clock_handled()
                    clock = process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
                    if OVERRIDE_PAUSE_LATCH:
                        process.WriteMemory(game + GAME_STATE, struct.pack('<I', STATE_RUNNING), error)
                        thread.GetFrameAtIndex(0).SetPC(site + self.slide + STATE6_WRITE_LEN)
                        print(f'START GUARD: state-6 latch at {site:#x} -> state {STATE_RUNNING} at clock '
                              f'{clock} ms ({"ok" if error.Success() else error})', flush=True)
                    else:
                        print(f'START GUARD: WARNING state 6 (the game paused) at {site:#x}, clock {clock} ms: '
                              f'left paused (OVERRIDE_PAUSE_LATCH off); trace_pauses names the sender',
                              flush=True)
                elif site in TAG_READS:
                    was = process.ReadMemory(game + PROVIDER_TAG, 4, error)[::-1].decode(errors='replace')
                    process.WriteMemory(game + PROVIDER_TAG, struct.pack('<I', TAG_NETWORKED), error)
                    for tag_bp in self.tag_breakpoints:
                        tag_bp.SetEnabled(False)  # one stamp is enough: the tag stays
                    self.routed = True
                    clock = process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
                    print(f'START GUARD: first action flush at {site:#x}: provider tag {was} -> TCPN at clock '
                          f'{clock} ms ({"ok" if error.Success() else error})', flush=True)
            if not self.clock_done and self._running():
                self._clock_handled()
            if self.slot_log is not None:
                self.slot_log.check()
            process.Continue()
            # (a bounded wait: a stop that comes at once is the next call's)
            deadline = time.time() + 0.5
            while process.GetState() == lldb.eStateStopped and time.time() < deadline:
                time.sleep(0.005)
        elif state == lldb.eStateRunning:
            now = time.time()
            slots = self.slot_log is not None and self.slot_log.active and now >= self.slot_log.next_look
            if slots or (not self.clock_done and now >= self.next_look):
                self.next_look = now + GUARD_POLL
                if self.slot_log is not None:
                    self.slot_log.next_look = now + SLOT_POLL
                process.Stop()  # the look itself happens on the stop, above

    def _arm_stamp(self):
        """stamp_at_load: at the map's load, the networked read armed (its first read stamped)."""
        if not self.stamp_pending or self.routed:
            return
        self.stamp_pending = False
        self.networked_read_breakpoint.SetEnabled(True)
        print('START GUARD: the load (before config): the networked read armed', flush=True)

    def _stamp_first_tick(self, thread):
        """In the first tick's networked check: TCPN into the tag of the game object it reads (rax)."""
        self.networked_read_breakpoint.SetEnabled(False)
        error = lldb.SBError()
        game = thread.GetFrameAtIndex(0).FindRegister('rax').GetValueAsUnsigned()
        tag = self.process.ReadUnsignedFromMemory(game + PROVIDER_TAG, 4, error) if game else None
        if not error.Success() or tag not in KNOWN_TAGS:
            print(f'START GUARD: first tick: no game object in rax ({game:#x}); nothing written', flush=True)
            return
        was = struct.pack('<I', tag)[::-1].decode(errors='replace')
        if tag != TAG_NETWORKED:
            self.process.WriteMemory(game + PROVIDER_TAG, struct.pack('<I', TAG_NETWORKED), error)
        for tag_bp in self.tag_breakpoints:
            tag_bp.SetEnabled(False)  # stamped: the flushes find TCPN
        self.routed = True
        clock = self.process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
        frames = [f'{thread.GetFrameAtIndex(i).GetPC() - self.slide:#x}'
                  for i in range(1, min(4, thread.GetNumFrames()))]
        print(f'START GUARD: networked read: provider tag {was} -> TCPN at clock {clock} ms '
              f'(called from {" ".join(frames)}) ({"ok" if error.Success() else error})', flush=True)

    def _nowfpause(self):
        """-nowfpause as the game reads it (CmdLineGetBool(0xe)): its SCmd registry node's value."""
        error = lldb.SBError()
        registry = SCMD_REGISTRY + self.slide
        for head in SCMD_HEADS:
            node = self.process.ReadPointerFromMemory(registry + head, error)
            seen = set()
            while node and not node & 1 and node not in seen and error.Success():
                seen.add(node)
                if self.process.ReadUnsignedFromMemory(node + SCMD_ID, 4, error) == NOWFPAUSE_ID:
                    return self.process.ReadUnsignedFromMemory(node + SCMD_VALUE, 4, error)
                node = self.process.ReadPointerFromMemory(node + SCMD_NEXT, error)
        return None

    def _report_submit(self, thread):
        """At the action submit: report a pause or resume, with who called it."""
        error = lldb.SBError()
        store = thread.GetFrameAtIndex(0).FindRegister('rdi').GetValueAsUnsigned()
        data = self.process.ReadPointerFromMemory(store + 8, error)
        action = self.process.ReadUnsignedFromMemory(data, 1, error) if error.Success() else None
        if action not in PAUSE_ACTIONS:
            return
        game = self._game()
        tag = state = clock = None
        if game:
            tag = self.process.ReadMemory(game + PROVIDER_TAG, 4, error)[::-1].decode(errors='replace')
            state = self.process.ReadUnsignedFromMemory(game + GAME_STATE, 4, error)
            clock = self.process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
        frames = []
        for frame in list(thread)[:12]:
            pc = frame.GetPC()
            frames.append(f'{pc - self.slide:#x}' if pc >= self.slide else f'{pc:#x}')
        print(f'START GUARD: {PAUSE_ACTIONS[action]} (0x{action:02x}) submitted: nowfpause='
              f'{self._nowfpause()} tag={tag} state={state} clock={clock} ms; backtrace (unslid) '
              f'{" < ".join(frames)}', flush=True)

    def _game_at(self, thread, site):
        """The game object at a guarded site: the register the code itself uses for it (right even in a
        stale frame, as every guarded site but one holds it in r12), else the global's - each taken only
        if it looks like the game object, since right at the start the global can point elsewhere."""
        error = lldb.SBError()
        register = thread.GetFrameAtIndex(0).FindRegister(GO_REGISTER[site]).GetValueAsUnsigned()
        for game in (register, self._game()):
            if not game:
                continue
            tag = self.process.ReadUnsignedFromMemory(game + PROVIDER_TAG, 4, error)
            if not error.Success() or tag not in KNOWN_TAGS:
                continue
            if site in STATE6_WRITES:
                state = self.process.ReadUnsignedFromMemory(game + GAME_STATE, 4, error)
                if not error.Success() or state != STATE_STEPPING:
                    continue
            return game
        return None

    def _game(self):
        """The game object, read from memory (go = *NET_GLOBAL + GAME_OBJECT), or None."""
        error = lldb.SBError()
        base = self.process.ReadPointerFromMemory(NET_GLOBAL + self.slide, error)
        return base + GAME_OBJECT if error.Success() and base else None

    def _running(self):
        error = lldb.SBError()
        game = self._game()
        if game is None:
            return False
        tag = self.process.ReadUnsignedFromMemory(game + PROVIDER_TAG, 4, error)
        state = self.process.ReadUnsignedFromMemory(game + GAME_STATE, 4, error)
        clock = self.process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
        if error.Success() and tag in KNOWN_TAGS and state == STATE_RUNNING and clock >= RUNNING_CLOCK_MS:
            print(f'START GUARD: running on its own (state {state}, clock {clock} ms)', flush=True)
            return True
        return False

    def disarm(self):
        for bp in self.breakpoints:
            self.target.BreakpointDelete(bp.GetID())
        if self.slot_log is not None:
            self.slot_log.finish()  # (what it has, should the limit not have come)
        if self.frame_log is not None:
            self.frame_log.finish()


def run(debugger, gameinfo_hex, ip='127.0.0.1', port=None, shim_vtable=None, join=False,
        hold_signal=None, hold_timeout=120, ready_signal=None, start_guard=False,
        force_networked=False, trace_pauses=False, stamp_at_load=False, shim_source=None):
    """Inject the TCP shim and list the host, then (when hold_signal is given) KEEP lldb attached:
    continue the process asynchronously and wait for the harness to touch `hold_signal` before
    detaching. This is what fixes the ~6 s LeaveLost — detaching releases the Battle.net auto-sign-in
    (FACT #11124), so lldb must stay attached from before the sign-in would fire until the client is
    seated. hold_signal implies join=True (the swapped NetConnect is needed for the real connect).
    ready_signal, if given, is touched once the inject is done and the process is continued, so the
    harness knows it may send JoinGame (a file handshake, robust against lldb's stdout buffering).
    start_guard keeps the attach through game start with a StartGuard (the game-start clock latch) and
    then detaches by itself once the client runs; hold_signal still cuts the hold short (teardown).
    force_networked (with start_guard) also makes the guard route the client's actions to the host
    (provider tag TCPN, stamped at the first in-game action flush)."""
    import os
    if hold_signal:
        join = True
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    module = target.GetModuleAtIndex(0)
    if module.GetUUIDString().upper() != BUILD_UUID:
        raise RuntimeError(f'game build {module.GetUUIDString()} is not 3.0.1.24371')
    slide = module.FindSection('__TEXT').GetLoadAddress(target) - 0x100000000
    game = parse_gameinfo(bytes.fromhex(gameinfo_hex))
    port = port or game['port']
    # The LOOP provider is created by the webui InitializeLocalNetProvider, which runs in the game.
    # lldb's attach FREEZES the game, so the provider may not exist yet at attach time — and the heap
    # scan is slow (~40 s), so a futile first scan then a second one doubles the cost. Instead let the
    # game run a beat FIRST (it sits at LOGIN_DOORS with 0 accounts) so the provider gets created, then
    # scan once. Async is used only for these run-the-game spurts; the inject + AddOrUpdateGame below
    # run with the process stopped in SYNC mode, as the proven path did.
    provider = None
    for attempt in range(6):
        debugger.SetAsync(True)
        process.Continue()
        time.sleep(2.0 if attempt == 0 else 1.0)
        process.Stop()
        time.sleep(0.2)
        debugger.SetAsync(False)
        try:
            provider = find_loop(process, slide)
            break
        except RuntimeError:
            continue
    if provider is None:
        raise RuntimeError('no LOOP provider after letting the game run '
                           '(was InitializeLocalNetProvider sent to this client?)')
    error = lldb.SBError()
    product = process.ReadUnsignedFromMemory(provider + PRODUCT_OFFSET, 4, error)
    version = process.ReadUnsignedFromMemory(provider + VERSION_OFFSET, 4, error)
    cnt0 = process.ReadUnsignedFromMemory(provider + 0x480, 4, error)
    cap0 = process.ReadUnsignedFromMemory(provider + 0x484, 4, error)
    print('provider %#x product %#x version %d  count=%d cap=%d (pre-call)' %
          (provider, product, version, cnt0, cap0))
    if join:
        install_shim(process, slide, provider, shim_source)  # swap the standalone LOOP NetConnect -> TCP shim

    buf = process.AllocateMemory(0x600, lldb.ePermissionsReadable | lldb.ePermissionsWritable, error)
    if not error.Success():
        raise RuntimeError(f'alloc failed: {error}')
    # W3C ground-truth (capture 2026-10-20): the host address rides in the name/game keys
    # (rsi=rdx = &sockaddr_in); the infoStruct leaves +0x12c/+0x144 = 0; nameStr/str2 are EMPTY (the
    # game name lives in info+0x00). gameId=1, flags=0, a1=1, a2=open, a3=0, ping=999.
    key_sa, name_str, str2 = buf + 0x180, buf + 0x200, buf + 0x240
    info = info_block(game)
    blob = bytearray(0x600)
    blob[0:INFO_SIZE] = info
    sa = sockaddr_in(ip, port); blob[0x180:0x180 + len(sa)] = sa      # key sockaddr (nameKey=gameKey)
    ns = std_string(name_str, b''); blob[0x200:0x200 + len(ns)] = ns  # empty
    es = std_string(str2, b''); blob[0x240:0x240 + len(es)] = es      # empty
    process.WriteMemory(buf, bytes(blob), error)

    sig = ('unsigned (*)(void*,void*,void*,unsigned,unsigned,unsigned,unsigned,void*,'
           'unsigned,unsigned,unsigned,void*,void*,unsigned)')
    call = (f'(({sig}){ADD_OR_UPDATE_GAME + slide:#x})'
            f'((void*){provider:#x}, (void*){key_sa:#x}, (void*){key_sa:#x}, 1u, '
            f'0u, {product}u, {version}u, (void*){buf:#x}, 1u, {game["open"]}u, 0u, '
            f'(void*){name_str:#x}, (void*){str2:#x}, 999u)')
    options = lldb.SBExpressionOptions()
    options.SetTryAllThreads(True)
    options.SetTimeoutInMicroSeconds(10_000_000)
    options.SetIgnoreBreakpoints(True)
    value = target.GetProcess().GetSelectedThread().GetFrameAtIndex(0).EvaluateExpression(call, options)
    if not value.GetError().Success():
        raise RuntimeError(f'AddOrUpdateGame failed: {value.GetError()}')
    ret = value.GetValueAsUnsigned()
    head = process.ReadPointerFromMemory(provider + 0x478, error)
    cnt = process.ReadUnsignedFromMemory(provider + 0x480, 4, error)
    cap = process.ReadUnsignedFromMemory(provider + 0x484, 4, error)
    print(f'AddOrUpdateGame returned {ret}; after: [prov+0x478]={head:#x} '
          f'count[+0x480]={cnt} cap[+0x484]={cap}')
    print(f'listed {game["name"].decode(errors="replace")!r} on {ip}:{port}')
    process.DeallocateMemory(buf)

    if hold_signal:
        # Stay attached and let the game run so the harness's JoinGame{gameId:1} drives the join
        # through the swapped NetConnect, while lldb's attachment holds the sign-in. Detach once the
        # harness touches hold_signal (the client is seated, or teardown), the start guard is done
        # (the client runs after game start), or the hold times out.
        if os.path.exists(hold_signal):
            os.remove(hold_signal)
        guard = (StartGuard(target, process, slide, force_networked, trace_pauses, stamp_at_load)
                 if start_guard else None)
        debugger.SetAsync(True)
        process.Continue()
        if ready_signal:
            with open(ready_signal, 'w') as f:
                f.write('ready')
        print('HELD: injected and listed; process continued, lldb holding the sign-in'
              + (' and guarding the game-start clock latch' if guard else ''), flush=True)
        end = time.time() + hold_timeout
        while time.time() < end and not os.path.exists(hold_signal) and not (guard and guard.done):
            if process.GetState() in (lldb.eStateExited, lldb.eStateCrashed, lldb.eStateDetached):
                return
            if guard:
                guard.service()
                time.sleep(0.02)
            else:
                time.sleep(0.5)
        if guard:
            # Remove the breakpoints with the process stopped; detaching resumes it.
            if process.GetState() == lldb.eStateRunning:
                process.Stop()
                while process.GetState() == lldb.eStateRunning:
                    time.sleep(0.005)
            guard.disarm()
        process.Detach()
        if os.path.exists(hold_signal):
            reason = ''
        elif guard and guard.done:
            reason = ' (the client runs; start guard done)'
        else:
            reason = ' (hold timed out)'
        print('DETACHED' + reason, flush=True)


# The frame log (SLOP_FRAME_LOG=1, a diagnostic): each frame and each action the client sends,
# logged by the game itself into a buffer (its stubs clang's assembly of the intended code). A jump at
# OnIdle's entry (FUN_101239d50: rdi the game object, esi the frame's host time in ms; it sends the
# command store, then runs the frame's 25 ms ticks and their 5 ms steps, then the async idle event
# 0x40090094) to a stub logging the frame; one at the action submit (SUBMIT) logging the action's
# first 4 bytes, the game clock and the last frame's host ms. Dumped at detach to frames-<pid>.txt as
# "F host_ms clock state" and "A bytes clock last_frame_host_ms" lines.
FRAME_AT, FRAME_LEN = 0x101239d50, 17
FRAME_ORIGINAL = bytes.fromhex('554889e54157415641554154534883ec58')
SUBMIT_LEN = 15
SUBMIT_ORIGINAL = bytes.fromhex('554889e541574156534883ec1889f3')
FRAME_CAP = 400000
FRAME_STUB = bytes.fromhex(
    '50515248b88877665544332211b901000000f00fc10881f9f0ffff7f7327897008486bc910488d4c0810c70101000000'
    '8971048b97704800008951088b97742a000089510c5a5958554889e54157415641554154534883ec58ff250000000008'
    '07060504030201'
)
FRAME_AT_OFFSETS = {'hdr': 5, 'cap': 24, 'back': 95}
SUBMIT_STUB = bytes.fromhex(
    '50515248b88877665544332211b901000000f00fc10881f9f0ffff7f733e486bc910488d4c0810c70102000000488b57'
    '084885d274028b128951048b500889510c48ba00ffeeddccbbaa99488b124885d274068b92705900008951085a595855'
    '4889e541574156534883ec1889f3ff25000000000807060504030201'
)
SUBMIT_AT_OFFSETS = {'hdr': 5, 'cap': 24, 'net': 67, 'back': 116}


class FrameLog:
    def __init__(self, process, slide, folder):
        self.process, self.slide = process, slide
        self.path = os.path.join(folder, f'frames-{process.GetProcessID()}.txt')
        self.active = False
        error = lldb.SBError()
        perms = lldb.ePermissionsReadable | lldb.ePermissionsWritable
        self.header = process.AllocateMemory(16 + 16 * FRAME_CAP, perms, error)
        code = process.AllocateMemory(4096, perms | lldb.ePermissionsExecutable, error)
        if not error.Success():
            print(f'FRAME LOG: no memory ({error})', flush=True)
            return
        process.WriteMemory(self.header, bytes(16), error)

        def patched(blob, at, back, net=False):
            out = bytearray(blob)
            out[at['hdr']:at['hdr'] + 8] = struct.pack('<Q', self.header)
            out[at['cap']:at['cap'] + 4] = struct.pack('<I', FRAME_CAP)
            if net:
                out[at['net']:at['net'] + 8] = struct.pack('<Q', NET_GLOBAL + slide)
            out[at['back']:at['back'] + 8] = struct.pack('<Q', back)
            return bytes(out)
        frame = patched(FRAME_STUB, FRAME_AT_OFFSETS, FRAME_AT + FRAME_LEN + slide)
        submit = patched(SUBMIT_STUB, SUBMIT_AT_OFFSETS, SUBMIT + SUBMIT_LEN + slide, net=True)
        process.WriteMemory(code, frame, error)
        process.WriteMemory(code + 2048, submit, error)
        # (the bytes there checked first: a build whose code differs is left alone)
        if (process.ReadMemory(FRAME_AT + slide, FRAME_LEN, error) != FRAME_ORIGINAL
                or process.ReadMemory(SUBMIT + slide, SUBMIT_LEN, error) != SUBMIT_ORIGINAL):
            print('FRAME LOG: the code at the sites is not the expected; nothing patched', flush=True)
            return
        self.saved = {at: process.ReadMemory(at + slide, 14, error) for at in (FRAME_AT, SUBMIT)}
        process.WriteMemory(FRAME_AT + slide, _abs_jump(code), error)
        ok = error.Success()
        process.WriteMemory(SUBMIT + slide, _abs_jump(code + 2048), error)
        self.active = ok and error.Success()
        print(f'FRAME LOG: patched ({"ok" if self.active else error}), buffer {self.header:#x}', flush=True)

    def finish(self):
        """The code put back, the buffer dumped (process stopped)."""
        if not self.active:
            return
        self.active = False
        error = lldb.SBError()
        for at in (SUBMIT, FRAME_AT):
            self.process.WriteMemory(at + self.slide, self.saved[at], error)
        count = self.process.ReadUnsignedFromMemory(self.header, 4, error)
        n = min(count, FRAME_CAP)
        data = self.process.ReadMemory(self.header + 16, 16 * n, error) if n else b''
        with open(self.path, 'w') as f:
            f.write(f'# {count} entries{" (buffer full)" if count > FRAME_CAP else ""}; F host_ms clock_ms '
                    f'state: a frame (OnIdle entry); A bytes clock_ms last_frame_host_ms: an action sent (its first 4 '
                    f'bytes)\n')
            for i in range(n):
                kind, a, b, c = struct.unpack_from('<IIII', data, 16 * i)
                if kind == 1:
                    f.write(f'F {a} {b} {c}\n')
                elif kind == 2:
                    f.write(f'A {struct.pack("<I", a).hex()} {b} {c}\n')
        print(f'FRAME LOG: {count} entries to {self.path}', flush=True)


def replay_hold(debugger, ready_signal, hold_signal, hold_timeout=3600):
    """A client held for a replay's playback (slop's replay mode): attached at the login screen, as
    Method A holds a client there, with no shim and no join. The slot log (SLOP_SLOT_LOG) is patched
    in when asked. The process is continued, `ready_signal` written, and the attach held until
    `hold_signal` appears, the timeout passes or the client is gone; the log is then dumped and the
    code put back."""
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    module = target.GetModuleAtIndex(0)
    slide = module.FindSection('__TEXT').GetLoadAddress(target) - 0x100000000
    print(f'REPLAY HOLD: attached, slide {slide:#x}', flush=True)
    slots = None
    if os.environ.get('SLOP_SLOT_LOG'):
        slots = SlotLog(process, slide, int(os.environ['SLOP_SLOT_LOG']),
                        os.environ.get('SLOP_WATCH_DIR') or '/tmp')
    # (SLOP_SLOT_POLL=0: no look while the game runs, the log dumped once at detach: each look is a
    # stop, and lldb's event handler has crashed on one of them)
    looks = float(os.environ.get('SLOP_SLOT_POLL', SLOT_POLL))
    debugger.SetAsync(True)
    process.Continue()
    with open(ready_signal, 'w') as f:
        f.write('ready')
    print('REPLAY HOLD: continued; holding', flush=True)
    end = time.time() + hold_timeout
    while time.time() < end and not os.path.exists(hold_signal):
        if process.GetState() in (lldb.eStateExited, lldb.eStateCrashed, lldb.eStateDetached):
            print(f'REPLAY HOLD: the client is gone ({process.GetState()})', flush=True)
            return
        if slots is not None and slots.active and looks > 0 and time.time() >= slots.next_look:
            slots.next_look = time.time() + looks
            if _stopped(process):
                slots.check()
                process.Continue()
        time.sleep(0.2)
    if slots is not None and slots.active and _stopped(process):
        slots.finish()
    process.Detach()
    print('REPLAY HOLD: detached', flush=True)


def _stopped(process, timeout=5.0):
    """Stops the running process and waits until it reads stopped."""
    if process.GetState() != lldb.eStateStopped:
        process.Stop()
    end = time.time() + timeout
    while process.GetState() != lldb.eStateStopped and time.time() < end:
        time.sleep(0.01)
    return process.GetState() == lldb.eStateStopped
