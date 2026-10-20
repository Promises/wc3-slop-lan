"""Offline checks of build/version detection: python3 -m unittest discover harness/tests"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from slop import config, needs_clients  # noqa: E402
from slop import offline_301  # noqa: E402


class _FakeConfig:
    def __init__(self, windows_build, build_line, build_version='x'):
        self.windows_build = windows_build
        self.build_line = build_line
        self.build_version = build_version


class VersionLineTest(unittest.TestCase):
    def test_line_is_the_first_three_parts(self):
        # The fourth part is the build number; the '3.0.x' line picks the LAN path
        self.assertEqual(config.version_line('3.0.0.24268'), '3.0.0')
        self.assertEqual(config.version_line('3.0.1.24371'), '3.0.1')
        self.assertEqual(config.version_line('3.0.1.24342'), '3.0.1')

    def test_short_and_empty_versions(self):
        self.assertEqual(config.version_line('3.0.1'), '3.0.1')
        self.assertEqual(config.version_line('3.0'), '3.0')  # fewer than three parts: as given
        self.assertIsNone(config.version_line(None))
        self.assertIsNone(config.version_line(''))


class NeedsClientsTest(unittest.TestCase):
    def test_marks_the_client_need_and_the_runner_skip_rule(self):
        @needs_clients(2)
        def test_two(game):
            pass

        def test_one(game):
            pass

        # The decorator records the need; an unmarked test defaults to 1
        self.assertEqual(test_two.clients_needed, 2)
        self.assertEqual(getattr(test_one, 'clients_needed', 1), 1)
        # The runner's rule: skip when fewer clients run than the test needs
        skip = lambda fn, running: running < getattr(fn, 'clients_needed', 1)
        self.assertTrue(skip(test_two, 1))    # two-client test, one running -> skip (the solo mode)
        self.assertFalse(skip(test_two, 2))   # two running -> run
        self.assertFalse(skip(test_one, 1))   # one-client test, one running -> run


class Offline301Test(unittest.TestCase):
    def test_launch_is_blocked_on_3_0_1_until_ready(self):
        # 3.0.1 auto-signs-in (FACT #11124), so the harness refuses to launch until a local override
        self.assertFalse(offline_301.READY, 'READY must stay False until wc3-re wires the override')
        self.assertIsNotNone(offline_301.launch_blocked_reason(_FakeConfig(False, '3.0.1')))
        # 3.0.0 and the Windows build are never blocked by this guard
        self.assertIsNone(offline_301.launch_blocked_reason(_FakeConfig(False, '3.0.0')))
        self.assertIsNone(offline_301.launch_blocked_reason(_FakeConfig(True, None)))

    def test_sign_in_screen_is_detected(self):
        self.assertTrue(offline_301.signing_in({'LOGIN_DOORS'}))
        self.assertTrue(offline_301.signing_in({'MAIN_MENU', 'AUTHENTICATION_OVERLAY'}))
        self.assertFalse(offline_301.signing_in({'MAIN_MENU', 'GAME_LOBBY'}))

    def test_the_pluggable_steps_refuse_until_wired(self):
        # Both 3.0.1 steps are clear stubs until wc3-re delivers; the launch guard stops before them
        with self.assertRaises(NotImplementedError):
            offline_301.reach_offline_menus(None, 1)
        with self.assertRaises(NotImplementedError):
            offline_301.method_a_join(None, 1, 1234, b'')


if __name__ == '__main__':
    unittest.main()
