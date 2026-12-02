"""Regression tests for verified mesh/CAD/model/IO/API audit fixes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import replace

import numpy as np
import pytest

from slipsurface.fe2d import api
from slipsurface.fe2d.core.enums import ElemType
from slipsurface.fe2d.core.errors import ModelError
from slipsurface.fe2d.io import (
    ResultsFile,
    load_model,
    model_to_dict,
    read_results,
    save_model,
    write_results,
)
from slipsurface.fe2d.io import (
    load_project as io_load_project,
)
from slipsurface.fe2d.io import (
    open_project_results as io_open_project_results,
)
from slipsurface.fe2d.io import (
    save_project as io_save_project,
)
from slipsurface.fe2d.io.vtk_export import write_vtu
from slipsurface.fe2d.mesh import Domain, rectangle, unstructured_mesh
from slipsurface.fe2d.mesh.mixed import validate_conformity
from slipsurface.fe2d.mesh.structures import insert_interface


def _small_solved_model():
    mesh = rectangle(2.0, 1.0, 2, 1, etype=ElemType.Q4)
    model = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh,
        materials={"soil": api.MaterialSpec.elastic("soil", 2e4, 0.3, gamma=18.0)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True),),
        initial=api.InitialStress("none"),
        stages=[api.Stage("load", loads=(api.EdgeLoad("top", qn=10.0),))],
    )
    return model, api.run(model)


# ------------------------------------------------------------------ #9: .ssproj interoperability
def test_api_save_project_readable_by_open_project_results_and_io_load_project(tmp_path):
    model, res = _small_solved_model()
    path = api.save_project(model, tmp_path / "modern.ssproj", res)

    # api.open_project_results and io.open_project_results both read v1 containers
    with api.open_project_results(path) as rf:
        assert rf.stage_names == ("load",)
        np.testing.assert_array_equal(rf.stage(-1).u, res.last.u)
        np.testing.assert_array_equal(rf.initial.u, res.initial.u)

    with io_open_project_results(path) as rf:
        np.testing.assert_array_equal(rf.stage("load").u, res.last.u)

    # io.load_project reads v1 containers written by api.save_project
    loaded = io_load_project(path)
    assert model_to_dict(loaded.model) == model_to_dict(model)
    assert loaded.results is not None
    np.testing.assert_array_equal(loaded.results.last.u, res.last.u)

    # Model-only v1 container raises ModelError cleanly
    model_only = api.save_project(model, tmp_path / "model_only.ssproj")
    with pytest.raises(ModelError, match="no results"):
        api.open_project_results(model_only)

    # Legacy container saved by io.save_project still works via api.open_project_results
    legacy_path = io_save_project(tmp_path / "legacy.ssproj", model, res)
    with api.open_project_results(legacy_path) as rf:
        assert rf.stage(-1).name == "load"
        np.testing.assert_array_equal(rf.stage(-1).u, res.last.u)


# ------------------------------------------------------------------ #10: HDF5 handle leak & errors
def test_results_file_rejects_schema_h5_with_model_error_and_closes_handle(tmp_path):
    model, res = _small_solved_model()
    modern_h5 = api.save_results(res, tmp_path / "modern.h5")

    with pytest.raises(ModelError, match="schema_version"):
        ResultsFile(modern_h5)
    with pytest.raises(ModelError, match="schema_version"):
        read_results(modern_h5, model)
    # Must not leak an open HDF5 handle (Windows refuses to unlink open files)
    modern_h5.unlink()
    assert not modern_h5.exists()

    legacy_h5 = write_results(res, tmp_path / "legacy.h5")
    with pytest.raises(ModelError, match="schema"):
        api.ResultsReader(legacy_h5)
    legacy_h5.unlink()
    assert not legacy_h5.exists()


# ------------------------------------------------------------------ #11: TunnelSection geometry
def test_tunnel_section_rejects_crossed_walls_and_handles_deep_invert():
    shapely = pytest.importorskip("shapely")
    from shapely.geometry import Polygon

    from slipsurface.fe2d.cad.tunnel import TunnelSection

    # Crossed walls (xb < 0) must be rejected in __post_init__
    with pytest.raises(ValueError, match="cross"):
        TunnelSection(
            shape="natm",
            radius=5.0,
            wall_radius=9.0,
            wall_height=8.5,
            invert_depth=1.0,
            parts=1,
        )

    # Exact half-circle invert (wall_height=0, d == xb == radius)
    semi = TunnelSection(
        shape="natm",
        radius=5.0,
        wall_radius=5.0,
        wall_height=0.0,
        invert_depth=5.0,
        parts=1,
        segments=96,
    )
    semi_poly = Polygon(semi.outline())
    assert semi_poly.is_valid and semi_poly.is_simple
    assert float(semi.outline()[:, 1].min()) == pytest.approx(-5.0, abs=1e-2)
    assert semi_poly.area == pytest.approx(np.pi * 25.0, rel=5e-3)

    # Deep invert (d > xb): must sweep CCW below y = -h down to y = -h - d
    deep = TunnelSection(
        shape="natm",
        radius=3.0,
        wall_radius=5.0,
        wall_height=2.0,
        invert_depth=4.0,
        heading_level=0.0,
        invert_level=-3.5,
        parts=3,
        segments=64,
    )
    outline = deep.outline()
    poly = Polygon(outline)
    assert poly.is_valid and poly.is_simple
    assert float(outline[:, 1].min()) == pytest.approx(-6.0, abs=2e-2)
    pieces = deep.parts_at((10.0, 10.0))
    assert list(pieces) == ["heading", "bench", "invert"]
    total_area = sum(Polygon(pts).area for pts in pieces.values())
    assert total_area == pytest.approx(poly.area, rel=1e-4)
    _ = shapely


# ------------------------------------------------------------------ #12: insert_interface corners
@pytest.mark.parametrize("side", ["left", "right"])
def test_insert_interface_acute_corner_classifies_exterior_wedge_correctly(side):
    # Equilateral-like 60-degree acute corner at V = (1, 0):
    # edge 0: (0,0) -> (1,0), edge 1: (1,0) -> (0.5, 0.8660254).
    # Exterior triangle (1,0)-(2,0)-(1.5,0.5) touches ONLY corner V=(1,0) and has
    # centroid (1.5, 0.1667) where d(edge0) == d(edge1) and cross(edge0) > 0!
    h = np.sqrt(3.0) / 2.0
    coords = np.array(
        [
            [0.0, 0.0],  # 0: A0
            [1.0, 0.0],  # 1: V (acute corner)
            [0.5, h],    # 2: B1
            [0.5, -1.0], # 3: exterior below edge 0
            [2.0, 0.0],  # 4: exterior right
            [1.5, 0.5],  # 5: exterior upper-right (forms tie-wedge triangle 1-4-5)
            [1.5, 1.2],  # 6: exterior above-right of edge 1
        ],
        dtype=float,
    )
    # 1 interior triangle (0, 1, 2) on LEFT of both edges;
    # 4 exterior triangles on RIGHT of the corner, connected across radial edges around V=1.
    conn = np.array(
        [
            [0, 1, 2],  # interior (LEFT)
            [0, 3, 1],  # exterior sharing edge 0 (RIGHT)
            [1, 3, 4],  # exterior fan (RIGHT)
            [1, 4, 5],  # exterior tie-wedge triangle! centroid=(1.5, 0.1667) (RIGHT)
            [1, 5, 6],  # exterior fan (RIGHT)
            [1, 6, 2],  # exterior sharing edge 1 (RIGHT)
        ],
        dtype=np.int64,
    )
    mesh = api.Mesh(
        coords,
        (api.ElementBlock(ElemType.T3, conn, np.ones(conn.shape[0], dtype=np.int32), "soil"),),
        node_sets={"all": np.arange(coords.shape[0], dtype=np.int64)},
        edge_sets={"corner": np.array([[0, 1], [1, 2]], dtype=np.int64)},
    )
    out = insert_interface(mesh, "corner", "if_corner", side=side)
    soil = out.block("soil").conn
    # Corner V=1 is duplicated; find which node ID each triangle uses at V.
    v_interior = int(soil[0, 1])
    v_exterior = [int(soil[e, np.flatnonzero(conn[e] == 1)[0]]) for e in range(1, 6)]
    # All 5 exterior triangles must agree on the SAME corner node, distinct from the interior!
    assert len(set(v_exterior)) == 1
    assert v_exterior[0] != v_interior
    if side == "left":
        assert v_interior != 1 and v_exterior[0] == 1
    else:
        assert v_interior == 1 and v_exterior[0] != 1


# ------------------------------------------------------------------ #13 & #14: transfer_model
def test_transfer_model_resets_seepage_when_all_water_sets_disappear():
    pytest.importorskip("shapely")
    from slipsurface.fe2d.cad.geometry import BoundaryRule, Drawing, Entity
    from slipsurface.fe2d.cad.transfer import transfer_model

    d1 = Drawing(
        entities=(
            Entity("Soil", "region", ((0, 0), (10, 0), (10, 5), (0, 5))),
            Entity("Drain", "line", ((5, 1), (5, 4))),
        ),
        rules=(
            BoundaryRule("Soil:1", True, True),
            BoundaryRule("Soil:2", True),
            BoundaryRule("Soil:4", True),
        ),
        h=2.0,
    )
    m1 = d1.build_model()
    seep = api.WaterCondition.seepage({"Drain": 2.0})
    m1 = replace(
        m1,
        initial=replace(m1.initial, water=seep),
        stages=[replace(m1.stages[0], water=seep)],
    )
    m1.validate()

    # Remove Drain entity and remesh: no seepage head/face sets survive
    d2 = d1.without_entity("Drain")
    m2 = d2.build_model()
    transferred, report = transfer_model(m1, m2)
    assert transferred.initial.water.mode == "none"
    assert transferred.stages[0].water.mode == "none"
    assert any("reset to 'none'" in msg for msg in report)
    transferred.validate()


def test_transfer_model_does_not_duplicate_or_reapply_stale_cad_point_fixities():
    pytest.importorskip("shapely")
    from slipsurface.fe2d.cad.geometry import BoundaryRule, Drawing, Entity
    from slipsurface.fe2d.cad.transfer import transfer_model

    base = Drawing(
        entities=(Entity("Soil", "region", ((0, 0), (8, 0), (8, 4), (0, 4))),),
        rules=(BoundaryRule("Soil:1", True, True),),
        h=2.0,
        point_fixities=(
            {"x": 0.0, "y": 4.0, "ux": True, "uy": True},
            {"x": 8.0, "y": 4.0, "ux": False, "uy": True},
        ),
    )
    m1 = base.build_model()

    # 1) Unchanged remesh must not duplicate CAD_Point_Fixity_*
    m2, _ = transfer_model(m1, base.build_model())
    pt_fixes = [f for f in m2.fixities if f.node_set.startswith("CAD_Point_Fixity_")]
    assert len(pt_fixes) == 2

    # 2) Editing point fixity #1 (unchecking uy) must take effect
    edited = replace(
        base,
        point_fixities=(
            {"x": 0.0, "y": 4.0, "ux": True, "uy": False},
            {"x": 8.0, "y": 4.0, "ux": False, "uy": True},
        ),
    )
    m3, _ = transfer_model(m1, edited.build_model())
    f1 = [f for f in m3.fixities if f.node_set == "CAD_Point_Fixity_1"]
    assert f1 == [api.Fixity("CAD_Point_Fixity_1", True, False)]

    # 3) Deleting point fixity #1 must not leak #1's ux=True onto surviving #2
    deleted = replace(
        base,
        point_fixities=({"x": 8.0, "y": 4.0, "ux": False, "uy": True},),
    )
    m4, _ = transfer_model(m1, deleted.build_model())
    pt_fixes4 = [f for f in m4.fixities if f.node_set.startswith("CAD_Point_Fixity_")]
    assert pt_fixes4 == [api.Fixity("CAD_Point_Fixity_1", False, True)]


# ------------------------------------------------------------------ #19: PSLG point_ids remap
def test_domain_build_remaps_named_point_ids_after_split_pass_snapping():
    # Use an explicit tol=0.1 so two vertices 0.15 apart (1.5 * tol) are NOT merged in the
    # initial _snap, while a proper crossing at (5.0, 5.0) falls within tol of BOTH (4.925, 5.0)
    # and (5.075, 5.0), causing _split_pass's _snap to merge them and shift vertex indices.
    d = Domain(tol=0.1)
    d.add_polygon([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)], region=1)
    # Two segments crossing at (5.0, 5.0)
    d.add_line([(2.0, 5.0), (8.0, 5.0)])
    d.add_line([(5.0, 2.0), (5.0, 8.0)])
    # Two extra points 1.5*tol apart straddling the crossing (not snapped initially)
    d.add_point(4.925, 5.0)
    d.add_point(5.075, 5.0)
    # Named point added AFTER them (highest initial vertex index)
    d.add_point(2.5, 2.5, name="probe")

    pslg = d.build()
    vid = pslg.point_names["probe"]
    assert 0 <= vid < pslg.verts.shape[0]
    np.testing.assert_allclose(pslg.verts[vid], [2.5, 2.5], atol=1e-12)

    mesh = unstructured_mesh(d, h=2.0)
    nid = int(mesh.nodes("probe")[0])
    np.testing.assert_allclose(mesh.coords[nid], [2.5, 2.5], atol=1e-12)


# ------------------------------------------------------------------ #20: Empty edge sets
def test_empty_edge_set_preserves_2d_shape_across_mesh_and_json_roundtrip(tmp_path):
    mesh = rectangle(2.0, 1.0, 2, 1, etype=ElemType.T6)
    mesh_with_empty = api.Mesh(
        mesh.coords,
        mesh.blocks,
        mesh.node_sets,
        {**mesh.edge_sets, "outside": np.empty((0, 3), dtype=np.int64), "empty_list": []},
    )
    assert mesh_with_empty.edges("outside").shape == (0, 3)
    assert mesh_with_empty.edges("empty_list").shape == (0, 3)
    validate_conformity(mesh_with_empty)

    model = api.Model(
        analysis=api.Analysis.PLANE_STRAIN,
        mesh=mesh_with_empty,
        materials={"soil": api.MaterialSpec.elastic("soil", 2e4, 0.3)},
        region_material={1: "soil"},
        fixities=(api.Fixity("bottom", True, True),),
        initial=api.InitialStress("none"),
    )
    p = save_model(model, tmp_path / "empty_edge.json")
    loaded = load_model(p)
    assert loaded.mesh.edges("outside").shape == (0, 3)
    assert loaded.mesh.edges("empty_list").shape == (0, 3)
    assert model_to_dict(loaded) == model_to_dict(model)
    validate_conformity(loaded.mesh)

    # Inserting an interface on another edge set must not crash on the empty edge set
    with_if = insert_interface(loaded.mesh, "top", "top_if")
    assert with_if.edges("outside").shape == (0, 3)


# ------------------------------------------------------------------ #33: Shotcrete self-weight
def test_at_shotcrete_capacity_preserves_linear_self_weight():
    from slipsurface.fe2d.cad.lining import LiningSystem

    lining = LiningSystem(
        thickness=0.25,
        E_shotcrete=1.5e7,
        unit_weight=24.0,
        mesh="Q257",
        mesh_layers=2,
        rib="HEB 140",
        initial_capacity_percent=30.0,
    )
    full = api.LinerSpec("lining", **lining.liner_properties())
    early = full.at_shotcrete_capacity(30.0)
    later = full.at_shotcrete_capacity(100.0)
    # Mechanical stiffness still scales shotcrete only
    assert early.E * early.A == pytest.approx(lining.stiffness_at_capacity(30.0)[0])
    assert early.E * early.I == pytest.approx(lining.stiffness_at_capacity(30.0)[1])
    # Linear self-weight (unit_weight * A) remains constant across curing stages
    assert early.unit_weight * early.A == pytest.approx(full.unit_weight * full.A)
    assert later.unit_weight * later.A == pytest.approx(full.unit_weight * full.A)


# ------------------------------------------------------------------ #34: VTU & InterfaceSpec
def test_write_vtu_handles_bool_cell_data_empty_cells_and_unicode_names(tmp_path):
    mesh = rectangle(2.0, 1.0, 2, 1, etype=ElemType.Q4)
    ncell = mesh.blocks[0].ne
    p = write_vtu(
        tmp_path / "unicode_bool.vtu",
        mesh,
        point_data={"σ_xx": np.zeros(mesh.nn)},
        cell_data={
            "yielding": np.array([True, False], dtype=bool),
            "flag16": np.arange(ncell, dtype=np.int16),
        },
    )
    root = ET.parse(p).getroot()
    names = {d.get("Name") for d in root.iter("DataArray")}
    assert {"σ_xx", "yielding", "flag16"} <= names

    # Empty VTU cell set (e.g. interface-only mesh or all continuum elements deactivated)
    empty_mesh = api.Mesh(
        mesh.coords,
        (api.ElementBlock(ElemType.IFACE4, np.array([[0, 1, 0, 1]]), np.array([0]), "if"),),
        mesh.node_sets,
        mesh.edge_sets,
    )
    p_empty = write_vtu(
        tmp_path / "empty.vtu",
        empty_mesh,
        point_data={"u": np.zeros((empty_mesh.nn, 2))},
        cell_data={"plastic": np.empty(0, dtype=np.float64)},
    )
    piece = ET.parse(p_empty).getroot().find("UnstructuredGrid/Piece")
    assert int(piece.get("NumberOfCells")) == 0

    # api.export_vtu when all continuum blocks are excavated / empty
    model, res = _small_solved_model()
    all_off = replace(
        res.last,
        active={k: np.zeros_like(v) for k, v in res.last.active.items()},
    )
    res_empty = replace(res, stages=[all_off])
    p_api = api.export_vtu(res_empty, tmp_path / "all_excavated.vtu")
    assert int(ET.parse(p_api).getroot().find("UnstructuredGrid/Piece").get("NumberOfCells")) == 0


def test_interface_from_soil_validates_mcc_and_virtual_thickness():
    mcc = api.MaterialSpec.mcc("clay", nu=0.3, M=1.0, lam=0.1, kappa=0.02, e0=0.8)
    with pytest.raises(ModelError, match="no constant E/nu"):
        api.InterfaceSpec.from_soil("if_mcc", mcc)

    soil = api.MaterialSpec.elastic("sand", E=3e4, nu=0.3)
    for bad_tv in (0.0, -0.1, float("nan"), float("inf")):
        with pytest.raises(ModelError, match="virtual thickness"):
            api.InterfaceSpec.from_soil("if_tv", soil, t_v=bad_tv)
