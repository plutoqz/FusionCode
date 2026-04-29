from __future__ import annotations

from datetime import datetime
import json
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile
from psycopg2.extras import Json

from app.core.config import settings
from app.db.postgres import get_cursor
from app.services.postgis import ensure_result_catalog, get_layer_summary, quote_ident


RESULT_CANDIDATES = [
    ("fused_result", "output_gpkg", "融合后建筑物"),
    ("excluded_records", "excluded_output", "排除记录"),
    ("missing_deleted", "missing_deleted_output", "存在性检验删除"),
    ("severe_conflict_deleted", "severe_conflict_deleted_output", "严重冲突删除"),
    ("remaining_conflict_buildings", "remaining_conflict_buildings_output", "残余冲突建筑物"),
    ("roads_shifted", "roads_shifted_output", "移位后道路"),
    ("roads_clean", "roads_clean_output", "清洗后道路"),
    ("extent_markers", "extent_markers_gpkg", "任务范围标记"),
]

SAMPLE_CANDIDATES = [
    ("conflict_sample_grids", "grid_gpkg", "冲突样本网格"),
    ("conflict_before", "before_gpkg", "冲突处理前样本"),
    ("conflict_after", "after_gpkg", "冲突处理后样本"),
]

VECTOR_SUFFIXES = {".shp", ".gpkg", ".geojson", ".json", ".kml"}


def publish_task_results(task_id: str, out_dir: str, out_prefix: str) -> dict[str, Any]:
    ensure_result_catalog()
    summary_path = Path(out_dir) / f"{out_prefix}_run_summary.json"
    summary = _read_json(summary_path)
    published: list[dict[str, Any]] = []

    for role, key, title in RESULT_CANDIDATES:
        path = summary.get(key)
        if path:
            item = _publish_one(task_id, role, title, Path(path))
            if item:
                published.append(item)

    sample_meta = summary.get("sample_meta") if isinstance(summary.get("sample_meta"), dict) else {}
    for role, key, title in SAMPLE_CANDIDATES:
        path = sample_meta.get(key)
        if path:
            item = _publish_one(task_id, role, title, Path(path))
            if item:
                published.append(item)

    return {
        "summaryPath": str(summary_path) if summary_path.exists() else None,
        "summary": summary,
        "publishedLayers": published,
    }


async def publish_uploaded_result(file: UploadFile, title: str = "", role: str = "local_result") -> dict[str, Any]:
    ensure_result_catalog()
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing upload filename")

    upload_id = uuid.uuid4().hex[:12]
    workdir = settings.upload_root / f"manual_result_{upload_id}"
    workdir.mkdir(parents=True, exist_ok=True)
    upload_path = workdir / Path(file.filename).name
    with upload_path.open("wb") as target:
        shutil.copyfileobj(file.file, target)

    source_path = _resolve_uploaded_vector(upload_path, workdir)
    table = f"result_manual_{upload_id}"
    quote_ident(table)
    _import_vector_to_postgis(source_path, table)
    summary = get_layer_summary(table)
    row_count = int(summary.get("rowCount") or 0)
    layer_title = title.strip() if title.strip() else source_path.stem
    layer_role = role.strip() if role.strip() else "local_result"

    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.system_result_layers
                (task_id, role, table_name, title, source_path, row_count, geometry_type, srid)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (table_name) DO UPDATE SET
                title = EXCLUDED.title,
                source_path = EXCLUDED.source_path,
                row_count = EXCLUDED.row_count,
                geometry_type = EXCLUDED.geometry_type,
                srid = EXCLUDED.srid
            """,
            (
                f"manual_{upload_id}",
                layer_role,
                table,
                layer_title,
                str(source_path),
                row_count,
                summary.get("geometryType"),
                summary.get("srid"),
            ),
        )

    published = {
        "role": layer_role,
        "table": table,
        "title": layer_title,
        "sourcePath": str(source_path),
        "rowCount": row_count,
        "geometryType": summary.get("geometryType"),
        "srid": summary.get("srid"),
    }
    return {"publishedLayer": published, "summary": summary}


def _publish_one(task_id: str, role: str, title: str, source_path: Path) -> dict[str, Any] | None:
    if not source_path.exists() or source_path.stat().st_size == 0:
        return None
    table = f"result_{task_id[:12]}_{role}"
    quote_ident(table)
    _import_vector_to_postgis(source_path, table)
    summary = get_layer_summary(table)
    row_count = int(summary.get("rowCount") or 0)
    if row_count <= 0:
        return None
    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.system_result_layers
                (task_id, role, table_name, title, source_path, row_count, geometry_type, srid)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (table_name) DO UPDATE SET
                title = EXCLUDED.title,
                source_path = EXCLUDED.source_path,
                row_count = EXCLUDED.row_count,
                geometry_type = EXCLUDED.geometry_type,
                srid = EXCLUDED.srid
            """,
            (
                task_id,
                role,
                table,
                title,
                str(source_path),
                row_count,
                summary.get("geometryType"),
                summary.get("srid"),
            ),
        )
    return {
        "role": role,
        "table": table,
        "title": title,
        "sourcePath": str(source_path),
        "rowCount": row_count,
        "geometryType": summary.get("geometryType"),
        "srid": summary.get("srid"),
    }


def _resolve_uploaded_vector(upload_path: Path, workdir: Path) -> Path:
    suffix = upload_path.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(upload_path) as zf:
            for member in zf.infolist():
                dest = (workdir / member.filename).resolve()
                if not str(dest).startswith(str(workdir.resolve())):
                    raise HTTPException(status_code=400, detail="Unsafe zip path detected")
            zf.extractall(workdir)
        vectors = sorted(path for path in workdir.rglob("*") if path.suffix.lower() in VECTOR_SUFFIXES)
        shapefiles = [path for path in vectors if path.suffix.lower() == ".shp"]
        if shapefiles:
            return shapefiles[0]
        if vectors:
            return vectors[0]
        raise HTTPException(status_code=400, detail="Zip archive does not contain a supported vector file")
    if suffix not in VECTOR_SUFFIXES:
        raise HTTPException(status_code=400, detail="Please upload .zip, .shp, .gpkg, .geojson or .kml")
    if suffix == ".shp":
        raise HTTPException(status_code=400, detail="Please zip the Shapefile sidecar files before upload")
    return upload_path


def _import_vector_to_postgis(source_path: Path, table: str) -> None:
    cmd = [
        settings.ogr2ogr_path,
        "-f",
        "PostgreSQL",
        "PG:" + settings.pg_dsn,
        str(source_path),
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
        raise RuntimeError(f"Failed to publish {source_path}: {completed.stdout[-2000:]}")
    with get_cursor() as cur:
        cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_geom ON {quote_ident(settings.schema)}.{quote_ident(table)} USING GIST (geom)")
        cur.execute(f"ANALYZE {quote_ident(settings.schema)}.{quote_ident(table)}")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def export_result_table(table: str, fmt: str = "gpkg") -> dict[str, Any]:
    fmt_name = str(fmt or "gpkg").strip().lower()
    if fmt_name not in {"gpkg", "geojson"}:
        raise HTTPException(status_code=400, detail="format must be gpkg or geojson")
    quote_ident(table)
    summary = get_layer_summary(table)

    export_root = settings.output_root / "exports"
    export_root.mkdir(parents=True, exist_ok=True)
    suffix = ".gpkg" if fmt_name == "gpkg" else ".geojson"
    driver = "GPKG" if fmt_name == "gpkg" else "GeoJSON"
    output = export_root / f"{table}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{suffix}"

    sql = f"SELECT * FROM {quote_ident(settings.schema)}.{quote_ident(table)}"
    cmd = [
        settings.ogr2ogr_path,
        "-f",
        driver,
        str(output),
        "PG:" + settings.pg_dsn,
        "-sql",
        sql,
    ]
    completed = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if completed.returncode != 0:
        raise HTTPException(status_code=500, detail=f"ogr2ogr export failed: {completed.stdout[-2000:]}")
    return {
        "table": table,
        "format": fmt_name,
        "exportPath": str(output),
        "rowCount": summary.get("rowCount"),
        "geometryType": summary.get("geometryType"),
        "srid": summary.get("srid"),
    }
