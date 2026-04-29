# 建筑物匹配融合与冲突处理系统代码整理说明

## 1. 系统主线

本系统主线聚焦于多源建筑物数据的匹配、融合、存在性检验、冲突处理与成果发布。桌面端负责交互与可视化，任务服务负责调度算法，PostGIS 负责统一组织源数据、任务状态和融合成果。

```text
Qt/QGIS 桌面端
  范围输入 / 参数配置 / 本地文件处理 / 任务状态查看 / 成果检查
        |
        v
FastAPI 任务服务
  入库 / 裁剪 / 调用算法 / 记录进度 / 发布成果
        |
        v
PostGIS
  源数据表 / 范围表 / 任务表 / 成果表 / 空间索引
```

## 2. 两种任务入口

### 数据库任务模式

用于已有源数据存储在 PostGIS 中的场景。用户在桌面端上传或选择范围，任务服务根据范围裁剪 Google、Microsoft、OSM、OBM 和道路等数据，再调用建筑物匹配融合与冲突处理流程。处理完成后，结果自动注册为 PostGIS 成果图层。

### 本地文件模式

用于用户已有 Shapefile、GeoPackage、GeoJSON 等本地文件的场景。用户在右侧“本地处理工具箱”中填写输入和输出路径，系统先把结果保存到本地。需要统一管理或发布时，用户再手动选择“上传最近成果”或“选择成果上传”，将本地成果导入 PostGIS。

## 3. 当前代码分层

```text
MapTile_Fusion_1/
├── main.py                         # 桌面端启动入口，初始化 QGIS 和系统图标
├── mainWindow.py                   # 主窗口、地图画布、图层树、左右停靠面板
├── desktop_config.py               # 桌面端统一配置读取
├── config/
│   └── desktop_settings.json       # 服务地址、数据库、QGIS 路径、图标等配置
├── resources/
│   ├── app_icon.png                # 当前系统图标
│   └── qgis.ico                    # 默认回退图标
├── widgetAndDialog/
│   ├── LocalProcessingPanel.py     # 本地文件模式工具箱
│   └── ServerFusionPanel.py        # 数据库任务模式与成果加载面板
└── MapTileTool/FusionTool/
    ├── building.py                 # 建筑物级联匹配融合
    ├── conflict.py                 # 建筑物冲突检测
    ├── road.py                     # 道路融合
    ├── river.py                    # 水系线面融合
    └── lake.py                     # 湖泊融合
```

## 4. 配置方式

桌面端配置集中在：

```text
config/desktop_settings.json
```

常用字段：

```json
{
  "task_service_url": "http://127.0.0.1:8000",
  "db_host": "127.0.0.1",
  "db_port": "5432",
  "db_name": "osmspatial",
  "db_schema": "public",
  "db_user": "postgres",
  "tile_tools_visible": false
}
```

如果系统迁移到服务器，只需要把 `task_service_url` 和 `db_host` 改成服务器 IP。

## 5. 建议下一步重构

当前 UI 已经按主线收束，下一步建议重构算法入口，使数据库模式和本地文件模式共享统一任务配置：

```text
FusionJobConfig
  input_mode: postgis / file
  output_mode: local / postgis
  area_source
  source_tables 或 source_files
  raster_config
  algorithm_params
  publish_policy
```

建议新增：

```text
algorithm_adapter/
├── job_config.py
├── run_fusion_from_files.py
├── run_fusion_from_postgis.py
└── result_writer.py
```

这样论文中可以表述为“系统通过统一任务模型屏蔽数据来源差异，使本地文件与数据库范围两种模式共享同一套建筑物融合处理流程”。

## 6. 大范围任务升级方向

对于全国级任务，建议从 FastAPI 内部线程升级为独立 Worker：

```text
FastAPI
  创建任务 / 查询状态 / 上传成果

fusion_worker.py
  轮询任务表 / 执行算法 / 写日志 / 更新状态

system_fusion_tasks
  任务总状态

system_fusion_task_chunks
  分块状态 / 失败重跑 / 输出路径
```

论文中可以描述为“批处理协同层”，但当前实现不需要夸大为复杂微服务。

## 7. 2026-04-19 已完成的统一入口重构

为避免“数据库模式”和“本地文件模式”底层不一致，本次已完成第一阶段统一：

1. 本地工具箱增加统一任务描述输出（`jobConfig`）
   - 文件：`widgetAndDialog/LocalProcessingPanel.py`
   - 在匹配融合、冲突处理、完整流程、线面融合等工具执行后，返回统一结构：
   - `jobConfig`（标准化任务参数）
   - `jobSummary`（简要摘要）

2. 桌面端服务任务面板改为按统一模型组装请求
   - 文件：`widgetAndDialog/ServerFusionPanel.py`
   - 由界面参数构建 `build_postgis_job(...)`，并将 `jobConfig` 一并提交后端。
   - 兼容保留旧字段（`mode/areaTable/sourceTables/...`），避免影响现有接口和历史调用。

3. 后端任务服务切换到统一配置解析
   - 文件：`webgis_system/backend/app/services/tasks.py`
   - 统一使用 `FusionJobConfig.from_payload(...)` 读取任务参数。
   - 新增任务表字段 `job_config`（jsonb）保存标准化任务快照，便于复现实验与论文追溯。
   - 融合命令构建改为读取统一字段：`target_crs`、`algorithm_params`、`raster_config`。
   - 输入诊断接口同样走统一模型解析。

4. 兼容性处理
   - 文件：`webgis_system/backend/app/services/job_config.py`
   - `from_payload` 同时支持 `jobConfig` 与 `job_config` 两种写法。
   - 旧的顶层参数（`nJobs/matchWorkers/spatialNJobs/rProb/rHeight`）仍可自动合并，不影响旧前端。

该阶段完成后，系统已经具备“同一任务模型驱动两条输入线（PostGIS / 本地文件）”的基础能力。下一阶段可继续做“统一算法执行内核”与“大结果按范围分片加载”。

## 8. 复制整合后的本地目录（不删除原工程）

为方便系统迁移，已将服务端与算法核心复制到桌面工程下：

```text
MapTile_Fusion_1/
├── backend/                 # 复制自 webgis_system/backend
│   ├── app/
│   └── start_backend.ps1
├── algorithm_core/          # 复制的算法核心（run_gb_from_postgis.py 套件）
│   ├── run_gb_from_postgis.py
│   ├── main.py
│   ├── config.py
│   └── models/
├── runtime/                 # 后端运行期自动生成（outputs/uploads）
├── start_backend_local.bat  # 仅启动后端
└── start_desktop_system.bat # 先起后端，再起桌面端
```

说明：
- 本次为“复制整合”，原始工程 `C:\Users\10537\Desktop\pk_building_fusion_system - RESIS` 未删除。
- 新的 backend 默认从 `algorithm_core` 读取算法脚本，从 `runtime` 写任务输出与上传文件。
