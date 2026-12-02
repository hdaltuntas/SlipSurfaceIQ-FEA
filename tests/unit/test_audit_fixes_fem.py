"""Regression tests for FEM core audit fixes (#1, #3, #4, #5, #6, #17, #18, #33)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from slipsurface.fe2d import api
from slipsurface.fe2d.core.units import GAMMA_W
from slipsurface.fe2d.fem.loads import k0_stress_field, unit_weight_profile
from slipsurface.fe2d.fem.materials.drucker_prager import DruckerPrager, VonMises
from slipsurface.fe2d.fem.materials.mcc import ModifiedCamClay
from slipsurface.fe2d.fem.srf import strength_reduction
from slipsurface.fe2d.fem.static import StaticSolver
from slipsurface.fe2d.fem.structural import BarGroup
from slipsurface.fe2d.mesh import rectangle
from slipsurface.fe2d.mesh.structures import add_bar, add_beams, insert_interface
from slipsurface.fe2d.model.boundary import Fixity, HeadBC, WaterCondition
from slipsurface.fe2d.model.materials import BoltSpec, InterfaceSpec, LinerSpec, MaterialSpec
from slipsurface.fe2d.model.model import Model
from slipsurface.fe2d.model.stages import InitialStress, SolverSettings, Stage


def _split_vertical_mesh(
    lx: float = 4.0,
    ly: float = 2.0,
    nx: int = 4,
    ny: int = 2,
    x_cut: float = 2.0,
    etype: api.ElemType = api.ElemType.Q4,
) -> api.Mesh:
    mesh = rectangle(lx, ly, nx, ny, etype=etype)
    # Assign left half to region 1 and right half to region 2
    blk = mesh.blocks[0]
    xc = mesh.coords[blk.conn, 0].mean(axis=1)
    blk.region[:] = np.where(xc < x_cut, 1, 2)
    ids = np.flatnonzero(np.abs(mesh.coords[:, 0] - x_cut) < 1e-10)
    ids = ids[np.argsort(mesh.coords[ids, 1])]
    if etype in (api.ElemType.T6, api.ElemType.Q8):
        edges = np.column_stack([ids[:-2:2], ids[2::2], ids[1::2]])
    else:
        edges = np.column_stack([ids[:-1], ids[1:]])
    mesh.edge_sets["cut"] = edges
    return mesh


# ------------------------------------------------------------------ Bug #1
def test_seepage_two_sided_wall_interfaces_receive_soil_pore_pressures():
    """Wall nodes on f1 are non-continuum (NaN in seepage); interfaces must read soil f2."""
    mesh = _split_vertical_mesh(lx=4.0, ly=2.0, nx=4, ny=2, x_cut=2.0, etype=api.ElemType.Q4)
    mesh = add_beams(mesh, "cut", "wall")
    mesh = insert_interface(mesh, "cut", "iface_L", side="left")
    mesh = insert_interface(mesh, "cut", "iface_R", side="right")

    water = WaterCondition.seepage(
        heads=(HeadBC("left", 4.0), HeadBC("right", 1.0)),
    )
    mat = MaterialSpec.elastic("soil", E=2e4, nu=0.3, gamma=0.0, gamma_sat=0.0)
    liner = LinerSpec("wall", E=3e7, nu=0.2, A=0.3, I=0.01, As=0.25)
    iface = InterfaceSpec("if", kn=1e6, ks=1e5, c=1e6, phi=0.0)
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": mat},
        region_material={1: "soil", 2: "soil"},
        liners={"wall": liner},
        interfaces={"iface_L": iface, "iface_R": iface},
        fixities=(
            Fixity("bottom", ux=True, uy=True, rz=True),
            Fixity("left", ux=True, uy=False),
            Fixity("right", ux=True, uy=False),
        ),
        initial=InitialStress(mode="none"),
        stages=[
            Stage(
                "seep",
                active_structures=("wall", "iface_L", "iface_R"),
                water=water,
            )
        ],
    )
    solver = StaticSolver(model)
    res = solver.run()
    assert solver.system is not None
    p_by_tag = {s.group.tag: s.p for s in solver.system.struct}
    g_l = next(g for g in solver.groups if g.tag == "iface_L")
    g_r = next(g for g in solver.groups if g.tag == "iface_R")
    expected_l = GAMMA_W * np.maximum(4.0 - g_l.xip[..., 1], 0.0)
    expected_r = GAMMA_W * np.maximum(1.0 - g_r.xip[..., 1], 0.0)
    np.testing.assert_allclose(p_by_tag["iface_L"], expected_l, rtol=1e-6, atol=1e-6)
    np.testing.assert_allclose(p_by_tag["iface_R"], expected_r, rtol=1e-6, atol=1e-6)
    # Higher upstream head on left must push the wall in +x direction
    wall_nodes = np.unique(mesh.block("wall").conn)
    top_wall = wall_nodes[np.argmax(mesh.coords[wall_nodes, 1])]
    assert res.last.u[top_wall, 0] > 0.0


def test_seepage_single_impermeable_interface_is_symmetric_and_orientation_independent():
    """Single impermeable cut with p1 != p2 must use symmetric mean independent of side."""
    results = []
    for side in ("left", "right"):
        mesh = _split_vertical_mesh(lx=4.0, ly=2.0, nx=4, ny=2, x_cut=2.0, etype=api.ElemType.Q4)
        mesh = insert_interface(mesh, "cut", "joint", side=side)
        water = WaterCondition.seepage(
            heads=(HeadBC("left", 5.0), HeadBC("right", 1.0)),
        )
        mat = MaterialSpec.elastic("soil", E=2e4, nu=0.3, gamma=0.0, gamma_sat=0.0)
        iface = InterfaceSpec("joint", kn=1e6, ks=1e5, c=1e6, phi=0.0)
        model = Model(
            analysis=api.Analysis.PLANE_STRAIN,
            mesh=mesh,
            materials={"soil": mat},
            region_material={1: "soil", 2: "soil"},
            interfaces={"joint": iface},
            fixities=(
                Fixity("bottom", ux=False, uy=True),
                Fixity("left", ux=True, uy=False),
                Fixity("right", ux=True, uy=False),
            ),
            initial=InitialStress(mode="none"),
            stages=[Stage("seep", active_structures=("joint",), water=water)],
        )
        solver = StaticSolver(model)
        res = solver.run()
        assert solver.system is not None
        p_joint = solver.system.struct[0].p
        g = solver.groups[0]
        expected_mid = 0.5 * (
            GAMMA_W * np.maximum(5.0 - g.xip[..., 1], 0.0)
            + GAMMA_W * np.maximum(1.0 - g.xip[..., 1], 0.0)
        )
        np.testing.assert_allclose(p_joint, expected_mid, rtol=1e-6, atol=1e-6)
        # Sort each element's IP tractions by IP y-coordinate so left/right edge reversals align
        y_ip = g.xip[..., 1]
        t_n = res.last.interfaces["joint"][..., 1]
        ordered = np.take_along_axis(t_n, np.argsort(y_ip, axis=1), axis=1)
        results.append(ordered)
    # Effective normal traction across the cut must be identical for side="left" and side="right"
    np.testing.assert_allclose(results[0], results[1], rtol=1e-6, atol=1e-6)


# ------------------------------------------------------------------ Bug #3
def test_excavating_one_side_of_submerged_interface_applies_exposed_hydrostatic_pressure():
    """Excavating one side deactivates the interface; the remaining submerged face
    must get water pressure."""
    mesh = _split_vertical_mesh(lx=4.0, ly=2.0, nx=4, ny=2, x_cut=2.0, etype=api.ElemType.T6)
    mesh = insert_interface(mesh, "cut", "joint", side="right")
    water = WaterCondition.piezo([[0.0, 3.0], [4.0, 3.0]])
    # Neutrally buoyant elastic block (gamma_sat == GAMMA_W) completely submerged (h=3 > y_top=2):
    # Hydrostatic water on ALL four exterior faces must produce zero effective stress everywhere
    # and exact total horizontal reaction on the fixed left wall.
    mat = MaterialSpec.elastic("soil", E=1e4, nu=0.25, gamma=GAMMA_W, gamma_sat=GAMMA_W)
    iface = InterfaceSpec("joint", kn=1e6, ks=1e5, c=1e6, phi=0.0)
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": mat},
        region_material={1: "soil", 2: "soil"},
        interfaces={"joint": iface},
        fixities=(
            Fixity("bottom", ux=False, uy=True),
            Fixity("left", ux=True, uy=False),
        ),
        initial=InitialStress(mode="field", field=(0.0, 0.0, 0.0, 0.0), gravity=True),
        stages=[
            # Stage 1: both blocks active, interface inactive (tied internal cut)
            Stage("both_tied", active_regions=frozenset({1, 2}), active_structures=(), water=water),
            # Stage 2: excavate right block -> interface deactivated; x=2 face now
            # exposed underwater.
            Stage(
                "excavate_right",
                active_regions=frozenset({1}),
                active_structures=("joint",),
                water=water,
            ),
        ],
    )
    res = api.run(model)
    # On prescribed left ux DOFs, pore.water_forces omits the boundary water load so reported
    # reactions equal total (effective + water) thrust = int_0^2 gamma_w*(3 - y) dy = 4 * gamma_w.
    expected_total_rx = GAMMA_W * (3.0 * 2.0 - 0.5 * 2.0**2)
    # Stage 1 (tied internal cut): total reaction equals water thrust, zero effective stress
    np.testing.assert_allclose(
        res.stage("both_tied").reactions[:, 0].sum(), expected_total_rx, rtol=1e-6, atol=1e-8
    )
    np.testing.assert_allclose(res.stage("both_tied").sig["soil"], 0.0, atol=1e-8)
    # Stage 2 (right side excavated): exposed face at x=2 MUST receive hydrostatic pressure,
    # maintaining zero effective stress and exact total reaction on the left wall.
    exc = res.stage("excavate_right")
    assert not np.any(exc.active["joint"])
    np.testing.assert_allclose(exc.reactions[:, 0].sum(), expected_total_rx, rtol=1e-6, atol=1e-8)
    active_ids = exc.active["soil"]
    np.testing.assert_allclose(exc.sig["soil"][active_ids], 0.0, atol=1e-8)


# ------------------------------------------------------------------ Bug #4
def test_mcc_consistent_tangent_is_nonsingular_and_exact_at_isotropic_yielding():
    """At s_tr == 0 (isotropic virgin compression), MCC tangent must keep 2G/a * P_dev."""
    mcc = ModifiedCamClay(nu=0.3, M=1.0, lam=0.2, kappa=0.04, e0=1.0, OCR=1.0)
    sig_n = np.array([[-100.0, -100.0, -100.0, 0.0]])
    deps = np.array([[-1e-3, -1e-3, -1e-3, 0.0]])
    q_n = np.array([[0.0, 100.0]])
    sig, _, D, flag = mcc.integrate(sig_n, deps, q_n)
    assert flag[0] == api.PlasticFlag.SHEAR
    assert np.all(np.isfinite(D[0]))
    assert D[0, 3, 3] > 0.0
    assert abs(np.linalg.det(D[0])) > 1.0

    # Verify every column of D[0] against central finite differences
    eps = 1e-7
    D_fd = np.empty((4, 4))
    for j in range(4):
        de = np.zeros((1, 4))
        de[0, j] = eps
        sp, _, _, _ = mcc.integrate(sig_n, deps + de, q_n)
        sm, _, _, _ = mcc.integrate(sig_n, deps - de, q_n)
        D_fd[:, j] = (sp[0] - sm[0]) / (2.0 * eps)
    np.testing.assert_allclose(D[0], D_fd, rtol=1e-5, atol=1e-5)


def test_mcc_isotropic_virgin_compression_nr_converges():
    """Global NR solve of isotropic virgin compression must not hit SingularSystemError."""
    mesh = rectangle(1.0, 1.0, 1, 1, etype=api.ElemType.Q4)
    clay = MaterialSpec.mcc("clay", nu=0.3, M=1.0, lam=0.2, kappa=0.04, e0=1.0, OCR=1.0)
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"clay": clay},
        region_material={1: "clay"},
        fixities=(Fixity("bottom", ux=False, uy=True), Fixity("left", ux=True, uy=False)),
        initial=InitialStress(mode="field", field=(-100.0, -100.0, -100.0, 0.0)),
        stages=[
            Stage(
                "compress",
                loads=(api.EdgeLoad("top", qn=120.0), api.EdgeLoad("right", qn=120.0)),
            )
        ],
        settings=SolverSettings(method="NR"),
    )
    res = api.run(model)
    assert res.last.history is not None
    assert res.last.history.n_steps >= 1
    assert np.all(np.isfinite(res.last.sig["soil"]))


# ------------------------------------------------------------------ Bug #5
def test_k0_field_includes_ponded_water_overburden_above_surface_y():
    """Ponded water (h > surface_y) must contribute -gamma_w*(h - surface_y) to total sv."""
    mesh = rectangle(4.0, 5.0, 2, 4, etype=api.ElemType.Q4, origin=(0.0, -5.0))
    water = WaterCondition.piezo([[0.0, 3.0], [4.0, 3.0]])
    # Cohesionless zero-dilation MC would raise MaterialIntegrationError if tensile stresses occur
    sand = MaterialSpec.mohr_coulomb(
        "sand", E=2e4, nu=0.3, c=0.0, phi=30.0, psi=0.0, gamma=18.0, gamma_sat=20.0
    )
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"sand": sand},
        region_material={1: "sand"},
        fixities=(
            Fixity("bottom", ux=True, uy=True),
            Fixity("left", ux=True, uy=False),
            Fixity("right", ux=True, uy=False),
        ),
        initial=InitialStress(mode="k0_field", surface_y=0.0, water=water),
        stages=[Stage("hold", water=water)],
    )
    solver = StaticSolver(model)
    res = solver.run()
    xg = res.geom["soil"].xg
    depth = -xg[..., 1]
    expected_sve = -(20.0 - GAMMA_W) * depth
    np.testing.assert_allclose(res.initial.sig["soil"][..., 1], expected_sve, rtol=1e-6, atol=1e-6)
    assert np.all(res.initial.sig["soil"][..., 1] <= 1e-10)
    # Must be in equilibrium: hold stage produces essentially zero displacement
    np.testing.assert_allclose(res.last.u, 0.0, atol=1e-9)


def test_k0_field_ponded_seepage_includes_surface_overburden():
    """Ponded seepage head above surface_y must also keep initial effective stress compressive."""
    mesh = rectangle(4.0, 5.0, 2, 4, etype=api.ElemType.Q4, origin=(0.0, -5.0))
    water = WaterCondition.seepage(heads=(HeadBC("top", 3.0), HeadBC("bottom", 3.0)))
    sand = MaterialSpec.mohr_coulomb(
        "sand", E=2e4, nu=0.3, c=0.0, phi=30.0, psi=0.0, gamma=18.0, gamma_sat=20.0
    )
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"sand": sand},
        region_material={1: "sand"},
        fixities=(
            Fixity("bottom", ux=True, uy=True),
            Fixity("left", ux=True, uy=False),
            Fixity("right", ux=True, uy=False),
        ),
        initial=InitialStress(mode="k0_field", surface_y=0.0, water=water),
        stages=[Stage("hold", water=water)],
    )
    res = api.run(model)
    xg = res.geom["soil"].xg
    expected_sve = -(20.0 - GAMMA_W) * (-xg[..., 1])
    np.testing.assert_allclose(res.initial.sig["soil"][..., 1], expected_sve, rtol=1e-6, atol=1e-6)
    np.testing.assert_allclose(res.last.u, 0.0, atol=1e-9)


# ------------------------------------------------------------------ Bug #6
def test_project_projects_interface_tractions_when_continuum_is_elastic():
    """StaticSolver.project must project nonlinear interfaces even when lay.linear is True."""
    mesh = _split_vertical_mesh(lx=4.0, ly=2.0, nx=2, ny=2, x_cut=2.0, etype=api.ElemType.Q4)
    mesh = insert_interface(mesh, "cut", "joint", side="right")
    rock = MaterialSpec.elastic("rock", E=1e5, nu=0.25, gamma=0.0, gamma_sat=0.0)
    # Initial stress has shear tau_xy = 50 kPa, normal sxx = -10 kPa -> exceeds c=5, phi=0
    joint = InterfaceSpec("joint", kn=1e6, ks=1e5, c=5.0, phi=0.0, psi=0.0)
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"rock": rock},
        region_material={1: "rock", 2: "rock"},
        interfaces={"joint": joint},
        fixities=(
            Fixity("bottom", ux=True, uy=True),
            Fixity("left", ux=True, uy=False),
            Fixity("right", ux=True, uy=False),
        ),
        initial=InitialStress(
            mode="field",
            field=(-10.0, -10.0, -10.0, 50.0),
            active_structures=frozenset({"joint"}),
        ),
        stages=[],
    )
    res = api.run(model)
    tau = res.initial.interfaces["joint"][..., 0]
    assert np.all(np.abs(tau) <= 5.0 + 1e-8)


def test_srf_elastic_continuum_with_mc_interface_projects_and_matches_exact_fos():
    """SRF on elastic block sliding on MC joint must project joint tractions and match c/tau."""
    mesh = rectangle(2.0, 2.0, 2, 2, etype=api.ElemType.Q4)
    blk = mesh.blocks[0]
    yc = mesh.coords[blk.conn, 1].mean(axis=1)
    blk.region[:] = np.where(yc < 1.0, 1, 2)
    ids = np.flatnonzero(np.abs(mesh.coords[:, 1] - 1.0) < 1e-10)
    ids = ids[np.argsort(mesh.coords[ids, 0])]
    mesh.edge_sets["slip"] = np.column_stack([ids[:-1], ids[1:]])
    mesh = insert_interface(mesh, "slip", "joint", side="left")

    rock = MaterialSpec.elastic("rock", E=1e5, nu=0.2, gamma=0.0, gamma_sat=0.0)
    # Normal load qn = 100 kPa (sigma_n = -100), shear load qt = 20 kPa.
    # Joint c = 10 kPa, phi = 20 deg -> shear capacity = 10 + 100*tan(20) = 46.397 kPa
    # Exact FoS = 46.397 / 20 = 2.31985
    joint = InterfaceSpec("joint", kn=1e6, ks=1e5, c=10.0, phi=20.0, psi=0.0)
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"rock": rock},
        region_material={1: "rock", 2: "rock"},
        interfaces={"joint": joint},
        fixities=(Fixity("bottom", ux=True, uy=True),),
        initial=InitialStress(mode="none"),
        stages=[
            Stage(
                "load",
                active_structures=("joint",),
                loads=(api.EdgeLoad("top", qn=100.0, qt=20.0),),
            )
        ],
    )
    srf = strength_reduction(model, tol=0.02)
    expected_fos = (10.0 + 100.0 * math.tan(math.radians(20.0))) / 20.0
    assert abs(srf.factor - expected_fos) < 0.05


# ------------------------------------------------------------------ Bug #17
def test_unit_weight_profile_handles_elements_entirely_above_surface_y():
    """Elements above surface_y must not cause IndexError in unit_weight_profile or k0_field."""
    yr = [np.array([[0.0, 5.0], [6.0, 10.0]])]
    gam = [np.array([20.0, 20.0])]
    z_desc, sv_desc = unit_weight_profile(yr, gam, surface_y=5.0)
    np.testing.assert_allclose(z_desc, [5.0, 0.0])
    np.testing.assert_allclose(sv_desc, [0.0, -100.0])

    # All elements strictly above surface_y
    z_desc2, sv_desc2 = unit_weight_profile([np.array([[6.0, 10.0]])], [np.array([20.0])], 5.0)
    np.testing.assert_allclose(z_desc2, [5.0])
    np.testing.assert_allclose(sv_desc2, [0.0])

    # Full k0_stress_field call with Gauss points both below and above surface_y
    xg = [np.array([[[1.0, 2.5]], [[1.0, 8.0]]])]
    sig = k0_stress_field(xg, yr, gam, [np.array([0.5, 0.5])], surface_y=5.0)[0]
    np.testing.assert_allclose(sig[0, 0, 1], -50.0)
    np.testing.assert_allclose(sig[1, 0, 1], 0.0)


# ------------------------------------------------------------------ Bug #18
def test_bar_group_rejects_axisymmetric_analysis():
    """BarGroup must reject Analysis.AXISYMMETRIC just like BeamGroup/BondedBarGroup."""
    mesh = rectangle(2.0, 2.0, 2, 2, etype=api.ElemType.Q4, origin=(1.0, 0.0))
    n0 = int(np.argmin(np.linalg.norm(mesh.coords - [1.0, 1.0], axis=1)))
    n1 = int(np.argmin(np.linalg.norm(mesh.coords - [3.0, 1.0], axis=1)))
    mesh = add_bar(mesh, n0, n1, "bolt")
    spec = BoltSpec("bolt", EA=1e5, T_yield=200.0, spacing_out_of_plane=1.5)
    with pytest.raises(NotImplementedError, match="axisym"):
        BarGroup(mesh.block("bolt"), mesh.coords, spec, api.Analysis.AXISYMMETRIC)

    model = Model(
        analysis=api.Analysis.AXISYMMETRIC,
        mesh=mesh,
        materials={"soil": MaterialSpec.elastic("soil", 1e4, 0.3)},
        region_material={1: "soil"},
        bolts={"bolt": spec},
        fixities=(Fixity("bottom", ux=True, uy=True),),
        initial=InitialStress(mode="none"),
        stages=[Stage("s1", active_structures=("bolt",))],
    )
    with pytest.raises(NotImplementedError, match="axisym"):
        StaticSolver(model)


# ------------------------------------------------------------------ Bug #33 (FEM parts)
def test_drucker_prager_zero_strength_cylinder_does_not_raise_runtime_error():
    """VonMises(sy=0) and DruckerPrager(alpha=0, k=0) must return hydrostatic stress cleanly."""
    for cm in (
        VonMises(E=1e4, nu=0.3, sy=0.0),
        DruckerPrager.from_mc(E=1e4, nu=0.3, c=0.0, phi=0.0, psi=0.0),
    ):
        sig_n = np.array([[-50.0, -50.0, -50.0, 0.0]])
        deps = np.array([[1e-3, -1e-3, 0.0, 2e-3]])
        q_n = np.zeros((1, 1))
        sig, q, D, flag = cm.integrate(sig_n, deps, q_n)
        assert flag[0] == api.PlasticFlag.SHEAR
        # Deviatoric stress must vanish; mean stress unchanged (pure shear increment)
        np.testing.assert_allclose(sig[0], [-50.0, -50.0, -50.0, 0.0], atol=1e-10)
        assert q[0, 0] > 0.0
        # Tangent is pure bulk modulus K * (m outer m)
        expected_D = cm.K * np.outer([1.0, 1.0, 1.0, 0.0], [1.0, 1.0, 1.0, 0.0])
        np.testing.assert_allclose(D[0], expected_D, rtol=1e-12, atol=1e-12)


def test_shotcrete_ei_only_liner_applies_first_stage_maturity():
    """_set_stage_shotcrete_sections must trigger when shotcrete_EI > 0
    even if shotcrete_EA == 0."""
    mesh = rectangle(2.0, 1.0, 2, 1, etype=api.ElemType.Q4)
    mesh = add_beams(mesh, "top", "liner")
    liner = LinerSpec(
        "liner",
        E=3e7,
        nu=0.2,
        A=0.2,
        I=1e-3,
        As=0.16,
        shotcrete_EA=0.0,
        shotcrete_EI=0.5 * 3e7 * 1e-3,
        initial_capacity_percent=20.0,
    )
    model = Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": MaterialSpec.elastic("soil", 1e4, 0.3)},
        region_material={1: "soil"},
        liners={"liner": liner},
        fixities=(Fixity("bottom", ux=True, uy=True),),
        initial=InitialStress(mode="none"),
        stages=[
            Stage("young", active_structures=("liner",)),
            Stage("cured", active_structures=("liner",)),
        ],
    )
    solver = StaticSolver(model)
    beam = next(g for g in solver.groups if g.tag == "liner")
    solver._set_stage_shotcrete_sections(1)
    assert beam.spec.I == pytest.approx(liner.at_shotcrete_capacity(20.0).I)
    solver._set_stage_shotcrete_sections(2)
    assert beam.spec.I == pytest.approx(liner.I)
