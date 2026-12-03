"""Qt-independent, transactional model editing shared by the CAD and desktop layers.

This module sits above the solver API and below the GUI: it owns staged material,
structure and geometry-synchronisation operations so that ``cad`` no longer needs
to import ``gui``. It intentionally imports no Qt symbols.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import numpy as np

from . import api
from .cad.transfer import forget_mesh_edit, record_mesh_edit
from .fem.materials import build
from .mesh.structures import add_bar, add_bars_along, add_beams


def validate_edit(model):
    model.validate()
    model.check_stage_names()
    for spec in model.materials.values():
        build(spec)
    if model.geometry and model.geometry.get("supports"):
        # Keep CAD-linked definitions in step with advanced mesh property edits/deletions.
        assignments = []
        for assignment in model.geometry["supports"]:
            tag = f"cad_{assignment['entity']}"
            spec = model.liners.get(tag) or model.bolts.get(tag)
            if spec is not None:
                # Pile rows keep D/spacing/interface keys the beam spec does not carry.
                properties = {
                    key: getattr(spec, key, value)
                    for key, value in assignment["properties"].items()
                }
                if isinstance(spec, api.BoltSpec) and "diameter_mm" in properties:
                    from .cad.supports import bolt_section

                    ea, fy = bolt_section(
                        properties["diameter_mm"], properties.get("grade_code", 0)
                    )
                    if not (
                        np.isclose(spec.EA, ea, rtol=1e-9, atol=1e-9)
                        and np.isclose(spec.T_yield, fy, rtol=1e-9, atol=1e-9)
                    ):
                        properties.pop("diameter_mm", None)
                        properties.pop("grade_code", None)
                assignments.append({**assignment, "properties": properties})
        model = replace(model, geometry={**model.geometry, "supports": assignments})
    if model.geometry and (model.geometry.get("material_library")
                           or model.geometry.get("material_assignments")):
        from .cad.material_assignment import serialize_materials

        regions = {e["name"]: e["region"] for e in model.geometry.get("entities", [])
                   if e["kind"] == "region"}
        names = ["Initial", *[s.name for s in model.stages]]
        assignments = [{**a, "material": stage_region_material(
            model, names.index(a["stage"]), regions[a["region"]])}
            for a in model.geometry.get("material_assignments", [])
            if a["stage"] in names and a["region"] in regions]
        model = replace(model, geometry={**model.geometry,
                        "material_library": list(serialize_materials(model.materials)),
                        "material_assignments": assignments})
    return model


def put_material(model, spec, old_name=None):
    """Rename references together; fail before touching the input model."""
    build(spec)
    if spec.name != old_name and spec.name in model.materials:
        raise ValueError("This material name is already in use.")
    mats = dict(model.materials)
    if old_name is not None:
        del mats[old_name]
    mats[spec.name] = spec

    def rename(n):
        return spec.name if n == old_name else n

    return validate_edit(
        replace(
            model,
            materials=mats,
            region_material={r: rename(n) for r, n in model.region_material.items()},
            stages=[
                replace(s, material_override={r: rename(n) for r, n in s.material_override.items()})
                for s in model.stages
            ],
        )
    )


def blast_disturbance_regions(geometry):
    """Region ids marked as blast-disturbed in the CAD construction sequence."""
    if not geometry:
        return []
    by_name = {e["name"]: e for e in geometry.get("entities", [])}
    names = []
    for step in geometry.get("sequence", []):
        names.extend(step.get("disturb") or ())
    extra = (geometry.get("disturbance") or {}).get("regions") or []
    names.extend(extra)
    seen, regions = set(), []
    for name in names:
        entity = by_name.get(name)
        if entity is None or entity.get("kind") != "region":
            continue
        region = entity["region"]
        if region not in seen:
            seen.add(region)
            regions.append(region)
    return regions


def apply_blast_disturbance(model, spec, parent=None):
    """Add disturbed ``spec`` and assign it to halo regions from the first blast onward.

    ``parent`` (if given) is the intact rock assigned to those regions before the blast;
    later stages keep the disturbed override. Stages without a CAD sequence are unchanged.
    """
    model = put_material(model, spec)
    regions = blast_disturbance_regions(model.geometry)
    if not regions or not model.geometry:
        return model
    sequence = model.geometry.get("sequence") or []
    offset = 1 if model.stages and sequence else 0
    stages = list(model.stages)
    active = {}
    for i, step in enumerate(sequence):
        si = offset + i
        if si >= len(stages):
            break
        if step.get("disturb"):
            active.update({r: spec.name for r in regions})
        if active:
            stages[si] = replace(
                stages[si],
                material_override={**stages[si].material_override, **active},
            )
    geometry = {
        **model.geometry,
        "disturbed_material": spec.name,
        "disturbance": {
            **(model.geometry.get("disturbance") or {}),
            "material": spec.name,
            "parent": None if parent is None else parent,
        },
    }
    return validate_edit(replace(model, stages=stages, geometry=geometry))


def remove_material(model, name):
    used = set(model.region_material.values())
    used.update(n for s in model.stages for n in s.material_override.values())
    if name in used:
        raise ValueError("Material is used by a region or stage; change those assignments first.")
    return validate_edit(
        replace(model, materials={k: v for k, v in model.materials.items() if k != name})
    )


def put_structure(model, spec, *, edge_set=None, nodes=None):
    if spec.name in model.structure_tags() or any(b.tag == spec.name for b in model.mesh.blocks):
        raise ValueError("This structure/block name is already in use.")
    if not spec.name.strip() or "," in spec.name or spec.name == "auto":
        raise ValueError(
            "Structure name cannot be empty, contain a comma, or be the reserved name auto."
        )
    if isinstance(spec, api.LinerSpec):
        if model.analysis is not api.Analysis.PLANE_STRAIN:
            raise ValueError("A liner/beam can only be used in plane strain.")
        mesh = add_beams(model.mesh, edge_set, spec.name)
        result = replace(model, mesh=mesh, liners={**model.liners, spec.name: spec})
        edit = {"kind": "liner", "tag": spec.name, "edge_set": edge_set}
    else:
        if nodes is None:
            mesh = add_bars_along(model.mesh, edge_set, spec.name)
            edit = {"kind": "bolt", "tag": spec.name, "edge_set": edge_set}
        else:
            a, b = map(int, nodes)
            if not (0 <= a < model.mesh.nn and 0 <= b < model.mesh.nn):
                raise ValueError("Bolt end node is outside the mesh.")
            if np.linalg.norm(model.mesh.coords[a] - model.mesh.coords[b]) <= 1e-12:
                raise ValueError("Bolt ends must be at different locations.")
            mesh = add_bar(model.mesh, a, b, spec.name)
            points = [model.mesh.coords[n].tolist() for n in (a, b)]
            edit = {"kind": "bolt", "tag": spec.name, "points": points}
        result = replace(model, mesh=mesh, bolts={**model.bolts, spec.name: spec})
    block = mesh.block(spec.name)
    if not block.ne:
        raise ValueError("The selected edge set is empty.")
    if np.any(
        np.linalg.norm(mesh.coords[block.conn[:, 1]] - mesh.coords[block.conn[:, 0]], axis=1)
        <= 1e-12
    ):
        raise ValueError("Structure contains a zero-length element.")
    return validate_edit(record_mesh_edit(result, edit))


def remove_structure(model, tag):
    if model.structure_tags()[tag] == "interface":
        raise ValueError(
            "Deleting an interface requires welding nodes; this form does not support it."
        )
    node_sets = {
        k: v for k, v in model.mesh.node_sets.items()
        if not k.startswith(f"{tag}:slip")
    }
    mesh = api.Mesh(
        model.mesh.coords,
        tuple(b for b in model.mesh.blocks if b.tag != tag),
        node_sets,
        model.mesh.edge_sets,
    )
    init = model.initial
    if init.active_structures is not None:
        init = replace(init, active_structures=init.active_structures - {tag})
    return validate_edit(
        replace(
            forget_mesh_edit(model, tag),
            mesh=mesh,
            initial=init,
            liners={k: v for k, v in model.liners.items() if k != tag},
            bolts={k: v for k, v in model.bolts.items() if k != tag},
            bonds={k: v for k, v in model.bonds.items() if k != tag},
            stages=[
                replace(s, active_structures=s.active_structures - {tag}) for s in model.stages
            ],
        )
    )


def regions_text(regions):
    if regions is None:
        return ""
    return ",".join(map(str, sorted(regions))) if regions else "-"


def parse_regions(text):
    text = text.strip()
    if not text:
        return None
    if text == "-":
        return frozenset()
    return frozenset(int(n.strip()) for n in text.split(","))


def parse_tags(text):
    return frozenset(n.strip() for n in text.split(",") if n.strip())


def region_names(model) -> dict[int, str]:
    """Map region id -> CAD entity name when CAD geometry metadata is present."""
    out: dict[int, str] = {}
    if model is not None and model.geometry:
        for ent in model.geometry.get("entities", ()):
            if ent.get("kind") == "region":
                r = int(ent.get("region", 1))
                name = str(ent.get("name", "")).strip()
                if name:
                    out[r] = name
    return out


def region_label(model, region: int) -> str:
    names = region_names(model)
    name = names.get(int(region))
    return f"Region {region} ({name})" if name else f"Region {region}"


def structure_label(model, tag: str) -> str:
    kind_map = {
        "beam": "Beam", "bar": "Anchor/nail",
        "bond": "Embedded tieback", "tendon": "Unbonded tieback", "interface": "Interface",
    }
    kind = (model.structure_tags().get(tag) if model is not None else None) or ""
    if model is not None and model.geometry:
        for sup in model.geometry.get("supports", ()):
            ent = sup.get("entity", "")
            if f"cad_{ent}" == tag:
                sk = {"pile": "Pile", "liner": "Lining", "bolt": "Anchor/nail"}.get(
                    sup.get("kind"), kind_map.get(kind, "Support")
                )
                return f"{ent} ({sk})"
    clean = tag[4:] if tag.startswith("cad_") else tag
    suffix = kind_map.get(kind)
    return f"{clean} ({suffix})" if suffix else clean


def stage_active_regions(model, stage_index: int) -> frozenset[int]:
    all_regions = frozenset(model.mesh.regions())
    if stage_index <= 0 or not model.stages:
        active = model.initial.active_regions
    else:
        idx = min(stage_index - 1, len(model.stages) - 1)
        active = model.stages[idx].active_regions
    return all_regions if active is None else frozenset(active)


def stage_active_structures(model, stage_index: int) -> frozenset[str]:
    tags = model.structure_tags()
    if stage_index <= 0 or not model.stages:
        if model.initial.active_structures is None:
            return frozenset(t for t, k in tags.items() if k == "interface")
        return frozenset(model.initial.active_structures)
    idx = min(stage_index - 1, len(model.stages) - 1)
    return frozenset(model.stages[idx].active_structures)


def stage_region_material(model, stage_index: int, region: int) -> str | None:
    """Return active material name for ``region`` at ``stage_index``, or ``None`` if excavated."""
    if region not in stage_active_regions(model, stage_index):
        return None
    if stage_index <= 0 or not model.stages:
        return model.region_material[region]
    idx = min(stage_index - 1, len(model.stages) - 1)
    return model.stages[idx].material_override.get(region, model.region_material[region])


def set_region_stage_state(
    model, stage_index: int, region: int, material: str | None, *, propagate: bool = True
):
    """RS2-style region assignment: ``material=None`` excavates; a name activates/assigns."""
    all_regions = frozenset(model.mesh.regions())
    if region not in all_regions:
        raise ValueError(f"Unknown region: {region}")
    mat_name = model.region_material[region] if material == "__active__" else material
    if mat_name is not None and mat_name not in model.materials:
        raise ValueError(f"Unknown material: {mat_name}")

    initial = model.initial
    region_material = dict(model.region_material)
    stages = list(model.stages)

    if stage_index <= 0:
        cur = set(stage_active_regions(model, 0))
        if mat_name is None:
            cur.discard(region)
        else:
            cur.add(region)
            region_material[region] = mat_name
            if not propagate:
                # Initial uses the base assignment. Preserve the total material
                # definition of every later stage when only Initial is edited.
                stages = [
                    replace(
                        s,
                        material_override={
                            **s.material_override,
                            region: s.material_override.get(region, model.region_material[region]),
                        },
                    )
                    for s in stages
                ]
        active_val = None if cur == all_regions else frozenset(cur)
        initial = replace(initial, active_regions=active_val)
        target_indices: Iterable[int] = range(1, len(stages) + 1) if propagate else ()
    else:
        start = min(max(1, stage_index), len(stages))
        target_indices = range(start, len(stages) + 1) if propagate else (start,)

    for idx in target_indices:
        st = stages[idx - 1]
        cur = set(all_regions if st.active_regions is None else st.active_regions)
        overrides = dict(st.material_override)
        if mat_name is None:
            cur.discard(region)
        else:
            cur.add(region)
            if mat_name == region_material[region]:
                overrides.pop(region, None)
            else:
                overrides[region] = mat_name
        active_val = None if cur == all_regions else frozenset(cur)
        stages[idx - 1] = replace(st, active_regions=active_val, material_override=overrides)

    return validate_edit(
        replace(model, initial=initial, region_material=region_material, stages=stages)
    )


def sync_stage_geometry(original_stages, model):
    """Update CAD drawing stage provenance after renames, deletions, or reordering."""
    from .cad.geometry import Drawing

    geometry = model.geometry
    if not geometry:
        return model
    drawing = Drawing.from_dict(geometry)
    old_names = [s.name for s in original_stages]
    new_names = [s.name for s in model.stages]
    surviving = set(old_names) & set(new_names)
    renames = {name: name for name in surviving}
    used_targets = set(surviving)
    removed = set()
    for i, old_name in enumerate(old_names):
        if old_name in surviving:
            continue
        if i < len(new_names) and new_names[i] not in used_targets:
            renames[old_name] = new_names[i]
            used_targets.add(new_names[i])
        else:
            removed.add(old_name)
    loading_name = renames.get(drawing.loading_name, drawing.loading_name)
    seen_seq = {loading_name}
    sequence = []
    for step in drawing.sequence:
        if step.name in removed:
            continue
        mapped = renames.get(step.name, step.name)
        if mapped in seen_seq:
            continue
        seen_seq.add(mapped)
        sequence.append(replace(step, name=mapped))
    drawing = replace(
        drawing,
        loading_name=loading_name,
        material_assignments=tuple(
            {**a, "stage": renames.get(a["stage"], a["stage"])}
            for a in drawing.material_assignments
            if a["stage"] not in removed
        ),
        sequence=tuple(sequence),
    )
    # Preserve remesh metadata (mesh_edits etc.) outside the Drawing schema.
    return replace(model, geometry={**geometry, **drawing.to_dict()})


def set_project_stages(model, names):
    """Rename/resize the schedule without losing retained stage definitions."""
    names = [n.strip() for n in names]
    if not names or any(not n for n in names) or len(set(names)) != len(names):
        raise ValueError("Stage names must be non-empty and unique; keep at least one stage.")
    stages = [replace(s, name=n) for s, n in zip(model.stages, names)]
    for name in names[len(stages) :]:
        previous = (
            stages[-1]
            if stages
            else api.Stage(
                name,
                active_regions=model.initial.active_regions,
                active_structures=stage_active_structures(model, 0),
                water=model.initial.water,
            )
        )
        stages.append(replace(previous, name=name, load_split=1.0, reset_displacements=False))
    updated = sync_stage_geometry(model.stages, replace(model, stages=stages))
    return validate_edit(updated)


def set_structure_stage_state(
    model, stage_index: int, tag: str, active: bool, *, propagate: bool = True
):
    """RS2-style structure activation/deactivation from ``stage_index`` onwards.

    A pile's skin interfaces are switched together with the pile."""
    from .cad.supports import companion_tags

    if tag not in model.structure_tags():
        raise ValueError(f"Unknown structure: {tag}")
    tags = {tag, *(t for t in companion_tags(tag) if t in model.interfaces)}
    initial = model.initial
    stages = list(model.stages)
    if stage_index <= 0:
        cur = set(stage_active_structures(model, 0))
        cur = cur | tags if active else cur - tags
        initial = replace(initial, active_structures=frozenset(cur))
        target_indices: Iterable[int] = range(1, len(stages) + 1) if propagate else ()
    else:
        start = min(max(1, stage_index), len(stages))
        target_indices = range(start, len(stages) + 1) if propagate else (start,)

    for idx in target_indices:
        st = stages[idx - 1]
        cur = set(st.active_structures)
        cur = cur | tags if active else cur - tags
        stages[idx - 1] = replace(st, active_structures=frozenset(cur))

    return validate_edit(replace(model, initial=initial, stages=stages))


def append_stage_rs2(model, after_index: int | None = None, name: str | None = None):
    """Insert a stage inheriting the preceding stage's excavations, supports, loads and water."""
    stages = list(model.stages)
    existing_names = {s.name for s in stages}
    if name is None:
        n = len(stages) + 1
        candidate = f"Stage {n}"
        while candidate in existing_names:
            n += 1
            candidate = f"Stage {n}"
        name = candidate
    if not stages or (after_index is not None and after_index <= 0):
        new_stage = api.Stage(
            name=name,
            active_regions=model.initial.active_regions,
            active_structures=stage_active_structures(model, 0),
            water=model.initial.water,
        )
        insert_pos = 0 if (after_index is not None and after_index <= 0) else len(stages)
    else:
        ref_idx = len(stages) - 1 if after_index is None else min(after_index - 1, len(stages) - 1)
        ref = stages[ref_idx]
        new_stage = replace(
            ref,
            name=name,
            load_split=1.0,
            reset_displacements=False,
        )
        insert_pos = ref_idx + 1
    stages.insert(insert_pos, new_stage)
    return validate_edit(replace(model, stages=stages)), insert_pos + 1


def put_interface(model, spec, edge_set, side="left"):
    """Split a named edge transactionally; preserve the model's activation policy."""
    from .mesh.structures import insert_interface

    if not spec.name.strip() or "," in spec.name or spec.name == "auto":
        raise ValueError("Interface label cannot be empty, contain a comma, or be auto.")
    mesh = insert_interface(model.mesh, edge_set, spec.name, side)
    edit = {"kind": "interface", "tag": spec.name, "edge_set": edge_set, "side": side}
    return validate_edit(
        record_mesh_edit(
            replace(model, mesh=mesh, interfaces={**model.interfaces, spec.name: spec}), edit
        )
    )


def remove_interface(model, tag):
    """Weld paired coincident nodes. Refuse to collapse another interface element."""
    block = model.mesh.block(tag)
    if model.structure_tags().get(tag) != "interface":
        raise ValueError("An interface block must be selected.")
    parent = np.arange(model.mesh.nn)

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    half = block.conn.shape[1] // 2
    for a, b in zip(block.conn[:, :half].ravel(), block.conn[:, half:].ravel()):
        if np.linalg.norm(model.mesh.coords[a] - model.mesh.coords[b]) > 1e-9:
            raise ValueError("Non-coincident interface nodes cannot be welded.")
        a, b = root(a), root(b)
        parent[max(a, b)] = min(a, b)
    remap = np.array([root(i) for i in range(model.mesh.nn)])
    blocks = []
    for b in model.mesh.blocks:
        if b.tag == tag:
            continue
        conn = remap[b.conn]
        if model.structure_tags().get(b.tag) == "interface":
            n = conn.shape[1] // 2
            if np.any(np.all(conn[:, :n] == conn[:, n:], axis=1)):
                raise ValueError(
                    "Deletion would collapse another interface element; remove that one first."
                )
        blocks.append(replace(b, conn=conn))
    mesh = api.Mesh(
        model.mesh.coords,
        tuple(blocks),
        {k: np.unique(remap[v]) for k, v in model.mesh.node_sets.items()},
        {k: remap[v] for k, v in model.mesh.edge_sets.items()},
    )
    initial = model.initial
    if initial.active_structures is not None:
        initial = replace(initial, active_structures=initial.active_structures - {tag})
    return validate_edit(
        replace(
            forget_mesh_edit(model, tag),
            mesh=mesh,
            initial=initial,
            interfaces={k: v for k, v in model.interfaces.items() if k != tag},
            stages=[
                replace(s, active_structures=s.active_structures - {tag}) for s in model.stages
            ],
        )
    )
