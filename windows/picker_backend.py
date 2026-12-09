"""Connect Lilypad's original file-based QML picker to Windows captures."""

import json
import math
import uuid
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

import capture_win as capture
from PIL import Image
from PySide6.QtWidgets import QSystemTrayIcon


@dataclass
class DisplayFrame:
    bounds: tuple
    logical: tuple
    path: Path
    windows: list

    def pixels(self, x, y, w, h):
        if w < 1 or h < 1:
            raise ValueError("The selection is empty.")
        pw, ph = self.bounds[2:]
        lw, lh = self.logical
        left, right = (max(0, min(pw, round(edge * pw / lw))) for edge in (x, x + w))
        top, bottom = (max(0, min(ph, round(edge * ph / lh))) for edge in (y, y + h))
        if right <= left or bottom <= top:
            raise ValueError("The selection falls outside the monitor.")
        return left, top, right - left, bottom - top

    def matching_window(self, pixels):
        # QML reports rounded logical positions and sizes, not pixel-exact edges.
        scales = [
            physical / logical
            for physical, logical in zip(self.bounds[2:], self.logical)
        ]
        tx, ty = (max(1, math.ceil(s)) for s in scales)
        for hwnd, (x, y, w, h) in self.windows:
            if (
                abs(x - pixels[0]) <= tx
                and abs(y - pixels[1]) <= ty
                and abs(x + w - pixels[0] - pixels[2]) <= tx
                and abs(y + h - pixels[1] - pixels[3]) <= ty
            ):
                return hwnd
        return None


@dataclass
class Pending:
    command: str
    token: str
    reply: Path
    annotated: Path
    displays: dict = field(default_factory=dict)
    files: list = field(default_factory=list)


class CaptureFlow:
    def start_capture(self, cmd):
        screens = self.compat.screens
        if not screens:
            raise RuntimeError("Lilypad could not find a Windows display.")
        bounds = {s.name: capture.monitor_for_qscreen(s.native) for s in screens}
        focused = capture.monitor_at_cursor()
        focus = next(
            (name for name, rect in bounds.items() if rect == focused), screens[0].name
        )
        if cmd == "screen":
            with capture.freeze(bounds[focus]) as image:
                self.save(image, focus)
            return

        token = uuid.uuid4().hex
        pick = Pending(
            cmd,
            token,
            self.runtime / f"selection-{token}",
            self.runtime / f"annotated-{token}.ppm",
        )
        self.pending = pick
        try:
            for screen in screens:
                name = screen.name
                path = self.runtime / f"freeze-{name}.ppm"
                region_file = self.runtime / f"regions-{name}.json"
                pick.files.extend((path, region_file))
                entries = capture.window_entries(bounds[name])
                with capture.freeze(bounds[name]) as image:
                    image.save(path, format="PPM")
                    regions = [] if cmd == "window" else capture.detect_regions(image)
                boxes = {tuple(r) for r in regions}
                boxes.update(tuple(rect) for _, rect in entries)
                if cmd != "window":
                    boxes.add((0, 0, *bounds[name][2:]))
                region_file.write_text(
                    json.dumps(
                        {
                            "regions": sorted(boxes, key=lambda r: (r[2] * r[3], r)),
                            "windows": [rect for _, rect in entries],
                        }
                    ),
                    encoding="utf-8",
                )
                pick.displays[name] = DisplayFrame(
                    bounds[name], (screen.width, screen.height), path, entries
                )
            if cmd == "window":
                self.call("select", [token])
            else:
                self.call(
                    "selectRecord" if cmd == "record" else "selectImage", [token, focus]
                )
            self.timer.start()
        except Exception:
            self.clear_selection()
            raise

    def clear_selection(self):
        pick, self.pending = self.pending, None
        if pick:
            try:
                if self.call("selection") == pick.token:
                    self.call("cancelSelect")
            finally:
                for path in [
                    *pick.files,
                    pick.reply,
                    pick.reply.with_suffix(".tmp"),
                    pick.annotated,
                ]:
                    path.unlink(missing_ok=True)
        if not self.recorder:
            self.timer.stop()

    def tick(self):
        pick = self.pending
        try:
            if pick:
                if pick.reply.is_file():
                    reply = pick.reply.read_text(encoding="utf-8").strip()
                    try:
                        if reply != "cancel":
                            self.finish_pick(pick, reply)
                    finally:
                        self.clear_selection()
                elif self.call("selection") != pick.token:
                    self.clear_selection()
            elif self.recorder:
                if not self.recorder.is_running:
                    self.stop_recording()
            else:
                self.timer.stop()
        except Exception as error:
            if pick and pick.command == "record" and not self.recorder:
                self.call("recordingStopped")
            if self.pending:
                self.clear_selection()
            self.error(error)

    def finish_pick(self, pick, reply):
        fields = reply.split(maxsplit=5)
        if len(fields) < 5 or fields[0] not in pick.displays:
            raise ValueError("Lilypad received an invalid selection.")
        name = fields[0]
        display = pick.displays[name]
        rect = display.pixels(*(int(v) for v in fields[1:5]))
        source = display.path
        if len(fields) == 6:
            if (
                pick.command != "region"
                or Path(fields[5]).resolve() != pick.annotated.resolve()
            ):
                raise ValueError("Unexpected annotated capture path.")
            source = pick.annotated

        if pick.command == "record":
            absolute = (
                display.bounds[0] + rect[0],
                display.bounds[1] + rect[1],
                rect[2],
                rect[3],
            )
            self.recorder = capture.Recorder(
                absolute, self.videos, int(self.common.RECORD_FPS)
            )
            self.record_output = name
            self.call("recordingStarted", [name])
            self.draw.setEnabled(True)
            self.icon.setToolTip("Lilypad · Recording · Ctrl+Shift+5 to stop")
            self.icon.showMessage(
                "Lilypad is recording",
                "Press Ctrl+Shift+5 to stop.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            return
        if pick.command == "window":
            hwnd = display.matching_window(rect)
            if hwnd:
                try:
                    image = capture.capture_window(hwnd)
                except (OSError, ValueError):
                    image = None
                if image is not None:
                    with image:
                        self.save(image, name)
                    return
        with ExitStack() as opened:
            image = opened.enter_context(Image.open(source))
            expected = display.bounds[2:]
            if image.size != expected:
                # Qt's item-grab API rounds logical dimensions before applying DPR.
                if source != pick.annotated or any(
                    abs(a - b) > 1 for a, b in zip(image.size, expected)
                ):
                    raise ValueError("The captured frame has the wrong dimensions.")
                image = opened.enter_context(
                    image.resize(expected, Image.Resampling.NEAREST)
                )
            cropped = opened.enter_context(capture.crop(image, rect))
            self.save(cropped, name)
