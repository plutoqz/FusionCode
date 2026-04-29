# 环境需求说明（可迁移部署）

## 1. 操作系统
- Linux: Ubuntu 20.04/22.04/24.04（推荐）
- Windows: 桌面端运行环境（用于远程提交任务与查看结果）

## 2. Python 与依赖
- 推荐环境：`conda env: pk_gis`（Python 3.11）
- 后端依赖：`fastapi`, `uvicorn`, `python-multipart`, `psycopg2`
- 算法依赖：`geopandas`, `shapely`, `rasterio`, `numpy`, `pandas`, `scipy`, `rtree`

## 3. 空间数据库
- PostgreSQL + PostGIS
- 推荐实例参数：
  - Host: `127.0.0.1`
  - Port: `6543`
  - DB: `pk_building`
  - User: `pk_user`
  - Password: `123456`
  - Schema: `public`

## 4. C++ 匹配器
- 仓库目录（项目内）：
  - `external_repos/TreeConstrPolyMatching_opt_idexport_transfer`
  - 或 `external_repos/TreeConstrPolyMatching_opt_idexport`
- 目标可执行文件：
  - Linux: `build_linux/TCPolygonMatching`
  - Windows: `build_idexport/Release/TCPolygonMatching.exe`（或 `build_vs2019/...`）

## 5. Gurobi（仅 C++ 路线需要）
- Linux 建议：
  - `GUROBI_HOME=/opt/gurobi_linux64`
  - `LD_LIBRARY_PATH=$GUROBI_HOME/lib:$LD_LIBRARY_PATH`
  - `GRB_LICENSE_FILE=<你的 license 路径>`

## 6. 网络与访问
- 后端监听：`0.0.0.0:8000`
- 桌面端访问地址：
  - 局域网：`http://<Linux内网IP>:8000`
  - 公网映射：`http://<公网IP>:8000`

## 7. 路径策略（重要）
- 系统已改为“相对路径 + 环境变量优先”：
  - 优先读取 `cpp_repo`/`cpp_exe` 参数
  - 其次读取 `DRS4BR_CPP_REPO`/`DRS4BR_CPP_EXE`
  - 最后自动在项目内 `external_repos` 探测
- 不再依赖固定的 Windows 绝对路径。
