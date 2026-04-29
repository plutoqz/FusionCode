import traceback
from qgis.core import QgsVectorLayer,QgsRasterLayer,QgsProject,QgsStyle,QgsSymbol,QgsWkbTypes,QgsSymbolLayer,Qgis,QgsFeatureRenderer,QgsPrintLayout
from qgis.gui import QgsRendererRasterPropertiesWidget,QgsSingleSymbolRendererWidget,QgsCategorizedSymbolRendererWidget
from PyQt5.QtCore import QModelIndex
from PyQt5.QtWidgets import QWidget,QDialog,QFileDialog
from ui.ToolGainword import Ui_widgetWord
from ui.ToolGainroad import Ui_widgetRoad
from MapTileTool.GainMapWord import toShp

import os
import shutil
PROJECT = QgsProject.instance()

class ToolWindowWidgeter(QWidget,Ui_widgetWord):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.OpenFilePath.setText('打开tif文件')
        self.OutPathText.setText('选择输出路径')
        self.ClickFunc()

    def ClickFunc(self):
        self.InputPath.clicked.connect(self.OpenTiff)
        self.OutputPath.clicked.connect(self.SavePath)
        self.RunPaddle.clicked.connect(self.RunPadddleFunc)

    def OpenTiff(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开瓦片', '','GeoTiff(*.tif;*tiff;*TIF;*TIFF);;All Files(*);;JPEG(*.jpg;*.jpeg;*.JPG;*.JPEG);;*.png;;*.pdf')
        if getfilepath:
            self.OpenFilePath.setPlainText(str(getfilepath))

    def SavePath(self):
        savefilepath, ext = QFileDialog.getSaveFileName(self,'输出文件地址','',"ALL (*.*)")
        if savefilepath:
            self.OutPathText.setPlainText(savefilepath)

    def update_progress(self, progress):
        self.progressBar.setValue(progress)

    def RunPadddleFunc(self):
        print(self.OpenFilePath.toPlainText())
        print(self.OutPathText.toPlainText())
        pathin = str(self.OpenFilePath.toPlainText())
        pathout = str(self.OutPathText.toPlainText())
        pathin.replace('\\', '/')
        pathout.replace('\\', '/')
        # 文字识别，结果输出为shp文件
        toShp(pathin, pathout, 'ur', callback=self.update_progress)
        # pathutf = r"E:\Document-wl\projectfile\Pro1\code\QGISProject\resource\pinjie_rslt.cpg"

        # shutil.copy(pathutf,)
