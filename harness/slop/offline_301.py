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

# The 3.0.1 local-offline override exists and is implemented below. False blocks every 3.0.1 launch.
READY = False

# Screens/overlays that mean a Battle.net sign-in is on screen. The harness must NEVER type
# credentials or click into one of these; if one appears it stops and says so.
SIGN_IN_SCREENS = frozenset({'LOGIN_DOORS', 'AUTHENTICATION_OVERLAY'})


def launch_blocked_reason(config):
    """Why the harness refuses to launch this build (None = fine to launch). On 3.0.1 without the
    confirmed local-offline override, launching would auto-sign-in (FACT #11124), so it refuses."""
    if config.windows_build:
        return None  # Windows (XPS) is Phase 3; its 3.0.1 offline handling is separate
    if config.build_line == '3.0.1' and not READY:
        return (f'Warcraft III {config.build_version} signs in to Battle.net by itself ~11 s after '
                f'launch (FeatureFlags enableOfflineMode=false, wc3-re FACT #11124), and no local '
                f'offline override is wired yet — so the harness will not launch a client that would '
                f'sign in. Pending wc3-re\'s local-offline override; this is not a bug to work around.')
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


def method_a_join(session, number, pid, gameinfo):
    """PLUGGABLE (wc3-re): the per-client two-client LAN join on 3.0.1 — Method A (FACT #11097).
    Runs AFTER InitializeLocalNetProvider and BEFORE the join. One lldb attach per client:
      (a) get the provider at service slot 0xe,
      (b) AddOrUpdateGame for the host's game (the Oct-9 listing — necessary but NOT sufficient:
          LOOP's NetConnect is in-process only, so listing alone can never join),
      (c) give this provider a vtable copy whose +0x80 points to the 3.0.0 LTCP NetConnect bytes,
          relinked to 24371's parser and TCP connect.
    Addresses come from wc3-re/scripts/loop_lan_sites.py. Open risk: a client's own NetListen is
    in-process, so links TO a client fail — slop's host relaying has to cover that."""
    raise NotImplementedError(
        'two-client Method A join on 3.0.1 is not wired yet (wc3-re FACT #11097): it needs '
        'wc3-re/scripts/loop_lan_sites.py (provider slot 0xe, AddOrUpdateGame, the LTCP NetConnect '
        'vtable relink for 24371). Listing alone (Oct-9 loop_listing.py) can never join.')
