"""Regression tests for audited post-processing fixes (#7, #8, #21, #22, #23, #35, #36)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from slipsurface.fe2d import api
from slipsurface.fe2d.core.enums import Analysis, ElemType
from slipsurface.fe2d.mesh import layered_box, rectangle
from slipsurface.fe2d.mesh.structures import add_bar
from slipsurface.fe2d.model.materials import InterfaceSpec
from slipsurface.fe2d.model.mesh import ElementBlock, Mesh
from slipsurface.fe2d.post.combined_joint_budget import combined_joint_force_moment
from slipsurface.fe2d.post.dry_load_balance import (
    dry_stage_load_balance,
    dry_stage_load_balance_by_stage,
    independent_stage_loads,
)
from slipsurface.fe2d.post.excavation_balance import (
    excavation_balance_by_stage,
    excavation_stage_balance,
)
from slipsurface.fe2d.post.global_balance import (
    gravity_equilibrium_budget,
    gravity_equilibrium_by_stage,
)
from slipsurface.fe2d.post.inspection import line_profile
from slipsurface.fe2d.post.recovery import nodal_average, spr
from slipsurface.fe2d.post.structural_field_review import structural_field_review
from slipsurface.fe2d.post.support_audit import sample_support_profile
from slipsurface.fe2d.post.support_coverage_acceptance import support_coverage_acceptance
from slipsurface.fe2d.post.support_field_sensitivity import support_field_sensitivity


# ------------------------------------------------------------------ #7 combined_joint_budget
def test_combined_joint_compressive_effective_and_water_reinforce_not_cancel():
    """Compressive sigma_n < 0 and positive water pressure p > 0 must reinforce, not cancel."""
    nodes = np.array(
        [[0.0, 0.0], [0.0, -4.0], [0.0, -2.0], [0.0, 0.0], [0.0, -4.0], [0.0, -2.0]],
        dtype=float,
    )
    mesh = Mesh(
        nodes,
        (ElementBlock(ElemType.IFACE6, np.arange(6)[None], np.ones(1, dtype=int), "joint"),),
    )
    spec = InterfaceSpec("joint", 1e6, 1e5)
    # Effective normal stress -19.62 kPa over 4 m -> -78.48 kN/m internal on face 2.
    # Hydrostatic water with head=0 over 4 m -> +78.48 kN/m external on face 2.
    # Combined total internal force f_int - f_pore on face 2 is -156.96 kN/m (never 0).
    t = np.array([[[0.0, -19.62]] * 3])
    out = combined_joint_force_moment(mesh, "joint", spec, t, 0.0)
    assert out["status"] == "passed"
    assert out["all_passed"]
    assert out["effective_reference_force_fx_kn_per_m"] == pytest.approx(-78.48)
    assert out["water_reference_force_kn_per_m"] == pytest.approx(78.48)
    assert out["expected_face2_fx_kn_per_m"] == pytest.approx(-156.96)
    assert out["assembled_face2_fx_kn_per_m"] == pytest.approx(-156.96)
    # Moment about (0,0): M_eff = -(-2)*(-78.48) = -156.96; M_water = +209.28 -> -366.24
    assert out["expected_face2_moment_knm_per_m"] == pytest.approx(-366.24)
    assert out["assembled_face2_moment_knm_per_m"] == pytest.approx(-366.24)


def test_combined_joint_force_error_not_diluted_by_large_lever_arm_moment():
    """Force and moment residuals must be normalized by separate force/moment scales."""
    # Wall at deep elevation y in [-104, -100] with water table at y=-102 (kink inside element).
    nodes = np.array(
        [
            [0.0, -100.0],
            [0.0, -104.0],
            [0.0, -102.0],
            [0.0, -100.0],
            [0.0, -104.0],
            [0.0, -102.0],
        ],
        dtype=float,
    )
    mesh = Mesh(
        nodes,
        (ElementBlock(ElemType.IFACE6, np.arange(6)[None], np.ones(1, dtype=int), "joint"),),
    )
    spec = InterfaceSpec("joint", 1e6, 1e5)
    t = np.array([[[0.0, -10.0]] * 3])
    out = combined_joint_force_moment(mesh, "joint", spec, t, -102.0, tolerance=1e-6)
    # With the kink inside the IFACE6 element, force_error_kn_per_m is ~6.54 kN/m on ~59.6 kN/m
    # (~11% force error). Using a separate force scale keeps relative_residual >= 0.1 instead
    # of diluting it by ~102x from the large lever-arm moment (~6000 kN*m/m).
    assert out["status"] == "failed"
    assert not out["all_passed"]
    assert out["relative_residual"] > 0.05


# ------------------------------------------------------------------ #8 global_balance
def test_gravity_equilibrium_rejects_partial_load_split_and_prior_loads():
    mesh = layered_box(4.0, [0.0, -3.0], -6.0, nx=4, ny_per_layer=[2, 2], etype=ElemType.T6)
    mat = {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3, gamma=18.0)}
    fix = (
        api.Fixity("bottom", True, True),
        api.Fixity("left", True, False),
        api.Fixity("right", True, False),
    )
    # Trigger 1: valid dry partial excavation (load_split = 0.5) must be unsupported, not failed.
    partial_model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        mat,
        {1: "soil", 2: "soil"},
        fixities=fix,
        initial=api.InitialStress("gravity"),
        stages=[api.Stage("half_excavation", active_regions={2}, load_split=0.5)],
    )
    partial_res = api.run(partial_model)
    with pytest.raises(ValueError, match="Partial load-split"):
        gravity_equilibrium_budget(partial_model, partial_res, 0)
    rows = gravity_equilibrium_by_stage(partial_model, partial_res)
    assert rows[0]["status"] == "unsupported"

    # Trigger 2: prior stage had external loads -> subsequent stage must be rejected as unsupported.
    carried_model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        mat,
        {1: "soil", 2: "soil"},
        fixities=fix,
        initial=api.InitialStress("gravity"),
        stages=[
            api.Stage("surcharge", loads=(api.EdgeLoad("top", qn=40.0),)),
            api.Stage("unload_partial", loads=(), load_split=0.5),
        ],
    )
    carried_res = api.run(carried_model)
    carried_rows = gravity_equilibrium_by_stage(carried_model, carried_res)
    assert carried_rows[0]["status"] == "unsupported"
    assert carried_rows[1]["status"] == "unsupported"

    # Trigger 3: corrupted/incomplete stage.lam < 1.0 even when stage_def.load_split == 1.0.
    full_model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        mat,
        {1: "soil", 2: "soil"},
        fixities=fix,
        initial=api.InitialStress("gravity"),
        stages=[api.Stage("excavate", active_regions={2})],
    )
    full_res = api.run(full_model)
    tampered = replace(full_res, stages=[replace(full_res.stages[0], lam=0.8)])
    with pytest.raises(ValueError, match="full load"):
        gravity_equilibrium_budget(full_model, tampered, 0)


# ------------------------------------------ #21 dry_load_balance & excavation_balance
def _split_top_layered_mesh():
    mesh = layered_box(4.0, [0.0, -3.0], -6.0, nx=4, ny_per_layer=[2, 2], etype=ElemType.T3)
    blk = mesh.continuum_blocks()[0]
    cents = mesh.coords[blk.conn].mean(axis=1)
    # Region 3 is the left half of the upper layer (x < 2, y > -3); Region 1 is the right half.
    reg = np.where((cents[:, 1] > -3.0) & (cents[:, 0] < 2.0), 3, blk.region)
    return replace(mesh, blocks=(replace(blk, region=reg),))


def test_excavation_balance_filters_partially_excavated_loaded_edge():
    mesh = _split_top_layered_mesh()
    model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3, gamma=18.0)},
        {1: "soil", 2: "soil", 3: "soil"},
        fixities=(
            api.Fixity("bottom", True, True),
            api.Fixity("left", True, False),
            api.Fixity("right", True, False),
        ),
        initial=api.InitialStress("gravity"),
        stages=[
            api.Stage(
                "excavate_left_keep_top_load",
                active_regions={1, 2},
                loads=(api.EdgeLoad("top", qn=50.0),),
            )
        ],
    )
    res = api.run(model)
    out = excavation_stage_balance(model, res, 0)
    # Remaining half of top edge has length 2.0 m -> external Fy = -50 * 2 = -100 kN/m.
    assert out["external_fy_kn_per_m"] == pytest.approx(-100.0, rel=1e-10)
    assert out["relative_residual"] < 1e-7
    rows = excavation_balance_by_stage(model, res)
    assert rows[0]["status"] == "passed"


def test_dry_load_balance_respects_initial_inactive_regions_and_guards_k0_partial():
    mesh = _split_top_layered_mesh()
    mat = {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3, gamma=18.0)}
    fix = (
        api.Fixity("bottom", True, True),
        api.Fixity("left", True, False),
        api.Fixity("right", True, False),
    )
    # Initial state already excludes region 3; stage keeps the exact same active set.
    model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        mat,
        {1: "soil", 2: "soil", 3: "soil"},
        fixities=fix,
        initial=api.InitialStress("gravity", active_regions=frozenset({1, 2})),
        stages=[
            api.Stage(
                "top_load",
                active_regions=frozenset({1, 2}),
                loads=(api.EdgeLoad("top", qn=50.0),),
            )
        ],
    )
    res = api.run(model)
    audit = dry_stage_load_balance(model, res, 0)
    assert audit["applied_external_fy_kn_per_m"] == pytest.approx(-100.0, rel=1e-10)
    assert audit["relative_imbalance"] < 1e-7
    assert dry_stage_load_balance_by_stage(model, res)[0]["status"] == "passed"

    # Point load on an inactive node is rejected when active_masks is passed.
    inactive_nodes = set(range(mesh.nn)) - set(
        mesh.continuum_blocks()[0].conn[res.stages[0].active["soil"]].ravel().tolist()
    )
    dead_node = next(iter(inactive_nodes))
    with pytest.raises(ValueError, match="active mesh node"):
        independent_stage_loads(
            model,
            api.Stage("pt", loads=(api.PointLoad(dead_node, 10.0, 0.0),)),
            active_masks=res.stages[0].active,
        )

    # Partial stage under k0_field must be rejected as unsupported rather than ignoring f0 release.
    rect = rectangle(4.0, 4.0, 2, 2, ElemType.T3, origin=(0.0, -4.0))
    k0_model = api.Model(
        Analysis.PLANE_STRAIN,
        rect,
        {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3, gamma=18.0)},
        {1: "soil"},
        fixities=fix,
        initial=api.InitialStress("k0_field"),
        stages=[api.Stage("partial", loads=(api.EdgeLoad("top", qn=20.0),), load_split=0.5)],
    )
    k0_res = api.run(k0_model)
    with pytest.raises(ValueError, match="k0_field"):
        dry_stage_load_balance(k0_model, k0_res, 0)

    # Tampered lam != load_split must also be rejected.
    tampered = replace(res, stages=[replace(res.stages[0], lam=0.5)])
    with pytest.raises(ValueError, match="load factor"):
        dry_stage_load_balance(model, tampered, 0)


# ------------------------------------------------------------------ #22 inspection.line_profile
def test_line_profile_excess_pore_returns_zero_on_active_drained_blocks():
    mesh = layered_box(4.0, [0.0, -3.0], -6.0, nx=4, ny_per_layer=[2, 2], etype=ElemType.T6)
    model = api.Model(
        Analysis.PLANE_STRAIN,
        mesh,
        {"soil": api.MaterialSpec.elastic("soil", 20000.0, 0.3, gamma=18.0)},
        {1: "soil", 2: "soil"},
        fixities=(
            api.Fixity("bottom", True, True),
            api.Fixity("left", True, False),
            api.Fixity("right", True, False),
        ),
        initial=api.InitialStress("gravity"),
        stages=[api.Stage("excavate_top", active_regions={2})],
    )
    res = api.run(model)
    assert res.last.excess_pore == {}

    # Query across active bottom layer (y = -4.5): must return 0.0, valid region 2,
    # finite display_xy.
    active_prof = line_profile(res, (0.5, -4.5), (3.5, -4.5), field="excess_pore", count=7)
    np.testing.assert_allclose(active_prof.values, 0.0, atol=1e-12)
    assert np.all(active_prof.regions == 2)
    assert np.isfinite(active_prof.display_xy).all()

    # Query across excavated top layer (y = -1.5): must still be NaN gaps with region == -1.
    void_prof = line_profile(res, (0.5, -1.5), (3.5, -1.5), field="excess_pore", count=5)
    assert np.isnan(void_prof.values).all()
    assert np.all(void_prof.regions == -1)
    assert np.isnan(void_prof.display_xy).all()


# ------------------------------------------------------------------ #23 support_audit
def test_sample_support_profile_accepts_single_element_bar():
    mesh = rectangle(4.0, 2.0, 2, 1, ElemType.T3)
    mesh = add_bar(mesh, 0, 1, "anchor")
    stage = api.StageResult(
        "installed",
        np.zeros((mesh.nn, 2)),
        {},
        np.zeros((mesh.nn, 3)),
        active={"anchor": np.array([True])},
        bars={"anchor": np.array([-42.5])},
    )
    mag = sample_support_profile(
        mesh, stage, "anchor", [mesh.coords[0], mesh.coords[1]], kind="bar", count=5
    )
    signed = sample_support_profile(
        mesh, stage, "anchor", [mesh.coords[0], mesh.coords[1]], kind="bar", count=5, signed=True
    )
    np.testing.assert_allclose(np.asarray(mag["components"])[:, 0], 42.5)
    np.testing.assert_allclose(np.asarray(signed["components"])[:, 0], -42.5)


# ------------------------------------------------------------------ #35 structural_field_review
def test_structural_field_review_filters_to_finest_mesh_pair_only():
    def profile(val, mode="magnitude"):
        return {
            "tag": "pile",
            "kind": "beam",
            "mode": mode,
            "s": [0.0, 0.5, 1.0],
            "components": [[val, val, val]] * 3,
        }

    stages = [api.Stage("s1", active_structures={"pile"})]
    # Coarse mesh h=2.0 has an outlier peak of 100.0; medium h=1.0 and fine
    # h=0.5 are ~10.0 and 10.5.
    rows = [
        {
            "h_m": 2.0,
            "stage": "s1",
            "profiles": {"pile": profile(100.0)},
            "signed_profiles": {"pile": profile(100.0, "signed_local")},
        },
        {
            "h_m": 1.0,
            "stage": "s1",
            "profiles": {"pile": profile(10.0)},
            "signed_profiles": {"pile": profile(10.0, "signed_local")},
        },
        {
            "h_m": 0.5,
            "stage": "s1",
            "profiles": {"pile": profile(10.5)},
            "signed_profiles": {"pile": profile(10.5, "signed_local")},
        },
    ]
    sens = support_field_sensitivity(rows, (2.0, 1.0, 0.5), stages, ("pile",), ())
    # support_field_sensitivity emits both (2.0->1.0) and (1.0->0.5) pairs.
    assert len(sens["comparisons"]) == 4

    review = structural_field_review(sens)
    assert review["status"] == "diagnostic_only"
    # Only the finest pair (to_h_m == 0.5) should appear in ranked, and peaks
    # must NOT include 100.0.
    assert len(review["ranked"]) == 6  # 2 modes * 3 components (N, V, M) for the single finest pair
    assert all(item["to_h_m"] == pytest.approx(0.5) for item in review["ranked"])
    assert all(item["from_h_m"] == pytest.approx(1.0) for item in review["ranked"])
    assert all(
        item["cross_stage_reference_peak"] == pytest.approx(10.5) for item in review["ranked"]
    )


# ------------------------------------------ #36 recovery & support_coverage_acceptance
def test_recovery_raises_value_error_instead_of_stop_iteration_on_empty_gp_values():
    mesh = rectangle(2.0, 2.0, 1, 1, ElemType.T3)
    with pytest.raises(ValueError, match="gp_values"):
        nodal_average(mesh, {})
    with pytest.raises(ValueError, match="gp_values"):
        spr(mesh, {}, {})


def test_support_coverage_acceptance_rejects_nonfinite_sizes_and_bad_count_types():
    with pytest.raises(ValueError, match="finite"):
        support_coverage_acceptance([], (float("nan"),), ("s1",))
    with pytest.raises(ValueError, match="positive"):
        support_coverage_acceptance([], (-1.0,), ("s1",))

    malformed_row = {
        "h_m": 1.0,
        "stage": "s1",
        "support_result_coverage": {
            "status": "passed",
            "declared_structures": 1,
            "checked_structures": 1,
            "failed_structures": 0,
            "details": [
                {"tag": "pile", "status": "passed", "active_elements": None, "total_elements": "2"}
            ],
        },
    }
    report = support_coverage_acceptance([malformed_row], (1.0,), ("s1",))
    assert report["status"] == "failed"
    assert report["failed"] == 1

    bool_row = {
        "h_m": 1.0,
        "stage": "s1",
        "support_result_coverage": {
            "status": "passed",
            "declared_structures": True,
            "checked_structures": True,
            "failed_structures": False,
            "details": [
                {"tag": "pile", "status": "passed", "active_elements": True, "total_elements": True}
            ],
        },
    }
    bool_report = support_coverage_acceptance([bool_row], (1.0,), ("s1",))
    assert bool_report["status"] == "failed"
    assert bool_report["failed"] == 1
