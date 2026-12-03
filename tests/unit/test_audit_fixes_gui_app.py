"""Regression tests for GUI app/dialog audit fixes (#2, #16, #25, #28–#32, #38–#41)."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QDialog, QMessageBox

from slipsurface.fe2d import api
from slipsurface.fe2d.cad.geometry import ConstructionStep, Drawing, Entity
from slipsurface.fe2d.cad.lining import LiningSystem
from slipsurface.fe2d.cad.supports import SupportAssignment, bolt_section
from slipsurface.fe2d.editing import validate_edit
from slipsurface.fe2d.examples.validation import rs2_b5_embedded_bond_model
from slipsurface.fe2d.gui.app import MainWindow
from slipsurface.fe2d.gui.contact_audit import ContactAuditDialog
from slipsurface.fe2d.gui.dialogs import sample_model
from slipsurface.fe2d.gui.drawing_supports import DrawingSupportPanel
from slipsurface.fe2d.gui.material_editor import DisturbanceDialog
from slipsurface.fe2d.gui.project_properties import ProjectPropertiesDialog
from slipsurface.fe2d.gui.stage_editor import InitialDialog, StageDialog
from slipsurface.fe2d.gui.structure_editor import StructureSpecDialog
from slipsurface.fe2d.gui.tunnel_designer import LiningDesignerDialog
from slipsurface.fe2d.mesh.structures import (
    add_beams,
    add_embedded_bonded_bar,
    add_unbonded_tendon_connector,
)


@pytest.fixture(autouse=True)
def _discard_unsaved(monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Discard)


def _staged_model():
    base = Drawing.example()
    drawing = replace(
        base,
        h=3,
        entities=(*base.entities, Entity("Tunnel", "region", ((7, 2), (9, 2), (9, 4), (7, 4)), 2)),
        sequence=(
            ConstructionStep("Excavation", ("Tunnel",), load_split=0.4),
            ConstructionStep("Support"),
        ),
    )
    return drawing.build_model()


# --------------------------------------------------------------------------- #2
def test_bug2_project_properties_stages_tab_add_delete_rename_reorder(qt_app, monkeypatch):
    """Tab 2 (Stages) edits must survive Apply and stay synchronized with Tab 1."""
    model = _staged_model()
    window = MainWindow()
    window.set_model(model)

    # 1. Add, rename, and reorder stages on Tab 2
    def accept_tab2_edits(dialog):
        se = dialog.stage_editor
        assert not se.status.isHidden()  # status label remains visible for validation errors
        se.add_stage()
        assert dialog.count.value() == 4
        se.table.item(3, 0).setText("Final Lining")
        assert dialog.names.item(3, 0).text() == "Final Lining"
        se.table.selectRow(2)
        se.move_stage(-1)  # swap Support (row 2) and Excavation (row 1)
        assert [dialog.names.item(i, 0).text() for i in range(4)] == [
            "CAD loading",
            "Support",
            "Excavation",
            "Final Lining",
        ]
        dialog.apply()
        return dialog.result()

    monkeypatch.setattr(ProjectPropertiesDialog, "exec", accept_tab2_edits)
    window.edit_project_properties()
    assert [s.name for s in window.model.stages] == [
        "CAD loading",
        "Support",
        "Excavation",
        "Final Lining",
    ]
    # Reordered stage retained its load_split=0.4 on "Excavation" (now index 2)
    assert window.model.stages[2].load_split == pytest.approx(0.4)
    assert window.model.stages[1].load_split == pytest.approx(1.0)

    # 2. Delete a stage on Tab 2 and verify it is NOT resurrected
    def accept_tab2_delete(dialog):
        se = dialog.stage_editor
        se.table.selectRow(3)
        se.delete_stage()
        assert dialog.count.value() == 3
        dialog.apply()
        return dialog.result()

    monkeypatch.setattr(ProjectPropertiesDialog, "exec", accept_tab2_delete)
    window.edit_project_properties()
    assert [s.name for s in window.model.stages] == ["CAD loading", "Support", "Excavation"]

    # 3. Validation error on Tab 2 propagates exact error detail
    bad = ProjectPropertiesDialog([s.name for s in window.model.stages], model=window.model)
    bad.stage_editor.table.item(0, 4).setText("nonexistent_tag")
    bad.apply()
    assert bad.updated is None
    assert "nonexistent_tag" in bad.status.text()


# --------------------------------------------------------------------------- #16
def test_bug16_interpret_window_syncs_and_clamps_on_model_and_result_changes(qt_app):
    """Switching to a model with fewer stages must not raise IndexError in Interpret."""
    m3 = replace(
        sample_model(nx=2, ny=1),
        stages=[api.Stage("S1"), api.Stage("S2"), api.Stage("S3")],
    )
    r3 = api.run(m3)
    window = MainWindow()
    window.set_model(m3, r3)
    window.open_interpret()
    dlg = window._interpret_window
    assert dlg is not None
    tabs, fields, _canvas, _legend, _deform, _principal = dlg.viewer
    assert tabs.count() == 4
    tabs.setCurrentIndex(3)

    # Switch to a 1-stage model while Interpret stays open
    m1 = sample_model(nx=2, ny=1)
    r1 = api.run(m1)
    window.set_model(m1, r1)
    assert tabs.count() == 2
    assert tabs.currentIndex() == 1
    fields.setCurrentText("sxx")  # triggers _refresh_interpret cleanly without IndexError
    assert window._interpret_window is dlg

    # Clearing model to empty state closes Interpret cleanly
    window.set_model(None)
    qt_app.processEvents()
    assert window._interpret_window is None


# --------------------------------------------------------------------------- #25
def test_bug25_zero_stage_model_with_outdated_cad_mesh_does_not_crash(qt_app, monkeypatch):
    """Initial-only model (stages == []) with outdated CAD must not raise ValueError."""
    base = Drawing.example()
    model = replace(replace(base, h=3).build_model(), stages=[])
    window = MainWindow()
    window.set_model(model)
    # Trigger outdated CAD mesh -> _on_drawing_changed -> _refresh_cad_stage
    window.cad.commit(replace(window.cad.current_drawing(), h=2.5))
    assert window.cad.mesh_outdated
    assert window.cad.canvas.stage_materials[1] == "soil"

    # Also exercise edit_region_stage in draft/outdated mode on stages == []
    from slipsurface.fe2d.gui import project_properties

    opened = []
    monkeypatch.setattr(
        project_properties.DraftRegionStageDialog,
        "exec",
        lambda self: opened.append(self.row) or QDialog.DialogCode.Rejected,
    )
    window.edit_region_stage(1)
    assert opened == [0]


# --------------------------------------------------------------------------- #28
def test_bug28_nonmodal_dialog_cleanup_and_contact_audit_timer_stop(qt_app):
    """Replaced non-modal dialogs schedule deleteLater and ContactAuditDialog stops timer."""
    m = sample_model(nx=1, ny=1)
    r = api.run(m)
    window = MainWindow()
    window.set_model(m, r)

    # Repeated _open_analysis_progress must close and schedule deletion of the old dialog
    window._open_analysis_progress()
    first_prog = window.analysis_dialog
    window._open_analysis_progress()
    second_prog = window.analysis_dialog
    assert first_prog is not second_prog
    assert not first_prog.isVisible()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt_app.processEvents()
    # Closed progress dialog is no longer a child of MainWindow
    assert first_prog not in window.findChildren(QDialog)
    second_prog.close()

    # Interpret window schedules deleteLater on close
    window.open_interpret()
    interp = window._interpret_window
    interp.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt_app.processEvents()
    assert window._interpret_window is None
    assert interp not in window.findChildren(QDialog)

    # ContactAuditDialog stops budget_timer when closed/hidden and restarts when re-shown
    audit = ContactAuditDialog(r)
    audit.show()
    assert audit.budget_timer.isActive()
    audit.close()
    assert not audit.budget_timer.isActive()
    audit.show()
    assert audit.budget_timer.isActive()
    audit.close()
    assert not audit.budget_timer.isActive()


# --------------------------------------------------------------------------- #29
def test_bug29_bolt_ea_tyield_edits_and_composite_liner_editing(qt_app, monkeypatch):
    """Bolt custom EA/T_yield edits persist, design_lining preserves maturity, and
    StructureSpecDialog allows reducing stiffness on composite liners."""
    # 1. SupportAssignment respects custom EA/T_yield vs diameter_mm
    custom_bolt = SupportAssignment(
        "Anchor1",
        "bolt",
        {
            "EA": 150_000.0,
            "T_yield": 320.0,
            "pretension": 10.0,
            "spacing_out_of_plane": 1.5,
            "diameter_mm": 25.0,
            "grade_code": 0,
        },
    )
    assert "diameter_mm" not in custom_bolt.properties
    assert custom_bolt.spec().EA == pytest.approx(150_000.0)
    assert custom_bolt.spec().T_yield == pytest.approx(320.0)

    # 2. DrawingSupportPanel syncs EA/T_yield on diameter change and honours manual override
    panel = DrawingSupportPanel()
    line = Entity("Anchor1", "line", ((0.0, 0.0), (5.0, 0.0)), 1)
    panel.load(line, SupportAssignment("Anchor1", "bolt"))
    panel.fields["diameter_mm"].setText("32")
    ea32, fy32 = bolt_section(32.0, 0)
    assert float(panel.fields["EA"].text()) == pytest.approx(ea32)
    assert float(panel.fields["T_yield"].text()) == pytest.approx(fy32)
    a_diam = panel.assignment(line)
    assert a_diam.properties["diameter_mm"] == pytest.approx(32.0)
    assert a_diam.spec().EA == pytest.approx(ea32)

    panel.fields["EA"].setText("180000")
    panel.fields["T_yield"].setText("275")
    a_custom = panel.assignment(line)
    assert "diameter_mm" not in a_custom.properties
    assert a_custom.spec().EA == pytest.approx(180_000.0)
    assert a_custom.spec().T_yield == pytest.approx(275.0)

    # 3. validate_edit drops stale diameter_mm when StructureSpecDialog edits bolt EA/T_yield
    base_draw = Drawing.example()
    drawing = replace(
        base_draw,
        entities=(*base_draw.entities, Entity("Nail", "line", ((2.0, 3.0), (7.0, 3.0)), 1)),
        supports=(SupportAssignment("Nail", "bolt"),),
        h=2.5,
    )
    model = drawing.build_model()
    edited_bolt = replace(model.bolts["cad_Nail"], EA=210_000.0, T_yield=310.0)
    synced = validate_edit(replace(model, bolts={**model.bolts, "cad_Nail": edited_bolt}))
    sup_dict = synced.geometry["supports"][0]
    assert "diameter_mm" not in sup_dict["properties"]
    assert SupportAssignment(**sup_dict).spec().EA == pytest.approx(210_000.0)
    assert SupportAssignment(**sup_dict).spec().T_yield == pytest.approx(310.0)

    # 4. DrawingSupportPanel.design_lining preserves early-age shotcrete keys
    panel.load(line, SupportAssignment("Anchor1", "liner"))
    custom_lining = LiningSystem(thickness=0.30, mesh="Q257", rib="HEB 140",
                                 initial_capacity_percent=35.0)
    monkeypatch.setattr(
        LiningDesignerDialog,
        "exec",
        lambda self: QDialog.DialogCode.Accepted,
    )
    monkeypatch.setattr(LiningDesignerDialog, "lining", lambda self: custom_lining)
    panel.design_lining()
    liner_assign = panel.assignment(line)
    assert liner_assign.properties["initial_capacity_percent"] == pytest.approx(35.0)
    assert liner_assign.properties["shotcrete_EA"] == pytest.approx(
        custom_lining.E_shotcrete * custom_lining.thickness
    )
    assert liner_assign.spec().initial_capacity_percent == pytest.approx(35.0)

    # 5. StructureSpecDialog allows lowering E on a composite liner without ModelError
    base_model = sample_model(nx=2, ny=1)
    mesh = add_beams(base_model.mesh, "top", "shotcrete")
    liner_spec = api.LinerSpec("shotcrete", **custom_lining.liner_properties())
    m_liner = replace(base_model, mesh=mesh, liners={"shotcrete": liner_spec})
    dlg = StructureSpecDialog(m_liner, "shotcrete")
    assert "shotcrete_EA" in dlg.fields
    dlg.fields["E"].setText(str(liner_spec.E * 0.5))
    dlg.apply()
    assert dlg.updated is not None, dlg.status.text()
    new_spec = dlg.updated.liners["shotcrete"]
    assert new_spec.E == pytest.approx(liner_spec.E * 0.5)
    assert new_spec.shotcrete_EA <= new_spec.E * new_spec.A * (1 + 1e-9)
    assert new_spec.shotcrete_EI <= new_spec.E * new_spec.I * (1 + 1e-9)


# --------------------------------------------------------------------------- #30
def test_bug30_stage_dialog_no_deadlock_on_coupled_tendon_and_reverts_on_parse_error(qt_app):
    """Checking tendon before coupled bond must warn without deadlocking the checkboxes,
    and unparseable table cells must revert the right-panel widget instead of desyncing."""
    base = sample_model(nx=4, ny=2)
    top_edges = base.mesh.edges("top")
    mid_x = 0.5 * (base.mesh.coords[top_edges[:, 0], 0] + base.mesh.coords[top_edges[:, 1], 0])
    bond_edges = top_edges[mid_x >= 6.0]
    mesh = replace(base.mesh, edge_sets={**base.mesh.edge_sets, "bond_zone": bond_edges})
    mesh = add_embedded_bonded_bar(mesh, "bond_zone", "bond1")
    top_nodes = mesh.node_sets["top"]
    head_node = int(top_nodes[np.argmin(mesh.coords[top_nodes, 0])])
    mesh = add_unbonded_tendon_connector(mesh, head_node, "bond1", "tendon1")
    model = replace(
        base,
        mesh=mesh,
        bolts={
            "bond1": api.BoltSpec("bond1", 200_000.0, 200.0, pretension=0.0),
            "tendon1": api.BoltSpec("tendon1", 200_000.0, 200.0, pretension=20.0),
        },
        bonds={"bond1": api.BondSlipSpec("bond1", 10_000.0, 500.0)},
        stages=[api.Stage("Pull")],
    )
    dialog = StageDialog(model)
    idx_bond = dialog.all_structures.index("bond1")
    idx_tendon = dialog.all_structures.index("tendon1")

    # Check tendon BEFORE bond -> warns, does NOT deadlock
    dialog.structure_table.item(idx_tendon, 1).setCheckState(Qt.CheckState.Checked)
    assert "bond1" in dialog.status.text()
    # Now check bond -> succeeds and clears error
    dialog.structure_table.item(idx_bond, 1).setCheckState(Qt.CheckState.Checked)
    assert dialog.status.text() == ""
    dialog.apply()
    assert dialog.updated is not None
    assert dialog.updated.stages[0].active_structures == frozenset({"bond1", "tendon1"})

    # Unparseable table cell must revert checkbox state instead of leaving visual desync
    dialog2 = StageDialog(model)
    dialog2.table.item(0, 1).setText("not_a_float")
    dialog2.structure_table.item(idx_bond, 1).setCheckState(Qt.CheckState.Checked)
    assert dialog2.structure_table.item(idx_bond, 1).checkState() == Qt.CheckState.Unchecked
    assert dialog2.status.text()


# --------------------------------------------------------------------------- #31
def test_bug31_draft_region_and_material_edits_fully_invalidate_results(qt_app, monkeypatch):
    """Clearing results after draft material/region edits must disable exports, reset
    progress, redraw canvas, and mark window dirty."""
    from slipsurface.fe2d.gui import project_properties

    base = replace(Drawing.example(), h=3)
    model = base.build_model()
    result = api.run(model)
    window = MainWindow()
    window.set_model(model, result)
    assert all(a.isEnabled() for a in window.export_actions)
    assert window.progress.value() == 100

    # Make CAD outdated so edit_materials takes the draft path
    window.cad.commit(replace(window.cad.current_drawing(), h=2.5))

    def accept_draft_mat(dialog):
        dialog.updated = dict(dialog.materials)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(project_properties.DraftMaterialDialog, "exec", accept_draft_mat)
    window.edit_materials()
    assert window.result is None
    assert window.dirty is True
    assert not any(a.isEnabled() for a in window.export_actions)
    assert window.progress.value() == 0
    assert "*" in window.windowTitle()
    assert window.canvas.stage is None

    # Repeat for edit_region_stage in draft mode
    window.set_model(model, result)
    window.cad.commit(replace(window.cad.current_drawing(), h=2.5))

    def accept_draft_region(dialog):
        dialog.apply()
        return dialog.result()

    monkeypatch.setattr(project_properties.DraftRegionStageDialog, "exec", accept_draft_region)
    window.edit_region_stage(1)
    assert window.result is None
    assert window.dirty is True
    assert not any(a.isEnabled() for a in window.export_actions)
    assert window.progress.value() == 0
    assert "*" in window.windowTitle()
    assert window.canvas.stage is None


# --------------------------------------------------------------------------- #32 (app.py)
def test_bug32_bond_and_tendon_result_controls_disable_soil_stress_fields(qt_app):
    """Selecting a bond/tendon in Model element must restrict fields to displacements."""
    model = rs2_b5_embedded_bond_model()
    window = MainWindow()
    window.set_model(model)
    window.fields.setCurrentText("sxx")
    idx = window.result_objects.findData("structure:tieback")
    assert idx >= 0
    window.result_objects.setCurrentIndex(idx)
    assert window.fields.currentText() == "|u|"
    for name in ("sxx", "syy", "s1", "q", "plastic", "pore", "excess_pore", "N", "V", "M"):
        item = window.fields.model().item(window.fields.findText(name))
        assert not item.isEnabled(), f"{name} should be disabled for bond selection"
    for name in ("|u|", "ux", "uy"):
        item = window.fields.model().item(window.fields.findText(name))
        assert item.isEnabled(), f"{name} should remain enabled for bond selection"


# --------------------------------------------------------------------------- #38
def test_bug38_disturbance_dialog_auto_name_tracks_D_and_preserves_custom_name(qt_app):
    """Changing D updates the auto-generated material name unless customized by the user."""
    rock = api.MaterialSpec.hoek_brown("rock", 1e6, 0.25, 5e4, 50, 10)
    model = replace(sample_model(nx=1, ny=1), materials={"rock": rock}, region_material={1: "rock"})
    dlg = DisturbanceDialog(rock, model)
    assert dlg.name.text() == "rock_D0.8"
    dlg.D.setValue(0.4)
    assert dlg.name.text() == "rock_D0.4"
    dlg.D.setValue(0.65)
    assert dlg.name.text() == "rock_D0.65"
    # Custom user name is preserved when D changes
    dlg.name.setText("blast_zone_custom")
    dlg.D.setValue(0.5)
    assert dlg.name.text() == "blast_zone_custom"


# --------------------------------------------------------------------------- #39
def test_bug39_initial_dialog_ignores_disabled_k0_and_surface_y_fields(qt_app):
    """Disabled k0 / surface_y inputs must not fail validation or leak when mode != k0_field."""
    model = sample_model(nx=1, ny=1)
    dlg = InitialDialog(model)
    dlg.mode.setCurrentIndex(dlg.mode.findData("k0_field"))
    dlg.k0.setText("not_a_number")
    dlg.surface.setText("also_bad")
    dlg.mode.setCurrentIndex(dlg.mode.findData("gravity"))
    assert not dlg.k0.isEnabled() and not dlg.surface.isEnabled()
    dlg.apply()
    assert dlg.updated is not None, dlg.status.text()
    assert dlg.updated.mode == "gravity"
    assert dlg.updated.k0 is None and dlg.updated.surface_y is None
    assert dlg.updated.gravity is False


# --------------------------------------------------------------------------- #40
def test_bug40_python_m_slipsurface_fe2d_gui_entry_point_works():
    """`python -m slipsurface.fe2d.gui --help` must succeed cleanly."""
    from pathlib import Path

    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    extra_paths = [src_dir, *(p for p in sys.path if p and p != src_dir)]
    env["PYTHONPATH"] = os.pathsep.join(extra_paths)
    proc = subprocess.run(
        [sys.executable, "-m", "slipsurface.fe2d.gui", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "SlipSurfaceIQ native desktop" in proc.stdout

def test_loaded_drawing_is_not_reported_dirty_by_form_rounding(qt_app):
    from types import SimpleNamespace

    window = MainWindow()
    drawing = replace(
        Drawing.example(),
        h=0.123456,
        E=12345.6789,
        nu=0.312345,
    )
    window.cad.load_model(SimpleNamespace(geometry=drawing.to_dict()))
    assert not window.cad.unsaved
    assert not window.cad.mesh_outdated
