"""Top-level model container (L1)."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..core.enums import Analysis, Drainage, ElemType
from ..core.errors import ModelError
from .boundary import Displacement, EdgeLoad, Fixity, PointLoad
from .materials import BoltSpec, BondSlipSpec, InterfaceSpec, LinerSpec, MaterialSpec
from .mesh import Mesh
from .stages import InitialStress, SolverSettings, Stage


@dataclass
class Model:
    analysis: Analysis
    mesh: Mesh
    materials: dict[str, MaterialSpec]
    region_material: dict[int, str]
    fixities: tuple[Fixity, ...] = ()
    displacements: tuple[Displacement, ...] = ()
    initial: InitialStress = field(default_factory=InitialStress)
    stages: list[Stage] = field(default_factory=list)
    liners: dict[str, LinerSpec] = field(default_factory=dict)
    bolts: dict[str, BoltSpec] = field(default_factory=dict)
    settings: SolverSettings = field(default_factory=SolverSettings)
    interfaces: dict[str, InterfaceSpec] = field(default_factory=dict)
    # Optional CAD authoring snapshot. The solver uses mesh, never this drawing.
    geometry: dict | None = None
    bonds: dict[str, BondSlipSpec] = field(default_factory=dict)

    def structure_tags(self) -> dict[str, str]:
        """Structural block tag -> kind ("beam" | "bar" | "interface" | "bond" | "tendon")."""
        kinds = {ElemType.BEAM2: "beam", ElemType.BAR2: "bar", ElemType.IFACE4: "interface",
                 ElemType.IFACE6: "interface", ElemType.BOND4: "bond",
                 ElemType.TENDON3: "tendon"}  # fmt: skip
        return {b.tag: kinds[b.etype] for b in self.mesh.blocks if b.etype in kinds}

    def check_stage_names(self) -> None:
        """Reject blank or duplicate stage names before they reach a solve.

        Post-processing audits deliberately tolerate duplicate names because they
        identify stages by index; a solver cannot, because ``SolveResult.stage(name)``
        resolves by name and would silently pick the first match.
        """
        names = [stage.name.strip() for stage in self.stages]
        if any(not name for name in names) or len(set(names)) != len(names):
            raise ModelError("Stage names must be non-empty and unique.")

    def validate(self) -> None:
        """Raise :class:`ModelError` on any dangling reference."""
        for name, mat in self.materials.items():
            if name != mat.name:
                raise ModelError(f"materials key '{name}' != MaterialSpec.name '{mat.name}'")
        missing = sorted(r for r in self.mesh.regions() if r not in self.region_material)
        if missing:
            raise ModelError(f"regions without material: {missing}")
        for r, m in self.region_material.items():
            if m not in self.materials:
                raise ModelError(f"region {r} -> unknown material '{m}'")
        for fix in self.fixities:
            if fix.node_set not in self.mesh.node_sets:
                raise ModelError(f"boundary condition refers to unknown node set '{fix.node_set}'")
        for disp in self.displacements:
            if disp.node_set not in self.mesh.node_sets:
                raise ModelError(f"boundary condition refers to unknown node set '{disp.node_set}'")
        for st in self.stages:
            for ld in st.loads:
                if isinstance(ld, EdgeLoad) and ld.edge_set not in self.mesh.edge_sets:
                    raise ModelError(f"stage '{st.name}': unknown edge set '{ld.edge_set}'")
                if isinstance(ld, PointLoad) and not 0 <= ld.node < self.mesh.nn:
                    raise ModelError(f"stage '{st.name}': point load node {ld.node} out of range")
                values = (ld.qn, ld.qt) if isinstance(ld, EdgeLoad) else (ld.fx, ld.fy)
                if not np.isfinite(values).all():
                    raise ModelError(f"stage '{st.name}': load values must be finite")
            for dp in st.displacements:
                if dp.node_set not in self.mesh.node_sets:
                    raise ModelError(f"stage '{st.name}': unknown node set '{dp.node_set}'")
            for r, m in st.material_override.items():
                if r not in self.mesh.regions():
                    raise ModelError(f"stage '{st.name}': override for unknown region {r}")
                if m not in self.materials:
                    raise ModelError(f"stage '{st.name}': override region {r} -> unknown '{m}'")
        props = {
            "beam": set(self.liners),
            "bar": set(self.bolts),
            "interface": set(self.interfaces),
            "bond": set(self.bonds) & set(self.bolts),
            "tendon": set(self.bolts),
        }
        tags = self.structure_tags()
        for tag, kind in tags.items():
            if tag not in props[kind]:
                if kind == "bond":
                    raise ModelError(
                        f"bond block '{tag}' needs matching BoltSpec and BondSlipSpec"
                    )
                raise ModelError(f"{kind} block '{tag}' has no property set of that name")
        if tags and self.analysis is Analysis.AXISYMMETRIC and "beam" in tags.values():
            raise ModelError("beam (liner) elements are not available in axisymmetry yet")
        if tags and self.analysis is not Analysis.PLANE_STRAIN and "tendon" in tags.values():
            raise ModelError("unbonded tendon connectors currently support plane strain only")
        bond_slip_owner: dict[int, str] = {}
        for blk in self.mesh.blocks:
            if blk.etype is ElemType.BOND4:
                for node in np.unique(blk.conn[:, 2:]).tolist():
                    bond_slip_owner[int(node)] = blk.tag
        tendon_bonds: dict[str, set[str]] = {}
        for blk in self.mesh.blocks:
            if blk.etype is ElemType.TENDON3:
                owners: set[str] = set()
                for slip_node in blk.conn[:, 2].tolist():
                    owner = bond_slip_owner.get(int(slip_node))
                    if owner is None:
                        raise ModelError(
                            f"tendon block '{blk.tag}' references slip node {int(slip_node)} "
                            "not owned by any BOND4 block"
                        )
                    owners.add(owner)
                tendon_bonds[blk.tag] = owners
                for owner in sorted(owners):
                    if self.bolts[owner].pretension != 0.0:
                        raise ModelError(
                            f"bonded block '{owner}' coupled to unbonded tendon '{blk.tag}' "
                            "must have pretension=0; apply pretension on the unbonded tendon"
                        )
        contacts = {tag for tag, spec in self.interfaces.items()
                    if spec.law == "unilateral_normal"}
        if contacts:
            if self.analysis is not Analysis.PLANE_STRAIN:
                raise ModelError("Unilateral normal contact supports plane strain only")
            if self.initial.mode != "none":
                raise ModelError("Unilateral contact currently requires initial mode='none'")
            if self.initial.water.mode != "none" or any(
                stage.water.mode != "none" for stage in self.stages
            ) or any(mat.drainage is not Drainage.DRAINED for mat in self.materials.values()):
                raise ModelError("Unilateral normal contact currently requires dry drained models")
            if self.settings.method != "NR":
                raise ModelError("Unilateral normal contact currently requires method='NR'")
            if any(stage.seismic_kh or stage.seismic_kv for stage in self.stages):
                raise ModelError("Unilateral normal contact seismic loading is not supported yet")
        all_regions = self.mesh.regions()
        for st in self.stages:
            unknown = set(st.active_structures) - set(tags)
            if unknown:
                raise ModelError(f"stage '{st.name}': unknown structures {sorted(unknown)}")
            for t_tag, owners in tendon_bonds.items():
                if t_tag in st.active_structures and not owners <= set(st.active_structures):
                    missing_bonds = sorted(owners - set(st.active_structures))
                    raise ModelError(
                        f"stage '{st.name}': unbonded tendon '{t_tag}' requires coupled "
                        f"BOND4 block(s) {missing_bonds} to be active"
                    )
            if st.active_regions is not None and not set(st.active_regions) <= all_regions:
                raise ModelError(f"stage '{st.name}': unknown regions in active_regions")
            if st.water.mode == "seepage":
                w = st.water
                for h in w.head_bcs:
                    if h.node_set not in self.mesh.node_sets:
                        raise ModelError(f"stage '{st.name}': unknown head node set '{h.node_set}'")
                names = list(w.seepage_faces)
                for nm in names:
                    if nm not in self.mesh.node_sets and nm not in self.mesh.edge_sets:
                        raise ModelError(f"stage '{st.name}': unknown seepage set '{nm}'")
                for fb in w.flux_bcs:
                    if fb.edge_set not in self.mesh.edge_sets:
                        raise ModelError(f"stage '{st.name}': unknown edge set '{fb.edge_set}'")
        if self.initial.active_structures is not None:
            unknown = set(self.initial.active_structures) - set(tags)
            if unknown:
                raise ModelError(f"initial stage: unknown structures {sorted(unknown)}")
            for t_tag, owners in tendon_bonds.items():
                if t_tag in self.initial.active_structures and not (
                    owners <= set(self.initial.active_structures)
                ):
                    missing_bonds = sorted(owners - set(self.initial.active_structures))
                    raise ModelError(
                        f"initial stage: unbonded tendon '{t_tag}' requires coupled "
                        f"BOND4 block(s) {missing_bonds} to be active"
                    )
        if (self.initial.active_regions is not None
                and not self.initial.active_regions <= all_regions):
            raise ModelError("initial stage: unknown active regions")
        w = self.initial.water
        if w.mode == "seepage":
            for h in w.head_bcs:
                if h.node_set not in self.mesh.node_sets:
                    raise ModelError(f"initial stage: unknown head node set '{h.node_set}'")
            for f in w.flux_bcs:
                if f.edge_set not in self.mesh.edge_sets:
                    raise ModelError(f"initial stage: unknown flux edge set '{f.edge_set}'")
            for name in w.seepage_faces:
                if name not in self.mesh.node_sets and name not in self.mesh.edge_sets:
                    raise ModelError(f"initial stage: unknown seepage face '{name}'")
        if self.initial.mode not in ("gravity", "k0_field", "field", "none"):
            raise ModelError(f"unknown initial stress mode '{self.initial.mode}'")
        if self.initial.mode == "field" and self.initial.field is None:
            raise ModelError("initial stress mode 'field' needs InitialStress.field")
        if self.initial.field is not None:
            if len(self.initial.field) != 4 or not np.isfinite(self.initial.field).all():
                raise ModelError("initial stress field needs four finite components")
        for value in (self.initial.k0, self.initial.surface_y):
            if value is not None and not np.isfinite(value):
                raise ModelError("initial stress parameters must be finite")
        for bc in (*self.displacements, *(d for s in self.stages for d in s.displacements)):
            if any(v is not None and not np.isfinite(v) for v in (bc.ux, bc.uy)):
                raise ModelError("prescribed displacements must be finite")
        if self.settings.method not in ("NR", "mNR", "hybrid", "initial"):
            raise ModelError(f"unknown nonlinear method '{self.settings.method}'")
