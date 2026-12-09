"""Windows services used by the Quickshell compatibility QML module."""

import ctypes
import os
import re
from pathlib import Path

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtQml import QmlAttached, QmlElement, QmlUncreatable, QQmlEngine
from shiboken6 import isValid

QML_IMPORT_NAME = "Quickshell.Wayland"
QML_IMPORT_MAJOR_VERSION = 1


def setting(name, kind, initial, changed):
    def get(obj):
        return getattr(obj, "_" + name, initial)

    def set_value(obj, value):
        if get(obj) != value:
            setattr(obj, "_" + name, value)
            obj.changed.emit()

    return Property(kind, get, set_value, notify=changed)


class LayerOptions(QObject):
    changed = Signal()
    namespace = setting("namespace", str, "", changed)
    layer = setting("layer", int, 0, changed)
    keyboardFocus = setting("keyboardFocus", int, 0, changed)
    exclusionMode = setting("exclusionMode", int, 0, changed)
    blurRegion = setting("blurRegion", QObject, None, changed)


@QmlElement
@QmlUncreatable("Attached window properties")
@QmlAttached(LayerOptions)
class WlrLayershell(QObject):
    def qmlAttachedProperties(self, owner):
        return LayerOptions(owner)


@QmlElement
@QmlUncreatable("Attached backdrop properties")
@QmlAttached(LayerOptions)
class BackgroundEffect(QObject):
    def qmlAttachedProperties(self, owner):
        return LayerOptions(owner)


class Screen(QObject):
    changed = Signal()

    def __init__(self, screen, name, parent):
        super().__init__(parent)
        self._name = name
        self._identity = (screen.name(), screen.serialNumber())
        self.bind(screen)

    def bind(self, screen):
        self._native = screen
        QQmlEngine.setObjectOwnership(screen, QQmlEngine.CppOwnership)
        screen.geometryChanged.connect(self.geometry_changed)
        self._index = QGuiApplication.screens().index(screen)
        self._geometry = screen.geometry()

    def geometry_changed(self, geometry):
        self._geometry = geometry
        self.changed.emit()

    @property
    def native(self):
        # Qt can replace QScreen wrappers during a DPI/display refresh.
        if not isValid(self._native):
            screens = [
                s
                for s in QGuiApplication.screens()
                if (s.name(), s.serialNumber()) == self._identity
            ]
            found = next(
                (
                    s
                    for s in screens
                    if s.geometry().topLeft() == self._geometry.topLeft()
                ),
                screens[0] if len(screens) == 1 else None,
            )
            if found is None:
                raise RuntimeError(f"Display {self.name} is no longer connected.")
            self.bind(found)
        return self._native

    name = Property(str, lambda self: self._name, constant=True)
    index = Property(int, lambda self: self._index, notify=changed)
    x = Property(int, lambda self: self._geometry.x(), notify=changed)
    y = Property(int, lambda self: self._geometry.y(), notify=changed)
    width = Property(int, lambda self: self._geometry.width(), notify=changed)
    height = Property(int, lambda self: self._geometry.height(), notify=changed)


_user32 = ctypes.windll.user32
_user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
_user32.GetForegroundWindow.restype = ctypes.c_void_p
_user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_user32.IsWindow.argtypes = [ctypes.c_void_p]


class Compatibility(QObject):
    screensChanged = Signal()
    commandFailed = Signal(str)

    def __init__(self, engine, shell_dir, runtime_base, dispatch):
        super().__init__(engine)
        self._shell = Path(shell_dir).resolve()
        self._base = Path(runtime_base).resolve()
        self._dispatch = dispatch
        self.ipc = None
        self._screens = []
        self._focus = {}
        self._previous = {}
        self.refreshScreens()
        app = QGuiApplication.instance()
        app.screenAdded.connect(self.refreshScreens)
        app.screenRemoved.connect(self.refreshScreens)

    def refreshScreens(self, *args):
        old = list(self._screens)
        used = {s.name.casefold() for s in old}
        self._screens = []
        for index, native in enumerate(QGuiApplication.screens()):
            screen = next(
                (
                    s
                    for s in old
                    if s._native is native
                    or (
                        s._identity == (native.name(), native.serialNumber())
                        and s._geometry.topLeft() == native.geometry().topLeft()
                    )
                ),
                None,
            )
            if screen is None:
                # Output names are single fields in the CLI reply and become filenames.
                base = (
                    re.sub(
                        r"[^\w.-]+", "-", native.name().removeprefix("\\\\.\\")
                    ).strip("-.")
                    or "Display"
                )
                name = base
                suffix = 2
                while name.casefold() in used:
                    name = f"{base}-{suffix}"
                    suffix += 1
                used.add(name.casefold())
                screen = Screen(native, name, self)
            else:
                old.remove(screen)
                if screen._native is not native:
                    screen.bind(native)
                screen._index = index
            self._screens.append(screen)
            screen.changed.emit()
        self.screensChanged.emit()
        for screen in old:
            screen.deleteLater()

    screens = Property(
        "QVariantList", lambda self: self._screens, notify=screensChanged
    )
    shellDir = Property(str, lambda self: self._shell.as_posix(), constant=True)

    @Slot(QObject)
    def setIpc(self, handler):
        self.ipc = handler

    @Slot(str, result=str)
    def env(self, name):
        return (
            self._base.as_posix() if name == "XDG_RUNTIME_DIR" else os.getenv(name, "")
        )

    @Slot(str, result=str)
    def toFileUrl(self, path):
        return QUrl.fromLocalFile(path).toString(QUrl.FullyEncoded)

    def _local_path(self, text):
        if text.startswith("file:"):
            text = QUrl(text).toLocalFile()
        return Path(text)

    @Slot(str, result=str)
    def fileStamp(self, filename):
        try:
            if filename:
                st = self._local_path(filename).stat()
                return f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            pass
        return ""

    @Slot(str, result=str)
    def readText(self, filename):
        try:
            return self._local_path(filename).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return ""

    @Slot("QVariantList")
    def execDetached(self, argv):
        try:
            if len(argv) == 6 and argv[:2] == ["sh", "-c"]:
                path = Path(argv[-1]).resolve()
                if path.parent != self._base / "lilypad" or not re.fullmatch(
                    r"selection-[\w.-]+", path.name
                ):
                    raise ValueError("Invalid selection reply path.")
                temp = path.with_suffix(".tmp")
                temp.write_text(str(argv[-2]) + "\n", encoding="utf-8")
                temp.replace(path)
            elif (
                argv
                and Path(argv[0]).resolve()
                == (self._shell.parent / "bin/lilypad").resolve()
            ):
                self._dispatch(list(argv[1:]))
            else:
                raise ValueError("Unrecognized Lilypad shell action.")
        except Exception as exc:
            self.commandFailed.emit(str(exc))

    @Slot(QObject, bool, "QVariantList", int)
    def syncInput(self, window, masked, rectangles, focus):
        cursor = QCursor.pos()
        pos = window.mapFromGlobal(cursor)
        hit = not masked or any(rect.contains(pos) for rect in rectangles)
        hwnd = int(window.winId())
        old = _user32.GetWindowLongW(hwnd, -20)
        # A layered WS_EX_TRANSPARENT surface leaves the recording visible and
        # passes clicks through the ink when the pointer is outside its input mask.
        style = (old & ~0x20) if hit else (old | 0x20)
        style = (style & ~0x08000000) if focus else (style | 0x08000000)
        if old != style:
            _user32.SetWindowLongW(hwnd, -20, style)
        foreground = _user32.GetForegroundWindow()
        if foreground and foreground != hwnd and foreground not in self._focus:
            self._previous[hwnd] = foreground
        if not focus and self._focus.get(hwnd) and foreground == hwnd:
            self.restoreFocus(window)
        if (
            focus == 2
            and QGuiApplication.screenAt(cursor) == window.screen()
            and not window.isActive()
        ):
            if self._focus.get(hwnd) != focus:
                window.requestActivate()
        self._focus[hwnd] = focus

    @Slot(QObject)
    def restoreFocus(self, window):
        hwnd = int(window.winId())
        previous = self._previous.pop(hwnd, None)
        if (
            previous
            and _user32.GetForegroundWindow() == hwnd
            and _user32.IsWindow(previous)
        ):
            _user32.SetForegroundWindow(previous)
        self._focus.pop(hwnd, None)


def install(engine, shell_dir, runtime_base, dispatch):
    """Bind the services consumed by the original shell/shell.qml."""
    bridge = Compatibility(engine, shell_dir, runtime_base, dispatch)
    engine.addImportPath(str(Path(__file__).parent / "imports"))
    engine.rootContext().setContextProperty("winCompat", bridge)
    return bridge
