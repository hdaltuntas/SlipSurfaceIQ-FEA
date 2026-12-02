"""Regression tests for GUI canvas, CAD canvas, bolt drag, and result tools audit fixes."""

from __future__ import annotations

import os
import sys
from dataclasses import replace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("shapely")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtWidgets import QInputDialog, QMessageBox

from slipsurface.fe2d import api
from slipsurface.fe2d.cad.geometry import BoundaryRule, Drawing, Entity
from slipsurface.fe2d.gui.cad import CadCanvas, CadDialog
from slipsurface.fe2d.gui.canvas import MeshCanvas
from slipsurface.fe2d.gui.result_tools import (
    StructureDisplacementDialog,
    chain_end_displacements,
)


@pytest.fixture(autouse=True)
def discard_on_close(monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Discard)


def _scene_pos(canvas, xy):
    return canvas.mapFromScene(QPointF(float(xy[0]), float(-xy[1])))


# ------------------------------------------------------------------ #15 [High]
def test_cad_canvas_menu_pressure_passes_edge_name_not_bool(qt_app, monkeypatch):
    cad = CadDialog()
    drawing = replace(
        Drawing.example(),
        entities=(
            *Drawing.example().entities,
            Entity("CutLine", "line", ((2.0, 2.0), (8.0, 2.0))),
        ),
    )
    cad.commit(drawing)
    prompts = []

    def fake_get_double(parent, title, label, value, *args, **kwargs):
        prompts.append((label, value))
        return 42.5, True

    monkeypatch.setattr(QInputDialog, "getDouble", fake_get_double)

    def choose_pressure():
        menu = qt_app.activePopupWidget()
        assert menu is not None
        try:
            action = next(a for a in menu.actions() if a.text().startswith("Pressure"))
            action.trigger()
        finally:
            menu.close()

    QTimer.singleShot(0, choose_pressure)
    cad.canvas_menu(1, "CutLine:1", QPoint())
    qt_app.processEvents()

    assert len(prompts) == 1
    assert prompts[0][0].startswith("CutLine:1")
    assert "False" not in prompts[0][0]
    updated = cad.current_drawing()
    assert any(r == BoundaryRule("CutLine:1", pressure=42.5) for r in updated.rules)
    assert all(isinstance(r.edge, str) for r in updated.rules)
    updated.validate()
    cad.close()


# ------------------------------------------------------------------ #24 [Medium]
def test_canvas_show_event_timer_no_runtime_error_after_delete(qt_app, monkeypatch):
    errors = []
    orig_hook = sys.excepthook

    def capture(exc_type, exc_value, exc_tb):
        errors.append((exc_type, exc_value))

    monkeypatch.setattr(sys, "excepthook", capture)
    try:
        mesh_canvas = MeshCanvas()
        mesh_canvas._auto_fit = True
        mesh_canvas.show()
        mesh_canvas.deleteLater()

        cad_canvas = CadCanvas()
        cad_canvas._auto_fit = True
        cad_canvas.show()
        cad_canvas.deleteLater()

        # Destroy the C++ QObjects before draining queued 0 ms timer events.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qt_app.processEvents()
        QCoreApplication.processEvents()
    finally:
        monkeypatch.setattr(sys, "excepthook", orig_hook)

    assert not errors, f"Unexpected exceptions after canvas deletion: {errors}"


# ------------------------------------------------------------------ #26 [Medium]
def test_bolt_drag_release_clears_host_when_layout_empty(qt_app, monkeypatch):
    from slipsurface.fe2d.gui import bolt_drag as bolt_drag_mod

    cad = CadDialog()
    cad.resize(1000, 700)
    cad.commit(Drawing.example())
    cad.show()
    cad.canvas.fit_drawing()
    qt_app.processEvents()

    drag = cad.canvas.bolt_drag
    drag.arm()

    # Force empty bolt layout during drag while endpoint remains valid and > 4 px.
    monkeypatch.setattr(bolt_drag_mod, "bolt_layout", lambda *a, **k: [])

    start_pos = _scene_pos(cad.canvas, (2.0, 6.0))
    mid_pos = _scene_pos(cad.canvas, (6.0, 6.0))
    hover_pos = _scene_pos(cad.canvas, (10.0, 6.0))

    drag.press(start_pos)
    assert drag.host is not None
    drag.move(mid_pos)
    assert drag.valid_endpoint
    assert drag.layout == []

    drag.release(mid_pos)
    # Must clear host and transient drag state so hovering does not keep dragging.
    assert drag.host is None
    assert drag.path == []
    assert drag.layout == []
    assert drag.start is None and drag.end is None

    # Hovering after release must be a complete no-op.
    drag.move(hover_pos)
    assert drag.host is None
    assert drag.path == []
    assert drag.end is None
    cad.close()


# ------------------------------------------------------------------ #27 [Medium]
def test_structure_displacement_dialog_breaks_disconnected_chains(qt_app):
    coords = np.array(
        [
            (0.0, 0.0),
            (10.0, 0.0),
            (10.0, 10.0),
            (0.0, 10.0),
            (1.0, 2.0),
            (2.0, 2.0),
            (3.0, 2.0),
            (7.0, 2.0),
            (8.0, 2.0),
        ],
        dtype=float,
    )
    mesh = api.Mesh(
        coords,
        (
            api.ElementBlock(api.ElemType.Q4, np.array([[0, 1, 2, 3]]), 1, "soil"),
            api.ElementBlock(
                api.ElemType.BEAM2,
                np.array([[4, 5], [5, 6], [7, 8]]),
                [1, 1, 1],
                "lining",
            ),
        ),
    )
    model = api.Model(
        api.Analysis.PLANE_STRAIN,
        mesh,
        {"rock": api.MaterialSpec.elastic("rock", 20000.0, 0.3)},
        {1: "rock"},
        stages=[api.Stage("Loaded", active_structures={"lining"})],
        liners={"lining": api.LinerSpec("lining", 3e7, 0.2, 0.2, 0.001, 0.15)},
    )
    u = np.zeros((mesh.nn, 2))
    u[4] = [0.01, -0.02]
    u[5] = [0.02, -0.03]
    u[6] = [0.03, -0.04]
    u[7] = [-0.01, -0.05]
    u[8] = [-0.02, -0.06]
    stage = api.StageResult(
        "Loaded",
        u,
        {},
        np.zeros((mesh.nn, 3)),
        beams={"lining": np.ones((3, 2, 3))},
    )
    initial = replace(
        stage,
        name="Initial",
        active={"lining": np.zeros(3, bool)},
        beams={},
    )
    result = api.SolveResult(model, {}, initial, [stage])

    dialog = StructureDisplacementDialog(result, 1)
    # 2 disconnected chains -> exactly 1 NaN separator in s, |u|, ux, uy.
    for plot in dialog.plots:
        assert np.isnan(plot.x).sum() == 1
        assert np.isnan(plot.y).sum() == 1
        # Chain 1 has 2 segments (4 end points), NaN separator at index 4, chain 2 has 2 endpoints.
        assert len(plot.x) == 7
        assert np.isnan(plot.x[4]) and np.isnan(plot.y[4])
    assert "|u| min" in dialog.status.text()
    assert "3 elements" in dialog.status.text()
    dialog.show()
    qt_app.processEvents()
    assert not dialog.plots[0].grab().isNull()
    dialog.close()

    # Empty segments helper returns empty float arrays cleanly.
    empty = chain_end_displacements(result, initial, [])
    assert all(arr.size == 0 for arr in empty)


# ------------------------------------------------------------------ #32 [Medium]
def test_mesh_canvas_renders_bond4_and_tendon3_structures(qt_app):
    coords = np.array(
        [
            (0.0, 0.0),
            (10.0, 0.0),
            (10.0, 6.0),
            (0.0, 6.0),
            (2.0, 3.0),  # 4: tendon head
            (5.0, 3.0),  # 5: bond host a (also tendon bond_host)
            (8.0, 3.0),  # 6: bond host b
            (5.0, 3.0),  # 7: bond slip a (coincident with node 5)
            (8.0, 3.0),  # 8: bond slip b (coincident with node 6)
        ],
        dtype=float,
    )
    mesh = api.Mesh(
        coords,
        (
            api.ElementBlock(api.ElemType.Q4, np.array([[0, 1, 2, 3]]), 1, "soil"),
            api.ElementBlock(api.ElemType.BOND4, np.array([[5, 6, 7, 8]]), 1, "bond_tail"),
            api.ElementBlock(api.ElemType.TENDON3, np.array([[4, 5, 7]]), 1, "free_tendon"),
        ),
    )
    model = api.Model(
        api.Analysis.PLANE_STRAIN,
        mesh,
        {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3)},
        {1: "soil"},
        stages=[api.Stage("Pull", active_structures={"bond_tail", "free_tendon"})],
        bolts={
            "bond_tail": api.BoltSpec("bond_tail", 200000.0, 250.0, 0.0, 1.0),
            "free_tendon": api.BoltSpec("free_tendon", 200000.0, 250.0, 50.0, 1.0),
        },
        bonds={"bond_tail": api.BondSlipSpec("bond_tail", 10000.0, 5000.0)},
    )
    model.validate()

    u = np.zeros((mesh.nn, 2))
    u[4] = [-0.005, 0.001]
    u[5] = [-0.002, 0.0]
    u[6] = [-0.001, 0.0]
    # Scalar slip nodes carry NaN in StageResult.u (as produced by StaticSolver).
    u[7] = [np.nan, np.nan]
    u[8] = [np.nan, np.nan]
    stage = api.StageResult(
        "Pull",
        u,
        {},
        np.zeros((mesh.nn, 3)),
        active={
            "soil": np.array([True]),
            "bond_tail": np.array([True]),
            "free_tendon": np.array([True]),
        },
    )
    initial = replace(
        stage,
        name="Initial",
        active={
            "soil": np.array([True]),
            "bond_tail": np.array([False]),
            "free_tendon": np.array([False]),
        },
    )
    result = api.SolveResult(model, {}, initial, [stage])

    canvas = MeshCanvas()
    # Stage preview mode (stage=None) must draw both BOND4 and TENDON3 items.
    canvas.show_model(model, stage=None, stage_index=1)
    tags_preview = {item.data(0) for item in canvas.scene().items()}
    assert ("structure", "bond_tail") in tags_preview
    assert ("structure", "free_tendon") in tags_preview

    # Result mode selecting BOND4 and TENDON3 individually must draw them with finite range/focus.
    for tag in ("bond_tail", "free_tendon"):
        canvas.show_model(
            model,
            stage=stage,
            field="|u|",
            result=result,
            stage_index=1,
            selection=("structure", tag),
        )
        items = [item for item in canvas.scene().items() if item.data(0) == ("structure", tag)]
        assert len(items) == 1
        assert canvas.focus_coords is not None
        assert np.isfinite(canvas.focus_coords).all()
        assert np.isfinite(canvas.field_range).all()
        assert canvas.field_range[1] > 0.0

    # Inactive stage still renders dashed line for selected BOND4/TENDON3.
    canvas.show_model(
        model,
        stage=initial,
        field="|u|",
        result=result,
        stage_index=0,
        selection=("structure", "bond_tail"),
    )
    inactive_items = [
        item for item in canvas.scene().items() if item.data(0) == ("structure", "bond_tail")
    ]
    assert len(inactive_items) == 1
    canvas.close()


# ------------------------------------------------------------------ #37 [Low]
def test_hidden_entities_ignored_by_hit_vertex_and_bolt_drag_press(qt_app):
    cad = CadDialog()
    cad.resize(1000, 700)
    drawing = replace(
        Drawing.example(),
        entities=(
            *Drawing.example().entities,
            Entity("HiddenWall", "line", ((5.0, 1.0), (5.0, 5.0))),
        ),
    )
    cad.commit(drawing)
    cad.show()
    cad.canvas.fit_drawing()
    qt_app.processEvents()

    corner_pos = _scene_pos(cad.canvas, (5.0, 1.0))
    mid_pos = _scene_pos(cad.canvas, (5.0, 3.0))

    # Visible: hit_vertex and BoltDrag.press both find HiddenWall.
    assert cad.canvas.hit_vertex(corner_pos) == (5.0, 1.0)
    cad.canvas.bolt_drag.arm()
    cad.canvas.bolt_drag.press(mid_pos)
    assert cad.canvas.bolt_drag.host is not None
    assert cad.canvas.bolt_drag.host.name == "HiddenWall"

    # Hide HiddenWall: neither hit_vertex nor BoltDrag.press may interact with it.
    cad.canvas.hidden_entities.add("HiddenWall")
    cad.canvas.redraw(cad.document.entities)
    assert cad.canvas.hit_vertex(corner_pos) is None

    cad.canvas.bolt_drag.arm()
    cad.canvas.bolt_drag.press(mid_pos)
    assert cad.canvas.bolt_drag.host is None
    cad.close()
