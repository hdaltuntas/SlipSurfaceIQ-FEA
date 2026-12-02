"""NATM tunnel sections, composite shotcrete linings and rock-bolt patterns for the CAD.

A section is drawn about its springline centre ``(0, 0)``:

* crown: circular arc of radius ``radius`` above the springline,
* side walls (NATM): arcs of radius ``wall_radius`` tangent to the crown at the springline,
  down to ``-wall_height``,
* invert: arc through both wall feet with sag ``invert_depth`` (0 = flat).

A circular section is the special case ``wall_height = 0`` with a half-circle invert.
The section is split into top heading / bench / invert at ``heading_level`` and
``invert_level``; each part becomes its own excavation region with its own shotcrete
liner and bolts. Placement preserves the user's construction schedule unless the API
caller explicitly requests the legacy generated sequence.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import split

from .geometry import ConstructionStep, Drawing, Entity
from .lining import STEEL_RIBS, WIRE_MESH, LiningSystem, SteelSet  # noqa: F401  re-exported
from .supports import SupportAssignment

PART_LABELS = {
    "heading": "Top heading",
    "bench": "Bench",
    "invert": "Invert",
    "full": "Full face",
}
PART_KEYS = {"heading": "Head", "bench": "Bench", "invert": "Inv", "full": "Full"}


@dataclass(frozen=True)
class TunnelSection:
    name: str = "NATM"
    shape: str = "natm"  # natm | circle
    radius: float = 5.0
    wall_radius: float = 9.0
    wall_height: float = 2.0
    invert_depth: float = 1.2
    heading_level: float = 0.0  # top heading / bench split, relative to the springline
    invert_level: float = -2.0  # bench / invert split, relative to the springline
    parts: int = 3  # 1 full face, 2 heading + bench, 3 heading + bench + invert
    segments: int = 48

    def __post_init__(self):
        if self.shape not in {"natm", "circle"}:
            raise ValueError("Section type must be natm or circle.")
        values = [self.radius, self.wall_radius, self.wall_height, self.invert_depth]
        if not np.isfinite([*values, self.heading_level, self.invert_level]).all():
            raise ValueError("Section dimensions must be finite.")
        if self.radius <= 0 or self.parts not in (1, 2, 3) or not 12 <= self.segments <= 400:
            raise ValueError("Radius must be positive, part count 1-3 and segments 12-400.")
        if self.shape == "natm":
            if self.wall_radius < self.radius or not 0 <= self.wall_height < self.wall_radius:
                raise ValueError(
                    "Wall radius must be ≥ crown radius and greater than the wall height."
                )
            if self.invert_depth < 0:
                raise ValueError("Invert depth cannot be negative.")
            xb = (self.radius - self.wall_radius) + float(
                np.sqrt(self.wall_radius**2 - self.wall_height**2)
            )
            if xb <= 1e-9:
                raise ValueError(
                    "Wall height is too large for the crown and wall radii "
                    "(side walls meet or cross)."
                )
        bottom, top = self.bounds_y()
        if self.parts >= 2 and not bottom < self.heading_level < top:
            raise ValueError("Top-heading level must lie inside the section.")
        if self.parts == 3 and not bottom < self.invert_level < self.heading_level:
            raise ValueError("Invert level must lie between the bottom and the top-heading level.")

    def bounds_y(self):
        if self.shape == "circle":
            return -self.radius, self.radius
        return -self.wall_height - self.invert_depth, self.radius

    def outline(self):
        """Closed outline (counter-clockwise, no repeated point) about the springline centre."""
        R = self.radius
        if self.shape == "circle":
            n = self.segments
            a = np.linspace(0, 2 * np.pi, n, endpoint=False)
            return np.column_stack([R * np.cos(a), R * np.sin(a)])
        R2, h, d = self.wall_radius, self.wall_height, self.invert_depth
        cx = R - R2  # right wall centre (left wall mirrored)
        t_end = -np.arcsin(h / R2) if h > 0 else 0.0
        xb = cx + R2 * np.cos(t_end)
        lengths = [np.pi * R, R2 * abs(t_end)]
        if d > 1e-9:
            Ri = (xb**2 + d**2) / (2 * d)
            yc = -h - d + Ri
            a0, a1 = float(np.arctan2(-h - yc, -xb)), float(np.arctan2(-h - yc, xb))
            if a1 <= a0:
                a1 += 2.0 * np.pi
            lengths.append(Ri * (a1 - a0))
        else:
            lengths.append(2 * xb)
        ds = sum(lengths[:1]) / max(self.segments // 2, 6)

        def count(length):
            return max(int(np.ceil(length / ds)), 1)

        pts = []
        a = np.linspace(0, np.pi, count(np.pi * R) + 1)[:-1]  # right springline -> crown
        pts += list(np.column_stack([R * np.cos(a), R * np.sin(a)]))
        if h > 0:  # left wall, springline -> foot
            t = np.linspace(0, t_end, count(R2 * abs(t_end)) + 1)[:-1]
            pts += list(np.column_stack([-(cx + R2 * np.cos(t)), R2 * np.sin(t)]))
        if d > 1e-9:  # invert, left foot -> right foot
            a = np.linspace(a0, a1, count(Ri * (a1 - a0)) + 1)[:-1]
            pts += list(np.column_stack([Ri * np.cos(a), yc + Ri * np.sin(a)]))
        else:
            x = np.linspace(-xb, xb, count(2 * xb) + 1)[:-1]
            pts += list(np.column_stack([x, np.full_like(x, -h)]))
        if h > 0:  # right wall, foot -> springline
            t = np.linspace(t_end, 0, count(R2 * abs(t_end)) + 1)[:-1]
            pts += list(np.column_stack([cx + R2 * np.cos(t), R2 * np.sin(t)]))
        return np.asarray(pts)

    def part_names(self):
        return {1: ["full"], 2: ["heading", "bench"], 3: ["heading", "bench", "invert"]}[self.parts]

    def parts_at(self, center=(0.0, 0.0)):
        """``{part: polygon points}`` translated to ``center``; neighbours share cut points."""
        ring = _rounded(self.outline() + np.asarray(center, float))
        polygon = Polygon(ring)
        cy = float(center[1])
        levels = []
        if self.parts >= 2:
            levels.append(cy + self.heading_level)
        if self.parts == 3:
            levels.append(cy + self.invert_level)
        pieces = [polygon]
        x0, _, x1, _ = polygon.bounds
        for level in levels:
            cutter = LineString([(x0 - 1, level), (x1 + 1, level)])
            pieces = [g for p in pieces for g in split(p, cutter).geoms]
        pieces.sort(key=lambda g: -g.centroid.y)
        out = {}
        for key, piece in zip(self.part_names(), pieces):
            out[key] = _clean(_rounded(np.asarray(piece.exterior.coords[:-1])))
        return out

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class BoltPattern:
    """Rock bolts along a lining chain (or, with ``count > 0``, radial rays).

    ``spacing`` is the distance along the excavation perimeter; the bolt count is
    ``round(length / spacing)``. Legacy ``count > 0`` keeps equally spaced rays
    between ``start_angle`` and ``end_angle`` (degrees from +x, counter-clockwise).
    """

    count: int = 0  # 0 → from circumferential spacing; >0 → explicit (legacy rays)
    length: float = 4.0
    start_angle: float = 20.0
    end_angle: float = 160.0
    EA: float = 1e5  # kN per bolt
    T_yield: float = 250.0  # kN per bolt
    spacing_out_of_plane: float = 1.5
    pretension: float = 0.0
    spacing: float = 1.2  # m along the perimeter when count == 0

    def __post_init__(self):
        if self.count < 0 or self.length <= 0 or self.EA <= 0 or self.T_yield <= 0:
            raise ValueError("Bolt count must be ≥ 0; length, EA and yield force must be positive.")
        if self.spacing_out_of_plane <= 0 or self.spacing <= 0 or self.pretension < 0:
            raise ValueError("Bolt spacing must be positive and pretension cannot be negative.")

    def angles(self):
        if self.count == 0:
            return np.empty(0)
        if self.count == 1:
            return np.array([(self.start_angle + self.end_angle) / 2])
        return np.linspace(self.start_angle, self.end_angle, self.count)

    def count_on_length(self, length):
        """Number of bolts on a chain of ``length`` metres."""
        if self.count > 0:
            return self.count
        if length <= 0:
            return 0
        return max(1, int(round(length / self.spacing)))

    def properties(self):
        return dict(EA=self.EA, T_yield=self.T_yield, pretension=self.pretension,
                    spacing_out_of_plane=self.spacing_out_of_plane)  # fmt: skip

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class BlastDisturbance:
    """Blast-damage halo around the excavation; remaining rock uses D > 0 after the blast."""

    D: float = 0.8
    thickness: float = 2.0  # m, outward offset of the section

    def __post_init__(self):
        if not 0.0 <= self.D <= 1.0:
            raise ValueError("Disturbance factor D must be in [0, 1].")
        if not np.isfinite(self.thickness) or self.thickness <= 0:
            raise ValueError("Disturbance-zone thickness must be positive.")

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class TunnelDesign:
    section: TunnelSection = field(default_factory=TunnelSection)
    lining: LiningSystem | None = field(default_factory=LiningSystem)
    bolts: BoltPattern | None = field(default_factory=BoltPattern)  # heading / full face
    load_split: float = 0.5  # share of the excavation unbalance released before support
    separate_support_stage: bool = True
    bench_bolts: BoltPattern | None = None
    invert_bolts: BoltPattern | None = None
    steel: SteelSet | None = None
    disturbance: BlastDisturbance | None = None

    def pattern_for(self, part):
        if part in ("heading", "full"):
            return self.bolts
        if part == "bench":
            return self.bench_bolts
        if part == "invert":
            return self.invert_bolts
        return None

    def liner_properties(self):
        """Smeared Timoshenko properties, or None when neither shotcrete nor steel is set."""
        lining, steel = self.lining, self.steel
        if lining is not None:
            return (lining.with_steel(steel) if steel is not None else lining).liner_properties()
        if steel is not None:
            return steel.liner_properties()
        return None

    def to_dict(self):
        return {
            "section": self.section.to_dict(),
            "lining": None if self.lining is None else self.lining.to_dict(),
            "bolts": None if self.bolts is None else self.bolts.to_dict(),
            "load_split": self.load_split,
            "separate_support_stage": self.separate_support_stage,
            "bench_bolts": None if self.bench_bolts is None else self.bench_bolts.to_dict(),
            "invert_bolts": None if self.invert_bolts is None else self.invert_bolts.to_dict(),
            "steel": None if self.steel is None else self.steel.to_dict(),
            "disturbance": None if self.disturbance is None else self.disturbance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            TunnelSection(**data["section"]),
            None if data.get("lining") is None else LiningSystem(**data["lining"]),
            None if data.get("bolts") is None else BoltPattern(**data["bolts"]),
            float(data.get("load_split", 0.5)),
            bool(data.get("separate_support_stage", True)),
            None if data.get("bench_bolts") is None else BoltPattern(**data["bench_bolts"]),
            None if data.get("invert_bolts") is None else BoltPattern(**data["invert_bolts"]),
            None if data.get("steel") is None else SteelSet(**data["steel"]),
            None if data.get("disturbance") is None else BlastDisturbance(**data["disturbance"]),
        )


def _rounded(points):
    return np.round(np.asarray(points, float), 9) + 0.0  # + 0.0 drops negative zeros


def _clean(points):
    out = []
    for p in map(tuple, points):
        if not out or np.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-7:
            out.append(p)
    if len(out) > 1 and np.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= 1e-7:
        out.pop()
    return out


def _lining_chains(points, cut_levels):
    """Open chains of a part's boundary without its straight cut edges."""
    n = len(points)
    on_cut = [
        any(abs(points[i][1] - y) < 1e-7 and abs(points[(i + 1) % n][1] - y) < 1e-7
            for y in cut_levels)
        for i in range(n)
    ]  # fmt: skip
    if not any(on_cut):  # full face: two halves (a line entity cannot be closed)
        half = n // 2
        return [points[: half + 1], [*points[half:], points[0]]]
    start = on_cut.index(True)
    chains, chain = [], []
    for k in range(1, n + 1):
        i = (start + k) % n
        chain.append(points[i])
        if on_cut[i]:
            if len(chain) >= 2:
                chains.append(chain)
            chain = []
    return chains


def _unique(prefix, names):
    """``prefix`` (or ``prefix2``, ``prefix3`` ...) not yet used by a name or a name stem."""

    def taken(stem):
        return any(n == stem or n.startswith(f"{stem}_") for n in names)

    if not taken(prefix):
        return prefix
    n = 2
    while taken(f"{prefix}{n}"):
        n += 1
    return f"{prefix}{n}"


def _bolt_heads(pattern, ring, center, radius):
    """``(head, direction)`` per bolt: the head is the outline vertex nearest to the ray, so
    the mesh stays conforming without T-junctions."""
    if pattern is None:
        return []
    outline = Polygon(ring).exterior
    out = []
    for angle in pattern.angles():
        direction = np.array([np.cos(np.radians(angle)), np.sin(np.radians(angle))])
        far = np.asarray(center) + direction * 40 * radius
        hit = LineString([center, tuple(far)]).intersection(outline)
        if hit.is_empty:
            continue
        origin = Point(center)
        point = hit if hit.geom_type == "Point" else min(hit.geoms, key=origin.distance)
        head = ring[np.argmin(np.linalg.norm(ring - np.asarray(point.coords[0]), axis=1))]
        out.append((head, direction))
    return out


def _chain_length(chain):
    pts = np.asarray(chain, float)
    if len(pts) < 2:
        return 0.0
    return float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())


def _stations(total, spacing, count=0, margin=0.0):
    """Bolt stations along a chain: ``count > 0`` is explicit, otherwise equal fill.

    Spacing mode places ``round(usable / spacing)`` bolts at equal intervals, offset by
    half a step from each end so they cover the chain instead of clustering on vertices.
    """
    if total <= 0:
        return np.empty(0)
    usable = max(total - 2 * margin, 0.0)
    if count > 0:
        n = count
        if n == 1:
            return np.array([margin + usable / 2 if usable > 0 else total / 2])
        return np.linspace(margin, total - margin, n)
    if spacing <= 0 or usable <= 0:
        return np.empty(0)
    n = max(1, int(round(usable / spacing)))
    if n == 1:
        return np.array([margin + usable / 2])
    step = usable / n
    return margin + (np.arange(n) + 0.5) * step


def _insert_point_on_polyline(pts, point, closed=False):
    """Insert ``point`` on the nearest segment if it is not already a vertex."""
    pts = [tuple(p) for p in np.asarray(pts, float)]
    p = tuple(_rounded(point))
    arr = np.asarray(pts, float)
    if np.min(np.linalg.norm(arr - p, axis=1)) <= 1e-9:
        return pts
    n = len(pts)
    segs = n if closed else n - 1
    best_i, best_d, best_t = 0, np.inf, 0.0
    target = np.asarray(p, float)
    for i in range(segs):
        a, b = arr[i], arr[(i + 1) % n]
        ab = b - a
        length2 = float(np.dot(ab, ab))
        t = 0.0 if length2 < 1e-30 else float(np.clip(np.dot(target - a, ab) / length2, 0, 1))
        d = float(np.linalg.norm(target - (a + t * ab)))
        if d < best_d:
            best_i, best_d, best_t = i, d, t
    if best_t <= 1e-12 or best_t >= 1 - 1e-12:
        return pts
    out = list(pts)
    out.insert(best_i + 1, p)
    return out


def _bolts_on_chain(pattern, chain, center):
    """``(head, direction)`` along ``chain``; direction is outward from ``center``."""
    pts = np.asarray(chain, float)
    if len(pts) < 2 or pattern is None:
        return []
    seg = np.diff(pts, axis=0)
    seg_len = np.linalg.norm(seg, axis=1)
    station = np.concatenate([[0.0], np.cumsum(seg_len)])
    total = float(station[-1])
    out = []
    origin = np.asarray(center, float)
    for s in _stations(total, pattern.spacing, pattern.count):
        s = min(max(float(s), 0.0), total)
        k = min(int(np.searchsorted(station, s, side="right")) - 1, len(seg) - 1)
        t = (s - station[k]) / max(seg_len[k], 1e-30)
        head = _rounded(pts[k] + t * seg[k])
        delta = head - origin
        norm = np.linalg.norm(delta)
        direction = delta / norm if norm > 1e-12 else np.array([0.0, 1.0])
        out.append((head, direction))
    return out


def _bolts_on_chains(pattern, chains, center):
    heads = []
    for chain in chains:
        heads.extend(_bolts_on_chain(pattern, chain, center))
    return heads


def _part_bolt_heads(pattern, points, cut_levels, center, ring, radius):
    """Bolts of one excavation part: legacy rays when ``count > 0``, else chain spacing."""
    if pattern is None:
        return []
    if pattern.count > 0:
        vertices = {tuple(p) for p in map(tuple, points)}
        return [(h, d) for h, d in _bolt_heads(pattern, ring, center, radius)
                if tuple(h) in vertices]  # fmt: skip
    return _bolts_on_chains(pattern, _lining_chains(points, cut_levels), center)


def _halo_polygon(ring, thickness, ground):
    """Outward offset of the tunnel, clipped to the ground mass."""
    tunnel = Polygon(ring)
    if not tunnel.is_valid:
        tunnel = tunnel.buffer(0)
    outer = tunnel.buffer(thickness)
    if ground is not None and not ground.is_empty:
        outer = outer.intersection(ground)
    if outer.is_empty:
        raise ValueError(
            "The disturbance zone did not form inside the ground; reduce the thickness "
            "or move the tunnel inward."
        )
    if outer.geom_type == "MultiPolygon":
        covering = [g for g in outer.geoms if g.covers(tunnel) or g.intersects(tunnel)]
        outer = max(covering or outer.geoms, key=lambda g: g.area)
    if outer.area <= tunnel.area + 1e-9:
        raise ValueError(
            "The disturbance zone does not extend past the tunnel section; increase the "
            "thickness or move the tunnel inward."
        )
    return _clean(_rounded(np.asarray(outer.exterior.coords[:-1])))


def place_tunnel(
    drawing: Drawing, design: TunnelDesign, center, name="Tunnel", *, generate_stages=False
) -> Drawing:
    """Place geometry/supports, preserving the user schedule by default.

    ``generate_stages=True`` explicitly requests the legacy NATM sequence for API cases.
    The desktop designer always leaves staging to project properties / the stage editor.
    """
    section = design.section
    center = (float(center[0]), float(center[1]))
    names = {e.name for e in drawing.entities}
    name = _unique(name, names)
    parts = section.parts_at(center)
    cut_levels = [center[1] + section.heading_level, center[1] + section.invert_level][
        : section.parts - 1
    ]
    next_region = max((e.region for e in drawing.entities if e.kind == "region"), default=0) + 1
    entities, supports, steps = [], [], []
    ring = _rounded(section.outline() + np.asarray(center))
    liner_props = design.liner_properties()
    liner_kind = "SC" if design.lining is not None else "Rib"
    halo_name = None
    if design.disturbance is not None:
        ground = drawing.validate()
        halo_name = f"{name}_Disturbance"
        entities.append(
            Entity(
                halo_name,
                "region",
                tuple(_halo_polygon(ring, design.disturbance.thickness, ground)),
                next_region,
            )
        )
        next_region += 1
    claimed: set[tuple] = set()
    bolt_index = 0
    for key, points in parts.items():
        pattern = design.pattern_for(key)
        bolt_heads = _part_bolt_heads(pattern, points, cut_levels, center, ring, section.radius)
        pts = list(map(tuple, points))
        for head, _direction in bolt_heads:
            pts = _insert_point_on_polyline(pts, head, closed=True)
        region_name = f"{name}_{PART_KEYS[key]}"
        entities.append(Entity(region_name, "region", tuple(pts), next_region))
        next_region += 1
        installed = []
        if liner_props is not None:
            chains = _lining_chains(pts, cut_levels)
            if section.parts > 1 and len(chains) == 2:  # bench walls: left, then right
                chains.sort(key=lambda c: float(np.mean([p[0] for p in c])))
                suffixes = ["_Left", "_Right"]
            else:
                suffixes = [""] if len(chains) == 1 else [f"_{i + 1}" for i in range(len(chains))]
            for chain, suffix in zip(chains, suffixes):
                liner = f"{name}_{liner_kind}_{PART_KEYS[key]}{suffix}"
                entities.append(Entity(liner, "line", tuple(map(tuple, chain))))
                supports.append(SupportAssignment(liner, "liner", liner_props, False))
                installed.append(liner)
        for head, direction in bolt_heads:
            head_t = tuple(head)
            if head_t in claimed:
                continue
            claimed.add(head_t)
            bolt_index += 1
            tail = _rounded(head + direction * pattern.length)
            bolt = f"{name}_Bolt{bolt_index}"
            entities.append(Entity(bolt, "line", (tuple(head), tuple(tail))))
            supports.append(SupportAssignment(bolt, "bolt", pattern.properties(), False))
            installed.append(bolt)
        label = PART_LABELS[key]
        if design.separate_support_stage and installed:
            steps.append(
                ConstructionStep(
                    f"{name} {label} excavation", (region_name,), (), design.load_split
                )
            )
            steps.append(ConstructionStep(f"{name} {label} support", (), tuple(installed)))
        else:
            steps.append(
                ConstructionStep(f"{name} {label} excavation", (region_name,), tuple(installed))
            )
    if halo_name is not None:
        # Blast in an excavation stage; the following stage uses the disturbed halo.
        for i, step in enumerate(steps):
            if step.excavate:
                target = i + 1 if i + 1 < len(steps) else i
                steps[target] = replace(steps[target], disturb=(halo_name,))
                break
    disturbance = drawing.disturbance
    if design.disturbance is not None:
        regions = list((disturbance or {}).get("regions") or [])
        regions.append(halo_name)
        disturbance = {**design.disturbance.to_dict(), "regions": regions}
    updated = replace(
        drawing,
        entities=(*drawing.entities, *entities),
        supports=(*drawing.supports, *supports),
        sequence=(*drawing.sequence, *steps) if generate_stages else drawing.sequence,
        disturbance=disturbance,
    )
    updated.validate()
    return updated


def bolt_stations(total, spacing, count=0, margin=0.0, *, closed=False):
    """Manual pattern: exact spacing, centred within the available chain length."""
    if not np.isfinite([total, spacing, margin]).all() or total <= 0 or spacing <= 0:
        raise ValueError("Chain length and bolt spacing must be finite and positive.")
    if not 0 <= margin < total / 2:
        raise ValueError("End margin must be less than half the chain length.")
    usable = total - 2 * margin
    n = int(count) if count > 0 else max(1, int(round(usable / spacing)))
    if n > 10000:
        raise ValueError("A pattern can contain at most 10000 bolts; increase the spacing.")
    if count > 0:
        if closed and margin == 0:
            return np.linspace(0, total, n, endpoint=False)
        return _stations(total, spacing, n, margin)
    start = (total - (n - 1) * spacing) / 2
    return start + np.arange(n) * spacing


def bolt_layout(entity, pattern, angle=90.0, margin=0.0, *, selected_range=None,
                edge_index=None, count=0):
    """Preview and insertion share the same heads, directions and host-edge indices."""
    from .bolt_path import boundary_path, range_stations

    pts, station = boundary_path(entity)
    seg = np.diff(pts, axis=0)
    seg_len = np.diff(station)
    total = float(station[-1])
    closed = np.allclose(pts[0], pts[-1])
    start, end = 0.0, total
    if selected_range is not None:
        start, end, total, closed = range_stations(entity, selected_range)
    elif edge_index is not None:
        if not 0 <= edge_index < len(seg):
            raise ValueError("Selected edge is outside the host boundary.")
        start, end = station[edge_index : edge_index + 2]
    if not np.isfinite([pattern.length, angle]).all() or pattern.length <= 0:
        raise ValueError("Bolt length must be positive and length/angle finite.")
    s_values = start + bolt_stations(
        end - start, pattern.spacing, count, margin,
        closed=closed and selected_range is None and edge_index is None,
    )
    if closed:
        s_values %= total
    c, sn = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    result = []
    for s in s_values:
        k = min(int(np.searchsorted(station, s, side="right")) - 1, len(seg) - 1)
        t = (s - station[k]) / max(seg_len[k], 1e-30)
        head = _rounded(pts[k] + t * seg[k])
        d = seg[k] / max(seg_len[k], 1e-30)
        direction = np.array([c * d[0] - sn * d[1], sn * d[0] + c * d[1]])
        tail = _rounded(head + direction * pattern.length)
        result.append((k, t, tuple(head), tuple(tail)))
    return result


def bolt_pattern_along(drawing: Drawing, entity_name, count=0, length=None, angle=90.0,
                       pattern=None, prefix="Bolt", margin=0.0, spacing=None, *,
                       edge_index=None, active=True, selected_range=None):  # fmt: skip
    """Bolts on a selected arc-length range (or an explicitly requested full API chain).

    Range selection never changes the canonical host direction, so reversing a mouse
    drag does not flip bolt orientation. Closed ranges can cross the closure seam.
    """
    entity = next(e for e in drawing.entities if e.name == entity_name)
    pattern = pattern or BoltPattern()
    pattern = replace(
        pattern,
        length=pattern.length if length is None else length,
        spacing=pattern.spacing if spacing is None else spacing,
    )
    layout = bolt_layout(entity, pattern, angle, margin, selected_range=selected_range,
                         edge_index=edge_index, count=count)
    names = {e.name for e in drawing.entities}
    entities, supports = [], []
    vertices = set(map(tuple, _rounded(entity.points)))
    new_points = []
    for k, t, head, tail in layout:
        n = 1
        while f"{prefix}_{entity_name}_{n}" in names:
            n += 1
        bolt = f"{prefix}_{entity_name}_{n}"
        names.add(bolt)
        entities.append(Entity(bolt, "line", (tuple(head), tuple(tail))))
        supports.append(SupportAssignment(bolt, "bolt", pattern.properties(), active))
        if tuple(head) not in vertices:
            vertices.add(tuple(head))
            new_points.append((k, t, tuple(head)))
    # Insert the bolt heads as vertices of the host so the mesh stays conforming.
    base = list(map(tuple, entity.points))
    inserts = sorted((p for p in new_points if len(p) == 3), key=lambda p: (p[0], p[1]))
    out: list = []
    for i, point in enumerate(base):
        out.append(point)
        out.extend(h for k, t, h in inserts if k == i and 0 < t < 1)
    host = replace(entity, points=tuple(out))
    updated = replace(
        drawing,
        entities=tuple(host if e.name == entity_name else e for e in drawing.entities)
        + tuple(entities),
        supports=(*drawing.supports, *supports),
    )
    if len(out) != len(base):
        # Split rules onto the new subedges; adding bolts must not erase supports/loads.
        rules = {r.edge: r for r in drawing.rules}
        mapped = [r for r in drawing.rules if r.edge not in entity.edge_names()]
        for old_name, (a, b) in zip(entity.edge_names(), entity.segments()):
            if old_name not in rules:
                continue
            a, b = np.asarray(a), np.asarray(b)
            d = b - a
            for new_name, (c, e) in zip(host.edge_names(), host.segments()):
                points = np.asarray([c, e])
                t = (points - a) @ d / np.dot(d, d)
                if (
                    np.all(t >= -1e-9)
                    and np.all(t <= 1 + 1e-9)
                    and np.allclose(points, a + t[:, None] * d, rtol=0, atol=1e-7)
                ):
                    mapped.append(replace(rules[old_name], edge=new_name))
        updated = replace(updated, rules=tuple(mapped))
    updated.validate()
    return updated
