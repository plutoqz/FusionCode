from __future__ import annotations

import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile

from app.core.config import settings
from app.services.postgis import get_layer_summary


ROLE_TABLE_PREFIX = {
    "area": "task_area",
    "google_building": "task_google_building",
    "ms_building": "task_ms_building",
    "osm_building": "task_osm_building",
    "obm_building": "task_obm_building",
    "osm_road": "task_osm_road",
}
DIRECT_VECTOR_SUFFIX = {".gpkg", ".geojson", ".json", ".kml"}


def _safe_extract(zip_path: Path, target: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            dest = (target / member.filename).resolve()
            if not str(dest).startswith(str(target.resolve())):
                raise HTTPException(status_code=400, detail="Unsafe zip path detected")
        zf.extractall(target)


def _find_shapefile(root: Path) -> Path:
    shapefiles = sorted(root.rglob("*.shp"))
    if not shapefiles:
        raise HTTPException(status_code=400, detail="Zip archive does not contain a .shp file")
    return shapefiles[0]


def _resolve_vector_file(upload_path: Path, workdir: Path) -> Path:
    suffix = upload_path.suffix.lower()
    if suffix == ".zip":
        _safe_extract(upload_path, workdir)
        return _find_shapefile(workdir)
    if suffix == ".shp":
        raise HTTPException(status_code=400, detail="Please zip Shapefile sidecar files before upload")
    if suffix not in DIRECT_VECTOR_SUFFIX:
        raise HTTPException(status_code=400, detail="Unsupported format. Use .zip/.gpkg/.geojson/.json/.kml")
    return upload_path


def _import_to_postgis(source: Path, table: str) -> None:
    cmd = [
        settings.ogr2ogr_path,
        "-f",
        "PostgreSQL",
        "PG:" + settings.pg_dsn,
        str(source),
        "-nln",
        f"{settings.schema}.{table}",
        "-overwrite",
        "-nlt",
        "PROMOTE_TO_MULTI",
        "-lco",
        "GEOMETRY_NAME=geom",
        "-lco",
        "FID=fid",
        "-dim",
        "XY",
        "-t_srs",
        "EPSG:4326",
        "-skipfailures",
    ]
    completed = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if completed.returncode != 0:
        raise HTTPException(status_code=500, detail=f"ogr2ogr failed: {completed.stdout[-2000:]}")


async def import_vector_file(file: UploadFile, role: str = "area") -> dict:
    if role not in ROLE_TABLE_PREFIX:
        raise HTTPException(status_code=400, detail=f"Unsupported vector role: {role}")
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing upload filename")

    upload_id = uuid.uuid4().hex[:12]
    workdir = settings.upload_root / upload_id
    workdir.mkdir(parents=True, exist_ok=True)
    upload_path = workdir / Path(file.filename).name
    with upload_path.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    source = _resolve_vector_file(upload_path, workdir)
    table = f"{ROLE_TABLE_PREFIX[role]}_{upload_id}"
    _import_to_postgis(source, table)
    summary = get_layer_summary(table)
    summary["role"] = role
    summary["sourcePath"] = str(source)
    return summary


async def import_area_zip(file: UploadFile) -> dict:
    return await import_vector_file(file, "area")

