from __future__ import annotations

import json
import tempfile
import time
import uuid
from pathlib import Path
from urllib import error, request
from urllib.parse import urlencode, urlparse

from PyQt5.QtCore import QThread, QTimer, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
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
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from qgis.core import QgsDataSourceUri, QgsProject, QgsVectorLayer

from fusion_job_config import build_postgis_job


class ApiWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            self.succeeded.emit(self.func(*self.args, **self.kwargs))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class ServerFusionPanel(QWidget):
    """Task console for FastAPI + PostGIS fusion workflow."""

    def __init__(self, map_canvas=None, parent=None, settings=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.settings = settings
        self.tasks: list[dict] = []
        self.result_layers: list[dict] = []
        self.workers: list[ApiWorker] = []
        self.current_task: dict | None = None

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(5000)
        self.refresh_timer.timeout.connect(self.refresh_tasks)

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
        root.setSpacing(12)

        title = QLabel("服务端融合任务")
        title.setObjectName("panelTitle")
        root.addWidget(title)

        connection_box = QGroupBox("任务服务连接")
        connection_form = QFormLayout(connection_box)
        self.base_url_edit = QLineEdit(self._setting("task_service_url", "http://127.0.0.1:8000"))
        self.base_url_edit.setPlaceholderText("例如: http://127.0.0.1:8000")
        self.connect_btn = QPushButton("测试连接")
        self.connect_btn.clicked.connect(self.check_connection)
        connection_form.addRow("任务服务地址", self.base_url_edit)
        connection_form.addRow("", self.connect_btn)
        root.addWidget(connection_box)

        db_box = QGroupBox("PostGIS 结果连接")
        db_form = QFormLayout(db_box)
        self.db_host_edit = QLineEdit(self._setting("db_host", "127.0.0.1"))
        self.db_port_edit = QLineEdit(self._setting("db_port", "6543"))
        self.db_name_edit = QLineEdit(self._setting("db_name", "pk_building"))
        self.db_schema_edit = QLineEdit(self._setting("db_schema", "public"))
        self.db_user_edit = QLineEdit(self._setting("db_user", "pk_user"))
        self.db_password_edit = QLineEdit(self._setting("db_password", ""))
        self.db_password_edit.setEchoMode(QLineEdit.Password)
        self.sync_db_btn = QPushButton("从服务同步数据库配置")
        self.sync_db_btn.clicked.connect(self.sync_db_from_backend)
        db_form.addRow("数据库地址", self.db_host_edit)
        db_form.addRow("端口", self.db_port_edit)
        db_form.addRow("数据库", self.db_name_edit)
        db_form.addRow("Schema", self.db_schema_edit)
        db_form.addRow("用户", self.db_user_edit)
        db_form.addRow("密码", self.db_password_edit)
        db_form.addRow("", self.sync_db_btn)
        root.addWidget(db_box)

        payload_box = QGroupBox("任务参数")
        payload_form = QFormLayout(payload_box)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("输入检查（不跑融合）", "profile")
        self.mode_combo.addItem("匹配融合与冲突处理", "fusion")
        self.area_table_edit = QLineEdit("pak_boundary")
        self.area_where_edit = QLineEdit("")
        self.area_where_edit.setPlaceholderText("可选，例如: id = 1")
        self.target_crs_edit = QLineEdit("EPSG:32643")
        self.r_prob_edit = QLineEdit("")
        self.r_prob_edit.setPlaceholderText("可选: 32641=path1;32642=path2")
        self.r_height_edit = QLineEdit("")
        self.r_height_edit.setPlaceholderText("可选: 32641=path1;32642=path2")
        self.n_jobs_spin = QSpinBox()
        self.n_jobs_spin.setRange(1, 128)
        self.n_jobs_spin.setValue(4)
        self.match_workers_spin = QSpinBox()
        self.match_workers_spin.setRange(1, 128)
        self.match_workers_spin.setValue(4)
        self.spatial_jobs_spin = QSpinBox()
        self.spatial_jobs_spin.setRange(1, 128)
        self.spatial_jobs_spin.setValue(4)
        self.publish_writeback_check = QCheckBox("运行成功后自动写回数据库（成果发布）")
        self.publish_writeback_check.setChecked(True)

        payload_form.addRow("任务类型", self.mode_combo)
        payload_form.addRow("范围表", self.area_table_edit)
        payload_form.addRow("范围过滤", self.area_where_edit)
        payload_form.addRow("目标坐标系", self.target_crs_edit)
        payload_form.addRow("存在性栅格", self.r_prob_edit)
        payload_form.addRow("高度栅格", self.r_height_edit)
        payload_form.addRow("总进程数", self.n_jobs_spin)
        payload_form.addRow("匹配线程", self.match_workers_spin)
        payload_form.addRow("平差线程", self.spatial_jobs_spin)
        payload_form.addRow("", self.publish_writeback_check)
        root.addWidget(payload_box)

        sources_box = QGroupBox("数据源表")
        sources_form = QFormLayout(sources_box)
        self.source_edits: dict[str, QLineEdit] = {}
        for key, label in [
            ("google_building", "Google 建筑"),
            ("ms_building", "Microsoft 建筑"),
            ("osm_building", "OSM 建筑"),
            ("obm_building", "OBM 建筑"),
            ("osm_road", "OSM 道路"),
        ]:
            edit = QLineEdit(key)
            self.source_edits[key] = edit
            sources_form.addRow(label, edit)
        root.addWidget(sources_box)

        upload_box = QGroupBox("上传范围或源数据")
        upload_grid = QGridLayout(upload_box)
        self.upload_role_combo = QComboBox()
        for role, label in [
            ("area", "范围"),
            ("google_building", "Google 建筑"),
            ("ms_building", "Microsoft 建筑"),
            ("osm_building", "OSM 建筑"),
            ("obm_building", "OBM 建筑"),
            ("osm_road", "OSM 道路"),
        ]:
            self.upload_role_combo.addItem(label, role)
        self.upload_btn = QPushButton("上传入库")
        self.upload_btn.clicked.connect(self.upload_vector)
        upload_grid.addWidget(self.upload_role_combo, 0, 0)
        upload_grid.addWidget(self.upload_btn, 0, 1)
        root.addWidget(upload_box)

        action_box = QFrame()
        action_box.setObjectName("actionBox")
        action_grid = QGridLayout(action_box)
        self.diagnose_btn = QPushButton("输入检查")
        self.profile_btn = QPushButton("数据概查")
        self.fusion_btn = QPushButton("提交融合")
        self.refresh_btn = QPushButton("刷新状态")
        self.cancel_btn = QPushButton("终止任务")
        self.cleanup_btn = QPushButton("清理垃圾")
        self.expand_tasks_btn = QPushButton("放大任务清单")
        self.expand_logs_btn = QPushButton("放大日志")
        self.drop_published_check = QCheckBox("清理时删除已发布成果表")
        self.drop_published_check.setChecked(False)

        self.diagnose_btn.clicked.connect(self.run_diagnose)
        self.profile_btn.clicked.connect(lambda: self.submit_task("profile"))
        self.fusion_btn.clicked.connect(lambda: self.submit_task("fusion"))
        self.refresh_btn.clicked.connect(self.refresh_tasks)
        self.cancel_btn.clicked.connect(self.cancel_selected_task)
        self.cleanup_btn.clicked.connect(self.cleanup_selected_task)
        self.expand_tasks_btn.clicked.connect(self.show_task_dialog)
        self.expand_logs_btn.clicked.connect(self.show_log_dialog)

        action_grid.addWidget(self.diagnose_btn, 0, 0)
        action_grid.addWidget(self.profile_btn, 0, 1)
        action_grid.addWidget(self.fusion_btn, 1, 0)
        action_grid.addWidget(self.refresh_btn, 1, 1)
        action_grid.addWidget(self.cancel_btn, 2, 0)
        action_grid.addWidget(self.cleanup_btn, 2, 1)
        action_grid.addWidget(self.expand_tasks_btn, 3, 0)
        action_grid.addWidget(self.expand_logs_btn, 3, 1)
        action_grid.addWidget(self.drop_published_check, 4, 0, 1, 2)
        root.addWidget(action_box)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        self.task_table = QTableWidget(0, 5)
        self.task_table.setHorizontalHeaderLabels(["任务", "类型", "状态", "阶段", "进度"])
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.task_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.task_table.itemSelectionChanged.connect(self.show_selected_task)
        root.addWidget(self.task_table, 1)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMinimumHeight(120)
        self.detail_text.setPlaceholderText("这里显示任务详情和日志。")
        root.addWidget(self.detail_text, 1)

        result_bar = QHBoxLayout()
        result_label = QLabel("成果图层")
        self.load_result_btn = QPushButton("预览")
        self.load_postgis_btn = QPushButton("完整加载")
        self.load_all_postgis_btn = QPushButton("全部完整加载")
        self.export_result_btn = QPushButton("导出数据库成果")
        self.load_result_btn.clicked.connect(self.load_selected_result_layer)
        self.load_postgis_btn.clicked.connect(self.load_selected_postgis_layer)
        self.load_all_postgis_btn.clicked.connect(self.load_all_postgis_layers)
        self.export_result_btn.clicked.connect(self.export_selected_result_layer)
        result_bar.addWidget(result_label)
        result_bar.addStretch(1)
        result_bar.addWidget(self.load_result_btn)
        result_bar.addWidget(self.load_postgis_btn)
        result_bar.addWidget(self.load_all_postgis_btn)
        result_bar.addWidget(self.export_result_btn)
        root.addLayout(result_bar)

        self.result_list = QListWidget()
        root.addWidget(self.result_list, 1)

    def _apply_style(self):
        self.setStyleSheet(
            """
            QWidget {
                font-family: "Microsoft YaHei UI";
                font-size: 12px;
                color: #15202b;
            }
            QLabel#panelTitle {
                font-size: 20px;
                font-weight: 700;
                color: #0f2d3f;
            }
            QGroupBox {
                border: 1px solid #d8e4ea;
                border-radius: 12px;
                margin-top: 10px;
                padding: 12px 10px 10px 10px;
                background: #fbfdfe;
                font-weight: 700;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
                color: #28465a;
            }
            QLineEdit, QComboBox, QSpinBox, QTextEdit, QListWidget, QTableWidget {
                border: 1px solid #cfdae2;
                border-radius: 8px;
                padding: 6px;
                background: white;
                selection-background-color: #1f7a8c;
            }
            QPushButton {
                border: none;
                border-radius: 9px;
                padding: 8px 10px;
                color: white;
                background: #1f7a8c;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #166678;
            }
            QPushButton:pressed {
                background: #0f4f5f;
            }
            QFrame#actionBox {
                border: 1px solid #d8e4ea;
                border-radius: 12px;
                background: #edf7f9;
            }
            QProgressBar {
                border: 1px solid #cfdae2;
                border-radius: 8px;
                background: white;
                text-align: center;
                height: 18px;
            }
            QProgressBar::chunk {
                border-radius: 8px;
                background: #2a9d8f;
            }
            """
        )

    def _base_url(self):
        return self.base_url_edit.text().strip().rstrip("/")

    def _api_url(self, path):
        path = path if path.startswith("/") else "/" + path
        return self._base_url() + path

    def _request_json(self, method, path, payload=None, timeout=120):
        headers = {"Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = request.Request(self._api_url(path), data=data, headers=headers, method=method)
        try:
            with request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code}: {body}")
        except error.URLError as exc:
            raise RuntimeError(f"无法连接后端: {exc.reason}")
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _upload_vector_request(self, role: str, file_path: str):
        boundary = "----qt-fusion-" + uuid.uuid4().hex
        file_path_obj = Path(file_path)
        chunks = []
        chunks.append(
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="role"\r\n\r\n'
                f"{role}\r\n"
            ).encode("utf-8")
        )
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{file_path_obj.name}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(file_path_obj.read_bytes())
        chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        data = b"".join(chunks)
        req = request.Request(
            self._api_url("/api/areas/upload-vector"),
            data=data,
            headers={
                "Accept": "application/json",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=1800) as response:
                raw = response.read()
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code}: {body}")
        except error.URLError as exc:
            raise RuntimeError(f"上传失败: {exc.reason}")
        return json.loads(raw.decode("utf-8"))

    def _run_async(self, label: str, func, on_success, silent: bool = False):
        if not silent:
            self.detail_text.append(f"[{time.strftime('%H:%M:%S')}] {label}...")
        worker = ApiWorker(func)
        self.workers.append(worker)
        worker.succeeded.connect(lambda result, w=worker: self._handle_success(w, result, on_success))
        worker.failed.connect(lambda message, w=worker: self._handle_failure(w, message))
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        worker.start()

    def _handle_success(self, worker, result, on_success):
        on_success(result)

    def _handle_failure(self, worker, message):
        self.detail_text.append(f"[错误] {message}")
        QMessageBox.critical(self, "服务端请求失败", message)

    def _cleanup_worker(self, worker):
        if worker in self.workers:
            self.workers.remove(worker)

    def check_connection(self):
        self._run_async(
            "测试任务服务连接",
            lambda: self._request_json("GET", "/api/system/health"),
            self._on_health_loaded,
        )

    def sync_db_from_backend(self):
        self._run_async(
            "同步数据库连接信息",
            lambda: self._request_json("GET", "/api/system/health"),
            self._on_health_loaded,
        )

    def _on_health_loaded(self, health):
        database = health.get("database") or {}
        db_host = str(database.get("host") or "")
        api_host = urlparse(self._base_url()).hostname or ""
        if db_host.lower() in {"127.0.0.1", "localhost"} and api_host.lower() not in {"", "127.0.0.1", "localhost"}:
            db_host = api_host
            self.detail_text.append(f"后端返回数据库地址为 localhost，已替换为远端服务地址: {db_host}")
        if db_host:
            self.db_host_edit.setText(db_host)
        if database.get("port"):
            self.db_port_edit.setText(str(database.get("port")))
        if database.get("name"):
            self.db_name_edit.setText(str(database.get("name")))
        if database.get("user"):
            self.db_user_edit.setText(str(database.get("user")))
        if database.get("schema"):
            self.db_schema_edit.setText(str(database.get("schema")))
        self.detail_text.append(
            "任务服务连接正常，PostGIS: "
            f"{database.get('host')}:{database.get('port')}/{database.get('name')} 用户={database.get('user')}"
        )
        self._run_async("读取图层目录", lambda: self._request_json("GET", "/api/layers"), self._on_layers_loaded)

    def _on_layers_loaded(self, layers):
        self.detail_text.append(f"可用图层 {len(layers)} 个。")
        for layer in layers[:8]:
            self.detail_text.append(
                f"- {layer.get('table')} | {layer.get('geometryType')} | 约 {layer.get('estimatedRows')} 条"
            )

    def upload_vector(self):
        role = self.upload_role_combo.currentData()
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要上传的矢量文件",
            "",
            "Vector Files (*.zip *.gpkg *.geojson *.json *.kml);;All Files (*)",
        )
        if not file_path:
            return
        self._run_async(
            "上传并入库",
            lambda: self._upload_vector_request(role, file_path),
            lambda result: self._on_uploaded(role, result),
        )

    def _on_uploaded(self, role, result):
        table = result.get("table")
        self.detail_text.append(json.dumps(result, ensure_ascii=False, indent=2))
        if table:
            if role == "area":
                self.area_table_edit.setText(table)
            elif role in self.source_edits:
                self.source_edits[role].setText(table)
            self.detail_text.append(f"已入库表: {table}")

    def _source_tables(self):
        return {key: edit.text().strip() for key, edit in self.source_edits.items() if edit.text().strip()}

    def _build_job_config(self, mode: str, name: str):
        raster_config = {}
        if self.r_prob_edit.text().strip():
            raster_config["rProb"] = self.r_prob_edit.text().strip()
        if self.r_height_edit.text().strip():
            raster_config["rHeight"] = self.r_height_edit.text().strip()
        algorithm_params = {
            "nJobs": self.n_jobs_spin.value(),
            "matchWorkers": self.match_workers_spin.value(),
            "spatialNJobs": self.spatial_jobs_spin.value(),
        }
        publish_policy = "auto_publish_to_postgis" if self.publish_writeback_check.isChecked() else "manual_only"
        return build_postgis_job(
            task_type=mode,
            name=name,
            area_table=self.area_table_edit.text().strip() or "pak_boundary",
            area_where=self.area_where_edit.text().strip(),
            source_tables=self._source_tables(),
            target_crs=self.target_crs_edit.text().strip() or "EPSG:32643",
            raster_config=raster_config,
            algorithm_params=algorithm_params,
            publish_policy=publish_policy,
        )

    def _payload(self, mode=None):
        selected_mode = mode or self.mode_combo.currentData()
        task_name = f"qt-{selected_mode}-{time.strftime('%Y%m%d-%H%M%S')}"
        job = self._build_job_config(selected_mode, task_name)
        payload = {
            "name": task_name,
            "mode": selected_mode,
            "publishPolicy": job.publish_policy,
            "jobConfig": job.to_dict(),
            "areaTable": job.area_table,
            "areaWhere": job.area_where,
            "sourceTables": job.source_tables,
            "targetCrs": job.target_crs,
            "nJobs": job.algorithm_params.get("nJobs", 4),
            "matchWorkers": job.algorithm_params.get("matchWorkers", 4),
            "spatialNJobs": job.algorithm_params.get("spatialNJobs", 4),
        }
        r_prob = job.raster_config.get("rProb")
        r_height = job.raster_config.get("rHeight")
        if r_prob:
            payload["rProb"] = r_prob
        if r_height:
            payload["rHeight"] = r_height
        return payload

    def run_diagnose(self):
        payload = self._payload("profile")
        self._run_async(
            "执行输入检查",
            lambda: self._request_json("POST", "/api/tasks/diagnose", payload),
            self._on_diagnosed,
        )

    def _on_diagnosed(self, result):
        self.detail_text.append(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("valid"):
            self.detail_text.append("输入检查通过。")
        else:
            self.detail_text.append("输入检查未通过，请先处理 errors。")

    def submit_task(self, mode):
        payload = self._payload(mode)
        self._run_async(
            "提交任务",
            lambda: self._request_json("POST", "/api/tasks", payload),
            self._on_task_submitted,
        )

    def _on_task_submitted(self, task):
        self.detail_text.append(f"任务已提交: {task.get('id')}")
        self.refresh_timer.start()
        self.refresh_tasks()

    def refresh_tasks(self):
        self._run_async("刷新任务状态", lambda: self._request_json("GET", "/api/tasks"), self._on_tasks_loaded, silent=True)

    def _on_tasks_loaded(self, tasks):
        previous_id = self._selected_task_id()
        self.tasks = tasks or []
        self.task_table.setRowCount(len(self.tasks))
        for row, task in enumerate(self.tasks):
            values = [
                (task.get("id") or "")[:8],
                task.get("mode") or "",
                task.get("status") or "",
                task.get("stage") or "",
                str(task.get("progress") or 0),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, task.get("id"))
                self.task_table.setItem(row, col, item)
        self.task_table.resizeColumnsToContents()

        if previous_id:
            self._restore_selection(previous_id)
        elif self.tasks:
            self.task_table.selectRow(0)

        if self.tasks:
            self.progress.setValue(int(self.tasks[0].get("progress") or 0))
            if not any(task.get("status") in {"PENDING", "RUNNING"} for task in self.tasks[:10]):
                self.refresh_timer.stop()

    def _selected_task_id(self):
        selected = self.task_table.selectedItems()
        if not selected:
            return ""
        return str(selected[0].data(Qt.UserRole) or "")

    def _restore_selection(self, task_id: str):
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 0)
            if item and str(item.data(Qt.UserRole) or "") == task_id:
                self.task_table.selectRow(row)
                return

    def show_selected_task(self):
        selected = self.task_table.selectedItems()
        if not selected:
            self.current_task = None
            return
        row = selected[0].row()
        if row < 0 or row >= len(self.tasks):
            self.current_task = None
            return
        task = self.tasks[row]
        self.current_task = task
        self.progress.setValue(int(task.get("progress") or 0))
        self.result_layers = task.get("result_layers") or []
        self.result_list.clear()
        for layer in self.result_layers:
            self.result_list.addItem(f"{layer.get('role')} | {layer.get('table')} | {layer.get('rowCount')} 条")
        text = {
            "id": task.get("id"),
            "name": task.get("name"),
            "mode": task.get("mode"),
            "status": task.get("status"),
            "stage": task.get("stage"),
            "progress": task.get("progress"),
            "output": task.get("out_dir"),
            "publishPolicy": task.get("publish_policy"),
            "result": task.get("result"),
            "log_tail": (task.get("log") or "")[-5000:],
        }
        self.detail_text.setPlainText(json.dumps(text, ensure_ascii=False, indent=2))

    def cancel_selected_task(self):
        task_id = self._selected_task_id()
        if not task_id:
            QMessageBox.information(self, "未选择任务", "请先在任务列表中选择一条任务。")
            return
        self._run_async(
            "发送终止请求",
            lambda: self._request_json("POST", f"/api/tasks/{task_id}/cancel", {}),
            lambda result: self._on_simple_action_result("已发送终止请求", result),
        )

    def cleanup_selected_task(self):
        task_id = self._selected_task_id()
        if not task_id:
            QMessageBox.information(self, "未选择任务", "请先在任务列表中选择一条任务。")
            return
        payload = {"dropPublished": self.drop_published_check.isChecked()}
        self._run_async(
            "清理任务垃圾数据",
            lambda: self._request_json("POST", f"/api/tasks/{task_id}/cleanup", payload),
            lambda result: self._on_simple_action_result("清理完成", result),
        )

    def _on_simple_action_result(self, message, result):
        self.detail_text.append(f"{message}:")
        self.detail_text.append(json.dumps(result, ensure_ascii=False, indent=2))
        self.refresh_tasks()

    def show_task_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("任务清单（放大）")
        dialog.resize(1100, 600)
        layout = QVBoxLayout(dialog)
        table = QTableWidget(len(self.tasks), 9)
        table.setHorizontalHeaderLabels(["ID", "名称", "类型", "状态", "阶段", "进度", "创建时间", "开始时间", "结束时间"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        for row, task in enumerate(self.tasks):
            values = [
                str(task.get("id") or ""),
                str(task.get("name") or ""),
                str(task.get("mode") or ""),
                str(task.get("status") or ""),
                str(task.get("stage") or ""),
                str(task.get("progress") or 0),
                str(task.get("created_at") or ""),
                str(task.get("started_at") or ""),
                str(task.get("finished_at") or ""),
            ]
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(value))
        table.resizeColumnsToContents()
        layout.addWidget(table)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dialog.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignRight)
        dialog.exec_()

    def show_log_dialog(self):
        task = self.current_task
        if not task:
            QMessageBox.information(self, "未选择任务", "请先在任务列表中选择一条任务。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"任务日志（{str(task.get('id') or '')[:8]}）")
        dialog.resize(1100, 700)
        layout = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(str(task.get("log") or ""))
        layout.addWidget(text)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dialog.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignRight)
        dialog.exec_()

    def load_selected_result_layer(self):
        layer = self._selected_result_layer()
        if not layer:
            return
        table = layer.get("table")
        if not table:
            return
        self._run_async(
            "下载成果预览",
            lambda: self._request_json("GET", f"/api/layers/{table}/geojson?limit=20000", timeout=600),
            lambda geojson: self._load_geojson_preview(table, layer.get("title") or table, geojson),
        )

    def _load_geojson_preview(self, table, title, geojson):
        cache_dir = Path(tempfile.gettempdir()) / "qt_server_fusion_layers"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / f"{table}.geojson"
        out_path.write_text(json.dumps(geojson, ensure_ascii=False), encoding="utf-8")
        qgis_layer = QgsVectorLayer(str(out_path), title, "ogr")
        if not qgis_layer.isValid():
            QMessageBox.critical(self, "加载失败", f"QGIS 无法加载预览: {out_path}")
            return
        QgsProject.instance().addMapLayer(qgis_layer)
        if self.map_canvas is not None:
            self.map_canvas.setExtent(qgis_layer.extent())
            self.map_canvas.refresh()
        self.detail_text.append(f"已加载预览: {title}（最多 20000 条）")

    def load_selected_postgis_layer(self):
        layer = self._selected_result_layer()
        if not layer:
            return
        table = layer.get("table")
        if not table:
            return
        self._load_postgis_table(table, layer.get("title") or table, zoom_to_layer=True)

    def load_all_postgis_layers(self):
        if not self.result_layers:
            QMessageBox.information(self, "暂无成果", "当前任务没有可加载的成果图层。")
            return
        loaded = 0
        first_loaded = True
        for layer in self.result_layers:
            table = layer.get("table")
            if not table:
                continue
            if self._load_postgis_table(table, layer.get("title") or table, zoom_to_layer=first_loaded, quiet=True):
                loaded += 1
                first_loaded = False
        self.detail_text.append(f"已通过 PostGIS 完整加载 {loaded} 个成果图层。")

    def export_selected_result_layer(self):
        layer = self._selected_result_layer()
        if not layer:
            return
        table = str(layer.get("table") or "").strip()
        if not table:
            return
        query = urlencode({"format": "gpkg"})
        self._run_async(
            "导出数据库成果",
            lambda: self._request_json("POST", f"/api/results/export/{table}?{query}", {}),
            self._on_export_done,
        )

    def _on_export_done(self, result):
        self.detail_text.append("数据库导出完成:")
        self.detail_text.append(json.dumps(result, ensure_ascii=False, indent=2))
        export_path = result.get("exportPath")
        if export_path:
            QMessageBox.information(self, "导出完成", f"导出文件:\n{export_path}")

    def _selected_result_layer(self):
        current = self.result_list.currentRow()
        if current < 0 or current >= len(self.result_layers):
            QMessageBox.information(self, "未选择成果", "请先在成果图层列表中选择一项。")
            return None
        return self.result_layers[current]

    def _postgis_uri(self, table):
        uri = QgsDataSourceUri()
        uri.setConnection(
            self.db_host_edit.text().strip() or "127.0.0.1",
            self.db_port_edit.text().strip() or "6543",
            self.db_name_edit.text().strip() or "pk_building",
            self.db_user_edit.text().strip() or "pk_user",
            self.db_password_edit.text(),
        )
        uri.setDataSource(self.db_schema_edit.text().strip() or "public", table, "geom", "")
        return uri

    def _load_postgis_table(self, table, title, zoom_to_layer=False, quiet=False):
        uri = self._postgis_uri(table)
        qgis_layer = QgsVectorLayer(uri.uri(False), title, "postgres")
        if not qgis_layer.isValid():
            message = (
                f"QGIS 无法加载 PostGIS 表: {table}\n\n"
                "请检查数据库地址、端口、库名、Schema、用户名密码，以及服务器是否允许当前电脑连接。"
            )
            if not quiet:
                QMessageBox.critical(self, "PostGIS 加载失败", message)
            self.detail_text.append("[PostGIS 加载失败] " + message.replace("\n", " "))
            return False
        QgsProject.instance().addMapLayer(qgis_layer)
        if zoom_to_layer and self.map_canvas is not None:
            self.map_canvas.setExtent(qgis_layer.extent())
            self.map_canvas.refresh()
        self.detail_text.append(f"已通过 PostGIS 完整加载: {title}（表: {table}）")
        return True
