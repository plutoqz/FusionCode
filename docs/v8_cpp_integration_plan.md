# V8 + C++ 双路线整合整理（2026-04-23）

## 1. 当前结论（已核查）

- `MapTile_Fusion_1/algorithm_core` 基本是从 `pk_building_fusion_system - RESIS` 复制过来的算法核心。
- 你说的两条路线目前确实同时存在：
  - `V8` 路线：`algorithm_core/models/matching_engine.py` + `spatial_optimizer*.py`（Python 主流程）。
  - `C++` 路线：`external_repos/TreeConstrPolyMatching_opt_idexport`（C++ 匹配 + Python 道路诊断/级联融合）。

## 2. 两套系统关键入口对照

### A. MapTile_Fusion_1（桌面/服务统一主干）

- 桌面入口：`F:/瓦片系统/MapTile_Fusion_1/main.py`
- 本地/服务统一适配：`F:/瓦片系统/MapTile_Fusion_1/algorithm_adapter.py`
- 算法核心：`F:/瓦片系统/MapTile_Fusion_1/algorithm_core/`
  - V8 匹配：`algorithm_core/models/matching_engine.py`
  - 冲突优化：`algorithm_core/models/spatial_optimizer.py`
  - 冲突优化（legacy）：`algorithm_core/models/spatial_optimizer_legacy.py`

### B. RESIS（研究/实验母工程）

- 主流程入口：`C:/Users/10537/Desktop/pk_building_fusion_system - RESIS/main.py`
- C++ 外部仓：
  - `C:/Users/10537/Desktop/pk_building_fusion_system - RESIS/external_repos/TreeConstrPolyMatching_opt_idexport`
  - C++ 可执行全流程脚本：`.../scripts/run_fullflow_roadrules_v1.ps1`
  - C++ 匹配后道路诊断：`.../scripts/extract_road_anomalies_side_rules.py`
  - 级联融合：`.../scripts/cascade_fusion_prototype.py`

## 3. 已比对出的核心差异（MapTile vs RESIS）

- `algorithm_core/main.py`：一致。
- `algorithm_core/models/matching_engine.py`：一致（V8 逻辑一致）。
- `algorithm_core/models/temporal_validator.py`：一致。
- `algorithm_core/models/spatial_optimizer.py`：MapTile 有增强（含道路冲突倍率等附加参数与逻辑）。
- `algorithm_core/models/spatial_optimizer_legacy.py`：`overlap_min_area` 参数值不同。
- `algorithm_core/run_gb_from_postgis.py`：MapTile 多了 `roads_shifted`/`roads_clean` 输出及指标字段。
- `algorithm_core/config.py`：RESIS 里存在绝对路径（`D:\毕业论文\范围\osm_road1.shp`），MapTile 更可迁移。

## 4. 推荐整合策略（最稳）

以 `MapTile_Fusion_1` 作为统一主干，保留其当前增强过的 V8 + 冲突流程；将 C++ 路线作为“可切换外部引擎”接入，不直接覆盖当前主干算法文件。

原因：

- 你当前桌面系统、后端和任务模型已经围绕 `MapTile_Fusion_1` 打通。
- C++ 路线目前是“外部匹配 + Python 诊断/级联融合”体系，直接替换会打断现有任务链。
- 外挂式接入更便于论文实验对比（同一输入下对比 V8 与 C++）。

## 5. 推荐目录组织（不破坏原工程）

```text
F:/瓦片系统/MapTile_Fusion_1
├── algorithm_core/                 # 现有 V8 + 冲突主干（保留）
├── backend/                        # 现有任务服务（保留）
├── integration/
│   ├── run_cpp_fullflow.ps1        # 新增：从本工程调 C++ 全流程
│   └── ENGINE_PATHS.example.json   # 新增：双路线路径模板
└── docs/
    └── v8_cpp_integration_plan.md  # 本文档
```

## 6. 你现在可以怎么用

### 跑 V8 路线（当前默认）

- 继续走 `MapTile_Fusion_1` 现有桌面工具箱/后端任务。

### 跑 C++ 路线（新增统一入口）

- 在 `MapTile_Fusion_1/integration` 下执行 `run_cpp_fullflow.ps1`。
- 该脚本会调用 RESIS 外部仓的 `run_fullflow_roadrules_v1.ps1`。

## 7. 下一步（可选，我可以继续帮你做）

- 在 `algorithm_adapter.py` 增加 `engine = v8|cpp` 参数开关，把 C++ 路线也挂到桌面 UI 的同一按钮上。
- 把 C++ 流程输出自动回写到 `MapTile_Fusion_1/runtime`，让成果加载和发布路径统一。
