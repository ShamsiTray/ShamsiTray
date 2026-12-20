"""Tests for utils.logger: shared rotating handlers, dedup setup, the
benign-Qt-warning filter and the Qt message-handler routing."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import APP_CONFIG
from utils import logger as logger_module


@pytest.fixture
def fresh_shared_handlers(monkeypatch):
    """Reset the module-global shared-handler cache so handlers are rebuilt
    against the current (temp) user-data paths, and restore afterwards."""
    # What must survive: every handler already attached to a logger, which is
    # what an import-time ``setup_logging`` left behind. Reading
    # ``_shared_handlers`` alone answers [] here, because the autouse redirect
    # clears it before this fixture runs - and a teardown judging against that
    # empty list detaches the shared handlers from every module logger for the
    # rest of the session.
    original = {handler
                for configured in logging.root.manager.loggerDict.values()
                if isinstance(configured, logging.Logger)
                for handler in configured.handlers}
    monkeypatch.setattr(logger_module, "_shared_handlers", [])
    yield
    # Detach handlers created during the test from any lingering loggers.
    for name in list(logging.root.manager.loggerDict):
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            if h not in original and h not in logger_module._shared_handlers:
                lg.removeHandler(h)
                try:
                    h.close()
                except Exception:
                    pass


def test_formatter_has_millisecond_precision():
    fmt = logger_module.QLoggingFormatter("[%(levelname)s] %(message)s")
    record = logging.LogRecord("n", logging.INFO, "p", 1, "hello", None, None)
    stamp = fmt.formatTime(record)
    # 'YYYY-MM-DD HH:MM:SS,mmm' - the millisecond field is zero-padded.
    parts = stamp.split(",")
    assert len(parts) == 2
    assert len(parts[1]) == 3
    assert 0 <= int(parts[1]) <= 999


def test_formatter_honors_explicit_datefmt():
    fmt = logger_module.QLoggingFormatter("%(message)s")
    record = logging.LogRecord("n", logging.INFO, "p", 1, "m", None, None)
    stamp = fmt.formatTime(record, "%Y-%m-%dT%H")
    # The custom ',mmm' millisecond suffix must NOT be appended when an
    # explicit datefmt is given (its own 'T' literal marks the hour).
    assert "T" in stamp
    assert "," not in stamp


def test_setup_logging_writes_to_rotating_file(user_data, fresh_shared_handlers):
    logger = logger_module.setup_logging("logger-test-file")
    logger.info("rotating-file-probe")
    for handler in logger.handlers:
        handler.flush()
    content = APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")
    assert "rotating-file-probe" in content
    assert "[INFO]" in content


def test_handler_bootstrap_pre_creates_nothing(fresh_shared_handlers,
                                               monkeypatch, tmp_path):
    """Building the shared handlers must not ensure the user-data dirs (and
    the delayed file handler must not be opened yet): the boot self-heal of
    an interrupted portable update only observes the store ABSENT, and an
    import-time ensure once pre-created the dir ahead of it and made the
    state unrepairable."""
    # Suite-wide redirect sits on the handler class; this pin judges the
    # builder against its own redirected paths, so it needs the real class.
    monkeypatch.setattr(logger_module, "RotatingFileHandler",
                        RotatingFileHandler)
    ensured = []
    real_ensure = APP_CONFIG.ensure_user_data_dirs
    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs",
                        lambda: ensured.append(True) or real_ensure())
    logs_dir = tmp_path / "healed-later" / "logs"
    monkeypatch.setattr(APP_CONFIG, "USER_LOG_DIR", logs_dir)
    monkeypatch.setattr(APP_CONFIG, "LOG_FILE_PATH", logs_dir / "shamsitray.log")

    logger = logger_module.setup_logging("logger-test-lazy-build")

    assert any(isinstance(h, RotatingFileHandler) for h in logger.handlers)
    assert ensured == []
    assert not logs_dir.exists()                    # no import-time strays

    # Production ordering: main() ensures right after the heal, so the first
    # record opens the delayed handler against an existing dir.
    APP_CONFIG.ensure_user_data_dirs()
    assert ensured == [True]
    logger.info("probe")
    assert "probe" in APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")


def test_import_time_loggers_are_re_pointed_at_the_test_sink(tmp_path):
    """A module that configures its logger in its own body holds the handlers
    built before the redirect fixture ran. Those must end up on this test's
    sink: left alone they write every record of that module into the
    developer's real rotating log for the whole run."""
    import utils.holiday_io  # noqa: F401 - importing it is the subject

    # pytest's own capture handler is attached to every non-propagating logger
    # while a test runs, so the file handler is not necessarily the first one.
    handlers = [h for h in logging.getLogger("utils.holiday_io").handlers
                if isinstance(h, logging.FileHandler)]
    assert handlers
    assert Path(handlers[0].baseFilename) == (
        tmp_path / "appdata" / "logs" / "shamsitray.log")


def test_update_checker_logs_its_verdicts_to_the_shared_file(user_data):
    """The check's own answers - which source replied, why a round failed - are
    INFO records. A bare getLogger leaves the logger handlerless and
    propagating into the root's WARNING, so all of them were dropped and the
    log the user sends could not say whether the update feed was even asked."""
    from core import update_checker

    assert update_checker.logger.propagate is False
    assert update_checker.logger.level == logging.INFO

    update_checker.logger.info("update-source-probe")
    for handler in update_checker.logger.handlers:
        handler.flush()
    assert "update-source-probe" in APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")


def test_setup_logging_is_idempotent(fresh_shared_handlers):
    logger = logger_module.setup_logging("logger-test-idempotent")
    count = len(logger.handlers)
    assert count >= 1
    again = logger_module.setup_logging("logger-test-idempotent")
    assert again is logger
    assert len(again.handlers) == count  # no duplicate handlers
    assert again.propagate is False


def test_benign_qt_warning_matches_both_known_noise_lines():
    assert logger_module.is_benign_qt_warning(
        "QIODevice::read (QSslSocket): device not open")
    assert logger_module.is_benign_qt_warning(
        "QFont::setPointSize: Point size <= 0 (-1), must be greater than 0")
    # Substring match: surrounding context from Qt must not hide the match.
    assert logger_module.is_benign_qt_warning(
        "prefix QIODevice::read (QSslSocket): device not open suffix")


def test_benign_qt_warning_keeps_real_problems():
    assert not logger_module.is_benign_qt_warning("QIODevice::read: real problem")
    assert not logger_module.is_benign_qt_warning("QFont::setPointSizeF: weird")
    assert not logger_module.is_benign_qt_warning("")


def _prebind_qt_general() -> None:
    """Bind the app's shared handlers to qt.general before a test emits.

    Pytest attaches its own LogCaptureHandlers to qt.* loggers as records
    flow through them, which defeats ``setup_logging``'s only-if-empty guard
    for later tests in the same module. Clearing first and binding up-front
    keeps the file handler on the current (temp) path regardless."""
    qt_logger = logging.getLogger("qt.general")
    qt_logger.handlers.clear()
    logger_module.setup_logging("qt.general")


def test_qt_message_handler_routes_and_filters(user_data, fresh_shared_handlers):
    from PySide6.QtCore import qInstallMessageHandler, qWarning

    _prebind_qt_general()
    logger_module.install_qt_message_handler()
    try:
        qWarning("QIODevice::read (QSslSocket): device not open")  # benign: dropped
        qWarning("qt-routing-problem-probe")                       # real: logged
    finally:
        qInstallMessageHandler(None)  # restore Qt's default handler

    for handler in logging.getLogger("qt.general").handlers:
        handler.flush()
    content = APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")
    assert "qt-routing-problem-probe" in content
    assert "QIODevice::read (QSslSocket)" not in content


def test_qt_message_handler_survives_reinstall(user_data, fresh_shared_handlers):
    """Installing the handler twice must not break message routing."""
    from PySide6.QtCore import qInstallMessageHandler, qWarning

    _prebind_qt_general()
    logger_module.install_qt_message_handler()
    logger_module.install_qt_message_handler()
    try:
        qWarning("qt-reinstall-probe")
    finally:
        qInstallMessageHandler(None)
    for handler in logging.getLogger("qt.general").handlers:
        handler.flush()
    assert "qt-reinstall-probe" in APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")


def test_qt_critical_with_benign_text_is_still_logged(user_data, fresh_shared_handlers):
    """The benign filter is a WARNING filter: a critical that happens to carry
    one of those substrings must still reach the log, at its own severity."""
    from PySide6.QtCore import QtMsgType

    _prebind_qt_general()
    logger_module._log_qt_message(
        QtMsgType.QtCriticalMsg,
        SimpleNamespace(category=""),
        "QIODevice::read (QSslSocket): device not open",
    )
    for handler in logging.getLogger("qt.general").handlers:
        handler.flush()
    content = APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")
    assert "QIODevice::read (QSslSocket)" in content
    assert "[ERROR]" in content


def test_qt_fatal_with_benign_text_still_terminates(user_data, fresh_shared_handlers):
    """The fatal path must survive the benign filter: dropping the warning with
    the same text must not drop the SystemExit a fatal relies on."""
    from PySide6.QtCore import QtMsgType

    _prebind_qt_general()
    with pytest.raises(SystemExit):
        logger_module._log_qt_message(
            QtMsgType.QtFatalMsg,
            SimpleNamespace(category=""),
            "QIODevice::read (QSslSocket): device not open",
        )
    for handler in logging.getLogger("qt.general").handlers:
        handler.flush()
    content = APP_CONFIG.LOG_FILE_PATH.read_text(encoding="utf-8")
    assert "QIODevice::read (QSslSocket)" in content
    assert "[CRITICAL]" in content
