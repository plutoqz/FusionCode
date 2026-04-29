import argparse
import json
import logging
import os
import tempfile
import time
import traceback
from pathlib import Path

import geopandas as gpd
import pandas as pd

from run_gb_from_postgis import (
    DbConfig,
    _build_clip_context,
    _raster_available_for_area,
    _resolve_raster_for_zone,
    _utm_zone_from_area_gdf,
    build_engine,
    read_area_geometry,
    read_table_by_clip,
)


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - [DRS4BR-POSTGIS] %(message)s")
logger = logging.getLogger(__name__)


def parse_args():
    default_jobs = max(1, min(12, (os.cpu_count() or 8) - 2))
    parser = argparse.ArgumentParser(description="Run DRS4BR local pipeline (C++ + Z1R3) from PostGIS tables.")
    parser.add_argument(
        "--host",
        default=os.getenv("GIS_DB_HOST") or os.getenv("POSTGRES_HOST") or os.getenv("DB_HOST") or os.getenv("PGHOST", "127.0.0.1"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(
            os.getenv("GIS_DB_PORT")
            or os.getenv("POSTGRES_PORT")
            or os.getenv("DB_PORT")
            or os.getenv("PGPORT")
            or "6543"
        ),
    )
    parser.add_argument(
        "--db",
        default=os.getenv("GIS_DB_NAME")
        or os.getenv("POSTGRES_DB")
        or os.getenv("DB_NAME")
        or os.getenv("PGDATABASE", "pk_building"),
    )
    parser.add_argument(
        "--user",
        default=os.getenv("GIS_DB_USER")
        or os.getenv("POSTGRES_USER")
        or os.getenv("DB_USER")
        or os.getenv("PGUSER", "pk_user"),
    )
    parser.add_argument(
        "--password",
        default=os.getenv("GIS_DB_PASSWORD")
        or os.getenv("POSTGRES_PASSWORD")
        or os.getenv("DB_PASSWORD")
        or os.getenv("PGPASSWORD", ""),
    )
    parser.add_argument("--area-table", default="pak_boundary")
    parser.add_argument("--area-where", default="")
    parser.add_argument("--bbox-buffer-m", type=float, default=150.0)
    parser.add_argument("--target-crs", default="EPSG:32643")
    parser.add_argument("--google-table", default="google_building")
    parser.add_argument("--ms-table", default="ms_building")
    parser.add_argument("--osm-table", default="osm_building")
    parser.add_argument("--obm-table", default="obm_building")
    parser.add_argument("--road-table", default="osm_road")
    parser.add_argument("--r-prob", default="")
    parser.add_argument("--r-height", default="")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--out-prefix", required=True)
    parser.add_argument("--repair-invalid", action="store_true")
    parser.add_argument("--n-jobs", type=int, default=default_jobs)
    parser.add_argument("--match-workers", type=int, default=0, help="0 means follow --n-jobs")
    parser.add_argument("--spatial-n-jobs", type=int, default=0, help="reserved for compatibility")
    parser.add_argument("--match-backend", default="process")
    parser.add_argument("--match-engine", default="cpp", choices=["cpp", "v8"])
    parser.add_argument("--cpp-repo", default="")
    parser.add_argument("--cpp-exe", default="")
    return parser.parse_args()


def _write_run_error(out_dir: str, out_prefix: str, payload: dict) -> str:
    error_json = Path(out_dir) / f"{out_prefix}_run_error.json"
    error_json.parent.mkdir(parents=True, exist_ok=True)
    error_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(error_json)


def _ensure_output_dir(path: str) -> None:
    Path(path).mkdir(parents=True, exist_ok=True)


def _write_vector(path: Path, gdf: gpd.GeoDataFrame, target_crs: str) -> str:
    out = gdf
    if out.crs is None:
        out = out.set_crs("EPSG:4326")
    if target_crs and str(out.crs) != str(target_crs):
        out = out.to_crs(target_crs)
    if "geometry" not in out.columns:
        out = gpd.GeoDataFrame(out, geometry=[], crs=target_crs)
    out.to_file(path, driver="GPKG")
    return str(path)


def _collect_counts(paths: dict) -> dict:
    counts = {}
    for key, value in paths.items():
        if key.endswith("_path"):
            continue
        if isinstance(value, gpd.GeoDataFrame):
            counts[f"{key}_loaded"] = int(len(value))
    return counts


def main():
    args = parse_args()
    if not args.password:
        raise RuntimeError("database password is empty; set --password or PGPASSWORD")
    if args.n_jobs <= 0:
        raise RuntimeError("--n-jobs must be >= 1")
    if args.match_workers < 0:
        raise RuntimeError("--match-workers must be >= 0")

    _ensure_output_dir(args.out_dir)
    t_run_start = time.perf_counter()
    stage = "init"

    try:
        stage = "import_adapter"
        # Allow importing root-level algorithm_adapter from algorithm_core/.
        project_root = Path(__file__).resolve().parent.parent
        if str(project_root) not in os.sys.path:
            os.sys.path.insert(0, str(project_root))
        from algorithm_adapter import run_full_pipeline  # noqa: WPS433

        stage = "connect_database"
        db = DbConfig(args.host, args.port, args.db, args.user, args.password)
        engine = build_engine(db)

        stage = "read_area"
        target_epsg = int(str(args.target_crs).split(":")[1])
        area_geom = read_area_geometry(engine, args.area_table, args.area_where, args.bbox_buffer_m, target_epsg)
        area_zone = _utm_zone_from_area_gdf(area_geom)
        prob_raster_path = _resolve_raster_for_zone(args.r_prob, area_zone) if args.r_prob else ""
        height_raster_path = _resolve_raster_for_zone(args.r_height, area_zone) if args.r_height else ""
        prob_raster_available = _raster_available_for_area(prob_raster_path, area_geom) if prob_raster_path else False
        height_raster_available = _raster_available_for_area(height_raster_path, area_geom) if height_raster_path else False
        clip_ctx = _build_clip_context(area_geom)

        logger.info(
            "clip bbox(wgs84): [%.6f, %.6f, %.6f, %.6f] | buffer_m=%.1f",
            clip_ctx["minx"], clip_ctx["miny"], clip_ctx["maxx"], clip_ctx["maxy"], args.bbox_buffer_m
        )
        logger.info(
            "resolved raster zone | utm_zone=%d | prob=%s | height=%s",
            area_zone, prob_raster_path, height_raster_path
        )

        stage = "read_source_tables"
        gg = read_table_by_clip(engine, args.google_table, clip_ctx, repair_invalid=args.repair_invalid)
        ms = read_table_by_clip(engine, args.ms_table, clip_ctx, repair_invalid=args.repair_invalid)
        osm = read_table_by_clip(engine, args.osm_table, clip_ctx, repair_invalid=args.repair_invalid)
        obm = read_table_by_clip(engine, args.obm_table, clip_ctx, repair_invalid=args.repair_invalid)
        roads = read_table_by_clip(engine, args.road_table, clip_ctx, repair_invalid=args.repair_invalid)

        logger.info(
            "loaded sources | GG=%d MS=%d OSM=%d OBM=%d ROAD=%d",
            len(gg), len(ms), len(osm), len(obm), len(roads)
        )

        stage = "write_temp_inputs"
        with tempfile.TemporaryDirectory(prefix="drs4br_pg_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            gg_path = _write_vector(tmp_root / "gg.gpkg", gg, args.target_crs)
            ms_path = _write_vector(tmp_root / "ms.gpkg", ms, args.target_crs)
            osm_path = _write_vector(tmp_root / "osm.gpkg", osm, args.target_crs)
            road_path = _write_vector(tmp_root / "roads.gpkg", roads, args.target_crs)
            obm_path = ""
            if not obm.empty:
                obm_path = _write_vector(tmp_root / "obm.gpkg", obm, args.target_crs)

            out_gpkg = str(Path(args.out_dir) / f"{args.out_prefix}.gpkg")
            out_csv = str(Path(args.out_dir) / f"{args.out_prefix}_metrics_7d.csv")
            out_conflict = str(Path(args.out_dir) / f"{args.out_prefix}_remaining_conflict_buildings.gpkg")

            run_n_jobs = int(args.n_jobs)
            match_workers = int(args.match_workers) if args.match_workers > 0 else run_n_jobs

            local_params = {
                "google_building": gg_path,
                "ms_building": ms_path,
                "osm_building": osm_path,
                "obm_building": obm_path,
                "road": road_path,
                "r_prob": prob_raster_path if prob_raster_available else "",
                "r_height": height_raster_path if height_raster_available else "",
                "target_crs": args.target_crs,
                "n_jobs": run_n_jobs,
                "match_workers": match_workers,
                "match_backend": str(args.match_backend or "process"),
                "match_engine": str(args.match_engine or "cpp"),
                "fused_output": out_gpkg,
                "output_csv": out_csv,
                "output_shp": out_conflict,
            }
            if str(args.cpp_repo or "").strip():
                local_params["cpp_repo"] = str(args.cpp_repo).strip()
            if str(args.cpp_exe or "").strip():
                local_params["cpp_exe"] = str(args.cpp_exe).strip()

            stage = "run_local_pipeline"
            last_progress = {"p": -1}

            def _progress_cb(percent: int, msg: str | None) -> bool:
                p = int(percent)
                if p != last_progress["p"]:
                    last_progress["p"] = p
                    logger.info("progress=%d%% %s", p, str(msg or ""))
                return True

            run_full_pipeline(local_params, _progress_cb)

        stage = "write_summary"
        metrics_json = str(Path(args.out_dir) / f"{args.out_prefix}_metrics_7d.json")
        if not Path(metrics_json).exists() and Path(out_csv).exists():
            try:
                row = pd.read_csv(out_csv).head(1)
                if not row.empty:
                    Path(metrics_json).write_text(
                        json.dumps(row.iloc[0].to_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
            except Exception:
                metrics_json = ""

        summary = {
            "status": "ok",
            "output_gpkg": out_gpkg if Path(out_gpkg).exists() else None,
            "metrics_json": metrics_json if metrics_json and Path(metrics_json).exists() else None,
            "metrics_csv": out_csv if Path(out_csv).exists() else None,
            "remaining_conflict_buildings_output": out_conflict if Path(out_conflict).exists() else None,
            "roads_shifted_output": str(Path(args.out_dir) / f"{args.out_prefix}_roads_shifted.gpkg"),
            "roads_clean_output": str(Path(args.out_dir) / f"{args.out_prefix}_roads_clean.gpkg"),
            "counts": _collect_counts(
                {
                    "gg": gg,
                    "ms": ms,
                    "osm": osm,
                    "obm": obm,
                    "roads": roads,
                }
            ),
            "parallel": {
                "n_jobs": int(args.n_jobs),
                "match_workers": int(args.match_workers) if args.match_workers > 0 else int(args.n_jobs),
                "match_backend": str(args.match_backend or "process"),
            },
            "pipeline": {
                "mode": "drs4br_local_adapter",
                "match_engine": str(args.match_engine or "cpp"),
                "target_crs": str(args.target_crs),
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
        summary_json = Path(args.out_dir) / f"{args.out_prefix}_run_summary.json"
        summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("DRS4BR PostGIS run finished. summary: %s", summary_json)
    except Exception as exc:
        error_payload = {
            "status": "failed",
            "stage": stage,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "traceback": traceback.format_exc(),
            "elapsed_sec": float(time.perf_counter() - t_run_start),
        }
        error_json = _write_run_error(args.out_dir, args.out_prefix, error_payload)
        summary = {
            "status": "failed",
            "stage": stage,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "run_error_json": error_json,
            "elapsed_sec": float(time.perf_counter() - t_run_start),
        }
        summary_json = Path(args.out_dir) / f"{args.out_prefix}_run_summary.json"
        summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.exception("DRS4BR PostGIS run failed at stage=%s | summary: %s", stage, summary_json)
        raise


if __name__ == "__main__":
    main()
