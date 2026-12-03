"""Background T6 mesh generation for the CAD workspace."""

from __future__ import annotations

import logging
import traceback

from PySide6.QtCore import QThread, Signal

from .. import api
from ..cad.geometry import Drawing

log = logging.getLogger(__name__)


class MeshWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, drawing, parent=None):
        super().__init__(parent)
        self.drawing = Drawing.from_dict(drawing.to_dict())

    def checkpoint(self):
        if self.isInterruptionRequested():
            raise api.SolveCancelled("Mesh generation cancelled.")

    def run(self):
        try:
            self.checkpoint()
            model = self.drawing.build_model(self.checkpoint)
            self.checkpoint()
        except api.SolveCancelled:
            self.cancelled.emit()
        except Exception:
            # Keep the full diagnostic trace; the dialog shows it and the caller logs it.
            log.exception("Mesh generation failed")
            self.failed.emit(traceback.format_exc())
        else:
            self.succeeded.emit(model)
