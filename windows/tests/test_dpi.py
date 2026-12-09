"""Regression checks for the same mixed-scale layout used in the picker tests."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from picker_backend import DisplayFrame


class PhysicalPixels(unittest.TestCase):
    def test_same_drag_on_different_monitors(self):
        primary = DisplayFrame((0, 0, 3440, 1440), (2752, 1152), None, [])
        secondary = DisplayFrame((3440, 0, 1680, 1050), (1680, 1050), None, [])
        self.assertEqual(primary.pixels(144, 160, 160, 96), (180, 200, 200, 120))
        self.assertEqual(secondary.pixels(144, 160, 160, 96), (144, 160, 160, 96))

    def test_adjacent_regions_share_one_physical_edge(self):
        display = DisplayFrame((-3440, 0, 3440, 1440), (2752, 1152), None, [])
        first = display.pixels(1, 0, 5, 5)
        second = display.pixels(6, 0, 5, 5)
        self.assertEqual(first[0] + first[2], second[0])


if __name__ == "__main__":
    unittest.main()
