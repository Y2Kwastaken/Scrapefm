"""``lastfm-scrape app``: the desktop window (PySide6 + Qt Quick).

The CLI imports this module lazily, so nothing else in the package needs Qt.
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication

from lastfm_scraper import __version__
from lastfm_scraper.config import get_settings
from lastfm_scraper.desktop import bridge
from lastfm_scraper.desktop.worker import BackendWorker, start_backend, stop_backend

APP_NAME = "lastfm-scrape"          # also the QSettings organisation: ~/.config/lastfm-scrape/
QML_DIR = Path(__file__).resolve().parent / "qml"
MAIN_QML = QML_DIR / "Main.qml"


def create_application(argv: list[str]) -> QApplication:
    """The QApplication (Widgets, for the 2b tray icon), named for QSettings and the desktop file."""
    QQuickStyle.setStyle("Fusion")                  # before any Qt Quick Controls are loaded
    # Before the QApplication exists: it registers the desktop file name with the portal at startup.
    QApplication.setOrganizationName(APP_NAME)
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(__version__)
    QApplication.setDesktopFileName(APP_NAME)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationDisplayName("Last.fm Scrape")
    return app


def quit_on_signals(app: QApplication) -> QTimer:
    """Ctrl-C / SIGTERM quit through the event loop, so the backend shuts down cleanly. Python only
    runs signal handlers between bytecodes, so a timer wakes the interpreter now and then."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.quit())
    timer = QTimer(app)
    timer.timeout.connect(lambda: None)
    timer.start(250)
    return timer


def load_window(engine: QQmlApplicationEngine, collection: bridge.Collection) -> bool:
    """Load Main.qml with ``collection`` as the ``LastfmScrape.Collection`` singleton (the
    ``Theme`` singleton reads its choice from QSettings). False if QML failed to load."""
    bridge.Collection.instance = collection
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    return bool(engine.rootObjects())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="lastfm-scrape app")
    parser.add_argument("--hidden", action="store_true", help="start in the tray (from Phase 2b; ignored)")
    parser.parse_args(argv)
    # TODO(2b): single instance (a second launch raises the existing window), --hidden + tray icon,
    # notifications from worker.notificationsReady, close to tray, Quit / Start at login.

    app = create_application([sys.argv[0], *argv])
    collection = bridge.Collection()
    worker = BackendWorker(get_settings())
    collection.attach(worker)
    thread = start_backend(worker)

    engine = QQmlApplicationEngine()
    if not load_window(engine, collection):
        stop_backend(worker, thread)
        print("error: could not load the window (see the QML errors above)", file=sys.stderr)
        return 1
    app.aboutToQuit.connect(lambda: stop_backend(worker, thread))
    quit_on_signals(app)
    return app.exec()
