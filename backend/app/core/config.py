from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_ROOT = BACKEND_ROOT.parent
PROJECT_ROOT = Path(os.getenv("FUSION_PROJECT_ROOT", DESKTOP_ROOT))
DEFAULT_ALGORITHM_ROOT = PROJECT_ROOT / "algorithm_core"
RUNTIME_ROOT = Path(os.getenv("WEBGIS_RUNTIME_ROOT", PROJECT_ROOT / "runtime"))


def _env_first(*keys: str, default: str = "") -> str:
    for key in keys:
        value = os.getenv(key)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return default


@dataclass(frozen=True)
class Settings:
    db_host: str = _env_first("GIS_DB_HOST", "POSTGRES_HOST", "DB_HOST", "PGHOST", default="127.0.0.1")
    db_port: int = int(_env_first("GIS_DB_PORT", "POSTGRES_PORT", "DB_PORT", "PGPORT", default="6543"))
    db_name: str = _env_first("GIS_DB_NAME", "POSTGRES_DB", "DB_NAME", "PGDATABASE", default="pk_building")
    db_user: str = _env_first("GIS_DB_USER", "POSTGRES_USER", "DB_USER", "PGUSER", default="pk_user")
    db_password: str = _env_first("GIS_DB_PASSWORD", "POSTGRES_PASSWORD", "DB_PASSWORD", "PGPASSWORD", default="")
    schema: str = _env_first("GIS_DB_SCHEMA", "POSTGRES_SCHEMA", "DB_SCHEMA", default="public")
    algorithm_root: Path = Path(
        os.getenv(
            "FUSION_ALGORITHM_ROOT",
            str(DEFAULT_ALGORITHM_ROOT if DEFAULT_ALGORITHM_ROOT.exists() else PROJECT_ROOT),
        )
    )
    output_root: Path = Path(os.getenv("FUSION_OUTPUT_ROOT", RUNTIME_ROOT / "outputs"))
    upload_root: Path = Path(os.getenv("FUSION_UPLOAD_ROOT", RUNTIME_ROOT / "uploads"))
    python_executable: str = os.getenv("FUSION_PYTHON", "python")
    ogr2ogr_path: str = os.getenv("OGR2OGR_PATH", "ogr2ogr")
    default_r_prob: str = os.getenv("FUSION_R_PROB", "")
    default_r_height: str = os.getenv("FUSION_R_HEIGHT", "")

    @property
    def pg_dsn(self) -> str:
        password = f" password={self.db_password}" if self.db_password else ""
        return (
            f"host={self.db_host} port={self.db_port} dbname={self.db_name} "
            f"user={self.db_user}{password}"
        )


settings = Settings()
settings.output_root.mkdir(parents=True, exist_ok=True)
settings.upload_root.mkdir(parents=True, exist_ok=True)
