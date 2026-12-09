"""Windows display, image and video operations for Lilypad. Rectangles are x, y, w, h in physical pixels."""

import ctypes as C
import json
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from ctypes import wintypes as W
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageGrab

_user = C.WinDLL("user32", use_last_error=True)
_dwm = C.WinDLL("dwmapi", use_last_error=True)
_kernel = C.WinDLL("kernel32", use_last_error=True)
_here = Path(__file__).resolve().parent
_monitor_cb = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)
_window_cb = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)


def _function(dll, name, result, *arguments):
    func = getattr(dll, name)
    func.restype, func.argtypes = result, arguments
    return func


class _MonitorInfo(C.Structure):
    _fields_ = [
        ("size", W.DWORD),
        ("monitor", W.RECT),
        ("work", W.RECT),
        ("flags", W.DWORD),
        ("device", W.WCHAR * 32),
    ]


_cursor = _function(_user, "GetCursorPos", W.BOOL, C.POINTER(W.POINT))
_enum_monitors = _function(
    _user,
    "EnumDisplayMonitors",
    W.BOOL,
    W.HDC,
    C.POINTER(W.RECT),
    _monitor_cb,
    W.LPARAM,
)
_monitor_from_point = _function(_user, "MonitorFromPoint", W.HANDLE, W.POINT, W.DWORD)
_monitor_info = _function(
    _user, "GetMonitorInfoW", W.BOOL, W.HANDLE, C.POINTER(_MonitorInfo)
)
_enum_windows = _function(_user, "EnumWindows", W.BOOL, _window_cb, W.LPARAM)
_visible = _function(_user, "IsWindowVisible", W.BOOL, W.HWND)
_iconic = _function(_user, "IsIconic", W.BOOL, W.HWND)
_window_class = _function(_user, "GetClassNameW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
_window_rect = _function(_user, "GetWindowRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
_window_attribute = _function(
    _dwm, "DwmGetWindowAttribute", C.c_long, W.HWND, W.DWORD, C.c_void_p, W.DWORD
)
_flush = _function(_dwm, "DwmFlush", C.c_long)


def enable_dpi_awareness():
    """Call before creating the Qt application. Coordinates then agree with physical capture pixels."""
    try:
        _function(_user, "SetProcessDpiAwarenessContext", W.BOOL, W.HANDLE)(-4)
    except AttributeError:
        _user.SetProcessDPIAware()


def cursor_position():
    point = W.POINT()
    if not _cursor(C.byref(point)):
        raise C.WinError(C.get_last_error())
    return point.x, point.y


def _display(handle):
    info = _MonitorInfo()
    info.size = C.sizeof(info)
    if not _monitor_info(handle, C.byref(info)):
        raise C.WinError(C.get_last_error())
    r = info.monitor
    return info.device, (r.left, r.top, r.right - r.left, r.bottom - r.top)


def monitor_map():
    displays = {}
    handles = []

    @_monitor_cb
    def collect(handle, dc, rectangle, data):
        handles.append(handle)
        return True

    if not _enum_monitors(None, None, collect, 0):
        raise C.WinError(C.get_last_error())
    for handle in handles:
        name, bounds = _display(handle)
        displays[name] = bounds
    return displays


def monitor_at_cursor():
    return _display(_monitor_from_point(W.POINT(*cursor_position()), 2))[1]


def monitor_for_qscreen(screen):
    displays = monitor_map()
    if screen.name() in displays:
        return displays[screen.name()]
    # Qt uses the EDID model name on some Windows displays. Qt scales the screen's
    # size to logical pixels, while keeping its native origin in the virtual desktop.
    geometry = screen.geometry()
    for bounds in displays.values():
        if bounds[:2] == (geometry.x(), geometry.y()):
            return bounds
    raise ValueError(f"Display {screen.name()} is no longer connected.")


def _box(rect):
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        raise ValueError("Choose a non-empty screen region.")
    return x, y, x + w, y + h


def freeze(bounds):
    _flush()
    return ImageGrab.grab(
        bbox=_box(bounds), include_layered_windows=True, all_screens=True
    )


def crop(image, local_rect):
    left, top, right, bottom = _box(local_rect)
    if left < 0 or top < 0 or right > image.width or bottom > image.height:
        raise ValueError("The selected area is outside the frozen image.")
    return image.crop((left, top, right, bottom))


def window_entries(bounds):
    """Topmost first, (native window handle, monitor-local clipped rectangle)."""
    x, y, right, bottom = _box(bounds)
    entries = []

    @_window_cb
    def visit(hwnd, data):
        if not _visible(hwnd) or _iconic(hwnd):
            return True
        name = C.create_unicode_buffer(256)
        _window_class(hwnd, name, len(name))
        if name.value in {"Progman", "WorkerW", "tooltips_class32"}:
            return True
        cloaked = W.DWORD()
        if (
            _window_attribute(hwnd, 14, C.byref(cloaked), C.sizeof(cloaked)) == 0
            and cloaked.value
        ):
            return True
        frame = W.RECT()
        if _window_attribute(
            hwnd, 9, C.byref(frame), C.sizeof(frame)
        ) != 0 and not _window_rect(hwnd, C.byref(frame)):
            return True
        left, top = max(x, frame.left), max(y, frame.top)
        w, h = min(right, frame.right) - left, min(bottom, frame.bottom) - top
        if w > 1 and h > 1:
            entries.append((hwnd, [left - x, top - y, w, h]))
        return True

    if not _enum_windows(visit, 0):
        raise C.WinError(C.get_last_error())
    return entries


def capture_window(hwnd):
    """Grab the selected window itself. Pillow's native window capture requires Pillow >= 11.2.1."""
    if not hwnd or not _visible(hwnd) or _iconic(hwnd):
        raise ValueError("The selected window is no longer visible.")
    return ImageGrab.grab(window=hwnd)


def detect_regions(image):
    """Feed the upstream connected-component detector a raw RGB frame through its Windows stdin adapter."""
    helper = _here / "bin" / "lilypad-regions.exe"
    # Work at native resolution up to the Windows pipe adapter's allocation limits.
    scale = min(
        1.0,
        math.sqrt(8_000_000 / (image.width * image.height)),
        32768 / image.width,
        32768 / image.height,
    )
    width, height = max(1, int(image.width * scale)), max(1, int(image.height * scale))
    sample = (
        image
        if (width, height) == image.size
        else image.resize((width, height), Image.Resampling.NEAREST)
    )
    pixels = (
        sample.tobytes() if sample.mode == "RGB" else sample.convert("RGB").tobytes()
    )
    out = subprocess.run(
        [helper, str(width), str(height)],
        input=pixels,
        capture_output=True,
        check=True,
        timeout=8,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    result = []
    for x, y, w, h in json.loads(out.stdout):
        left, top = round(x * image.width / width), round(y * image.height / height)
        right, bottom = (
            round((x + w) * image.width / width),
            round((y + h) * image.height / height),
        )
        result.append([left, top, right - left, bottom - top])
    return result


def ffmpeg_path():
    """Use a bundled encoder, installed FFmpeg, or the build installed by ShareX."""
    candidates = [_here / "bin" / "ffmpeg.exe"]
    executable = shutil.which("ffmpeg.exe")
    if executable:
        candidates.append(Path(executable))
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(variable):
            candidates.append(Path(os.environ[variable]) / "ShareX" / "ffmpeg.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    raise FileNotFoundError("Recording needs Windows FFmpeg with gdigrab and libx264.")


class _BasicLimits(C.Structure):
    _fields_ = [
        ("process_time", C.c_longlong),
        ("job_time", C.c_longlong),
        ("flags", W.DWORD),
        ("min_set", C.c_size_t),
        ("max_set", C.c_size_t),
        ("active", W.DWORD),
        ("affinity", C.c_size_t),
        ("priority", W.DWORD),
        ("schedule", W.DWORD),
    ]


class _ExtendedLimits(C.Structure):
    _fields_ = [
        ("basic", _BasicLimits),
        ("io_counts", C.c_ulonglong * 6),
        ("memory", C.c_size_t * 4),
    ]


_create_job = _function(_kernel, "CreateJobObjectW", W.HANDLE, C.c_void_p, W.LPCWSTR)
_configure_job = _function(
    _kernel, "SetInformationJobObject", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD
)
_assign_job = _function(_kernel, "AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
_open_process = _function(_kernel, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
_close = _function(_kernel, "CloseHandle", W.BOOL, W.HANDLE)


class Recorder:
    def __init__(self, bounds, video_directory, fps=30):
        x, y, w, h = bounds
        w, h = w - w % 2, h - h % 2
        fps = int(fps)
        if min(w, h) < 2 or not 1 <= fps <= 120:
            raise ValueError(
                "Choose at least two screen pixels per side and a frame rate from 1 to 120."
            )
        if not any(
            x >= mx and y >= my and x + w <= mx + mw and y + h <= my + mh
            for mx, my, mw, mh in monitor_map().values()
        ):
            raise ValueError("Choose a recording area within a connected display.")
        encoder = ffmpeg_path()
        directory = Path(video_directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / (
            "Screen Recording "
            + datetime.now().strftime("%Y-%m-%d at %H.%M.%S")
            + "-"
            + uuid.uuid4().hex[:8]
            + ".mp4"
        )
        self.partial = self.path.with_suffix(".partial.mp4")
        self.proc = None
        self.job = None
        self.saved = False
        self.log = tempfile.TemporaryFile()
        try:
            self.job = _create_job(None, None)
            limits = _ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self.job or not _configure_job(
                self.job, 9, C.byref(limits), C.sizeof(limits)
            ):
                raise C.WinError(C.get_last_error())
            command = [
                encoder,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostats",
                "-n",
                "-f",
                "gdigrab",
                "-framerate",
                str(fps),
                "-offset_x",
                str(x),
                "-offset_y",
                str(y),
                "-video_size",
                f"{w}x{h}",
                "-draw_mouse",
                "1",
                "-i",
                "desktop",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-threads",
                "4",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-g",
                str(fps),
                "-movflags",
                "+frag_keyframe+empty_moov+default_base_moof",
                str(self.partial),
            ]
            self.proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=self.log,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            handle = _open_process(
                0x101, False, self.proc.pid
            )  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            if not handle:
                raise C.WinError(C.get_last_error())
            try:
                if not _assign_job(self.job, handle):
                    raise C.WinError(C.get_last_error())
            finally:
                _close(handle)
            try:
                self.proc.wait(0.15)
            except subprocess.TimeoutExpired:
                return
            raise self._error()
        except BaseException:
            self._release()
            raise

    @property
    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    def _error(self):
        self.log.seek(0)
        message = self.log.read().decode("utf-8", "replace").strip()[-600:]
        if self.partial.is_file() and self.partial.stat().st_size:
            message += f"\nPartial recording: {self.partial}"
        return RuntimeError("FFmpeg could not finish recording. " + message)

    def _release(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait()
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            self.proc = None
        if self.job:
            _close(self.job)
            self.job = None
        self.log.close()
        if self.partial.is_file() and self.partial.stat().st_size == 0:
            self.partial.unlink(missing_ok=True)

    def stop(self):
        if self.saved:
            return self.path
        if self.proc is None:
            raise RuntimeError("The recorder is already closed.")
        try:
            if self.is_running:
                try:
                    self.proc.stdin.write(b"q\n")
                    self.proc.stdin.flush()
                except BrokenPipeError:
                    pass
            try:
                code = self.proc.wait(10)
            except subprocess.TimeoutExpired:
                raise self._error()
            if code or not self.partial.exists() or not self.partial.stat().st_size:
                raise self._error()
            self.partial.rename(self.path)
            self.saved = True
            return self.path
        finally:
            self._release()
