import argparse
import json
import logging
import os
import re
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.enums import Resampling
from sqlalchemy import create_engine, text
from shapely.geometry import box
from shapely.strtree import STRtree
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds

from config import CONFIG
from main import (
    preprocess_buildings_before_validation,
    attach_source_raw_attributes,
    build_missing_excluded_records,
    build_spatial_deleted_records,
    build_conflict_building_records,
    concat_geodataframes,
    ensure_diagnostic_delivery_columns,
    ensure_final_delivery_columns,
    resolve_writable_path,
    write_conflict_pair_details,
    write_vector,
)
from models.temporal_validator import validate_existence_parallel, extract_height_parallel
from models.obm_enricher import attach_obm_attributes
from models.matching_engine import MatchConfig, execute_v8_fusion
from models.post_conflict_shrink_refiner import run_post_conflict_shrink_refinement
from models.spatial_optimizer import (
    summarize_conflict_pairs,
    calculate_metrics,
    build_constraint_graph,
    optimize_road_topology,
    preprocess_road_network,
    run_graph_optimization_v5,
)
import models.spatial_optimizer as spatial_opt_cfg


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - [GB-RUN] %(message)s")
logger = logging.getLogger(__name__)


def write_run_error(out_dir: str, out_prefix: str, payload: dict):
    error_json = resolve_writable_path(os.path.join(out_dir, f"{out_prefix}_run_error.json"))
    with open(error_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return error_json


@dataclass
class DbConfig:
    host: str
    port: int
    database: str
    user: str
    password: str


def build_engine(db: DbConfig):
    url = f"postgresql+psycopg2://{db.user}:{db.password}@{db.host}:{db.port}/{db.database}"
    return create_engine(url, pool_pre_ping=True)


def _safe_table_name(table: str) -> str:
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_\.]*$", table):
        raise ValueError(f"unsafe table name: {table}")
    return table


def _utm_zone_from_area_gdf(area_gdf_4326: gpd.GeoDataFrame) -> int:
    if area_gdf_4326 is None or area_gdf_4326.empty:
        return 43
    area_wgs84 = area_gdf_4326.to_crs("EPSG:4326")
    minx, _, maxx, _ = area_wgs84.total_bounds
    lon = float((minx + maxx) / 2.0)
    return int((lon + 180.0) / 6.0) + 1


def _parse_raster_zone_spec(spec: str):
    spec = str(spec or "").strip()
    if not spec or "=" not in spec:
        return {}
    mapping = {}
    for chunk in re.split(r"[;,]", spec):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key = key.strip().replace("EPSG:", "")
        if key in {"41", "42", "43"}:
            key = f"326{key}"
        value = value.strip()
        if value:
            mapping[key] = value
    return mapping


def _resolve_raster_for_zone(spec: str, utm_zone: int) -> str:
    mapping = _parse_raster_zone_spec(spec)
    if not mapping:
        return spec
    lookup_keys = [f"326{int(utm_zone)}", str(int(utm_zone)), "default"]
    for key in lookup_keys:
        if key in mapping:
            return mapping[key]
    raise RuntimeError(f"no raster configured for UTM zone {utm_zone} in spec: {spec}")


def _raster_available_for_area(raster_path: str, area_gdf_4326: gpd.GeoDataFrame) -> bool:
    if not raster_path or not os.path.exists(raster_path):
        return False
    if area_gdf_4326 is None or area_gdf_4326.empty:
        return False
    try:
        with rasterio.open(raster_path) as src:
            if src.crs is None:
                return False
            rb = transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21)
            ab = area_gdf_4326.to_crs("EPSG:4326").total_bounds
            raster_box = box(*rb)
            area_box = box(*ab)
            if not raster_box.intersects(area_box):
                return False

            # A raster should be considered available only when the current grid
            # actually has effective pixels inside the local window. This avoids
            # treating a VRT with only nodata/empty coverage as usable.
            area_local = area_gdf_4326.to_crs(src.crs)
            minx, miny, maxx, maxy = area_local.total_bounds
            window = from_bounds(minx, miny, maxx, maxy, transform=src.transform)
            full_window = Window(0, 0, src.width, src.height)
            window = window.intersection(full_window)
            if window.width <= 0 or window.height <= 0:
                return False

            out_h = max(1, int(min(512, window.height)))
            out_w = max(1, int(min(512, window.width)))
            arr = src.read(
                1,
                window=window,
                out_shape=(out_h, out_w),
                masked=True,
                resampling=Resampling.nearest,
            )
            values = np.ma.compressed(arr)
            if values.size == 0:
                return False

            values = values[np.isfinite(values)]
            if values.size == 0:
                return False

            # Filter out float32 sentinel extremes that sometimes slip through
            # when nodata metadata is incomplete in VRT/TIF chains.
            values = values[np.abs(values) < 1e37]
            if values.size == 0:
                return False

            # For presence rasters, a window filled with zeros behaves like
            # "no support" in the current pipeline and should trigger fallback.
            if re.search(r"presence|prob", os.path.basename(str(raster_path)).lower()):
                return bool(np.any(values > 0))
            return True
    except Exception:
        return False


def _mark_all_present(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    out = gdf.copy()
    out["core_score"] = 1.0
    out["core_avg_prob"] = 1.0
    out["core_p90_prob"] = 1.0
    out["core_max_prob"] = 1.0
    out["core_px_count"] = 1
    out["core_support_ratio"] = 1.0
    out["wzp_score"] = 1.0
    out["avg_prob"] = 1.0
    out["exist_stat"] = "Confirmed"
    out["eligible_for_fusion"] = True
    out["raster_cell_m"] = np.nan
    return out


def _area_cte(area_table: str, area_where: str, buffer_m: float, target_epsg: int) -> str:
    area_table_sql = _safe_table_name(area_table)
    where_sql = f"WHERE {area_where}" if area_where else ""
    return f"""
WITH area_raw AS (
    SELECT ST_UnaryUnion(ST_Collect(geom)) AS geom
    FROM {area_table_sql}
    {where_sql}
),
area AS (
    SELECT CASE
        WHEN {float(buffer_m)} > 0
            THEN ST_Transform(ST_Buffer(ST_Transform(geom, {int(target_epsg)}), {float(buffer_m)}), 4326)
        ELSE geom
    END AS geom
    FROM area_raw
)
"""


def read_area_geometry(engine, area_table: str, area_where: str, buffer_m: float, target_epsg: int):
    sql = _area_cte(area_table, area_where, buffer_m, target_epsg) + """
SELECT geom
FROM area
"""
    gdf = gpd.read_postgis(sql, engine, geom_col="geom", crs="EPSG:4326")
    if not gdf.empty:
        gdf = gdf.rename(columns={"geom": "geometry"}).set_geometry("geometry")
    return gdf


def _build_clip_context(area_gdf_4326: gpd.GeoDataFrame):
    if area_gdf_4326.empty:
        raise RuntimeError("area geometry is empty; cannot clip source tables")
    clip_geom = area_gdf_4326.geometry.unary_union
    minx, miny, maxx, maxy = clip_geom.bounds
    return {
        "clip_wkt": clip_geom.wkt,
        "minx": float(minx),
        "miny": float(miny),
        "maxx": float(maxx),
        "maxy": float(maxy),
    }


def read_table_by_clip(engine, table: str, clip_ctx: dict, repair_invalid: bool = False):
    table_sql = _safe_table_name(table)
    sql = f"""
SELECT t.*
FROM {table_sql} t
WHERE t.geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)
  AND ST_Intersects(t.geom, ST_GeomFromText(:clip_wkt, 4326))
"""
    gdf = gpd.read_postgis(text(sql), engine, geom_col="geom", crs="EPSG:4326", params=clip_ctx)
    if not gdf.empty:
        gdf = gdf.rename(columns={"geom": "geometry"})
        gdf = gdf.set_geometry("geometry")
        if repair_invalid:
            invalid_mask = ~gdf.geometry.is_valid
            invalid_cnt = int(invalid_mask.sum())
            if invalid_cnt > 0:
                gdf.loc[invalid_mask, "geometry"] = gdf.loc[invalid_mask, "geometry"].make_valid()
                logger.info("repair invalid geometries: %d rows in %s", invalid_cnt, table_sql)
    return gdf


def read_processing_grids_by_area(engine, area_table: str, area_where: str):
    sql = _area_cte(area_table, area_where, 0.0, 4326) + """
SELECT g.grid_id, g.status, g.retry_count, g.geom
FROM processing_grids g, area a
WHERE ST_Intersects(g.geom, a.geom)
"""
    gdf = gpd.read_postgis(sql, engine, geom_col="geom", crs="EPSG:4326")
    if not gdf.empty:
        gdf = gdf.rename(columns={"geom": "geometry"}).set_geometry("geometry")
    return gdf


def _bounds_dict(gdf: gpd.GeoDataFrame):
    if gdf is None or gdf.empty:
        return None
    minx, miny, maxx, maxy = gdf.total_bounds
    return {
        "minx": float(minx),
        "miny": float(miny),
        "maxx": float(maxx),
        "maxy": float(maxy),
        "width": float(maxx - minx),
        "height": float(maxy - miny),
    }


def _extent_row(name: str, gdf: gpd.GeoDataFrame, target_crs: str, feature_count: int):
    if gdf is None or gdf.empty:
        return None
    gdf_metric = gdf.to_crs(target_crs)
    b_metric = _bounds_dict(gdf_metric)
    gdf_wgs = gdf.to_crs("EPSG:4326")
    b_wgs = _bounds_dict(gdf_wgs)
    geom = box(b_metric["minx"], b_metric["miny"], b_metric["maxx"], b_metric["maxy"])
    return {
        "name": name,
        "feature_count": int(feature_count),
        "target_crs": target_crs,
        "bbox_minx": b_metric["minx"],
        "bbox_miny": b_metric["miny"],
        "bbox_maxx": b_metric["maxx"],
        "bbox_maxy": b_metric["maxy"],
        "bbox_width_m": b_metric["width"],
        "bbox_height_m": b_metric["height"],
        "bbox_area_km2": float((b_metric["width"] * b_metric["height"]) / 1_000_000.0),
        "wgs84_minlon": b_wgs["minx"],
        "wgs84_minlat": b_wgs["miny"],
        "wgs84_maxlon": b_wgs["maxx"],
        "wgs84_maxlat": b_wgs["maxy"],
        "geometry": geom,
    }


def export_processing_grid_profile(grids_gdf: gpd.GeoDataFrame, out_dir: str, prefix: str, target_crs: str):
    if grids_gdf.empty:
        return {"count": 0}, None, None

    grids_metric = grids_gdf.to_crs(target_crs)
    bounds_metric = grids_metric.geometry.bounds
    widths = bounds_metric["maxx"] - bounds_metric["minx"]
    heights = bounds_metric["maxy"] - bounds_metric["miny"]
    areas = grids_metric.geometry.area

    grids_wgs = grids_gdf.to_crs("EPSG:4326")
    bounds_wgs = grids_wgs.geometry.bounds

    detail = pd.DataFrame(
        {
            "grid_id": grids_gdf["grid_id"].values,
            "status": grids_gdf["status"].values if "status" in grids_gdf.columns else None,
            "retry_count": grids_gdf["retry_count"].values if "retry_count" in grids_gdf.columns else None,
            "width_m": widths.values,
            "height_m": heights.values,
            "area_m2": areas.values,
            "wgs84_minlon": bounds_wgs["minx"].values,
            "wgs84_minlat": bounds_wgs["miny"].values,
            "wgs84_maxlon": bounds_wgs["maxx"].values,
            "wgs84_maxlat": bounds_wgs["maxy"].values,
        }
    )
    detail["area_km2"] = detail["area_m2"] / 1_000_000.0

    summary = {
        "count": int(len(detail)),
        "target_crs": target_crs,
        "width_m_median": float(np.median(detail["width_m"])),
        "height_m_median": float(np.median(detail["height_m"])),
        "area_km2_median": float(np.median(detail["area_km2"])),
        "area_km2_mean": float(detail["area_km2"].mean()),
        "area_km2_min": float(detail["area_km2"].min()),
        "area_km2_max": float(detail["area_km2"].max()),
    }

    detail_csv = resolve_writable_path(os.path.join(out_dir, f"{prefix}_processing_grids_profile.csv"))
    summary_json = resolve_writable_path(os.path.join(out_dir, f"{prefix}_processing_grids_profile.json"))
    detail.to_csv(detail_csv, index=False, encoding="utf-8-sig")
    with open(summary_json, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    return summary, detail_csv, summary_json


def export_conflict_samples(
    fused_before: gpd.GeoDataFrame,
    final_after: gpd.GeoDataFrame,
    roads_clean: gpd.GeoDataFrame,
    grids_gdf: gpd.GeoDataFrame,
    out_dir: str,
    prefix: str,
    top_k: int,
    random_k: int,
    random_seed: int,
):
    if fused_before.empty or grids_gdf.empty:
        logger.info("skip conflict sample export: fused_before or grids is empty.")
        return {"enabled": False, "reason": "fused_before_or_grids_empty"}

    _, status_gdf = build_constraint_graph(fused_before.copy(), roads_clean)
    if status_gdf.empty:
        logger.info("skip conflict sample export: no status data.")
        return {"enabled": False, "reason": "status_empty"}

    pts = status_gdf[["geometry", "c_status"]].copy()
    pts["geometry"] = pts.geometry.centroid
    grid_keep = grids_gdf[["grid_id", "geometry"]].copy()
    joined = gpd.sjoin(pts, grid_keep, how="inner", predicate="within")
    if joined.empty:
        logger.info("skip conflict sample export: no joined centroid-grid records.")
        return {"enabled": False, "reason": "join_empty"}

    agg = (
        joined.groupby("grid_id")
        .agg(
            bldg_count=("c_status", "size"),
            conflict_count=("c_status", lambda s: int((s == "Conflict").sum())),
            deleted_count=("c_status", lambda s: int((s == "Deleted").sum())),
        )
        .reset_index()
    )
    agg["conflict_ratio"] = agg["conflict_count"] / np.maximum(agg["bldg_count"], 1)

    grid_stats = grid_keep.merge(agg, on="grid_id", how="left").fillna(
        {"bldg_count": 0, "conflict_count": 0, "deleted_count": 0, "conflict_ratio": 0.0}
    )
    grid_stats = gpd.GeoDataFrame(grid_stats, geometry="geometry", crs=grid_keep.crs)

    hotspots = grid_stats[grid_stats["conflict_count"] > 0].sort_values(
        ["conflict_ratio", "conflict_count"], ascending=[False, False]
    ).head(top_k).copy()
    hotspots["sample_type"] = "top_k"
    hotspots["sample_rank"] = np.arange(1, len(hotspots) + 1)
    remaining = grid_stats[~grid_stats["grid_id"].isin(hotspots["grid_id"])]
    random_part = (
        remaining.sample(n=min(random_k, len(remaining)), random_state=random_seed).copy()
        if len(remaining) > 0 else remaining.copy()
    )
    random_part["sample_type"] = "random_k"
    random_part["sample_rank"] = np.arange(1, len(random_part) + 1)
    sample_grids = pd.concat([hotspots, random_part], ignore_index=True)
    sample_grids = gpd.GeoDataFrame(sample_grids, geometry="geometry", crs=grid_stats.crs)
    if sample_grids.empty:
        logger.info("skip conflict sample export: sampled grid set is empty.")
        return {"enabled": False, "reason": "sample_empty"}

    union_geom = sample_grids.unary_union
    before_export = fused_before.copy()
    before_export["c_status_before"] = status_gdf["c_status"].reindex(before_export.index).values
    before_export = before_export[before_export.geometry.intersects(union_geom)].copy()
    after_export = final_after[final_after.geometry.intersects(union_geom)].copy()

    out_grids = resolve_writable_path(os.path.join(out_dir, f"{prefix}_conflict_sample_grids.gpkg"))
    out_before = resolve_writable_path(os.path.join(out_dir, f"{prefix}_conflict_sample_buildings_before.gpkg"))
    out_after = resolve_writable_path(os.path.join(out_dir, f"{prefix}_conflict_sample_buildings_after.gpkg"))
    out_index_csv = resolve_writable_path(os.path.join(out_dir, f"{prefix}_conflict_sample_index.csv"))
    out_index_json = resolve_writable_path(os.path.join(out_dir, f"{prefix}_conflict_sample_index.json"))

    write_vector(sample_grids, out_grids, driver="GPKG")
    write_vector(before_export, out_before, driver="GPKG")
    write_vector(after_export, out_after, driver="GPKG")

    sample_wgs = sample_grids.to_crs("EPSG:4326")
    wgs_bounds = sample_wgs.geometry.bounds
    sample_index = pd.DataFrame(
        {
            "grid_id": sample_grids["grid_id"].values,
            "sample_type": sample_grids["sample_type"].values,
            "sample_rank": sample_grids["sample_rank"].values,
            "bldg_count": sample_grids["bldg_count"].values,
            "conflict_count": sample_grids["conflict_count"].values,
            "deleted_count": sample_grids["deleted_count"].values,
            "conflict_ratio": sample_grids["conflict_ratio"].values,
            "wgs84_minlon": wgs_bounds["minx"].values,
            "wgs84_minlat": wgs_bounds["miny"].values,
            "wgs84_maxlon": wgs_bounds["maxx"].values,
            "wgs84_maxlat": wgs_bounds["maxy"].values,
        }
    )
    sample_index.to_csv(out_index_csv, index=False, encoding="utf-8-sig")
    with open(out_index_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "top_k": int(top_k),
                "random_k": int(random_k),
                "random_seed": int(random_seed),
                "sample_count": int(len(sample_index)),
                "index_csv": out_index_csv,
                "index_preview": sample_index.head(20).to_dict(orient="records"),
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    logger.info(
        "conflict sample exported | grids=%d before=%d after=%d",
        len(sample_grids), len(before_export), len(after_export)
    )
    return {
        "enabled": True,
        "top_k": int(top_k),
        "random_k": int(random_k),
        "random_seed": int(random_seed),
        "sample_count": int(len(sample_grids)),
        "grid_gpkg": out_grids,
        "before_gpkg": out_before,
        "after_gpkg": out_after,
        "sample_index_csv": out_index_csv,
        "sample_index_json": out_index_json,
    }


def parse_args():
    default_jobs = max(1, min(12, (os.cpu_count() or 8) - 2))
    parser = argparse.ArgumentParser(description="Run GB test-area fusion directly from PostGIS tables")
    parser.add_argument("--host", default=os.getenv("PGHOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PGPORT", "6543")))
    parser.add_argument("--db", default=os.getenv("PGDATABASE", "pk_building"))
    parser.add_argument("--user", default=os.getenv("PGUSER", "pk_user"))
    parser.add_argument("--password", default=os.getenv("PGPASSWORD", ""))
    parser.add_argument("--area-table", default="test_area_gb")
    parser.add_argument("--area-where", default="")
    parser.add_argument("--bbox-buffer-m", type=float, default=150.0)
    parser.add_argument("--target-crs", default=CONFIG.TARGET_CRS)

    parser.add_argument("--google-table", default="google_building")
    parser.add_argument("--ms-table", default="ms_building")
    parser.add_argument("--osm-table", default="osm_building")
    parser.add_argument("--obm-table", default="obm_building")
    parser.add_argument("--road-table", default="osm_road")

    parser.add_argument("--r-prob", default="/data/pk_fusion_data/data/raster/Processed_4m/Presence_2023.vrt")
    parser.add_argument("--r-height", default="/data/pk_fusion_data/data/raster/Processed_4m/Height_2023.vrt")
    parser.add_argument("--out-dir", default="/data/pk_fusion_data/output/gb_test")
    parser.add_argument("--out-prefix", default="gb_fusion")

    parser.add_argument("--sample-top-k", type=int, default=25)
    parser.add_argument("--sample-random-k", type=int, default=25)
    parser.add_argument("--sample-seed", type=int, default=20260323)
    parser.add_argument("--repair-invalid", action="store_true", help="repair invalid geometries after DB read")

    parser.add_argument(
        "--n-jobs",
        type=int,
        default=default_jobs,
        help="General parallel workers for raster sampling / validation.",
    )
    parser.add_argument("--match-workers", type=int, default=0, help="0 means follow --n-jobs")
    parser.add_argument("--spatial-n-jobs", type=int, default=0, help="0 means follow --n-jobs")
    parser.add_argument("--blas-threads", type=int, default=1, help="keep 1 to avoid oversubscription")
    parser.add_argument("--parallel-min-nodes", type=int, default=1, help="spatial optimizer scheduling threshold")
    return parser.parse_args()


def main():
    args = parse_args()
    if not args.password:
        raise RuntimeError("database password is empty; set --password or PGPASSWORD")
    if args.n_jobs <= 0:
        raise RuntimeError("--n-jobs must be >= 1")
    if args.match_workers < 0 or args.spatial_n_jobs < 0:
        raise RuntimeError("--match-workers and --spatial-n-jobs must be >= 0")
    if args.blas_threads <= 0:
        raise RuntimeError("--blas-threads must be >= 1")
    if args.parallel_min_nodes <= 0:
        raise RuntimeError("--parallel-min-nodes must be >= 1")

    os.makedirs(args.out_dir, exist_ok=True)
    target_epsg = int(str(args.target_crs).split(":")[1])
    run_n_jobs = int(args.n_jobs)
    match_workers = int(args.match_workers) if args.match_workers > 0 else run_n_jobs
    spatial_n_jobs = int(args.spatial_n_jobs) if args.spatial_n_jobs > 0 else run_n_jobs
    stage = "init"
    counts_snapshot = {}
    t_run_start = time.perf_counter()

    try:
        spatial_opt_cfg.CONFIG.n_jobs = spatial_n_jobs
        if hasattr(spatial_opt_cfg.CONFIG, "blas_threads"):
            spatial_opt_cfg.CONFIG.blas_threads = int(args.blas_threads)
        if hasattr(spatial_opt_cfg.CONFIG, "parallel_component_min_nodes"):
            spatial_opt_cfg.CONFIG.parallel_component_min_nodes = int(args.parallel_min_nodes)
        blas_threads_effective = getattr(spatial_opt_cfg.CONFIG, "blas_threads", int(args.blas_threads))
        parallel_min_nodes_effective = getattr(
            spatial_opt_cfg.CONFIG, "parallel_component_min_nodes", int(args.parallel_min_nodes)
        )
        logger.info(
            "parallel settings | n_jobs=%d match_workers=%d spatial_n_jobs=%d blas_threads=%d parallel_min_nodes=%d",
            run_n_jobs, match_workers, spatial_n_jobs, blas_threads_effective, parallel_min_nodes_effective
        )

        stage = "connect_database"
        db = DbConfig(args.host, args.port, args.db, args.user, args.password)
        engine = build_engine(db)

        stage = "read_area"
        area_geom = read_area_geometry(engine, args.area_table, args.area_where, args.bbox_buffer_m, target_epsg)
        area_zone = _utm_zone_from_area_gdf(area_geom)
        prob_raster_path = _resolve_raster_for_zone(args.r_prob, area_zone)
        height_raster_path = _resolve_raster_for_zone(args.r_height, area_zone)
        prob_raster_available = _raster_available_for_area(prob_raster_path, area_geom)
        height_raster_available = _raster_available_for_area(height_raster_path, area_geom)
        clip_ctx = _build_clip_context(area_geom)
        logger.info(
            "clip bbox(wgs84): [%.6f, %.6f, %.6f, %.6f] | buffer_m=%.1f",
            clip_ctx["minx"], clip_ctx["miny"], clip_ctx["maxx"], clip_ctx["maxy"], args.bbox_buffer_m
        )
        logger.info(
            "resolved raster zone | utm_zone=%d | prob=%s | height=%s",
            area_zone, prob_raster_path, height_raster_path
        )
        if not prob_raster_available:
            logger.warning("presence raster unavailable for current area; default all buildings to Confirmed")
        if not height_raster_available:
            logger.warning("height raster unavailable for current area; skip raster height extraction")

        logger.info("load GB-area clipped source tables from PostGIS...")

        def timed_read(tag: str, table_name: str):
            t0 = time.perf_counter()
            logger.info("loading %s from %s ...", tag, table_name)
            gdf = read_table_by_clip(engine, table_name, clip_ctx, repair_invalid=args.repair_invalid)
            logger.info("loaded %s: %d rows in %.1fs", tag, len(gdf), time.perf_counter() - t0)
            return gdf

        stage = "read_source_tables"
        gg = timed_read("GG", args.google_table)
        ms = timed_read("MS", args.ms_table)
        osm = timed_read("OSM", args.osm_table)
        obm = timed_read("OBM", args.obm_table)
        roads = timed_read("ROAD", args.road_table)
        grids = read_processing_grids_by_area(engine, args.area_table, args.area_where)
        counts_snapshot.update(
            {
                "gg_loaded": int(len(gg)),
                "ms_loaded": int(len(ms)),
                "osm_loaded": int(len(osm)),
                "obm_loaded": int(len(obm)),
                "roads_loaded": int(len(roads)),
                "grids_loaded": int(len(grids)),
            }
        )

        for name, gdf in [("GG", gg), ("MS", ms), ("OSM", osm), ("OBM", obm), ("ROAD", roads), ("GRIDS", grids)]:
            logger.info("%s loaded: %d", name, len(gdf))

        stage = "reproject"
        gg = gg.to_crs(args.target_crs)
        ms = ms.to_crs(args.target_crs)
        osm = osm.to_crs(args.target_crs)
        obm = obm.to_crs(args.target_crs) if not obm.empty else obm
        roads = roads.to_crs(args.target_crs) if not roads.empty else roads
        grids = grids.to_crs(args.target_crs) if not grids.empty else grids
        area_geom = area_geom.to_crs(args.target_crs) if not area_geom.empty else area_geom

        stage = "preprocess_sources"
        gg = preprocess_buildings_before_validation(gg, "GG", min_area=CONFIG.AI_MIN_BUILDING_AREA)
        ms = preprocess_buildings_before_validation(ms, "MS", min_area=CONFIG.AI_MIN_BUILDING_AREA)
        osm = preprocess_buildings_before_validation(osm, "OSM", max_area=CONFIG.OSM_MAX_BUILDING_AREA)

        gg = attach_source_raw_attributes(gg, "GG")
        ms = attach_source_raw_attributes(ms, "MS")
        osm = attach_source_raw_attributes(osm, "OSM")

        if not obm.empty:
            gg = attach_obm_attributes(gg, obm, "GG", target_crs=args.target_crs)
            ms = attach_obm_attributes(ms, obm, "MS", target_crs=args.target_crs)
            osm = attach_obm_attributes(osm, obm, "OSM", target_crs=args.target_crs)

        stage = "presence_validation"
        if prob_raster_available:
            gg = validate_existence_parallel(
            gg, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=run_n_jobs,
            confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
            confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
            confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
            uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
            uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
            uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
        )
            ms = validate_existence_parallel(
            ms, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=run_n_jobs,
            confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
            confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
            confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
            uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
            uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
            uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
        )
            osm = validate_existence_parallel(
            osm, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=run_n_jobs,
            confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
            confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
            confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
            uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
            uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
            uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
        )
        else:
            gg = _mark_all_present(gg)
            ms = _mark_all_present(ms)
            osm = _mark_all_present(osm)

        missing_records = concat_geodataframes(
        [
            build_missing_excluded_records(gg, "GG"),
            build_missing_excluded_records(ms, "MS"),
            build_missing_excluded_records(osm, "OSM"),
        ],
        args.target_crs,
    )

        gg_active = gg[gg["eligible_for_fusion"]].copy()
        ms_active = ms[ms["eligible_for_fusion"]].copy()
        osm_active = osm[osm["eligible_for_fusion"]].copy()
        gg_active["gg_ids_lineage"] = gg_active.index.map(str)
        ms_active["ms_ids_lineage"] = ms_active.index.map(str)
        osm_active["osm_ids_lineage"] = osm_active.index.map(str)
        counts_snapshot.update(
            {
                "gg_fusion_ready": int(len(gg_active)),
                "ms_fusion_ready": int(len(ms_active)),
                "osm_fusion_ready": int(len(osm_active)),
                "missing_deleted_count": int(len(missing_records)),
            }
        )
        logger.info(
        "fusion-ready counts | GG:%d/%d MS:%d/%d OSM:%d/%d",
        len(gg_active), len(gg), len(ms_active), len(ms), len(osm_active), len(osm)
        )

        stage = "fusion"
        match_cfg = MatchConfig()
        match_cfg.workers = match_workers
        fused_r1 = execute_v8_fusion(ms_active, gg_active, roads, match_cfg, base_name="MS", target_name="GG")
        if not fused_r1.empty:
            if "rel_type" in fused_r1.columns:
                fused_r1["round1_relation"] = fused_r1["rel_type"]
            if "fusion_type" in fused_r1.columns:
                fused_r1["round1_fusion_type"] = fused_r1["fusion_type"]
        fused_final_raw = execute_v8_fusion(fused_r1, osm_active, roads, match_cfg, base_name="FUSED_MS_GG", target_name="OSM")
        if "rel_type" in fused_final_raw.columns:
            fused_final_raw["match_rel"] = fused_final_raw["rel_type"]
            fused_final_raw["round2_relation"] = fused_final_raw["rel_type"]
        if "fusion_type" in fused_final_raw.columns:
            fused_final_raw["round2_fusion_type"] = fused_final_raw["fusion_type"]
        counts_snapshot["fused_raw_count"] = int(len(fused_final_raw))

        stage = "road_and_graph_adjustment"
        fused_final_raw["is_toll"] = "No"
        if not fused_final_raw.empty and roads is not None and not roads.empty:
            road_tree_lines = STRtree(roads.geometry.values)
            try:
                b_idx, _ = road_tree_lines.query(fused_final_raw.geometry.values, predicate="intersects")
                if len(b_idx) > 0:
                    hit_counts = np.bincount(b_idx, minlength=len(fused_final_raw))
                    fused_final_raw.loc[hit_counts >= 2, "is_toll"] = "Yes"
            except Exception:
                for idx, b_row in fused_final_raw.iterrows():
                    if len(road_tree_lines.query(b_row.geometry, predicate="intersects")) >= 2:
                        fused_final_raw.at[idx, "is_toll"] = "Yes"

        roads_shifted = optimize_road_topology(roads, fused_final_raw)
        roads_clean = preprocess_road_network(roads_shifted, fused_final_raw)
        final_adjusted_bldg = run_graph_optimization_v5(
            fused_final_raw, roads_clean
        )
        spatial_deleted = build_spatial_deleted_records(fused_final_raw, final_adjusted_bldg)
        fusion_conflict_summary = summarize_conflict_pairs(fused_final_raw)
        graph_conflict_summary = summarize_conflict_pairs(final_adjusted_bldg)
        counts_snapshot["graph_adjust_count"] = int(len(final_adjusted_bldg))

        stage = "post_shrink"
        post_shrink_summary = {
        "enabled": False,
        "threshold_area_m2": float(CONFIG.POST_SHRINK_THRESHOLD_M2),
        "scale_cap_pct": float(CONFIG.POST_SHRINK_SCALE_CAP_PCT),
        "scale_step_pct": float(CONFIG.POST_SHRINK_SCALE_STEP_PCT),
        "initial_conflict_pairs": int(graph_conflict_summary["pair_count"]),
        "final_conflict_pairs": int(graph_conflict_summary["pair_count"]),
    }
        if getattr(CONFIG, "ENABLE_POST_CONFLICT_SHRINK", False):
            final_adjusted_bldg, post_shrink_summary = run_post_conflict_shrink_refinement(
                final_adjusted_bldg,
                threshold_area_m2=CONFIG.POST_SHRINK_THRESHOLD_M2,
                scale_cap_pct=CONFIG.POST_SHRINK_SCALE_CAP_PCT,
                scale_step_pct=CONFIG.POST_SHRINK_SCALE_STEP_PCT,
                silent=False,
            )

        stage = "height_extraction"
        final_conflict_summary = summarize_conflict_pairs(final_adjusted_bldg)
        final_conflict_buildings = build_conflict_building_records(final_adjusted_bldg, stage_name="final_post_shrink")
        if height_raster_available:
            final_adjusted_bldg = extract_height_parallel(final_adjusted_bldg, height_raster_path, n_jobs=run_n_jobs)
        else:
            if "H_Raster" not in final_adjusted_bldg.columns:
                final_adjusted_bldg["H_Raster"] = 0.0
            if "height" not in final_adjusted_bldg.columns:
                final_adjusted_bldg["height"] = final_adjusted_bldg["H_Raster"]

        stage = "metrics"
        metrics, conflict_pair_details = calculate_metrics(
            fused_final_raw, final_adjusted_bldg, roads_clean, return_pair_details=True
        )
        metrics["fusion_conflict_pairs_before_adjustment"] = int(fusion_conflict_summary["pair_count"])
        metrics["graph_adjust_conflict_pairs"] = int(graph_conflict_summary["pair_count"])
        metrics["post_shrink_conflict_pairs"] = int(final_conflict_summary["pair_count"])
        metrics["post_shrink_conflict_buildings"] = int(len(final_conflict_buildings))
        metrics["fusion_overlap_area_before_adjustment_m2"] = float(fusion_conflict_summary["overlap_area_m2"])
        metrics["graph_adjust_overlap_area_m2"] = float(graph_conflict_summary["overlap_area_m2"])
        metrics["post_shrink_overlap_area_m2"] = float(final_conflict_summary["overlap_area_m2"])
        metrics["severe_conflict_deleted_count"] = int(len(spatial_deleted))
        metrics["missing_deleted_count"] = int(len(missing_records))
        metrics["post_conflict_shrink"] = post_shrink_summary

        stage = "write_outputs"
        detail_paths = write_conflict_pair_details(args.out_dir, conflict_pair_details)
        metrics.update(detail_paths)
        metrics_json = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_metrics_7d.json"))
        metrics_csv = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_metrics_7d.csv"))
        with open(metrics_json, "w", encoding="utf-8") as f:
            json.dump(metrics, f, ensure_ascii=False, indent=2)
        pd.DataFrame([metrics]).to_csv(metrics_csv, index=False, encoding="utf-8-sig")

        missing_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_missing_deleted_records.gpkg"))
        severe_deleted_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_severe_conflict_deleted_records.gpkg"))
        remaining_conflict_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_remaining_conflict_buildings.gpkg"))
        roads_shifted_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_roads_shifted.gpkg"))
        roads_clean_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_roads_clean.gpkg"))

        if not missing_records.empty:
            write_vector(missing_records, missing_out, driver="GPKG")
        else:
            missing_out = None

        if not spatial_deleted.empty:
            write_vector(spatial_deleted, severe_deleted_out, driver="GPKG")
        else:
            severe_deleted_out = None

        if not final_conflict_buildings.empty:
            write_vector(final_conflict_buildings, remaining_conflict_out, driver="GPKG")
        else:
            remaining_conflict_out = None

        if roads_shifted is not None and not roads_shifted.empty:
            write_vector(roads_shifted, roads_shifted_out, driver="GPKG")
        else:
            roads_shifted_out = None

        if roads_clean is not None and not roads_clean.empty:
            write_vector(roads_clean, roads_clean_out, driver="GPKG")
        else:
            roads_clean_out = None

        excluded = concat_geodataframes([missing_records, spatial_deleted], args.target_crs)
        excluded_out = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_excluded_records.gpkg"))
        if not excluded.empty:
            write_vector(excluded, excluded_out, driver="GPKG")

        sample_meta = export_conflict_samples(
            fused_before=fused_final_raw,
            final_after=final_adjusted_bldg,
            roads_clean=roads_clean,
            grids_gdf=grids,
            out_dir=args.out_dir,
            prefix=args.out_prefix,
            top_k=args.sample_top_k,
            random_k=args.sample_random_k,
            random_seed=args.sample_seed,
        )

        grid_profile_summary, grid_profile_csv, grid_profile_json = export_processing_grid_profile(
            grids_gdf=grids,
            out_dir=args.out_dir,
            prefix=args.out_prefix,
            target_crs=args.target_crs,
        )

        extent_rows = []
        for row in [
            _extent_row("area_scope", area_geom, args.target_crs, len(area_geom)),
            _extent_row("processing_grids_scope", grids, args.target_crs, len(grids)),
            _extent_row("fused_result", final_adjusted_bldg, args.target_crs, len(final_adjusted_bldg)),
            _extent_row("excluded_records", excluded, args.target_crs, len(excluded)),
        ]:
            if row is not None:
                extent_rows.append(row)

        extent_gdf = gpd.GeoDataFrame(extent_rows, geometry="geometry", crs=args.target_crs) if extent_rows else gpd.GeoDataFrame()
        extent_gpkg = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_extent_markers.gpkg"))
        extent_csv = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_extent_markers.csv"))
        extent_json = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_extent_markers.json"))
        if not extent_gdf.empty:
            write_vector(extent_gdf, extent_gpkg, driver="GPKG")
            extent_df = pd.DataFrame(extent_gdf.drop(columns="geometry"))
            extent_df.to_csv(extent_csv, index=False, encoding="utf-8-sig")
            with open(extent_json, "w", encoding="utf-8") as f:
                json.dump(extent_df.to_dict(orient="records"), f, ensure_ascii=False, indent=2)
        else:
            extent_gpkg = None
            extent_csv = None
            extent_json = None

        rename_dict = {
        "wzp_score": "presence_score_2023",
        "avg_prob": "presence_mean_prob_2023",
        "exist_stat": "presence_status_2023",
        "core_score": "presence_core_score_2023",
        "core_avg_prob": "presence_core_mean_prob_2023",
        "core_p90_prob": "presence_core_p90_prob_2023",
        "core_max_prob": "presence_core_max_prob_2023",
        "core_px_count": "presence_px_count_2023",
        "core_support_ratio": "presence_support_ratio_2023",
        "eligible_for_fusion": "eligible_for_fusion_2023",
        "raster_cell_m": "raster_cell_m_2023",
        "H_Raster": "height_raster_2023",
        "height": "height_2023",
        "src_flag": "source_summary",
        "match_rel_type": "m_rel_typ",
    }
        final_adjusted_bldg.rename(columns=rename_dict, inplace=True)
        diagnostic_output = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_diagnostics.gpkg"))
        write_vector(ensure_diagnostic_delivery_columns(final_adjusted_bldg), diagnostic_output, driver="GPKG")
        final_adjusted_bldg = ensure_final_delivery_columns(final_adjusted_bldg)
        output_gpkg = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}.gpkg"))
        write_vector(final_adjusted_bldg, output_gpkg, driver="GPKG")

        metrics["missing_deleted_output"] = missing_out
        metrics["severe_conflict_deleted_output"] = severe_deleted_out
        metrics["remaining_conflict_buildings_output"] = remaining_conflict_out
        metrics["roads_shifted_output"] = roads_shifted_out
        metrics["roads_clean_output"] = roads_clean_out
        metrics["diagnostic_output"] = diagnostic_output
        with open(metrics_json, "w", encoding="utf-8") as f:
            json.dump(metrics, f, ensure_ascii=False, indent=2)
        pd.DataFrame([metrics]).to_csv(metrics_csv, index=False, encoding="utf-8-sig")

        summary = {
            "status": "ok",
            "output_gpkg": output_gpkg,
            "metrics_json": metrics_json,
            "metrics_csv": metrics_csv,
            "excluded_output": excluded_out if not excluded.empty else None,
            "missing_deleted_output": missing_out,
            "severe_conflict_deleted_output": severe_deleted_out,
            "remaining_conflict_buildings_output": remaining_conflict_out,
            "roads_shifted_output": roads_shifted_out,
            "roads_clean_output": roads_clean_out,
            "diagnostic_output": diagnostic_output if Path(diagnostic_output).exists() else None,
            "conflict_pair_details_json": detail_paths.get("conflict_pair_details_json"),
            "resolved_conflict_pairs_csv": detail_paths.get("resolved_conflict_pairs_csv"),
            "reduced_conflict_pairs_csv": detail_paths.get("reduced_conflict_pairs_csv"),
            "new_conflict_pairs_csv": detail_paths.get("new_conflict_pairs_csv"),
            "sample_meta": sample_meta,
            "processing_grids_profile_csv": grid_profile_csv,
            "processing_grids_profile_json": grid_profile_json,
            "processing_grids_profile_summary": grid_profile_summary,
            "extent_markers_gpkg": extent_gpkg,
            "extent_markers_csv": extent_csv,
            "extent_markers_json": extent_json,
            "counts": {
                "gg": int(len(gg)),
                "ms": int(len(ms)),
                "osm": int(len(osm)),
                "obm": int(len(obm)),
                "roads": int(len(roads)),
                "fused_final": int(len(final_adjusted_bldg)),
            },
            "parallel": {
                "n_jobs": run_n_jobs,
                "match_workers": match_workers,
                "spatial_n_jobs": spatial_n_jobs,
                "blas_threads": int(args.blas_threads),
                "parallel_min_nodes": int(args.parallel_min_nodes),
            },
            "raster_resolution": {
                "utm_zone": int(area_zone),
                "r_prob_input": args.r_prob,
                "r_prob_resolved": prob_raster_path,
                "r_prob_available": bool(prob_raster_available),
                "r_height_input": args.r_height,
                "r_height_resolved": height_raster_path,
                "r_height_available": bool(height_raster_available),
            },
        }
        summary_json = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_run_summary.json"))
        with open(summary_json, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        logger.info("GB run finished. summary: %s", summary_json)
    except Exception as e:
        error_payload = {
            "status": "failed",
            "stage": stage,
            "error_type": type(e).__name__,
            "error_message": str(e),
            "traceback": traceback.format_exc(),
            "elapsed_sec": float(time.perf_counter() - t_run_start),
            "counts_snapshot": counts_snapshot,
            "args": {
                "area_table": args.area_table,
                "area_where": args.area_where,
                "out_dir": args.out_dir,
                "out_prefix": args.out_prefix,
                "target_crs": args.target_crs,
            },
        }
        error_json = write_run_error(args.out_dir, args.out_prefix, error_payload)
        summary = {
            "status": "failed",
            "stage": stage,
            "error_type": type(e).__name__,
            "error_message": str(e),
            "run_error_json": error_json,
            "elapsed_sec": float(time.perf_counter() - t_run_start),
            "counts_snapshot": counts_snapshot,
        }
        summary_json = resolve_writable_path(os.path.join(args.out_dir, f"{args.out_prefix}_run_summary.json"))
        with open(summary_json, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        logger.exception("GB run failed at stage=%s | summary: %s", stage, summary_json)
        raise


if __name__ == "__main__":
    main()
