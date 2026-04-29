# 系统打包与迁移（到他人电脑）

## 1. 打包（Windows）
在项目根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_portable.ps1
```

输出位置：`dist/Drs4br_Fusion_sysytem_portable_*.zip`

### 可选：包含 C++ 仓库
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_portable.ps1 -IncludeCppRepo
```

## 2. 目标机器解压后需要准备
- Python/Conda 环境（推荐 `pk_gis`）
- PostgreSQL/PostGIS（或可访问远程实例）
- 如需 C++ 匹配：Gurobi + C++ 编译产物 `TCPolygonMatching`

## 3. Linux 启动（目标机器）
```bash
cd Drs4br_Fusion_sysytem
chmod +x scripts/start_backend_linux.sh
./scripts/start_backend_linux.sh
```

如需覆盖默认参数，可先导出环境变量，例如：
```bash
export GIS_DB_PORT=6543
export GIS_DB_NAME=pk_building
export GIS_DB_USER=pk_user
export GIS_DB_PASSWORD=123456
export DRS4BR_CPP_REPO=/path/to/external_repos/TreeConstrPolyMatching_opt_idexport_transfer
export DRS4BR_CPP_EXE=/path/to/build_linux/TCPolygonMatching
./scripts/start_backend_linux.sh
```

## 4. 迁移要点
- 已去除对固定 Windows 绝对路径的依赖。
- C++ 路径支持：任务参数 > 环境变量 > 项目内自动探测。
- 建议保留目录结构：`external_repos/*` 与 `algorithm_core` 同级于 `backend`。
