# Windows 最低依赖清单（含 C++ 可执行版）

## A. 必须安装（不装就跑不起来）
- Windows 10/11 x64
- QGIS LTR（用于桌面端和图层预览）
- Python 3.11（建议 Conda 环境 `pk_gis`）
- PostgreSQL + PostGIS（本机或可访问远端）
- Gurobi 13（至少运行库 + 有效 license）

## B. Python 必需包（后端 + 算法）
```powershell
python -m pip install -U fastapi uvicorn python-multipart psycopg2-binary geopandas shapely rasterio scipy numpy pandas rtree
```

## C. 数据库标准参数（统一）
- host: `127.0.0.1`
- port: `6543`
- db: `pk_building`
- user: `pk_user`
- password: `123456`
- schema: `public`

## D. C++ 可执行文件要求
项目内应有：
- `external_repos\TreeConstrPolyMatching_opt_idexport_transfer\build_idexport\Release\TCPolygonMatching.exe`
- 同目录 `gmp-10.dll`、`mpfr-6.dll`

运行时还需要：
- `C:\gurobi1301\win64\bin` 在 `PATH` 中（或通过 `GUROBI_HOME` 自动注入）

## E. 启动顺序
1. 双击 `start_backend_local.bat`
2. 双击 `start_desktop_system.bat`
3. 在桌面端测试连接 `http://127.0.0.1:8000`

## F. 常见报错速查
- `password authentication failed for user "postgres"`  
  说明 DB 配置回退到旧默认；请改为 `pk_user@6543/pk_building`。
- `C++ matcher repository not found`  
  检查 `external_repos` 目录是否在项目根下。
- `C++ 匹配失败，回退 V8`  
  优先检查 `TCPolygonMatching.exe`、`gurobi_cl`、`GRB_LICENSE_FILE`。
