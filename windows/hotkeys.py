"""Original Lilypad capture bindings registered on Qt's Windows event thread."""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QTimer

_CTRL_SHIFT = 0x0002 | 0x0004
BINDINGS = (
    ("region", "Capture a region", "Ctrl+Shift+4", _CTRL_SHIFT, ord("4")),
    ("window", "Capture a window", "Ctrl+Shift+Alt+4", _CTRL_SHIFT | 0x0001, ord("4")),
    ("screen", "Capture a screen", "Ctrl+Shift+3", _CTRL_SHIFT, ord("3")),
    ("record", "Start or stop recording", "Ctrl+Shift+5", _CTRL_SHIFT, ord("5")),
)

_user = ctypes.WinDLL("user32", use_last_error=True)
_user.RegisterHotKey.argtypes = [
    wintypes.HWND,
    ctypes.c_int,
    wintypes.UINT,
    wintypes.UINT,
]
_user.RegisterHotKey.restype = wintypes.BOOL
_user.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_user.UnregisterHotKey.restype = wintypes.BOOL


class Hotkeys(QAbstractNativeEventFilter):
    def __init__(self, dispatch):
        super().__init__()
        self.dispatch = dispatch
        self.registered = {}
        for index, (cmd, _, _, modifiers, key) in enumerate(BINDINGS, 1):
            if _user.RegisterHotKey(
                None, index, modifiers | 0x4000, key
            ):  # MOD_NOREPEAT
                self.registered[index] = cmd

    def nativeEventFilter(self, kind, message):
        if bytes(kind) in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam in self.registered:  # WM_HOTKEY
                cmd = self.registered[msg.wParam]
                QTimer.singleShot(0, lambda: self.dispatch([cmd]))
                return True, 0
        return False, 0

    def close(self):
        for index in self.registered:
            _user.UnregisterHotKey(None, index)
        self.registered.clear()
