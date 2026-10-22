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
# The 3.0.0 macOS binary the TCP shim's NetConnect bytes come from (SHIM_OFF/SHIM_LEN below). Not on
# every machine (the M1 only has its 3.0.0 archive as the game, now replaced), so it is overridable
# with WC3_300_MACOS; the default is the main Mac's archive.
LTCP_ARCHIVE = os.environ.get(
    "WC3_300_MACOS",
    "/Users/henningberge/Archives/WarcraftIII-3.0.0.24268/"
    "Warcraft III/_retail_/x86_64/Warcraft III.app/Contents/MacOS/Warcraft III")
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
# The register holding go at each guarded site (the step function's r12; the submit path's r15), and
# what a real game object shows there: a known provider tag, and state 5 at a latch write
GO_REGISTER = {0x10123a1d7: 'r12', 0x10123a3e6: 'r12', 0x101239daa: 'r12', 0x10123ef61: 'r15'}
KNOWN_TAGS = (0x4c4f4f50, 0x5443504e, 0x4e4f4e45)  # 'LOOP', 'TCPN', 'NONE'
STATE_STEPPING = 5
ROUTING_GRACE = 60.0  # seconds to wait for the first flush once the clock is handled, then give up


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


def _shim_for(slide, site):
    """The 3.0.0 LTCP NetConnect (80 B) relinked to 24371 parse_addr/tcp_connect, with data/len forced
    to 0 — same as loop_lan_mac._shim_for (duplicated here to avoid cross-module import under lldb)."""
    with open(LTCP_ARCHIVE, 'rb') as f:
        f.seek(SHIM_OFF)
        shim = bytearray(f.read(SHIM_LEN))
    assert shim[CALL_PARSE] == 0xE8 and shim[CALL_TCP] == 0xE8, 'shim calls moved'
    for off, tgt in ((CALL_PARSE, PARSE_ADDR), (CALL_TCP, TCP_CONNECT)):
        shim[off + 1:off + 5] = struct.pack('<i', (tgt + slide) - (site + off + 5))
    assert bytes(shim[0x33:0x39]) == bytes.fromhex('4d89f84589f1'), 'shim data/len setup moved'
    shim[0x33:0x36] = bytes.fromhex('4531c0')  # xor r8d,r8d
    shim[0x36:0x39] = bytes.fromhex('4531c9')  # xor r9d,r9d
    return bytes(shim)


def install_shim(process, slide, provider):
    """Alloc RWX; write the TCP shim + a copy of the LOOP vtable whose +0x80 -> shim; point the
    standalone provider at the copy. Returns the vtable-copy address (also used as the entry's
    embedded-provider vtable), so whichever provider the join uses dials TCP."""
    error = lldb.SBError()
    block = process.AllocateMemory(0x400, lldb.ePermissionsReadable | lldb.ePermissionsWritable |
                                   lldb.ePermissionsExecutable, error)
    if not error.Success():
        raise RuntimeError(f'shim alloc failed: {error}')
    shim, vt_copy = block, block + 0x80
    process.WriteMemory(shim, _shim_for(slide, shim), error)
    orig = process.ReadMemory(LOOP_VTABLE + slide, SLOTS * 8, error)
    process.WriteMemory(vt_copy, orig, error)
    process.WriteMemory(vt_copy + NETCONNECT_SLOT * 8, struct.pack('<Q', shim), error)
    process.WriteMemory(provider, struct.pack('<Q', vt_copy), error)  # swap standalone provider vptr
    print(f'shim {shim:#x}; vtable copy {vt_copy:#x} (NetConnect slot -> shim); standalone provider swapped')
    return vt_copy


class StartGuard:
    """Holds a client through game start with software breakpoints (no code patch, and reliable under
    Rosetta, where hardware watchpoints are not):
      - the clock latch: on a state-6 write it stores STATE_RUNNING instead and steps past the write;
        a client that reaches STATE_RUNNING by itself is seen by a periodic look;
      - with force_networked, action routing: at the first in-game read of the provider tag it stamps
        TCPN, so every turn flushes the client's own actions to the host.
    Done once the clock is handled and, with force_networked, the tag was stamped (or no flush came
    within ROUTING_GRACE)."""

    def __init__(self, target, process, slide, force_networked=False):
        self.process, self.slide, self.target = process, slide, target
        self.force_networked = force_networked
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
        self.hits = 0
        self.clock_done = False
        self.routed = False
        self.clock_done_at = None
        self.next_look = time.time() + GUARD_POLL

    @property
    def done(self):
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
        if state == lldb.eStateStopped:
            error = lldb.SBError()
            for thread in process:
                if thread.GetStopReason() != lldb.eStopReasonBreakpoint:
                    continue
                site = self.sites.get(thread.GetStopReasonDataAtIndex(0))
                if site is None or (site in STATE6_WRITES and self.hits) or (site in TAG_READS and self.routed):
                    continue
                game = self._game_at(thread, site)
                if game is None:
                    print(f'START GUARD: no game object found at {site:#x}; nothing written', flush=True)
                    continue
                if site in STATE6_WRITES:
                    process.WriteMemory(game + GAME_STATE, struct.pack('<I', STATE_RUNNING), error)
                    thread.GetFrameAtIndex(0).SetPC(site + self.slide + STATE6_WRITE_LEN)
                    for latch_bp in self.latch_breakpoints:
                        latch_bp.SetEnabled(False)  # a client latches once, at the start
                    self.hits += 1
                    self._clock_handled()
                    clock = process.ReadUnsignedFromMemory(game + GAME_CLOCK, 4, error)
                    print(f'START GUARD: state-6 latch at {site:#x} -> state {STATE_RUNNING} at clock {clock} ms '
                          f'({"ok" if error.Success() else error})', flush=True)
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
            process.Continue()
            while process.GetState() == lldb.eStateStopped:
                time.sleep(0.005)
        elif state == lldb.eStateRunning and not self.clock_done and time.time() >= self.next_look:
            self.next_look = time.time() + GUARD_POLL
            process.Stop()  # the look itself happens on the stop, above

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


def run(debugger, gameinfo_hex, ip='127.0.0.1', port=None, shim_vtable=None, join=False,
        hold_signal=None, hold_timeout=120, ready_signal=None, start_guard=False,
        force_networked=False):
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
        install_shim(process, slide, provider)  # swap the standalone LOOP NetConnect -> TCP shim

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
        guard = StartGuard(target, process, slide, force_networked) if start_guard else None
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
