"""Status bar: hints, live coordinates and drawing toggles.

Toggles mirror the SlipSurfaceIQ-LE CAD status bar: SNAP / GRID / ORTHO
keys F9 / F7 / F8 / F3, AutoCAD style. Toggles only affect canvases that
are currently drawing (the CAD dialog); the result canvas ignores them.
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QStatusBar, QToolButton

TOGGLE_CSS = (
    "QToolButton{border:1px solid transparent;border-radius:3px;padding:1px 6px;"
    "color:#5b6b78;background:transparent;font-weight:bold;}"
    "QToolButton:checked{color:#ffffff;background:#156798;border-color:#0f5680;}"
    "QToolButton:disabled{color:#8d9aa4;background:transparent;border-color:transparent;}"
)


class CadStatusBar(QStatusBar):
    def __init__(self, parent=None, with_toggles: bool = True, shortcuts: bool = True) -> None:
        super().__init__(parent)
        self.showMessage("Ready · Units kN, m, kPa · Tension positive in stress")
        self.coords = QLabel("x: —   y: —")
        self.coords.setMinimumWidth(190)
        self.addPermanentWidget(self.coords)
        self.toggles: dict[str, QToolButton] = {}
        self._canvas = None
        if with_toggles:
            for name, key, tip in (
                ("SNAP", "F9", "Snap to grid points"),
                ("GRID", "F7", "Show the grid"),
                ("ORTHO", "F8", "Constrain to horizontal/vertical"),
                ("OSNAP", "F3", "Snap to object end and mid points"),
            ):
                b = QToolButton()
                b.setText(name)
                b.setCheckable(True)
                b.setStyleSheet(TOGGLE_CSS)
                b.setToolTip(f"{tip} ({key})")
                self.addPermanentWidget(b)
                self.toggles[name.lower()] = b
                if shortcuts:
                    sc = QShortcut(QKeySequence(key), parent or self)
                    sc.setContext(Qt.ShortcutContext.WindowShortcut)
                    sc.activated.connect(b.toggle)

    def add_fit_button(self, action) -> None:
        """Icon-only fit-view control on the status bar (bottom of the window)."""
        button = QToolButton()
        button.setObjectName("fit_view")
        button.setDefaultAction(action)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setAutoRaise(True)
        button.setIconSize(QSize(16, 16))
        button.setStyleSheet(
            "QToolButton{border:1px solid transparent;border-radius:3px;padding:2px;"
            "background:transparent;min-height:16px;min-width:16px;}"
            "QToolButton:hover{background:#dcecf7;border-color:#6e9dbb;}"
            "QToolButton:disabled{background:transparent;}"
        )
        self.insertPermanentWidget(0, button)
        self.fit_button = button

    def attach(self, canvas) -> None:
        """Bind toggles to a CAD canvas (the one used for drawing)."""
        self._canvas = canvas
        canvas.cursor_changed.connect(lambda t: self.showMessage(t, 8000))
        osnap = self.toggles.get("osnap")
        if osnap is not None:
            osnap.setChecked(canvas.object_snapping)
            osnap.toggled.connect(lambda on: setattr(canvas, "object_snapping", on))
        snap = self.toggles.get("snap")
        grid = self.toggles.get("grid")
        ortho = self.toggles.get("ortho")
        if snap is not None:
            snap.blockSignals(True)
            snap.setChecked(canvas.snapping)
            snap.blockSignals(False)
            snap.toggled.connect(lambda on: setattr(canvas, "snapping", on))
        if grid is not None:
            grid.blockSignals(True)
            grid.setChecked(canvas.grid_visible)
            grid.blockSignals(False)
            grid.toggled.connect(canvas.set_grid_visible)
        if ortho is not None:
            ortho.blockSignals(True)
            ortho.setChecked(canvas.ortho)
            ortho.blockSignals(False)
            ortho.toggled.connect(lambda on: setattr(canvas, "ortho", on))

    def show_coords(self, x: float, y: float) -> None:
        self.coords.setText(f"x: {x:10.3f}   y: {y:10.3f}")

    def showMessage(self, text: str, timeout: int | None = 0) -> None:  # noqa: N802 (Qt API)
        super().showMessage(text, 0 if timeout is None else timeout)
