"""Ponto de entrada do aplicativo."""

from __future__ import annotations

import sys

from PySide6.QtCore import QCoreApplication, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from . import __app_name__, __version__


def main() -> int:
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    QCoreApplication.setOrganizationName(__app_name__)
    QCoreApplication.setApplicationName(__app_name__)
    QCoreApplication.setApplicationVersion(__version__)

    app = QApplication(sys.argv)
    app.setDesktopFileName("notas")
    app.setStyle("Fusion")  # base neutra e previsível para o QSS

    font = QFont("Inter")
    font.setPointSizeF(10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)

    # Importado depois do QApplication (exigência do QtWebEngine).
    from .window import MainWindow

    window = MainWindow()
    window.show()
    QTimer.singleShot(0, window.start)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
