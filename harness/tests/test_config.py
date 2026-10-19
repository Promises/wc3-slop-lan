"""Offline checks of build/version detection: python3 -m unittest discover harness/tests"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from slop import config  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
