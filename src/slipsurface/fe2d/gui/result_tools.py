"""Native, stage-aware query-line and liner N/V/M charts."""

import csv
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..post.inspection import beam_paths, field_unit, line_profile


class TracePlot(QWidget):
    def __init__(self, title="", unit="", parent=None):
        super().__init__(parent)
        self.title, self.unit = title, unit
        self.x = self.y = np.array([])
        self.setMinimumSize(480, 240)

    def set_data(self, x, y, title=None, unit=None):
        self.x, self.y = np.asarray(x), np.asarray(y)
        if title is not None:
            self.title = title
        if unit is not None:
            self.unit = unit
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        p.setPen(QColor("#213547"))
        p.drawText(16, 24, f"{self.title} · {self.unit}")
        box = QRectF(92, 48, max(1, self.width() - 116), max(1, self.height() - 110))
        p.drawRect(box)
        finite = np.isfinite(self.x) & np.isfinite(self.y)
        if not finite.any():
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, "No active result")
            return
        xmin, xmax = float(self.x[finite].min()), float(self.x[finite].max())
        ymin, ymax = min(0.0, float(self.y[finite].min())), max(0.0, float(self.y[finite].max()))
        dy = ymax - ymin
        if dy < 1e-12:
            dy = max(abs(ymax), 1.0)
        ymin, ymax = ymin - 0.07 * dy, ymax + 0.07 * dy

        def screen(x, y):
            return (
                box.left() + (x - xmin) / max(xmax - xmin, 1e-15) * box.width(),
                box.bottom() - (y - ymin) / (ymax - ymin) * box.height(),
            )

        p.setPen(QPen(QColor("#cbd5e1"), 1, Qt.PenStyle.DashLine))
        p.drawLine(
            int(box.left()), int(screen(xmin, 0)[1]), int(box.right()), int(screen(xmin, 0)[1])
        )
        path, connected = QPainterPath(), False
        for x, y, valid in zip(self.x, self.y, finite):
            if not valid:
                connected = False
                continue
            xx, yy = screen(x, y)
            path.lineTo(xx, yy) if connected else path.moveTo(xx, yy)
            connected = True
        p.setPen(QPen(QColor("#087f9b"), 2))
        p.drawPath(path)
        p.setPen(QColor("#213547"))
        for i in range(5):
            value = ymin + (ymax - ymin) * i / 4
            p.drawText(3, int(screen(xmin, value)[1]) + 5, f"{value:.4g}")
        p.drawText(int(box.left()), int(box.bottom()) + 22, f"{xmin:.5g}")
        p.drawText(int(box.right()) - 55, int(box.bottom()) + 22, f"{xmax:.5g}")
        p.drawText(int(box.center().x()) - 65, self.height() - 12, "Path distance s (m)")


class StageComparisonPlot(QWidget):
    """Overlay line-query values from multiple construction stages."""

    def __init__(self, curves, title, unit, parent=None):
        super().__init__(parent)
        self.curves = curves
        self.title, self.unit = title, unit
        self.setMinimumSize(650, 380)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        p.setPen(QColor("#213547"))
        p.drawText(16, 25, f"Stage comparison · {self.title} ({self.unit})")
        bounds = QRectF(90, 55, max(1, self.width() - 125),
                        max(1, self.height() - 125))
        p.drawRect(bounds)
        finite_sets = [
            (x[np.isfinite(x) & np.isfinite(y)],
             y[np.isfinite(x) & np.isfinite(y)])
            for _, x, y in self.curves
        ]
        valid = [(x, y) for x, y in finite_sets if x.size]
        if not valid:
            p.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "No active data")
            return
        xmin = min(float(x.min()) for x, _ in valid)
        xmax = max(float(x.max()) for x, _ in valid)
        ymin = min(0.0, *(float(y.min()) for _, y in valid))
        ymax = max(0.0, *(float(y.max()) for _, y in valid))
        padding = max((ymax - ymin) * 0.05, 1e-12)
        ymin -= padding
        ymax += padding

        def point(x, y):
            return QPointF(
                bounds.left() + (x - xmin) / max(xmax - xmin, 1e-15) * bounds.width(),
                bounds.bottom() - (y - ymin) / (ymax - ymin) * bounds.height(),
            )

        palette = ["#087f9b", "#a32d26", "#7952b3", "#218764",
                   "#cf7f28", "#1755ad", "#755843"]
        for index, ((name, x, y), (xf, _yf)) in enumerate(zip(self.curves, finite_sets)):
            if not xf.size:
                continue
            color = QColor(palette[index % len(palette)])
            p.setPen(QPen(color, 2))
            path = QPainterPath()
            connected = False
            for distance, value in zip(x, y):
                if not (np.isfinite(distance) and np.isfinite(value)):
                    connected = False
                    continue
                pos = point(float(distance), float(value))
                if connected:
                    path.lineTo(pos)
                else:
                    path.moveTo(pos)
                connected = True
            p.drawPath(path)
            p.drawText(int(bounds.left()) + 8, 76 + 16 * index, name)
        p.setPen(QColor("#213547"))
        for tick in range(5):
            value = ymin + (ymax - ymin) * tick / 4
            p.drawText(5, int(point(xmin, value).y()) + 5, f"{value:.4g}")
        p.drawText(int(bounds.left()), int(bounds.bottom()) + 20, f"{xmin:.4g}")
        p.drawText(int(bounds.right()) - 65, int(bounds.bottom()) + 20,
                   f"{xmax:.4g}")
        p.drawText(int(bounds.center().x()) - 55, self.height() - 12,
                   "Path distance (m)")


class QueryDialog(QDialog):
    line_changed = Signal(object)

    def __init__(self, result, stage, parent=None, deform=0.0):
        super().__init__(parent)
        self.result, self.stage, self.profile = result, stage, None
        self.deform = float(deform)
        self.setWindowTitle(f"Query line · {stage.name}")
        self.resize(850, 640)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        lo, hi = result.model.mesh.coords.min(0), result.model.mesh.coords.max(0)
        self.start = QLineEdit(f"{lo[0]:.8g}, {(lo[1] + hi[1]) / 2:.8g}")
        self.end = QLineEdit(f"{hi[0]:.8g}, {(lo[1] + hi[1]) / 2:.8g}")
        self.field = QComboBox()
        self.field.addItems(
            [
                "|u|",
                "ux",
                "uy",
                "sxx",
                "syy",
                "szz",
                "txy",
                "s1",
                "s2",
                "s3",
                "q",
                "pore",
                "excess_pore",
            ]
        )
        self.count = QSpinBox()
        self.count.setRange(2, 10001)
        self.count.setValue(101)
        self.region = QComboBox()
        self.region.addItem("All active regions", None)
        for r in sorted(result.model.mesh.regions()):
            self.region.addItem(str(r), r)
        for label, widget in [
            ("Start x,y (m)", self.start),
            ("End x,y (m)", self.end),
            ("Field", self.field),
            ("Sample count", self.count),
            ("Region / boundary side", self.region),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        note = QLabel(
            (
                "Entered in undeformed model coordinates. "
                f"Drawn on the mesh at deformation ×{self.deform:g}. "
                if self.deform
                else "Undeformed coordinates. "
            )
            + "A void or inactive element has no data; "
            "the plot does not bridge gaps. Stresses are in-element GP extrapolation. "
            "On an exact boundary the first element is used; filter by region to pick a side."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.plot = TracePlot()
        layout.addWidget(self.plot, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        for label, slot in [
            ("Query", self.query),
            ("Compare stages…", self.compare_stages),
            ("CSV", self.export),
            ("Close", self.accept),
        ]:
            button = QPushButton(label)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)

    def compare_stages(self):
        """Query the same line in each computed stage on a shared plot."""
        try:
            start = tuple(map(float, self.start.text().replace(",", " ").split()))
            end = tuple(map(float, self.end.text().replace(",", " ").split()))
            field = self.field.currentText()
            stages = [self.result.initial, *self.result.stages]
            curves = []
            for stage in stages:
                sample = line_profile(
                    self.result, start, end, field, self.count.value(),
                    stage, self.region.currentData(), deform=self.deform,
                )
                curves.append((stage.name, sample.distance, sample.values))
        except (ValueError, IndexError) as exc:
            self.status.setText(f"Cannot compare stages: {exc}")
            return
        chart = QDialog(self)
        chart.setWindowTitle(f"Stage comparison · {field}")
        chart.resize(850, 580)
        layout = QVBoxLayout(chart)
        layout.addWidget(StageComparisonPlot(curves, field, field_unit(field)))
        close = QPushButton("Close")
        close.clicked.connect(chart.accept)
        layout.addWidget(close)
        chart.exec()

    def query(self):
        try:
            a = tuple(map(float, self.start.text().replace(",", " ").split()))
            b = tuple(map(float, self.end.text().replace(",", " ").split()))
            self.profile = line_profile(
                self.result,
                a,
                b,
                self.field.currentText(),
                self.count.value(),
                self.stage,
                self.region.currentData(),
                deform=self.deform,
            )
            p = self.profile
            self.plot.set_data(p.distance, p.values, p.field, p.unit)
            self.status.setText(f"{np.isfinite(p.values).sum()}/{len(p.values)} active samples")
            self.line_changed.emit(p.display_xy)
        except Exception as exc:
            self.profile = None
            self.plot.set_data([], [])
            self.status.setText(str(exc))

    def export(self):
        if self.profile is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Line query", "query.csv", "CSV (*.csv)")
        if path:
            try:
                self.export_path(path)
            except Exception as exc:
                self.status.setText(str(exc))

    def export_path(self, path):
        p = self.profile
        with open(path, "w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["s_m", "x_m", "y_m", "region", f"{p.field}_{field_unit(p.field)}"])
            for s, xy, r, v in zip(p.distance, p.xy, p.regions, p.values):
                writer.writerow([s, *xy, r if r >= 0 else "", v if np.isfinite(v) else ""])


class BeamDiagramDialog(QDialog):
    def __init__(self, result, stage, parent=None):
        super().__init__(parent)
        self.result, self.stage, self.paths = result, stage, []
        self.setWindowTitle(f"Liner N–V–M · {stage.name}")
        self.resize(900, 600)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.tag, self.path = QComboBox(), QComboBox()
        self.tag.addItems(sorted(stage.beams))
        controls.addWidget(QLabel("Structure"))
        controls.addWidget(self.tag)
        controls.addWidget(QLabel("Connected path"))
        controls.addWidget(self.path)
        layout.addLayout(controls)
        note = QLabel(
            "Local x follows the path; y is 90° counter-clockwise from it. N is tension (+). "
            "Section N/V/M: minus the local nodal action at the start, plus it at the end. "
            "A reversed element swaps the ends and the sign of M; N and V are unchanged. "
            "Shared ends are not averaged; branches and inactive parts are separate paths."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tabs = QTabWidget()
        self.plots = [
            TracePlot(title, unit) for title, unit in [("N", "kN/m"), ("V", "kN/m"), ("M", "kNm/m")]
        ]
        for title, plot in zip(["Axial force N", "Shear force V", "Moment M"], self.plots):
            self.tabs.addTab(plot, title)
        layout.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        for title, slot in [
            ("Path CSV", self.export),
            ("Chart PNG", self.export_image),
            ("Close", self.accept),
        ]:
            button = QPushButton(title)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.tag.currentTextChanged.connect(self.refresh)
        self.path.currentIndexChanged.connect(self.draw)
        self.refresh()

    def refresh(self):
        try:
            self.paths = (
                beam_paths(self.result, self.tag.currentText(), self.stage)
                if self.tag.currentText()
                else []
            )
            self.path.blockSignals(True)
            self.path.clear()
            self.path.addItems([str(i + 1) for i in range(len(self.paths))])
            self.path.blockSignals(False)
            self.draw()
        except Exception as exc:
            self.paths = []
            self.draw()
            self.status.setText(str(exc))

    def draw(self):
        i = self.path.currentIndex()
        if i < 0 or i >= len(self.paths):
            for plot in self.plots:
                plot.set_data([], [])
            self.status.setText("No active liner in this stage.")
            return
        path = self.paths[i]
        for j, plot in enumerate(self.plots):
            plot.set_data(path.distance.ravel(), path.forces[..., j].ravel())
        a, b = path.nodes[0, 0], path.nodes[-1, 1]
        X = self.result.model.mesh.coords
        self.status.setText(
            f"Path start: node {a} ({X[a, 0]:.4g}, {X[a, 1]:.4g}) → "
            f"end: node {b} ({X[b, 0]:.4g}, {X[b, 1]:.4g}) m · "
            f"{len(path.elements)} elements · s={path.distance[-1, 1]:.5g} m"
        )

    def export(self):
        if not self.paths:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Liner path", "liner.csv", "CSV (*.csv)")
        if path:
            try:
                self.export_path(path)
            except Exception as exc:
                self.status.setText(str(exc))

    def export_path(self, filename):
        path = self.paths[self.path.currentIndex()]
        with open(filename, "w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["element", "node", "s_m", "N_kN_m", "V_kN_m", "M_kNm_m"])
            for e, nodes, s, f in zip(path.elements, path.nodes, path.distance, path.forces):
                for node, station, forces in zip(nodes, s, f):
                    writer.writerow([e, node, station, *forces])

    def export_image(self):
        path, _ = QFileDialog.getSaveFileName(self, "Liner chart", "liner.png", "PNG (*.png)")
        if path and not self.tabs.currentWidget().grab().save(path, "PNG"):
            self.status.setText("PNG could not be saved.")


FORCE_COMPONENTS = {
    "beam": [
        ("N", "Axial force N", "kN/m"),
        ("V", "Shear force V", "kN/m"),
        ("M", "Bending moment M", "kNm/m"),
    ],
    "bar": [("N", "Axial force N", "kN")],
}


@dataclass(frozen=True)
class StructureSegment:
    """An oriented element segment, retaining FE identity at coincident interface nodes."""

    a: np.ndarray
    b: np.ndarray
    station: np.ndarray
    forces: np.ndarray
    nodes: tuple[int, int]


def structure_segments(result, stage, tag):
    """``(kind, segments)`` of one structure: per element its end points (traversal order),
    distance stations, end forces ``(2, ncomp)`` and node IDs; inactive elements are left out."""
    from ..core.enums import ElemType

    mesh = result.model.mesh
    block = mesh.block(tag)
    X = mesh.coords
    segments = []
    if block.etype is ElemType.BEAM2:
        for path in beam_paths(result, tag, stage):
            for (a, b), s, f in zip(path.nodes, path.distance, path.forces):
                segments.append(
                    StructureSegment(X[a], X[b], s, np.asarray(f, float), (int(a), int(b)))
                )
        return "beam", segments
    if block.etype is ElemType.BAR2:
        forces = stage.bars.get(tag)
        if forces is None:
            return "bar", []
        active = stage.active.get(tag, np.ones(block.ne, bool))
        distance = 0.0
        for e in np.flatnonzero(active):
            a, b = block.conn[e]
            length = float(np.linalg.norm(X[b] - X[a]))
            n = float(np.ravel(forces[e])[0])
            segments.append(
                StructureSegment(
                    X[a],
                    X[b],
                    np.array([distance, distance + length]),
                    np.array([[n], [n]]),
                    (int(a), int(b)),
                )
            )
            distance += length
        return "bar", segments
    raise ValueError(f"'{tag}' is not a beam/pile or an anchor.")


def diagram_amplitude(segments, component, extent, fraction=0.22):
    """World-unit scale so the largest ordinate is ``fraction`` of ``extent``."""
    peak = max(
        (abs(float(v)) for seg in segments for v in seg.forces[:, component] if np.isfinite(v)),
        default=0.0,
    )
    return fraction * extent / peak if peak > 0 else 0.0


def structure_chains(segments):
    """Preserve FE connectivity; coincident coordinates do not join separate paths."""
    chains = []
    for seg in segments:
        if (
            not chains
            or chains[-1][-1].nodes[1] != seg.nodes[0]
            or not np.isclose(chains[-1][-1].station[1], seg.station[0])
        ):
            chains.append([])
        chains[-1].append(seg)
    return chains


def force_diagram_line(segments, component, amplitude):
    """Offset endpoints with shared normals on a curved chain; forces stay unaveraged.

    Call separately for each ``structure_chains`` entry when drawing connected lines.
    The two ordinates at a load/discontinuity retain their separate FE values.
    """
    pts = []
    for chain in structure_chains(segments):
        normals = []
        for seg in chain:
            tangent = (seg.b - seg.a) / max(float(np.linalg.norm(seg.b - seg.a)), 1e-30)
            normals.append(np.array([-tangent[1], tangent[0]]))
        ends = [[n.copy(), n.copy()] for n in normals]
        junctions = [(i, i + 1) for i in range(len(chain) - 1)]
        if len(chain) > 1 and chain[-1].nodes[1] == chain[0].nodes[0]:
            junctions.append((len(chain) - 1, 0))
        for i, j in junctions:
            normal = normals[i] + normals[j]
            size = float(np.linalg.norm(normal))
            if size > 1e-9:
                ends[i][1] = ends[j][0] = normal / size
        for seg, (na, nb) in zip(chain, ends):
            fa, fb = map(float, seg.forces[:, component])
            pts.extend(((seg.a + amplitude * fa * na, fa), (seg.b + amplitude * fb * nb, fb)))
    return pts


def force_trace(segments, component):
    """Distance/value arrays with a plotting break between disconnected paths."""
    x, y = [], []
    for chain in structure_chains(segments):
        if x:
            x.append(np.nan)
            y.append(np.nan)
        for seg in chain:
            x.extend(seg.station)
            y.extend(seg.forces[:, component])
    return np.asarray(x), np.asarray(y)


def segment_end_displacements(result, stage, segments):
    """``s, |u|, ux, uy`` at each segment end, in traversal order."""
    s_vals, ux, uy = [], [], []
    for seg in segments:
        for i, st in zip(seg.nodes, seg.station):
            u = stage.u[i]
            s_vals.append(float(st))
            ux.append(float(u[0]) if np.isfinite(u[0]) else np.nan)
            uy.append(float(u[1]) if np.isfinite(u[1]) else np.nan)
    s_vals = np.asarray(s_vals, float)
    ux, uy = np.asarray(ux, float), np.asarray(uy, float)
    return s_vals, np.hypot(ux, uy), ux, uy


def chain_end_displacements(result, stage, segments):
    """``s, |u|, ux, uy`` across chains, inserting NaN breaks between disconnected paths."""
    traces = [
        segment_end_displacements(result, stage, chain)
        for chain in structure_chains(segments)
    ]
    arrays = [[] for _ in range(4)]
    for trace in traces:
        for values, part in zip(arrays, trace):
            if values:
                values.append(np.nan)
            values.extend(part)
    return tuple(np.asarray(values, float) for values in arrays)


def beam_profile_tags(model):
    """``(tag, label)`` for liners and piles (beam members), in display order."""
    from ..editing import structure_label

    tags = []
    for tag, kind in model.structure_tags().items():
        if kind != "beam":
            continue
        tags.append((tag, structure_label(model, tag)))
    return tags


class StructureDiagram(QWidget):
    """Force diagram drawn on the structure itself, perpendicular to its axis."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments, self.component, self.unit = [], 0, ""
        self.setMinimumSize(420, 420)

    def set_data(self, segments, component, unit):
        self.segments, self.component, self.unit = segments, component, unit
        self.update()

    def extremes(self):
        values = [
            (float(seg.forces[k, self.component]), seg.a if k == 0 else seg.b)
            for seg in self.segments
            for k in (0, 1)
        ]
        if not values:
            return None
        return min(values, key=lambda v: v[0]), max(values, key=lambda v: v[0])

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        if not self.segments:
            p.setPen(QColor("#526677"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No active element in this stage")
            return
        pts = np.array([pt for seg in self.segments for pt in (seg.a, seg.b)], float)
        lo, hi = pts.min(0), pts.max(0)
        extent = max(float(np.ptp(pts, axis=0).max()), 1e-9)
        amplitude = diagram_amplitude(self.segments, self.component, extent)
        # World box including the diagram, then an equal-aspect map into the widget.
        lo, hi = lo - 0.3 * extent, hi + 0.3 * extent
        margin = 30
        scale = min(
            (self.width() - 2 * margin) / (hi[0] - lo[0]),
            (self.height() - 2 * margin) / (hi[1] - lo[1]),
        )
        cx, cy = (lo + hi) / 2

        def screen(xy):
            return QPointF(
                self.width() / 2 + (xy[0] - cx) * scale, self.height() / 2 - (xy[1] - cy) * scale
            )

        p.setPen(QPen(QColor("#213547"), 3))
        for seg in self.segments:
            p.drawLine(screen(seg.a), screen(seg.b))
        path = QPainterPath()
        for chain in structure_chains(self.segments):
            line = force_diagram_line(chain, self.component, amplitude)
            for i, (xy, _value) in enumerate(line):
                pt = screen(xy)
                path.moveTo(pt) if i == 0 else path.lineTo(pt)
        p.setPen(QPen(QColor("#156798"), 2.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        ext = self.extremes()
        p.setPen(QColor("#213547"))
        for label, (value, where) in zip(("min", "max"), ext):
            at = screen(where)
            p.drawEllipse(at, 3, 3)
            p.drawText(at + QPointF(6, -6), f"{label} {value:.4g} {self.unit}")


class StructureForceDialog(QDialog):
    """Plaxis-style section forces of one pile/liner/anchor, on the structure and along s."""

    def __init__(self, result, stage_index, tag, parent=None):
        super().__init__(parent)
        from ..editing import structure_label

        self.solve_result, self.tag = result, tag
        self.setWindowTitle(f"Section forces · {structure_label(result.model, tag)}")
        self.resize(980, 680)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.stage = QComboBox()
        snapshots = [result.initial, *result.stages]
        for i, st in enumerate(snapshots):
            self.stage.addItem(st.name, i)
        controls.addWidget(QLabel("Stage"))
        controls.addWidget(self.stage, 1)
        self.component = QComboBox()
        controls.addWidget(QLabel("Section force"))
        controls.addWidget(self.component, 1)
        layout.addLayout(controls)
        self.tabs = QTabWidget()
        self.diagram = StructureDiagram()
        self.trace = TracePlot()
        self.tabs.addTab(self.diagram, "On the structure")
        self.tabs.addTab(self.trace, "Along the length")
        self.disp_plots = [TracePlot(title, "m") for title in ("|u|", "ux", "uy")]
        disp_page = QWidget()
        disp_layout = QVBoxLayout(disp_page)
        disp_layout.setContentsMargins(0, 0, 0, 0)
        for plot in self.disp_plots:
            disp_layout.addWidget(plot, 1)
        self.tabs.addTab(disp_page, "Displacement")
        layout.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch(1)
        for title, slot in [("Chart PNG", self.export_image), ("Close", self.accept)]:
            button = QPushButton(title)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.kind, self.segments = "beam", []
        self.stage.currentIndexChanged.connect(self.refresh)
        self.component.currentIndexChanged.connect(self.draw)
        shown = max(0, min(stage_index, len(snapshots) - 1))
        self.stage.setCurrentIndex(shown)
        self.refresh()

    def _has_forces(self, index: int) -> bool:
        snapshots = [self.solve_result.initial, *self.solve_result.stages]
        if not 0 <= index < len(snapshots):
            return False
        try:
            _, segments = structure_segments(self.solve_result, snapshots[index], self.tag)
        except Exception:
            return False
        return any(np.isfinite(seg.forces).any() for seg in segments)

    def refresh(self, *_):
        i = self.stage.currentData() or 0
        st = self.solve_result.initial if i == 0 else self.solve_result.stages[i - 1]
        try:
            self.kind, self.segments = structure_segments(self.solve_result, st, self.tag)
        except Exception as exc:
            self.kind, self.segments = "beam", []
            self.status.setText(str(exc))
        current = self.component.currentIndex()
        self.component.blockSignals(True)
        self.component.clear()
        for _, title, unit in FORCE_COMPONENTS[self.kind]:
            self.component.addItem(f"{title} ({unit})")
        self.component.setCurrentIndex(max(0, min(current, self.component.count() - 1)))
        self.component.blockSignals(False)
        self.draw()

    def draw(self, *_):
        items = FORCE_COMPONENTS[self.kind]
        k = max(0, min(self.component.currentIndex(), len(items) - 1))
        key, title, unit = items[k]
        self.diagram.set_data(self.segments, k, unit)
        s, values = force_trace(self.segments, k)
        self.trace.set_data(s, values, title, unit)
        i = self.stage.currentData() or 0
        st = self.solve_result.initial if i == 0 else self.solve_result.stages[i - 1]
        ds, umag, ux, uy = chain_end_displacements(self.solve_result, st, self.segments)
        for plot, y, name in zip(self.disp_plots, (umag, ux, uy), ("|u|", "ux", "uy")):
            plot.set_data(ds, y, name, "m")
        ext = self.diagram.extremes()
        if ext is None:
            self.status.setText("Structure is inactive in this stage; no section force.")
            return
        (vmin, pmin), (vmax, pmax) = ext
        ranges = []
        for j, (name, _, component_unit) in enumerate(FORCE_COMPONENTS[self.kind]):
            col = np.array([seg.forces[:, j] for seg in self.segments], float)
            ranges.append(f"{name} [{np.nanmin(col):.4g}, {np.nanmax(col):.4g}] {component_unit}")
        self.status.setText(
            f"{key}: min {vmin:.5g} {unit} @ ({pmin[0]:.3g}, {pmin[1]:.3g}) m · "
            f"max {vmax:.5g} {unit} @ ({pmax[0]:.3g}, {pmax[1]:.3g}) m · "
            + " · ".join(ranges)
            + f" · {len(self.segments)} elements · N tension (+)"
        )

    def export_image(self):
        path, _ = QFileDialog.getSaveFileName(self, "Section force", "section.png", "PNG (*.png)")
        if path and not self.tabs.currentWidget().grab().save(path, "PNG"):
            self.status.setText("PNG could not be saved.")


class StructureDisplacementDialog(QDialog):
    """Displacement along tunnel lining and piles, as line charts vs path length."""

    def __init__(self, result, stage_index, parent=None):
        super().__init__(parent)
        self.solve_result = result
        self.setWindowTitle("Displacement · tunnel / pile")
        self.resize(920, 640)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.stage = QComboBox()
        snapshots = [result.initial, *result.stages]
        for i, st in enumerate(snapshots):
            self.stage.addItem(st.name, i)
        self.tag = QComboBox()
        for tag, label in beam_profile_tags(result.model):
            self.tag.addItem(label, tag)
        controls.addWidget(QLabel("Stage"))
        controls.addWidget(self.stage, 1)
        controls.addWidget(QLabel("Structure"))
        controls.addWidget(self.tag, 1)
        layout.addLayout(controls)
        note = QLabel(
            "Nodal displacement along the lining (around the tunnel) and the pile. "
            "The canvas keeps only the colour map; the numbers are on this chart."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.plots = [TracePlot(title, "m") for title in ("|u|", "ux", "uy")]
        for plot in self.plots:
            layout.addWidget(plot, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        shown = max(0, min(stage_index, len(snapshots) - 1))
        self.stage.setCurrentIndex(shown)
        self.stage.currentIndexChanged.connect(self.draw)
        self.tag.currentIndexChanged.connect(self.draw)
        self.draw()

    def draw(self, *_):
        tag = self.tag.currentData()
        if not tag:
            for plot in self.plots:
                plot.set_data([], [])
            self.status.setText("No lining or pile.")
            return
        i = self.stage.currentData() or 0
        st = self.solve_result.initial if i == 0 else self.solve_result.stages[i - 1]
        try:
            _kind, segments = structure_segments(self.solve_result, st, tag)
        except Exception as exc:
            for plot in self.plots:
                plot.set_data([], [])
            self.status.setText(str(exc))
            return
        s, umag, ux, uy = chain_end_displacements(self.solve_result, st, segments)
        for plot, y, name in zip(self.plots, (umag, ux, uy), ("|u|", "ux", "uy")):
            plot.set_data(s, y, name, "m")
        finite = np.isfinite(umag)
        if not finite.any():
            self.status.setText("The structure is inactive in this stage; no displacement.")
            return
        imin, imax = int(np.nanargmin(umag)), int(np.nanargmax(umag))
        self.status.setText(
            f"|u| min {umag[imin]:.5g} m @ s={s[imin]:.4g} m · "
            f"max {umag[imax]:.5g} m @ s={s[imax]:.4g} m · "
            f"{len(segments)} elements"
        )
