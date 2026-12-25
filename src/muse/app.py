"""Starts the application: logging, the Qt application and the main window."""
import logging
import os
import signal
import sys
import threading
import traceback

from lib.vlc_plugin_cache import ensure_vlc_plugin_cache_if_stale
from muse.utils.config import config

# Before the imports below, which load VLC.
ensure_vlc_plugin_cache_if_stale(config.auto_fix_vlc_plugin_cache)

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QIcon

from lib.app_paths import resource_path
from lib.ffmpeg_handler import FFmpegHandler
from lib.logging_setup import get_logger
from lib.translations import I18N
from muse.ui.main_window import MainWindow
from muse.utils.crash_log import enable_fault_log
from muse.utils.unpack_cleanup import remove_stale_unpack_dirs
from muse.utils.version import describe as describe_version, source_drift

logger = get_logger(__name__)
_ = I18N._


_QT_MSG_LOG_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _log_qt_message(msg_type, context, message):
    logger.log(_QT_MSG_LOG_LEVELS.get(msg_type, logging.WARNING), "Qt: %s", message)


def _route_qt_messages_to_logger():
    """Send Qt's own warnings and errors through the app logger.

    Qt's default handler writes byte strings to the C-level stderr. A Nuitka
    build with --windows-console-mode=attach puts that stream in wide-character
    (_O_U8TEXT) mode, and the C runtime aborts the process (0xc0000409 in
    ucrtbase.dll) on a byte write to it, so any Qt warning would kill the app.
    """
    qInstallMessageHandler(_log_qt_message)


def _report_source_drift(window):
    """In a build, log whether the source checkout it was built from has
    changed since, and tell the user with a toast when it has."""
    try:
        result = source_drift()
    except Exception as e:
        logger.error(_("Could not compare this build with its source checkout: {0}").format(e))
        return
    if result:
        drifted, message = result
        if drifted:
            logger.warning(message)
            window.toast(_("This build no longer matches its source code. See the log for details."))
        else:
            logger.info(message)


def _smoke_test(expect_oqs: bool = False) -> int:
    """Check that a build can start, without opening a window. Returns an exit code."""
    from PySide6.QtGui import QImageReader
    from muse.utils.smoke_test import SmokeTest

    smoke = SmokeTest()
    smoke.run_all(expect_oqs=expect_oqs)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _route_qt_messages_to_logger()
    qt_app = QApplication([])
    reader = QImageReader(resource_path("assets", "icon.png"))
    can_read = reader.canRead()
    smoke.check("app icon (PNG image plugin)", can_read, "" if can_read else reader.errorString())
    qt_app.quit()
    return smoke.result()


def main():
    if "--smoke-test" in sys.argv[1:]:
        try:
            exit_code = _smoke_test(expect_oqs="--expect-oqs" in sys.argv[1:])
        except Exception:
            # An error in a check must fail the smoke test, not end it with status 0.
            traceback.print_exc()
            exit_code = 1
        sys.exit(exit_code)
    logger.info(describe_version())
    try:
        enable_fault_log()
    except Exception as e:
        logger.error(_("Could not open the fault log: {0}").format(e))
    _route_qt_messages_to_logger()
    app = QApplication(sys.argv)
    app.setApplicationName("Muse")
    # Set application-level icon (used for taskbar, Alt+Tab, etc.)
    # Note: The title bar icon is set separately in MainWindow.__init__
    icon_path = resource_path("assets", "icon.png")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    window = MainWindow()
    # Set default size before restoring geometry (in case no saved geometry exists)
    window.resize(1200, 700)
    # Restore saved window geometry (handled by SmartMainWindow)
    window.restore_window_geometry()
    window.show()
    if not FFmpegHandler.ffmpeg_available:
        QTimer.singleShot(0, lambda: window.alert(
            _("FFmpeg not found"),
            _("Muse needs FFmpeg to play tracks, but ffmpeg was not found on PATH. "
              "Install FFmpeg, then restart Muse. See the README for details."),
            kind="warning",
        ))
    threading.Thread(target=remove_stale_unpack_dirs, name="unpack-cleanup", daemon=True).start()
    # Runs git, which can take a moment.
    threading.Thread(target=_report_source_drift, args=(window,), name="source-drift", daemon=True).start()

    def graceful_shutdown(*args):
        logger.info(_("Caught signal, shutting down gracefully..."))
        window.close()  # Triggers closeEvent which handles everything

    try:
        signal.signal(signal.SIGINT, graceful_shutdown)
        signal.signal(signal.SIGTERM, graceful_shutdown)
    except (ValueError, AttributeError):
        pass

    sys.exit(app.exec())
