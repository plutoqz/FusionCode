import traceback
from qgis.core import QgsVectorLayer,QgsRasterLayer,QgsProject,QgsStyle,QgsSymbol,QgsWkbTypes,QgsSymbolLayer,Qgis,QgsFeatureRenderer,QgsPrintLayout
from qgis.gui import QgsRendererRasterPropertiesWidget,QgsSingleSymbolRendererWidget,QgsCategorizedSymbolRendererWidget
from PyQt5.QtCore import QModelIndex
from PyQt5.QtWidgets import QWidget,QDialog,QFileDialog

from ui.ToolPoiFusion import Ui_ToolPOIFusion
from MapTileTool.FusionPOI import PiPei

class FusionPOIWindowWidgeter(QWidget,Ui_ToolPOIFusion):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.ClickFunc()

    def ClickFunc(self):
        self.Button_InputPath_OSM.clicked.connect(self.OpenOSMFile)
        self.Button_InputPath_Gopgle.clicked.connect(self.OpenGoogleFile)
        self.Button_InputPath_GeoNames.clicked.connect(self.OpenGNGFile)
        self.Button_POIFusionPath_Rslt.clicked.connect(self.OpenFusionRsltFile)
        self.Button_POIPipeiPath_Rslt.clicked.connect(self.OpenPipeiRsltFile)

        self.Button_RunPOIFusion.clicked.connect(self.RunFusion)

    def OpenOSMFile(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开osm文件', '',
                                                       'XLSX(*.xlsx);;All Files(*)')
        if getfilepath:
            self.textOSMPath.setPlainText(str(getfilepath))

    def OpenGoogleFile(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开Google文件', '',
                                                       'XLSX(*.xlsx);;All Files(*)')
        if getfilepath:
            self.textGooglePath.setPlainText(str(getfilepath))

    def OpenGNGFile(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开GeoNames_GNS文件', '',
                                                       'XLSX(*.xlsx);;All Files(*)')
        if getfilepath:
            self.textGeoNamesPath.setPlainText(str(getfilepath))

    def OpenFusionRsltFile(self):
        getfilepath, ext = QFileDialog.getSaveFileName(self, '点融合结果地址', '',
                                                       'SHP(*.shp);;All Files(*)')
        if getfilepath:
            self.textFusionRsltPath.setPlainText(str(getfilepath))

    def OpenPipeiRsltFile(self):
        getfilepath, ext = QFileDialog.getSaveFileName(self, '点匹配结果地址', '',
                                                       'SHP(*.shp);;All Files(*)')
        if getfilepath:
            self.textPipeiRsltPath_2.setPlainText(str(getfilepath))

    def update_progress(self, progress):
        self.progressBar.setValue(progress)

    def RunFusion(self):
        osmfile=str(self.textOSMPath.toPlainText())
        osmfile.replace('\\','/')

        GNGfile=str(self.textGeoNamesPath.toPlainText())
        GNGfile.replace('\\', '/')

        Googlefile=str(self.textGooglePath.toPlainText())
        Googlefile.replace('\\', '/')

        FusionRsltFile=str(self.textFusionRsltPath.toPlainText())
        FusionRsltFile.replace('\\', '/')

        PiPeiRsltFile=str(self.textPipeiRsltPath_2.toPlainText())
        PiPeiRsltFile.replace('\\', '/')

        filelist=[GNGfile,Googlefile,osmfile]
        PiPei(filelist,PiPeiRsltFile,FusionRsltFile,callback=self.update_progress)