"""Obca aplikacja: kliknięcie wkłada dane do schowka, przeciągnięcie zaczyna drag & drop."""
import sys

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QColor, QDrag, QImage
from PySide6.QtWidgets import QApplication, QWidget

mode, files = sys.argv[1], sys.argv[2:]


def mime():
    m = QMimeData()
    if "image" in mode:
        image = QImage(300, 200, QImage.Format.Format_RGB32)
        image.fill(QColor("#cc4444"))
        m.setImageData(image)
    if "text" in mode:
        m.setText("tekst z innej aplikacji")
    if files:
        m.setUrls([QUrl.fromLocalFile(f) for f in files])
    return m


class W(QWidget):
    def mousePressEvent(self, e):
        self.at = e.position().toPoint()
        if "drag" not in mode:
            QApplication.clipboard().setMimeData(mime())
            self.setWindowTitle("ZRODLO gotowe")

    def mouseMoveEvent(self, e):
        if "drag" in mode and e.buttons() & Qt.MouseButton.LeftButton and (e.position().toPoint() - self.at).manhattanLength() > 8:
            d = QDrag(self)
            d.setMimeData(mime())
            d.setHotSpot(QPoint(0, 0))
            d.exec(Qt.DropAction.CopyAction)


a = QApplication(sys.argv[:1])
w = W()
w.setWindowTitle("ZRODLO")
w.setStyleSheet("background:#345")
w.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
w.resize(260, 200)
w.show()
a.exec()
