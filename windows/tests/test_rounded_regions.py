import sys
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture_win import detect_regions


class RoundedRegions(unittest.TestCase):
    def test_antialiased_bubble_and_card(self):
        scale = 4
        image = Image.new("RGB", (800 * scale, 420 * scale), (25, 25, 25))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            (80 * scale, 40 * scale, 720 * scale, 110 * scale),
            radius=18 * scale,
            fill=(37, 37, 37),
        )
        draw.rounded_rectangle(
            (60 * scale, 160 * scale, 740 * scale, 360 * scale),
            radius=18 * scale,
            outline=(34, 34, 34),
            width=6,
        )
        draw.line(
            (60 * scale, 220 * scale, 740 * scale, 220 * scale),
            fill=(34, 34, 34),
            width=4,
        )
        image = image.resize((800, 420), Image.Resampling.LANCZOS)
        boxes = detect_regions(image)
        self.assertTrue(
            any(
                abs(x - 80) < 4
                and abs(y - 40) < 4
                and abs(w - 640) < 5
                and abs(h - 70) < 5
                for x, y, w, h in boxes
            ),
            boxes,
        )
        self.assertTrue(
            any(
                abs(x - 62) < 4
                and abs(y - 162) < 4
                and abs(w - 676) < 6
                and abs(h - 58) < 5
                for x, y, w, h in boxes
            ),
            boxes,
        )


if __name__ == "__main__":
    unittest.main()
