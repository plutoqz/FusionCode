from PyQt5 import QtCore, QtGui, QtWidgets


class Ui_widgetBuild(object):
    def setupUi(self, widget):
        widget.setObjectName("widget")
        widget.resize(400, 230)
        self.horizontalLayoutWidget = QtWidgets.QWidget(widget)
        self.horizontalLayoutWidget.setGeometry(QtCore.QRect(10, 10, 381, 31))
        self.horizontalLayoutWidget.setObjectName("horizontalLayoutWidget")
        self.horizontalLayout_3 = QtWidgets.QHBoxLayout(self.horizontalLayoutWidget)
        self.horizontalLayout_3.setContentsMargins(0, 0, 0, 0)
        self.horizontalLayout_3.setObjectName("horizontalLayout_3")
        self.InputPath = QtWidgets.QPushButton(self.horizontalLayoutWidget)
        self.InputPath.setObjectName("InputPath")
        self.horizontalLayout_3.addWidget(self.InputPath)
        self.InPathText = QtWidgets.QTextEdit(self.horizontalLayoutWidget)
        self.InPathText.setObjectName("InPathText")
        self.horizontalLayout_3.addWidget(self.InPathText)
        self.horizontalLayoutWidget_2 = QtWidgets.QWidget(widget)
        self.horizontalLayoutWidget_2.setGeometry(QtCore.QRect(10, 50, 381, 31))
        self.horizontalLayoutWidget_2.setObjectName("horizontalLayoutWidget_2")
        self.horizontalLayout = QtWidgets.QHBoxLayout(self.horizontalLayoutWidget_2)
        self.horizontalLayout.setContentsMargins(0, 0, 0, 0)
        self.horizontalLayout.setObjectName("horizontalLayout")
        self.OutputPath = QtWidgets.QPushButton(self.horizontalLayoutWidget_2)
        self.OutputPath.setObjectName("OutputPath")
        self.horizontalLayout.addWidget(self.OutputPath)
        self.OutPathText = QtWidgets.QTextEdit(self.horizontalLayoutWidget_2)
        self.OutPathText.setObjectName("OutPathText")
        self.horizontalLayout.addWidget(self.OutPathText)
        self.RunRoad = QtWidgets.QPushButton(widget)
        self.RunRoad.setGeometry(QtCore.QRect(290, 140, 93, 28))
        self.RunRoad.setObjectName("RunRoad")

        # 添加进度条
        self.progressBar = QtWidgets.QProgressBar(widget)
        self.progressBar.setGeometry(QtCore.QRect(40, 200, 340, 10))
        self.progressBar.setObjectName("progressBar")

        self.retranslateUi(widget)
        QtCore.QMetaObject.connectSlotsByName(widget)

    def retranslateUi(self, widget):
        _translate = QtCore.QCoreApplication.translate
        widget.setWindowTitle(_translate("widget", "建筑识别"))
        self.InputPath.setText(_translate("widget", "打开文件"))
        self.OutputPath.setText(_translate("widget", "输出路径"))
        self.RunRoad.setText(_translate("widget", "识别"))