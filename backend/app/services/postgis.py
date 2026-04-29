from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException

from app.core.config import settings
from app.db.postgres import get_cursor


LAYER_CATALOG: dict[str, dict[str, str]] = {
    "pak_boundary": {"title": "研究范围", "kind": "boundary"},
    "google_building": {"title": "Google 建筑物", "kind": "building"},
    "ms_building": {"title": "Microsoft 建筑物", "kind": "building"},
    "osm_building": {"title": "OSM 建筑物", "kind": "building"},
    "obm_building": {"title": "OBM 建筑物", "kind": "building"},
    "osm_road": {"title": "OSM 道路", "kind": "road"},
}
DEFAULT_SOURCE_TABLES = {
    "google_building": "google_building",
    "ms_building": "ms_building",
    "osm_building": "osm_building",
    "obm_building": "obm_building",
    "osm_road": "osm_road",
}
MVT_MIN_ZOOM = {
    "google_building": 15,
    "ms_building": 14,
    "osm_building": 13,
    "obm_building": 13,
    "osm_road": 9,
}

SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def ensure_result_catalog() -> None:
    with get_cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.system_result_layers (
                id bigserial PRIMARY KEY,
                task_id text NOT NULL,
                role text NOT NULL,
                table_name text NOT NULL UNIQUE,
                title text NOT NULL,
                source_path text NOT NULL,
                row_count bigint NOT NULL DEFAULT 0,
                geometry_type text,
                srid integer,
                created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )


def quote_ident(name: str) -> str:
    if not SAFE_IDENT_RE.match(name):
        raise HTTPException(status_code=400, detail=f"Unsafe identifier: {name}")
    return f'"{name}"'


def require_layer(table: str) -> str:
    if table not in LAYER_CATALOG and not table.startswith("task_") and not table.startswith("result_"):
        raise HTTPException(status_code=404, detail=f"Unknown layer: {table}")
    return quote_ident(table)


def list_layer_columns(table: str) -> list[str]:
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s AND column_name <> 'geom'
            ORDER BY ordinal_position
            """,
            (settings.schema, table),
        )
        return [row["column_name"] for row in cur.fetchall()]


def list_layers() -> list[dict[str, Any]]:
    ensure_result_catalog()
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT
                c.f_table_name AS table_name,
                c.type AS geometry_type,
                c.srid,
                COALESCE(s.n_live_tup, 0)::bigint AS estimated_rows,
                m.title AS result_title,
                m.role AS result_role,
                m.task_id AS task_id
            FROM geometry_columns c
            LEFT JOIN pg_stat_user_tables s
              ON s.schemaname = c.f_table_schema
             AND s.relname = c.f_table_name
            LEFT JOIN public.system_result_layers m
              ON m.table_name = c.f_table_name
            WHERE c.f_table_schema = %s
              AND (
                    c.f_table_name = ANY(%s)
                 OR c.f_table_name LIKE 'task_%%'
                 OR c.f_table_name LIKE 'result_%%'
              )
            ORDER BY c.f_table_name
            """,
            (settings.schema, list(LAYER_CATALOG.keys())),
        )
        rows = cur.fetchall()

    result = []
    for row in rows:
        table = row["table_name"]
        result.append(
            {
                "table": table,
                "title": LAYER_CATALOG.get(table, {}).get("title", row.get("result_title") or table),
                "kind": LAYER_CATALOG.get(table, {}).get("kind", row.get("result_role") or "area"),
                "geometryType": row["geometry_type"],
                "srid": row["srid"],
                "estimatedRows": row["estimated_rows"],
                "taskId": row.get("task_id"),
            }
        )
    return result


def get_layer_summary(table: str) -> dict[str, Any]:
    quoted = require_layer(table)
    with get_cursor() as cur:
        cur.execute(
            f"""
            SELECT
                count(*)::bigint AS row_count,
                (SELECT GeometryType(geom) FROM {quote_ident(settings.schema)}.{quoted} WHERE geom IS NOT NULL LIMIT 1) AS geometry_type,
                (SELECT ST_SRID(geom) FROM {quote_ident(settings.schema)}.{quoted} WHERE geom IS NOT NULL LIMIT 1) AS srid,
                ST_AsGeoJSON(ST_Envelope(ST_Extent(geom)))::json AS extent_geojson
            FROM {quote_ident(settings.schema)}.{quoted}
            WHERE geom IS NOT NULL
            """
        )
        row = cur.fetchone()
    return {
        "table": table,
        "title": LAYER_CATALOG.get(table, {}).get("title", table),
        "rowCount": row["row_count"],
        "geometryType": row["geometry_type"],
        "srid": row["srid"],
        "extent": row["extent_geojson"],
        "columns": list_layer_columns(table),
    }


def get_layer_geojson(table: str, bbox: tuple[float, float, float, float] | None, limit: int) -> dict[str, Any]:
    quoted = require_layer(table)
    limit = max(1, min(int(limit), 20000))
    where_sql = "geom IS NOT NULL"
    params: list[Any] = []
    if bbox:
        minx, miny, maxx, maxy = bbox
        where_sql += " AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"
        where_sql += " AND ST_Intersects(geom, ST_MakeEnvelope(%s, %s, %s, %s, 4326))"
        params.extend([minx, miny, maxx, maxy, minx, miny, maxx, maxy])
    params.append(limit)

    with get_cursor() as cur:
        cur.execute(
            f"""
            WITH picked AS (
                SELECT *
                FROM {quote_ident(settings.schema)}.{quoted}
                WHERE {where_sql}
                LIMIT %s
            )
            SELECT jsonb_build_object(
                'type', 'FeatureCollection',
                'features', COALESCE(
                    jsonb_agg(
                        jsonb_build_object(
                            'type', 'Feature',
                            'id', COALESCE((to_jsonb(picked)->>'fid'), md5(ST_AsEWKB(geom)::text)),
                            'geometry', ST_AsGeoJSON(geom)::jsonb,
                            'properties', to_jsonb(picked) - 'geom'
                        )
                    ),
                    '[]'::jsonb
                )
            ) AS geojson
            FROM picked
            """,
            params,
        )
        row = cur.fetchone()
    return row["geojson"] if row else {"type": "FeatureCollection", "features": []}


def get_layer_mvt(table: str, z: int, x: int, y: int) -> bytes:
    quoted = require_layer(table)
    if table.startswith("result_") and "extent" not in table and z < 13:
        return b""
    if z < MVT_MIN_ZOOM.get(table, 0):
        return b""
    layer_columns = list_layer_columns(table)
    columns = [col for col in layer_columns if col != "fid"][:14]
    prop_cols = ['"fid"'] if "fid" in layer_columns else []
    prop_cols.extend(quote_ident(col) for col in columns)
    props_sql = ", ".join(prop_cols)
    props_sql = f", {props_sql}" if props_sql else ""

    with get_cursor() as cur:
        cur.execute(
            f"""
            WITH bounds AS (
                SELECT ST_TileEnvelope(%s, %s, %s) AS geom_3857
            ),
            tile AS (
                SELECT
                    ST_AsMVTGeom(
                        ST_Transform(t.geom, 3857),
                        bounds.geom_3857,
                        4096,
                        64,
                        true
                    ) AS geom
                    {props_sql}
                FROM {quote_ident(settings.schema)}.{quoted} AS t
                JOIN bounds
                  ON t.geom && ST_Transform(bounds.geom_3857, 4326)
                 AND ST_Intersects(t.geom, ST_Transform(bounds.geom_3857, 4326))
                WHERE t.geom IS NOT NULL
            )
            SELECT ST_AsMVT(tile, %s, 4096, 'geom') AS mvt
            FROM tile
            WHERE geom IS NOT NULL
            """,
            (z, x, y, table),
        )
        row = cur.fetchone()
    if not row or row["mvt"] is None:
        return b""
    return bytes(row["mvt"])


def count_sources_in_area(
    area_table: str,
    area_where: str = "",
    source_tables: dict[str, str] | None = None,
) -> dict[str, int]:
    quoted_area = quote_ident(area_table)
    if area_where and not re.match(r"^[A-Za-z0-9_ .=<>'\"%-]+$", area_where):
        raise HTTPException(status_code=400, detail="area_where contains unsupported characters")

    selected_sources = source_tables or DEFAULT_SOURCE_TABLES
    area_filter = f"AND ({area_where})" if area_where else ""
    counts: dict[str, int] = {}
    with get_cursor() as cur:
        cur.execute(
            f"""
            CREATE TEMP TABLE _webgis_area ON COMMIT DROP AS
            SELECT ST_UnaryUnion(ST_Collect(ST_MakeValid(geom))) AS geom
            FROM {quote_ident(settings.schema)}.{quoted_area}
            WHERE geom IS NOT NULL {area_filter}
            """
        )
        for label, table in selected_sources.items():
            quoted = require_layer(table)
            cur.execute(
                f"""
                SELECT count(*)::bigint AS n
                FROM {quote_ident(settings.schema)}.{quoted} t, _webgis_area a
                WHERE t.geom && a.geom AND ST_Intersects(t.geom, a.geom)
                """
            )
            counts[label] = int(cur.fetchone()["n"])
    return counts


def diagnose_inputs(
    area_table: str,
    area_where: str = "",
    source_tables: dict[str, str] | None = None,
) -> dict[str, Any]:
    quote_ident(area_table)
    selected_sources = source_tables or DEFAULT_SOURCE_TABLES
    warnings: list[str] = []
    errors: list[str] = []
    tables: dict[str, Any] = {}

    area_info = inspect_table(area_table, exact_invalid=True)
    tables["area"] = area_info
    if not area_info["exists"]:
        errors.append(f"Area table does not exist: {area_table}")
    elif area_info["rowCount"] <= 0:
        errors.append(f"Area table is empty: {area_table}")
    elif area_info["srid"] != 4326:
        warnings.append(f"Area table SRID is {area_info['srid']}, expected 4326.")

    source_counts: dict[str, int] = {}
    if area_info["exists"] and area_info["rowCount"] > 0:
        try:
            source_counts = count_sources_in_area(area_table, area_where, selected_sources)
        except Exception as exc:
            errors.append(f"Failed to count source data in area: {exc}")

    for label, table in selected_sources.items():
        info = inspect_table(table, exact_invalid=False)
        info["countInArea"] = source_counts.get(label)
        tables[label] = info
        if not info["exists"]:
            errors.append(f"Source table does not exist: {table}")
            continue
        if info["srid"] != 4326:
            warnings.append(f"{label} SRID is {info['srid']}, expected 4326.")
        if source_counts.get(label, 0) == 0 and label != "osm_road":
            warnings.append(f"{label} has no features intersecting the selected area.")
        if info.get("invalidSampleCount", 0) > 0:
            warnings.append(f"{label} has invalid geometries in the first checked sample.")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "areaTable": area_table,
        "areaWhere": area_where,
        "sourceTables": selected_sources,
        "sourceCounts": source_counts,
        "tables": tables,
    }


def inspect_table(table: str, exact_invalid: bool = False) -> dict[str, Any]:
    try:
        quoted = require_layer(table)
    except HTTPException:
        return {"table": table, "exists": False, "rowCount": 0}

    with get_cursor() as cur:
        cur.execute(
            """
            SELECT type AS geometry_type, srid
            FROM geometry_columns
            WHERE f_table_schema = %s AND f_table_name = %s
            """,
            (settings.schema, table),
        )
        meta = cur.fetchone()
        if not meta:
            return {"table": table, "exists": False, "rowCount": 0}
        cur.execute(
            f"""
            SELECT
                count(*)::bigint AS row_count,
                count(*) FILTER (WHERE geom IS NULL OR ST_IsEmpty(geom))::bigint AS empty_count,
                ST_AsGeoJSON(ST_Envelope(ST_Extent(geom)))::json AS extent_geojson
            FROM {quote_ident(settings.schema)}.{quoted}
            """
        )
        row = cur.fetchone()
        if exact_invalid:
            cur.execute(
                f"""
                SELECT count(*)::bigint AS invalid_count
                FROM {quote_ident(settings.schema)}.{quoted}
                WHERE geom IS NOT NULL AND NOT ST_IsValid(geom)
                """
            )
            invalid_count = int(cur.fetchone()["invalid_count"])
            invalid_sample_count = invalid_count
        else:
            cur.execute(
                f"""
                SELECT count(*)::bigint AS invalid_count
                FROM (
                    SELECT geom
                    FROM {quote_ident(settings.schema)}.{quoted}
                    WHERE geom IS NOT NULL
                    LIMIT 5000
                ) s
                WHERE NOT ST_IsValid(geom)
                """
            )
            invalid_sample_count = int(cur.fetchone()["invalid_count"])
            invalid_count = None

    return {
        "table": table,
        "exists": True,
        "rowCount": int(row["row_count"]),
        "emptyCount": int(row["empty_count"]),
        "invalidCount": invalid_count,
        "invalidSampleCount": invalid_sample_count,
        "geometryType": meta["geometry_type"],
        "srid": meta["srid"],
        "extent": row["extent_geojson"],
    }
