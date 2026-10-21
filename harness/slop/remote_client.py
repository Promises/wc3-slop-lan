"""Join ONE Warcraft III client on THIS machine to a slop host on ANOTHER machine (3.0.1 Method A).

The desync harness compares the two clients' library traces, but two clients cannot both run their
Lua loop on one Mac: only the frontmost window renders and ticks triggers, so the background client
inits its library then never beats again (its engine keeps sending keepalives). Each client must be
frontmost on its own machine. So a cross-machine desync run is:

  - the HOSTING machine runs the normal Session with local_clients < clients: it hosts, launches and
    joins the local client(s), SEATS the remote one(s) without launching them, and mirrors their
    library trace into its folders[] for check_in_step;
  - THIS machine runs remote_client.join: it launches one client and joins it to the remote host.

The host's LAN IP, game port and GameInfo packet are supplied, because loop.host_gameinfo's LAN
search is loopback-only and does not reach across machines. macOS 3.0.1 only (Method A): the client
joins from the Battle.net login screen with 0 saved accounts; lldb injects the TCP shim pointed at
the remote host, drives JoinGame, and detaches once seated (detach-after-join). The client then
stays up and plays, writing slop-trace-p<slot>-*.txt into its CustomMapData for the host to mirror.

The map must already be staged in this client's home (the SAME injected build the host serves, or
MapCheck fails): the orchestration copies the host's staged map here before calling join().
"""
import os
import re
import subprocess
import time
import types

from . import offline_301, webui
from .config import Config


def _client_pid(server, number):
    """The WC3 process behind web UI instance `number` (macOS): the process LISTENing on its page's
    port. Mirrors Session._client_pid's macOS branch."""
    port = server.port_of(number)
    out = subprocess.run(['lsof', '-ti', f'tcp:{port}', '-sTCP:LISTEN'], capture_output=True, text=True).stdout
    if not out.split():
        raise RuntimeError(f'no process is LISTENing on the client page port {port}')
    return int(out.split()[0])


def join(config: Config, host_ip, host_port, gameinfo_hex, artifacts, log=print, settle=15):
    """Launch one client and join it to the remote slop host at host_ip:host_port (GameInfo supplied
    as hex). Returns the client's WC3 pid, left running and playing. `artifacts` is a local dir for
    this launcher's web UI log and the Method-A signal files."""
    if config.windows_build or config.build_line != '3.0.1':
        raise RuntimeError('remote_client.join is the macOS 3.0.1 Method-A joiner only')
    artifacts.mkdir(parents=True, exist_ok=True)
    running = subprocess.run(['pgrep', '-f', re.escape(str(config.game))], capture_output=True, text=True).stdout.split()
    if running:
        raise RuntimeError(f'Warcraft III is already running (pid {", ".join(running)}): close it first')

    server = webui.Server(config.server)
    server.ensure(artifacts / 'remote-webui.log')
    webui.install_page(config.webui_dir, config.server)
    server.reset()

    home = config.home_for(0)
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, HOME=str(home), CFFIXED_USER_HOME=str(home))
    client = subprocess.Popen(config.launch, env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    log(f'client up (pid {client.pid}); joining host {host_ip}:{host_port}')

    end = time.time() + 90
    while time.time() < end and server.checked_in() < 1:
        time.sleep(0.5)
    if server.checked_in() < 1:
        raise RuntimeError('the client never checked in to the web UI')

    # Same 3.0.1 pre-steps as Session._play: create the LOOP provider and raise its game-list
    # capacity before the inject lists the host.
    server.command(1, 'raw', message='InitializeLocalNetProvider', payload={})
    server.command(1, 'raw', message='SendGameListing', payload={})
    pid = _client_pid(server, 1)

    # Detach the INSTANT the host seats this client (its own webui reports a lobby), NOT after a fixed
    # settle. Lingering attached+holding through the post-join window is what gets a client yanked by
    # the auto-sign-in: in a cross-machine LAN, red (detached on seating) survived a 97 s lobby while
    # blue (held ~15 s) was pulled to LOGIN_DOORS 3 s after joining — and single-machine clients, which
    # detach on seating via method_a_join's host.log check, always stayed. This machine has no host.log,
    # so seating is read from the page: GameLobbySetup populates state.lobby. `settle` is only a fallback
    # so a join whose lobby never shows still detaches rather than holding forever.
    fallback = [None]
    def seated():
        if fallback[0] is None:
            fallback[0] = time.time() + settle
        try:
            if any((e.get('state') or {}).get('lobby') for e in server.instances().values()):
                return True
        except Exception:
            pass
        return time.time() >= fallback[0]

    ctx = types.SimpleNamespace(artifacts=artifacts, server=server, methoda_holds=[])
    offline_301.method_a_join(ctx, 1, pid, bytes.fromhex(gameinfo_hex), ip=host_ip, port=host_port,
                              confirm_seated=seated)
    log(f'joined and detached; client (pid {pid}) left running')
    return pid


def main():
    import argparse
    import pathlib
    from .config import load
    parser = argparse.ArgumentParser(description='Join one client to a slop host on another machine (3.0.1 Method A)')
    parser.add_argument('--host-ip', required=True, help="the hosting machine's LAN IP")
    parser.add_argument('--host-port', type=int, required=True, help="the host's game port (from its host.log)")
    parser.add_argument('--gameinfo', required=True, help="the host's GameInfo packet, hex (from loop.host_gameinfo on the host)")
    parser.add_argument('-c', '--config', help='a slop.toml (else the default map)')
    parser.add_argument('--map', help='a folder under maps/')
    parser.add_argument('--artifacts', help='local dir for logs + signal files (default: a timestamped runs/ dir)')
    args = parser.parse_args()
    config = load(args.config, args.map)
    artifacts = pathlib.Path(args.artifacts) if args.artifacts else config.runs / f"remote-{time.strftime('%Y%m%d-%H%M%S')}"
    pid = join(config, args.host_ip, args.host_port, args.gameinfo, artifacts)
    print(f'REMOTE_CLIENT_PID={pid}')


if __name__ == '__main__':
    main()
