"""Per-user appearance settings. Never modify the original wallpaper."""

import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QMessageBox,
    QPushButton,
    QSlider,
)

DEFAULTS = {
    "mode": "Solid Color",
    "color": "#10141d",
    "brightness": 75,
    "blur": 0,
    "opacity": 93,
    "fit": "Cover",
}


def wallpaper():
    return (
        Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
        / "background"
        / "wallpaper.img"
    )


def read_image(path):
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as im:
        if im.width * im.height > 50000000:
            raise ValueError("Image too large")
        im.thumbnail((3000, 3000))
        return ImageOps.exif_transpose(im).convert("RGB")


def replace_image(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with (
            source.open("rb") as src,
            tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp,
        ):
            path = Path(tmp.name)
            shutil.copyfileobj(src, tmp)
        image = read_image(path)
        os.replace(path, target)
        return image
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def background(image, opts, size):
    out = QPixmap(size)
    out.fill(QColor(opts["color"]))
    if image is None or opts["mode"] != "Image":
        return out
    from PySide6.QtGui import QPainter

    box = (size.width(), size.height())
    fit = opts["fit"]
    if fit == "Cover":
        im = ImageOps.fit(image, box)
    elif fit == "Contain":
        im = ImageOps.contain(image, box)
    else:
        im = image.resize(box)
    im = ImageEnhance.Brightness(im).enhance(opts["brightness"] / 100)
    if opts["blur"]:
        im = im.filter(ImageFilter.GaussianBlur(opts["blur"]))
    painter = QPainter(out)
    painter.drawImage(
        (box[0] - im.width) // 2, (box[1] - im.height) // 2, ImageQt(im.convert("RGBA"))
    )
    painter.end()
    return out


def stylesheet(opacity):
    return """
    QWidget {color:#edf2ff;font:14px 'Segoe UI','DejaVu Sans';}
    QDialog,QMenu,QComboBox QAbstractItemView {background:#181e2b;}
    QFrame#panel {background:rgba(27,34,49,ALPHA);border:1px solid #343e54;border-radius:15px}
    QLabel#brand {font-size:20px;font-weight:700}
    QLabel#logo {background:#326bfa;border-radius:11px;font-size:24px;font-weight:bold}
    QLabel#sub {color:#abb8d0;font-size:13px}
    QLabel#heading {font-size:16px;font-weight:600}
    QLineEdit,QSpinBox,QComboBox {background:#101623;color:#e7edff;border:1px solid #374258;border-radius:8px;padding:9px;selection-background-color:#3762ae}
    QLineEdit:focus,QSpinBox:focus {border-color:#639cff}
    QPushButton {background:#29354b;border:1px solid #39465e;border-radius:8px;padding:9px 15px;font-weight:600}
    QPushButton:hover {background:#364766}
    QPushButton:checked {color:#a7caff;background:#213e72;border-color:#3b64a4}
    QPushButton#start {background:#316bf2;border-color:#316bf2;color:white;padding:10px 28px}
    QPushButton#start:hover {background:#4584ff}
    QPushButton:disabled,QPushButton#start:disabled {background:#242c3e;color:#8593b0;border-color:#343e54}
    QProgressBar {border:0;background:#303b51;border-radius:4px}
    QProgressBar::chunk {background:#498aff;border-radius:4px}
    QTableView {background:transparent;border:0;gridline-color:#354058;selection-background-color:#273e61}
    QHeaderView::section {background:#212b3e;color:#a9b8d1;border:0;padding:7px;text-align:left}
    QScrollBar:vertical {background:#151c2b;width:10px;border-radius:5px}
    QScrollBar::handle:vertical {background:#495b79;min-height:30px;border-radius:5px}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0px}
    QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent}
    QToolTip {background:#192136;color:white;border:1px solid #536482}
    """.replace("ALPHA", str(round(255 * opacity / 100)))


class Appearance(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        self.setWindowTitle("Background settings")
        self.setMinimumWidth(385)
        layout = QFormLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        self.controls = {}
        for key, values in [
            ("mode", ["Solid Color", "Image"]),
            ("fit", ["Cover", "Contain", "Stretch"]),
            ("brightness", 150),
            ("blur", 30),
            ("opacity", 100),
        ]:
            if isinstance(values, list):
                widget = QComboBox()
                widget.addItems(values)
                widget.setCurrentText(window.opts[key])
                widget.currentTextChanged.connect(lambda v, k=key: self.change(k, v))
            else:
                widget = QSlider(Qt.Horizontal)
                widget.setRange(50 if key == "opacity" else 0, values)
                widget.setValue(window.opts[key])
                widget.valueChanged.connect(lambda v, k=key: self.change(k, v))
            self.controls[key] = widget
            layout.addRow(key.capitalize(), widget)
        for name, slot in [
            ("Choose color", self.color),
            ("Choose image…", self.choose),
            ("Reset Default", self.reset),
            ("Done", self.accept),
        ]:
            button = QPushButton(name)
            button.clicked.connect(slot)
            layout.addRow(button)

    def change(self, key, value):
        if key == "mode" and value == "Image" and self.w.image is None:
            self.controls["mode"].setCurrentText("Solid Color")
            self.choose()
            return
        self.w.opts[key] = value
        self.w.settings.setValue(key, value)
        if key == "opacity":
            self.w.setStyleSheet(stylesheet(value))
        else:
            self.w.redraw.start(90)

    def color(self):
        c = QColorDialog.getColor(QColor(self.w.opts["color"]), self)
        if c.isValid():
            self.change("color", c.name())
            self.controls["mode"].setCurrentText("Solid Color")

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose background", "", "Image (*.jpg *.jpeg *.png *.webp)"
        )
        if path:
            try:
                self.w.image = replace_image(Path(path), wallpaper())
            except (OSError, ValueError, Image.DecompressionBombError):
                QMessageBox.warning(
                    self,
                    "Background",
                    "Cannot use this image. Choose another image up to 50 MP.",
                )
                return
            self.controls["mode"].setCurrentText("Image")
            self.w.redraw.start(1)

    def reset(self):
        try:
            wallpaper().unlink(missing_ok=True)
        except OSError:
            QMessageBox.warning(self, "Background", "Could not remove the saved copy.")
            return
        self.w.image = None
        for k, v in DEFAULTS.items():
            self.change(k, v)
        self.accept()
