# 新机器自动化安装（Windows）

## 方式 1：双击
- 双击项目根目录的 `setup_windows_auto.bat`

它会自动做：
- 检查/创建 `pk_gis` 环境（Python 3.11）
- 安装关键 Python 包
- 生成 `backend/.env.windows`
- 自动探测 C++ 可执行文件并写入配置
- 修正桌面默认 DB 参数
- 运行环境体检

## 方式 2：PowerShell
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\windows_bootstrap.ps1 -ProjectRoot .
powershell -ExecutionPolicy Bypass -File .\scripts\windows_healthcheck.ps1 -ProjectRoot .
```

## 可选：自动安装基础软件（需管理员）
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\windows_bootstrap.ps1 -ProjectRoot . -InstallBaseApps
```

## 安装后启动
1. `start_backend_local.bat`
2. `start_desktop_system.bat`
3. 在桌面端测试连接 `http://127.0.0.1:8000`
