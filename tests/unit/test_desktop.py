"""Offscreen native desktop acceptance: identical engine, saved data and safe cancellation."""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest

pytest.importorskip("PySide6")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDockWidget

from slipsurface.fe2d import api
from slipsurface.fe2d.gui.app import MainWindow
from slipsurface.fe2d.gui.dialogs import StageDialog, sample_model


@pytest.fixture
def application(qt_app):
    return qt_app


def finish(window, application, timeout=30):
    end = time.monotonic() + timeout
    while window.busy and time.monotonic() < end:
        application.processEvents()
        QTest.qWait(10)
    assert not window.busy, "worker did not stop"
    application.processEvents()


def test_native_solve_equals_script_and_project_roundtrip(application, tmp_path):
    window = MainWindow()
    window.set_model(sample_model(nx=2, ny=2))
    window.show()
    expected = api.run(window.model)
    window.start_solve()
    assert not window.run_action.isEnabled()
    finish(window, application)
    assert window.result is not None, window.log.toPlainText()
    assert np.array_equal(window.result.last.u, expected.last.u)
    assert np.array_equal(window.result.last.sig["soil"], expected.last.sig["soil"])
    window.fields.setCurrentText("syy")
    assert window.canvas.constant_field  # roundoff must not become a false contour
    assert window.progress.value() == 100
    assert window.canvas.cell_count == sum(b.ne for b in expected.model.mesh.continuum_blocks())
    path = tmp_path / "desktop.ssproj"
    window.save_path(path)
    other = MainWindow()
    other.open_path(path)
    assert np.array_equal(other.result.last.u, expected.last.u)
    assert other.selected_stage().name == expected.last.name
    assert other.progress.value() == 100
    window.close()
    other.close()


def test_cancel_never_becomes_success_or_retains_previous_result(application, monkeypatch):
    from slipsurface.fe2d.gui import worker

    real_run = worker.api.run

    def cancellable(model, *, progress, cancel):
        for _ in range(200):
            if cancel():
                raise api.SolveCancelled("cancelled")
            time.sleep(0.005)
        return real_run(model, progress=progress, cancel=cancel)

    window = MainWindow()
    window.set_model(sample_model(nx=1, ny=1))
    monkeypatch.setattr(worker.api, "run", cancellable)
    window.start_solve()
    window.cancel_solve()
    finish(window, application)
    assert window.result is None
    assert "cancelled" in window.log.toPlainText().lower()
    assert not any(a.isEnabled() for a in window.export_actions)
    window.close()


def test_failure_restores_controls_without_result(application, monkeypatch):
    from slipsurface.fe2d.gui import worker

    def fail(*args, **kwargs):
        raise RuntimeError("regression failure")

    monkeypatch.setattr(worker.api, "run", fail)
    window = MainWindow()
    window.set_model(sample_model(nx=1, ny=1))
    window.start_solve()
    finish(window, application)
    assert window.result is None
    assert "regression failure" in window.log.toPlainText()
    assert window.run_action.isEnabled()
    window.close()


def test_stage_editor_preserves_loads_and_water(application):
    model = sample_model(nx=1, ny=1)
    dialog = StageDialog(model)
    dialog.table.item(0, 0).setText("Updated")
    dialog.table.item(0, 1).setText(".4")
    dialog.apply()
    assert dialog.updated.stages[0].load_split == 0.4
    assert dialog.updated.stages[0].loads == model.stages[0].loads
    assert dialog.updated.stages[0].water == model.stages[0].water
    assert model.stages[0].name == "Loading"
    dialog.close()


def test_le_shell_layout_workflow_dock_and_statusbar(application):
    """The LE modeler shell: workflow bar, left dock and CAD status bar."""
    window = MainWindow()
    assert window.workflow.steps == [
        "Geometry",
        "Supports",
        "Fixity / load",
        "Mesh",
        "Materials",
        "Stages",
        "Solve",
        "Results",
    ]
    assert window.guidance.text().startswith("Next: draw a soil region")
    assert window.status.toggles and set(window.status.toggles) == {
        "snap",
        "grid",
        "ortho",
        "osnap",
    }
    assert window.status.coords.text().startswith("x:")
    docks = window.findChildren(QDockWidget)
    assert any(d.objectName() == "project_dock" for d in docks)
    assert window.fields.count() > 0 and window.deform.value() == 1.0
    window.close()


def test_cad_command_box_absolute_relative_polar(application):
    from slipsurface.fe2d.gui.cad import CadDialog

    dialog = CadDialog()
    for text in ("0 0", "@4,0", "@3<90"):
        dialog.cmd.setText(text)
        dialog._command()
    assert dialog.pending == [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0)]
    dialog.cmd.setText("")
    dialog._command()
    (entity,) = dialog.document.entities
    assert entity.points == ((0.0, 0.0), (4.0, 0.0), (4.0, 3.0))
    dialog.close()


def test_parse_coordinate_entry_forms():
    from slipsurface.fe2d.gui.tools import parse_coordinate

    assert parse_coordinate("3,4", None) == (3.0, 4.0)
    assert parse_coordinate("3 4", (9, 9)) == (3.0, 4.0)
    assert parse_coordinate("@2,1", (1, 1)) == (3.0, 2.0)
    assert parse_coordinate("@5<0", (1, 1)) == (6.0, 1.0)
    assert parse_coordinate("abc", None) is None
    assert parse_coordinate("@1,2", None) is None


def test_invalid_json_project_reports_file_name(application, tmp_path):
    """A non-JSON file opened as a model reports the file, not a bare parse error."""
    import pytest

    from slipsurface.fe2d.gui.app import ModelFileError

    bad = tmp_path / "bad.json"
    bad.write_text("0 0\n8 0\n", encoding="utf-8")
    window = MainWindow()
    with pytest.raises(ModelFileError) as info:
        window.open_path(bad)
    assert "bad.json" in str(info.value)
    assert "JSON" in str(info.value)
    window.close()


def test_startup_is_empty_project_and_actions_need_a_model(application, monkeypatch):
    """The window opens with an empty project, not a bundled example."""
    window = MainWindow()
    assert window.model is None
    assert window.result is None
    assert window.stages.count() == 0
    assert "Empty project" in window.windowTitle()
    window.start_solve()  # guarded: no solve, no crash, no worker
    assert window.busy is False
    from slipsurface.fe2d.gui.project_properties import DraftMaterialDialog

    opened = []
    monkeypatch.setattr(DraftMaterialDialog, "exec", lambda self: opened.append(True) or 0)
    window.edit_materials()  # material authoring is now available before meshing
    assert opened == [True]
    assert window.model is None
    window.set_model(sample_model(nx=2, ny=2))
    assert window.model is not None and window.stages.count() > 0
    window.close()


def test_main_entry_does_not_open_main_py_as_json_and_examples_under_file_menu(
    application, monkeypatch
):
    from slipsurface.fe2d.gui import app as gui_app

    opened = []
    monkeypatch.setattr(MainWindow, "open_path", lambda self, p: opened.append(p))
    monkeypatch.setattr(MainWindow, "show", lambda self: None)
    monkeypatch.setattr(application, "exec", lambda: 0)
    assert gui_app.main(["main.py"]) == 0
    assert gui_app.main([]) == 0
    assert opened == []

    window = MainWindow()
    top_menus = [a.text() for a in window.menuBar().actions()]
    assert "Examples" not in top_menus
    file_menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "File")
    submenus = [a.text() for a in file_menu.actions() if a.menu() is not None]
    assert "Examples" in submenus
    example_titles = [a.text() for a in window.examples_menu.actions()]
    assert len(example_titles) == 5
    assert any("RS2 Introduction" in t for t in example_titles)
    assert any("PLAXIS Tutorial 01A" in t for t in example_titles)
    assert any("φ-c / Bishop" in t for t in example_titles)
    assert any("PLAXIS Drain" in t for t in example_titles)
    assert any("RS2 B5 candidate" in t for t in example_titles)
    assert "Four-stage tunnel" not in example_titles
    assert "Staged excavation (sheet pile + anchor)" not in example_titles
    assert "Two-layer strip footing" not in example_titles
    window.close()




def test_validation_example_menu_opens_bounded_b5_model(application):
    window = MainWindow()
    window.open_validation_example("rs2-b5-embedded-bond")
    assert window.model is not None
    assert window.model.mesh.block("tieback").etype is api.ElemType.BOND4
    assert window.model.bonds["tieback"].stiffness == pytest.approx(10_000.0)
    assert window.model.bonds["tieback"].strength == pytest.approx(5_000.0)
    assert window.stages.count() == 2  # Initial + bonded-tail pull
    window.dirty = False
    window.close()

def test_rs2_staged_excavation_workflow_split_and_interactive_assign(application):
    from slipsurface.fe2d.cad.geometry import Drawing, Entity
    from slipsurface.fe2d.cad.supports import SupportAssignment

    # 1. Split soil region with pile + horizontal excavation line (RS2 style)
    drawing = Drawing(
        entities=(
            Entity("Soil", "region", ((0.0, 0.0), (12.0, 0.0), (12.0, 6.0), (0.0, 6.0)), 1),
            Entity("Pile", "line", ((5.0, 6.0), (5.0, 1.5)), 1),
        ),
        supports=(SupportAssignment("Pile", "pile"),),
    )
    split_drawing = drawing.split_with_line([(0.0, 4.0), (5.0, 4.0)])
    regions = [e for e in split_drawing.entities if e.kind == "region"]
    assert len(regions) == 2
    assert {e.region for e in regions} == {1, 2}

    # 2. Open staged excavation example and test RS2 interactive canvas/stage tabs
    window = MainWindow()
    window.open_excavation_example()
    assert window.model is not None
    assert window.stage_tabs.count() == 4  # 0. Initial + 3 stages
    # Select Stage 1 (index 1: all regions active)
    window.stage_tabs.setCurrentIndex(1)
    assert window.stages.currentRow() == 1
    assert window.model.stages[0].active_regions is None
    assert window.model.stages[1].active_regions == frozenset({1, 3})

    # A region click only reports the stage; it does not excavate.
    before = window.model.stages[0].active_regions
    window._on_canvas_region_clicked(2)
    assert window.model.stages[0].active_regions == before

    # Stage manager still edits excavation, and the change carries forward.
    dialog = StageDialog(window.model)
    dialog.table.selectRow(0)
    cb_r3 = dialog.region_table.cellWidget(2, 1)  # region 3
    cb_r3.setCurrentIndex(cb_r3.findData("__excavated__"))
    dialog.apply()
    assert dialog.updated.stages[0].active_regions == frozenset({1, 2})
    assert dialog.updated.stages[1].active_regions == frozenset({1})
    dialog.close()
    window.dirty = False
    window.close()


def test_on_progress_handles_none_residual(application):
    window = MainWindow()
    try:
        window._open_analysis_progress()
        window.on_progress(api.SolveProgress("initial", 0, 2, 0.0, 0, None, False, False))
        window.on_progress(api.SolveProgress("initial", 0, 2, 1.0, 0, None, True, True))
        window.on_progress(api.SolveProgress("stage1", 1, 2, 1.0, 2, 1.5e-6, True, False))
        log_text = window.analysis_log.toPlainText()
        assert "residual - | iterating" in log_text
        assert "residual - | completed" in log_text
        assert "residual 1.5e-06 | accepted" in log_text
    finally:
        if getattr(window, "analysis_dialog", None) is not None:
            window.analysis_dialog.close()
        window.dirty = False
        window.close()
