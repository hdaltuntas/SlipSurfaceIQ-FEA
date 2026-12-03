"""Project schedule and picked-region assignment forms."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import api
from ..editing import (
    region_label,
    set_region_stage_state,
    stage_active_structures,
    stage_region_material,
    sync_stage_geometry,
    validate_edit,
)
from .form_helpers import EditorDialog, table


class ProjectPropertiesDialog(EditorDialog):
    def __init__(self, names, parent=None, model=None):
        super().__init__("Project properties", parent)
        self.resize(1050 if model is not None else 540, 690 if model is not None else 460)
        self._initial_model = model
        self._syncing = False
        self.stage_editor = None
        tabs = QTabWidget()
        self.tabs = tabs
        properties_page = QWidget()
        properties_layout = QVBoxLayout(properties_page)
        self._names = list(names) if model is not None else (list(names) or ["Stage 1"])
        self.count = QSpinBox()
        min_stages = 0 if model is not None else 1
        self.count.setRange(min_stages, max(1000, len(self._names)))
        self.count.setValue(len(self._names))
        form = QFormLayout()
        form.addRow("Construction stages (excluding Initial)", self.count)
        properties_layout.addLayout(form)
        self.names = table(["Stage name"])
        self.names.verticalHeader().setMinimumWidth(32)
        properties_layout.addWidget(self.names)
        note = QLabel(
            "0. Initial is always present. Reducing the count removes stages from the end. "
            "Existing stage settings are kept; added stages copy the preceding stage "
            "with full load release. Use Stages for loads, supports and relaxation."
        )
        note.setWordWrap(True)
        properties_layout.addWidget(note)
        tabs.addTab(properties_page, "Model properties")
        if model is not None:
            from .stage_editor import StageDialog

            self.stage_editor = StageDialog(model, self)
            # The stage editor is an embedded widget; the parent dialog owns Apply/Cancel.
            # Keep stage_editor.status visible so validation errors on the Stages tab are shown.
            self.stage_editor.setWindowFlags(Qt.WindowType.Widget)
            for box in self.stage_editor.findChildren(QDialogButtonBox):
                box.hide()
            tabs.addTab(self.stage_editor, "Stages")
        self.root.addWidget(tabs, 1)
        self._syncing = True
        self._resize_names(len(self._names))
        self._syncing = False
        self.count.valueChanged.connect(self._resize_names)
        self.names.itemChanged.connect(self._on_name_item_changed)
        if self.stage_editor is not None:
            self.stage_editor.stages_changed.connect(self._sync_from_stage_editor)
        self.finish_layout(self.apply)

    def _resize_names(self, count):
        for i in range(self.names.rowCount()):
            item = self.names.item(i, 0)
            if item is not None:
                if i < len(self._names):
                    self._names[i] = item.text()
                else:
                    self._names.append(item.text())
        while len(self._names) < count:
            n = len(self._names) + 1
            while f"Stage {n}" in self._names:
                n += 1
            self._names.append(f"Stage {n}")
        self.names.blockSignals(True)
        self.names.setRowCount(count)
        for i in range(count):
            self.names.setItem(i, 0, QTableWidgetItem(self._names[i]))
        self.names.setVerticalHeaderLabels([str(i + 1) for i in range(count)])
        self.names.blockSignals(False)
        if self.stage_editor is not None and not self._syncing:
            self._sync_to_stage_editor()

    def _on_name_item_changed(self, item):
        if self._syncing or item.column() != 0:
            return
        row = item.row()
        text = item.text()
        while len(self._names) <= row:
            self._names.append("")
        self._names[row] = text
        if self.stage_editor is not None and 0 <= row < self.stage_editor.table.rowCount():
            self._syncing = True
            try:
                self.stage_editor.table.blockSignals(True)
                cell = self.stage_editor.table.item(row, 0)
                if cell is not None:
                    cell.setText(text)
                self.stage_editor.table.blockSignals(False)
                if row < len(self.stage_editor.items):
                    self.stage_editor.items[row] = replace(
                        self.stage_editor.items[row], name=text.strip()
                    )
                self.stage_editor.update_timeline()
            finally:
                self._syncing = False

    def _sync_to_stage_editor(self):
        if self.stage_editor is None:
            return
        try:
            items = self.stage_editor.read_stages()
        except Exception:
            items = list(self.stage_editor.items)
        names = [self.names.item(i, 0).text().strip() for i in range(self.names.rowCount())]
        resized = [replace(s, name=n) for s, n in zip(items, names)]
        model = self.stage_editor.model
        for name in names[len(resized) :]:
            previous = (
                resized[-1]
                if resized
                else api.Stage(
                    name,
                    active_regions=model.initial.active_regions,
                    active_structures=stage_active_structures(model, 0),
                    water=model.initial.water,
                )
            )
            resized.append(replace(previous, name=name, load_split=1.0, reset_displacements=False))
        self._syncing = True
        try:
            selected = self.stage_editor.table.currentRow()
            self.stage_editor.items = resized
            self.stage_editor.refresh(max(0, selected))
        finally:
            self._syncing = False

    def _sync_from_stage_editor(self):
        if self._syncing or self.stage_editor is None:
            return
        table_widget = self.stage_editor.table
        names = [
            table_widget.item(i, 0).text()
            for i in range(table_widget.rowCount())
            if table_widget.item(i, 0) is not None
        ]
        self._syncing = True
        try:
            self._names = list(names)
            self.count.blockSignals(True)
            if len(names) > self.count.maximum():
                self.count.setMaximum(len(names))
            self.count.setValue(len(names))
            self.count.blockSignals(False)
            self.names.blockSignals(True)
            self.names.setRowCount(len(names))
            for i, name in enumerate(names):
                self.names.setItem(i, 0, QTableWidgetItem(name))
            self.names.setVerticalHeaderLabels([str(i + 1) for i in range(len(names))])
            self.names.blockSignals(False)
        finally:
            self._syncing = False

    def apply(self):
        if self.stage_editor is not None:
            if not self.stage_editor.sync():
                detail = self.stage_editor.status.text().strip()
                self.error(detail or "Check the values on the Stages tab before applying.")
                return
            names = [s.name for s in self.stage_editor.items]
            if any(not name for name in names) or len(set(names)) != len(names):
                self.error("Stage names must be non-empty and unique.")
                return
            try:
                candidate = sync_stage_geometry(
                    self._initial_model.stages,
                    replace(self.stage_editor.model, stages=list(self.stage_editor.items)),
                )
                self.updated_model = validate_edit(candidate)
            except Exception as exc:
                self.error(exc)
                return
            self.updated = names
            self.accept()
            return
        names = [self.names.item(i, 0).text().strip() for i in range(self.names.rowCount())]
        if any(not name for name in names) or len(set(names)) != len(names):
            self.error("Stage names must be non-empty and unique.")
            return
        self.updated = names
        self.accept()


class RegionStageDialog(EditorDialog):
    def __init__(self, model, stage_index, region, parent=None):
        super().__init__("Assign materials", parent)
        self.model, self.stage_index, self.region = model, stage_index, region
        self.resize(510, 230)
        name = "Initial" if stage_index == 0 else model.stages[stage_index - 1].name
        form = QFormLayout()
        form.addRow("Stage", QLabel(f"{stage_index}. {name}"))
        form.addRow("Region", QLabel(region_label(model, region)))
        self.material = QComboBox()
        self.material.addItem("Excavated (void)", None)
        for material in model.materials:
            self.material.addItem(material, material)
        self.material.setCurrentIndex(
            self.material.findData(stage_region_material(model, stage_index, region))
        )
        form.addRow("Material", self.material)
        self.root.addLayout(form)
        self.propagate = QCheckBox("Apply to this and all following stages")
        self.root.addWidget(self.propagate)
        note = QLabel(
            "Choose the intact or softened/disturbed material defined under Model > Materials. "
            "By default, only the selected stage changes. Results must be recalculated."
        )
        note.setWordWrap(True)
        self.root.addWidget(note)
        self.finish_layout(self.apply)

    def apply(self):
        try:
            self.updated = set_region_stage_state(
                self.model,
                self.stage_index,
                self.region,
                self.material.currentData(),
                propagate=self.propagate.isChecked(),
            )
        except Exception as exc:
            self.error(exc)
            return
        self.accept()


class DraftRegionStageDialog(EditorDialog):
    """Assign directly to a geometry region without generating a mesh."""

    def __init__(self, drawing, row, entity, model=None, parent=None):
        from PySide6.QtWidgets import QPushButton

        from ..cad.material_assignment import material_specs, region_state, stage_names

        super().__init__("Assign materials", parent)
        self.drawing, self.row, self.entity, self.model = drawing, row, entity, model
        self.materials = material_specs(drawing, model)
        form = QFormLayout()
        form.addRow("Stage", QLabel(stage_names(drawing)[row]))
        form.addRow("Region", QLabel(entity.name))
        self.material = QComboBox()
        self.populate(region_state(drawing, row, entity, model))
        form.addRow("Material", self.material)
        manage = QPushButton("Materials…")
        manage.clicked.connect(self.manage_materials)
        form.addRow(manage)
        self.root.addLayout(form)
        self.propagate = QCheckBox("Apply to this and all following stages")
        self.root.addWidget(self.propagate)
        note = QLabel(
            "Assignments are saved with the drawing and applied when the mesh is generated."
        )
        note.setWordWrap(True)
        self.root.addWidget(note)
        self.finish_layout(self.apply)

    def populate(self, selected):
        self.material.clear()
        self.material.addItem("Excavated (void)", None)
        for name in self.materials:
            self.material.addItem(name, name)
        self.material.setCurrentIndex(max(0, self.material.findData(selected)))

    def manage_materials(self):
        dialog = DraftMaterialDialog(self.materials, self)
        if dialog.exec() == dialog.DialogCode.Accepted:
            selected = self.material.currentData()
            self.materials = dialog.updated
            self.populate(selected)

    def apply(self):
        from dataclasses import replace

        from ..cad.material_assignment import assign_region, serialize_materials

        try:
            drawing = replace(self.drawing, material_library=serialize_materials(self.materials))
            self.updated = assign_region(
                drawing,
                self.row,
                self.entity,
                self.material.currentData(),
                self.propagate.isChecked(),
                self.model,
            )
        except Exception as exc:
            self.error(exc)
            return
        self.accept()


class DraftMaterialDialog(EditorDialog):
    """The same constitutive-material form used after meshing, with a draft catalogue."""

    def __init__(self, materials, parent=None):
        from PySide6.QtWidgets import QListWidget

        from .form_helpers import toolbar

        super().__init__("Materials", parent)
        self.materials = dict(materials)
        self.list = QListWidget()
        self.list.addItems(self.materials)
        self.root.addWidget(self.list)
        toolbar(self.root, [("New", self.add), ("Edit", self.edit)])
        self.finish_layout(self.apply)

    def add(self):
        self.edit_spec(None)

    def edit(self):
        item = self.list.currentItem()
        if item is not None:
            self.edit_spec(self.materials[item.text()])

    def edit_spec(self, spec):
        from ..fem.materials import build
        from .material_editor import MaterialSpecDialog

        dialog = MaterialSpecDialog(spec, self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        updated = dialog.updated
        try:
            build(updated)
            if spec is not None and updated.name != spec.name:
                raise ValueError(
                    "Keep the material name when editing; use New for another material."
                )
            if spec is None and updated.name in self.materials:
                raise ValueError("This material name already exists.")
        except Exception as exc:
            self.error(exc)
            return
        self.materials[updated.name] = updated
        self.list.clear()
        self.list.addItems(self.materials)

    def apply(self):
        self.updated = dict(self.materials)
        self.accept()
