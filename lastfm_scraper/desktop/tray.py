"""The tray icon: state badge, status line, menu.

:func:`tray_state` is pure (snapshot dict in, badge and text out); :class:`TrayController` wires it
to a ``QSystemTrayIcon`` (or a test double) and its ``QMenu`` on the GUI thread.
"""

from __future__ import annotations

import math
import time
from typing import NamedTuple

from PySide6.QtCore import QObject, QPointF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from lastfm_scraper.desktop.bridge import Autostart, Collection

# Badge colours by tray state (Theme.qml's state dots); idle has no badge.
BADGES = {"error": "#E01B24", "cooldown": "#E66100", "collecting": "#26A269", "paused": "#E5A50A"}
IDLE_DOT = "#77767B"
RING = "#1E1E20"                                # the dark ring around the badge
BARS = ((5, 6), (9, 12), (13, 6), (17, 2))      # (x, height) on a 22-unit grid: a small equaliser
ICON_SIZES = (22, 32, 64)
TEXT_LIMIT = 70                                 # characters in the status line


class TrayState(NamedTuple):
    badge: str      # error | cooldown | collecting | paused | idle
    hollow: bool    # stopping: the badge is drawn as a ring
    text: str       # the menu's status line


# --------------------------------------------------------------------------- pure state

def tray_state(snap: dict, error_seen: bool = False, now_ms: float | None = None, db_error: str = "") -> TrayState:
    """Badge and status line, priority error > cooldown > collecting > paused > idle.

    ``snap`` is a worker snapshot dict (``{}`` before the first one). An error (failed run, or
    ``db_error``: the database can't be opened or read) the user has seen — the window was shown
    since it appeared — drops to the state it hides."""
    if not snap and not db_error:
        return TrayState("idle", False, "Starting…")
    state, run = snap.get("state", "idle"), snap.get("runId", 0)
    if not error_seen:
        if db_error:
            return TrayState("error", False, _clip(f"Database unavailable: {_first_line(db_error)}"))
        if state == "error":
            return TrayState("error", False, _clip(f"Run #{run} failed: {_first_line(snap.get('runError', ''))}"))
    if state == "error":                        # seen: what the failed run hides
        if snap.get("cooldownUntil"):
            state = "cooldown"
        elif snap.get("owner", "none") != "none":
            state = "collecting"
        else:
            state = "idle"
    if state == "cooldown":
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        return TrayState("cooldown", False,
                         f"CAPTCHA cooldown · {_duration(snap.get('cooldownUntil', 0) - now_ms)} left")
    pages = _count(snap.get("pagesFetched", 0), "page")
    if state == "stopping":
        return TrayState("collecting", True, f"Stopping… run #{run} · {pages}")
    if state == "collecting":
        parts = (snap.get("username", ""), snap.get("currentStep", ""), pages)
        return TrayState("collecting", False, "Collecting " + " · ".join(p for p in parts if p))
    if state == "paused":
        status = snap.get("runStatus", "")
        if status == "paused":
            text = f"Run #{run} paused: {_pause_text(snap)}"
        elif status == "stopped":
            text = f"Run #{run} stopped"
        else:                                   # left "running" by a dead process
            text = f"Run #{run} interrupted"
        return TrayState("paused", False, _clip(text))
    return TrayState("idle", False, "Idle")


def _pause_text(snap: dict) -> str:
    kind, reason = snap.get("pauseKind", ""), snap.get("pauseReason", "")
    if kind == "budget":
        return "budget reached"
    if kind == "captcha":
        return "CAPTCHA"
    if kind == "login":
        return "login needed"
    return _first_line(reason.removeprefix(f"{kind}: ") if kind else reason).rstrip(".")


def _first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0].strip()


def _clip(text: str) -> str:
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT - 1] + "…"


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _duration(ms: float) -> str:
    minutes = max(1, math.ceil(ms / 60_000))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} m" if hours else f"{minutes} m"


# --------------------------------------------------------------------------- icons

def render_icon(badge: str, hollow: bool = False) -> QIcon:
    """The app glyph (four white bars) with the state's badge bottom-right, at 22, 32 and 64 px."""
    icon = QIcon()
    for size in ICON_SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size / 22, size / 22)
        pen = QPen(QColor("#FFFFFF"), 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for x, height in BARS:
            p.drawLine(QPointF(x, 11 - height / 2), QPointF(x, 11 + height / 2))
        if badge in BADGES:
            center, radius, color = QPointF(17, 17), 3.0, QColor(BADGES[badge])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(RING))
            p.drawEllipse(center, radius + 2, radius + 2)
            if hollow:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(color, 1.5))
                p.drawEllipse(center, radius - 0.75, radius - 0.75)
            else:
                p.setBrush(color)
                p.drawEllipse(center, radius, radius)
        p.end()
        icon.addPixmap(pixmap)
    return icon


def dot_icon(badge: str, hollow: bool = False) -> QIcon:
    """A plain state dot for the menu's status line (grey when idle)."""
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(BADGES.get(badge, IDLE_DOT))
    if hollow:
        p.setPen(QPen(color, 2))
        p.drawEllipse(QPointF(8, 8), 4, 4)
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(8, 8), 5, 5)
    p.end()
    return QIcon(pixmap)


# --------------------------------------------------------------------------- the tray

def tooltip_text(state: str, snap: dict) -> str:
    """"Last.fm Scrape · <state>", then today's stored plays and the newest stored play, if known."""
    text = f"Last.fm Scrape · {state}"
    n, last = snap.get("todayPlays", -1), snap.get("lastPlayed", "")
    if n >= 0:
        text += f"\nToday: {n:,} {'play' if n == 1 else 'plays'}"
        if last:
            text += f" · last: {last}"
    return text


class TrayController(QObject):
    """Icon, tooltip and menu for one tray icon (``QSystemTrayIcon`` or a test double).

    Fed by the worker (snapshots, users, database errors) and the app (window shown, quitting).
    Run requests go through the :class:`Collection` bridge (queued to the worker); window and quit
    requests go out as signals for the app. "Start at login" goes through ``autostart``, the
    :class:`Autostart` the window's menu shares."""

    showWindowRequested = Signal()
    toggleWindowRequested = Signal()
    quitRequested = Signal()

    def __init__(self, collection: Collection, tray: QSystemTrayIcon, parent: QObject | None = None,
                 autostart: Autostart | None = None) -> None:
        super().__init__(parent)
        self.collection = collection
        self.autostart = autostart if autostart is not None else Autostart(self)
        self.tray = tray
        tray.setParent(self)
        self.snap: dict = {}
        self.users: list[str] = []
        self.db_error = ""
        self.quitting = False
        self._error_seen = False
        self._window_visible = False
        self._shown: tuple[str, bool] | None = None        # (badge, hollow) on the icon now
        self._icons: dict[tuple[str, bool], QIcon] = {}

        self.menu = QMenu()
        self.status_action = self.menu.addAction("Starting…")
        self.status_action.setEnabled(False)
        self.menu.addSeparator()
        self.show_action = self.menu.addAction("Show window")
        self.show_action.triggered.connect(self.showWindowRequested)
        self.collect_menu = self.menu.addMenu("Collect now")
        self.resume_action = self.menu.addAction("Resume run #0")
        self.resume_action.triggered.connect(self._resume)
        self.stop_action = self.menu.addAction("Stop after current page")
        self.stop_action.triggered.connect(self.collection.stop)
        self.menu.addSeparator()
        self.autostart_action = self.menu.addAction("Start at login")
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(self.autostart.enabled)
        self.autostart_action.triggered.connect(self.autostart.setEnabled)     # clicks only, not setChecked
        self.autostart.enabledChanged.connect(self._autostart_changed)
        self.quit_action = self.menu.addAction("Quit")
        self.quit_action.triggered.connect(self.quitRequested)
        self.menu.aboutToShow.connect(self._refresh)       # fresh cooldown minutes
        self.menu.aboutToShow.connect(self.autostart.refresh)   # the entry may have been removed elsewhere

        tray.setContextMenu(self.menu)
        tray.activated.connect(self._activated)
        self._clock = QTimer(self)                          # the cooldown's minutes in the tooltip
        self._clock.timeout.connect(self._refresh)
        self._refresh()

    def show(self) -> None:
        self._clock.start(30_000)
        self.tray.show()

    def hide(self) -> None:
        self._clock.stop()
        self.tray.hide()

    def show_message(self, title: str, body: str) -> None:
        self.tray.showMessage(title, body)

    def state(self) -> TrayState:
        return tray_state(self.snap, self._error_seen, db_error=self.db_error)

    # ------------------------------------------------------------------ inputs

    @Slot(dict)
    def applySnapshot(self, snap: dict) -> None:
        self.snap = dict(snap)
        self._refresh()

    @Slot(list)
    def setUsers(self, users: list) -> None:
        self.users = list(users)
        self.collect_menu.clear()
        for name in self.users:
            action = self.collect_menu.addAction(name)
            action.triggered.connect(lambda _=False, name=name: self.collection.start(name, "incremental", 0))
        self._refresh()

    @Slot(str)
    def setDatabaseError(self, message: str) -> None:
        self.db_error = message
        self._refresh()

    def set_window_visible(self, visible: bool) -> None:
        """The app reports the window's visibility: a current error counts as seen once it shows."""
        self._window_visible = visible
        self._refresh()

    def set_quitting(self) -> None:
        """No new runs from the menu while the app quits."""
        self.quitting = True
        self._refresh()

    # ------------------------------------------------------------------ state → icon and menu

    def _refresh(self) -> None:
        if self.snap.get("state") != "error" and not self.db_error:
            self._error_seen = False                    # the next error is a new one
        elif self._window_visible:
            self._error_seen = True
        st = self.state()
        self.status_action.setText(st.text)
        self.tray.setToolTip(tooltip_text(st.text, self.snap))
        if (st.badge, st.hollow) != self._shown:
            self._shown = (st.badge, st.hollow)
            self.status_action.setIcon(dot_icon(st.badge, st.hollow))
            self.tray.setIcon(self._icon(st.badge, st.hollow))

        snap, owner = self.snap, self.snap.get("owner", "none")
        self.collect_menu.setEnabled(bool(snap.get("canStart")) and bool(snap.get("accountConfigured"))
                                     and bool(self.users) and not self.quitting)
        run_id = snap.get("resumableRunId", 0)
        self.resume_action.setText(f"Resume run #{run_id}")
        self.resume_action.setVisible(bool(run_id) and bool(snap.get("canResume")) and not self.quitting)
        self.stop_action.setVisible(owner != "none")
        if owner == "other":
            self.stop_action.setText(f"Collecting in PID {snap.get('otherPid', 0)}")
            self.stop_action.setEnabled(False)
        else:
            self.stop_action.setText("Stopping…" if st.hollow else "Stop after current page")
            self.stop_action.setEnabled(bool(snap.get("canStop")))

    def _autostart_changed(self) -> None:
        self.autostart_action.setChecked(self.autostart.enabled)

    def _icon(self, badge: str, hollow: bool) -> QIcon:
        if (badge, hollow) not in self._icons:
            self._icons[badge, hollow] = render_icon(badge, hollow)
        return self._icons[badge, hollow]

    def _resume(self) -> None:
        run_id = self.snap.get("resumableRunId", 0)
        if run_id:
            self.collection.resume(run_id, 0)

    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggleWindowRequested.emit()
