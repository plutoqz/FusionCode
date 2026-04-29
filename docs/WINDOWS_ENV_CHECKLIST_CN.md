# Windows 环境条件清单（完整服务端 + 桌面端）

## 一、目标机器必须满足
1. Windows 10/11 64位
2. QGIS LTR 已安装（建议 3.28+）
3. Conda Python 环境（推荐 `pk_gis`, Python 3.11）
4. PostgreSQL + PostGIS 可用
5. C++ 可执行文件存在（如需 C++ 匹配）
6. Gurobi 安装与许可可用（如需 C++ 匹配）

## 二、数据库标准参数
- Host: `127.0.0.1`
- Port: `6543`
- DB: `pk_building`
- User: `pk_user`
- Password: `123456`
- Schema: `public`

## 三、Python 依赖（`pk_gis`）
```powershell
python -m pip install -U fastapi uvicorn python-multipart psycopg2-binary geopandas shapely rasterio scipy numpy pandas rtree
```

## 四、C++ 匹配器目录（推荐）
- `external_repos\TreeConstrPolyMatching_opt_idexport_transfer`
- 或 `external_repos\TreeConstrPolyMatching_opt_idexport`

可执行文件任一存在即可：
- `build_idexport\Release\TCPolygonMatching.exe`
- `build_vs2019\Release\TCPolygonMatching.exe`

## 五、启动与自检
1. 启动后端：`start_backend_local.bat`
2. 启动桌面：`start_desktop_system.bat`
3. 健康检查：`http://127.0.0.1:8000/api/system/health`

## 六、常见问题
- 后端连到 `postgres/5432`：说明环境变量未生效或配置被旧默认覆盖。
- C++ 回退 V8：检查 `DRS4BR_CPP_EXE` 是否指向实际 exe、Gurobi 是否可用。
- 桌面端打不开：检查 QGIS 是否安装、`python-qgis-ltr.bat` 是否存在。
