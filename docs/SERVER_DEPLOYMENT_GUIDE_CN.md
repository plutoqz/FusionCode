# Drs4br 服务端使用指南（Linux + Windows 桌面端）

## 1. 目标
- Linux 运行后端任务服务（FastAPI）。
- Windows 桌面端远程提交任务、查看状态、预览结果。
- 算法链路：`C++ 匹配 + Z1R3 冲突处理`。

## 2. 关键目录
- 项目根目录：`Drs4br_Fusion_sysytem`
- 后端：`backend`
- 算法核心：`algorithm_core`
- C++ 仓库推荐位置：
  - `external_repos/TreeConstrPolyMatching_opt_idexport_transfer`
  - 或 `external_repos/TreeConstrPolyMatching_opt_idexport`

## 3. 数据库配置（推荐）
- Host: `127.0.0.1`
- Port: `6543`
- DB: `pk_building`
- User: `pk_user`
- Password: `123456`
- Schema: `public`

## 4. 启动服务（Linux）
在项目根目录执行：

```bash
source /home/ta/miniconda3/bin/activate pk_gis
cd /data/pk_fusion_data/PK_FUSION_SYSTEM/Drs4br_Fusion_sysytem/backend

export GIS_DB_HOST=127.0.0.1
export GIS_DB_PORT=6543
export GIS_DB_NAME=pk_building
export GIS_DB_USER=pk_user
export GIS_DB_PASSWORD=123456
export GIS_DB_SCHEMA=public

export FUSION_ALGORITHM_ROOT=/data/pk_fusion_data/PK_FUSION_SYSTEM/Drs4br_Fusion_sysytem/algorithm_core
export WEBGIS_RUNTIME_ROOT=/data/pk_fusion_data/PK_FUSION_SYSTEM/Drs4br_Fusion_sysytem/runtime
export FUSION_PYTHON=/home/ta/miniconda3/envs/pk_gis/bin/python
export OGR2OGR_PATH=/home/ta/miniconda3/bin/ogr2ogr

export FUSION_SERVER_ALGO_MODE=drs4br_cpp_z1r3
export DRS4BR_MATCH_ENGINE=cpp
# 可选：手动指定 C++ 可执行文件；不设也会自动探测
# export DRS4BR_CPP_EXE=/.../external_repos/TreeConstrPolyMatching_opt_idexport_transfer/build_linux/TCPolygonMatching

pkill -f "uvicorn app.main:app --host 0.0.0.0 --port 8000" || true
nohup python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 >/tmp/drs4br_uvicorn.log 2>&1 &
curl -sS http://127.0.0.1:8000/api/system/health
```

## 5. Windows 桌面端填写
- 任务服务地址：
  - 局域网：`http://<Linux_IP>:8000`
  - 公网映射：`http://<公网IP>:8000`
- 点击“测试连接”后，数据库参数应为：
  - `127.0.0.1:6543 / pk_building / pk_user / public`

## 6. 常见故障
- `password authentication failed for user "postgres"`
  - 启动时 DB 环境变量丢失，回退到默认账号；重新设置 `GIS_DB_*`。
- `C++ matcher repository not found`
  - C++ 目录不在推荐位置，或未设 `DRS4BR_CPP_REPO`。
- `TCPolygonMatching not found`
  - C++ 未编译，或 `DRS4BR_CPP_EXE` 未指向正确可执行文件。

## 7. 验收标准
- `GET /api/system/health` 返回 `status=ok`。
- 单网格任务（如 `grid_id=133`）可 `SUCCESS`。
- 日志含 `匹配引擎: C++`，且不出现 `自动回退到 V8`。
