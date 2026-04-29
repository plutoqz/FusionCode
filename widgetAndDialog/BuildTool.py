import traceback
from qgis.core import QgsVectorLayer,QgsRasterLayer,QgsProject,QgsStyle,QgsSymbol,QgsWkbTypes,QgsSymbolLayer,Qgis,QgsFeatureRenderer,QgsPrintLayout
from qgis.gui import QgsRendererRasterPropertiesWidget,QgsSingleSymbolRendererWidget,QgsCategorizedSymbolRendererWidget
from PyQt5.QtCore import QModelIndex
from PyQt5.QtWidgets import QWidget,QDialog,QFileDialog
from ui.ToolGainbuild import Ui_widgetBuild
from MapTileTool.GainMapBuild import GetBuildFx
import os
import shutil
PROJECT = QgsProject.instance()

class BuildWindowWidgeter(QWidget,Ui_widgetBuild):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.InPathText.setText('打开tif文件')
        self.OutPathText.setText('选择输出路径')
        self.ClickFunc()

    def ClickFunc(self):
        self.InputPath.clicked.connect(self.OpenTiff)
        self.OutputPath.clicked.connect(self.SavePath)
        self.RunRoad.clicked.connect(self.RunRoadFunc)

    def OpenTiff(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开瓦片', '','GeoTiff(*.tif;*tiff;*TIF;*TIFF);;All Files(*);;JPEG(*.jpg;*.jpeg;*.JPG;*.JPEG);;*.png;;*.pdf')
        if getfilepath:
            self.InPathText.setPlainText(str(getfilepath))

    def SavePath(self):
        savefilepath, ext = QFileDialog.getSaveFileName(self,'输出文件地址','',"ALL (*.*)")
        if savefilepath:
            self.OutPathText.setPlainText(savefilepath)


    def update_progress(self, progress):
        self.progressBar.setValue(progress)


    def RunRoadFunc(self):
        print(self.InPathText.toPlainText())
        print(self.OutPathText.toPlainText())
        pathin = str(self.InPathText.toPlainText())
        pathout = str(self.OutPathText.toPlainText())
        pathin.replace('\\', '/')
        pathout.replace('\\', '/')
        GetBuildFx(pathin,pathout,callback=self.update_progress)
        print('完成')