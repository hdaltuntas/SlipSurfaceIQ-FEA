"""Interactive CAD canvas: drawing, snapping, selection and overlays.

Extracted from :mod:`slipsurface.fe2d.gui.cad` so the dialog controller and the
scene renderer can evolve (and be tested) independently.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView

from ..cad.geometry import snap_point


class CadCanvas(QGraphicsView):
    point_added = Signal(object)
    finish_requested = Signal()
    cancelled = Signal()
    cursor_changed = Signal(str)
    mouse_world = Signal(float, float)
    entity_selected = Signal(int)
    entity_activated = Signal(int)
    context_requested = Signal(int, str, object)
    vertex_moved = Signal(object, object)
    bolt_range_selected = Signal(str, object)
    fixity_edge_selected = Signal(str, object)
    fixity_vertex_selected = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor("#f4f8fb"))
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        # Keep the drawing centred when the workspace resizes (dock/notice/panels toggling).
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        from .bolt_drag import BoltDrag

        self.bolt_drag = BoltDrag(self)
        self.entities = ()
        self.pending = []
        self.drawing = False
        self.grid = 0.5
        self.snapping = True
        self.object_snapping = True
        self.ortho = False
        self.grid_visible = True
        self.edge_labels = False
        self.preview = None
        self._pan_position = None
        self._press_position = None
        self._drag_vertex = None
        self._auto_fit = False
        self.fixity_pick_enabled = False
        self.placement = None  # outline (relative) of a tunnel being placed by a click
        self.rectangle = False
        self.circle = False
        self.supports = {}
        self.stage_materials = {}
        self.material_colors = {}
        self.hidden_entities = set()
        self.fixity_rules = {}
        self.point_fixities = ()
        self.mesh_refinements = ()
        self._region_labels = []
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._apply_auto_fit)
        self.setSceneRect(-4, -12, 28, 18)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)

    def set_drawing(self, enabled):
        self.drawing = enabled
        self.preview = None
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def set_grid_visible(self, visible):
        self.grid_visible = visible
        self.viewport().update()

    def redraw(self, entities, pending=(), selected=None):
        self.entities, self.pending = entities, list(pending)
        self.scene().clear()
        self._region_labels = []
        shapes = {e.name: e.shape() for e in entities if e.kind != "line"}
        region_palette = ("#65b4c8", "#e2b878", "#82c39b", "#b39ddb", "#e5989b", "#80cbc4")
        for e in entities:
            if e.name in self.hidden_entities:
                continue
            path = QPainterPath(QPointF(e.points[0][0], -e.points[0][1]))
            for x, y in e.points[1:]:
                path.lineTo(x, -y)
            if e.kind != "line":
                path.closeSubpath()
            support = self.supports.get(e.name)
            color = {"pile": "#8455b6", "liner": "#b56324", "bolt": "#218764"}.get(
                support, "#24718d"
            )
            pen = QPen(QColor("#ed8c24" if e.name == selected else color))
            pen.setWidthF(3 if support or e.name == selected else 1)
            pen.setCosmetic(True)
            fill_hex = (
                "#ffffff"
                if e.kind == "hole"
                else region_palette[(max(int(e.region), 1) - 1) % len(region_palette)]
            )
            if e.kind == "region" and e.region in self.stage_materials:
                material = self.stage_materials[e.region]
                fill_hex = self.material_colors.get(material, "#ffffff")
            brush = QColor(fill_hex)
            excavated = e.region in self.stage_materials and self.stage_materials[e.region] is None
            brush.setAlpha(85 if e.kind == "region" and not excavated else 255)
            item = self.scene().addPath(path, pen)
            if e.kind != "line":
                item.setBrush(brush)
            item.setZValue(-e.shape().area if e.kind != "line" else 1)
            if e.kind == "region":
                visible = shapes[e.name]
                # A tunnel/halo must not put every containing region's label at
                # the same centre. Place the label in the remaining material.
                for name, shape in shapes.items():
                    if name != e.name and shapes[e.name].contains(shape):
                        visible = visible.difference(shape)
                rep = (visible if not visible.is_empty else shapes[e.name]).representative_point()
                label = f"{e.name} (B{e.region})"
                if e.region in self.stage_materials:
                    label += "\n" + (self.stage_materials[e.region] or "Excavated")
                tag_lbl = self.scene().addSimpleText(label)
                tag_lbl.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                tag_lbl.setPos(float(rep.x), float(-rep.y))
                tag_lbl.setBrush(QColor("#1e3a4c"))
                tag_lbl.setZValue(1.5)
                self._region_labels.append((tag_lbl, QPointF(float(rep.x), float(-rep.y))))
            for name, (a, b) in zip(e.edge_names(), e.segments()) if self.edge_labels else []:
                mid = (np.asarray(a) + b) / 2
                label = self.scene().addSimpleText(name)
                label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                label.setPos(float(mid[0]), float(-mid[1]))
                label.setBrush(QColor("#34566a"))
                label.setZValue(2)
        for rule in self.point_fixities:
            if not (rule["ux"] or rule["uy"]):
                continue
            glyph = self.scene().addSimpleText(
                "XY" if rule["ux"] and rule["uy"]
                else "X" if rule["ux"] else "Y"
            )
            glyph.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            glyph.setBrush(QColor("#b42331"))
            glyph.setPos(float(rule["x"]), -float(rule["y"]))
            glyph.setZValue(5)
            glyph.setToolTip("CAD vertex restraint")
        # Keep direct-pick restraint symbols visible after each CAD redraw.
        for entity in entities:
            if entity.name in self.hidden_entities:
                continue
            for edge, (start, end) in zip(entity.edge_names(), entity.segments()):
                ux, uy = self.fixity_rules.get(edge, (False, False))
                if not (ux or uy):
                    continue
                midpoint = (np.asarray(start, dtype=float) +
                            np.asarray(end, dtype=float)) / 2
                label = self.scene().addSimpleText("XY" if ux and uy else "X" if ux else "Y")
                label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                label.setBrush(QColor("#a32d26" if ux and uy else "#156798"))
                label.setPos(float(midpoint[0]), float(-midpoint[1]))
                label.setZValue(4)
                label.setToolTip(f"{edge}: ux={ux}, uy={uy}")
        # Dashed local mesh sizing zones show the actual persisted CAD parameters.
        for zone in self.mesh_refinements:
            cx, cy, radius = (float(zone[k]) for k in ("x", "y", "radius"))
            outline = self.scene().addEllipse(
                cx - radius, -cy - radius, 2 * radius, 2 * radius,
                QPen(QColor("#8b5cf6"), 0, Qt.PenStyle.DashLine),
            )
            outline.setZValue(2.8)
            outline.setToolTip(f"Local target h = {zone['h']:g} m")
        if pending:
            path = QPainterPath(QPointF(*[pending[0][0], -pending[0][1]]))
            for x, y in pending[1:]:
                path.lineTo(x, -y)
            pen = QPen(QColor("#e07b19"), 2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            self.scene().addPath(path, pen).setZValue(3)
            for x, y in pending:
                dot = self.scene().addEllipse(-3, -3, 6, 6, pen, QColor("#e07b19"))
                dot.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                dot.setPos(x, -y)
                dot.setZValue(4)
        # Expand, never auto-zoom on each click (keeps drafting coordinates stable).
        rect = self.scene().itemsBoundingRect()
        size = max(rect.width(), rect.height(), 10.0)
        self.setSceneRect(self.sceneRect().united(rect.adjusted(-size, -size, size, size)))
        self._layout_region_labels()

    def _layout_region_labels(self):
        """Keep fixed-size material labels legible at the current zoom."""
        occupied = []
        for label, anchor in self._region_labels:
            rect = QRectF(QPointF(self.mapFromScene(anchor)), label.boundingRect().size())
            while any(rect.adjusted(-3, -2, 3, 2).intersects(other) for other in occupied):
                rect.translate(0, rect.height() + 4)
            label.setPos(self.mapToScene(round(rect.x()), round(rect.y())))
            occupied.append(rect)

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        step = self.grid
        if not self.grid_visible or step <= 0:
            return
        while step * abs(self.transform().m11()) < 18:
            step *= 2
        if rect.width() / step + rect.height() / step > 1500:
            return
        painter.setPen(QPen(QColor("#dfe9ee"), 0))
        for x in np.arange(np.floor(rect.left() / step) * step, rect.right(), step):
            painter.drawLine(QPointF(float(x), rect.top()), QPointF(float(x), rect.bottom()))
        for y in np.arange(np.floor(rect.top() / step) * step, rect.bottom(), step):
            painter.drawLine(QPointF(rect.left(), float(y)), QPointF(rect.right(), float(y)))

    def fit_drawing(self):
        # Stay fitted through layout changes (stale size of a hidden page, docks, panels)
        # until the user zooms or pans.
        self._auto_fit = True
        if self.isVisible() and self.viewport().width() > 1:
            self._apply_fit()

    def _apply_fit(self):
        points = [p for e in self.entities for p in e.points]
        if points:
            p = np.asarray(points)
            x0, y0 = p.min(axis=0)
            x1, y1 = p.max(axis=0)
            margin = max(x1 - x0, y1 - y0, 1) * 0.12
            rect = QRectF(x0 - margin, -y1 - margin, x1 - x0 + 2 * margin, y1 - y0 + 2 * margin)
        else:
            rect = QRectF(-2, -8, 16, 10)
        # Generous, square panning room so any point can be brought to the view centre.
        room = max(rect.width(), rect.height()) * 20
        self.setSceneRect(rect.adjusted(-room, -room, room, room))
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self.centerOn(rect.center())
        self._layout_region_labels()

    def _apply_auto_fit(self):
        if self._auto_fit:
            self._apply_fit()

    def showEvent(self, event):
        super().showEvent(event)
        if self._auto_fit:
            self._fit_timer.start(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._auto_fit and self.isVisible():
            self._apply_fit()
        else:
            self._layout_region_labels()

    def _tolerance(self, pixels):
        return pixels / max(abs(self.transform().m11()), 1e-12)

    def hit_entity(self, position):
        """Index of the entity under ``position`` (edges before interiors), or -1."""
        from shapely.geometry import Point

        p = self.mapToScene(position)
        point = Point(p.x(), -p.y())
        tolerance = self._tolerance(8)
        hits = []
        for index, entity in enumerate(self.entities):
            if entity.name in self.hidden_entities:
                continue
            shape = entity.shape()
            boundary = shape if entity.kind == "line" else shape.boundary
            distance = boundary.distance(point)
            if distance <= tolerance:
                hits.append((0, distance, index))
            elif entity.kind != "line" and shape.covers(point):
                hits.append((1, shape.area, index))
        return min(hits)[2] if hits else -1

    def hit_edge(self, position, index):
        """Name of the edge of entity ``index`` nearest to ``position`` within 8 px."""
        if not 0 <= index < len(self.entities):
            return ""
        p = self.mapToScene(position)
        q = np.array([p.x(), -p.y()])
        best, name = self._tolerance(8), ""
        entity = self.entities[index]
        for edge, (a, b) in zip(entity.edge_names(), entity.segments()):
            a, b = np.asarray(a, float), np.asarray(b, float)
            d = b - a
            t = np.clip(np.dot(q - a, d) / max(np.dot(d, d), 1e-30), 0, 1)
            dist = float(np.linalg.norm(a + t * d - q))
            if dist <= best:
                best, name = dist, edge
        return name

    def hit_vertex(self, position):
        p = self.mapToScene(position)
        q = np.array([p.x(), -p.y()])
        best, found = self._tolerance(7), None
        for entity in self.entities:
            if entity.name in self.hidden_entities:
                continue
            for vertex in entity.points:
                dist = float(np.linalg.norm(np.asarray(vertex) - q))
                if dist <= best:
                    best, found = dist, tuple(vertex)
        return found

    def _vertex_neighbours(self, vertex):
        pairs = []
        for entity in self.entities:
            if entity.name in self.hidden_entities:
                continue
            pts = list(entity.points)
            for i, v in enumerate(pts):
                if tuple(v) != vertex:
                    continue
                closed = entity.kind != "line"
                if i > 0 or closed:
                    pairs.append(pts[i - 1])
                if i + 1 < len(pts) or closed:
                    pairs.append(pts[(i + 1) % len(pts)])
        return pairs

    def mapped_point(self, position):
        p = self.mapToScene(position)
        q = (p.x(), -p.y())
        if self.snapping or self.object_snapping:
            tolerance = 10 / max(abs(self.transform().m11()), 1e-12)
            q, mode = snap_point(
                q,
                self.entities if self.object_snapping else (),
                tolerance,
                self.grid if self.snapping else 0.0,
            )
            # Current draft endpoints also snap without creating a temporary polygon.
            if self.pending and self.object_snapping:
                d = np.linalg.norm(np.asarray(self.pending) - q, axis=1)
                if d.min() < tolerance:
                    q, mode = self.pending[int(d.argmin())], "Drawing point"
        else:
            mode = "Free"
        if self.ortho and self.pending:
            last = np.asarray(self.pending[-1])
            d = np.asarray(q) - last
            q = (last[0] + d[0], last[1]) if abs(d[0]) >= abs(d[1]) else (last[0], last[1] + d[1])
            mode = "ORTHO"
        return q, mode

    def command(self, text: str):
        """Coordinate entry from the command box; only while drawing."""
        if not self.drawing or not text.strip():
            return False
        from .tools import parse_coordinate

        last = tuple(self.pending[-1]) if self.pending else None
        try:
            q = parse_coordinate(text, last)
        except (ValueError, OverflowError):
            return False
        if q is None or not np.isfinite(q).all():
            return False
        self.point_added.emit(tuple(float(v) for v in q))
        return True

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        painter.save()
        painter.resetTransform()
        origin = QPointF(30, self.viewport().height() - 28)
        painter.setPen(QPen(QColor("#557287"), 1))
        painter.drawLine(origin, origin + QPointF(38, 0))
        painter.drawLine(origin, origin + QPointF(0, -38))
        painter.drawText(origin + QPointF(42, 4), "X")
        painter.drawText(origin + QPointF(-4, -44), "Y")
        painter.drawText(QPointF(14, 22), "XY · metres")
        painter.restore()
        self.bolt_drag.paint(painter)
        if self._drag_vertex is not None:
            old, new, neighbours = self._drag_vertex
            pen = QPen(QColor("#ed8c24"), 2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            for x, y in neighbours:
                painter.drawLine(QPointF(x, -y), QPointF(new[0], -new[1]))
            radius = self._tolerance(5)
            painter.drawRect(QRectF(new[0] - radius, -new[1] - radius, 2 * radius, 2 * radius))
        if self.drawing and self.preview is not None:
            x, y = self.preview
            pen = QPen(QColor("#b65f00"), 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            if self.pending:
                a, b = self.pending[-1]
                if self.circle:
                    radius = float(np.hypot(x - a, y - b))
                    painter.drawEllipse(QPointF(a, -b), radius, radius)
                elif self.rectangle:
                    painter.drawRect(QRectF(QPointF(a, -b), QPointF(x, -y)).normalized())
                else:
                    painter.drawLine(QPointF(a, -b), QPointF(x, -y))
            radius = 5 / max(abs(self.transform().m11()), 1e-12)
            painter.drawRect(QRectF(x - radius, -y - radius, 2 * radius, 2 * radius))
            if self.placement is not None:
                pen = QPen(QColor("#b56324"), 2, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawPolygon(
                    QPolygonF([QPointF(x + u, -(y + v)) for u, v in self.placement])
                )

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if self.bolt_drag.enabled and self._pan_position is None:
            self.bolt_drag.move(position)
            event.accept()
            return
        if self._pan_position is not None:
            delta = position - self._pan_position
            self._pan_position = position
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        if (
            self._press_position is not None
            and (position - self._press_position).manhattanLength() > 4
        ):
            # Left-drag on empty space or an object pans, like the middle button.
            self._pan_position = self._press_position
            self._press_position = None
            self._auto_fit = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.mouseMoveEvent(event)
            return
        q, mode = self.mapped_point(position)
        if self._drag_vertex is not None:
            self._drag_vertex = (self._drag_vertex[0], q, self._drag_vertex[2])
        self.preview = q
        self.mouse_world.emit(*q)
        self.cursor_changed.emit(f"x={q[0]:.4f} m   y={q[1]:.4f} m   · {mode}")
        self.viewport().update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_position = event.position().toPoint()
            self._auto_fit = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        elif self.fixity_pick_enabled and event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            vertex = self.hit_vertex(position)
            if vertex is not None:
                self.fixity_vertex_selected.emit(vertex, self.mapToGlobal(position))
            else:
                index = self.hit_entity(position)
                edge = self.hit_edge(position, index)
                if edge:
                    self.fixity_edge_selected.emit(edge, self.mapToGlobal(position))
            event.accept()
        elif self.bolt_drag.enabled and event.button() == Qt.MouseButton.LeftButton:
            self.bolt_drag.press(event.position().toPoint())
            event.accept()
        elif self.drawing and event.button() == Qt.MouseButton.LeftButton:
            q, _ = self.mapped_point(event.position().toPoint())
            self.point_added.emit(q)
            event.accept()
        elif self.drawing and event.button() == Qt.MouseButton.RightButton:
            self.finish_requested.emit()
            event.accept()
        elif event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            vertex = self.hit_vertex(position)
            if vertex is not None:
                self._drag_vertex = (vertex, vertex, self._vertex_neighbours(vertex))
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self._press_position = position
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        button = event.button()
        if button in (Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton) and (
            self._pan_position is not None
        ):
            self._pan_position = None
            self.setCursor(
                Qt.CursorShape.CrossCursor
                if self.drawing or self.bolt_drag.enabled else Qt.CursorShape.ArrowCursor
            )
            event.accept()
        elif button == Qt.MouseButton.LeftButton and self.bolt_drag.enabled:
            self.bolt_drag.release(event.position().toPoint())
            event.accept()
        elif button == Qt.MouseButton.LeftButton and self._drag_vertex is not None:
            old, new, _ = self._drag_vertex
            self._drag_vertex = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if tuple(new) != tuple(old):
                self.vertex_moved.emit(tuple(old), tuple(new))
            else:
                self.entity_selected.emit(self.hit_entity(event.position().toPoint()))
            self.viewport().update()
            event.accept()
        elif button == Qt.MouseButton.LeftButton and self._press_position is not None:
            self._press_position = None
            self.entity_selected.emit(self.hit_entity(event.position().toPoint()))
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
        elif self.bolt_drag.enabled:
            event.accept()
        elif self.drawing:
            self.finish_requested.emit()
        else:
            self._press_position = None
            self.entity_activated.emit(self.hit_entity(event.position().toPoint()))
        event.accept()

    def contextMenuEvent(self, event):
        if self.drawing or self.bolt_drag.enabled:
            event.accept()
            return
        index = self.hit_entity(event.pos())
        self.context_requested.emit(index, self.hit_edge(event.pos(), index), event.globalPos())
        event.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.drawing:
            self.finish_requested.emit()
        elif event.key() == Qt.Key.Key_Escape and (self.drawing or self.bolt_drag.enabled):
            self.cancelled.emit()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self._auto_fit = False
        if 1e-4 < abs(self.transform().m11()) * factor < 1e6:
            self.scale(factor, factor)
            self._layout_region_labels()
