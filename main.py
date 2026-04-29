from qgis.PyQt import QtCore
from qgis.core import QgsApplication
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
import os
import traceback
from desktop_config import APP_DIR, APP_SETTINGS
from mainWindow import MainWindow


def find_app_icon():
    """Prefer a custom system icon, then fall back to the bundled QGIS icon."""
    for name in APP_SETTINGS.icon_candidates:
        icon_path = APP_DIR / "resources" / name
        if icon_path.exists():
            icon = QIcon(str(icon_path))
            if not icon.isNull():
                return icon
    return QIcon()


if __name__ == '__main__':
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_SETTINGS.app_id)
        except Exception:
            pass

    # 设置QGIS应用程序前缀路径，指向QGIS安装目录中的qgis-ltr文件夹
    # 请根据实际安装路径修改此值
    QgsApplication.setPrefixPath(APP_SETTINGS.qgis_prefix_path, True)

    # 启用高DPI缩放支持，确保在高分辨率屏幕上显示正常
    QgsApplication.setAttribute(Qt.AA_EnableHighDpiScaling)

    # 创建QGIS应用程序实例
    # 第一个参数[]表示命令行参数，第二个参数True表示启用GUI界面
    app = QgsApplication([], True)
    app_icon = find_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    # 初始化QGIS核心库，加载插件和数据提供者
    app.initQgis()

    # 创建并显示主窗口
    mainWindow = MainWindow()
    if not app_icon.isNull():
        mainWindow.setWindowIcon(app_icon)
    mainWindow.show()


    # 进入应用程序主循环，等待用户交互
    app.exec_()

    # 应用程序退出后，释放QGIS资源
    app.exitQgis()
