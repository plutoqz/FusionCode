# Windows 从零安装到可运行（完整顺序）

适用目录：`C:\Users\<你>\Desktop\D4F_PORTABLE_ULTRA_SHORTPATH`

## 1. 必装软件（按顺序）

1. 安装 Miniconda（推荐）
   - 下载：[https://docs.conda.io/en/latest/miniconda.html](https://docs.conda.io/en/latest/miniconda.html)
   - 建议安装到：`C:\Users\<你>\miniconda3`

2. 安装 PostgreSQL（或确认已有可用 PostGIS 数据库）
   - 你当前项目默认：`127.0.0.1:6543 / pk_building / pk_user / 123456`
   - 如果你已有数据库，可跳过新装。

3. 安装 QGIS（只用于桌面端界面，不影响后端 API）
   - 下载：[https://qgis.org/download/](https://qgis.org/download/)
   - 推荐 QGIS LTR。

4. 安装 Gurobi（C++ 匹配必须）
   - 下载：[https://www.gurobi.com/downloads/](https://www.gurobi.com/downloads/)
   - 安装后确认有：`C:\gurobi1301\win64\bin\gurobi_cl.exe`
   - 配好许可证（`grbgetkey` 或 `GRB_LICENSE_FILE`）。

## 2. 解压项目（路径尽量短）

建议解压到：

`C:\D4F\D4F_PORTABLE_ULTRA_SHORTPATH`

不要放太深目录，避免路径超长。

## 3. 一键初始化

在项目根目录双击：

`setup_windows_auto.bat`

它会：
- 自动找 conda
- 自动创建/使用 `pk_gis`
- 安装 Python 依赖
- 写入 `backend\.env.windows`
- 检测 C++ 可执行文件

## 4. 启动后端

双击：

`start_backend_local.bat`

看到 `Uvicorn running on ...:8000` 说明成功。

## 5. 健康检查

浏览器或命令行访问：

`http://127.0.0.1:8000/api/system/health`

## 6. 启动桌面端

双击：

`start_desktop_system.bat`

如果打不开，先确认 QGIS 已安装。

## 7. 常见问题

1. `pk_gis python not found`
   - 重新运行 `setup_windows_auto.bat`（已改为自动探测 conda env）。

2. C++ 回退到 V8
   - 检查：
     - `external_repos\TreeConstrPolyMatching_opt_idexport_transfer\TCPolygonMatching.exe` 是否存在
     - Gurobi 是否安装 + 许可证是否有效

3. 后端起不来（数据库认证失败）
   - 检查 `backend\.env.windows` 中 DB 账号密码是否与本机数据库一致。

