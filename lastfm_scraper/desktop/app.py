"""``lastfm-scrape app``: the desktop window (PySide6 + Qt Quick) and its tray icon.

The CLI imports this module lazily, so nothing else in the package needs Qt.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QMetaObject, QObject, QSettings, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QIcon, QWindow
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper import __version__
from lastfm_scraper.collector import Fetcher
from lastfm_scraper.config import Settings, get_settings
from lastfm_scraper.desktop import bridge, images, integration
from lastfm_scraper.desktop.tray import TrayController
from lastfm_scraper.desktop.worker import (
    BackendWorker, ExploreWorker, ImagePrefetcher, InsightsWorker, OverviewWorker, start_backend, stop_backend)

log = logging.getLogger(__name__)

APP_NAME = integration.APP_ID       # also the QSettings organisation: ~/.config/lastfm-scrape/
QML_DIR = Path(__file__).resolve().parent / "qml"
MAIN_QML = QML_DIR / "Main.qml"
FORCE_QUIT_MS = 150_000             # quit while collecting: give the run this long to stop after its page
CLOSE_NOTICE_KEY = "tray/closeNoticeShown"
CLOSE_NOTICE = "lastfm-scrape is still running in the tray."


def create_application(argv: list[str]) -> QApplication:
    """The QApplication (Widgets, for the tray icon), named for QSettings and the desktop file, with
    the app icon on its windows. Returns the existing one if there is one (tests)."""
    if existing := QApplication.instance():
        return existing
    QQuickStyle.setStyle("Fusion")                  # before any Qt Quick Controls are loaded
    # Before the QApplication exists: it registers the desktop file name with the portal at startup.
    QApplication.setOrganizationName(APP_NAME)
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(__version__)
    QApplication.setDesktopFileName(APP_NAME)
    app = QApplication(argv)
    app.setApplicationDisplayName("Last.fm Scrape")
    app.setWindowIcon(QIcon(str(integration.ICON)))
    return app


def load_window(engine: QQmlApplicationEngine, collection: bridge.Collection, visible: bool = True,
                autostart: bridge.Autostart | None = None, overview: bridge.Overview | None = None,
                insights: bridge.Insights | None = None, scraping: bridge.ScrapingSettings | None = None,
                explore: bridge.Explore | None = None) -> bool:
    """Load Main.qml with ``collection`` as the ``LastfmScrape.Collection`` singleton, ``autostart``,
    ``overview``, ``insights`` and ``scraping`` (default: new ones) as ``Autostart``, ``Overview``,
    ``Insights`` (which follows the Overview's selection) and ``ScrapingSettings`` (the ``Theme``
    singleton reads its choice from QSettings). False if QML failed to load."""
    bridge.Collection.instance = collection
    bridge.Autostart.instance = autostart if autostart is not None else bridge.Autostart()
    bridge.Overview.instance = overview if overview is not None else bridge.Overview()
    bridge.Insights.instance = insights if insights is not None else bridge.Insights()
    bridge.ScrapingSettings.instance = scraping if scraping is not None else bridge.ScrapingSettings()
    bridge.Insights.instance.follow(bridge.Overview.instance)
    bridge.Explore.instance = explore if explore is not None else bridge.Explore()
    if bridge.Explore.instance._overview is None:
        bridge.Explore.instance.follow(bridge.Overview.instance)
    engine.setInitialProperties({"visible": visible})
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    return bool(engine.rootObjects())


# --------------------------------------------------------------------------- single instance

def server_name() -> str:
    """The single-instance socket, one per user: in ``$XDG_RUNTIME_DIR`` (private to the user) when
    it exists, so another local user can't hold the name; otherwise Qt's temp dir."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, f"{APP_NAME}.sock")
    return f"{APP_NAME}-{os.getuid()}"


def signal_running_instance(name: str, message: str | None, timeout_ms: int = 500) -> bool:
    """True if an instance listens on ``name``; it gets ``message`` (None: nothing is sent)."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    if message:
        sock.write(message.encode() + b"\n")
        sock.flush()
        sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


class InstanceServer(QObject):
    """Listens for later launches; each line they send is a ``messageReceived``."""

    messageReceived = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._accept)

    def listen(self, name: str) -> bool:
        """Call after :func:`signal_running_instance` failed: a socket file left by a crash is stale."""
        if self.server.listen(name):
            return True
        QLocalServer.removeServer(name)
        return self.server.listen(name)

    def close(self) -> None:
        self.server.close()

    def _accept(self) -> None:
        while (sock := self.server.nextPendingConnection()) is not None:
            # No lambda holding ``sock``: a Python reference from its own connection double-frees it.
            sock.readyRead.connect(self._ready_read)
            sock.disconnected.connect(sock.deleteLater)
            self._read(sock)                    # a quick client may have written (and left) already

    @Slot()
    def _ready_read(self) -> None:
        self._read(self.sender())

    def _read(self, sock: QLocalSocket) -> None:
        while sock.canReadLine():
            line = sock.readLine().data().decode(errors="replace").strip()
            if line:
                self.messageReceived.emit(line)


# --------------------------------------------------------------------------- the app

class DesktopApp(QObject):
    """The window, the backend thread, the tray icon and the quit flow.

    Safe quit (tray or toolbar-menu Quit, closing the window without a tray, SIGINT/SIGTERM): this app's run stops
    after the current page, then the app exits; after ``force_quit_ms`` it exits anyway (the run
    stays resumable). The GUI thread never waits: the worker reports ``quitReady``."""

    def __init__(self, app: QApplication, settings: Settings, *, hidden: bool = False,
                 tray_available: bool | None = None, tray_factory: Callable[[], QSystemTrayIcon] = QSystemTrayIcon,
                 session_factory: sessionmaker[Session] | None = None,
                 fetcher_factory: Callable[[], Fetcher] | None = None,
                 force_quit_ms: int = FORCE_QUIT_MS, exit: Callable[[int], None] | None = None,
                 **worker_options) -> None:
        super().__init__()
        self.app = app
        self.force_quit_ms = force_quit_ms
        self._exit = exit or app.exit
        if tray_available is None:
            tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.hidden = hidden and tray_available        # no tray: never start invisible
        self.collection = bridge.Collection()
        self.autostart = bridge.Autostart(self)         # shared by the window's menu and the tray's
        self.autostart.failed.connect(self.collection.setLastError)
        # Scraping settings: the app's overrides (QSettings) reach the worker before its first poll.
        self.scraping = bridge.ScrapingSettings(settings, parent=self)
        self.scraping.failed.connect(self.collection.setLastError)
        self.worker = BackendWorker(settings, session_factory, fetcher_factory,
                                    overrides=self.scraping.overrides,
                                    automation_prefs=self.scraping.automation, **worker_options)
        self.collection.attach(self.worker)
        self.scraping.attach(self.worker)
        # The Overview's queries run on the backend thread (a child of the worker); its images are
        # downloaded on their own thread, started with the window.
        self.image_cache = images.ImageCache(settings.image_cache_dir, is_image=bridge.qt_is_image)
        self.overview = bridge.Overview()
        self.overview_worker = OverviewWorker(self.worker, self.image_cache)
        self.overview.attach(self.overview_worker, self.worker, store=QSettings())   # + hidden artists
        self.insights = bridge.Insights()           # follows the Overview's profile and range
        self.insights_worker = InsightsWorker(self.worker, self.image_cache)
        self.insights.attach(self.insights_worker, self.overview)
        self.explore = bridge.Explore()             # search, artist page, year comparison
        self.explore_worker = ExploreWorker(self.worker, self.image_cache)
        self.explore.attach(self.explore_worker, self.overview)
        self.prefetcher = ImagePrefetcher(self.worker)    # warms the image cache for every range
        self.downloader: images.ImageDownloader | None = None
        self.tray = (TrayController(self.collection, tray_factory(), autostart=self.autostart)
                     if tray_available else None)
        self.engine: QQmlApplicationEngine | None = None
        self.window: QWindow | None = None
        self.thread = None
        self.quitting = False
        self.finished = False
        self._shut_down = False
        self._force_timer = QTimer(self)
        self._force_timer.setSingleShot(True)
        self._force_timer.setTimerType(Qt.TimerType.PreciseTimer)   # a coarse timer may fire up to 5 % early
        self._force_timer.timeout.connect(self._force_quit)

    def start(self) -> bool:
        """Start the backend, load the window, show the tray icon. False if QML failed to load."""
        w = self.worker
        w.notificationsReady.connect(self.notify)
        w.quitReady.connect(self._finish)
        if self.tray is not None:
            w.snapshotReady.connect(self.tray.applySnapshot)
            w.usersReady.connect(self.tray.setUsers)
            w.databaseError.connect(self.tray.setDatabaseError)
            self.tray.toggleWindowRequested.connect(self.toggle_window)
            self.tray.showWindowRequested.connect(self.show_window)
            self.tray.quitRequested.connect(self.request_quit)
        self.app.setQuitOnLastWindowClosed(False)       # closing goes through eventFilter
        self.thread = start_backend(w)
        self.downloader = images.ImageDownloader(self.image_cache, self._deliver_image)
        self.overview.request_image = self.insights.request_image = self.downloader.request
        self.explore.request_image = self.downloader.request
        self.prefetcher.pending = lambda: self.downloader.pending
        self.prefetcher.prefetch = self.downloader.prefetch
        self.engine = QQmlApplicationEngine()
        if not load_window(self.engine, self.collection, visible=not self.hidden, autostart=self.autostart,
                           overview=self.overview, insights=self.insights, scraping=self.scraping,
                           explore=self.explore):
            stop_backend(w, self.thread)
            self.downloader.close()
            return False
        self.window = self.engine.rootObjects()[0]
        self.window.installEventFilter(self)
        self.window.visibilityChanged.connect(self._visibility_changed)
        self.window.quitRequested.connect(self.request_quit)     # the toolbar menu's Quit
        self.app.aboutToQuit.connect(self._shutdown)       # also when something else quits the app
        if self.tray is not None:
            self.tray.show()
        self._visibility_changed()
        return True

    def _deliver_image(self, url: str, path) -> None:
        """The downloader's answers (its thread) go to both screens; each updates the rows waiting for it."""
        self.overview.deliver_image(url, path)
        self.insights.deliver_image(url, path)
        self.explore.deliver_image(url, path)

    # ------------------------------------------------------------------ window

    def show_window(self) -> None:
        win = self.window
        if win is None:
            return
        if win.visibility() == QWindow.Visibility.Minimized:
            win.showNormal()
        else:
            win.show()
        win.raise_()
        win.requestActivate()

    def toggle_window(self) -> None:
        if self._window_visible():
            self.window.hide()
        else:
            self.show_window()

    def on_instance_message(self, message: str) -> None:
        if message == "show":
            log.info("another launch asked for the window")
            self.show_window()
            QTimer.singleShot(1000, self._log_activation)

    def _log_activation(self) -> None:
        # GNOME may refuse to focus a window raised without a user action (focus-stealing prevention).
        if self.window is not None:
            log.debug("window visible %s, active %s after the second launch",
                      self.window.isVisible(), self.window.isActive())

    def _window_visible(self) -> bool:
        return self.window is not None and self.window.visibility() not in (
            QWindow.Visibility.Hidden, QWindow.Visibility.Minimized)

    def _visibility_changed(self, *_) -> None:
        if self.tray is not None:
            self.tray.set_window_visible(self._window_visible())

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.window and event.type() == QEvent.Type.Close:
            event.ignore()
            if self.tray is not None:
                self.window.hide()
                self._close_notice()
            else:
                self.request_quit()             # the window stays up, showing "Stopping…" if it must wait
            return True
        return super().eventFilter(obj, event)

    def _close_notice(self) -> None:
        settings = QSettings()
        if not settings.value(CLOSE_NOTICE_KEY, False, type=bool):
            settings.setValue(CLOSE_NOTICE_KEY, True)
            self.tray.show_message("Last.fm Scrape", CLOSE_NOTICE)

    # ------------------------------------------------------------------ notifications

    def notify(self, notes: list) -> None:
        for note in notes:
            if self.tray is not None:
                self.tray.show_message(note["title"], note["body"])
            else:
                log.info("notification (no tray): %s: %s", note["title"], note["body"])

    # ------------------------------------------------------------------ quit

    def request_quit(self) -> None:
        """Stop this app's run after the current page, then exit (a second request changes nothing)."""
        if self.quitting:
            return
        self.quitting = True
        if self.tray is not None:
            self.tray.set_quitting()
        self._force_timer.start(self.force_quit_ms)
        QMetaObject.invokeMethod(self.worker, "beginQuit", Qt.ConnectionType.QueuedConnection)

    def _force_quit(self) -> None:
        if not self.finished:
            log.warning("the run didn't stop within %d s; quitting anyway", self.force_quit_ms // 1000)
            QMetaObject.invokeMethod(self.worker, "forceQuit", Qt.ConnectionType.QueuedConnection)

    def _finish(self) -> None:
        if self.finished:
            return
        self.finished = True
        self._force_timer.stop()
        self._shutdown()
        if self.tray is not None:
            self.tray.hide()
        self._exit(0)

    def _shutdown(self) -> None:
        """End the backend thread and detach from the window (destroying the engine later emits
        window signals, which must not reach this object). Safe to call twice."""
        if self._shut_down:
            return
        self._shut_down = True
        if self.thread is not None:
            stop_backend(self.worker, self.thread)     # brief: shutdown only stops a timer and the engine
        if self.downloader is not None:
            self.overview.request_image = self.insights.request_image = lambda url: None
            self.explore.request_image = lambda url: None
            self.prefetcher.prefetch = lambda candidates: None
            self.downloader.close()                     # never waits for a download in flight
        if self.window is not None:
            self.window.visibilityChanged.disconnect(self._visibility_changed)
            self.window.removeEventFilter(self)
            self.window = None
        self.app.aboutToQuit.disconnect(self._shutdown)


def quit_on_signals(app: QApplication, request_quit: Callable[[], None]) -> QTimer:
    """Ctrl-C / SIGTERM quit safely through the event loop. Python only runs signal handlers between
    bytecodes, so a timer wakes the interpreter now and then."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: QTimer.singleShot(0, request_quit))
    timer = QTimer(app)
    timer.timeout.connect(lambda: None)
    timer.start(250)
    return timer


def main(argv: list[str] | None = None, *, instance_name: str | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="lastfm-scrape app")
    parser.add_argument("--hidden", action="store_true", help="start in the tray (window hidden)")
    args = parser.parse_args(argv)
    name = instance_name or server_name()
    app = create_application([sys.argv[0], *argv])
    # Another instance: bring its window up (unless --hidden, e.g. autostart) and leave.
    if signal_running_instance(name, None if args.hidden else "show"):
        return 0

    desktop = DesktopApp(app, get_settings(), hidden=args.hidden)
    instance = InstanceServer()
    if not instance.listen(name):
        log.warning("single instance: can't listen on %s (%s)", name, instance.server.errorString())
    instance.messageReceived.connect(desktop.on_instance_message)
    if not desktop.start():
        print("error: could not load the window (see the QML errors above)", file=sys.stderr)
        return 1
    quit_on_signals(app, desktop.request_quit)
    code = app.exec()
    instance.close()
    return code
