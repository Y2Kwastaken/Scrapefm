"""Mouse-wheel scrolling at desktop speed (WheelScroll.qml): each notch moves the system's wheel
lines × 40 px wherever the pointer is (over a chart's hover area or the page margin), quick notches
add up, and the page stops at its ends. Qt Quick's own handling moved ~30 px per quick notch."""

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


def wheel(qapp, win, x, notches=1, delta=-120, gap=0.03):
    """Send ``notches`` mouse-wheel events at (x, middle), ``gap`` seconds apart, like a real wheel."""
    pos = QPointF(x, win.height() / 2)
    for i in range(notches):
        if i:
            end = time.monotonic() + gap
            while time.monotonic() < end:
                qapp.processEvents()
        ev = QWheelEvent(pos, win.mapToGlobal(pos), QPoint(0, 0), QPoint(0, delta), Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        ev.setTimestamp(int(time.monotonic() * 1000))   # Qt paces wheel scrolling by these
        qapp.sendEvent(win, ev)
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        qapp.processEvents()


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
        wheel(qapp, root, x, notches=3)
        assert flick.property("contentY") - before == pytest.approx(3 * step)
    wheel(qapp, root, root.width() / 2, notches=40)      # past the end: stops there
    assert flick.property("contentY") == pytest.approx(bottom)
    wheel(qapp, root, 6, notches=2, delta=120)           # and back up
    assert flick.property("contentY") == pytest.approx(bottom - 2 * step)
    wheel(qapp, root, 6, notches=80, delta=120)
    assert flick.property("contentY") == pytest.approx(0)
    root.grabWindow()
    del root
    del engine
    assert qt_messages == []
