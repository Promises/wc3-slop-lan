"""Offline checks of build/version detection: python3 -m unittest discover harness/tests"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from slop import config, needs_clients  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
