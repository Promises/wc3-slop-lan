"""
Joining clients to the host on Warcraft III 3.0.1, which has no LAN provider: each client selects
its LOOP provider, and harness/loop_listing.py lists the host's game in it (see that file).

UNTESTED / build-specific: the LOOP listing addresses (loop_listing.py) are for 3.0.1.24342 (Oct 7,
since rolled back). They must be re-derived for the live 3.0.1.24371 before this path can run — the
session dispatch refuses a 3.0.1 build whose UUID is not one loop_listing supports. PRODUCT and
PROTOCOL_VERSION below are also to be re-checked on 24371.
"""
import socket
import subprocess
import time

LISTING = __import__('pathlib').Path(__file__).resolve().parents[1] / 'loop_listing.py'
# The build loop_listing.py's addresses belong to
BUILD_UUID = '5A1C3B4C-F16B-3F0F-BF8D-04597378941E'
# Where the host answers LAN searches (host/src/discovery.rs)
SEARCH_PORT = 16000
PRODUCT = b'PX3W'
PROTOCOL_VERSION = 10200


def is_loop_build(game):
    """Whether loop_listing.py's addresses fit this game build (currently only 3.0.1.24342). Version
    detection (Config.build_line) picks the 3.0.1 path; this narrower check says the listing
    mechanism is actually derived for the running build. Returns False for 24371 until re-derived."""
    out = subprocess.run(['dwarfdump', '--uuid', str(game)], capture_output=True, text=True).stdout
    return BUILD_UUID in out.upper()


def host_gameinfo(timeout=10):
    """The host's GameInfo, asked for as a LAN client would: a SearchGame to its search port."""
    search = b'\xf7\x2f\x10\x00' + PRODUCT + PROTOCOL_VERSION.to_bytes(4, 'little') + bytes(4)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        sock.settimeout(1)
        end = time.time() + timeout
        while time.time() < end:
            sock.sendto(search, ('127.0.0.1', SEARCH_PORT))
            try:
                data, _ = sock.recvfrom(2048)
            except socket.timeout:
                continue
            if data[:2] == b'\xf7\x30':
                return data
    raise RuntimeError(f'the host did not answer a LAN search on UDP {SEARCH_PORT} (is W3Champions holding the port?)')


def list_host_game(pid, gameinfo):
    """Lists the host's game in the client's LOOP provider (one short lldb attach)."""
    done = subprocess.run(['lldb', '--batch', '-p', str(pid),
                           '-o', f'command script import {LISTING}',
                           '-o', f"script loop_listing.run(lldb.debugger, '{gameinfo.hex()}')",
                           '-o', 'process detach'],
                          capture_output=True, text=True, timeout=120)
    if 'listed ' not in done.stdout:
        lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip() and 'warning:' not in line]
        raise RuntimeError('listing the host game failed: ' + ' | '.join(lines[-6:]))
    return next(line for line in done.stdout.splitlines() if line.startswith('listed '))
