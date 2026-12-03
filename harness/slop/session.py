"""One game: clients on this machine joined to the host, ready to be driven and read back.

    session = Session(config.load(), 'try').start()
    session.cmd(0, '.gold 500')              # as red, through the host's seat
    session.wait_for('the gold', lambda beat: beat.gold(0) == 500)
    session.check_in_step()
    session.stop()

What works depends on the config: an active host can act (cmd, type); a hidden one only relays,
and cmd then goes through the clients' file channels instead.
The map library (injected into the staged map) is what makes commands do anything and what
writes the trace everything is read back from; without it a session still checks the host saw
no desync. See docs/harness.md.
"""
import json
import os
import re
import pathlib
import shutil
import socket
import subprocess
import sys
import time
import uuid

from . import loop, offline_301, trace, webui
from . import config as config_module
from .config import REPO, Config

ACTIVATE = REPO / 'harness/activate.sh'
BRIDGE = REPO / 'harness/webui/bridge.py'
# The running game, whichever map it is: one at a time, since a session refuses to start while
# Warcraft III runs
STATE = REPO / '.slop' / 'session.json'


class TestFailed(AssertionError):
    pass


class NeedsLibrary(TestFailed):
    pass


# The password a one-client offline LOOP lobby carries: the game is single-player and invisible to
# anyone, so this only satisfies the page's "no password, non-stock map" guard.
SOLO_PASSWORD = 'slop'


def needs_clients(count):
    """Mark a test with the number of clients it needs (default 1). The runner skips a test whose
    need is more than the clients configured — so the one-client 3.0.1 mode skips the two-client
    tests with a clear reason instead of failing them. Marked in code, not a comment list, so
    `slop test` can choose."""
    def mark(test):
        test.clients_needed = count
        return test
    return mark


def run_build(config: Config, log=print):
    if not config.build:
        raise RuntimeError('no map.build in the config')
    log(f'building: {config.build}')
    subprocess.run(config.build, shell=True, cwd=config.build_dir, check=True)


def ensure_host_binary(config: Config, log=print):
    """Builds the host when it is missing or older than its sources - which include the map
    library, built into the binary - and cargo is at hand; a no-op build takes a moment."""
    if shutil.which('cargo') is None:
        if not config.host_binary.exists():
            raise RuntimeError(f'no host at {config.host_binary}, and no cargo to build it')
        return
    if not config.host_binary.exists():
        log('building the host (cargo build, the first time takes a few minutes)')
    done = subprocess.run(['cargo', 'build', '--quiet'], cwd=REPO / 'host', capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f'building the host failed:\n{done.stderr.strip()[-2000:]}')


class Pending:
    """A request to the game whose answer is not in yet (from the *_later methods): ready() says
    whether it is, result() reads it. Lets a test keep several requests going at once - two
    players' builds, say - instead of waiting on each in turn."""

    def __init__(self, what, ready, result):
        self.what, self._ready, self._result = what, ready, result

    def ready(self):
        try:
            return bool(self._ready())
        except (OSError, ValueError, KeyError):
            return False

    def result(self):
        return self._result()


# The game's settings file in a user folder: window, graphics, and what it has shown already
PREFERENCES = 'War3Preferences.txt'


class Session:
    def __init__(self, config: Config, name='game', log=print):
        self.config = config
        self.name = name
        self.log = log
        self.game_name = 'slop-' + uuid.uuid4().hex[:8]
        # Each client has its own user folder (two games on one break real maps); the library
        # names its files by player, so a client's files are found in whichever folder has them
        self.folders = [config.data_for(i) / 'CustomMapData' for i in range(config.clients)]
        # The slot each client plays, in slot order: client 0 plays the first of them
        self.client_slots = []
        # Per slot: the lowest file-channel command name the next command may use (file_command)
        self._next_command_name = {}
        # The last file-channel command id: ids must rise, as a client runs only a higher one than it ran
        self._last_command_id = 0
        self.artifacts = config.runs / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
        self.server = webui.Server(config.server)
        self.started_server = False
        self.started_activator = False
        self.client_pids = []
        # Method A (3.0.1) leaves one lldb attached per client, holding the auto-sign-in for the whole
        # game: (proc, detach-signal-path) pairs that stop() releases and reaps.
        self.methoda_holds = []
        # Every game this session started, from the moment it started: stop() kills them all,
        # also one that never checked in
        self.launched = []
        self.host_pid = None
        self.library = False
        # Soak (debug): keep the game up even if a client never beats, so a parked/unfocused client
        # can be inspected (the focus-pause RE). Set by start(soak=True) / `slop up --soak`.
        self.soak = False
        self.seat = None
        self.host_log = None
        self.saved = False
        self.stopped = False
        # One-client offline LOOP mode (3.0.1, macOS): 3.0.1 removed the LAN provider, so a single
        # client hosts a local LOOP game itself (no network host, no Battle.net sign-in) and is
        # driven through the library's file channel. Two-client LOOP-as-LAN is wc3-re's Phase 1.
        # Replay mode (3.0.1, macOS, [replay] file): the one client plays back a .w3g, held at the
        # login screen by an lldb attach as Method A holds its clients; no host, no lobby
        self.replay = config.replay is not None
        self.solo = (not config.windows_build and config.build_line == '3.0.1' and config.clients == 1
                     and not self.replay)
        # Numbers the create requests, so each takes only its own units (create_later)
        self._create_tags = 0

    # --- lifecycle -------------------------------------------------------------------------------

    @property
    def staged_map(self):
        return self.config.maps / self.config.map_folder / self.config.map_file.name

    def start(self, timeout=240, soak=False):
        """Launches the clients and plays the first game on them."""
        config = self.config
        self.soak = soak
        running = subprocess.run(['pgrep', '-f', re.escape(str(config.game))], capture_output=True, text=True).stdout.split()
        if running:
            raise RuntimeError(f'Warcraft III is already running (pid {", ".join(running)}): close it, '
                               'or `slop down` if a session was left up')
        if not config.map_file.is_file():
            raise RuntimeError(f'no map at {config.map_file}' + (' (build it: slop up --build)' if config.build else ''))
        # Never launch a client that would sign in to Battle.net on its own (3.0.1, FACT #11124)
        blocked = offline_301.launch_blocked_reason(config)
        if blocked:
            raise RuntimeError(blocked)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        ensure_host_binary(config, self.log)
        if self.replay:
            # (staged among the user's own maps and replays: a different file of the same name is
            # never written over there; Maps/slop is the harness's own, rewritten every run)
            import filecmp
            staged = [(config.replay, config.data / 'Replays' / config.replay.name)]
            if config.map_folder != 'slop':
                staged.append((config.map_file, self.staged_map))
            for source, target in staged:
                if target.exists() and not filecmp.cmp(source, target, shallow=False):
                    raise RuntimeError(f'{target} exists and differs from {source}: not overwritten')
        self._stage()
        if self.replay:
            # (the replay where the game's replay list looks: <data>/Replays)
            (config.data / 'Replays').mkdir(parents=True, exist_ok=True)
            shutil.copyfile(config.replay, config.data / 'Replays' / config.replay.name)

        self.started_server = self.server.ensure(self.artifacts / 'webui.log')
        if config.windows_build:
            self._ensure_activator()
        else:
            webui.install_page(config.webui_dir, config.server)
        self.server.reset()
        for index in range(config.n_local):
            home = config.home_for(index)
            home.mkdir(parents=True, exist_ok=True)
            env = dict(os.environ) if config.windows_build else dict(os.environ, HOME=str(home), CFFIXED_USER_HOME=str(home))
            known = self._instance_files()
            self.launched.append(subprocess.Popen(config.launch, env=env, stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.DEVNULL, start_new_session=True).pid)
            if config.windows_build:
                self._start_bridge(index, known)
            self._wait(lambda: self.server.checked_in() >= index + 1, 90, f'client {index + 1} to start')
            # Offline: LAN needs no Battle.net, and a sign-in can sit in the login queue for minutes.
            # Not on the Windows build: its offline mode is switched off (FeatureFlags), and there
            # PlayOffline starts a Battle.net sign-in that pulls the client out of the LAN game;
            # the local provider works from the login screen as it is. Not in the solo 3.0.1 mode
            # either: PlayOffline starts a sign-in on 3.0.1 (PROCEDURE #10842), and the client is
            # left on the login screen so _play_solo can drive InitializeLocalNetProvider from there.
            # PlayOffline is the 3.0.0 macOS offline path; on 3.0.1 it starts a Battle.net sign-in
            # (the login screen is where Method A joins from), so it is not sent there.
            if not config.windows_build and not self.solo and config.build_line != '3.0.1':
                self.server.command(index + 1, 'raw', message='PlayOffline', payload={})
            self.client_pids.append(self._client_pid(index + 1))
        remote = config.clients - config.n_local
        self.log(f'{config.n_local} client(s) up, offline' + (f' ({remote} joining from another machine)' if remote else ''))
        self._play(timeout)
        return self

    def next_game(self, name, timeout=240):
        """Ends this game and plays a new one on the same clients, which saves launching them
        again. Raises when a client does not make it back to the menus; stop() and start() a
        fresh session then."""
        self.end_game()
        self.name = name
        self.game_name = 'slop-' + uuid.uuid4().hex[:8]
        self.artifacts = self.config.runs / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self._play(timeout)
        return self

    def end_game(self, timeout=45):
        """Ends the game and brings every client back to the menus, keeping its artifacts. With
        the library the game ends through `.end`, the same moment on every client; without it
        the host is stopped and the clients are dropped from the game. Either way each client
        lands on the score screen, which is part of the menus, and is sent on from there."""
        self._collect()
        ended = False
        if self.library:
            try:
                if self.seat is not None:
                    self.cmd(0, '.end')
                else:
                    self.file_command(0, '.end')
                ended = True
            except (TestFailed, OSError):
                pass
        if ended:
            try:
                self._wait(lambda: self._screens() == {'SCORE_SCREEN'}, timeout / 2, 'the score screen')
            except TestFailed:
                ended = False
        self._stop_host()
        if not ended:
            self._wait(lambda: 'GAME_LOBBY' not in self._screens(), timeout, 'the clients to leave the game')
        # What the score screen's close button sends. Whether the menus then report another
        # screen is not known; a client can join the next game from the score screen as well
        # Closing the score screen of a client that played offline asks it to log in (the menus'
        # "logged out during game" path sends StartLogin), so it is sent offline again after
        # The solo offline mode never signs in, so it skips both ScoreScreenClose (which can start a
        # "logged out during game" login) and PlayOffline (a sign-in on 3.0.1); run solo with
        # --fresh, which relaunches the client clean for each test rather than reusing it from here.
        for number in (range(1, self.config.clients + 1) if not self.solo else ()):
            self.server.command(number, 'raw', message='ScoreScreenClose', payload={})
            if not self.config.windows_build:
                self.server.command(number, 'raw', message='PlayOffline', payload={})
        try:
            self._wait(lambda: not self._screens() & {'SCORE_SCREEN', 'GAME_LOBBY'}, 10, 'the menus')
        except TestFailed:
            pass
        self.log(f'game over; clients on {", ".join(sorted(map(str, self._screens())))}')

    def _play(self, timeout):
        """Hosts a game and joins every client to it."""
        config = self.config
        for folder in self.folders:
            trace.clear(folder)
        self._next_command_name = {}  # a new game's library polls from the first name again
        if self.replay:
            return self._play_replay(timeout)
        if self.solo:
            return self._play_solo(timeout)
        self._start_host()
        # Pick the LAN path by build: Windows -> slop-activator; macOS 3.0.0 -> activate.sh's TCPN
        # switch; macOS 3.0.1 -> LOOP-as-LAN (3.0.1 removed the LAN provider). `lan` is None on the
        # Windows build (its version is handled by slop-activator, not read here).
        lan = None if config.windows_build else config.build_line
        # Only the clients launched on this machine are joined here; any remote client (a cross-machine
        # run, n_local < clients) joins the host from its own machine and is seated the same way.
        for number in range(1, config.n_local + 1):
            if config.windows_build:
                # slop-activator switches the provider the join rebuilds to TCPN; the bridge waits for it
                self.server.command(number, 'lanjoin', gameName=self.game_name, keepProvider=False)
                continue
            if lan == '3.0.1':
                # 3.0.1 has no LAN provider. Method A joins from the LOGIN SCREEN — that is its inject
                # point, not a failure, so there is no _refuse_if_signing_in here (it would refuse
                # LOGIN_DOORS). With 0 saved accounts the auto-sign-in (FACT #11124) can never complete,
                # and the sustained lldb attach holds it until the client is seated. Create the LOOP
                # provider, raise its game-list capacity (SendGameListing), then inject the TCP shim +
                # list the host (AddOrUpdateGame) + join by id, all in one attach. No
                # InitializeNetProvider/PlayOffline — they start a sign-in.
                self.server.command(number, 'raw', message='InitializeLocalNetProvider', payload={})
                self.server.command(number, 'raw', message='SendGameListing', payload={})
                offline_301.method_a_join(self, number, self.client_pids[number - 1], loop.host_gameinfo())
                continue
            if lan != '3.0.0':
                raise TestFailed(f'unknown macOS game build {config.build_version!r}: no known LAN path '
                                 f'(expected the 3.0.0 or 3.0.1 line)')
            # macOS 3.0.0: activate.sh's TCPN switch (byte-for-byte as verified for 3.0.0.24268)
            subprocess.run(['bash', str(ACTIVATE), str(number), str(self.client_pids[number - 1])],
                           check=True, capture_output=True, timeout=90,
                           env=dict(os.environ, WC3_SERVER=config.server, WC3_GAME=str(config.game)))
            self.server.command(number, 'raw', message='SendGameListing', payload={})
            self.server.command(number, 'lanjoin', gameName=self.game_name, keepProvider=True)
        self._wait(lambda: self.control('status').startswith('Playing'), timeout, 'the game to start')
        self.client_slots = sorted(int(pid) - 1 for pid in re.findall(r'\| p(\d+) ', self.control('status')))
        if self.library and config.start_commands:
            self._send_start_commands()
        if self.library and not self.soak:
            # 120 s, not 30: a cross-machine client's trace reaches this machine only through the
            # mirror sync, so its first heartbeat lands a sync-round later than a local client's.
            # Skipped under soak: we deliberately keep a game up with a parked (never-beating) client
            # so it can be inspected live (the focus-pause RE) instead of being torn down at the gate.
            self._wait(lambda: all(self.beat(i) for i in range(config.clients)), 120,
                       "the library's first heartbeat on every client")
        self.log(f'game {self.game_name} is on ({"active host, seat " + str(self.seat) if self.seat is not None else "hidden host"}'
                 f'{", library in" if self.library else ", no library"})')
        self.save()

    def _play_solo(self, timeout):
        """3.0.1 one client, offline: no LAN provider and no network host, so the single client
        hosts a local LOOP game itself and is driven through the library's file channel. It never
        signs in to Battle.net — the page hosts with offline=true (InitializeLocalNetProvider only,
        PROCEDURE #10842), and `cmd` falls back to the file channel because there is no host seat.

        FIRST-LIVE to confirm on 24371 (can't be checked offline): that InitializeLocalNetProvider
        hosts a local game from the login screen with no sign-in, and that the library's file
        channel carries commands into a solo game. Run the first solo validation with `--fresh` so
        each test relaunches the client (the between-tests score-screen path is not yet exercised)."""
        config = self.config
        if not self.library:
            raise NeedsLibrary('the one-client offline mode drives the game only through the library')
        self.seat = None
        self.client_slots = [0]
        # Reach offline menus first (pluggable, pending the 3.0.1 local override — FACT #11124), and
        # never proceed into a sign-in screen
        self._refuse_if_signing_in()
        offline_301.reach_offline_menus(self, 1)
        # The client hosts a local LOOP lobby on the staged map (offline: local provider only)
        self.server.command(1, 'host', map=config.map_file.name, folder=config.map_folder,
                            directory=str(config.maps), gameName=self.game_name,
                            password=SOLO_PASSWORD, local=True, offline=True)
        self._wait(lambda: 'GAME_LOBBY' in self._screens(), 60, 'the local lobby to come up')
        self.server.command(1, 'start')
        self._wait(lambda: self.beat(0) is not None, timeout, 'the solo game and the library to come up')
        self.log(f'game {self.game_name} is on (one client, offline LOOP, driven through the library file channel)')
        self.save()

    def _play_replay(self, timeout):
        """Replay mode: the one client plays back config.replay. It is held at the login screen by an
        lldb attach (offline_301.replay_attach, Method A's hold, with the slot log when asked), put
        on the local provider (InitializeLocalNetProvider, no sign-in), and given ReplayGetGames on
        its Replays folder, ReplaySelect and ReplayLaunch, the replay named as the game lists it.
        The client sits on LOGIN_DOORS, as a Method A client does; an AUTHENTICATION_OVERLAY (a
        sign-in under way) stops it at once (abort_if_authenticating), and stop() kills it."""
        config = self.config
        self.seat = None
        self.client_slots = [0]
        self.abort_if_authenticating()
        replays = config.data / 'Replays'
        offline_301.replay_attach(self, 1, self.client_pids[0])
        self.server.command(1, 'trace', quiet=True, room=20000)
        # (SLOP_REPLAY_NO_LOCAL=1: without the local provider first, to see whether the replay
        # needs it or is cut short by it)
        if os.environ.get('SLOP_REPLAY_NO_LOCAL') != '1':
            self.server.command(1, 'raw', message='InitializeLocalNetProvider', payload={})
        self.server.command(1, 'raw', message='ReplayGetGames', payload={'subdirectory': str(replays) + '/'})
        listed = self._await_message('ReplayList', 30)
        (self.artifacts / 'replay-list.txt').write_text(listed)
        wanted = config.replay.name
        name = next((n for n in re.findall(r'"(?:fileName|name|replay)"\s*:\s*"([^"]+)"', listed)
                     if n.endswith(wanted) or wanted.endswith(n)), wanted)
        self.server.command(1, 'raw', message='ReplaySelect', payload={'replay': name})
        selected = self._await_message('OnReplaySelected', 30)
        (self.artifacts / 'replay-selected.txt').write_text(selected)
        self.server.command(1, 'raw', message='ReplayLaunch', payload={'replay': name})
        self.log(f'replay {name} launched (one client, held at the login screen, local provider)')
        # (SLOP_REPLAY_DETACH=1: lldb lets go once the replay's game is on, as Method A does once its
        # clients run; the slot log is dumped then)
        if os.environ.get('SLOP_REPLAY_DETACH') == '1':
            end = time.time() + 90
            while time.time() < end and 'DISABLED_SCREEN' not in self._screens():
                self.abort_if_authenticating()
                time.sleep(0.5)
            for _, detach in self.methoda_holds:
                detach.write_text('go')
            self.log('replay hold released once the game was on')
        self.save()

    def _await_message(self, message, timeout):
        """The newest traffic line naming `message`, waiting up to `timeout` s; a sign-in on screen
        stops it."""
        end = time.time() + timeout
        while time.time() < end:
            self.abort_if_authenticating()
            for line in reversed(self.server.log(1, 400)):
                if message in line:
                    return line
            time.sleep(0.5)
        raise TestFailed(f'no {message} from the client within {timeout} s')

    def abort_if_authenticating(self):
        """Replay mode's hard stop: an authentication screen (a sign-in under way) on any client
        raises at once; the caller's stop() kills the client. LOGIN_DOORS, where a held client
        rests, is not one."""
        if 'AUTHENTICATION_OVERLAY' in self._screens():
            raise RuntimeError('an authentication screen is on: the replay mode stops here and kills '
                               'the client (it never signs in)')

    def _refuse_if_signing_in(self):
        """Stop, never interact, if any client is on a Battle.net sign-in screen. The harness must
        never type credentials or click into a sign-in (3.0.1 has no offline menus yet — FACT
        #11124); if one is on screen it is a hard stop, not something to drive through. LOGIN_DOORS
        is the reported sign-in screen (it comes first, before the AUTHENTICATION_OVERLAY)."""
        showing = self._screens() & offline_301.SIGN_IN_SCREENS
        if showing:
            raise RuntimeError(
                f'a Battle.net sign-in is on screen ({", ".join(sorted(showing))}): the harness will '
                'not type credentials or click into it. 3.0.1 has no offline menus yet (FACT #11124); '
                'stopping.')

    def _screens(self):
        """The menu screen each client's page last reported."""
        return {v['state'].get('screen') for v in self.server.instances().values()}

    def _stage(self):
        """The map where the game looks, with the library in when the config asks for it."""
        config = self.config
        folder = self.staged_map.parent
        folder.mkdir(parents=True, exist_ok=True)
        # The second client's user folder sees the same map: its Maps/<folder> links to this one
        for client in range(1, config.clients):
            # And it starts from the first client's preferences when it has none of its own: a game
            # that is killed never saves them, so it would play the intro movie on every start, and
            # its menus - the LAN activation among them - wait for the movie
            preferences = config.data_for(client) / PREFERENCES
            if not preferences.exists() and (config.data / PREFERENCES).exists():
                preferences.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(config.data / PREFERENCES, preferences)
            linked = config.data_for(client) / 'Maps' / config.map_folder
            if linked == folder:
                continue
            if linked.is_symlink() and linked.resolve() == folder.resolve():
                continue
            if linked.exists() or linked.is_symlink():
                raise RuntimeError(f'{linked} exists and is not a link to {folder}; move it away')
            linked.parent.mkdir(parents=True, exist_ok=True)
            linked.symlink_to(folder)
        seat = config.seat if config.active else None
        if config.inject:
            command = [str(config.host_binary), 'inject', '--map', str(config.map_file), '--out', str(self.staged_map),
                       '--prefix', config.prefix]
            if seat is not None:
                command += ['--seat', seat]
            done = subprocess.run(command, capture_output=True, text=True)
            if done.returncode == 0:
                self.library = True
            else:
                self.log(f'no library: {done.stderr.strip().splitlines()[0] if done.stderr.strip() else "inject failed"}')
        if not self.library:
            shutil.copyfile(config.map_file, self.staged_map)

    def _start_host(self):
        config = self.config
        command = [str(config.host_binary), 'host', '--map', str(self.staged_map), '--name', self.game_name,
                   '--control', str(config.control), '--prefix', config.prefix, '--host', config.host_mode]
        if config.active:
            command += ['--seat', config.seat]
        for spec in config.handicaps:
            command += ['--handicap', spec]
        command += config.names[:config.clients]
        self.host_log = open(self.artifacts / 'host.log', 'w')
        self.host_pid = subprocess.Popen(command, cwd=REPO, stdout=self.host_log, stderr=subprocess.STDOUT,
                                         start_new_session=True).pid
        self._wait(lambda: self.control('status').startswith('Lobby'), 20, 'the host to come up')
        status = self.control('status')
        if 'seat=' in status:
            self.seat = int(status.split('seat=')[1].split()[0])

    def _collect(self):
        """Copies each client's trace into this game's artifacts."""
        for slot in self.client_slots:
            target = self.artifacts / f'trace-p{slot}'
            target.mkdir(parents=True, exist_ok=True)
            for chunk in trace.chunks(self.folders, slot):
                shutil.copy(chunk, target / chunk.name)

    def _stop_host(self):
        if self.host_pid:
            subprocess.run(['kill', '-9', str(self.host_pid)], capture_output=True)
            self.host_pid = None
        if self.host_log:
            self.host_log.close()
            self.host_log = None

    def stop(self):
        # Once only: a second stop would collect the traces again, from the folders a later game
        # has written to since, into this game's artifacts
        if self.stopped:
            return
        self.stopped = True
        self._collect()
        self._stop_host()
        # Release the Method A lldb holds (detach cleanly) before killing the clients they hold.
        for proc, detach in self.methoda_holds:
            try:
                detach.write_text('go')
            except OSError:
                pass
        for proc, detach in self.methoda_holds:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        # lldb pids survive the launching process (start_new_session), so a resumed `slop down` kills
        # them by pid too (it has no Popen objects, only what save() recorded).
        for lldb_pid in set(getattr(self, 'methoda_pids', [])):
            subprocess.run(['kill', '-9', str(lldb_pid)], capture_output=True)
        self.methoda_holds = []
        self.methoda_pids = []
        clients = set(self.client_pids) | set(self.launched)
        # A crashed lldb leaves its debugserver behind, still holding the client stopped - and a
        # kill -9 waits for as long as it does, so the client would outlive every later start
        for pid in clients:
            parent = subprocess.run(['ps', '-o', 'ppid=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
            command = parent and subprocess.run(['ps', '-o', 'comm=', '-p', parent], capture_output=True, text=True).stdout
            if command and 'debugserver' in command:
                subprocess.run(['kill', '-9', parent], capture_output=True)
        for pid in clients:
            subprocess.run(['kill', '-9', str(pid)], capture_output=True)
        # The game's browser and its helper processes (they run the webui page) outlive a killed
        # client for seconds; start() already insists the game is ours alone, so all of them go.
        browser = self._browser_dir()
        if browser:
            subprocess.run(['pkill', '-9', '-f', re.escape(str(browser))], capture_output=True)
        self._wait_gone(clients, browser)
        if self.started_activator:
            subprocess.run(['pkill', '-f', re.escape(self.config.activator.name)], capture_output=True)
        if self.started_server:
            self.server.stop()
            subprocess.run(['pkill', '-f', str(webui.SERVER)], capture_output=True)
        if self.saved:
            STATE.unlink(missing_ok=True)
        self.log(f'stopped; artifacts in {self.artifacts}')

    # What a Method A guard log shows when the guard itself failed a client at game start: lldb
    # crashed, the client died under it, or it found no game object to guard
    GUARD_FAILURES = ('LLDB diagnostics', 'exited with status', 'no game object found')
    # ...and what each guard log shows once it has seen its client's clock run
    GUARD_CLOCK_HANDLED = ('state-6 latch', 'running on its own')

    def guard_failed(self):
        """Whether the lldb guarding a client at game start failed it (Method A on 3.0.1, under
        Rosetta): a game lost that way is no fault of the map."""
        logs = [log.read_text(errors='replace') for log in self.artifacts.glob('methoda-*.log')]
        return any(any(failure in text for failure in self.GUARD_FAILURES)
                   or not any(handled in text for handled in self.GUARD_CLOCK_HANDLED) for text in logs)

    def _browser_dir(self):
        """The game's own BlizzardBrowser folder (macOS: next to Warcraft III.app), if there is one."""
        if self.config.windows_build:
            return None
        folder = self.config.game.parents[3] / 'BlizzardBrowser'
        return folder if folder.is_dir() else None

    def _wait_gone(self, pids, browser=None, timeout=30):
        """Waits until killed clients are gone, and every process of the game's browser (which runs
        their webui page): a page still alive checks in again, and the next start would take it for
        its own client - the dead client's port, so no pid to find. What will not go is named, not
        waited on for good."""
        def alive(pid):
            try:
                os.waitpid(pid, os.WNOHANG)  # reap our own launches, or they linger as zombies
            except ChildProcessError:
                pass
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                pass
            return True

        def browsers():
            if not browser:
                return []
            out = subprocess.run(['pgrep', '-f', re.escape(str(browser))], capture_output=True, text=True).stdout
            return [int(pid) for pid in out.split()]

        end = time.time() + timeout
        left = [True]
        while left and time.time() < end:
            left = [pid for pid in pids if alive(pid)] + browsers()
            if left:
                time.sleep(0.25)
        if left:
            self.log(f'clients still running after {timeout}s: {", ".join(map(str, left))}')

    def save(self):
        """What `slop down` and later commands need to find this session again."""
        state = dict(name=self.name, game_name=self.game_name, artifacts=str(self.artifacts), host_pid=self.host_pid,
                     client_pids=self.client_pids, started_server=self.started_server, library=self.library,
                     seat=self.seat, client_slots=self.client_slots, launched=self.launched,
                     started_activator=self.started_activator,
                     methoda_pids=[proc.pid for proc, _ in self.methoda_holds])
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(dict(state, config=str(self.config.path)), indent=1))
        self.saved = True

    @classmethod
    def resume(cls, log=print):
        """The session `slop up` left running, whichever map it plays."""
        if not STATE.exists():
            raise RuntimeError('no game is up (slop up starts one)')
        state = json.loads(STATE.read_text())
        config = config_module.load(state['config'])
        session = cls(config, state['name'], log)
        session.game_name, session.artifacts = state['game_name'], pathlib.Path(state['artifacts'])
        session.host_pid, session.client_pids = state['host_pid'], state['client_pids']
        session.started_server, session.library, session.seat = state['started_server'], state['library'], state['seat']
        session.client_slots = state.get('client_slots', [])
        session.launched = state.get('launched', [])
        session.started_activator = state.get('started_activator', False)
        session.methoda_pids = state.get('methoda_pids', [])
        session.saved = True
        return session

    # --- acting ------------------------------------------------------------------------------------

    def control(self, line):
        """One command to the host; its one-line reply."""
        with socket.create_connection(('127.0.0.1', self.config.control), timeout=5) as sock:
            sock.sendall((line + '\n').encode())
            return sock.makefile().readline().strip()

    def cmd(self, player, line):
        """Runs a command line as a player (0-based slot) on every client: the library's built-ins
        (.units, .order, .build, .gold, .lumber) or whatever the map's hooks take. With no host seat
        (a hidden host, or no network host in the solo offline mode) it goes through the file
        channel of the client that plays that player; a player no client plays (a creep player) is
        acted for through the first client's, as "as <player> <line>"."""
        self._need_library()
        if self.seat is None:
            if player not in self.client_slots:
                return self.file_command(0, f'as {player} {line}')
            return self.file_command(self.client_slots.index(player), line)
        reply = self.control(f'cmd {player} {line}')
        if not reply.startswith('queued'):
            raise TestFailed(f'the host refused "{line}": {reply}')

    def type(self, text):
        """Types a chat line as the seat's player, firing the map's chat triggers; no library
        needed. Unverified in a real game - see docs/host.md."""
        reply = self.control(f'type {text}')
        if not reply.startswith('queued'):
            raise TestFailed(f'the host refused to type "{text}": {reply}')

    def chat(self, text):
        """A line everyone sees on screen; the map does not."""
        return self.control(f'chat {text}')

    def _send_start_commands(self, timeout=10):
        """The config's start_commands, each as its player the moment that player's client polls
        for commands - a map's own start-up may want something within its first seconds (Warcraft
        Maul decides its host at 3 s). Through the host's seat if there is one, else the file
        channel, aimed at the next polls but one."""
        for player, line in self.config.start_commands:
            if self.seat is not None:
                self.cmd(player, line)
            else:
                if player not in self.client_slots:
                    raise TestFailed(f'start command for p{player}, which no client plays: {line}')
                client = self.client_slots.index(player)
                # Its heartbeat file is made before the first poll number is in it, so wait for one
                def polls():
                    folder = trace.polling_folder(self.folders, player)
                    return folder is not None and trace.polling(folder, player) > 0
                self._wait(polls, timeout, f'client {client} to poll for commands')
                self.file_command(client, line, ahead=2)
            self.log(f'start command as p{player}: {line}')

    def file_command(self, client, line, ahead=4):
        """Runs a command as that client's own player through the file channel: no host seat
        needed, only the library. `ahead`: how many of the library's polls from now it is picked up."""
        self._need_library()
        slot = self.client_slots[client]
        folder = trace.polling_folder(self.folders, slot)
        # From the clock, so a later session's commands outrank an earlier one's, and never equal to the
        # last: two commands in the same millisecond would share an id, and the second would not run
        command_id = max(int(time.time() * 1000) % 10**9, self._last_command_id + 1)
        names = folder and trace.write_command(folder, slot, line, command_id, ahead,
                                               self._next_command_name.get(slot, 0))
        if names is None:
            raise TestFailed(f'client {client} is not polling for commands')
        self._next_command_name[slot] = names[0] + 1
        self._last_command_id = command_id

    def units(self, player, client=0, timeout=60):
        """A player's units, listed by the library: [{id, type, x, y, life, order}]."""
        return self.finish(self.units_later(player, client), timeout)

    def units_later(self, player, client=0):
        """units() without waiting: a Pending whose result() is the list."""
        before = len(self.events('unit', client))
        self.cmd(player, '.units')

        def lines():
            return self.events('unit', client)[before:]

        return Pending(f"player {player}'s unit list",
                       lambda: any(line.endswith(f'p{player} end') for line in lines()),
                       lambda: [unit for unit in map(trace.parse_unit, lines()) if unit and unit['player'] == player])

    def order(self, player, unit, name, *args):
        """order(0, id, 'move', x, y), order(0, id, 'stop'), order(0, id, 'attack', target_id)."""
        self.cmd(player, ' '.join(['.order', str(unit), name, *map(str, args)]))

    def build(self, player, builder, unit_type, x, y):
        self.cmd(player, f'.build {builder} {unit_type} {x} {y}')

    def upgrade(self, player, unit, unit_type):
        self.cmd(player, f'.upgrade {unit} {unit_type}')

    def create(self, player, unit_type, x, y, count=1, life=None, frozen=False, rooted=False, timeout=15):
        """Creates units for a player (a creep player, say) and returns them: [{id, type, x, y}].
        Life and freezing are set as they are made, before anything can shoot at them."""
        return self.finish(self.create_later(player, unit_type, x, y, count, life, frozen, rooted), timeout)

    def create_later(self, player, unit_type, x, y, count=1, life=None, frozen=False, rooted=False):
        """create() without waiting: a Pending whose result() is the units made. Several may be
        under way at once, for one player or several: each request is tagged, and takes only its
        own units."""
        before = len(self.events('created'))
        self._create_tags += 1
        tag = f'c{self._create_tags}'
        options = (f' life={life}' if life else '') + (' frozen' if frozen else '') + (' rooted' if rooted else '')
        self.cmd(player, f'.create {unit_type} {x} {y} {count}{options} tag={tag}')
        return Pending(f'{count} {unit_type} to be created',
                       lambda: len(self._new_created(before, player, tag)) >= count,
                       lambda: self._new_created(before, player, tag)[:count])

    def _new_created(self, before, player, tag):
        return [c for c in map(trace.parse_created, self.events('created')[before:])
                if c and c['player'] == player and c['tag'] == tag]

    def inspect(self, unit, *abilities, timeout=15):
        """A unit right now, any owner: type, owner, life, max_life, mana, damage_min/max, cd, range,
        armor, speed, and the level of each ability or buff asked for (0 without it)."""
        return self.finish(self.inspect_later(unit, *abilities), timeout)

    def inspect_later(self, unit, *abilities):
        """inspect() without waiting: a Pending whose result() is the unit's fields."""
        before = len(self.events('inspect'))
        self.cmd(0, ' '.join(['.inspect', str(unit), *abilities]))

        def found():
            return next((line for line in self.events('inspect')[before:] if f'id={unit} ' in line), None)

        return Pending(f'unit {unit} to be inspected', lambda: found() is not None, lambda: trace.parse_fields(found()))

    def beat_after(self, client=0):
        """A Pending for the first heartbeat written after this call: game state as of now, not a
        second ago."""
        first = self.beat(client)
        start = first['tick'] if first else -1

        def newer():
            beat = self.beat(client)
            return beat is not None and beat['tick'] > start

        return Pending('a fresh heartbeat', newer, lambda: self.beat(client))

    def finish(self, pending, timeout=15):
        """Waits for a Pending and returns its result; fails the test when it does not come."""
        self._wait(pending.ready, timeout, pending.what)
        return pending.result()

    def remove(self, player, unit):
        """Takes one of the player's units out of the game, with no death."""
        self.cmd(player, f'.remove {unit}')

    def watch(self, player):
        """Traces every hit on the player's units from now on; read them back with hits()."""
        self.cmd(player, '.watch')

    def watch_casts(self, player):
        """Traces every spell the player's units cast from now on; read them back with casts()."""
        self.cmd(player, '.casts')

    def casts(self, client=0):
        """Every traced cast: [{src, srctype, ability, dst}]."""
        return [trace.parse_fields(line) for line in self.events('cast', client)]

    def hits(self, client=0):
        """Every traced hit: [{src, srctype, dst, amount, raw, atk, attack}]; raw is the amount
        before the target's armor."""
        return [trace.parse_fields(line) for line in self.events('hit', client)]

    # --- reading -----------------------------------------------------------------------------------

    def trace(self, client=0):
        return trace.read(self.folders, self.client_slots[client])

    def beat(self, client=0):
        """The newest heartbeat of a client: game state as of the last whole second."""
        return trace.last_beat(self.trace(client))

    def events(self, kind, client=0):
        """Traced lines of one category: slop, unit, order, and whatever the map notes."""
        return trace.of_kind(self.trace(client), kind)

    def wait_for(self, what, predicate, timeout=30, client=0):
        """Waits until predicate(newest beat) holds; fails the test when it never does."""
        self._need_library()
        return self._wait(lambda: (lambda b: b is not None and predicate(b))(self.beat(client)), timeout, what)

    def wait(self, what, condition, timeout=30):
        return self._wait(condition, timeout, what)

    # --- the checks every test gets ------------------------------------------------------------------

    def check_in_step(self):
        """Fails when the host saw a desync, or when the clients' traces differ (handle ids aside)."""
        # The solo offline mode has no network host, so no host.log to scan for desyncs.
        host_log = self.artifacts / 'host.log'
        log = host_log.read_text(errors='replace') if host_log.exists() else ''
        if 'DESYNC' in log:
            raise TestFailed(f'the host saw {log.count("DESYNC")} desync(s); see {host_log}')
        if not self.library or self.config.clients < 2:
            return
        # Handle ids are left out: local-only code (UI frames, effects one player sees) makes and
        # frees handles on one client and not the other, which is no divergence - the host's
        # checksum comparison above agrees with that
        traces = [[trace.without_handles(line) for line in self.trace(i)] for i in range(self.config.clients)]
        for index in range(min(len(t) for t in traces)):
            if len({t[index] for t in traces}) > 1:
                raise TestFailed(f'the clients parted at trace line {index + 1}: '
                                 + ' | '.join(t[index][:80] for t in traces))

    def screenshot(self, client=0):
        """One client's window as a PNG file, captured by window id (needs yabai to find it)."""
        pid = self.client_pids[client]
        windows = json.loads(subprocess.run(['yabai', '-m', 'query', '--windows'], capture_output=True, text=True).stdout or '[]')
        window = next((w for w in windows if w.get('pid') == pid), None)
        if window is None:
            raise TestFailed(f'no window found for client {client} (is yabai installed?)')
        path = self.artifacts / f'screenshot-client{client + 1}-{int(time.time())}.png'
        if subprocess.run(['screencapture', '-x', '-o', '-l', str(window['id']), str(path)]).returncode:
            raise TestFailed('could not capture the window')
        return path

    # --- plumbing ----------------------------------------------------------------------------------

    def _need_library(self):
        if not self.library:
            raise NeedsLibrary('this needs the map library, which is only in Lua maps with library.inject on')

    def _wait(self, condition, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if condition():
                    return True
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(1)
        raise TestFailed(f'timed out after {timeout}s waiting for {what}')

    def _ensure_activator(self):
        """slop-activator running in the game's prefix (or on Windows): one serves every game, and
        one already running is kept."""
        config = self.config
        if subprocess.run(['pgrep', '-f', re.escape(config.activator.name)], capture_output=True).returncode == 0:
            return
        if not config.activator.exists():
            raise RuntimeError(f'no slop-activator at {config.activator}: build it (activator/) or download a release')
        log = open(self.artifacts / 'activator.log', 'w')
        subprocess.Popen([*config.launcher, str(config.activator)], stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
        self.started_activator = True

    def _instance_files(self):
        folder = self.config.activator_dir
        return set(folder.glob('*.json')) if self.config.windows_build and folder.is_dir() else set()

    def _start_bridge(self, index, known, timeout=180):
        """Waits for slop-activator to find the new game's menus, then starts the bridge that stands
        in for our page there."""
        found = []

        def new_game():
            found[:] = sorted(self._instance_files() - known)
            return bool(found)

        self._wait(new_game, timeout, f"client {index + 1}'s menus (slop-activator's instance file)")
        log = open(self.artifacts / f'bridge-{index + 1}.log', 'w')
        subprocess.Popen([sys.executable, str(BRIDGE), str(found[0]), self.config.server], stdout=log,
                         stderr=subprocess.STDOUT, start_new_session=True)

    def _client_pid(self, number):
        if self.config.windows_build:
            # Under Wine the menus' socket belongs to wineserver: the newest game process instead
            out = subprocess.run(['pgrep', '-n', '-f', '^' + re.escape(str(self.config.game))],
                                 capture_output=True, text=True).stdout
            return int(out.split()[0])
        port = self.server.port_of(number)
        out = subprocess.run(['lsof', '-ti', f'tcp:{port}', '-sTCP:LISTEN'], capture_output=True, text=True).stdout
        return int(out.split()[0])
