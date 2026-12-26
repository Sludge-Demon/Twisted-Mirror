from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6 import QtPdf  # noqa: F401 - anchors Qt PDF in standalone builds
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle

from .constants import APP_NAME, APP_VERSION, ORGANIZATION_NAME
from .context_guard import install_target_context_filter
from .metadata_controller import MetadataController
from .media_controller import MediaController
from .qt_controller import AppController


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--portable", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--screenshot", metavar="PNG")
    parser.add_argument("--help", action="store_true")
    return parser


def configure_qt_style() -> None:
    """Force the customizable Basic style before constructing QML controls."""
    os.environ["QT_QUICK_CONTROLS_STYLE"] = "Basic"
    QQuickStyle.setStyle("Basic")


def main(argv: list[str] | None = None) -> int:
    args, qt_args = _parser().parse_known_args(argv)
    if args.help:
        print(
            "Twisted Mirror GUI\n\n"
            "  --portable    Keep settings beside the application (default: per-user settings)\n"
            "  --smoke-test  Launch briefly and exit (packaging diagnostics)\n"
            "  --screenshot  Render the main window to a PNG and exit"
        )
        return 0

    configure_qt_style()
    application = QGuiApplication([sys.argv[0], *qt_args])
    application.setApplicationName(APP_NAME)
    application.setApplicationDisplayName(APP_NAME)
    application.setApplicationVersion(APP_VERSION)
    application.setOrganizationName(ORGANIZATION_NAME)

    package_root = Path(__file__).resolve().parent
    icon_path = package_root / "assets" / "twisted-mirror.svg"
    application.setWindowIcon(QIcon(str(icon_path)))

    engine = QQmlApplicationEngine()
    packaged = bool(globals().get("__compiled__")) or bool(
        getattr(sys, "frozen", False)
    )
    # A packaging smoke test must never migrate/read/write actual user
    # preferences, regardless of launch flags or environment variables.
    smoke_settings=tempfile.TemporaryDirectory(prefix="tm-smoke-settings-") if args.smoke_test else None
    controller = AppController(
        portable=args.portable,
        import_portable=packaged and not args.portable and not args.smoke_test,
        settings_base_dir=Path(smoke_settings.name) if smoke_settings else None,
    )
    metadata_controller = MetadataController()
    media_controller = MediaController()
    controller.setParent(engine)
    metadata_controller.setParent(engine)
    media_controller.setParent(engine)
    metadata_controller.messageRequested.connect(controller.messageRequested.emit)
    metadata_controller.saved.connect(
        controller.reloadAfterMetadataSave
    )
    media_controller.messageRequested.connect(controller.messageRequested.emit)
    media_controller.documentSaved.connect(
        lambda path: controller.operationCompleted.emit(
            "Document saved", f"Saved an edited copy to:\n\n{path}"
        )
    )
    engine.rootContext().setContextProperty("controller", controller)
    engine.rootContext().setContextProperty("metadataController", metadata_controller)
    engine.rootContext().setContextProperty("mediaController", media_controller)
    qml_path = package_root / "qml" / "Main.qml"
    engine.load(QUrl.fromLocalFile(str(qml_path)))
    if not engine.rootObjects():
        if smoke_settings is not None:
            smoke_settings.cleanup()
        return 2

    context_filter = install_target_context_filter(application, engine.rootObjects()[0], controller.contextGuard)

    if args.screenshot:
        screenshot_path = Path(args.screenshot).expanduser().resolve()

        def capture() -> None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            window = engine.rootObjects()[0]
            image = window.grabWindow()
            application.exit(0 if image.save(str(screenshot_path), "PNG") else 3)

        QTimer.singleShot(1200, capture)
    elif args.smoke_test:
        QTimer.singleShot(1500, application.quit)
    exit_code = application.exec()

    # Tear down the QML object tree while its context object is still alive. This
    # prevents spurious "controller is null" binding warnings during shutdown.
    application.removeEventFilter(context_filter)
    for root_object in engine.rootObjects():
        root_object.setVisible(False)
        root_object.deleteLater()
    application.processEvents()
    if smoke_settings is not None:
        smoke_settings.cleanup()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
