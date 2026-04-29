import traceback
from qgis.core import QgsVectorLayer,QgsRasterLayer,QgsProject,QgsStyle,QgsSymbol,QgsWkbTypes,QgsSymbolLayer,Qgis,QgsFeatureRenderer,QgsPrintLayout
from qgis.gui import QgsRendererRasterPropertiesWidget,QgsSingleSymbolRendererWidget,QgsCategorizedSymbolRendererWidget
from PyQt5.QtCore import QModelIndex
from PyQt5.QtWidgets import QWidget,QDialog,QFileDialog
from ui.ToolGetFacility import Ui_ToolGetFacility
from MapTileTool.GetFacility import Get_Facility

class GetFacilityWindowWidgeter(QWidget,Ui_ToolGetFacility):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.ClickFunc()

    def ClickFunc(self):
        self.ButtonOpenPOI.clicked.connect(self.OpenPOIFile)
        self.ButtonFacilityLabel.clicked.connect(self.OpenLabelFile)
        self.ButtonFacilityRslt.clicked.connect(self.OpenFacilityRsltFile)

        self.ButtonRunGetFacility.clicked.connect(self.RunGetFacility)


    def OpenPOIFile(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开点文件', '',
                                                       'shp(*.shp);;All Files(*)')
        if getfilepath:
            self.textPOIPath.setPlainText(str(getfilepath))

    def OpenLabelFile(self):
        getfilepath, ext = QFileDialog.getOpenFileName(self, '打开设施标签文件', '',
                                                       'XLSX(*.xlsx);;All Files(*)')
        if getfilepath:
            self.textFacilityLabelPath.setPlainText(str(getfilepath))

    def OpenFacilityRsltFile(self):
        getfilepath, ext = QFileDialog.getSaveFileName(self, '设施提取结果地址', '',
                                                       'shp(*.shp);;All Files(*)')
        if getfilepath:
            self.textFacilityRsltPath.setPlainText(str(getfilepath))

    def update_progress(self, progress):
        self.progressBar.setValue(progress)

    def RunGetFacility(self):
        poifile=str(self.textPOIPath.toPlainText())
        poifile.replace('\\','/')

        FacilityLabelFile=str(self.textFacilityLabelPath.toPlainText())
        FacilityLabelFile.replace('\\','/')

        FacilityRsltFile=str(self.textFacilityRsltPath.toPlainText())
        FacilityRsltFile.replace('\\','/')

        Get_Facility(FacilityLabelFile,poifile,FacilityRsltFile,callback=self.update_progress)

