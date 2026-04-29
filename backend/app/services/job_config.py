from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FusionJobConfig:
    """Normalized fusion task model used by the task service."""

    task_type: str = "profile"
    input_mode: str = "postgis"
    output_mode: str = "postgis"
    name: str = ""
    area_table: str = "pak_boundary"
    area_where: str = ""
    target_crs: str = "EPSG:32643"
    source_tables: dict[str, str] = field(default_factory=dict)
    source_files: dict[str, str] = field(default_factory=dict)
    output_files: dict[str, str] = field(default_factory=dict)
    raster_config: dict[str, str] = field(default_factory=dict)
    algorithm_params: dict[str, Any] = field(default_factory=dict)
    publish_policy: str = "auto_publish_to_postgis"

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "FusionJobConfig":
        raw = payload.get("jobConfig") or payload.get("job_config")
        if not isinstance(raw, dict):
            raw = {}
        algorithm_params = dict(raw.get("algorithm_params") or {})
        for key, payload_key in [
            ("nJobs", "nJobs"),
            ("matchWorkers", "matchWorkers"),
            ("spatialNJobs", "spatialNJobs"),
        ]:
            if payload_key in payload and key not in algorithm_params:
                algorithm_params[key] = payload[payload_key]
        raster_config = dict(raw.get("raster_config") or {})
        if payload.get("rProb") and "rProb" not in raster_config:
            raster_config["rProb"] = str(payload.get("rProb"))
        if payload.get("rHeight") and "rHeight" not in raster_config:
            raster_config["rHeight"] = str(payload.get("rHeight"))
        publish_policy = (
            raw.get("publish_policy")
            or payload.get("publishPolicy")
            or payload.get("publish_policy")
            or "auto_publish_to_postgis"
        )
        return cls(
            task_type=str(raw.get("task_type") or payload.get("mode") or "profile"),
            input_mode=str(raw.get("input_mode") or "postgis"),
            output_mode=str(raw.get("output_mode") or "postgis"),
            name=str(raw.get("name") or payload.get("name") or ""),
            area_table=str(raw.get("area_table") or payload.get("areaTable") or payload.get("area_table") or "pak_boundary"),
            area_where=str(raw.get("area_where") or payload.get("areaWhere") or payload.get("area_where") or ""),
            target_crs=str(raw.get("target_crs") or payload.get("targetCrs") or "EPSG:32643"),
            source_tables=dict(raw.get("source_tables") or payload.get("sourceTables") or {}),
            source_files=dict(raw.get("source_files") or {}),
            output_files=dict(raw.get("output_files") or {}),
            raster_config=raster_config,
            algorithm_params=algorithm_params,
            publish_policy=str(publish_policy),
        )

    def to_payload_fields(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode": self.task_type,
            "areaTable": self.area_table,
            "areaWhere": self.area_where,
            "sourceTables": self.source_tables,
            "targetCrs": self.target_crs,
            "rProb": self.raster_config.get("rProb", ""),
            "rHeight": self.raster_config.get("rHeight", ""),
            "nJobs": self.algorithm_params.get("nJobs", 4),
            "matchWorkers": self.algorithm_params.get("matchWorkers", 4),
            "spatialNJobs": self.algorithm_params.get("spatialNJobs", 4),
        }
