from .layerPropWindowWidget import LayerPropWindowWidgeter
from .attributeDialog import AttributeDialog

from .ServerFusionPanel import ServerFusionPanel
from .LocalProcessingPanel import LocalProcessingPanel


def _missing_optional_widget(feature_name, error):
    from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

    class MissingOptionalWidget(QWidget):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.setWindowTitle(feature_name)
            layout = QVBoxLayout(self)
            message = QLabel(
                f"{feature_name}属于辅助模块，当前环境缺少运行依赖，无法启动。\n\n"
                f"缺失信息：{error}\n\n"
                "这不会影响建筑物匹配、融合与冲突处理主线。"
            )
            message.setWordWrap(True)
            layout.addWidget(message)

    return MissingOptionalWidget


def _optional_widget(module_name, class_name, feature_name):
    try:
        module = __import__(f"{__name__}.{module_name}", fromlist=[class_name])
        return getattr(module, class_name)
    except Exception as exc:
        return _missing_optional_widget(feature_name, exc)


ToolWindowWidgeter = _optional_widget("WordTool", "ToolWindowWidgeter", "文字识别")
RoadWindowWidgeter = _optional_widget("RoadTool", "RoadWindowWidgeter", "道路提取")
BuildWindowWidgeter = _optional_widget("BuildTool", "BuildWindowWidgeter", "建筑提取")
WaterWindowWidgeter = _optional_widget("WaterTool", "WaterWindowWidgeter", "水体提取")
FusionPOIWindowWidgeter = _optional_widget("FusionPOITool", "FusionPOIWindowWidgeter", "点融合")
GetFacilityWindowWidgeter = _optional_widget("GetFacilityTool", "GetFacilityWindowWidgeter", "设施提取")
