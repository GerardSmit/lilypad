"""Windows desktop services for the upstream Lilypad shell."""

import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import capture_win as capture
import winqml
from hotkeys import BINDINGS, Hotkeys
from picker_backend import CaptureFlow
from PySide6.QtCore import (
    QFile,
    QMimeData,
    QObject,
    QStandardPaths,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QIcon, QImage
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

ROOT = Path(__file__).resolve().parents[1]


class Host(QObject, CaptureFlow):
    notify_qml = Signal(str, list)
    failure = Signal(str)

    def __init__(self, app, server, common, temp):
        super().__init__()
        self.app, self.server, self.common = app, server, common
        self.runtime = Path(temp) / "lilypad"
        self.runtime.mkdir(exist_ok=True)
        self.pending = self.recorder = None
        self.sockets = set()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.engine = QQmlApplicationEngine()
        self.compat = winqml.install(
            self.engine, ROOT / "shell", Path(temp), self.dispatch
        )
        self.engine.load(QUrl.fromLocalFile(str(ROOT / "shell/shell.qml")))
        if not self.engine.rootObjects() or self.compat.ipc is None:
            raise RuntimeError("Lilypad could not load its QML shell.")
        self.hotkeys = Hotkeys(self.dispatch)
        app.installNativeEventFilter(self.hotkeys)
        self.icon = QSystemTrayIcon(QIcon(str(ROOT / "assets/logo.svg")), self)
        self.menu = QMenu()
        for i, (cmd, label, keys, _, _) in enumerate(BINDINGS, 1):
            suffix = keys if i in self.hotkeys.registered else "shortcut in use"
            self.menu.addAction(
                f"{label}\t{suffix}", lambda checked=False, c=cmd: self.dispatch([c])
            )
        self.draw = self.menu.addAction(
            "Toggle drawing", lambda: self.dispatch(["draw"])
        )
        self.draw.setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction(
            "Open screenshots folder", lambda: self.open_folder(self.shots)
        )
        self.menu.addAction(
            "Open recordings folder", lambda: self.open_folder(self.videos)
        )
        self.menu.addAction("Quit Lilypad", app.quit)
        self.icon.setContextMenu(self.menu)
        self.icon.setToolTip("Lilypad")
        self.icon.activated.connect(
            lambda reason: (
                self.dispatch(["region"])
                if reason == QSystemTrayIcon.ActivationReason.Trigger
                else None
            )
        )
        self.icon.show()
        self.shots = self.folder(
            "screenshots", QStandardPaths.PicturesLocation, "Screenshots"
        )
        self.videos = self.folder(
            "recordings", QStandardPaths.MoviesLocation, "Screen Recordings"
        )
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self.failure.connect(self.error)
        self.compat.commandFailed.connect(self.error)
        self.notify_qml.connect(self.call)
        self.server.newConnection.connect(self.accept)

    def folder(self, key, location, name):
        configured = self.common.CONFIG.get(key)
        return (
            Path(configured).expanduser()
            if configured
            else Path(QStandardPaths.writableLocation(location)) / name
        )

    def open_folder(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def error(self, text):
        self.icon.showMessage(
            "Lilypad", str(text), QSystemTrayIcon.MessageIcon.Warning, 6000
        )
        if sys.stderr:
            print(text, file=sys.stderr, flush=True)

    def call(self, method, args=()):
        return getattr(self.compat.ipc, method)(
            *[x.as_posix() if isinstance(x, Path) else str(x) for x in args]
        )

    def accept(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            self.sockets.add(sock)
            data = bytearray()

            def receive(s=sock, buf=data):
                buf.extend(bytes(s.readAll()))
                if len(buf) > 32768:
                    s.abort()
                elif b"\n" in buf:
                    try:
                        args = json.loads(buf.partition(b"\n")[0])
                        if isinstance(args, list) and all(
                            isinstance(v, str) for v in args
                        ):
                            self.dispatch(args)
                    except (ValueError, UnicodeError):
                        pass
                    s.disconnectFromServer()

            sock.readyRead.connect(receive)

            def disconnected(s=sock):
                self.sockets.discard(s)
                s.deleteLater()

            sock.disconnected.connect(disconnected)
            if sock.bytesAvailable():
                receive()

    def dispatch(self, args):
        args = list(args) or ["region"]
        cmd = args[0]
        try:
            if cmd == "tray":
                return
            if cmd == "quit":
                self.app.quit()
                return
            if cmd in ("draw", "draw-clear"):
                self.call("toggleDraw" if cmd == "draw" else "clearDraw")
            elif cmd == "record" and self.recorder:
                self.stop_recording()
            elif cmd in ("region", "record", "window", "screen"):
                if not self.pending and not self.recorder:
                    self.start_capture(cmd)
            elif cmd in ("open", "edit", "copy", "reveal", "delete", "convert"):
                self.file_action(cmd, args[1:])
            else:
                self.error(
                    "Use lilypad region, screen, window, record, draw, or draw-clear."
                )
        except Exception as exc:
            self.error(exc)

    def save(self, image, name):
        self.shots.mkdir(parents=True, exist_ok=True)
        path = (
            self.shots
            / f"Screenshot {self.common.stamp()}-{time.time_ns() % 1000000:06d}.png"
        )
        with path.open("xb") as out:
            image.save(out, "PNG")
        self.copy(path)
        self.call("present", [path, path, "image", name])

    def copy(self, path):
        mime = QMimeData()
        if path.suffix.lower() in self.common.VIDEO_EXTS:
            mime.setUrls([QUrl.fromLocalFile(str(path))])
        else:
            image = QImage(str(path))
            if image.isNull():
                raise ValueError("The image could not be opened.")
            mime.setImageData(image)
        self.app.clipboard().setMimeData(mime)

    def stop_recording(self):
        recorder, self.recorder = self.recorder, None
        self.call("recordingStopped")
        self.icon.setToolTip("Lilypad")
        self.draw.setEnabled(False)
        path = recorder.stop()
        self.copy(path)
        thumb = self.common.thumbnail(path, capture.ffmpeg_path())
        self.call("present", [path, thumb, "video", self.record_output])

    def file_action(self, action, args):
        if not args:
            return
        path = Path(args[0]).resolve(strict=True)
        if action == "copy":
            self.copy(path)
        elif action == "reveal":
            subprocess.Popen(["explorer.exe", "/select," + str(path)])
        elif action == "open":
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        elif action == "edit":
            subprocess.Popen(["mspaint.exe", str(path)])
        elif action == "delete":
            if not QFile.moveToTrash(str(path))[0]:
                raise OSError("Windows could not move the capture to the Recycle Bin.")
        elif (
            action == "convert" and len(args) == 2 and args[1] in ("mp4", "webm", "gif")
        ):

            def convert():
                try:
                    self.common.convert(
                        str(path),
                        args[1],
                        lambda method, *values: self.notify_qml.emit(
                            method, list(values)
                        ),
                        capture.ffmpeg_path(),
                    )
                except Exception as exc:
                    self.failure.emit(str(exc))

            self.pool.submit(convert)

    def close(self):
        self.hotkeys.close()
        self.app.removeNativeEventFilter(self.hotkeys)
        self.timer.stop()
        if self.recorder:
            try:
                self.recorder.stop()
            except Exception as exc:
                self.error(exc)
        self.pool.shutdown(wait=True)
        self.icon.hide()
        self.server.close()


def run_app(args, common):
    os.environ["LILYPAD_CONFIG_FILE"] = common.CONFIG_FILE.as_posix()
    capture.enable_dpi_awareness()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Lilypad")
    app.setQuitOnLastWindowClosed(False)
    identity = "velddev.lilypad.windows." + os.environ.get("USERNAME", "user")
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    peer = QLocalSocket()
    peer.connectToServer(identity)
    if peer.waitForConnected(250):
        peer.write(json.dumps(args or ["region"]).encode() + b"\n")
        peer.waitForBytesWritten(1000)
        peer.disconnectFromServer()
        return 0
    if not server.listen(identity):
        raise RuntimeError(server.errorString())
    with tempfile.TemporaryDirectory(prefix="lilypad-") as temp:
        host = Host(app, server, common, temp)
        app.aboutToQuit.connect(host.close)
        QTimer.singleShot(0, lambda: host.dispatch(args))
        return app.exec()
