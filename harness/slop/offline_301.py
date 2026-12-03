"""The 3.0.1 offline unknowns, in one place, pluggable for wc3-re.

On 3.0.1.24371 the client sets FeatureFlags enableOfflineMode=false / enableLanMode=false /
isOfflineAllowed=false and, about 11 s after launch, starts a Battle.net sign-in BY ITSELF
(LOGIN_DOORS -> "Login Queue" -> AUTHENTICATION_OVERLAY) — even with -editor, a fresh HOME and no
Battle.net app (wc3-re FACT #11124). So there are no offline menus yet: a launched 3.0.1 client
signs in on its own, and neither the one-client offline mode nor two-client LAN can start.

Until wc3-re finds a LOCAL override (a preference, an argument, a file, or a pre-connect memory
write) the harness MUST NOT launch a 3.0.1 client — it would sign in. That is enforced in
session.start(): on 3.0.1 it refuses to launch while READY is False.

Two steps are left pluggable here for wc3-re to fill:
  - reach_offline_menus: whatever makes a launched client stay offline / reach offline menus.
  - method_a_join: the per-client two-client LAN join (Method A, FACT #11097).
Flip READY to True and implement reach_offline_menus once the override is confirmed.
"""
import os

# The one-client SOLO offline mode (3.0.1) still needs a local-offline override that is not found
# yet (reach_offline_menus below); False keeps that one mode from launching. The TWO-client Method A
# path does NOT need it — it joins from the login screen with lldb holding the sign-in — so it is
# allowed regardless (see launch_blocked_reason).
READY = False

# Screens/overlays that mean a Battle.net sign-in is on screen. The harness must NEVER type
# credentials or click into one of these; if one appears it stops and says so.
SIGN_IN_SCREENS = frozenset({'LOGIN_DOORS', 'AUTHENTICATION_OVERLAY'})

# The 24371 Method A driver (lldb), and how long lldb holds the sign-in after injecting — it must
# outlast a whole game (session.stop() releases it sooner), so this is just a backstop.
LLDB_DRIVER = 'diagnostics/loop_listing_301.py'
HOLD_TIMEOUT = 3600
# How long to wait for the inject to finish (the `ready` file). find_loop's heap scan for the LOOP
# provider is slow (~40 s on a live client), and the provider-creation retry can run it twice, so
# this must comfortably exceed a double scan plus the AddOrUpdateGame call.
READY_TIMEOUT = 300
# Keep each client's lldb through game start to stop it latching its game clock (loop_listing_301
# StartGuard, wc3-re 2026-10-22): on one machine the second client otherwise sits in game state 6 from
# the first step — clock frozen at 25 ms, no library beat. The driver detaches by itself once the
# client runs, so this only extends the attach over the lobby and the load.
START_GUARD = True
# With the start guard, also route each client's actions to the host: at the first in-game action
# flush the guard stamps the provider tag TCPN (go+0xc8e0). Left at LOOP, a client runs its own
# actions locally and never sends them, so the clients never see each other's actions and the first
# one (the map's start-up sync) desyncs the game (wc3-re, live 2026-10-22).
FORCE_NETWORKED = True
# With the start guard, also report each pause/resume action a client submits while guarded, with
# its backtrace and -nowfpause read live (loop_listing_301 SUBMIT): diagnostic, in methoda-N.log.
# Off by default: a breakpoint on every action submit (lldb crashed once on it, after the latch)
TRACE_PAUSES = False
# With the start guard, the provider tag is stamped TCPN at the map's load (its before-config
# point, after the lobby), so the whole game, the UI made in the load included, is networked by
# the game's own test, as a real LAN or Battle.net game is from the start (the top bar's
# "Chat (F12)" shows only in a networked game). The default; SLOP_STAMP_AT_LOAD=0 stamps at the first tick as before, to
# reproduce older records, which read single player for what the game decides before that tick.
STAMP_AT_LOAD = os.environ.get('SLOP_STAMP_AT_LOAD', '1') != '0'


def shim_source(config):
    """The Warcraft III 3.0.0.24268 macOS binary Method A takes its TCP shim's code from: [game]
    shim_source in configuration.toml, by default $WC3_300_MACOS. Not shipped with the harness (it is
    Blizzard's code): each machine supplies its own."""
    path = config.shim_source
    if path is None:
        raise RuntimeError('Method A needs the Warcraft III 3.0.0.24268 macOS binary for its TCP shim: set '
                           'WC3_300_MACOS (or [game] shim_source in configuration.toml) to its '
                           '"Warcraft III.app/Contents/MacOS/Warcraft III" (see docs/setup-301-macos.md)')
    if not path.is_file():
        raise RuntimeError(f'the 3.0.0 binary for the TCP shim is not at {path} (WC3_300_MACOS or '
                           f'[game] shim_source)')
    return path


def launch_blocked_reason(config):
    """Why the harness refuses to launch this build (None = fine to launch). The only 3.0.1 mode
    still blocked is the ONE-client solo offline mode: it needs a local-offline override that is not
    found yet (FACT #11124). The two-client Method A path joins from the login screen with lldb
    holding the auto-sign-in, so it is fine to launch."""
    if config.windows_build:
        return None  # Windows (XPS) is Phase 3; its 3.0.1 offline handling is separate
    # (the replay mode holds its one client at the login screen as Method A does, and never asks it
    # to sign in: allowed)
    # (Method A copies its TCP shim from a 3.0.0 binary the machine supplies: checked before any
    # client is launched)
    if config.build_line == '3.0.1' and config.clients == 2:
        try:
            shim_source(config)
        except RuntimeError as missing:
            return str(missing)
    if config.build_line == '3.0.1' and config.clients == 1 and not READY and config.replay is None:
        return (f'Warcraft III {config.build_version} one-client offline mode is not wired: the client '
                f'signs in to Battle.net by itself ~11 s after launch (FeatureFlags enableOfflineMode='
                f'false, wc3-re FACT #11124) and no local offline override is found yet. The two-client '
                f'Method A path (clients=2) does not need it. Pending wc3-re\'s local-offline override.')
    return None


def signing_in(screens):
    """Whether any client is on a sign-in screen (from the set of reported screens/overlays)."""
    return bool(set(screens) & SIGN_IN_SCREENS)


def reach_offline_menus(session, number):
    """PLUGGABLE (wc3-re): make client `number` stay offline / reach offline menus on 3.0.1, so it
    does not sign in. Unknown until the local override is found (FACT #11124). READY gates launch, so
    this is only ever reached once the override exists; it stays a clear stub until then."""
    raise NotImplementedError(
        'reaching offline menus on 3.0.1 is not solved yet (wc3-re FACT #11124): the client '
        'auto-signs-in and there is no offline override wired. The launch guard should have stopped '
        'this before a client was started.')


def replay_attach(session, number, pid):
    """The replay mode's hold: one sustained lldb attach at the login screen, as Method A's (it
    holds the auto-sign-in), with no shim and no join (loop_listing_301.replay_hold), the slot log
    patched in when SLOP_SLOT_LOG asks. Returns once it is continued and holding."""
    import subprocess
    import time

    from .config import REPO

    driver = REPO / LLDB_DRIVER
    ready = session.artifacts / f'replay-ready-{number}'
    detach = session.artifacts / f'methoda-detach-{number}'
    for marker in (ready, detach):
        marker.unlink(missing_ok=True)
    log = session.artifacts / f'replay-hold-{number}.log'
    script = (f"script loop_listing_301.replay_hold(lldb.debugger, {str(ready)!r}, {str(detach)!r}, "
              f"{HOLD_TIMEOUT})")
    proc = subprocess.Popen(
        ['lldb', '--batch', '-p', str(pid), '-o', f'command script import {driver}', '-o', script],
        stdout=open(log, 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    session.methoda_holds.append((proc, detach))
    end = time.time() + READY_TIMEOUT
    while time.time() < end and not ready.exists() and proc.poll() is None:
        time.sleep(0.5)
    if not ready.exists():
        tail = ' | '.join(l for l in log.read_text(errors='replace').splitlines() if l.strip())[-600:]
        raise RuntimeError(f'the replay hold did not come up (client {number}; see {log}): {tail}')


def method_a_join(session, number, pid, gameinfo, ip='127.0.0.1', port=None, confirm_seated=None):
    """The per-client two-client LAN join on 3.0.1 — Method A — driven through ONE sustained lldb
    attach (diagnostics/loop_listing_301.py, the pipeline proven live 2026-10-20). Runs after the
    webui InitializeLocalNetProvider + SendGameListing for this client.

    `ip`/`port` are the host the injected TCP shim dials (the address that rides in the
    AddOrUpdateGame name/game keys). They default to the local host (127.0.0.1, port from the
    GameInfo) for a same-machine join; a CROSS-MACHINE client passes the remote host's LAN IP (and,
    when it cannot run host_gameinfo against that host, its game port) so the shim dials the other box.

    Steps (all inside the one attach): find the LOOP provider; install the TCP shim and swap the
    standalone provider's NetConnect (vtable+0x80) to it; call AddOrUpdateGame to list the host as
    gameId 1 — W3C ground-truth recipe: the host address rides in the name/game keys (&sockaddr_in),
    the infoStruct leaves +0x12c/+0x144 = 0, name strings empty. Then, instead of detaching (which
    would release the ~11 s Battle.net auto-sign-in and drop the client — FACT #11124, the old ~6 s
    LeaveLost), it CONTINUES the process and holds the attach; the harness drives JoinGame{gameId:1}
    (join by id — the UI GameList stays empty on 3.0.1, so lanjoin's name match never fires), waits
    for the host to seat the client, then touches the detach signal so lldb lets go once seated.

    Coordination is two signal files under the run's artifacts: loop_listing_301 touches `ready` once
    the inject + listing are done and the process is continued (so it is safe to send JoinGame), and
    waits for `detach` before detaching. lldb is left ATTACHED for the whole game (registered in
    session.methoda_holds); session.stop() touches `detach` to let it go. There is no attach deadline:
    with 0 saved accounts the auto-sign-in can never complete, so a client sits at LOGIN_DOORS until it
    joins (probe 2026-10-20: LOGIN_DOORS held for 45 s). The attach must simply outlast the join and
    lobby, because DETACHING while the client is in the lobby releases the sign-in and drops it (the
    ~6 s LeaveLost)."""
    import os
    import subprocess
    import time
    from .config import REPO

    driver = REPO / LLDB_DRIVER
    if not driver.is_file():
        raise RuntimeError(f'no Method A lldb driver at {driver}')
    ready = session.artifacts / f'methoda-ready-{number}'
    detach = session.artifacts / f'methoda-detach-{number}'
    for marker in (ready, detach):
        marker.unlink(missing_ok=True)
    log = session.artifacts / f'methoda-{number}.log'

    # One sustained lldb attach, LEFT RUNNING for the whole game: it injects the TCP shim + lists the
    # host (AddOrUpdateGame), touches `ready`, then continues the process and holds the attach (which
    # holds the auto-sign-in). It is NOT detached after the join — detaching while the client is in the
    # lobby releases the sign-in and drops the client (the ~6 s LeaveLost). It is registered in
    # session.methoda_holds; session.stop() touches `detach` and reaps it. lldb output -> the log file
    # (not a pipe), so the long-lived process never blocks on a full stdout pipe.
    script = (f"script loop_listing_301.run(lldb.debugger, {gameinfo.hex()!r}, ip={ip!r}, port={port!r}, "
              f"join=True, ready_signal={str(ready)!r}, hold_signal={str(detach)!r}, "
              f"hold_timeout={HOLD_TIMEOUT}, start_guard={START_GUARD}, force_networked={FORCE_NETWORKED}, "
              f"trace_pauses={TRACE_PAUSES}, stamp_at_load={STAMP_AT_LOAD}, "
              f"shim_source={str(shim_source(session.config))!r})")
    proc = subprocess.Popen(
        ['lldb', '--batch', '-p', str(pid), '-o', f'command script import {driver}', '-o', script],
        stdout=open(log, 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    session.methoda_holds.append((proc, detach))

    def fail(reason):
        detach.write_text('go')  # let lldb detach/exit rather than leave it attached on a failure
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        tail = ' | '.join(l for l in log.read_text(errors='replace').splitlines() if l.strip())[-600:]
        raise RuntimeError(f'{reason} (client {number}; see {log}): {tail}')

    # Wait for the inject to finish (the `ready` file), or for lldb to die first (inject failed).
    end = time.time() + READY_TIMEOUT
    while time.time() < end and not ready.exists() and proc.poll() is None:
        time.sleep(0.5)
    if not ready.exists():
        fail('Method A inject failed')

    # Injected and held. Drive the join by game id (the UI GameList stays empty on 3.0.1, so join by
    # id — what AddOrUpdateGame listed as gameId 1 — not by name as `lanjoin` would).
    session.server.command(number, 'raw', message='JoinGame', payload={'gameId': 1, 'password': ''})

    # Confirm the client is seated, then detach. On the hosting machine the host's own log is ground
    # truth ('joined as player'); a CROSS-MACHINE joiner has no host.log here, so it passes its own
    # confirm_seated (detach-after-join is safe once the auto-sign-in has already failed, which is
    # time-based, not seating-based — see below).
    def host_log_seated():
        try:
            return 'joined as player' in (session.artifacts / 'host.log').read_text(errors='replace')
        except OSError:
            return False
    seated = confirm_seated or host_log_seated
    end = time.time() + 75
    while time.time() < end:
        if seated():
            if START_GUARD:
                # The driver holds on through game start and detaches by itself once the client
                # runs; the hold stays registered so session.stop() can still cut it short.
                return
            # DETACH-AFTER-JOIN (the 3.0.0-activator pattern): lldb was only needed for the inject.
            # The persistent hold is what throttled the client (Rosetta+debugserver starve a big
            # map's load). We attach LATE — well after the ~11 s auto-sign-in has already fired and
            # failed (0 accounts) — so there is no frozen-pending sign-in to resume, and detaching
            # here lets the client load + play UN-THROTTLED. If a retrying sign-in still pulls it out
            # (LeaveLost), fall back to the hold / a sign-in suppression.
            detach.write_text('go')
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
            session.methoda_holds = [(p, d) for (p, d) in session.methoda_holds if p is not proc]
            return
        if proc.poll() is not None:  # lldb died before the join
            break
        time.sleep(1)
    fail('Method A: client did not join the host within 75 s')
