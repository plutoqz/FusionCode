from __future__ import annotations

import sys
import traceback
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QAction, QApplication, QComboBox, QDockWidget, QFileDialog, QLabel, QMainWindow, QMessageBox, QStatusBar, QVBoxLayout
from qgis.core import QgsCoordinateReferenceSystem, QgsLayerTreeModel, QgsProject
from qgis.gui import QgsLayerTreeMapCanvasBridge, QgsLayerTreeView, QgsMapCanvas, QgsMapToolPan

from desktop_config import APP_SETTINGS
from qgisUtils import addMapLayer, menuProvider, readRasterFile, readVectorFile
from ui.myWindow import Ui_MainWindow
from widgetAndDialog import (
    BuildWindowWidgeter,
    FusionPOIWindowWidgeter,
    GetFacilityWindowWidgeter,
    LocalProcessingPanel,
    RoadWindowWidgeter,
    ServerFusionPanel,
    ToolWindowWidgeter,
    WaterWindowWidgeter,
)


PROJECT = QgsProject.instance()


class MainWindow(QMainWindow, Ui_MainWindow):
    """Main Qt/QGIS window for fusion workflow."""

    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.setWindowTitle(APP_SETTINGS.app_title)
        self.firstAdd = True
        self.setAcceptDrops(True)

        self._init_map_canvas()
        self._init_layer_tree()
        self._init_status_bar()
        self._init_pan_tool()

        self.old_hook = sys.excepthook
        sys.excepthook = self.catch_exceptions

        self.applyModernWorkspaceStyle()
        self.initServerFusionDock()
        self.initLocalProcessingDock()
        self.initOptionalModuleSwitches()
        self.rebuildPrimaryToolbar()
        self.connectFunc()

    def _init_layer_tree(self):
        layout = QVBoxLayout(self.dockWidgetContents)
        self.layerTreeView = QgsLayerTreeView(self)
        layout.addWidget(self.layerTreeView)

        self.model = QgsLayerTreeModel(PROJECT.layerTreeRoot(), self)
        self.model.setFlag(QgsLayerTreeModel.AllowNodeRename)
        self.model.setFlag(QgsLayerTreeModel.AllowNodeReorder)
        self.model.setFlag(QgsLayerTreeModel.AllowNodeChangeVisibility)
        self.model.setFlag(QgsLayerTreeModel.ShowLegendAsTree)
        self.model.setAutoCollapseLegendNodes(10)
        self.layerTreeView.setModel(self.model)

        self.rightMenuProv = menuProvider(self)
        self.layerTreeView.setMenuProvider(self.rightMenuProv)

    def _init_map_canvas(self):
        self.mapCanvas = QgsMapCanvas(self)
        frame_layout = QVBoxLayout(self.frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.addWidget(self.mapCanvas)
        self.mapCanvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        self.layerTreeBridge = QgsLayerTreeMapCanvasBridge(PROJECT.layerTreeRoot(), self.mapCanvas, self)

    def _init_status_bar(self):
        self.statusBar = QStatusBar()
        self.statusBar.setStyleSheet("color: black; border: none")

        self.statusXY = QLabel("{:<40}".format(""))
        self.statusBar.addWidget(self.statusXY, 1)

        self.statusScaleLabel = QLabel("比例尺")
        self.statusScaleComboBox = QComboBox(self)
        self.statusScaleComboBox.setFixedWidth(120)
        self.statusScaleComboBox.addItems(
            ["1:500", "1:1000", "1:2500", "1:5000", "1:10000", "1:25000", "1:100000", "1:500000", "1:1000000"]
        )
        self.statusScaleComboBox.setEditable(True)
        self.statusBar.addWidget(self.statusScaleLabel)
        self.statusBar.addWidget(self.statusScaleComboBox)

        self.statusCrsLabel = QLabel(
            f"坐标系: {self.mapCanvas.mapSettings().destinationCrs().description()}-"
            f"{self.mapCanvas.mapSettings().destinationCrs().authid()}"
        )
        self.statusBar.addWidget(self.statusCrsLabel)
        self.setStatusBar(self.statusBar)

    def _init_pan_tool(self):
        self.actionPan = QAction("移动", self)
        self.actionPan.setCheckable(True)
        self.actionPan.triggered.connect(self.pan)
        self.toolPan = QgsMapToolPan(self.mapCanvas)
        self.toolPan.setAction(self.actionPan)

    def applyModernWorkspaceStyle(self):
        self.setWindowTitle(APP_SETTINGS.app_title)
        if hasattr(self, "dockWidget"):
            self.dockWidget.setWindowTitle("图层管理")
        if hasattr(self, "toolBar"):
            self.toolBar.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            self.toolBar.setMovable(False)

        self.setStyleSheet(
            """
            QMainWindow { background: #eef4f6; }
            QMenuBar {
                background: #0f2d3f;
                color: white;
                padding: 4px 8px;
                font-family: "Microsoft YaHei UI";
            }
            QMenuBar::item { background: transparent; padding: 7px 12px; border-radius: 6px; }
            QMenuBar::item:selected { background: #1f7a8c; }
            QMenu { background: white; border: 1px solid #d8e4ea; padding: 6px; }
            QMenu::item { padding: 7px 24px; }
            QMenu::item:selected { color: white; background: #1f7a8c; }
            QToolBar {
                background: #f8fbfc;
                border: none;
                border-bottom: 1px solid #d8e4ea;
                spacing: 6px;
                padding: 6px;
            }
            QToolButton { border: none; border-radius: 8px; padding: 6px 8px; color: #18384a; }
            QToolButton:hover { background: #dff1f4; }
            QDockWidget {
                titlebar-close-icon: none;
                titlebar-normal-icon: none;
                font-family: "Microsoft YaHei UI";
                color: #18384a;
            }
            QDockWidget::title {
                background: #f8fbfc;
                border: 1px solid #d8e4ea;
                padding: 8px;
                font-weight: 700;
            }
            QStatusBar {
                background: #f8fbfc;
                border-top: 1px solid #d8e4ea;
                color: #18384a;
            }
            """
        )

    def initServerFusionDock(self):
        self.serverFusionDock = QDockWidget("服务端融合任务", self)
        self.serverFusionDock.setObjectName("serverFusionDock")
        self.serverFusionPanel = ServerFusionPanel(self.mapCanvas, self, APP_SETTINGS)
        self.serverFusionDock.setWidget(self.serverFusionPanel)
        self.addDockWidget(Qt.RightDockWidgetArea, self.serverFusionDock)

        self.actionServerFusion = QAction("服务端融合任务", self)
        self.actionServerFusion.setCheckable(True)
        self.actionServerFusion.setChecked(True)
        self.actionServerFusion.triggered.connect(self.serverFusionDock.setVisible)
        self.serverFusionDock.visibilityChanged.connect(self.actionServerFusion.setChecked)

        self.menuSystem = self.menuBar().addMenu("系统任务")
        self.menuSystem.addAction(self.actionServerFusion)

    def initLocalProcessingDock(self):
        self.localProcessingDock = QDockWidget("本地处理工具箱", self)
        self.localProcessingDock.setObjectName("localProcessingDock")
        self.localProcessingPanel = LocalProcessingPanel(self.mapCanvas, self, APP_SETTINGS)
        self.localProcessingDock.setWidget(self.localProcessingPanel)
        self.addDockWidget(Qt.RightDockWidgetArea, self.localProcessingDock)
        self.tabifyDockWidget(self.serverFusionDock, self.localProcessingDock)

        self.actionLocalProcessing = QAction("本地处理工具箱", self)
        self.actionLocalProcessing.setCheckable(True)
        self.actionLocalProcessing.setChecked(True)
        self.actionLocalProcessing.triggered.connect(self.localProcessingDock.setVisible)
        self.localProcessingDock.visibilityChanged.connect(self.actionLocalProcessing.setChecked)
        self.menuSystem.addAction(self.actionLocalProcessing)

        self.localProcessingDock.raise_()

    def initOptionalModuleSwitches(self):
        self.tileModuleActions = [
            self.actionGainWord,
            self.actionGainRoad,
            self.actionGainBuild,
            self.actionGainWater,
            self.actionFusionPoi,
            self.actionFacility,
        ]
        self.actionToggleTileTools = QAction("显示瓦片/识别辅助模块", self)
        self.actionToggleTileTools.setCheckable(True)
        self.actionToggleTileTools.setChecked(APP_SETTINGS.tile_tools_visible)
        self.actionToggleTileTools.triggered.connect(self.setTileToolsVisible)
        self.menuSystem.addSeparator()
        self.menuSystem.addAction(self.actionToggleTileTools)
        self.setTileToolsVisible(APP_SETTINGS.tile_tools_visible)

    def rebuildPrimaryToolbar(self):
        """Only keep concise quick actions on the bottom toolbar."""
        if not hasattr(self, "toolBar"):
            return
        self.toolBar.clear()
        self.toolBar.addAction(self.actionOpenShp)
        self.toolBar.addAction(self.actionOpenRaster)
        self.toolBar.addAction(self.actionPan)

    def setTileToolsVisible(self, visible):
        if hasattr(self, "menuTool"):
            self.menuTool.menuAction().setVisible(visible)
        if hasattr(self, "menuTool_RH"):
            self.menuTool_RH.menuAction().setVisible(visible)
        for action in getattr(self, "tileModuleActions", []):
            action.setVisible(visible)
        if hasattr(self, "actionToggleTileTools"):
            self.actionToggleTileTools.blockSignals(True)
            self.actionToggleTileTools.setChecked(visible)
            self.actionToggleTileTools.blockSignals(False)

    def showLocalProcessingTool(self, tool_key=None):
        self.localProcessingDock.show()
        self.localProcessingDock.raise_()
        if tool_key and hasattr(self, "localProcessingPanel"):
            self.localProcessingPanel.set_current_tool(tool_key)

    def connectFunc(self):
        self.mapCanvas.xyCoordinates.connect(self.showXY)
        self.mapCanvas.scaleChanged.connect(self.showScale)
        self.mapCanvas.destinationCrsChanged.connect(self.showCrs)
        self.statusScaleComboBox.editTextChanged.connect(self.changeScaleForString)

        self.actionOpenRaster.triggered.connect(self.actionOpenRasterTriggered)
        self.actionOpenShp.triggered.connect(self.actionOpenShpTriggered)
        self.actionGainWord.triggered.connect(self.actionGainWordTriggered)
        self.actionGainRoad.triggered.connect(self.actionGainRoadTriggered)
        self.actionGainBuild.triggered.connect(self.actionGainBuildTriggered)
        self.actionGainWater.triggered.connect(self.actionGainWaterTriggered)
        self.actionFusionPoi.triggered.connect(self.actionFusionPOITriggered)
        self.actionFacility.triggered.connect(self.actionGetFacilityTriggered)

        self.createMergeMenu()

    def createMergeMenu(self):
        menu_bar = self.menuBar()

        self.menuMerge = menu_bar.addMenu("线面融合")
        self.actionFullPipeline = QAction("完整流程（匹配+冲突）", self)
        self.actionMatchFusion = QAction("匹配融合", self)
        self.actionMergeWater = QAction("水系融合", self)
        self.actionMergeRoads = QAction("道路融合", self)
        self.actionMergeLakes = QAction("湖泊融合", self)

        self.menuMerge.addAction(self.actionFullPipeline)
        self.menuMerge.addAction(self.actionMatchFusion)
        self.menuMerge.addSeparator()
        self.menuMerge.addAction(self.actionMergeWater)
        self.menuMerge.addAction(self.actionMergeRoads)
        self.menuMerge.addAction(self.actionMergeLakes)

        self.actionFullPipeline.triggered.connect(lambda: self.showLocalProcessingTool("full_pipeline"))
        self.actionMatchFusion.triggered.connect(lambda: self.showLocalProcessingTool("matching_fusion"))
        self.actionMergeWater.triggered.connect(lambda: self.showLocalProcessingTool("river"))
        self.actionMergeRoads.triggered.connect(lambda: self.showLocalProcessingTool("road"))
        self.actionMergeLakes.triggered.connect(lambda: self.showLocalProcessingTool("lake"))

        self.menuConflictDetection = menu_bar.addMenu("冲突检测")
        self.actionConflictProcess = QAction("冲突处理", self)
        self.menuConflictDetection.addAction(self.actionConflictProcess)
        self.actionConflictProcess.triggered.connect(lambda: self.showLocalProcessingTool("conflict_processing"))

    def showXY(self, point):
        self.statusXY.setText(f"{point.x():.6f}, {point.y():.6f}")

    def showScale(self, scale):
        self.statusScaleComboBox.setEditText(f"1:{int(scale)}")

    def showCrs(self):
        map_setting = self.mapCanvas.mapSettings()
        self.statusCrsLabel.setText(
            f"坐标系: {map_setting.destinationCrs().description()}-{map_setting.destinationCrs().authid()}"
        )

    def changeScaleForString(self, text):
        try:
            left, right = text.split(":")[0], text.split(":")[-1]
            if int(left) == 1 and int(right) > 0 and int(right) != int(self.mapCanvas.scale()):
                self.mapCanvas.zoomScale(int(right))
                self.mapCanvas.zoomWithCenter()
        except Exception:
            pass

    def pan(self):
        self.mapCanvas.setMapTool(self.toolPan)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        for file_path in paths:
            if not file_path:
                continue
            suffix = Path(file_path).suffix.lower()
            if suffix in {".tif", ".tiff", ".gtiff", ".png", ".jpg", ".jpeg", ".pdf"}:
                self.addRasterLayer(file_path)
            elif suffix in {".shp", ".gpkg", ".geojson", ".kml"}:
                self.addVectorLayer(file_path)
            else:
                QMessageBox.about(self, "警告", f"{file_path} 是不支持的文件类型。")

    def catch_exceptions(self, ty, value, trace):
        tb = "".join(traceback.format_exception(ty, value, trace))
        QMessageBox.about(self, "错误", tb)
        self.old_hook(ty, value, trace)

    def actionOpenRasterTriggered(self):
        data_file, _ = QFileDialog.getOpenFileName(
            self,
            "打开",
            "",
            "GeoTiff (*.tif *.tiff *.TIF *.TIFF);;JPEG (*.jpg *.jpeg *.JPG *.JPEG);;PNG (*.png);;PDF (*.pdf);;All Files (*)",
        )
        if data_file:
            self.addRasterLayer(data_file)

    def actionOpenShpTriggered(self):
        data_file, _ = QFileDialog.getOpenFileName(
            self,
            "打开",
            "",
            "ShapeFile (*.shp);;GeoPackage (*.gpkg);;GeoJSON (*.geojson);;KML (*.kml);;All Files (*)",
        )
        if data_file:
            self.addVectorLayer(data_file)

    def actionGainWordTriggered(self):
        self.aw = ToolWindowWidgeter()
        self.aw.show()

    def actionGainRoadTriggered(self):
        self.bw = RoadWindowWidgeter()
        self.bw.show()

    def actionGainBuildTriggered(self):
        self.cw = BuildWindowWidgeter()
        self.cw.show()

    def actionGainWaterTriggered(self):
        self.dw = WaterWindowWidgeter()
        self.dw.show()

    def actionFusionPOITriggered(self):
        self.ew = FusionPOIWindowWidgeter()
        self.ew.show()

    def actionGetFacilityTriggered(self):
        self.fw = GetFacilityWindowWidgeter()
        self.fw.show()

    def addRasterLayer(self, rasterFilePath):
        rasterLayer = readRasterFile(rasterFilePath)
        if self.firstAdd:
            addMapLayer(rasterLayer, self.mapCanvas, True)
            self.firstAdd = False
        else:
            addMapLayer(rasterLayer, self.mapCanvas)

    def addVectorLayer(self, vectorFilePath):
        vectorLayer = readVectorFile(vectorFilePath)
        if self.firstAdd:
            addMapLayer(vectorLayer, self.mapCanvas, True)
            self.firstAdd = False
        else:
            addMapLayer(vectorLayer, self.mapCanvas)
