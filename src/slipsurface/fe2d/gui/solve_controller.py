"""Solve orchestration for the desktop shell.

The long-running, signal-driven analysis lifecycle lives here so
:mod:`~slipsurface.fe2d.gui.app` stays a window-composition module. This mixin
only coordinates widgets and :class:`SolveWorker`; numerical work stays in
``fem``.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from .worker import SolveWorker


class SolveControllerMixin:
    def start_solve(self):
        if self.busy or not self._require_model():
            return
        from .mesh_quality import mesh_quality_report

        quality = mesh_quality_report(self.model.mesh)
        if quality.nonpositive_jacobian_elements:
            QMessageBox.warning(
                self,
                "Cannot compute · invalid element Jacobian",
                quality.summary()
                + "\n\nRegenerate or repair the mesh before solving.",
            )
            return
        self.show_results()
        self.cad.setEnabled(False)
        self.result = None
        for a in self.export_actions:
            a.setEnabled(False)
        self.log.clear()
        self.progress.setValue(0)
        self.draw()
        self._sync_interpret_window()
        try:
            worker = SolveWorker(self.model, self)
        except Exception as exc:
            self.cad.setEnabled(True)
            self.show_error(str(exc))
            return
        self.worker = worker
        self._open_analysis_progress()
        for a in [*self.edit_actions, self.run_action]:
            a.setEnabled(False)
        self.stop_action.setEnabled(True)
        worker.progress.connect(self.on_progress)
        worker.succeeded.connect(self.on_success)
        worker.failed.connect(self.on_failure)
        worker.cancelled.connect(self.on_cancelled)
        worker.finished.connect(self.on_finished)
        worker.start()
        self.workflow.set_current(6, emit=False)
        self._update_guidance()

    def _open_analysis_progress(self):
        """Non-modal stage/iteration monitor; computation remains in SolveWorker."""
        old = getattr(self, "analysis_dialog", None)
        if old is not None:
            try:
                old.close()
                old.deleteLater()
            except RuntimeError:
                pass
        dlg = QDialog(self)
        dlg.setWindowTitle("Analysis progress · stages and iterations")
        dlg.resize(660, 420)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        layout = QVBoxLayout(dlg)
        self.analysis_stage_label = QLabel("Preparing analysis…")
        layout.addWidget(self.analysis_stage_label)
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setRange(0, 100)
        layout.addWidget(self.analysis_progress)
        self.analysis_log = QPlainTextEdit()
        self.analysis_log.setReadOnly(True)
        layout.addWidget(self.analysis_log, 1)
        stop = QPushButton("Stop analysis")
        stop.clicked.connect(self.cancel_solve)
        layout.addWidget(stop)
        self.analysis_stop_button = stop
        self.analysis_dialog = dlg
        dlg.show()

    @Slot(object)
    def on_progress(self, event):
        res_text = f"{event.residual:.3g}" if event.residual is not None else "-"
        if event.completed:
            self.progress.setValue(round(100 * (event.stage_index + 1) / event.stage_count))
            self.log.appendPlainText(f"{event.stage} · completed · λ={event.lam:.6g}")
        elif event.accepted:
            self.log.appendPlainText(
                f"{event.stage} · λ={event.lam:.6g} · "
                f"{event.iteration} iterations · R={res_text}"
            )
        self.statusBar().showMessage(
            f"{event.stage} · λ={event.lam:.5g} · iteration {event.iteration}"
        )
        if hasattr(self, "analysis_dialog") and self.analysis_dialog is not None:
            pct = round(
                100 * (event.stage_index + int(event.completed)) / max(1, event.stage_count)
            )
            self.analysis_progress.setValue(pct)
            self.analysis_stage_label.setText(
                f"Stage {event.stage_index + 1}/{event.stage_count}: {event.stage} · "
                f"{pct}% · load factor λ={event.lam:.5g}"
            )
            self.analysis_log.appendPlainText(
                f"{event.stage} | λ={event.lam:.6g} | iteration {event.iteration} | "
                f"residual {res_text} | "
                + ("completed" if event.completed else
                   "accepted" if event.accepted else "iterating")
            )

    @Slot(object)
    def on_success(self, result):
        self.set_model(result.model, result, self.path, dirty=True)
        self.workflow.set_current(7, emit=False)
        self.progress.setValue(100)
        self.log.appendPlainText("Analysis completed. Results are ready to save.")
        if hasattr(self, "analysis_dialog") and self.analysis_dialog is not None:
            self.analysis_progress.setValue(100)
            self.analysis_stage_label.setText("100% · Analysis completed")
            self.analysis_stop_button.setEnabled(False)

    @Slot(str)
    def on_failure(self, message):
        self.log.appendPlainText(message)
        if hasattr(self, "analysis_log"):
            self.analysis_log.appendPlainText("FAILED: " + message)
            self.analysis_stop_button.setEnabled(False)
        self.statusBar().showMessage("Solve failed; no result was produced. Inspect the log.")

    @Slot()
    def on_cancelled(self):
        self.log.appendPlainText("Analysis cancelled. No result was produced.")
        if hasattr(self, "analysis_log"):
            self.analysis_log.appendPlainText("Analysis cancelled.")
            self.analysis_stop_button.setEnabled(False)
        self.statusBar().showMessage("Cancelled")

    @Slot()
    def on_finished(self):
        self.cad.setEnabled(True)
        worker, self.worker = self.worker, None
        worker.deleteLater()
        for a in [*self.edit_actions, self.run_action]:
            a.setEnabled(True)
        self.stop_action.setEnabled(False)
        self._update_guidance()
        if self._closing:
            self.close()

    def cancel_solve(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.stop_action.setEnabled(False)
            self.statusBar().showMessage(
                "Cancel requested; the current operation is finishing safely…"
            )
