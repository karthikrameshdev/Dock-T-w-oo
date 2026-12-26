"""Entry point for Dock T(w)oo application."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QLockFile, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from dock_twoo.config import ConfigManager
from dock_twoo.icons import IconManager
from dock_twoo.os_integration.screen_manager import ScreenManager
from dock_twoo.server import WebConsoleServer
from dock_twoo.ui import DockTrayIcon


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Dock T(w)oo — Modern Secondary Dock Panel for Desktop"
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="Open the Configuration Console in the In-App Chromium browser at launch",
    )
    parser.add_argument(
        "--edge",
        choices=["left", "right", "top", "bottom"],
        help="Force dock screen edge ('left', 'right', 'top', or 'bottom')",
    )
    parser.add_argument(
        "--theme",
        choices=["system", "dark", "light"],
        help="Force theme mode",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset configuration to defaults",
    )

    parser.add_argument('--install',action='store_true',help='Install this native bundle for the current user')
    parser.add_argument('--no-autostart',action='store_true')
    parser.add_argument('--no-start',action='store_true')
    parser.add_argument('--verify-installation',action='store_true',help='Verify packaged runtime and assets without starting the dock')
    args = parser.parse_args()
    if args.install:
        if not getattr(sys,'frozen',False):parser.error('Use install.sh or install.ps1 from a source checkout.')
        from dock_twoo.installation import install_bundle
        source=Path(sys.executable).parent
        if sys.platform=='darwin':source=source.parent.parent
        install_bundle(source,autostart=not args.no_autostart,start=not args.no_start)
        return 0
    if args.verify_installation:
        import grpc,onnxruntime,sherpa_onnx,kokoro_onnx,sounddevice
        if sys.platform == 'darwin':
            import AppKit
            import ApplicationServices as AX
        from dock_twoo.brain.catalog import characters
        from dock_twoo.browser import chromium_engine_info
        raw_logo = IconManager.get_instance().get_raw_svg('logo')
        if not raw_logo:
            raise RuntimeError('Assets / SVG icons missing from installation!')
        cinfo = chromium_engine_info()
        import json
        ax_trusted = bool(AX.AXIsProcessTrusted()) if sys.platform == 'darwin' else True
        print(json.dumps({'characters':len(characters()),'runtime':'ready','frozen':bool(getattr(sys,'frozen',False)),'icons':'ready','chromium':cinfo.get('chromium_version','ready'),'ax_trusted':ax_trusted}),flush=True)
        return 0

    # Enable high-DPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setApplicationName("Dock T(w)oo")
    app.setOrganizationName("DockTwoo")
    app.setQuitOnLastWindowClosed(False)
    from dock_twoo.ui.lifecycle import GuiGarbageCollector
    gui_gc=GuiGarbageCollector(app)
    app.aboutToQuit.connect(lambda:gui_gc.stop(restore=False))

    # A second resident instance competes for the microphone and speaks over
    # the first one, even when its web console cannot bind the occupied port.
    lock_dir = Path.home() / '.dock2'
    lock_dir.mkdir(parents=True, exist_ok=True)
    instance_lock = QLockFile(str(lock_dir / 'application.lock'))
    if not instance_lock.tryLock(0):
        print('Dock T(w)oo is already running. Use its dock or console.')
        return 0

    # Hide from macOS default bottom dock panel (top bar & floating dock only)
    ScreenManager.configure_macos_accessory()

    # Initialize configuration and pre-instantiate BrainManager on main GUI thread
    config_mgr = ConfigManager()
    if args.reset:
        config_mgr.update(config_mgr.config.__class__().to_dict())
    if args.edge:
        config_mgr.update({"edge": args.edge})
    if args.theme:
        config_mgr.update({"theme_mode": args.theme})

    from dock_twoo.storage_migration import migrate_voice_storage
    migrate_voice_storage(config_mgr.config.get_storage_path())

    from dock_twoo.brain import get_brain_manager
    brain=get_brain_manager()
    from dock_twoo.keep_awake import get_keep_awake
    try:get_keep_awake().bind(config_mgr)
    except Exception as exc:brain.notifications.show('Could not restore Keep Live: '+str(exc))
    from dock_twoo.tracer import get_system_tracer
    from dock_twoo.browser import get_browser_manager
    tracer = get_system_tracer(config_mgr)
    browser_mgr = get_browser_manager(config_mgr.config.get_storage_path())
    config_mgr.config_updated.connect(
        lambda cfg: browser_mgr.apply_browser_settings(cfg.app_settings.get("browser", {}))
    )
    app.aboutToQuit.connect(browser_mgr.shutdown)
    app.aboutToQuit.connect(tracer.stop)
    app.aboutToQuit.connect(brain.shutdown)
    app.aboutToQuit.connect(lambda:print("[Dock T(w)oo] Clean application shutdown",flush=True))

    # Start Web Console Server
    web_server = WebConsoleServer(config_mgr)
    web_server.start()

    if args.console:
        QTimer.singleShot(0, web_server.open_browser)

    # Set App Icon
    icon_mgr = IconManager.get_instance()
    app_pixmap = icon_mgr.render_pixmap("logo", size=64, color="#FFFFFF")
    app.setWindowIcon(QIcon(app_pixmap))

    # Create Dock Window and Tray Icon
    from dock_twoo.displays import DisplayController
    dock = DisplayController(config_mgr, brain)
    app.aboutToQuit.connect(dock.close)

    tray = DockTrayIcon(dock, config_mgr)
    tray.show()

    # Clean termination on SIGINT (Ctrl+C)
    signal.signal(signal.SIGINT, lambda *args: app.quit())
    signal.signal(signal.SIGTERM, lambda *args: app.quit())

    try:
        ret = app.exec()
    finally:
        web_server.stop()
        from dock_twoo.keep_awake import get_keep_awake
        get_keep_awake().close()

    return ret


if __name__ == "__main__":
    sys.exit(main())
