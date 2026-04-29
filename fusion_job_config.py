from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class FusionJobConfig:
    """Unified task description shared by file and PostGIS processing paths."""

    task_type: str
    input_mode: str
    output_mode: str
    name: str = ""
    area_table: str = ""
    area_where: str = ""
    target_crs: str = "EPSG:32643"
    source_tables: dict[str, str] = field(default_factory=dict)
    source_files: dict[str, str] = field(default_factory=dict)
    output_files: dict[str, str] = field(default_factory=dict)
    raster_config: dict[str, str] = field(default_factory=dict)
    algorithm_params: dict[str, Any] = field(default_factory=dict)
    publish_policy: str = "manual"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def compact_summary(self) -> str:
        sources = self.source_tables if self.input_mode == "postgis" else self.source_files
        outputs = self.output_files if self.output_files else {"output_mode": self.output_mode}
        return (
            f"{self.task_type} | input={self.input_mode} | output={self.output_mode} | "
            f"sources={len(sources)} | outputs={len(outputs)}"
        )


def build_local_file_job(
    task_type: str,
    params: dict[str, str],
    output_keys: set[str],
    name: str = "",
) -> FusionJobConfig:
    source_files = {key: value for key, value in params.items() if key not in output_keys}
    output_files = {key: value for key, value in params.items() if key in output_keys}
    return FusionJobConfig(
        task_type=task_type,
        input_mode="file",
        output_mode="local",
        name=name or f"local-{task_type}",
        source_files=source_files,
        output_files=output_files,
        publish_policy="manual_upload",
    )


def build_postgis_job(
    task_type: str,
    name: str,
    area_table: str,
    area_where: str,
    source_tables: dict[str, str],
    target_crs: str,
    raster_config: dict[str, str] | None = None,
    algorithm_params: dict[str, Any] | None = None,
    publish_policy: str = "auto_publish_to_postgis",
) -> FusionJobConfig:
    return FusionJobConfig(
        task_type=task_type,
        input_mode="postgis",
        output_mode="postgis",
        name=name,
        area_table=area_table,
        area_where=area_where,
        target_crs=target_crs,
        source_tables=source_tables,
        raster_config=raster_config or {},
        algorithm_params=algorithm_params or {},
        publish_policy=publish_policy or "auto_publish_to_postgis",
    )
