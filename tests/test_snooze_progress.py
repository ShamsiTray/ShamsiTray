"""The confirmation line shares its lifetime with the snooze hold."""

import pytest
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from ui.widgets import snooze_progress
from ui.widgets.reminder_card import ReminderCard
from ui.widgets.snooze_progress import SnoozeProgress


@pytest.fixture
def cursor_away():
    original = QCursor.pos()
    QCursor.setPos(0, 0)
    yield
    QCursor.setPos(original)


def test_confirmation_default_is_five_seconds():
    assert ReminderCard.SNOOZE_CONFIRMATION_MS == 5000


@pytest.fixture
def animated(monkeypatch):
    """Pin the animated line as the premise.

    Windows' client-area animation setting decides whether the line walks or
    stands complete from the start, and a runner (or a reduced-motion user)
    reports it off. A fraction strictly between its ends is what the hover
    assertion below measures, so the animated shape has to be stated rather
    than inherited from the host - `test_reduced_motion_keeps_a_static_indicator`
    pins the other one.
    """
    monkeypatch.setattr(snooze_progress, "animations_enabled", lambda: True)


def test_hover_never_pauses_the_hold(qtbot, cursor_away, animated):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(300, 70)
    host.show()
    hold = QTimer(host)
    hold.setSingleShot(True)
    fired = []
    hold.timeout.connect(lambda: fired.append(True))
    progress = SnoozeProgress(host, hold, inline=True)
    progress.start(400)
    qtbot.wait(60)
    assert 0 < progress.fraction() < 1
    QApplication.sendEvent(host, QEvent(QEvent.Type.Enter))
    assert hold.isActive() and not progress.paused
    qtbot.waitUntil(lambda: bool(fired), timeout=1000)
    assert not progress.active and not progress.isVisible()


def test_undo_press_survives_the_expiry_boundary(qtbot, cursor_away):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(300, 70)
    undo = QPushButton("Undo", host)
    undo.setGeometry(10, 10, 80, 40)
    host.show()
    hold = QTimer(host)
    hold.setSingleShot(True)
    fired, clicked = [], []
    hold.timeout.connect(lambda: fired.append(True))
    undo.clicked.connect(lambda: clicked.append(True))
    progress = SnoozeProgress(host, hold, inline=True, undo_button=undo)
    progress.start(200)
    QTest.mousePress(undo, Qt.MouseButton.LeftButton)
    qtbot.wait(300)
    assert not fired
    QTest.mouseRelease(undo, Qt.MouseButton.LeftButton)
    assert clicked == [True]
    qtbot.waitUntil(lambda: bool(fired), timeout=1000)


def test_cancelled_undo_press_resumes_the_hold(qtbot, cursor_away):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(300, 70)
    undo = QPushButton("Undo", host)
    undo.setGeometry(10, 10, 80, 40)
    host.show()
    hold = QTimer(host)
    hold.setSingleShot(True)
    fired, clicked = [], []
    hold.timeout.connect(lambda: fired.append(True))
    undo.clicked.connect(lambda: clicked.append(True))
    progress = SnoozeProgress(host, hold, inline=True, undo_button=undo)
    progress.start(300)
    QTest.mousePress(undo, Qt.MouseButton.LeftButton)
    qtbot.wait(350)
    assert not fired
    QTest.mouseRelease(undo, Qt.MouseButton.LeftButton, pos=undo.rect().bottomRight() + undo.rect().bottomRight())
    assert not clicked
    qtbot.waitUntil(lambda: bool(fired), timeout=1000)


def test_reduced_motion_keeps_a_static_indicator(qtbot, monkeypatch, cursor_away):
    monkeypatch.setattr(snooze_progress, "animations_enabled", lambda: False)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(300, 70)
    host.show()
    hold = QTimer(host)
    hold.setSingleShot(True)
    progress = SnoozeProgress(host, hold, inline=False)
    progress.start(500)
    assert progress.fraction() == 1.0
    assert not progress._frames.isActive()
    qtbot.wait(50)
    assert progress.fraction() == 1.0 and hold.isActive()
    progress.stop()
    assert not hold.isActive() and not progress.active


def test_the_line_follows_the_wall_clock_not_the_frame_ticks(
        qtbot, cursor_away, animated, monkeypatch):
    """The fill is linear on a monotonic deadline.

    Reading the hold's coarse ``remainingTime`` stepped the line: Windows'
    timer tick and the frame cadence do not divide the hold evenly, so the
    motion stalled and jumped instead of walking.
    """
    clock = [1000.0]
    monkeypatch.setattr(snooze_progress, "_clock", lambda: clock[0])
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(300, 70)
    host.show()
    hold = QTimer(host)
    hold.setSingleShot(True)
    progress = SnoozeProgress(host, hold, inline=True)
    progress.start(1000)

    clock[0] += 0.25
    assert progress.fraction() == pytest.approx(0.25, abs=0.01)
    clock[0] += 0.5
    assert progress.fraction() == pytest.approx(0.75, abs=0.01)

    progress._pause()
    clock[0] += 0.1
    assert progress.fraction() == pytest.approx(0.75, abs=0.01)
    progress._resume()
    clock[0] += 0.125
    assert progress.fraction() == pytest.approx(0.875, abs=0.01)
    progress.stop()


def test_progress_overlay_does_not_intercept_mouse(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    hold = QTimer(host)
    progress = SnoozeProgress(host, hold, inline=True)
    assert progress.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
