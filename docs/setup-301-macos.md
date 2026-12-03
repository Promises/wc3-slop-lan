# Warcraft III 3.0.1 on macOS: two clients on one Mac (Method A)

This sets up a two-client LAN test of **Warcraft III 3.0.1.24371** on one Mac, from a fresh
clone. 3.0.1 has no LAN provider and no offline menus, so the 3.0.0 route
([getting-started.md](getting-started.md)) doesn't work there; Method A is the route that does.

## What Method A does

Each client is started with `-editor` and sits at the login screen. The harness then:

1. **Attaches `lldb` to the client and keeps it attached.** 3.0.1 starts a Battle.net sign-in by
   itself about 11 s after launch. While `lldb` holds the process, that sign-in never completes,
   and with no saved account it has nothing to sign in with.
2. **Puts a TCP shim into the client's LOOP provider.** The game's local ("LOOP") provider gets
   a copy of its vtable whose connect slot points at a small shim. The shim's 80 bytes are
   copied from a 3.0.0.24268 binary and relinked to 3.0.1's own functions. The host's game is
   then listed in that provider, and the client joins it by id, so the join dials the host over
   TCP.
3. **Guards the start of the game.** Breakpoints at a few known addresses do two things. They
   keep the second client from latching its clock at the first step. They also stamp the
   game's provider tag as networked (`TCPN`) when the map loads, so each client sends its
   actions to the host and the game runs as a real LAN game. Once both clients run, `lldb`
   detaches by itself.

The harness **never touches Battle.net credentials**. It doesn't type into, click on or read a
sign-in screen. If an authentication screen appears where none should be, it stops.

## Requirements

- **macOS on Apple Silicon or Intel.** The game is an x86_64 binary; on Apple Silicon it runs
  under Rosetta. Tested on Apple Silicon.
- **Warcraft III 3.0.1.24371**, the macOS build, in `/Applications/Warcraft III` (or set the
  paths in `configuration.toml`). The driver checks the binary's UUID and refuses any other build.
- **A Warcraft III 3.0.0.24268 macOS binary**, for the shim:
  `.../Warcraft III.app/Contents/MacOS/Warcraft III` from a 3.0.0.24268 install. **You supply
  your own.** It is Blizzard's code, so this repository can't ship it. Only 80 bytes are read
  from it, and nothing is run from it. Keep it anywhere outside the 3.0.1 install.
- **No saved Battle.net account in the game.** With none, the client's automatic sign-in has
  nothing to sign in with.
- **Xcode command line tools** (`xcode-select --install`), for `lldb`, `codesign`, `dwarfdump`
  and the compilers. `lldb` must be allowed to attach to the game: `sudo DevToolsSecurity -enable`,
  and **the game re-signed** (below).
- **Python 3.11 or later** for the harness, which uses only the standard library. macOS's own
  `/usr/bin/python3` (3.9) is too old for it. The `lldb` side runs inside `lldb`'s own Python
  (3.9 with Xcode's tools), which is fine for that side.
- **Rust** ([rustup.rs](https://rustup.rs)) and **CMake** (`brew install cmake`), to build the
  host.
- **Write access to the game's `_retail_/webui` folder.** The harness installs its page there.

## Setup

### 1. Check the game's build

```sh
GAME="/Applications/Warcraft III/_retail_/x86_64/Warcraft III.app"
/usr/libexec/PlistBuddy -c "Print :CFBundleVersion" "$GAME/Contents/Info.plist"   # 3.0.1.24371
dwarfdump --uuid "$GAME/Contents/MacOS/Warcraft III"
# UUID: 33F72782-9152-3526-A9BB-6A8293C0D5DC (x86_64)   <- the one the driver checks
```

Run the same two lines on the 3.0.0 app; its `CFBundleVersion` must be `3.0.0.24268`.

### 2. Let `lldb` attach: re-sign the 3.0.1 app

A stock install carries Blizzard's signature, under Blizzard's team, without the
`com.apple.security.get-task-allow` entitlement. Without that entitlement `lldb` can't attach,
and Method A can't start. Re-sign the app ad hoc with the entitlement:

```sh
cat > get-task-allow.plist <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.get-task-allow</key>
    <true/>
</dict>
</plist>
EOF
codesign --force --sign - --entitlements get-task-allow.plist "$GAME"
```

Check it:

```sh
codesign -dv --entitlements - "$GAME"
# Signature=adhoc, TeamIdentifier=not set, and a line: [Key] com.apple.security.get-task-allow
codesign --verify --strict "$GAME"   # no output: valid
```

- This re-signs only the app's own code. Its frameworks keep Blizzard's signatures, which is how
  the tested machines run.
- **Redo it after every game update.** An update, or the Battle.net launcher's "Scan and
  Repair", puts Blizzard's signature back.
- The 3.0.0 binary is only read as a file, so it needs no re-signing.
- If you'd rather not change the installed app, copy it first (`ditto`) and point `[game] binary`
  at the copy.

### 3. Python, Rust and the host

```sh
brew install python@3.13 cmake          # or any Python 3.11+ (e.g. `uv python install 3.13`)
python3 --version                       # 3.11 or later: ./slop runs on `python3`
curl https://sh.rustup.rs -sSf | sh     # if cargo is missing
git clone git@github.com:Promises/wc3-slop-lan.git
cd wc3-slop-lan
(cd host && cargo build)

# 4. the 3.0.0.24268 binary for the shim (or set [game] shim_source in configuration.toml)
export WC3_300_MACOS="/path/to/WarcraftIII-3.0.0/Warcraft III/_retail_/x86_64/Warcraft III.app/Contents/MacOS/Warcraft III"

./slop check
```

`./slop check` changes nothing and lists anything missing. That includes the game, its webui
and data folders, the host, `lldb` and, for two 3.0.1 clients, the 3.0.0 binary.

### Config keys

The machine's settings go in `configuration.toml` (copy `configuration.example.toml`; git ignores
it). See [config.md](config.md) for every key. The ones that matter here:

| key | default | what it is |
|---|---|---|
| `[game] binary` | `/Applications/Warcraft III/.../MacOS/Warcraft III` | the 3.0.1 game |
| `[game] webui` | `/Applications/Warcraft III/_retail_/webui` | where the harness's page goes |
| `[game] data` | `~/Library/Application Support/Blizzard/Warcraft III` | Maps, CustomMapData |
| `[game] second_home` | `.slop/client-2` | the second client's own home folder |
| `[game] args` | `-editor -launch -windowmode windowed -nowfpause` | keep `-editor` |
| `[game] shim_source` | `${WC3_300_MACOS:-}` | the 3.0.0.24268 binary for the shim |

If `shim_source` is empty or wrong, a two-client 3.0.1 run stops before launching anything, and
says which setting to fix.

## A two-player LAN test on one Mac

```sh
./slop test any-map
```

`maps/any-map` plays a small melee map on two clients through the host, with the host hidden.
It checks every tick that they agree, and that the map library's heartbeat runs. Each test:

1. starts the web UI server;
2. launches two clients (the second with its own home folder);
3. attaches `lldb` to each, and joins it to the host by Method A;
4. guards the start of the game;
5. runs the test;
6. checks for desyncs;
7. stops everything it started.

Expect two to three minutes per test. Artifacts go to `maps/any-map/.slop/<time>-<test>/`:
- `host.log`;
- each client's `methoda-<n>.log`, the `lldb` side (attach, shim, listing, start guard,
  detach);
- the trace.

`./slop up any-map` brings the same game up for playing along by hand.

### Optional settings (environment)

| variable | what it does |
|---|---|
| `SLOP_START_TIMEOUT` | seconds a start may take (default 900). A start whose `lldb` guard failed is retried, up to 3 starts. |
| `SLOP_STAMP_AT_LOAD=0` | stamp the provider tag at the first tick instead of at the map's load (older behaviour) |
| `SLOP_FRAME_LOG=1` | a diagnostic: each client logs every frame and every action it sends, into `SLOP_WATCH_DIR/frames-<pid>.txt` |
| `SLOP_SLOT_LOG=N` | a diagnostic: each client logs every object birth and release until birth tag N (`SLOP_SLOT_STACK=1`: with return addresses) |
| `SLOP_WATCH_DIR` | where those logs go (default `/tmp`) |

### Playing back a replay

A `slop.toml` with `[replay] file = "<game>.w3g"` and `clients.count = 1` plays a 3.0.1 replay
in one client, held at the login screen the same way. There is no host and no lobby, and the
replay's map must be the config's `[map] file`.
- `SLOP_REPLAY_DETACH=1` lets `lldb` go once the game is on.
- The slot log works there too.

## Known limits

- **Only 3.0.1.24371.** Every address the driver uses is that build's. Another build is refused,
  and porting means finding those addresses again ([porting.md](porting.md)).
- **Two clients, or one for a replay.** The one-client solo mode stays refused on 3.0.1: it would
  need an offline override that isn't known.
- **`lldb` is attached through the lobby and the load.** Under Rosetta that slows a big map's load.
- **The start guard fails now and then.** Under Rosetta it fails about once in seven starts. That
  start is retried, but a run can still fail on it.
- **Clients that take input need their windows clear.** Another app's window over a client takes
  the clicks on the game's UI there. Tests with no input don't mind.
- **Cross-machine runs** (`harness/slop/remote_client.py`) exist but aren't covered here.
- **The Windows 3.0.1 build** isn't covered by Method A; see [porting.md](porting.md).
- **Battle.net:** the harness never signs in, and Method A depends on that. The test machine also
  blocks Battle.net's port in its firewall. That isn't required, but it is how this was tested.

## Troubleshooting

Each test's artifacts are in `maps/<map>/.slop/<time>-<test>/`:

| file | what it holds |
|---|---|
| `host.log` | the host: the lobby, who joined, every tick checked, desyncs |
| `methoda-<n>.log` | client n's `lldb` side: attach, provider found, shim, listing, `HELD`, the start guard's lines, `DETACHED` |
| `webui.log` | the page's traffic: screens, `JoinGame`, the game's answers |
| `trace-p<slot>` | the map library's trace (Lua maps) |
| `replay-hold-1.log` | replay mode: the one client's `lldb` side |

The game's own log is `~/Library/Application Support/Blizzard/Warcraft III/Logs/War3Log.txt`
(the second client's is under `.slop/client-2/`).

**A client sits at the sign-in screen.**
- `LOGIN_DOORS` is normal: Method A joins from there while `lldb` holds it.
- `AUTHENTICATION_OVERLAY` means a sign-in is running, and the harness stops. Usual causes:
  - a saved Battle.net account (remove it);
  - `lldb` not attached (`methoda-<n>.log` shows why, usually the signature, step 2);
  - a hold that ended early.

**"no LOOP provider" or a long wait after attaching.** Finding the game's LOOP provider scans the
heap, which takes about 40 s on a live client and may run twice. That is normal; the harness
waits up to 300 s. If it still fails, the page didn't create the provider: see `webui.log` for
`InitializeLocalNetProvider`.

**A desync at the first sync.** The clients didn't send each other's actions.
- Each `methoda-<n>.log` should show `START GUARD: ... provider tag ... -> TCPN`. If one doesn't,
  that client ran its actions locally.
- Check that `lldb` was still attached through the load: `DETACHED` should come only after the
  guard's lines.

**The clock latch (state 6).** `START GUARD: WARNING state 6 (the game paused)` means a client
paused the game at its start. That happens when its window isn't active and the game isn't
networked yet. Stamping at the map's load (the default) prevents it; with `SLOP_STAMP_AT_LOAD=0`
it can come back. Keep `-nowfpause` in `[game] args`.

**A window over the clients.** Another app's window over a client's window takes the clicks on
the game's UI there (the command card, buttons), even a small floating panel. Tests that send
input need the clients' windows clear; tests that don't are not affected.

**"Warcraft III is already running" (a stale run).** The harness won't start while any game
client runs. A run that was cut short can leave its clients, `lldb` and the host behind.

**Killing a stuck run.** First `./slop down`, which stops what the last session saved. What's
left, by hand:

```sh
pkill -9 -f "Warcraft III.app/Contents/MacOS/Warcraft III"   # the clients
pkill -9 -f "lldb --batch -p"                                # Method A's lldb
pkill -9 debugserver                                         # a debugserver a crashed lldb left
pkill -f "wc3-slop-lan host"                                 # the host
pkill -f "harness/webui/server.py"                           # the web UI server
```

- A `debugserver` left behind keeps its client stopped, and even `kill -9` waits for it, so
  kill the `debugserver` first.
- These match every such process on the machine: only use them when no other Warcraft III or
  debugging session of yours is running.

