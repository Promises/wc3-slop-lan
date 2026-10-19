"""
Lists the wc3-slop-lan host's game in a Warcraft III 3.0.1 client's LOOP provider, the way
W3Champions does it since 3.0.1 removed LAN play (worked out 2026-10-09 from W3Champions' own
log and a memory snapshot of a game it had prepared; see docs/protocol.md).

3.0.1 has two network providers left: Battle.net and LOOP, a network inside one game process. The
provider base class still has the handler the old LAN provider fed every GameInfo it received
(AddOrUpdateGame); nothing calls it for LAN any more. This calls it once, through lldb, with the
host's own GameInfo: the game then lists the host's game like any LAN game.

Run inside lldb, attached to the game:  loop_listing.run(debugger, gameinfo_hex)
"""
import struct
import time

import lldb

# Warcraft III 3.0.1.24342 (macOS, x86_64), unslid
BUILD_UUID = '5A1C3B4C-F16B-3F0F-BF8D-04597378941E'
# The provider list's head: its links sit 8 bytes into each provider object
PROVIDER_LIST = 0x102291a80
# NetProviderLOOP's vtable, as an object's vptr holds it
LOOP_VTABLE = 0x102245910
# NetProvider::AddOrUpdateGame(this, from, host, hostCounter, entryKey, product, version, info,
#                              players, openSlots, created, string, string, ping)
ADD_OR_UPDATE_GAME = 0x10110f870
# Provider fields the handler checks a game against: product ('W3XP') and protocol version
PRODUCT_OFFSET, VERSION_OFFSET = 0x28, 0x2c
# The game info block it copies: name, password, encoded settings, slots, game flags
INFO_SIZE, NAME_SIZE, PASSWORD_SIZE, SETTINGS_SIZE = 0x178, 0x20, 0x10, 0x140
# Ping the game shows for a listing it was handed rather than measured (what Battle.net passes)
PING = 999
# An empty string as the game's own string type keeps it: data pointer to its inline buffer,
# size 0, capacity 15 with the inline flag
STRING_SIZE = 0x28


def parse_gameinfo(packet):
    """A W3GS GameInfo (F7 30): the fields the listing needs."""
    if packet[:2] != b'\xf7\x30':
        raise ValueError('not a GameInfo')
    body = packet[4:]
    product, version, host_counter, entry_key = struct.unpack_from('<4sIII', body, 0)
    rest = body[16:]
    name_end = rest.index(0)
    name = rest[:name_end]
    password_end = rest.index(0, name_end + 1)
    tail = rest[password_end + 1:]
    slots, flags, _one, open_slots, _uptime, port = struct.unpack_from('<IIIIIH', tail, len(tail) - 22)
    settings = tail[:len(tail) - 22].rstrip(b'\0')
    return {'product': product, 'version': version, 'host_counter': host_counter, 'entry_key': entry_key,
            'name': name, 'settings': settings, 'slots': slots, 'flags': flags, 'open': open_slots, 'port': port}


def info_block(game):
    if len(game['name']) >= NAME_SIZE or len(game['settings']) >= SETTINGS_SIZE:
        raise ValueError('name or settings too long for the game info block')
    block = bytearray(INFO_SIZE)
    block[0:len(game['name'])] = game['name']
    start = NAME_SIZE + PASSWORD_SIZE
    block[start:start + len(game['settings'])] = game['settings']
    struct.pack_into('<II', block, start + SETTINGS_SIZE, game['slots'], game['flags'])
    return bytes(block)


def sockaddr(port):
    """A macOS sockaddr_in for 127.0.0.1 as the game keeps it: length byte 0, family, port, address."""
    return struct.pack('>BBH4s8x', 0, 2, port, bytes([127, 0, 0, 1]))


def empty_string(at):
    return struct.pack('<QQQ16x', at + 0x18, 0, 0x800000000000000f)


def find_loop(process, slide):
    error = lldb.SBError()
    head = PROVIDER_LIST + slide
    link = process.ReadPointerFromMemory(head, error)
    for _ in range(16):
        if not error.Success() or link == 0 or link == head or link & 1:
            break
        provider = link - 8
        if process.ReadPointerFromMemory(provider, error) == LOOP_VTABLE + slide:
            return provider
        link = process.ReadPointerFromMemory(link, error)
    raise RuntimeError('no LOOP provider: select the local provider first (InitializeLocalNetProvider)')


def run(debugger, gameinfo_hex):
    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    module = target.GetModuleAtIndex(0)
    if module.GetUUIDString().upper() != BUILD_UUID:
        raise RuntimeError(f'game build {module.GetUUIDString()} is not 3.0.1.24342; these addresses are for that build')
    slide = module.FindSection('__TEXT').GetLoadAddress(target) - 0x100000000
    game = parse_gameinfo(bytes.fromhex(gameinfo_hex))
    provider = find_loop(process, slide)
    error = lldb.SBError()
    product = process.ReadUnsignedFromMemory(provider + PRODUCT_OFFSET, 4, error)
    version = process.ReadUnsignedFromMemory(provider + VERSION_OFFSET, 4, error)

    # Arguments, in memory of the game's own: the address, the info block, two empty strings
    buffer = process.AllocateMemory(0x400, lldb.ePermissionsReadable | lldb.ePermissionsWritable, error)
    if not error.Success():
        raise RuntimeError(f'could not allocate in the game: {error}')
    address, info, first, second = buffer, buffer + 0x20, buffer + 0x1a0, buffer + 0x1d0
    data = sockaddr(game['port']) + bytes(0x10) + info_block(game)
    data += bytes(first - buffer - len(data)) + empty_string(first)
    data += bytes(second - buffer - len(data)) + empty_string(second)
    process.WriteMemory(buffer, data, error)

    call = (f'((unsigned (*)(void *, void *, void *, unsigned, unsigned, unsigned, unsigned, void *, unsigned, '
            f'unsigned, unsigned, void *, void *, unsigned)){ADD_OR_UPDATE_GAME + slide:#x})'
            f'((void *){provider:#x}, (void *){address:#x}, (void *){address:#x}, {game["host_counter"]}u, '
            f'{game["entry_key"]}u, {product}u, {version}u, (void *){info:#x}, 1u, {game["open"]}u, '
            f'{int(time.time())}u, (void *){first:#x}, (void *){second:#x}, {PING}u)')
    options = lldb.SBExpressionOptions()
    options.SetTryAllThreads(True)
    options.SetTimeoutInMicroSeconds(10_000_000)
    options.SetIgnoreBreakpoints(True)
    value = target.EvaluateExpression(call, options)
    process.DeallocateMemory(buffer)
    if not value.GetError().Success():
        raise RuntimeError(f'AddOrUpdateGame failed: {value.GetError()}')
    print(f'listed {game["name"].decode(errors="replace")!r} on 127.0.0.1:{game["port"]} as game {value.GetValueAsUnsigned()}')
