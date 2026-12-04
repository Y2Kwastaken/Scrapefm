"""Scrolling that feels like a desktop app (WheelScroll.qml): a wheel notch glides the system's wheel
lines × 40 px wherever the pointer is (over a chart's hover area or the page margin), quick notches
add up and speed up, the page stops at its ends, and a touchpad moves 1:1 then coasts. Qt Quick's
own handling moved ~30 px per quick notch."""

import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMetaObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QWheelEvent  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402

from lastfm_scraper.desktop import overview  # noqa: E402
from lastfm_scraper.desktop.app import load_window  # noqa: E402
from lastfm_scraper.desktop.bridge import Collection, Insights, Overview  # noqa: E402
from tests.test_desktop_app import find, qapp, qt_messages, spin  # noqa: E402,F401
from tests.test_desktop_insights_ui import FakeInsightsWorker  # noqa: E402
from tests.test_desktop_overview import collected  # noqa: E402,F401
from tests.test_desktop_overview_ui import profiles  # noqa: E402
from tests.test_desktop_tray import settings  # noqa: E402,F401


def wait(qapp, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()


def send(qapp, win, x, angle=0, pixels=0, phase=Qt.ScrollPhase.NoScrollPhase):
    pos = QPointF(x, win.height() / 2)
    ev = QWheelEvent(pos, win.mapToGlobal(pos), QPoint(0, pixels), QPoint(0, angle), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier, phase, False)
    ev.setTimestamp(int(time.monotonic() * 1000))       # Qt paces its own wheel scrolling by these
    qapp.sendEvent(win, ev)


def wheel(qapp, win, x, notches=1, delta=-120, gap=0.03, pixels=0):
    """``notches`` mouse-wheel events at (x, middle), ``gap`` seconds apart, then the glide's end.
    ``pixels``: the 15 px pixel delta Wayland adds to a wheel notch (no scroll phase: still a wheel)."""
    for i in range(notches):
        if i:
            wait(qapp, gap)
        send(qapp, win, x, angle=delta, pixels=pixels)
    wait(qapp, 0.4)


def test_wheel_scrolling_moves_a_full_step_per_notch(qapp, qt_messages, collected):
    engine = QQmlApplicationEngine()
    ov, ins = Overview(), Insights()
    worker = FakeInsightsWorker(ins, collected, overview.local_tz())   # kept: it answers the requests
    assert load_window(engine, Collection(), overview=ov, insights=ins)
    [root] = engine.rootObjects()
    root.resize(1400, 900)
    step = QGuiApplication.styleHints().wheelScrollLines() * 40
    QMetaObject.invokeMethod(find(root, "page_Insights"), "click")
    ov.setProfiles(profiles())
    spin(qapp, lambda: ins.ready and worker.requests)
    for _ in range(20):
        qapp.processEvents()
    flick = find(root, "insightsScroll").property("contentItem")
    bottom = flick.property("contentHeight") - flick.property("height")
    assert bottom > 4 * step

    for x in (6, root.width() / 2):                     # the page margin, then over a chart
        before = flick.property("contentY")
        for _ in range(3):                              # slow notches: one step each
            wheel(qapp, root, x, pixels=-15)
        assert flick.property("contentY") - before == pytest.approx(3 * step)
    before = flick.property("contentY")
    wheel(qapp, root, 6, notches=4, gap=0.02)          # a quick spin speeds up
    moved = flick.property("contentY") - before
    assert 4 * step < moved <= 4 * step * 2.4
    wheel(qapp, root, root.width() / 2, notches=60, gap=0.01)     # past the end: stops there
    assert flick.property("contentY") == pytest.approx(bottom)
    wheel(qapp, root, 6, notches=80, delta=120, gap=0.01)
    assert flick.property("contentY") == pytest.approx(0)

    # A touchpad: 1:1 with the fingers, then it coasts on when they lift.
    send(qapp, root, 6, pixels=0, phase=Qt.ScrollPhase.ScrollBegin)
    for _ in range(6):
        wait(qapp, 0.012)
        send(qapp, root, 6, pixels=-40, angle=-320, phase=Qt.ScrollPhase.ScrollUpdate)
    qapp.processEvents()
    assert flick.property("contentY") == pytest.approx(240)
    send(qapp, root, 6, phase=Qt.ScrollPhase.ScrollEnd)
    wait(qapp, 1.5)
    assert flick.property("contentY") > 240 + 100
    root.grabWindow()
    del root
    del engine
    assert qt_messages == []
