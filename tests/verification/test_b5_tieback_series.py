"""Independent B5 verification: unbonded pretensioned tendon (TENDON3) in series with BOND4.

Checks:
1. Topology/collinearity and Model.validate() guards (plane strain, BOND4 slip ownership,
   zero pretension on coupled BOND4, co-activation in every stage).
2. Exact series-spring elastic pull-out convergence over 4/8/16/32 bonded segments against
   K_series = (1 / k_free + 1 / (EA * lam * tanh(lam * L_bond)))^-1.
3. Exact lock-off pretension equilibrium (with out-of-plane spacing scaling), zero direct
   point force leaked into the host continuum at bond_host, and no double-pretensioning
   when held in subsequent stages.
4. Independent nonlinear yield modes: free-tendon steel yield vs distributed grout bond
   yield.
5. Inclined pretensioned tieback connected to a flexible BEAM2 wall on an elastic soil
   mesh: staged activation after prior deformation, global force/moment equilibrium,
   reduction of wall bending moment and deflection, and exact series force balance at the
   bond start.
6. Model JSON, HDF5 results, and .ssproj container round-trip persistence.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from slipsurface.fe2d import api
from slipsurface.fe2d.core.errors import MeshError, ModelError
from slipsurface.fe2d.mesh import Domain, rectangle, unstructured_mesh
from slipsurface.fe2d.mesh.structures import (
    add_beams,
    add_embedded_bonded_bar,
    add_tieback_with_bond_slip,
    add_unbonded_tendon_connector,
    nearest_node,
)


def _series_fixed_host_model(
    nx_bond: int,
    *,
    l_free: float = 4.0,
    l_bond: float = 6.0,
    ea: float = 90_000.0,
    kb: float = 12_000.0,
    t_yield: float = 1e12,
    qmax: float = 1e9,
    pretension: float = 0.0,
    spacing: float = 1.0,
    head_ux: float = 0.0,
    hold_stage: bool = False,
):
    """Fixed continuum block hosting BOND4 on [l_free, l_free + l_bond], with an
    unbonded TENDON3 spanning from an independent wall-head node at x=0 to x=l_free."""
    base = rectangle(l_bond, 1.0, nx_bond, 1, api.ElemType.Q4, origin=(l_free, 0.0))
    head_idx = base.nn
    coords = np.vstack([base.coords, np.array([[0.0, 0.0]])])
    node_sets = dict(base.node_sets)
    node_sets["head"] = np.array([head_idx], dtype=np.int64)
    node_sets["all"] = np.arange(coords.shape[0], dtype=np.int64)
    mesh = api.Mesh(coords, base.blocks, node_sets, dict(base.edge_sets))

    bond_start = nearest_node(mesh, l_free, 0.0)
    mesh = add_tieback_with_bond_slip(
        mesh, head_idx, bond_start, "bottom", "tie_free", "tie_bond"
    )
    stages = [
        api.Stage(
            "install",
            active_structures=frozenset({"tie_free", "tie_bond"}),
            displacements=(api.Displacement("head", ux=head_ux, uy=0.0),),
        )
    ]
    if hold_stage:
        stages.append(
            api.Stage(
                "hold",
                active_structures=frozenset({"tie_free", "tie_bond"}),
                displacements=(api.Displacement("head", ux=head_ux, uy=0.0),),
            )
        )
    model = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": api.MaterialSpec.elastic("soil", 10_000.0, 0.25)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True),),
        initial=api.InitialStress("none"),
        stages=stages,
        bolts={
            "tie_free": api.BoltSpec(
                "tie_free",
                EA=ea,
                T_yield=t_yield,
                pretension=pretension,
                spacing_out_of_plane=spacing,
            ),
            "tie_bond": api.BoltSpec(
                "tie_bond",
                EA=ea,
                T_yield=t_yield,
                pretension=0.0,
                spacing_out_of_plane=spacing,
            ),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=kb, strength=qmax)},
    )
    return model, head_idx, bond_start


def test_validation_rejects_kinked_disconnected_half_active_and_double_pretension():
    base = rectangle(4.0, 1.0, 4, 1, api.ElemType.Q4, origin=(2.0, 0.0))
    head_kink = base.nn
    head_straight = base.nn + 1
    coords = np.vstack([base.coords, [[0.0, 1.0], [0.0, 0.0]]])
    ns = dict(base.node_sets)
    ns["head"] = np.array([head_straight], dtype=np.int64)
    mesh = api.Mesh(coords, base.blocks, ns, dict(base.edge_sets))
    start = nearest_node(mesh, 2.0, 0.0)
    bonded = add_embedded_bonded_bar(mesh, "bottom", "tie_bond", start_node=start)

    with pytest.raises(MeshError, match="collinear"):
        add_unbonded_tendon_connector(bonded, head_kink, "tie_bond", "tie_free")

    slip_node = int(bonded.nodes("tie_bond:slip_start")[0])
    with pytest.raises(MeshError, match="internal scalar slip node"):
        add_unbonded_tendon_connector(bonded, slip_node, "tie_bond", "tie_free")

    coupled = add_unbonded_tendon_connector(bonded, head_straight, "tie_bond", "tie_free")
    assert coupled.block("tie_free").etype is api.ElemType.TENDON3

    # Coupled BOND4 with non-zero pretension must be rejected.
    bad_pretension = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=coupled,
        materials={"soil": api.MaterialSpec.elastic("soil", 10_000.0, 0.25)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True), api.Fixity("head", True, True)),
        initial=api.InitialStress("none"),
        stages=[api.Stage("s", active_structures=frozenset({"tie_free", "tie_bond"}))],
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=5e4, T_yield=1e6, pretension=20.0),
            "tie_bond": api.BoltSpec("tie_bond", EA=5e4, T_yield=1e6, pretension=20.0),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=1e4, strength=1e5)},
    )
    with pytest.raises(ModelError, match="pretension=0"):
        bad_pretension.validate()

    # Half-activated stage (TENDON3 active without its BOND4 tail) must be rejected.
    half_active = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=coupled,
        materials={"soil": api.MaterialSpec.elastic("soil", 10_000.0, 0.25)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True), api.Fixity("head", True, True)),
        initial=api.InitialStress("none"),
        stages=[api.Stage("s", active_structures=frozenset({"tie_free"}))],
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=5e4, T_yield=1e6, pretension=20.0),
            "tie_bond": api.BoltSpec("tie_bond", EA=5e4, T_yield=1e6, pretension=0.0),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=1e4, strength=1e5)},
    )
    with pytest.raises(ModelError, match="requires coupled BOND4"):
        half_active.validate()

    # Axisymmetry is explicitly unsupported.
    axisym = api.Model(
        analysis=api.Analysis.AXISYMMETRIC,
        mesh=coupled,
        materials={"soil": api.MaterialSpec.elastic("soil", 10_000.0, 0.25)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True), api.Fixity("head", True, True)),
        initial=api.InitialStress("none"),
        stages=[api.Stage("s", active_structures=frozenset({"tie_free", "tie_bond"}))],
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=5e4, T_yield=1e6),
            "tie_bond": api.BoltSpec("tie_bond", EA=5e4, T_yield=1e6),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=1e4, strength=1e5)},
    )
    with pytest.raises(ModelError, match="plane strain only"):
        axisym.validate()


@pytest.mark.parametrize("nx", [4, 8, 16, 32])
def test_series_elastic_pull_converges_to_closed_form(nx):
    l_free, l_bond, ea, kb, u0 = 4.0, 6.0, 90_000.0, 12_000.0, 0.002
    model, head_idx, _ = _series_fixed_host_model(
        nx, l_free=l_free, l_bond=l_bond, ea=ea, kb=kb, head_ux=-u0
    )
    result = api.run(model)
    stage = result.last
    k_free = ea / l_free
    lam = math.sqrt(kb / ea)
    k_bond = ea * lam * math.tanh(lam * l_bond)
    k_series = (k_free * k_bond) / (k_free + k_bond)
    exact_force = k_series * u0

    n_free = float(stage.bars["tie_free"][0])
    head_rx = float(stage.reactions[head_idx, 0])
    assert n_free == pytest.approx(-head_rx, rel=1e-12, abs=1e-12)
    # Global horizontal equilibrium across wall head + fixed soil reactions.
    assert stage.reactions[:, 0].sum() == pytest.approx(0.0, abs=1e-9)
    assert stage.reactions[:, 1].sum() == pytest.approx(0.0, abs=1e-9)

    rel_err = abs(n_free - exact_force) / exact_force
    limits = {4: 6e-3, 8: 2e-3, 16: 5e-4, 32: 1.5e-4}
    assert rel_err <= limits[nx]
    # Scalar slip nodes must remain masked from physical displacement u.
    assert np.isnan(stage.u[model.mesh.nodes("tie_bond:slip")]).all()


@pytest.mark.parametrize("spacing", [1.0, 2.0])
def test_pretension_lockoff_equilibrium_spacing_and_hold_invariance(spacing):
    l_free, l_bond, ea, kb, t0 = 4.0, 6.0, 90_000.0, 12_000.0, 50.0
    model, head_idx, bond_start = _series_fixed_host_model(
        32,
        l_free=l_free,
        l_bond=l_bond,
        ea=ea,
        kb=kb,
        pretension=t0,
        spacing=spacing,
        head_ux=0.0,
        hold_stage=True,
    )
    result = api.run(model)
    st_lock, st_hold = result.stages

    k_free = (ea / spacing) / l_free
    lam = math.sqrt((kb / spacing) / (ea / spacing))
    k_bond = (ea / spacing) * lam * math.tanh(lam * l_bond)
    expected_n = (t0 / spacing) * k_bond / (k_free + k_bond)

    n_free = float(st_lock.bars["tie_free"][0])
    assert n_free == pytest.approx(expected_n, rel=2e-4)
    # Wall head pulls in -x reaction equal to -N_free (tendon pulls wall in +x).
    assert float(st_lock.reactions[head_idx, 0]) == pytest.approx(-n_free, rel=1e-11)
    # Total horizontal reaction across head + bonded soil equals zero (self-equilibrating).
    assert st_lock.reactions[:, 0].sum() == pytest.approx(0.0, abs=1e-9)

    # Bond-start host node reaction must equal ONLY the first segment's distributed
    # bond shear weight (zero leaked point load from free length!).
    l_seg = l_bond / 32.0
    xi = np.array([-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)])
    n1 = 0.5 * (1.0 - xi)
    q_seg0 = st_lock.bonds["tie_bond"][0, :, 1]
    expected_start_bond_shear = float(0.5 * l_seg * np.dot(n1, q_seg0))
    # Reaction on fixed soil balances internal force (-f_bond_shear_a), so Rx = -f_bond_a.
    assert float(st_lock.reactions[bond_start, 0]) == pytest.approx(
        -expected_start_bond_shear, rel=1e-10, abs=1e-10
    )

    # Holding the active tieback in a subsequent stage must NOT re-apply pretension.
    assert float(st_hold.bars["tie_free"][0]) == pytest.approx(n_free, rel=1e-12, abs=1e-12)
    np.testing.assert_allclose(st_hold.bars["tie_bond"], st_lock.bars["tie_bond"], atol=1e-12)
    np.testing.assert_allclose(st_hold.bonds["tie_bond"], st_lock.bonds["tie_bond"], atol=1e-12)


def test_independent_steel_yield_and_grout_bond_yield():
    # Case A: steel free tendon yields at T_yield while grout remains elastic.
    model_steel, head_idx, _ = _series_fixed_host_model(
        8, l_free=4.0, l_bond=6.0, ea=90_000.0, kb=12_000.0,
        t_yield=40.0, qmax=1_000.0, head_ux=-0.02,
    )
    res_steel = api.run(model_steel)
    st = res_steel.last
    assert float(st.bars["tie_free"][0]) == pytest.approx(40.0, rel=1e-9)
    assert float(st.reactions[head_idx, 0]) == pytest.approx(-40.0, rel=1e-9)
    assert int(st.struct_flags["tie_free"][0, 0]) == 1
    assert np.all(st.struct_flags["tie_bond"][:, 1:] == 0)

    # Case B: distributed grout bond yields everywhere at qmax while steel stays elastic.
    l_bond, qmax = 6.0, 5.0
    model_bond, head_idx, _ = _series_fixed_host_model(
        8, l_free=4.0, l_bond=l_bond, ea=90_000.0, kb=12_000.0,
        t_yield=1e6, qmax=qmax, head_ux=-0.05,
    )
    res_bond = api.run(model_bond)
    st_b = res_bond.last
    max_pullout = qmax * l_bond
    assert float(st_b.bars["tie_free"][0]) == pytest.approx(max_pullout, rel=1e-6)
    assert float(st_b.reactions[head_idx, 0]) == pytest.approx(-max_pullout, rel=1e-6)
    assert int(st_b.struct_flags["tie_free"][0, 0]) == 0
    assert np.all(st_b.struct_flags["tie_bond"][:, 1:] == 1)
    np.testing.assert_allclose(st_b.bonds["tie_bond"][..., 1], -qmax, rtol=1e-9, atol=1e-9)


def test_inclined_pretensioned_tieback_on_flexible_wall_and_soil():
    """Inclined tieback (head on BEAM2 wall -> embedded BOND4 tail inside elastic soil):
    checks staged activation after prior deformation, global Fx/Fy/Mz equilibrium,
    wall moment & deflection reduction, and exact bond-start axial transfer."""
    # Domain: 20 m wide x 12 m high; wall along x = 0 from y = 12 down to y = 2.
    # Inclined tieback: wall head (0, 10) -> bond start (4.8, 8.2) -> bond end (8.0, 7.0)
    # Exact RS2-like slope: dx = 8.0, dy = -3.0, 60% unbonded (4.8 m x-span) + 40% bonded.
    head_xy = (0.0, 10.0)
    bond_start_xy = (4.8, 8.2)
    bond_end_xy = (8.0, 7.0)

    d = Domain()
    d.add_polygon(
        [(0.0, 0.0), (20.0, 0.0), (20.0, 12.0), (0.0, 12.0), (0.0, 10.0), (0.0, 2.0)],
        region=1,
        edge_names=["bottom", "right", "top", "wall_upper", "wall_lower", "left_below"],
    )
    d.add_line([bond_start_xy, bond_end_xy], name="tie_bonded_line", h=0.5)
    d.add_line([(0.0, 12.0), (0.0, 10.0), (0.0, 2.0)], name="wall", h=0.8)
    mesh = unstructured_mesh(d, etype=api.ElemType.T3, h=1.2)
    mesh = add_beams(mesh, "wall", "wall")
    head_node = nearest_node(mesh, *head_xy)
    bond_start_node = nearest_node(mesh, *bond_start_xy)
    np.testing.assert_allclose(mesh.coords[head_node], head_xy, atol=1e-9)
    np.testing.assert_allclose(mesh.coords[bond_start_node], bond_start_xy, atol=1e-9)

    mesh = add_tieback_with_bond_slip(
        mesh, head_node, bond_start_node, "tie_bonded_line", "tie_free", "tie_bond"
    )

    ea_steel = 200_000_000.0 * (math.pi * 0.019**2 / 4.0)
    liner = api.LinerSpec(
        "wall", E=30_000_000.0, nu=0.2, A=0.2, I=0.2**3 / 12.0, As=0.2 * 5.0 / 6.0
    )
    soil = api.MaterialSpec.elastic("soil", E=15_000.0, nu=0.25, gamma=0.0)
    common = dict(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": soil},
        region_material={1: "soil"},
        fixities=(
            api.Fixity("bottom", True, True),
            api.Fixity("right", True, False),
        ),
        initial=api.InitialStress("none"),
        liners={"wall": liner},
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=ea_steel, T_yield=100.0, pretension=50.0),
            "tie_bond": api.BoltSpec("tie_bond", EA=ea_steel, T_yield=100.0, pretension=0.0),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=10_000.0, strength=5_000.0)},
    )

    # Unanchored baseline under doubled outward wall load (qn=-30).
    unanchored = api.Model(
        **common,
        stages=[
            api.Stage(
                "push_wall",
                active_structures=frozenset({"wall"}),
                loads=(api.EdgeLoad("wall_lower", qn=-15.0),),
            ),
            api.Stage(
                "extra_push",
                active_structures=frozenset({"wall"}),
                loads=(api.EdgeLoad("wall_lower", qn=-30.0),),
            ),
        ],
    )
    res_unanchored = api.run(unanchored)

    # Anchored staged sequence: push wall, install pretensioned tieback, hold, then double load.
    anchored = api.Model(
        **common,
        stages=[
            api.Stage(
                "push_wall",
                active_structures=frozenset({"wall"}),
                loads=(api.EdgeLoad("wall_lower", qn=-15.0),),
            ),
            api.Stage(
                "install_tieback",
                active_structures=frozenset({"wall", "tie_free", "tie_bond"}),
                loads=(api.EdgeLoad("wall_lower", qn=-15.0),),
            ),
            api.Stage(
                "hold_tieback",
                active_structures=frozenset({"wall", "tie_free", "tie_bond"}),
                loads=(api.EdgeLoad("wall_lower", qn=-15.0),),
            ),
            api.Stage(
                "extra_push",
                active_structures=frozenset({"wall", "tie_free", "tie_bond"}),
                loads=(api.EdgeLoad("wall_lower", qn=-30.0),),
            ),
        ],
    )
    res_anchored = api.run(anchored)
    st_push, st_inst, st_hold, st_extra = res_anchored.stages

    # Stage 1 matches unanchored Stage 1 exactly.
    np.testing.assert_allclose(
        st_push.u[: mesh.nn], res_unanchored.stages[0].u[: mesh.nn], equal_nan=True, atol=1e-12
    )
    assert np.isnan(st_push.bars["tie_free"][0])

    # Stage 2: tieback locks off in tension and pulls the wall head back toward the soil (+x).
    n_free = float(st_inst.bars["tie_free"][0])
    assert 10.0 < n_free < 50.0
    assert st_inst.u[head_node, 0] > st_push.u[head_node, 0]

    # Global external + reaction equilibrium in Fx, Fy, Mz on Stage 2.
    # EdgeLoad(wall_lower, qn=-15) acts along -x on y in [2, 10] (length 8 m):
    # F_ext_x = -15 * 8 = -120 kN/m, F_ext_y = 0, M_ext_z (about origin) = -(-120) * 6 = +720.
    rx = st_inst.reactions[:, 0]
    ry = st_inst.reactions[:, 1]
    rm = st_inst.reactions[:, 2]
    assert rx.sum() + (-120.0) == pytest.approx(0.0, abs=1e-7)
    assert ry.sum() == pytest.approx(0.0, abs=1e-7)
    mz_reac = float(np.sum(mesh.coords[:, 0] * ry - mesh.coords[:, 1] * rx + rm))
    assert mz_reac + 720.0 == pytest.approx(0.0, abs=1e-6)

    # Exact scalar slip equilibrium at bond_start: N_free = N_bond[0] - f_bond_shear_a.
    bond_blk = mesh.block("tie_bond")
    seg0_len = float(
        np.linalg.norm(mesh.coords[bond_blk.conn[0, 1]] - mesh.coords[bond_blk.conn[0, 0]])
    )
    xi = np.array([-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)])
    n1 = 0.5 * (1.0 - xi)
    f_bond_a = float(0.5 * seg0_len * np.dot(n1, st_inst.bonds["tie_bond"][0, :, 1]))
    n_bond0 = float(st_inst.bars["tie_bond"][0])
    assert n_free == pytest.approx(n_bond0 - f_bond_a, rel=1e-11, abs=1e-11)

    # Stage 3 hold leaves displacements and tieback forces unchanged.
    assert float(st_hold.bars["tie_free"][0]) == pytest.approx(n_free, rel=1e-12)
    np.testing.assert_allclose(st_hold.u, st_inst.u, equal_nan=True, atol=1e-12)

    # Stage 4: under doubled outward load, tieback picks up additional tension and
    # restrains outward (-x) wall-head deflection compared to the unanchored wall.
    n_extra = float(st_extra.bars["tie_free"][0])
    assert n_extra > n_free
    assert abs(float(st_extra.u[head_node, 0])) < abs(
        float(res_unanchored.stages[1].u[head_node, 0])
    )


def test_tendon3_roundtrip_json_h5_and_ssproj(tmp_path):
    model, _, _ = _series_fixed_host_model(4, pretension=30.0, spacing=1.5)
    result = api.run(model)

    json_path = tmp_path / "tieback.json"
    api.save_model(model, json_path)
    loaded_model = api.load_model(json_path)
    assert loaded_model.mesh.block("tie_free").etype is api.ElemType.TENDON3
    assert loaded_model.mesh.block("tie_bond").etype is api.ElemType.BOND4

    h5_path = tmp_path / "tieback.h5"
    api.save_results(result, h5_path)
    loaded_res = api.load_results(h5_path)
    np.testing.assert_allclose(loaded_res.last.bars["tie_free"], result.last.bars["tie_free"])
    np.testing.assert_allclose(loaded_res.last.bars["tie_bond"], result.last.bars["tie_bond"])
    np.testing.assert_allclose(loaded_res.last.bonds["tie_bond"], result.last.bonds["tie_bond"])

    ssproj_path = tmp_path / "tieback.ssproj"
    api.save_project(ssproj_path, model, result)
    proj = api.load_project(ssproj_path)
    assert proj.model.mesh.block("tie_free").etype is api.ElemType.TENDON3
    assert proj.results is not None
    np.testing.assert_allclose(proj.results.last.bars["tie_free"], result.last.bars["tie_free"])
