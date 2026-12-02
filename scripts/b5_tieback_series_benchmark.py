"""Independent B5 series tieback characterization (unbonded TENDON3 + embedded BOND4).

Verifies:
1. Elastic pull-out stiffness of an unbonded tendon in series with an embedded bonded
   tail against the closed-form shear-lag-in-series solution over 4, 8, 16, and 32
   bonded segments.
2. Lock-off pretension equilibrium (fixed head + fixed host) with zero leaked point load
   into the host continuum at the bond start.
3. Inclined pretensioned tieback attached to a flexible BEAM2 wall on an elastic soil
   domain (staged activation, global Fx/Fy/Mz balance, and series transfer equilibrium).
4. Independent steel-tendon yield vs grout-bond yield separation.

This benchmark uses independent analytical and equilibrium references; it does not use
RS2 response targets and is NOT an external B5 pass.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

from slipsurface.fe2d import api
from slipsurface.fe2d.mesh import Domain, rectangle, unstructured_mesh
from slipsurface.fe2d.mesh.structures import (
    add_beams,
    add_tieback_with_bond_slip,
    nearest_node,
)


def _series_model(
    nx_bond: int,
    *,
    l_free: float = 4.0,
    l_bond: float = 6.0,
    ea: float = 90_000.0,
    kb: float = 12_000.0,
    t_yield: float = 1e12,
    qmax: float = 1e9,
    pretension: float = 0.0,
    head_ux: float = 0.0,
):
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
    model = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": api.MaterialSpec.elastic("soil", 10_000.0, 0.25)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True),),
        initial=api.InitialStress("none"),
        stages=[
            api.Stage(
                "load",
                active_structures=frozenset({"tie_free", "tie_bond"}),
                displacements=(api.Displacement("head", ux=head_ux, uy=0.0),),
            )
        ],
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=ea, T_yield=t_yield, pretension=pretension),
            "tie_bond": api.BoltSpec("tie_bond", EA=ea, T_yield=t_yield, pretension=0.0),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=kb, strength=qmax)},
    )
    return model, head_idx, bond_start


def _series_pull_level(nx: int) -> dict:
    l_free, l_bond, ea, kb, u0 = 4.0, 6.0, 90_000.0, 12_000.0, 0.002
    model, head_idx, _ = _series_model(
        nx, l_free=l_free, l_bond=l_bond, ea=ea, kb=kb, head_ux=-u0
    )
    res = api.run(model)
    st = res.last
    n_free = float(st.bars["tie_free"][0])
    head_rx = abs(float(st.reactions[head_idx, 0]))
    k_free = ea / l_free
    lam = math.sqrt(kb / ea)
    k_bond = ea * lam * math.tanh(lam * l_bond)
    exact = (k_free * k_bond / (k_free + k_bond)) * u0
    return {
        "nx": nx,
        "head_reaction_kN_per_m": head_rx,
        "free_axial_kN_per_m": n_free,
        "analytical_kN_per_m": exact,
        "relative_error": abs(n_free - exact) / exact,
        "global_fx_residual": abs(float(st.reactions[:, 0].sum())),
    }


def _pretension_lockoff() -> dict:
    nx = 32
    l_free, l_bond, ea, kb, t0 = 4.0, 6.0, 90_000.0, 12_000.0, 50.0
    model, head_idx, bond_start = _series_model(
        nx, l_free=l_free, l_bond=l_bond, ea=ea, kb=kb, pretension=t0
    )
    st = api.run(model).last
    k_free = ea / l_free
    lam = math.sqrt(kb / ea)
    k_bond = ea * lam * math.tanh(lam * l_bond)
    exact = t0 * k_bond / (k_free + k_bond)
    n_free = float(st.bars["tie_free"][0])

    l_seg = l_bond / nx
    xi = np.array([-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)])
    n1 = 0.5 * (1.0 - xi)
    expected_start_rx = -float(0.5 * l_seg * np.dot(n1, st.bonds["tie_bond"][0, :, 1]))
    actual_start_rx = float(st.reactions[bond_start, 0])
    return {
        "free_axial_kN_per_m": n_free,
        "analytical_kN_per_m": exact,
        "relative_error": abs(n_free - exact) / exact,
        "head_force_mismatch": abs(float(st.reactions[head_idx, 0]) + n_free),
        "bond_start_leakage_error": abs(actual_start_rx - expected_start_rx),
        "global_fx_residual": abs(float(st.reactions[:, 0].sum())),
    }


def _inclined_wall_system() -> dict:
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
    mesh = add_tieback_with_bond_slip(
        mesh, head_node, bond_start_node, "tie_bonded_line", "tie_free", "tie_bond"
    )
    ea_steel = 200_000_000.0 * (math.pi * 0.019**2 / 4.0)
    liner = api.LinerSpec(
        "wall", E=30_000_000.0, nu=0.2, A=0.2, I=0.2**3 / 12.0, As=0.2 * 5.0 / 6.0
    )
    model = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": api.MaterialSpec.elastic("soil", E=15_000.0, nu=0.25, gamma=0.0)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True), api.Fixity("right", True, False)),
        initial=api.InitialStress("none"),
        liners={"wall": liner},
        bolts={
            "tie_free": api.BoltSpec("tie_free", EA=ea_steel, T_yield=100.0, pretension=50.0),
            "tie_bond": api.BoltSpec("tie_bond", EA=ea_steel, T_yield=100.0, pretension=0.0),
        },
        bonds={"tie_bond": api.BondSlipSpec("tie_bond", stiffness=10_000.0, strength=5_000.0)},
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
                "extra_push",
                active_structures=frozenset({"wall", "tie_free", "tie_bond"}),
                loads=(api.EdgeLoad("wall_lower", qn=-30.0),),
            ),
        ],
    )
    res = api.run(model)
    st_push, st_inst, st_extra = res.stages
    rx, ry, rm = st_inst.reactions[:, 0], st_inst.reactions[:, 1], st_inst.reactions[:, 2]
    mz_reac = float(np.sum(mesh.coords[:, 0] * ry - mesh.coords[:, 1] * rx + rm))

    bond_blk = mesh.block("tie_bond")
    seg0_len = float(
        np.linalg.norm(mesh.coords[bond_blk.conn[0, 1]] - mesh.coords[bond_blk.conn[0, 0]])
    )
    xi = np.array([-1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0)])
    n1 = 0.5 * (1.0 - xi)
    f_bond_a = float(0.5 * seg0_len * np.dot(n1, st_inst.bonds["tie_bond"][0, :, 1]))
    n_free = float(st_inst.bars["tie_free"][0])
    n_extra = float(st_extra.bars["tie_free"][0])
    n_bond0 = float(st_inst.bars["tie_bond"][0])
    return {
        "free_axial_install_kN_per_m": n_free,
        "free_axial_extra_push_kN_per_m": n_extra,
        "head_ux_before_install_m": float(st_push.u[head_node, 0]),
        "head_ux_after_install_m": float(st_inst.u[head_node, 0]),
        "global_fx_error": abs(float(rx.sum()) - 120.0),
        "global_fy_error": abs(float(ry.sum())),
        "global_mz_error": abs(mz_reac + 720.0),
        "bond_start_series_transfer_error": abs(n_free - (n_bond0 - f_bond_a)),
    }


def _yield_separation() -> dict:
    m_steel, _, _ = _series_model(8, t_yield=40.0, qmax=1_000.0, head_ux=-0.02)
    st_s = api.run(m_steel).last
    m_bond, _, _ = _series_model(8, t_yield=1e6, qmax=5.0, head_ux=-0.05)
    st_b = api.run(m_bond).last
    return {
        "steel_yield_axial": float(st_s.bars["tie_free"][0]),
        "steel_yield_flag": int(st_s.struct_flags["tie_free"][0, 0]),
        "steel_case_bond_yield_count": int(np.count_nonzero(st_s.struct_flags["tie_bond"][:, 1:])),
        "bond_yield_axial": float(st_b.bars["tie_free"][0]),
        "bond_yield_expected": 30.0,
        "bond_case_steel_flag": int(st_b.struct_flags["tie_free"][0, 0]),
    }


def benchmark() -> dict:
    levels = [_series_pull_level(nx) for nx in (4, 8, 16, 32)]
    errors = [row["relative_error"] for row in levels]
    lockoff = _pretension_lockoff()
    wall = _inclined_wall_system()
    yields = _yield_separation()
    checks = {
        "series_pull_fine_within_0_1pct": errors[-1] <= 1e-3,
        "series_pull_errors_monotone": all(b < a for a, b in zip(errors, errors[1:])),
        "series_pull_medium_to_fine_improves": errors[-1] < 0.35 * errors[-2],
        "lockoff_within_0_1pct": lockoff["relative_error"] <= 1e-3,
        "lockoff_zero_bond_start_leakage": lockoff["bond_start_leakage_error"] <= 1e-9,
        "inclined_wall_global_equilibrium": (
            wall["global_fx_error"] <= 1e-7
            and wall["global_fy_error"] <= 1e-7
            and wall["global_mz_error"] <= 1e-6
        ),
        "inclined_wall_series_transfer_exact": wall["bond_start_series_transfer_error"] <= 1e-9,
        "inclined_wall_restrains_head_and_picks_up_load": (
            wall["head_ux_after_install_m"] > wall["head_ux_before_install_m"]
            and wall["free_axial_extra_push_kN_per_m"] > wall["free_axial_install_kN_per_m"]
        ),
        "independent_yield_modes": (
            abs(yields["steel_yield_axial"] - 40.0) <= 1e-7
            and yields["steel_yield_flag"] == 1
            and yields["steel_case_bond_yield_count"] == 0
            and abs(yields["bond_yield_axial"] - yields["bond_yield_expected"]) <= 1e-5
            and yields["bond_case_steel_flag"] == 0
        ),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "series_pull_levels": levels,
        "lockoff_pretension": lockoff,
        "inclined_wall_system": wall,
        "yield_separation": yields,
        "scope": (
            "Unbonded TENDON3 wall-head connector in series with embedded BOND4 bonded tail "
            "verified against analytical series shear-lag, lock-off pretension, global "
            "equilibrium and yield separation; no RS2 response target matching and no full "
            "B5 external pass (authoritative Material 1 E and phi remain open)."
        ),
    }


def markdown(report: dict) -> str:
    lines = [
        "# B5 series tieback connector benchmark (TENDON3 + BOND4)",
        "",
        f"Status: **{'PASS' if report['passed'] else 'FAIL'}**",
        "",
        "## Series elastic pull-out convergence",
        "",
        "| nx | FE free axial | analytical | relative error |",
        "|---:|---:|---:|---:|",
    ]
    for row in report["series_pull_levels"]:
        lines.append(
            f"| {row['nx']} | {row['free_axial_kN_per_m']:.9g} | "
            f"{row['analytical_kN_per_m']:.9g} | {row['relative_error']:.3e} |"
        )
    lock = report["lockoff_pretension"]
    wall = report["inclined_wall_system"]
    lines += [
        "",
        "## Pretension lock-off (nx=32)",
        "",
        f"- Free axial force: {lock['free_axial_kN_per_m']:.9g} kN/m "
        f"(analytical {lock['analytical_kN_per_m']:.9g}, rel err {lock['relative_error']:.3e})",
        f"- Bond-start point-load leakage error: {lock['bond_start_leakage_error']:.3e} kN/m",
        "",
        "## Inclined tieback + flexible wall system",
        "",
        f"- Tieback axial force (install -> extra push): "
        f"{wall['free_axial_install_kN_per_m']:.6g} -> "
        f"{wall['free_axial_extra_push_kN_per_m']:.6g} kN/m",
        f"- Wall-head ux (before -> after install): "
        f"{wall['head_ux_before_install_m']:.6g} -> {wall['head_ux_after_install_m']:.6g} m",
        f"- Global equilibrium error (Fx, Fy, Mz): "
        f"({wall['global_fx_error']:.2e}, {wall['global_fy_error']:.2e}, "
        f"{wall['global_mz_error']:.2e})",
        f"- Bond-start series transfer error: {wall['bond_start_series_transfer_error']:.2e} kN/m",
        "",
        "## Checks",
        "",
    ]
    for name, ok in report["checks"].items():
        lines.append(f"- {name}: {'PASS' if ok else 'FAIL'}")
    lines += ["", "Scope: " + report["scope"], ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--require-pass", action="store_true")
    args = parser.parse_args()
    report = benchmark()
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    text = markdown(report)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(text, encoding="utf-8")
    print(text)
    return 1 if args.require_pass and not report["passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
