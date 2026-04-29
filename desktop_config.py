from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config" / "desktop_settings.json"


@dataclass(frozen=True)
class DesktopSettings:
    app_title: str = "建筑物匹配融合与冲突处理系统"
    app_id: str = "pk.building.fusion.desktop"
    qgis_prefix_path: str = r"C:\Program Files\QGIS 3.40.8\apps\qgis-ltr"
    task_service_url: str = "http://127.0.0.1:8000"
    db_host: str = "127.0.0.1"
    db_port: str = "6543"
    db_name: str = "pk_building"
    db_schema: str = "public"
    db_user: str = "pk_user"
    db_password: str = ""
    tile_tools_visible: bool = False
    icon_candidates: tuple[str, ...] = ("app_icon.ico", "app_icon.png", "app_icon.webp", "qgis.ico")


def load_desktop_settings() -> DesktopSettings:
    raw: dict[str, Any] = {}
    if CONFIG_PATH.exists():
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    return DesktopSettings(
        app_title=str(os.getenv("FUSION_APP_TITLE") or raw.get("app_title") or DesktopSettings.app_title),
        app_id=str(os.getenv("FUSION_APP_ID") or raw.get("app_id") or DesktopSettings.app_id),
        qgis_prefix_path=str(os.getenv("QGIS_PREFIX_PATH") or raw.get("qgis_prefix_path") or DesktopSettings.qgis_prefix_path),
        task_service_url=str(os.getenv("FUSION_TASK_SERVICE_URL") or raw.get("task_service_url") or DesktopSettings.task_service_url),
        db_host=str(os.getenv("GIS_DB_HOST") or raw.get("db_host") or DesktopSettings.db_host),
        db_port=str(os.getenv("GIS_DB_PORT") or raw.get("db_port") or DesktopSettings.db_port),
        db_name=str(os.getenv("GIS_DB_NAME") or raw.get("db_name") or DesktopSettings.db_name),
        db_schema=str(os.getenv("GIS_DB_SCHEMA") or raw.get("db_schema") or DesktopSettings.db_schema),
        db_user=str(os.getenv("GIS_DB_USER") or raw.get("db_user") or DesktopSettings.db_user),
        db_password=str(os.getenv("GIS_DB_PASSWORD") or raw.get("db_password") or DesktopSettings.db_password),
        tile_tools_visible=bool(raw.get("tile_tools_visible", DesktopSettings.tile_tools_visible)),
        icon_candidates=tuple(raw.get("icon_candidates") or DesktopSettings.icon_candidates),
    )


APP_SETTINGS = load_desktop_settings()
