from __future__ import annotations

import json
import tempfile
import traceback
import uuid
import zipfile
from pathlib import Path
from urllib import error, request

from PyQt5.QtCore import QThread, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qgis.core import QgsProject, QgsVectorLayer

from algorithm_adapter import (
    run_conflict_processing,
    run_full_pipeline,
    run_lake_fusion,
    run_matching_fusion,
    run_river_fusion,
    run_road_fusion,
)
from fusion_job_config import build_local_file_job


VECTOR_FILTER = "GeoPackage (*.gpkg);;Vector Files (*.gpkg *.shp *.geojson *.kml);;ShapeFile (*.shp);;All Files (*)"
CSV_FILTER = "CSV Files (*.csv);;All Files (*)"
RASTER_FILTER = "Raster Files (*.vrt *.tif *.tiff);;All Files (*)"

TOOL_OUTPUT_KEYS = {
    "full_pipeline": {"fused_output", "output_csv", "output_shp"},
    "matching_fusion": {"output"},
    "conflict_processing": {"output_csv", "output_shp"},
    "river": {"merged_output", "final_output"},
    "road": {"output"},
    "lake": {"output"},
}

TOOL_OPTIONAL_KEYS = {
    "full_pipeline": {"attribute_sources", "r_prob", "r_height", "source_priority_order", "allow_multi_source_chunk"},
    "matching_fusion": {"attribute_sources", "r_prob", "source_priority_order", "allow_multi_source_chunk"},
    "conflict_processing": {"r_height"},
    "river": set(),
    "road": set(),
    "lake": set(),
}


class FileInput(QWidget):
    def __init__(self, label: str, save: bool = False, file_filter: str = VECTOR_FILTER, parent=None):
        super().__init__(parent)
        self.label = label
        self.save = save
        self.is_path_input = True
        self.file_filter = file_filter

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(6)
        layout.setVerticalSpacing(4)

        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(label)
        self.browse_btn = QPushButton("浏览")
        self.layer_combo = QComboBox()
        self.use_layer_btn = QPushButton("使用图层")

        self.browse_btn.clicked.connect(self.browse)
        self.use_layer_btn.clicked.connect(self.use_selected_layer)

        layout.addWidget(self.path_edit, 0, 0)
        layout.addWidget(self.browse_btn, 0, 1)
        if not save:
            layout.addWidget(self.layer_combo, 1, 0)
            layout.addWidget(self.use_layer_btn, 1, 1)

        self.refresh_layers()

    def browse(self):
        if self.save:
            path, _ = QFileDialog.getSaveFileName(self, self.label, "", self.file_filter)
        else:
            path, _ = QFileDialog.getOpenFileName(self, self.label, "", self.file_filter)
        if path:
            self.path_edit.setText(path)

    def value(self) -> str:
        return self.path_edit.text().strip()

    def refresh_layers(self):
        if self.save:
            return
        current = self.layer_combo.currentData()
        self.layer_combo.clear()
        self.layer_combo.addItem("从已加载图层选择", "")
        for layer in QgsProject.instance().mapLayers().values():
            source = layer.source().split("|")[0]
            if source and Path(source).exists():
                self.layer_combo.addItem(layer.name(), source)
        if current:
            idx = self.layer_combo.findData(current)
            if idx >= 0:
                self.layer_combo.setCurrentIndex(idx)

    def use_selected_layer(self):
        source = self.layer_combo.currentData()
        if source:
            self.path_edit.setText(source)


class SelectInput(QWidget):
    def __init__(self, options: list[tuple[str, str]], default_value: str = "", parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        for label, value in options:
            self.combo.addItem(label, value)
        if default_value:
            idx = self.combo.findData(default_value)
            if idx >= 0:
                self.combo.setCurrentIndex(idx)
        layout.addWidget(self.combo)

    def value(self) -> str:
        return str(self.combo.currentData() or "").strip()

    def refresh_layers(self):
        return


class CheckInput(QWidget):
    def __init__(self, text: str, checked: bool = False, parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.check = QCheckBox(text)
        self.check.setChecked(bool(checked))
        layout.addWidget(self.check)
        layout.addStretch(1)

    def value(self) -> str:
        return "true" if self.check.isChecked() else "false"

    def refresh_layers(self):
        return


class TextInput(QWidget):
    def __init__(self, placeholder: str = "", default_value: str = "", parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.edit.setText(default_value)
        layout.addWidget(self.edit)

    def value(self) -> str:
        return self.edit.text().strip()

    def refresh_layers(self):
        return


class MultiLineInput(QWidget):
    def __init__(self, placeholder: str = "", default_value: str = "", parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QTextEdit()
        self.edit.setAcceptRichText(False)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setMinimumHeight(70)
        self.edit.setPlainText(default_value)
        layout.addWidget(self.edit)

    def value(self) -> str:
        return self.edit.toPlainText().strip()

    def refresh_layers(self):
        return


class NamedSourceListInput(QWidget):
    def __init__(self, title: str, file_filter: str = VECTOR_FILTER, default_prefix: str = "SRC", parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False
        self.title = title
        self.file_filter = file_filter
        self.default_prefix = default_prefix
        self._callbacks = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        top = QHBoxLayout()
        self.layer_combo = QComboBox()
        self.layer_combo.setMinimumWidth(220)
        self.add_layer_btn = QPushButton("加入图层")
        self.add_file_btn = QPushButton("加入文件")
        self.add_layer_btn.clicked.connect(self._add_selected_layer)
        self.add_file_btn.clicked.connect(self._add_files)
        top.addWidget(self.layer_combo, 1)
        top.addWidget(self.add_layer_btn)
        top.addWidget(self.add_file_btn)
        layout.addLayout(top)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["源名", "路径"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMinimumHeight(120)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.up_btn = QPushButton("上移")
        self.down_btn = QPushButton("下移")
        self.remove_btn = QPushButton("删除")
        self.clear_btn = QPushButton("清空")
        self.up_btn.clicked.connect(self._move_up)
        self.down_btn.clicked.connect(self._move_down)
        self.remove_btn.clicked.connect(self._remove_current)
        self.clear_btn.clicked.connect(self._clear_rows)
        bottom.addWidget(self.up_btn)
        bottom.addWidget(self.down_btn)
        bottom.addWidget(self.remove_btn)
        bottom.addWidget(self.clear_btn)
        bottom.addStretch(1)
        layout.addLayout(bottom)

        self.refresh_layers()

    def on_change(self, callback):
        if callback is not None:
            self._callbacks.append(callback)

    def value(self) -> str:
        lines = []
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            path_item = self.table.item(row, 1)
            name = (name_item.text() if name_item else "").strip().upper()
            path = (path_item.text() if path_item else "").strip()
            if not path:
                continue
            if not name:
                name = self._auto_name(path)
                self.table.blockSignals(True)
                self.table.setItem(row, 0, QTableWidgetItem(name))
                self.table.blockSignals(False)
            lines.append(f"{name}={path}")
        return "\n".join(lines)

    def refresh_layers(self):
        current = self.layer_combo.currentData()
        self.layer_combo.blockSignals(True)
        self.layer_combo.clear()
        self.layer_combo.addItem("从已加载图层选择", ("", ""))
        for layer in QgsProject.instance().mapLayers().values():
            source = layer.source().split("|")[0]
            if source and Path(source).exists():
                self.layer_combo.addItem(layer.name(), (layer.name(), source))
        if current:
            idx = self.layer_combo.findData(current)
            if idx >= 0:
                self.layer_combo.setCurrentIndex(idx)
        self.layer_combo.blockSignals(False)

    def _emit_change(self):
        for callback in self._callbacks:
            try:
                callback()
            except Exception:
                pass

    def _used_names(self) -> set[str]:
        names = set()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item:
                token = item.text().strip().upper()
                if token:
                    names.add(token)
        return names

    def _auto_name(self, path: str, preferred: str = "") -> str:
        raw = preferred.strip().upper() if preferred else ""
        if not raw:
            stem = Path(path).stem.upper()
            if "OSM" in stem:
                raw = "OSM"
            elif "GOOGLE" in stem or "_GG" in stem or stem.startswith("GG"):
                raw = "GG"
            elif "MICROSOFT" in stem or stem.startswith("MS"):
                raw = "MS"
            elif "OBM" in stem:
                raw = "OBM"
            else:
                raw = "".join(ch if ch.isalnum() else "_" for ch in stem).strip("_")
                if not raw:
                    raw = self.default_prefix
        used = self._used_names()
        if raw not in used:
            return raw
        idx = 2
        while f"{raw}_{idx}" in used:
            idx += 1
        return f"{raw}_{idx}"

    def _path_exists(self, path: str) -> bool:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 1)
            if item and item.text().strip() == path:
                return True
        return False

    def _append_source(self, name: str, path: str):
        if not path:
            return
        if self._path_exists(path):
            return
        source_name = self._auto_name(path, preferred=name)
        row = self.table.rowCount()
        self.table.blockSignals(True)
        self.table.insertRow(row)
        name_item = QTableWidgetItem(source_name)
        path_item = QTableWidgetItem(path)
        path_item.setFlags(path_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 0, name_item)
        self.table.setItem(row, 1, path_item)
        self.table.blockSignals(False)
        self.table.selectRow(row)
        self._emit_change()

    def _add_selected_layer(self):
        data = self.layer_combo.currentData()
        if not data:
            return
        layer_name, layer_path = data
        if layer_path:
            self._append_source(str(layer_name or ""), str(layer_path))

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, self.title, "", self.file_filter)
        for path in paths:
            if path:
                self._append_source("", path)

    def _move_up(self):
        row = self.table.currentRow()
        if row <= 0:
            return
        self._swap_rows(row, row - 1)
        self.table.selectRow(row - 1)
        self._emit_change()

    def _move_down(self):
        row = self.table.currentRow()
        if row < 0 or row >= self.table.rowCount() - 1:
            return
        self._swap_rows(row, row + 1)
        self.table.selectRow(row + 1)
        self._emit_change()

    def _swap_rows(self, row_a: int, row_b: int):
        if row_a == row_b:
            return
        values_a = [self.table.item(row_a, col).text() if self.table.item(row_a, col) else "" for col in range(2)]
        values_b = [self.table.item(row_b, col).text() if self.table.item(row_b, col) else "" for col in range(2)]
        self.table.blockSignals(True)
        for col, text in enumerate(values_b):
            item = QTableWidgetItem(text)
            if col == 1:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row_a, col, item)
        for col, text in enumerate(values_a):
            item = QTableWidgetItem(text)
            if col == 1:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row_b, col, item)
        self.table.blockSignals(False)

    def _remove_current(self):
        row = self.table.currentRow()
        if row < 0:
            return
        self.table.removeRow(row)
        self._emit_change()

    def _clear_rows(self):
        self.table.setRowCount(0)
        self._emit_change()

    def _on_item_changed(self, item):
        if item.column() != 0:
            return
        text = item.text().strip().upper()
        if not text:
            path_item = self.table.item(item.row(), 1)
            path = path_item.text().strip() if path_item else ""
            text = self._auto_name(path)
        text = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in text).strip("_") or self.default_prefix
        used = set()
        for row in range(self.table.rowCount()):
            if row == item.row():
                continue
            other = self.table.item(row, 0)
            if other:
                token = other.text().strip().upper()
                if token:
                    used.add(token)
        base = text
        idx = 2
        while text in used:
            text = f"{base}_{idx}"
            idx += 1
        if text != item.text():
            self.table.blockSignals(True)
            item.setText(text)
            self.table.blockSignals(False)
        self._emit_change()


class PriorityOrderInput(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.save = False
        self.is_path_input = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.list_widget = QListWidget()
        self.list_widget.setMinimumHeight(78)
        button_col = QVBoxLayout()
        button_col.setContentsMargins(0, 0, 0, 0)
        button_col.setSpacing(4)
        self.up_btn = QPushButton("上移")
        self.down_btn = QPushButton("下移")
        self.clear_btn = QPushButton("清空")
        self.up_btn.clicked.connect(self._move_up)
        self.down_btn.clicked.connect(self._move_down)
        self.clear_btn.clicked.connect(self.list_widget.clear)
        button_col.addWidget(self.up_btn)
        button_col.addWidget(self.down_btn)
        button_col.addWidget(self.clear_btn)
        button_col.addStretch(1)
        layout.addWidget(self.list_widget, 1)
        layout.addLayout(button_col)

    def set_candidates(self, names: list[str]):
        incoming = []
        seen = set()
        for item in names:
            token = str(item or "").strip().upper()
            if token and token not in seen:
                incoming.append(token)
                seen.add(token)
        current = [self.list_widget.item(i).text().strip().upper() for i in range(self.list_widget.count())]
        kept = [name for name in current if name in seen]
        for name in incoming:
            if name not in kept:
                kept.append(name)
        self.list_widget.clear()
        for name in kept:
            self.list_widget.addItem(name)

    def value(self) -> str:
        items = [self.list_widget.item(i).text().strip().upper() for i in range(self.list_widget.count())]
        ordered = [item for item in items if item]
        return ">".join(ordered)

    def refresh_layers(self):
        return

    def _move_up(self):
        row = self.list_widget.currentRow()
        if row <= 0:
            return
        item = self.list_widget.takeItem(row)
        self.list_widget.insertItem(row - 1, item)
        self.list_widget.setCurrentRow(row - 1)

    def _move_down(self):
        row = self.list_widget.currentRow()
        if row < 0 or row >= self.list_widget.count() - 1:
            return
        item = self.list_widget.takeItem(row)
        self.list_widget.insertItem(row + 1, item)
        self.list_widget.setCurrentRow(row + 1)


class LocalTaskWorker(QThread):
    progress = pyqtSignal(int, str)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, tool_key: str, params: dict):
        super().__init__()
        self.tool_key = tool_key
        self.params = params
        self._cancel_requested = False

    def run(self):
        try:
            self.succeeded.emit(self._run_tool())
        except BaseException as exc:
            detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            self.failed.emit(detail)

    def _callback(self, percent, message=None):
        if self._cancel_requested:
            return False
        self.progress.emit(max(0, min(100, int(percent))), str(message or "处理中..."))
        return True

    def request_cancel(self):
        self._cancel_requested = True

    def _run_tool(self):
        normalized = {"building": "matching_fusion", "conflict": "conflict_processing"}.get(self.tool_key, self.tool_key)
        runners = {
            "matching_fusion": run_matching_fusion,
            "conflict_processing": run_conflict_processing,
            "full_pipeline": run_full_pipeline,
            "river": run_river_fusion,
            "road": run_road_fusion,
            "lake": run_lake_fusion,
        }
        runner = runners.get(normalized)
        if runner is None:
            raise ValueError(f"未知工具: {self.tool_key}")

        output_keys = TOOL_OUTPUT_KEYS.get(normalized, set())
        params_for_job = {k: v for k, v in self.params.items() if str(v).strip()}
        job = build_local_file_job(normalized, params_for_job, output_keys, name=f"local-{normalized}")
        result = runner(self.params, self._callback)
        result["jobConfig"] = job.to_dict()
        result["jobSummary"] = job.compact_summary()
        return result


class ResultUploadWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, base_url: str, vector_path: str):
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.vector_path = vector_path

    def run(self):
        try:
            self.succeeded.emit(self._upload_result())
        except Exception as exc:
            self.failed.emit(str(exc))

    def _upload_result(self):
        upload_path, temp_dir = self._prepare_upload_file()
        try:
            boundary = "----qt-result-" + uuid.uuid4().hex
            source = Path(self.vector_path)
            fields = {"title": source.stem, "role": "local_processing"}
            chunks = []
            for name, value in fields.items():
                chunks.append(
                    (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                        f"{value}\r\n"
                    ).encode("utf-8")
                )
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{upload_path.name}"\r\n'
                    "Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8")
            )
            chunks.append(upload_path.read_bytes())
            chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
            req = request.Request(
                f"{self.base_url}/api/results/upload",
                data=b"".join(chunks),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            try:
                with request.urlopen(req, timeout=1800) as response:
                    raw = response.read()
            except error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"HTTP {exc.code}: {body}")
            except error.URLError as exc:
                raise RuntimeError(f"无法连接任务服务: {exc.reason}")
            return json.loads(raw.decode("utf-8"))
        finally:
            if temp_dir is not None:
                temp_dir.cleanup()

    def _prepare_upload_file(self):
        source = Path(self.vector_path)
        if not source.exists():
            raise FileNotFoundError(str(source))
        if source.suffix.lower() != ".shp":
            return source, None
        temp_dir = tempfile.TemporaryDirectory()
        zip_path = Path(temp_dir.name) / f"{source.stem}.zip"
        sidecar_suffixes = [".shp", ".shx", ".dbf", ".prj", ".cpg", ".qpj", ".sbn", ".sbx", ".fix"]
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for suffix in sidecar_suffixes:
                sidecar = source.with_suffix(suffix)
                if sidecar.exists():
                    zf.write(sidecar, arcname=sidecar.name)
        return zip_path, temp_dir


class LocalProcessingPanel(QWidget):
    def __init__(self, map_canvas=None, parent=None, settings=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.settings = settings
        self.worker = None
        self.upload_worker = None
        self.last_outputs = []
        self.inputs: dict[str, dict[str, QWidget]] = {}
        self._alias = {"building": "matching_fusion", "conflict": "conflict_processing"}
        self._build_ui()
        self._apply_style()

    def _setting(self, name, default=""):
        if self.settings is None:
            return default
        return str(getattr(self.settings, name, default))

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.NoFrame)
        outer.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._add_full_pipeline_tab()
        self._add_matching_fusion_tab()
        self._add_conflict_processing_tab()
        self._add_river_tab()
        self._add_road_tab()
        self._add_lake_tab()

        options = QHBoxLayout()
        self.load_outputs_check = QCheckBox("完成后自动加载输出图层")
        self.load_outputs_check.setChecked(True)
        self.refresh_layers_btn = QPushButton("刷新图层")
        self.refresh_layers_btn.clicked.connect(self.refresh_layer_sources)
        options.addWidget(self.load_outputs_check)
        options.addStretch(1)
        options.addWidget(self.refresh_layers_btn)
        root.addLayout(options)

        publish_box = QGroupBox("成果发布")
        publish_form = QFormLayout(publish_box)
        self.publish_service_edit = QLineEdit(self._setting("task_service_url", "http://127.0.0.1:8000"))
        self.publish_service_edit.setPlaceholderText("例如: http://127.0.0.1:8000")
        publish_actions = QHBoxLayout()
        self.upload_last_btn = QPushButton("上传最近成果")
        self.pick_upload_btn = QPushButton("选择成果上传")
        self.upload_last_btn.clicked.connect(self.upload_last_outputs)
        self.pick_upload_btn.clicked.connect(self.pick_and_upload_output)
        publish_actions.addWidget(self.upload_last_btn)
        publish_actions.addWidget(self.pick_upload_btn)
        publish_form.addRow("任务服务地址", self.publish_service_edit)
        publish_form.addRow("", publish_actions)
        root.addWidget(publish_box)

        run_actions = QHBoxLayout()
        self.run_btn = QPushButton("运行当前工具")
        self.run_btn.clicked.connect(self.run_current_tool)
        self.stop_btn = QPushButton("停止当前任务")
        self.stop_btn.clicked.connect(self.stop_current_tool)
        self.stop_btn.setEnabled(False)
        run_actions.addWidget(self.run_btn)
        run_actions.addWidget(self.stop_btn)
        run_actions.addStretch(1)
        root.addLayout(run_actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        root.addWidget(self.progress)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMinimumHeight(120)
        self.log_text.setPlaceholderText("运行日志显示在这里。")
        root.addWidget(self.log_text, 1)

    def _add_full_pipeline_tab(self):
        fields = {
            "geometry_sources": NamedSourceListInput("几何源文件", file_filter=VECTOR_FILTER, default_prefix="SRC"),
            "allow_multi_source_chunk": CheckInput("多源模式允许分块（>0.4°）", checked=False),
            "road": FileInput("道路输入"),
            "match_engine": SelectInput([("C++（推荐）", "cpp"), ("V8（原版）", "v8")], default_value="cpp"),
            "attribute_sources": NamedSourceListInput("属性源文件", file_filter=VECTOR_FILTER, default_prefix="ATTR"),
            "source_priority_order": PriorityOrderInput(),
            "r_prob": FileInput("存在性栅格（可选）", file_filter=RASTER_FILTER),
            "r_height": FileInput("高度栅格（可选）", file_filter=RASTER_FILTER),
            "fused_output": FileInput("融合结果输出（建议 .gpkg）", save=True, file_filter=VECTOR_FILTER),
            "output_csv": FileInput("指标 CSV 输出", save=True, file_filter=CSV_FILTER),
            "output_shp": FileInput("剩余冲突建筑输出（建议 .gpkg）", save=True, file_filter=VECTOR_FILTER),
        }
        self._add_tab("full_pipeline", "完整流程", "", fields)
        self._bind_priority_candidates("full_pipeline")

    def _add_matching_fusion_tab(self):
        fields = {
            "geometry_sources": NamedSourceListInput("几何源文件", file_filter=VECTOR_FILTER, default_prefix="SRC"),
            "allow_multi_source_chunk": CheckInput("多源模式允许分块（>0.4°）", checked=False),
            "road": FileInput("道路输入"),
            "match_engine": SelectInput([("C++（推荐）", "cpp"), ("V8（原版）", "v8")], default_value="cpp"),
            "attribute_sources": NamedSourceListInput("属性源文件", file_filter=VECTOR_FILTER, default_prefix="ATTR"),
            "source_priority_order": PriorityOrderInput(),
            "r_prob": FileInput("存在性栅格（可选）", file_filter=RASTER_FILTER),
            "output": FileInput("匹配融合输出", save=True),
        }
        self._add_tab("matching_fusion", "匹配融合", "", fields)
        self._bind_priority_candidates("matching_fusion")

    def _add_conflict_processing_tab(self):
        fields = {
            "input": FileInput("融合建筑输入"),
            "road": FileInput("道路输入"),
            "r_height": FileInput("高度栅格（可选）", file_filter=RASTER_FILTER),
            "output_csv": FileInput("指标 CSV 输出", save=True, file_filter=CSV_FILTER),
            "output_shp": FileInput("冲突处理后建筑输出（建议 .gpkg）", save=True, file_filter=VECTOR_FILTER),
        }
        self._add_tab("conflict_processing", "冲突处理", "", fields)

    def _add_river_tab(self):
        fields = {
            "osm_line": FileInput("OSM 水系线输入"),
            "new_line": FileInput("新增水系线输入"),
            "water_area": FileInput("水面要素输入"),
            "merged_output": FileInput("过程输出", save=True),
            "final_output": FileInput("最终输出", save=True),
        }
        self._add_tab("river", "线面融合", "", fields)

    def _add_road_tab(self):
        fields = {
            "osm_road": FileInput("OSM 道路输入"),
            "ms_road": FileInput("MS 道路输入"),
            "output": FileInput("道路融合输出", save=True),
        }
        self._add_tab("road", "道路融合", "", fields)

    def _add_lake_tab(self):
        fields = {
            "osm_lake": FileInput("OSM 湖泊输入"),
            "new_lake": FileInput("新增湖泊输入"),
            "output": FileInput("湖泊融合输出", save=True),
        }
        self._add_tab("lake", "湖泊融合", "", fields)

    def _add_tab(self, key, title, description, fields):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        form_box = QGroupBox(title)
        form = QFormLayout(form_box)
        for field_name, widget in fields.items():
            form.addRow(self._label_for(field_name), widget)
        layout.addWidget(form_box)
        layout.addStretch(1)
        self.tabs.addTab(page, title)
        self.inputs[key] = fields

    def _label_for(self, key):
        labels = {
            "geometry_sources": "几何源（可多条）",
            "allow_multi_source_chunk": "多源分块",
            "road": "道路",
            "match_engine": "匹配引擎",
            "attribute_sources": "属性源（可多条）",
            "source_priority_order": "优先级顺序（可排序）",
            "r_prob": "存在性栅格（可选）",
            "r_height": "高度栅格（可选）",
            "fused_output": "融合结果输出",
            "input": "输入图层",
            "output_csv": "CSV 输出",
            "output_shp": "矢量输出（建议 GPKG）",
            "output": "输出",
            "osm_line": "OSM 水系线",
            "new_line": "新增水系线",
            "water_area": "水面",
            "merged_output": "过程输出",
            "final_output": "最终输出",
            "osm_road": "OSM 道路",
            "ms_road": "MS 道路",
            "osm_lake": "OSM 湖泊",
            "new_lake": "新增湖泊",
        }
        return labels.get(key, key)

    def _bind_priority_candidates(self, tool_key: str):
        fields = self.inputs.get(tool_key) or {}
        geo_widget = fields.get("geometry_sources")
        prio_widget = fields.get("source_priority_order")
        if geo_widget is None or prio_widget is None:
            return
        if hasattr(geo_widget, "on_change"):
            geo_widget.on_change(lambda: self._sync_priority_candidates(tool_key))
        elif hasattr(geo_widget, "edit"):
            geo_widget.edit.textChanged.connect(lambda: self._sync_priority_candidates(tool_key))
        self._sync_priority_candidates(tool_key)

    def _sync_priority_candidates(self, tool_key: str):
        fields = self.inputs.get(tool_key) or {}
        geo_widget = fields.get("geometry_sources")
        prio_widget = fields.get("source_priority_order")
        if geo_widget is None or prio_widget is None or not hasattr(prio_widget, "set_candidates"):
            return
        entries = self._parse_named_source_paths(geo_widget.value())
        names = []
        seen = set()
        for name, _path in entries:
            token = str(name or "").strip().upper()
            if token and token not in seen:
                names.append(token)
                seen.add(token)
        prio_widget.set_candidates(names)

    def _apply_style(self):
        self.setStyleSheet(
            """
            QWidget { font-family: "Microsoft YaHei UI"; font-size: 12px; color: #172b36; }
            QLabel#toolboxTitle { font-size: 20px; font-weight: 700; color: #163247; }
            QLabel#toolboxSubtitle, QLabel#toolDesc { color: #5f7481; }
            QTabWidget::pane { border: 1px solid #d8e4ea; border-radius: 10px; background: #fbfdfe; }
            QTabBar::tab { padding: 8px 12px; margin-right: 3px; border-top-left-radius: 8px; border-top-right-radius: 8px; background: #dde9ee; color: #24485b; }
            QTabBar::tab:selected { background: #1f7a8c; color: white; }
            QGroupBox { border: none; margin-top: 8px; font-weight: 700; }
            QLineEdit, QComboBox, QTextEdit { border: 1px solid #cfdae2; border-radius: 8px; padding: 6px; background: white; }
            QPushButton { border: none; border-radius: 9px; padding: 8px 10px; color: white; background: #1f7a8c; font-weight: 700; }
            QPushButton:hover { background: #166678; }
            QProgressBar { border: 1px solid #cfdae2; border-radius: 8px; background: white; text-align: center; height: 18px; }
            QProgressBar::chunk { border-radius: 8px; background: #e76f51; }
            """
        )

    def refresh_layer_sources(self):
        for fields in self.inputs.values():
            for widget in fields.values():
                widget.refresh_layers()
        self.log_text.append("图层列表已刷新。")

    def set_current_tool(self, key):
        normalized = self._alias.get(key, key)
        keys = list(self.inputs.keys())
        if normalized in keys:
            self.tabs.setCurrentIndex(keys.index(normalized))

    @staticmethod
    def _parse_named_source_paths(raw_text: str) -> list[tuple[str, str]]:
        text = str(raw_text or "").strip()
        if not text:
            return []
        entries: list[tuple[str, str]] = []
        for line in text.replace(";", "\n").splitlines():
            item = line.strip()
            if not item:
                continue
            name = ""
            path = ""
            if "=" in item:
                left, right = item.split("=", 1)
                name, path = left.strip(), right.strip()
            elif "," in item:
                left, right = item.split(",", 1)
                name, path = left.strip(), right.strip()
            else:
                path = item
                name = Path(item).stem or "ATTR"
            if not path:
                continue
            entries.append((name or "ATTR", path))
        return entries

    def run_current_tool(self):
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "工具运行中", "当前已有任务在运行，请等待完成。")
            return
        key = list(self.inputs.keys())[self.tabs.currentIndex()]
        params = {name: widget.value() for name, widget in self.inputs[key].items()}
        optional = TOOL_OPTIONAL_KEYS.get(key, set())
        missing = [self._label_for(name) for name, value in params.items() if not value and name not in optional]
        if missing:
            QMessageBox.warning(self, "参数不完整", "请补全参数: " + "、".join(missing))
            return
        if key in {"full_pipeline", "matching_fusion"}:
            geo_entries = self._parse_named_source_paths(params.get("geometry_sources", ""))
            if not geo_entries:
                QMessageBox.warning(self, "参数不完整", "请至少提供一个几何源输入。")
                return
            order_text = str(params.get("source_priority_order") or "").strip()
            if order_text:
                declared_sources = {name.strip().upper() for name, _ in geo_entries if name.strip()}
                order_tokens = {token.strip().upper() for token in order_text.replace(">", ",").split(",") if token.strip()}
                missing = sorted(declared_sources - order_tokens)
                if missing:
                    QMessageBox.warning(
                        self,
                        "优先级缺少源名",
                        "以下几何源未出现在优先级顺序中:\n" + "\n".join(missing),
                    )
                    return

        validation_errors = self._validate_params(key, params)
        if validation_errors:
            QMessageBox.warning(self, "路径问题", "\n".join(validation_errors))
            return

        self.progress.setValue(0)
        self.log_text.append(f"开始运行: {self.tabs.tabText(self.tabs.currentIndex())}")
        self.worker = LocalTaskWorker(key, params)
        self.worker.progress.connect(self.on_progress)
        self.worker.succeeded.connect(self.on_success)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.on_finished)
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.worker.start()

    def stop_current_tool(self):
        if self.worker is None or not self.worker.isRunning():
            return
        self.worker.request_cancel()
        self.stop_btn.setEnabled(False)
        self.log_text.append("已请求停止，等待当前步骤安全退出...")

    def _validate_params(self, key, params):
        errors = []
        valid_vector_suffix = {".shp", ".gpkg", ".geojson", ".kml"}
        optional = TOOL_OPTIONAL_KEYS.get(key, set())
        for name, value in params.items():
            if not value and name in optional:
                continue
            widget = self.inputs[key][name]
            if not bool(getattr(widget, "is_path_input", True)):
                if name in {"attribute_sources", "geometry_sources"}:
                    for src_name, src_path in self._parse_named_source_paths(value):
                        path_obj = Path(src_path)
                        if not path_obj.exists():
                            prefix = "属性源" if name == "attribute_sources" else "几何源"
                            errors.append(f"{prefix} {src_name} 不存在: {src_path}")
                continue
            path = Path(value)
            label = self._label_for(name)
            if widget.save:
                if path.parent and not path.parent.exists():
                    errors.append(f"{label} 的输出目录不存在: {path.parent}")
                if name == "output_csv" and path.suffix.lower() != ".csv":
                    errors.append(f"{label} 建议使用 .csv 后缀")
                if name != "output_csv" and path.suffix.lower() not in valid_vector_suffix:
                    errors.append(f"{label} 建议使用 .gpkg/.shp/.geojson/.kml 后缀")
            elif not path.exists():
                errors.append(f"{label} 不存在: {path}")
        return errors

    def on_progress(self, value, message):
        self.progress.setValue(value)
        self.log_text.append(f"[{value}%] {message}")

    def on_success(self, result):
        self.progress.setValue(100)
        outputs = result.get("outputs") or []
        self.last_outputs = [path for path in outputs if Path(path).suffix.lower() != ".csv"]
        self.log_text.append(result.get("message") or "处理完成")
        if result.get("jobSummary"):
            self.log_text.append("[任务模型] " + result["jobSummary"])
        stats = result.get("stats")
        if stats:
            self.log_text.append(str(stats))
        if self.load_outputs_check.isChecked():
            self._load_outputs(outputs)
        QMessageBox.information(self, "处理完成", (result.get("message") or "处理完成") + "\n" + "\n".join(outputs))

    def on_failed(self, message):
        if "User canceled" in message:
            QMessageBox.information(self, "已取消", message)
        else:
            QMessageBox.critical(self, "处理失败", message)
        self.log_text.append("[错误] " + message)

    def on_finished(self):
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.worker = None

    def _load_outputs(self, outputs):
        for output in outputs:
            path = Path(output)
            if path.suffix.lower() == ".csv" or not path.exists():
                continue
            layer = QgsVectorLayer(str(path), path.stem, "ogr")
            if not layer.isValid():
                self.log_text.append(f"输出图层加载失败: {path}")
                continue
            QgsProject.instance().addMapLayer(layer)
            if self.map_canvas is not None:
                self.map_canvas.setExtent(layer.extent())
                self.map_canvas.refresh()
            self.log_text.append(f"已加载输出图层: {path}")

    def upload_last_outputs(self):
        outputs = [path for path in self.last_outputs if Path(path).exists()]
        if not outputs:
            QMessageBox.information(self, "暂无成果", "请先运行工具，或使用“选择成果上传”。")
            return
        for output in outputs:
            self._upload_output(output)

    def pick_and_upload_output(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择要发布的成果", "", VECTOR_FILTER)
        if path:
            self._upload_output(path)

    def _upload_output(self, output):
        if self.upload_worker is not None and self.upload_worker.isRunning():
            QMessageBox.information(self, "正在上传", "已有成果在上传，请等待完成。")
            return
        self.log_text.append(f"开始上传成果: {output}")
        self.upload_worker = ResultUploadWorker(self.publish_service_edit.text().strip(), output)
        self.upload_worker.succeeded.connect(self.on_upload_success)
        self.upload_worker.failed.connect(self.on_upload_failed)
        self.upload_worker.finished.connect(self.on_upload_finished)
        self.upload_last_btn.setEnabled(False)
        self.pick_upload_btn.setEnabled(False)
        self.upload_worker.start()

    def on_upload_success(self, result):
        layer = result.get("publishedLayer") or {}
        self.log_text.append(f"成果已发布: {layer.get('table')}，记录数: {layer.get('rowCount')}")

    def on_upload_failed(self, message):
        QMessageBox.critical(self, "成果上传失败", message)
        self.log_text.append("[上传失败] " + message)

    def on_upload_finished(self):
        self.upload_last_btn.setEnabled(True)
        self.pick_upload_btn.setEnabled(True)
        self.upload_worker = None
