from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import box
from shapely.strtree import STRtree

from MapTileTool.FusionTool.lake import process_lake_fusion
from MapTileTool.FusionTool.river import perform_river_fusion
from MapTileTool.FusionTool.road import process_road_fusion


# Ensure algorithm_core modules resolve their own config.py.
_APP_ROOT = Path(__file__).resolve().parent
_ALGO_ROOT = _APP_ROOT / "algorithm_core"
if str(_ALGO_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALGO_ROOT))

CORE_CONFIG = None
attach_source_raw_attributes = None
build_conflict_building_records = None
ensure_conflict_delivery_columns = None
ensure_diagnostic_delivery_columns = None
ensure_final_delivery_columns = None
build_missing_excluded_records = None
build_spatial_deleted_records = None
concat_geodataframes = None
preprocess_buildings_before_validation = None
MatchConfig = None
execute_v8_fusion = None
attach_obm_attributes = None
run_post_conflict_shrink_refinement = None
calculate_metrics = None
summarize_conflict_pairs = None
optimize_road_topology = None
preprocess_road_network = None
run_graph_optimization_v5 = None
spatial_opt_cfg = None
apply_z1r3_overrides = None
restore_z1r3_config = None
road_tail_refinement = None
snapshot_z1r3_config = None
z1r3_overrides = None
extract_height_parallel = None
validate_existence_parallel = None
_CORE_IMPORT_ERROR = None
_CORE_IMPORTED = False


ProgressCallback = Callable[[int, str | None], bool]
LOCAL_CHUNK_DEG = 0.4
LOCAL_CHUNK_BUFFER_M = 150.0
CPP_REPO_ENV = "DRS4BR_CPP_REPO"
CPP_EXE_ENV = "DRS4BR_CPP_EXE"
MATCH_ENGINE_ENV = "DRS4BR_MATCH_ENGINE"
ANCHOR_SOURCES: tuple[str, ...] = ("OSM", "GG", "MS")


def _ensure_core_imported() -> None:
    global CORE_CONFIG
    global attach_source_raw_attributes
    global build_conflict_building_records
    global ensure_conflict_delivery_columns
    global ensure_diagnostic_delivery_columns
    global ensure_final_delivery_columns
    global build_missing_excluded_records
    global build_spatial_deleted_records
    global concat_geodataframes
    global preprocess_buildings_before_validation
    global MatchConfig
    global execute_v8_fusion
    global attach_obm_attributes
    global run_post_conflict_shrink_refinement
    global calculate_metrics
    global summarize_conflict_pairs
    global optimize_road_topology
    global preprocess_road_network
    global run_graph_optimization_v5
    global spatial_opt_cfg
    global apply_z1r3_overrides
    global restore_z1r3_config
    global road_tail_refinement
    global snapshot_z1r3_config
    global z1r3_overrides
    global extract_height_parallel
    global validate_existence_parallel
    global _CORE_IMPORT_ERROR
    global _CORE_IMPORTED

    if _CORE_IMPORTED:
        return
    if _CORE_IMPORT_ERROR is not None:
        raise RuntimeError(
            "Algorithm dependencies are missing. Please install rasterio/scipy/shapely/geopandas first."
        ) from _CORE_IMPORT_ERROR

    try:
        from config import CONFIG as _CORE_CONFIG  # type: ignore  # noqa: E402
        from main import (  # type: ignore  # noqa: E402
            attach_source_raw_attributes as _attach_source_raw_attributes,
            build_conflict_building_records as _build_conflict_building_records,
            ensure_conflict_delivery_columns as _ensure_conflict_delivery_columns,
            ensure_diagnostic_delivery_columns as _ensure_diagnostic_delivery_columns,
            ensure_final_delivery_columns as _ensure_final_delivery_columns,
            build_missing_excluded_records as _build_missing_excluded_records,
            build_spatial_deleted_records as _build_spatial_deleted_records,
            concat_geodataframes as _concat_geodataframes,
            preprocess_buildings_before_validation as _preprocess_buildings_before_validation,
        )
        from models.matching_engine import MatchConfig as _MatchConfig, execute_v8_fusion as _execute_v8_fusion  # type: ignore  # noqa: E402
        from models.obm_enricher import attach_obm_attributes as _attach_obm_attributes  # type: ignore  # noqa: E402
        from models.post_conflict_shrink_refiner import run_post_conflict_shrink_refinement as _run_post_conflict_shrink_refinement  # type: ignore  # noqa: E402
        from models.spatial_optimizer import (  # type: ignore  # noqa: E402
            calculate_metrics as _calculate_metrics,
            summarize_conflict_pairs as _summarize_conflict_pairs,
            optimize_road_topology as _optimize_road_topology,
            preprocess_road_network as _preprocess_road_network,
            run_graph_optimization_v5 as _run_graph_optimization_v5,
        )
        import models.spatial_optimizer as _spatial_opt_cfg  # type: ignore  # noqa: E402
        from models.z1r3_conflict import (  # type: ignore  # noqa: E402
            apply_overrides as _apply_z1r3_overrides,
            restore_config as _restore_z1r3_config,
            road_tail_refinement as _road_tail_refinement,
            snapshot_config as _snapshot_z1r3_config,
            z1r3_overrides as _z1r3_overrides,
        )
        from models.temporal_validator import extract_height_parallel as _extract_height_parallel, validate_existence_parallel as _validate_existence_parallel  # type: ignore  # noqa: E402
    except Exception as exc:  # noqa: BLE001
        _CORE_IMPORT_ERROR = exc
        raise RuntimeError(
            "Algorithm dependencies are missing. Please install rasterio/scipy/shapely/geopandas first."
        ) from exc

    CORE_CONFIG = _CORE_CONFIG
    attach_source_raw_attributes = _attach_source_raw_attributes
    build_conflict_building_records = _build_conflict_building_records
    ensure_conflict_delivery_columns = _ensure_conflict_delivery_columns
    ensure_diagnostic_delivery_columns = _ensure_diagnostic_delivery_columns
    ensure_final_delivery_columns = _ensure_final_delivery_columns
    build_missing_excluded_records = _build_missing_excluded_records
    build_spatial_deleted_records = _build_spatial_deleted_records
    concat_geodataframes = _concat_geodataframes
    preprocess_buildings_before_validation = _preprocess_buildings_before_validation
    MatchConfig = _MatchConfig
    execute_v8_fusion = _execute_v8_fusion
    attach_obm_attributes = _attach_obm_attributes
    run_post_conflict_shrink_refinement = _run_post_conflict_shrink_refinement
    calculate_metrics = _calculate_metrics
    summarize_conflict_pairs = _summarize_conflict_pairs
    optimize_road_topology = _optimize_road_topology
    preprocess_road_network = _preprocess_road_network
    run_graph_optimization_v5 = _run_graph_optimization_v5
    spatial_opt_cfg = _spatial_opt_cfg
    apply_z1r3_overrides = _apply_z1r3_overrides
    restore_z1r3_config = _restore_z1r3_config
    road_tail_refinement = _road_tail_refinement
    snapshot_z1r3_config = _snapshot_z1r3_config
    z1r3_overrides = _z1r3_overrides
    extract_height_parallel = _extract_height_parallel
    validate_existence_parallel = _validate_existence_parallel
    _CORE_IMPORTED = True


def _update(progress_callback: ProgressCallback, percent: int, msg: str) -> None:
    if not progress_callback(int(max(0, min(100, percent))), msg):
        raise RuntimeError("User canceled")


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _default_n_jobs() -> int:
    cfg_value = getattr(CORE_CONFIG, "N_JOBS", -1)
    try:
        n_jobs = int(cfg_value)
    except Exception:
        n_jobs = -1
    if n_jobs == 0:
        return -1
    if n_jobs < -1:
        return -1
    return n_jobs


def _resolve_n_jobs(params: dict[str, Any]) -> int:
    raw = params.get("n_jobs")
    if raw is None or str(raw).strip() == "":
        return _default_n_jobs()
    n_jobs = _to_int(raw, _default_n_jobs())
    if n_jobs == 0:
        return _default_n_jobs()
    if n_jobs < -1:
        return -1
    return n_jobs


def _resolve_match_workers(params: dict[str, Any], n_jobs: int) -> int:
    cpu_count = max(1, (os.cpu_count() or 1))
    default_workers = cpu_count if n_jobs == -1 else max(1, n_jobs)
    raw = params.get("match_workers")
    if raw is None or str(raw).strip() == "":
        return default_workers
    workers = _to_int(raw, default_workers)
    if workers <= 0:
        return default_workers
    return min(max(1, workers), cpu_count)


def _resolve_match_backend(params: dict[str, Any]) -> str:
    raw = str(params.get("match_backend") or "").strip().lower()
    if raw in {"thread", "process"}:
        return raw
    # Keep local behavior aligned with RESIS main flow default.
    return "process"


def _to_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return bool(default)


def _resolve_match_engine(params: dict[str, Any]) -> str:
    raw = str(params.get("match_engine") or os.environ.get(MATCH_ENGINE_ENV, "")).strip().lower()
    if raw in {"v8", "cpp"}:
        return raw
    return "cpp"


def _normalize_source_token(value: Any) -> str:
    token = str(value or "").strip().upper()
    aliases = {
        "GOOGLE": "GG",
        "MICROSOFT": "MS",
    }
    return aliases.get(token, token)


def _parse_source_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        values = [str(v) for v in raw]
    else:
        text = str(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                values = [str(v) for v in parsed]
            else:
                values = [text]
        except Exception:
            text = text.replace(">", ",").replace("|", ",").replace(";", ",")
            values = [item.strip() for item in text.split(",")]
    ordered: list[str] = []
    seen: set[str] = set()
    for value in values:
        token = _normalize_source_token(value)
        if not token or token in seen:
            continue
        ordered.append(token)
        seen.add(token)
    return ordered


def _parse_named_source_paths(raw: Any) -> list[tuple[str, str]]:
    if raw is None:
        return []
    if isinstance(raw, list):
        values = raw
    else:
        text = str(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            values = parsed if isinstance(parsed, list) else [text]
        except Exception:
            values = [item for item in text.replace(";", "\n").splitlines() if item.strip()]

    entries: list[tuple[str, str]] = []
    for item in values:
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("source") or "ATTR").strip()
            path = str(item.get("path") or item.get("file") or "").strip()
        else:
            token = str(item).strip()
            if not token:
                continue
            if "=" in token:
                left, right = token.split("=", 1)
                name, path = left.strip(), right.strip()
            elif "," in token:
                left, right = token.split(",", 1)
                name, path = left.strip(), right.strip()
            else:
                path = token
                name = Path(token).stem or "ATTR"
        if not path:
            continue
        entries.append((_normalize_source_token(name or "ATTR"), path))
    deduped: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for name, path in entries:
        key = (name, str(Path(path)))
        if key in seen:
            continue
        deduped.append((name, path))
        seen.add(key)
    return deduped


def _declared_sources_from_params(params: dict[str, Any]) -> list[str]:
    declared: list[str] = []
    seen: set[str] = set()
    for source in _parse_source_list(params.get("source_priority_order")):
        if source and source not in seen:
            declared.append(source)
            seen.add(source)
    for source, _ in _parse_geometry_source_paths(params):
        token = _normalize_source_token(source)
        if token and token not in seen:
            declared.append(token)
            seen.add(token)
    for name, _ in _parse_named_source_paths(params.get("attribute_sources")):
        source = _normalize_source_token(name)
        if source and source not in seen:
            declared.append(source)
            seen.add(source)
    return declared


def _parse_geometry_source_paths(params: dict[str, Any]) -> list[tuple[str, str]]:
    explicit = _parse_named_source_paths(params.get("geometry_sources"))
    if explicit:
        entries: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name, path in explicit:
            source = _normalize_source_token(name)
            if not source or source in seen:
                continue
            entries.append((source, path))
            seen.add(source)
        for source, key in (("MS", "ms_building"), ("GG", "google_building"), ("OSM", "osm_building")):
            path = str(params.get(key) or "").strip()
            if path and source not in seen:
                entries.append((source, path))
                seen.add(source)
        return entries

    entries = []
    for source, key in (("MS", "ms_building"), ("GG", "google_building"), ("OSM", "osm_building")):
        path = str(params.get(key) or "").strip()
        if path:
            entries.append((source, path))
    return entries


def _lineage_column_name(source: str) -> str:
    token = _normalize_source_token(source)
    if token == "MS":
        return "ms_ids_lineage"
    if token == "GG":
        return "gg_ids_lineage"
    if token == "OSM":
        return "osm_ids_lineage"
    return f"{_source_name_to_file_stem(token, fallback='src')}_ids_lineage"


def _matching_source_order(source_names: list[str]) -> list[str]:
    ordered: list[str] = []
    present = [_normalize_source_token(name) for name in source_names if str(name or "").strip()]
    for source in ("MS", "GG", "OSM"):
        if source in present and source not in ordered:
            ordered.append(source)
    for source in present:
        if source and source not in ordered:
            ordered.append(source)
    return ordered


def _id_candidates_for_source(source: str) -> tuple[str, ...]:
    token = _normalize_source_token(source)
    if token == "MS":
        return ("FID_1", "m_id", "ms_id", "id", "FID", "source_id")
    if token == "GG":
        return ("full_plus_", "g_id", "gg_id", "id", "FID", "source_id")
    if token == "OSM":
        return ("osm_id", "id", "FID", "source_id")
    stem = _source_name_to_file_stem(token, fallback="src")
    return (f"{stem}_id", "id", "FID", "source_id")


def _load_attribute_source_frames(params: dict[str, Any], target_crs: str) -> list[tuple[str, gpd.GeoDataFrame]]:
    entries = _parse_named_source_paths(params.get("attribute_sources"))
    legacy_obm = str(params.get("obm_building") or "").strip()
    if legacy_obm:
        entries.append(("OBM", legacy_obm))
    frames: list[tuple[str, gpd.GeoDataFrame]] = []
    for source_name, source_path in entries:
        path = str(source_path).strip()
        if not path:
            continue
        if not os.path.exists(path):
            raise RuntimeError(f"属性源不存在: {source_name} -> {path}")
        gdf = _read_vector(path, target_crs)
        if gdf is None or gdf.empty:
            continue
        frames.append((source_name, gdf))
    return frames


def _combine_attribute_frames(frames: list[tuple[str, gpd.GeoDataFrame]], target_crs: str) -> gpd.GeoDataFrame | None:
    if not frames:
        return None
    merged: list[gpd.GeoDataFrame] = []
    for source_name, gdf in frames:
        frame = gdf.copy()
        if target_crs and frame.crs is not None and str(frame.crs) != str(target_crs):
            frame = frame.to_crs(target_crs)
        if "source_id" not in frame.columns:
            frame["source_id"] = source_name
        else:
            source_series = frame["source_id"].astype(str).str.strip()
            frame.loc[source_series == "", "source_id"] = source_name
        frame["attr_source_name"] = source_name
        merged.append(frame)
    if not merged:
        return None
    out = gpd.GeoDataFrame(pd.concat(merged, ignore_index=True), geometry=merged[0].geometry.name, crs=merged[0].crs)
    return out


def _source_name_to_file_stem(source_name: str, fallback: str = "attr") -> str:
    raw = _normalize_source_token(source_name) or fallback
    safe = "".join(ch.lower() if ch.isalnum() else "_" for ch in raw).strip("_")
    return safe or fallback


def _write_chunk_attribute_sources(
    chunk_dir: Path,
    attribute_frames: list[tuple[str, gpd.GeoDataFrame]],
    chunk_metric_geom,
) -> str:
    lines: list[str] = []
    used_stems: dict[str, int] = {}
    for source_name, source_gdf in attribute_frames:
        part = _clip_chunk(source_gdf, chunk_metric_geom)
        if part is None or part.empty:
            continue
        stem = _source_name_to_file_stem(source_name, fallback="attr")
        used_stems[stem] = used_stems.get(stem, 0) + 1
        suffix = f"_{used_stems[stem]}" if used_stems[stem] > 1 else ""
        attr_path = chunk_dir / f"attr_{stem}{suffix}.gpkg"
        part.to_file(attr_path)
        lines.append(f"{source_name}={attr_path}")
    return "\n".join(lines)


def _extract_row_sources(row: pd.Series) -> list[str]:
    candidates: list[str] = []
    for key in ("support_sources", "source_name", "source_layer", "source_priority_order"):
        if key not in row.index:
            continue
        candidates.extend(_parse_source_list(row.get(key)))
    for key in row.index:
        key_text = str(key or "")
        if not key_text.endswith("_ids_lineage"):
            continue
        if not str(row.get(key) or "").strip():
            continue
        source = key_text[: -len("_ids_lineage")]
        if source:
            candidates.append(source.upper())
    ordered: list[str] = []
    seen: set[str] = set()
    for source in candidates:
        token = _normalize_source_token(source)
        if not token or token in seen:
            continue
        ordered.append(token)
        seen.add(token)
    return ordered


def _geometry_complexity_score(geom: Any) -> float:
    if geom is None or getattr(geom, "is_empty", True):
        return 0.0
    try:
        if hasattr(geom, "exterior") and geom.exterior is not None:
            count = len(getattr(geom.exterior, "coords", []))
        elif hasattr(geom, "geoms"):
            count = int(sum(len(getattr(part.exterior, "coords", [])) for part in geom.geoms if hasattr(part, "exterior")))
        else:
            count = 0
        if count <= 0:
            return 0.0
        return float(min(1.0, np.log1p(float(count)) / 6.0))
    except Exception:
        return 0.0


def _is_one_to_one_rel(value: Any) -> bool:
    token = str(value or "").strip().lower().replace(" ", "")
    return token in {"1:1", "1to1", "1:1(r)", "1_1", "11"}


def _source_base_priority(source: str) -> float:
    if source == "OSM":
        return 1.0
    if source == "GG":
        return 0.9
    if source == "MS":
        return 0.8
    return 0.7


def _source_score_for_one_to_one(source: str, fused: gpd.GeoDataFrame) -> float:
    support_mask = pd.Series(False, index=fused.index, dtype="bool")
    for col in ("support_sources", "source_name", "source_layer"):
        if col in fused.columns:
            support_mask = support_mask | fused[col].astype(str).str.upper().str.contains(source, regex=False)
    if not bool(support_mask.any()):
        support_mask = pd.Series(True, index=fused.index, dtype="bool")
    rows = fused[support_mask]
    if rows.empty:
        return _source_base_priority(source)
    relation = None
    for col in ("match_rel", "rel_type", "relation_type", "round2_relation"):
        if col in rows.columns:
            relation = rows[col]
            break
    if relation is None:
        one_to_one_ratio = 1.0
    else:
        one_to_one_ratio = float(relation.map(_is_one_to_one_rel).mean())
    complexity = float(rows.geometry.map(_geometry_complexity_score).mean()) if "geometry" in rows else 0.0
    conflict_penalty = max(0.0, 1.0 - one_to_one_ratio)
    base = _source_base_priority(source)
    return 0.50 * base + 0.30 * complexity + 0.20 * (1.0 - conflict_penalty)


def _resolve_source_priority_order(fused: gpd.GeoDataFrame, params: dict[str, Any]) -> list[str]:
    override = _parse_source_list(params.get("source_priority_order"))
    present: list[str] = []
    seen: set[str] = set()
    for _, row in fused.iterrows():
        for source in _extract_row_sources(row):
            if source not in seen:
                present.append(source)
                seen.add(source)
    for source in _declared_sources_from_params(params):
        if source not in seen:
            present.append(source)
            seen.add(source)
    if not present:
        present = list(ANCHOR_SOURCES)
    anchor_present = [src for src in ANCHOR_SOURCES if src in present]
    extras = [src for src in present if src not in ANCHOR_SOURCES]

    def score_sort(values: list[str]) -> list[str]:
        return sorted(values, key=lambda src: _source_score_for_one_to_one(src, fused), reverse=True)

    if override:
        ordered = [src for src in override if src in present]
        remaining = [src for src in present if src not in ordered]
        return ordered + score_sort(remaining)

    if anchor_present and not extras:
        return anchor_present
    if anchor_present:
        return anchor_present + score_sort(extras)
    return score_sort(present)


def _winner_for_one_to_one(row: pd.Series, priority_order: list[str]) -> str:
    rank = {src: idx for idx, src in enumerate(priority_order)}
    sources = _extract_row_sources(row)
    if not sources:
        return priority_order[0] if priority_order else ""
    best = sorted(sources, key=lambda src: rank.get(src, 10_000))
    return best[0]


def _build_match_round_trace(row: pd.Series) -> str:
    trace: list[dict[str, Any]] = []
    for key in row.index:
        field = str(key or "")
        matched = re.fullmatch(r"round(\d+)_relation", field)
        if not matched:
            continue
        value = str(row.get(key) or "").strip()
        if value:
            trace.append({"round": int(matched.group(1)), "field": field, "relation": value})

    if not trace:
        for key, idx in (("round1_relation", 1), ("round2_relation", 2), ("relation_type", 2), ("rel_type", 2)):
            if key in row.index:
                value = str(row.get(key) or "").strip()
                if value:
                    trace.append({"round": idx, "field": key, "relation": value})
    if not trace:
        return "[]"
    trace.sort(key=lambda item: int(item.get("round", 0)))
    return json.dumps(trace, ensure_ascii=False)


def _first_existing_field(gdf: gpd.GeoDataFrame, candidates: tuple[str, ...]) -> str:
    for field in candidates:
        if field in gdf.columns:
            return field
    return ""


def _normalize_for_shapefile(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    out = gdf.copy()
    geom_col = out.geometry.name
    extra_geom_cols = [col for col in out.columns if col != geom_col and str(out[col].dtype) == "geometry"]
    if extra_geom_cols:
        out = out.drop(columns=extra_geom_cols)
    for col in out.columns:
        if col == geom_col:
            continue
        series = out[col]
        if str(series.dtype) != "object":
            continue
        has_complex = False
        for value in series:
            if value is None:
                continue
            if isinstance(value, (list, tuple, dict, set)):
                has_complex = True
                break
        if has_complex:
            out[col] = series.map(lambda value: "" if value is None else str(value))
    return gpd.GeoDataFrame(out, geometry=geom_col, crs=out.crs)


def _resolve_cpp_repo(params: dict[str, Any]) -> Path:
    candidates: list[Path] = []
    param_repo = str(params.get("cpp_repo") or "").strip()
    env_repo = str(os.environ.get(CPP_REPO_ENV, "")).strip()
    if param_repo:
        candidates.append(Path(param_repo))
    if env_repo:
        candidates.append(Path(env_repo))
    candidates.extend(
        [
            _APP_ROOT / "external_repos" / "TreeConstrPolyMatching_opt_idexport_transfer",
            _APP_ROOT / "external_repos" / "TreeConstrPolyMatching_opt_idexport",
            _APP_ROOT.parent / "TreeConstrPolyMatching_opt_idexport_transfer",
            _APP_ROOT.parent / "TreeConstrPolyMatching_opt_idexport",
        ]
    )
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    raise RuntimeError(
        f"C++ matcher repository not found. Set `cpp_repo` or env `{CPP_REPO_ENV}` "
        "to TreeConstrPolyMatching_opt_idexport_transfer (or TreeConstrPolyMatching_opt_idexport)."
    )


def _resolve_cpp_exe(repo_root: Path, params: dict[str, Any]) -> Path:
    param_exe = str(params.get("cpp_exe") or "").strip()
    env_exe = str(os.environ.get(CPP_EXE_ENV, "")).strip()
    candidates: list[Path] = []
    if param_exe:
        candidates.append(Path(param_exe))
    if env_exe:
        candidates.append(Path(env_exe))
    candidates.extend(
        [
            repo_root / "build_linux" / "TCPolygonMatching",
            repo_root / "build_idexport" / "Release" / "TCPolygonMatching.exe",
            repo_root / "build_vs2019" / "Release" / "TCPolygonMatching.exe",
            repo_root / "build" / "TCPolygonMatching",
            repo_root / "TCPolygonMatching",
        ]
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    matches = list(repo_root.rglob("TCPolygonMatching")) + list(repo_root.rglob("TCPolygonMatching.exe"))
    if matches:
        return matches[0]
    raise RuntimeError(
        f"`TCPolygonMatching` not found. Compile C++ first, or set `cpp_exe`/env `{CPP_EXE_ENV}`."
    )


def _build_cpp_subprocess_env(build_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    path_entries: list[str] = []
    shapelib_dll = build_dir / "lib" / "shapelib" / "dll" / "Release"
    if shapelib_dll.exists():
        path_entries.append(str(shapelib_dll))

    gurobi_home = env.get("GUROBI_HOME") or env.get("GUROBI_DIR")
    if gurobi_home:
        gurobi_bin = Path(gurobi_home) / "bin"
        if gurobi_bin.exists():
            path_entries.append(str(gurobi_bin))
    default_gurobi_bin = Path(r"C:\gurobi1301\win64\bin")
    if default_gurobi_bin.exists():
        path_entries.append(str(default_gurobi_bin))

    if path_entries:
        existing = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(path_entries + ([existing] if existing else []))
    # Linux runtime needs libgurobi*.so in LD_LIBRARY_PATH.
    gurobi_lib_entries: list[str] = []
    if gurobi_home:
        gurobi_lib = Path(gurobi_home) / "lib"
        if gurobi_lib.exists():
            gurobi_lib_entries.append(str(gurobi_lib))
    if gurobi_lib_entries:
        existing_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(gurobi_lib_entries + ([existing_ld] if existing_ld else []))
    return env


def _run_external_command(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str] | None,
    stage_name: str,
) -> None:
    completed = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode == 0:
        return
    tail_lines = []
    if completed.stdout:
        tail_lines.extend(completed.stdout.strip().splitlines()[-20:])
    if completed.stderr:
        tail_lines.extend(completed.stderr.strip().splitlines()[-20:])
    tail = "\n".join(tail_lines).strip()
    if tail:
        raise RuntimeError(f"{stage_name} 澶辫触銆俓n{tail}")
    raise RuntimeError(f"{stage_name} 澶辫触锛岃繑鍥炵爜: {completed.returncode}")


def _read_vector(path: str, target_crs: str) -> gpd.GeoDataFrame:
    gdf = gpd.read_file(path)
    if target_crs and str(gdf.crs) != str(target_crs):
        gdf = gdf.to_crs(target_crs)
    return gdf


def _read_optional_vector(path: str | None, target_crs: str) -> gpd.GeoDataFrame:
    if not path:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    text = str(path).strip()
    if not text or not os.path.exists(text):
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    return _read_vector(text, target_crs)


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


def _apply_presence(gdf: gpd.GeoDataFrame, prob_raster: str | None, n_jobs: int) -> gpd.GeoDataFrame:
    if prob_raster and os.path.exists(prob_raster):
        return validate_existence_parallel(
            gdf,
            prob_raster,
            CORE_CONFIG.PROB_THRESHOLD,
            CORE_CONFIG.SEARCH_DIST_M,
            n_jobs=n_jobs,
            confirmed_score_threshold=CORE_CONFIG.PRESENCE_CONFIRMED_SCORE,
            confirmed_p90_threshold=CORE_CONFIG.PRESENCE_CONFIRMED_P90,
            confirmed_support_threshold=CORE_CONFIG.PRESENCE_CONFIRMED_SUPPORT,
            uncertain_score_threshold=CORE_CONFIG.PRESENCE_UNCERTAIN_SCORE,
            uncertain_max_threshold=CORE_CONFIG.PRESENCE_UNCERTAIN_MAX,
            uncertain_support_threshold=CORE_CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
        )
    return _mark_all_present(gdf)


def _mark_toll_candidates(buildings: gpd.GeoDataFrame, roads: gpd.GeoDataFrame | None) -> gpd.GeoDataFrame:
    out = buildings.copy()
    out["is_toll"] = "No"
    if out.empty or roads is None or roads.empty:
        return out
    tree = STRtree(roads.geometry.values)
    try:
        b_idx, _ = tree.query(out.geometry.values, predicate="intersects")
        if len(b_idx) > 0:
            hit_counts = np.bincount(b_idx, minlength=len(out))
            out.loc[hit_counts >= 2, "is_toll"] = "Yes"
    except Exception:
        for idx, row in out.iterrows():
            if len(tree.query(row.geometry, predicate="intersects")) >= 2:
                out.at[idx, "is_toll"] = "Yes"
    return out


def _build_chunk_boxes(bounds_4326: tuple[float, float, float, float], step_deg: float = LOCAL_CHUNK_DEG):
    minx, miny, maxx, maxy = bounds_4326
    boxes = []
    x = float(minx)
    while x < float(maxx):
        y = float(miny)
        next_x = min(float(maxx), x + float(step_deg))
        while y < float(maxy):
            next_y = min(float(maxy), y + float(step_deg))
            boxes.append(box(x, y, next_x, next_y))
            y = next_y
        x = next_x
    return boxes


def _should_local_chunk(bounds_4326: tuple[float, float, float, float]) -> bool:
    minx, miny, maxx, maxy = bounds_4326
    return (maxx - minx) > LOCAL_CHUNK_DEG or (maxy - miny) > LOCAL_CHUNK_DEG


def _clip_chunk(gdf: gpd.GeoDataFrame, chunk_metric_geom, buffer_m: float = LOCAL_CHUNK_BUFFER_M) -> gpd.GeoDataFrame:
    if gdf is None or gdf.empty:
        return gdf.iloc[0:0].copy()
    clip_geom = chunk_metric_geom.buffer(float(buffer_m))
    mask = gdf.geometry.intersects(clip_geom)
    return gdf.loc[mask].copy()


def _merge_vectors(paths: list[str], output_path: str) -> None:
    frames = []
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        try:
            frames.append(gpd.read_file(path))
        except Exception:
            continue
    if not frames:
        raise RuntimeError("No chunk outputs to merge.")
    merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=frames[0].crs)
    if not merged.empty:
        merged["_geom_wkb"] = merged.geometry.apply(lambda geom: geom.wkb_hex if geom is not None else "")
        dedupe_cols = [col for col in ["_geom_wkb", "ms_ids_lineage", "gg_ids_lineage", "osm_ids_lineage"] if col in merged.columns]
        if dedupe_cols:
            merged = merged.drop_duplicates(subset=dedupe_cols)
        merged = merged.drop(columns=["_geom_wkb"], errors="ignore")
    merged.to_file(output_path)


def _merge_metric_csv(paths: list[str], output_csv: str) -> None:
    rows = []
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        try:
            df = pd.read_csv(path)
        except Exception:
            continue
        if df.empty:
            continue
        rows.append(df.iloc[0].to_dict())
    if not rows:
        return
    merged: dict[str, Any] = {}
    numeric_values: dict[str, list[float]] = {}
    for item in rows:
        for key, value in item.items():
            if isinstance(value, (int, float, np.integer, np.floating)):
                numeric_values.setdefault(str(key), []).append(float(value))
            elif key not in merged:
                merged[key] = value
    for key, values in numeric_values.items():
        lower = key.lower()
        if any(token in lower for token in ["count", "pairs", "deleted", "total"]):
            merged[key] = float(sum(values))
        else:
            merged[key] = float(sum(values) / max(len(values), 1))
    pd.DataFrame([merged]).to_csv(output_csv, index=False, encoding="utf-8-sig")


def _derive_road_output_paths(params: dict[str, Any], base_key: str) -> tuple[str, str]:
    base = Path(str(params[base_key]))
    shifted = str(params.get("road_shifted_output") or base.with_name(f"{base.stem}_roads_shifted.gpkg"))
    cleaned = str(params.get("road_clean_output") or base.with_name(f"{base.stem}_roads_clean.gpkg"))
    return shifted, cleaned


def _derive_sidecar_output_path(base_path: str, suffix: str) -> str:
    base = Path(str(base_path))
    return str(base.with_name(f"{base.stem}_{suffix}.gpkg"))


def _write_vector_if_nonempty(gdf: gpd.GeoDataFrame | None, output_path: str) -> str | None:
    if gdf is None or gdf.empty:
        return None
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    export_gdf = gdf.copy()
    geom_col = export_gdf.geometry.name
    extra_geom_cols = [col for col in export_gdf.columns if col != geom_col and str(export_gdf[col].dtype) == "geometry"]
    if extra_geom_cols:
        export_gdf = export_gdf.drop(columns=extra_geom_cols)
    export_gdf = gpd.GeoDataFrame(export_gdf, geometry=geom_col, crs=export_gdf.crs)
    export_gdf.to_file(out)
    return str(out)


def _write_vector_normalized(gdf: gpd.GeoDataFrame, output_path: str, normalizer) -> str:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    export_gdf = normalizer(gdf.copy())
    geom_col = export_gdf.geometry.name
    extra_geom_cols = [col for col in export_gdf.columns if col != geom_col and str(export_gdf[col].dtype) == "geometry"]
    if extra_geom_cols:
        export_gdf = export_gdf.drop(columns=extra_geom_cols)
    export_gdf = gpd.GeoDataFrame(export_gdf, geometry=geom_col, crs=export_gdf.crs)
    export_gdf.to_file(out)
    return str(out)


def _prepare_cpp_input_dataset(
    repo_root: Path,
    dataset_name: str,
    gdf1: gpd.GeoDataFrame,
    gdf2: gpd.GeoDataFrame,
) -> tuple[Path, Path]:
    input_dir = repo_root / "input" / dataset_name
    if input_dir.exists():
        shutil.rmtree(input_dir, ignore_errors=True)
    input_dir.mkdir(parents=True, exist_ok=True)
    (input_dir / "tmp").mkdir(parents=True, exist_ok=True)
    shp1 = input_dir / f"{dataset_name}_1.shp"
    shp2 = input_dir / f"{dataset_name}_2.shp"
    _normalize_for_shapefile(gdf1).to_file(shp1, encoding="utf-8")
    _normalize_for_shapefile(gdf2).to_file(shp2, encoding="utf-8")
    return shp1, shp2


def _locate_match_groups_csv(repo_root: Path, dataset_name: str, stage_suffix: str) -> Path:
    preferred = repo_root / "export" / dataset_name / f"lambda30_{stage_suffix}" / f"{dataset_name}_data_NtoM_groups.csv"
    if preferred.exists():
        return preferred
    pattern = f"{dataset_name}_data_NtoM_groups.csv"
    candidates = list((repo_root / "export" / dataset_name).rglob(pattern))
    if not candidates:
        raise RuntimeError(f"C++ 匹配完成后未找到分组结果: {pattern}")
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _run_cpp_match_stage(
    exe_path: Path,
    build_dir: Path,
    env: dict[str, str],
    dataset_name: str,
    threads: int,
    stage_suffix: str,
    id_field_1: str,
    id_field_2: str,
) -> Path:
    cmd = [
        str(exe_path),
        "-d",
        dataset_name,
        "-l",
        "0.3",
        "-s",
        "-t",
        str(max(1, int(threads))),
        "--stage-1to1",
        "--stage-fan-aware",
        "--stage-iou",
        "0.3",
        "--stage-suffix",
        stage_suffix,
    ]
    if id_field_1:
        cmd.extend(["--id1", id_field_1])
    if id_field_2:
        cmd.extend(["--id2", id_field_2])
    _run_external_command(cmd, cwd=build_dir, env=env, stage_name=f"C++ 匹配阶段[{dataset_name}]")
    return _locate_match_groups_csv(build_dir.parent, dataset_name, stage_suffix)


def _run_cascade_fusion_stage(
    python_exe: str,
    cascade_script: Path,
    groups_csv: Path,
    buildings1: Path,
    buildings2: Path,
    out_dir: Path,
    source1_name: str,
    source2_name: str,
    source1_id_field: str,
    source2_id_field: str,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        python_exe,
        str(cascade_script),
        "--groups",
        str(groups_csv),
        "--buildings1",
        str(buildings1),
        "--buildings2",
        str(buildings2),
        "--out-dir",
        str(out_dir),
        "--source1-name",
        source1_name,
        "--source2-name",
        source2_name,
        "--suppress-unmatched-overlap",
    ]
    if source1_id_field:
        cmd.extend(["--source1-id-field", source1_id_field])
    if source2_id_field:
        cmd.extend(["--source2-id-field", source2_id_field])
    _run_external_command(cmd, cwd=out_dir, env=None, stage_name=f"级联属性融合阶段[{source1_name}+{source2_name}]")
    gpkg_path = out_dir / "cascade_fusion_prototype.gpkg"
    if not gpkg_path.exists():
        raise RuntimeError(f"级联融合输出缺失: {gpkg_path}")
    return gpkg_path


def _run_matching_cpp_pipeline(
    params: dict[str, Any],
    progress_callback: ProgressCallback,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    n_jobs = _resolve_n_jobs(params)
    threads = _resolve_match_workers(params, n_jobs)

    _update(progress_callback, 3, "读取本地输入数据...")
    gg = _read_optional_vector(str(params.get("google_building") or "").strip(), target_crs)
    ms = _read_optional_vector(str(params.get("ms_building") or "").strip(), target_crs)
    osm = _read_optional_vector(str(params.get("osm_building") or "").strip(), target_crs)
    roads = _read_vector(params["road"], target_crs)

    _update(progress_callback, 8, "执行输入预处理...")
    gg = preprocess_buildings_before_validation(gg, "GG", min_area=CORE_CONFIG.AI_MIN_BUILDING_AREA)
    ms = preprocess_buildings_before_validation(ms, "MS", min_area=CORE_CONFIG.AI_MIN_BUILDING_AREA)
    osm = preprocess_buildings_before_validation(osm, "OSM", max_area=CORE_CONFIG.OSM_MAX_BUILDING_AREA)

    repo_root = _resolve_cpp_repo(params)
    exe_path = _resolve_cpp_exe(repo_root, params)
    build_dir = exe_path.parent.parent
    env = _build_cpp_subprocess_env(build_dir)
    cascade_script = repo_root / "scripts" / "cascade_fusion_prototype.py"
    if not cascade_script.exists():
        raise RuntimeError(f"未找到级联融合脚本 {cascade_script}")

    ms_id = _first_existing_field(ms, ("FID_1", "m_id", "id", "FID"))
    gg_id = _first_existing_field(gg, ("full_plus_", "g_id", "id", "FID"))
    osm_id = _first_existing_field(osm, ("osm_id", "id", "FID"))

    token = uuid.uuid4().hex[:8]
    stage1_dataset = f"drs4br_ms_gg_{token}"
    stage2_dataset = f"drs4br_osm_ggms_{token}"
    stage1_suffix = "drs4br_stage1"
    stage2_suffix = "drs4br_stage2"

    with tempfile.TemporaryDirectory(prefix="drs4br_cpp_flow_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        _update(progress_callback, 20, "准备 C++ 阶段1输入 (MS+GG)...")
        ms_shp, gg_shp = _prepare_cpp_input_dataset(repo_root, stage1_dataset, ms, gg)

        _update(progress_callback, 32, "执行 C++ 阶段1匹配...")
        groups_stage1 = _run_cpp_match_stage(
            exe_path=exe_path,
            build_dir=build_dir,
            env=env,
            dataset_name=stage1_dataset,
            threads=threads,
            stage_suffix=stage1_suffix,
            id_field_1=ms_id,
            id_field_2=gg_id,
        )

        _update(progress_callback, 44, "执行阶段1属性融合 (MS+GG -> GGMS)...")
        stage1_out_dir = tmp_root / "stage1_fusion"
        stage1_gpkg = _run_cascade_fusion_stage(
            python_exe=sys.executable,
            cascade_script=cascade_script,
            groups_csv=groups_stage1,
            buildings1=ms_shp,
            buildings2=gg_shp,
            out_dir=stage1_out_dir,
            source1_name="MS",
            source2_name="GG",
            source1_id_field=ms_id,
            source2_id_field=gg_id,
        )
        ggms = gpd.read_file(stage1_gpkg, layer="final_fused_buildings")
        if ggms.crs is not None and str(ggms.crs) != str(target_crs):
            ggms = ggms.to_crs(target_crs)
        if "fusion_id" not in ggms.columns:
            ggms["fusion_id"] = [f"ggms_{i}" for i in range(len(ggms))]
        ggms["fusion_id"] = ggms["fusion_id"].astype(str)

        keep_cols = [
            "fusion_id",
            "relation_type",
            "match_weight",
            "geometry_from",
            "geometry_policy",
            "attribute_from",
            "source_priority_order",
            "name_fused",
            "class_fused",
            "height_fused",
            "levels_fused",
            "confidence_mean",
            "support_sources",
            "source_name",
            "source_id",
            "geometry",
        ]
        keep_cols = [col for col in keep_cols if col in ggms.columns]
        ggms = ggms[keep_cols].copy()

        _update(progress_callback, 54, "准备 C++ 阶段2输入 (OSM+GGMS)...")
        osm_shp, ggms_shp = _prepare_cpp_input_dataset(repo_root, stage2_dataset, osm, ggms)

        _update(progress_callback, 66, "执行 C++ 阶段2匹配...")
        groups_stage2 = _run_cpp_match_stage(
            exe_path=exe_path,
            build_dir=build_dir,
            env=env,
            dataset_name=stage2_dataset,
            threads=threads,
            stage_suffix=stage2_suffix,
            id_field_1=osm_id,
            id_field_2="fusion_id",
        )

        _update(progress_callback, 78, "执行阶段2属性融合 (OSM+GGMS -> FINAL)...")
        stage2_out_dir = tmp_root / "stage2_fusion"
        stage2_gpkg = _run_cascade_fusion_stage(
            python_exe=sys.executable,
            cascade_script=cascade_script,
            groups_csv=groups_stage2,
            buildings1=osm_shp,
            buildings2=ggms_shp,
            out_dir=stage2_out_dir,
            source1_name="OSM",
            source2_name="GGMS",
            source1_id_field=osm_id,
            source2_id_field="fusion_id",
        )
        fused_final = gpd.read_file(stage2_gpkg, layer="final_fused_buildings")

    if fused_final.crs is not None and str(fused_final.crs) != str(target_crs):
        fused_final = fused_final.to_crs(target_crs)
    fused_final = _mark_toll_candidates(fused_final, roads)
    empty_missing = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=fused_final.crs or target_crs)
    return fused_final, roads, empty_missing


def _run_matching_same_pipeline(
    params: dict[str, Any],
    progress_callback: ProgressCallback,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    n_jobs = _resolve_n_jobs(params)
    workers = _resolve_match_workers(params, n_jobs)

    _update(progress_callback, 3, "读取本地输入数据...")
    gg = _read_vector(params["google_building"], target_crs)
    ms = _read_vector(params["ms_building"], target_crs)
    osm = _read_vector(params["osm_building"], target_crs)
    roads = _read_vector(params["road"], target_crs)
    obm = None
    if params.get("obm_building"):
        obm_path = str(params.get("obm_building"))
        if obm_path and os.path.exists(obm_path):
            obm = _read_vector(obm_path, target_crs)

    _update(progress_callback, 10, "执行预处理与属性标准化...")
    gg = preprocess_buildings_before_validation(gg, "GG", min_area=CORE_CONFIG.AI_MIN_BUILDING_AREA)
    ms = preprocess_buildings_before_validation(ms, "MS", min_area=CORE_CONFIG.AI_MIN_BUILDING_AREA)
    osm = preprocess_buildings_before_validation(osm, "OSM", max_area=CORE_CONFIG.OSM_MAX_BUILDING_AREA)
    gg = attach_source_raw_attributes(gg, "GG")
    ms = attach_source_raw_attributes(ms, "MS")
    osm = attach_source_raw_attributes(osm, "OSM")
    if obm is not None and not obm.empty:
        gg = attach_obm_attributes(gg, obm, "GG", target_crs=target_crs)
        ms = attach_obm_attributes(ms, obm, "MS", target_crs=target_crs)
        osm = attach_obm_attributes(osm, obm, "OSM", target_crs=target_crs)

    _update(progress_callback, 28, "执行存在性检查...")
    prob_raster = str(params.get("r_prob") or "").strip() or None
    gg = _apply_presence(gg, prob_raster, n_jobs)
    ms = _apply_presence(ms, prob_raster, n_jobs)
    osm = _apply_presence(osm, prob_raster, n_jobs)

    gg_active = gg[gg["eligible_for_fusion"]].copy()
    ms_active = ms[ms["eligible_for_fusion"]].copy()
    osm_active = osm[osm["eligible_for_fusion"]].copy()
    gg_active["gg_ids_lineage"] = gg_active.index.map(str)
    ms_active["ms_ids_lineage"] = ms_active.index.map(str)
    osm_active["osm_ids_lineage"] = osm_active.index.map(str)

    def execute_with_fallback(base_gdf, target_gdf, cfg: MatchConfig, base_name: str, target_name: str):
        try:
            return execute_v8_fusion(base_gdf, target_gdf, roads, cfg, base_name=base_name, target_name=target_name)
        except Exception as exc:
            msg = str(exc)
            should_retry_thread = (
                "BrokenProcessPool" in type(exc).__name__
                or "spawn" in msg
                or "<stdin>" in msg
                or "process pool" in msg.lower()
            )
            if not should_retry_thread:
                raise
            cfg.parallel_backend = "thread"
            return execute_v8_fusion(base_gdf, target_gdf, roads, cfg, base_name=base_name, target_name=target_name)

    _update(progress_callback, 45, "开始第1轮匹配融合 (MS + GG)...")
    match_cfg = MatchConfig()
    match_cfg.workers = workers
    match_cfg.parallel_backend = _resolve_match_backend(params)
    fused_r1 = execute_with_fallback(ms_active, gg_active, match_cfg, base_name="MS", target_name="GG")
    if not fused_r1.empty:
        if "rel_type" in fused_r1.columns:
            fused_r1["round1_relation"] = fused_r1["rel_type"]
        if "fusion_type" in fused_r1.columns:
            fused_r1["round1_fusion_type"] = fused_r1["fusion_type"]

    _update(progress_callback, 62, "开始第2轮匹配融合 (FUSED_MS_GG + OSM)...")
    fused_final_raw = execute_with_fallback(fused_r1, osm_active, match_cfg, base_name="FUSED_MS_GG", target_name="OSM")
    if "rel_type" in fused_final_raw.columns:
        fused_final_raw["match_rel"] = fused_final_raw["rel_type"]
        fused_final_raw["round2_relation"] = fused_final_raw["rel_type"]
    if "fusion_type" in fused_final_raw.columns:
        fused_final_raw["round2_fusion_type"] = fused_final_raw["fusion_type"]
    fused_final_raw = _mark_toll_candidates(fused_final_raw, roads)
    return fused_final_raw, roads, concat_geodataframes(
        [
            build_missing_excluded_records(gg, "GG"),
            build_missing_excluded_records(ms, "MS"),
            build_missing_excluded_records(osm, "OSM"),
        ],
        target_crs,
    )


def _ensure_fusion_id(gdf: gpd.GeoDataFrame, prefix: str) -> gpd.GeoDataFrame:
    out = gdf.copy()
    if "fusion_id" not in out.columns:
        out["fusion_id"] = [f"{prefix}_{i}" for i in range(len(out))]
        return out
    out["fusion_id"] = out["fusion_id"].astype(str)
    blank_mask = out["fusion_id"].str.strip() == ""
    if blank_mask.any():
        out.loc[blank_mask, "fusion_id"] = [f"{prefix}_{i}" for i in range(int(blank_mask.sum()))]
    return out


def _passthrough_union(left: gpd.GeoDataFrame, right: gpd.GeoDataFrame, target_crs: str) -> gpd.GeoDataFrame:
    frames = []
    if left is not None and not left.empty:
        frames.append(left)
    if right is not None and not right.empty:
        frames.append(right)
    if not frames:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    return gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=frames[0].crs)


def _prepare_matching_context(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    n_jobs = _resolve_n_jobs(params)
    workers = _resolve_match_workers(params, n_jobs)

    _update(progress_callback, 3, "读取本地输入数据...")
    geometry_entries = _parse_geometry_source_paths(params)
    if not geometry_entries:
        raise RuntimeError("未检测到几何输入源，请提供 geometry_sources 或 MS/GG/OSM 输入。")
    source_frames: list[tuple[str, gpd.GeoDataFrame]] = []
    for source_name, source_path in geometry_entries:
        if not str(source_path or "").strip():
            continue
        source_frames.append((source_name, _read_optional_vector(source_path, target_crs)))
    if not source_frames:
        raise RuntimeError("几何输入源为空，无法执行匹配。")

    roads = _read_vector(params["road"], target_crs)
    attribute_frames = _load_attribute_source_frames(params, target_crs)
    attribute_merged = _combine_attribute_frames(attribute_frames, target_crs)

    _update(progress_callback, 10, "执行预处理与属性标准化...")
    prepared_frames: list[tuple[str, gpd.GeoDataFrame]] = []
    for source_name, src_gdf in source_frames:
        if _normalize_source_token(source_name) == "OSM":
            frame = preprocess_buildings_before_validation(src_gdf, source_name, max_area=CORE_CONFIG.OSM_MAX_BUILDING_AREA)
        else:
            frame = preprocess_buildings_before_validation(src_gdf, source_name, min_area=CORE_CONFIG.AI_MIN_BUILDING_AREA)
        frame = attach_source_raw_attributes(frame, source_name)
        if attribute_merged is not None and not attribute_merged.empty:
            frame = attach_obm_attributes(frame, attribute_merged, source_name, target_crs=target_crs)
        prepared_frames.append((source_name, frame))

    _update(progress_callback, 24, "执行存在性筛选...")
    prob_raster = str(params.get("r_prob") or "").strip() or None
    active_sources: dict[str, gpd.GeoDataFrame] = {}
    source_names: list[str] = []
    missing_parts: list[gpd.GeoDataFrame] = []
    for source_name, src_gdf in prepared_frames:
        checked = _apply_presence(src_gdf, prob_raster, n_jobs)
        active = checked[checked["eligible_for_fusion"]].copy()
        active[_lineage_column_name(source_name)] = active.index.map(str)
        token = _normalize_source_token(source_name)
        active_sources[token] = active
        source_names.append(token)
        missing_parts.append(build_missing_excluded_records(checked, source_name))

    matching_order = _matching_source_order(source_names)
    missing_records = concat_geodataframes(missing_parts, target_crs)
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    return {
        "target_crs": target_crs,
        "n_jobs": n_jobs,
        "workers": workers,
        "roads": roads,
        "active_sources": active_sources,
        "matching_order": matching_order,
        "gg_active": active_sources.get("GG", empty),
        "ms_active": active_sources.get("MS", empty),
        "osm_active": active_sources.get("OSM", empty),
        "missing_records": missing_records,
    }


def _run_matching_v8_engine_v2(
    context: dict[str, Any],
    params: dict[str, Any],
    progress_callback: ProgressCallback,
) -> gpd.GeoDataFrame:
    roads = context["roads"]
    active_sources: dict[str, gpd.GeoDataFrame] = context.get("active_sources", {})
    matching_order: list[str] = context.get("matching_order", [])
    target_crs = context["target_crs"]

    def execute_with_fallback(base_gdf, target_gdf, cfg: MatchConfig, base_name: str, target_name: str):
        try:
            return execute_v8_fusion(base_gdf, target_gdf, roads, cfg, base_name=base_name, target_name=target_name)
        except Exception as exc:
            msg = str(exc)
            should_retry_thread = (
                "BrokenProcessPool" in type(exc).__name__
                or "spawn" in msg
                or "<stdin>" in msg
                or "process pool" in msg.lower()
            )
            if not should_retry_thread:
                raise
            cfg.parallel_backend = "thread"
            return execute_v8_fusion(base_gdf, target_gdf, roads, cfg, base_name=base_name, target_name=target_name)

    match_cfg = MatchConfig()
    match_cfg.workers = context["workers"]
    match_cfg.parallel_backend = _resolve_match_backend(params)
    if not matching_order:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    if len(matching_order) == 1:
        single = active_sources.get(matching_order[0])
        return single.copy() if single is not None else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)

    current_source = matching_order[0]
    current = active_sources.get(current_source)
    if current is None:
        current = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    else:
        current = current.copy()

    total_rounds = max(1, len(matching_order) - 1)
    for idx, next_source in enumerate(matching_order[1:], start=1):
        percent = 42 + int(40 * (idx - 1) / total_rounds)
        _update(progress_callback, percent, f"匹配轮次 {idx}/{total_rounds}: {current_source} + {next_source}")
        next_gdf = active_sources.get(next_source)
        if next_gdf is None:
            next_gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
        if current.empty or next_gdf.empty:
            fused = _passthrough_union(current, next_gdf, target_crs)
        else:
            fused = execute_with_fallback(current, next_gdf, match_cfg, base_name=current_source, target_name=next_source)

        if "rel_type" in fused.columns:
            fused[f"round{idx}_relation"] = fused["rel_type"]
            fused["match_rel"] = fused["rel_type"]
        if "fusion_type" in fused.columns:
            fused[f"round{idx}_fusion_type"] = fused["fusion_type"]
            fused["round2_fusion_type"] = fused["fusion_type"]
        current = fused
        current_source = f"FUSED_{next_source}"

    if "rel_type" in current.columns and "round2_relation" not in current.columns:
        current["round2_relation"] = current["rel_type"]
    return current


def _normalize_fused_contract(fused: gpd.GeoDataFrame, target_crs: str, params: dict[str, Any]) -> gpd.GeoDataFrame:
    out = fused.copy()
    if out.crs is not None and str(out.crs) != str(target_crs):
        out = out.to_crs(target_crs)

    relation = None
    for col in ("match_rel", "rel_type", "relation_type", "round2_relation"):
        if col in out.columns:
            relation = out[col].astype(str)
            break
    if relation is None:
        relation = pd.Series(["unknown"] * len(out), index=out.index, dtype="object")

    if "match_rel" not in out.columns:
        out["match_rel"] = relation
    if "rel_type" not in out.columns:
        out["rel_type"] = relation
    if "relation_type" not in out.columns:
        out["relation_type"] = relation
    if "round2_relation" not in out.columns:
        out["round2_relation"] = relation

    if "fusion_type" not in out.columns:
        if "geometry_policy" in out.columns:
            out["fusion_type"] = out["geometry_policy"].astype(str)
        else:
            out["fusion_type"] = "unknown"
    if "round2_fusion_type" not in out.columns:
        out["round2_fusion_type"] = out["fusion_type"].astype(str)

    resolved_order = _resolve_source_priority_order(out, params)
    resolved_order_text = ">".join(resolved_order)

    default_values: dict[str, Any] = {
        "match_weight": 1.0,
        "source_priority_order": resolved_order_text,
        "support_sources": "",
        "source_name": "",
        "source_id": "",
        "ms_ids_lineage": "",
        "gg_ids_lineage": "",
        "osm_ids_lineage": "",
    }
    for col, default_value in default_values.items():
        if col not in out.columns:
            out[col] = default_value
    if "source_priority_order" in out.columns:
        empty_order = out["source_priority_order"].astype(str).str.strip() == ""
        out.loc[empty_order, "source_priority_order"] = resolved_order_text

    out["priority_rule"] = (
        "anchored(OSM>GG>MS)+override"
        if str(params.get("source_priority_order") or "").strip()
        else "anchored(OSM>GG>MS)+score"
    )
    out["winner_source_1to1"] = out.apply(
        lambda row: _winner_for_one_to_one(row, resolved_order) if _is_one_to_one_rel(row.get("relation_type", row.get("rel_type", row.get("match_rel", "")))) else "",
        axis=1,
    )
    out["match_round_trace"] = out.apply(_build_match_round_trace, axis=1)
    return out


def _run_matching_cpp_engine_v2(
    context: dict[str, Any],
    params: dict[str, Any],
    progress_callback: ProgressCallback,
) -> gpd.GeoDataFrame:
    target_crs = context["target_crs"]
    threads = context["workers"]
    active_sources: dict[str, gpd.GeoDataFrame] = context.get("active_sources", {})
    matching_order: list[str] = context.get("matching_order", [])

    repo_root = _resolve_cpp_repo(params)
    exe_path = _resolve_cpp_exe(repo_root, params)
    build_dir = exe_path.parent.parent
    env = _build_cpp_subprocess_env(build_dir)
    cascade_script = repo_root / "scripts" / "cascade_fusion_prototype.py"
    if not cascade_script.exists():
        raise RuntimeError(f"链路融合脚本不存在: {cascade_script}")

    if not matching_order:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
    if len(matching_order) == 1:
        single = active_sources.get(matching_order[0])
        return single.copy() if single is not None else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)

    token = uuid.uuid4().hex[:8]
    with tempfile.TemporaryDirectory(prefix="drs4br_cpp_flow_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        first_name = matching_order[0]
        first_gdf = active_sources.get(first_name)
        current = first_gdf.copy() if first_gdf is not None else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)
        current = _ensure_fusion_id(current, _source_name_to_file_stem(first_name, fallback="src"))
        current_name = first_name
        current_id_field = _first_existing_field(current, _id_candidates_for_source(first_name))

        total_rounds = max(1, len(matching_order) - 1)
        for idx, next_name in enumerate(matching_order[1:], start=1):
            percent = 36 + int(48 * (idx - 1) / total_rounds)
            _update(progress_callback, percent, f"C++ 匹配轮次 {idx}/{total_rounds}: {current_name} + {next_name}")
            next_gdf = active_sources.get(next_name)
            if next_gdf is None:
                next_gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=target_crs)

            if current.empty or next_gdf.empty:
                fused = _passthrough_union(current, next_gdf, target_crs)
            else:
                dataset_name = (
                    f"drs4br_{token}_r{idx}_"
                    f"{_source_name_to_file_stem(current_name, fallback='left')}_"
                    f"{_source_name_to_file_stem(next_name, fallback='right')}"
                )[:64]
                stage_suffix = f"drs4br_stage{idx}"
                left_shp, right_shp = _prepare_cpp_input_dataset(repo_root, dataset_name, current, next_gdf)
                next_id_field = _first_existing_field(next_gdf, _id_candidates_for_source(next_name))
                groups_csv = _run_cpp_match_stage(
                    exe_path=exe_path,
                    build_dir=build_dir,
                    env=env,
                    dataset_name=dataset_name,
                    threads=threads,
                    stage_suffix=stage_suffix,
                    id_field_1=current_id_field,
                    id_field_2=next_id_field,
                )
                stage_out_dir = tmp_root / f"stage_{idx:02d}_fusion"
                stage_gpkg = _run_cascade_fusion_stage(
                    python_exe=sys.executable,
                    cascade_script=cascade_script,
                    groups_csv=groups_csv,
                    buildings1=left_shp,
                    buildings2=right_shp,
                    out_dir=stage_out_dir,
                    source1_name=current_name,
                    source2_name=next_name,
                    source1_id_field=current_id_field,
                    source2_id_field=next_id_field,
                )
                fused = gpd.read_file(stage_gpkg, layer="final_fused_buildings")
                if fused.crs is not None and str(fused.crs) != str(target_crs):
                    fused = fused.to_crs(target_crs)

            if "rel_type" in fused.columns:
                fused[f"round{idx}_relation"] = fused["rel_type"]
                fused["match_rel"] = fused["rel_type"]
            if "fusion_type" in fused.columns:
                fused[f"round{idx}_fusion_type"] = fused["fusion_type"]
                fused["round2_fusion_type"] = fused["fusion_type"]
            current = _ensure_fusion_id(fused, f"fused_r{idx}")
            current_name = f"FUSED_R{idx}"
            current_id_field = "fusion_id"

    if "rel_type" in current.columns and "round2_relation" not in current.columns:
        current["round2_relation"] = current["rel_type"]
    return current


def _run_matching_pipeline_v2(
    params: dict[str, Any],
    progress_callback: ProgressCallback,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame, str]:
    context = _prepare_matching_context(params, progress_callback)
    engine = _resolve_match_engine(params)
    used_engine = engine

    if engine == "v8":
        _update(progress_callback, 34, "匹配引擎: V8")
        fused_final_raw = _run_matching_v8_engine_v2(context, params, progress_callback)
    else:
        _update(progress_callback, 34, "匹配引擎: C++")
        try:
            fused_final_raw = _run_matching_cpp_engine_v2(context, params, progress_callback)
        except Exception:
            if not _to_bool(params.get("allow_match_fallback"), True):
                raise
            _update(progress_callback, 52, "C++ 匹配失败，自动回退到 V8 引擎...")
            fused_final_raw = _run_matching_v8_engine_v2(context, params, progress_callback)
            used_engine = "v8_fallback"

    fused_final_raw = _normalize_fused_contract(fused_final_raw, context["target_crs"], params)
    fused_final_raw = _mark_toll_candidates(fused_final_raw, context["roads"])
    return fused_final_raw, context["roads"], context["missing_records"], used_engine


def _run_conflict_same_pipeline(
    fused_input: gpd.GeoDataFrame,
    roads: gpd.GeoDataFrame,
    progress_callback: ProgressCallback,
    r_height: str | None = None,
    n_jobs: int = -1,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame | None, gpd.GeoDataFrame | None, dict[str, Any], gpd.GeoDataFrame]:
    _update(progress_callback, 70, "道路拓扑与图优化冲突处理...")
    roads_shifted = optimize_road_topology(roads, fused_input)
    roads_clean = preprocess_road_network(roads_shifted, fused_input)
    snapshot = snapshot_z1r3_config()
    try:
        apply_z1r3_overrides(z1r3_overrides())
        spatial_opt_cfg.CONFIG.n_jobs = -1 if int(n_jobs) == -1 else max(1, int(n_jobs))
        try:
            final_adjusted = run_graph_optimization_v5(fused_input, roads_clean)
        except Exception as exc:
            msg = str(exc)
            if "spawn" in msg or "BrokenProcessPool" in type(exc).__name__ or "process pool" in msg.lower():
                spatial_opt_cfg.CONFIG.n_jobs = 1
                final_adjusted = run_graph_optimization_v5(fused_input, roads_clean)
            else:
                raise
    finally:
        restore_z1r3_config(snapshot)
    spatial_deleted = build_spatial_deleted_records(fused_input, final_adjusted)

    _update(progress_callback, 84, "后处理与剩余冲突分析...")
    if getattr(CORE_CONFIG, "ENABLE_POST_CONFLICT_SHRINK", False):
        final_adjusted, _ = run_post_conflict_shrink_refinement(
            final_adjusted,
            threshold_area_m2=CORE_CONFIG.POST_SHRINK_THRESHOLD_M2,
            scale_cap_pct=CORE_CONFIG.POST_SHRINK_SCALE_CAP_PCT,
            scale_step_pct=CORE_CONFIG.POST_SHRINK_SCALE_STEP_PCT,
            silent=False,
        )
    final_adjusted, roadtail_summary = road_tail_refinement(final_adjusted, roads_clean, silent=True)
    remaining_conflicts = build_conflict_building_records(final_adjusted, stage_name="final_post_shrink")

    if r_height and os.path.exists(r_height):
        _update(progress_callback, 90, "提取高度栅格...")
        final_adjusted = extract_height_parallel(final_adjusted, r_height, n_jobs=n_jobs)
    else:
        if "H_Raster" not in final_adjusted.columns:
            final_adjusted["H_Raster"] = 0.0
        if "height" not in final_adjusted.columns:
            final_adjusted["height"] = final_adjusted["H_Raster"]

    fusion_summary = summarize_conflict_pairs(fused_input)
    graph_summary = summarize_conflict_pairs(final_adjusted)
    metrics, _ = calculate_metrics(fused_input, final_adjusted, roads_clean, return_pair_details=True)
    metrics["fusion_conflict_pairs_before_adjustment"] = int(fusion_summary["pair_count"])
    metrics["post_shrink_conflict_pairs"] = int(graph_summary["pair_count"])
    metrics["fusion_overlap_area_before_adjustment_m2"] = float(fusion_summary["overlap_area_m2"])
    metrics["post_shrink_overlap_area_m2"] = float(graph_summary["overlap_area_m2"])
    metrics["severe_conflict_deleted_count"] = int(len(spatial_deleted))
    metrics["roadtail_summary"] = roadtail_summary
    return final_adjusted, roads_shifted, roads_clean, metrics, remaining_conflicts


def _run_matching_fusion_chunked(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    gg = _read_optional_vector(str(params.get("google_building") or "").strip(), target_crs)
    ms = _read_optional_vector(str(params.get("ms_building") or "").strip(), target_crs)
    osm = _read_optional_vector(str(params.get("osm_building") or "").strip(), target_crs)
    if gg.empty and ms.empty and osm.empty:
        raise RuntimeError("All building inputs are empty; cannot run chunked matching fusion.")

    all_buildings = concat_geodataframes([gg, ms, osm], target_crs).to_crs("EPSG:4326")
    bounds = tuple(float(v) for v in all_buildings.total_bounds)
    if not _should_local_chunk(bounds):
        inner_params = dict(params)
        inner_params["_disable_chunk"] = True
        return run_matching_fusion(inner_params, progress_callback)

    roads = _read_vector(params["road"], target_crs)
    attribute_frames = _load_attribute_source_frames(params, target_crs)

    chunk_boxes = _build_chunk_boxes(bounds)
    merged_outputs: list[str] = []
    used = 0
    with tempfile.TemporaryDirectory(prefix="fusion_chunk_match_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, chunk_wgs84 in enumerate(chunk_boxes, start=1):
            progress_base = 5 + int(80 * (idx - 1) / max(len(chunk_boxes), 1))
            _update(progress_callback, progress_base, f"分块匹配融合: {idx}/{len(chunk_boxes)}")
            chunk_metric = gpd.GeoSeries([chunk_wgs84], crs="EPSG:4326").to_crs(target_crs).iloc[0]
            gg_chunk = _clip_chunk(gg, chunk_metric)
            ms_chunk = _clip_chunk(ms, chunk_metric)
            osm_chunk = _clip_chunk(osm, chunk_metric)
            if gg_chunk.empty and ms_chunk.empty and osm_chunk.empty:
                continue
            used += 1
            roads_chunk = _clip_chunk(roads, chunk_metric, buffer_m=LOCAL_CHUNK_BUFFER_M * 2.0)

            chunk_dir = tmp_root / f"chunk_{idx:04d}"
            chunk_dir.mkdir(parents=True, exist_ok=True)
            gg_path = chunk_dir / "gg.gpkg"
            ms_path = chunk_dir / "ms.gpkg"
            osm_path = chunk_dir / "osm.gpkg"
            road_path = chunk_dir / "road.gpkg"
            out_path = chunk_dir / "match_output.gpkg"
            gg_input = ""
            ms_input = ""
            osm_input = ""
            if not gg_chunk.empty:
                gg_chunk.to_file(gg_path)
                gg_input = str(gg_path)
            if not ms_chunk.empty:
                ms_chunk.to_file(ms_path)
                ms_input = str(ms_path)
            if not osm_chunk.empty:
                osm_chunk.to_file(osm_path)
                osm_input = str(osm_path)
            roads_chunk.to_file(road_path)
            attribute_sources_text = _write_chunk_attribute_sources(chunk_dir, attribute_frames, chunk_metric)

            chunk_params = dict(params)
            chunk_params.update(
                {
                    "google_building": gg_input,
                    "ms_building": ms_input,
                    "osm_building": osm_input,
                    "road": str(road_path),
                    "output": str(out_path),
                    "attribute_sources": attribute_sources_text,
                    "obm_building": "",
                    "_disable_chunk": True,
                }
            )

            run_matching_fusion(chunk_params, progress_callback)
            merged_outputs.append(str(out_path))

        if not merged_outputs:
            raise RuntimeError("No valid chunk outputs were produced; please check input extent and data.")
        _update(progress_callback, 92, "合并分块匹配融合结果...")
        _merge_vectors(merged_outputs, params["output"])
    _update(progress_callback, 100, "Chunked matching fusion completed.")
    return {"outputs": [params["output"]], "message": f"Chunked matching fusion completed (valid chunks: {used})."}


def _run_conflict_chunked(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    fused = _read_vector(params["input"], target_crs)
    if fused.empty:
        raise RuntimeError("Conflict-processing input is empty.")
    bounds = tuple(float(v) for v in fused.to_crs("EPSG:4326").total_bounds)
    if not _should_local_chunk(bounds):
        inner_params = dict(params)
        inner_params["_disable_chunk"] = True
        return run_conflict_processing(inner_params, progress_callback)

    roads = _read_vector(params["road"], target_crs)
    chunk_boxes = _build_chunk_boxes(bounds)
    shp_outputs: list[str] = []
    diag_outputs: list[str] = []
    conflict_outputs: list[str] = []
    csv_outputs: list[str] = []
    road_shifted_outputs: list[str] = []
    road_clean_outputs: list[str] = []
    used = 0
    with tempfile.TemporaryDirectory(prefix="fusion_chunk_conflict_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, chunk_wgs84 in enumerate(chunk_boxes, start=1):
            progress_base = 5 + int(80 * (idx - 1) / max(len(chunk_boxes), 1))
            _update(progress_callback, progress_base, f"分块冲突处理: {idx}/{len(chunk_boxes)}")
            chunk_metric = gpd.GeoSeries([chunk_wgs84], crs="EPSG:4326").to_crs(target_crs).iloc[0]
            fused_chunk = _clip_chunk(fused, chunk_metric)
            if fused_chunk.empty:
                continue
            used += 1
            roads_chunk = _clip_chunk(roads, chunk_metric, buffer_m=LOCAL_CHUNK_BUFFER_M * 2.0)

            chunk_dir = tmp_root / f"chunk_{idx:04d}"
            chunk_dir.mkdir(parents=True, exist_ok=True)
            fused_path = chunk_dir / "fused_input.gpkg"
            roads_path = chunk_dir / "roads.gpkg"
            out_shp = chunk_dir / "conflict_output.gpkg"
            out_csv = chunk_dir / "metrics.csv"
            out_road_shifted = chunk_dir / "roads_shifted.gpkg"
            out_road_clean = chunk_dir / "roads_clean.gpkg"
            out_diag = chunk_dir / "diagnostics.gpkg"
            out_conflict = chunk_dir / "conflicts.gpkg"
            fused_chunk.to_file(fused_path)
            roads_chunk.to_file(roads_path)

            chunk_params = dict(params)
            chunk_params.update(
                {
                    "input": str(fused_path),
                    "road": str(roads_path),
                    "output_shp": str(out_shp),
                    "output_csv": str(out_csv),
                    "road_shifted_output": str(out_road_shifted),
                    "road_clean_output": str(out_road_clean),
                    "diagnostic_output": str(out_diag),
                    "conflict_output": str(out_conflict),
                    "_disable_chunk": True,
                }
            )
            run_conflict_processing(chunk_params, progress_callback)
            shp_outputs.append(str(out_shp))
            csv_outputs.append(str(out_csv))
            if out_diag.exists():
                diag_outputs.append(str(out_diag))
            if out_conflict.exists():
                conflict_outputs.append(str(out_conflict))
            if out_road_shifted.exists():
                road_shifted_outputs.append(str(out_road_shifted))
            if out_road_clean.exists():
                road_clean_outputs.append(str(out_road_clean))

        if not shp_outputs:
            raise RuntimeError("No valid chunk outputs were produced for conflict processing.")
        _update(progress_callback, 92, "合并分块冲突处理结果...")
        _merge_vectors(shp_outputs, params["output_shp"])
        _merge_metric_csv(csv_outputs, params["output_csv"])
        final_diag_output = str(params.get("diagnostic_output") or _derive_sidecar_output_path(params["output_shp"], "diagnostics"))
        final_conflict_output = str(params.get("conflict_output") or _derive_sidecar_output_path(params["output_shp"], "conflicts"))
        if diag_outputs:
            _merge_vectors(diag_outputs, final_diag_output)
        if conflict_outputs:
            _merge_vectors(conflict_outputs, final_conflict_output)
        final_road_shifted_output, final_road_clean_output = _derive_road_output_paths(params, "output_shp")
        if road_shifted_outputs:
            _merge_vectors(road_shifted_outputs, final_road_shifted_output)
        if road_clean_outputs:
            _merge_vectors(road_clean_outputs, final_road_clean_output)
    _update(progress_callback, 100, "Chunked conflict processing completed.")
    outputs = [params["output_csv"], params["output_shp"]]
    final_diag_output = str(params.get("diagnostic_output") or _derive_sidecar_output_path(params["output_shp"], "diagnostics"))
    final_conflict_output = str(params.get("conflict_output") or _derive_sidecar_output_path(params["output_shp"], "conflicts"))
    if Path(final_diag_output).exists():
        outputs.append(final_diag_output)
    if Path(final_conflict_output).exists():
        outputs.append(final_conflict_output)
    final_road_shifted_output, final_road_clean_output = _derive_road_output_paths(params, "output_shp")
    if Path(final_road_shifted_output).exists():
        outputs.append(final_road_shifted_output)
    if Path(final_road_clean_output).exists():
        outputs.append(final_road_clean_output)
    return {
        "outputs": outputs,
        "message": f"Chunked conflict processing completed (valid chunks: {used}).",
    }


def _run_full_pipeline_chunked(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    gg = _read_optional_vector(str(params.get("google_building") or "").strip(), target_crs)
    ms = _read_optional_vector(str(params.get("ms_building") or "").strip(), target_crs)
    osm = _read_optional_vector(str(params.get("osm_building") or "").strip(), target_crs)
    all_buildings = concat_geodataframes([gg, ms, osm], target_crs).to_crs("EPSG:4326")
    if all_buildings.empty:
        raise RuntimeError("Building inputs are empty; cannot run full pipeline.")
    bounds = tuple(float(v) for v in all_buildings.total_bounds)
    if not _should_local_chunk(bounds):
        inner_params = dict(params)
        inner_params["_disable_chunk"] = True
        return run_full_pipeline(inner_params, progress_callback)

    roads = _read_vector(params["road"], target_crs)
    attribute_frames = _load_attribute_source_frames(params, target_crs)

    chunk_boxes = _build_chunk_boxes(bounds)
    fused_outputs: list[str] = []
    conflict_outputs: list[str] = []
    metric_outputs: list[str] = []
    diagnostic_outputs: list[str] = []
    road_shifted_outputs: list[str] = []
    road_clean_outputs: list[str] = []
    used = 0
    with tempfile.TemporaryDirectory(prefix="fusion_chunk_full_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, chunk_wgs84 in enumerate(chunk_boxes, start=1):
            progress_base = 5 + int(80 * (idx - 1) / max(len(chunk_boxes), 1))
            _update(progress_callback, progress_base, f"分块完整流程: {idx}/{len(chunk_boxes)}")
            chunk_metric = gpd.GeoSeries([chunk_wgs84], crs="EPSG:4326").to_crs(target_crs).iloc[0]
            gg_chunk = _clip_chunk(gg, chunk_metric)
            ms_chunk = _clip_chunk(ms, chunk_metric)
            osm_chunk = _clip_chunk(osm, chunk_metric)
            if gg_chunk.empty and ms_chunk.empty and osm_chunk.empty:
                continue
            used += 1
            roads_chunk = _clip_chunk(roads, chunk_metric, buffer_m=LOCAL_CHUNK_BUFFER_M * 2.0)

            chunk_dir = tmp_root / f"chunk_{idx:04d}"
            chunk_dir.mkdir(parents=True, exist_ok=True)
            gg_path = chunk_dir / "gg.gpkg"
            ms_path = chunk_dir / "ms.gpkg"
            osm_path = chunk_dir / "osm.gpkg"
            road_path = chunk_dir / "road.gpkg"
            fused_out = chunk_dir / "fused.gpkg"
            metric_out = chunk_dir / "metrics.csv"
            conflict_out = chunk_dir / "conflict.gpkg"
            diag_out = chunk_dir / "diagnostics.gpkg"
            out_road_shifted = chunk_dir / "roads_shifted.gpkg"
            out_road_clean = chunk_dir / "roads_clean.gpkg"
            gg_input = ""
            ms_input = ""
            osm_input = ""
            if not gg_chunk.empty:
                gg_chunk.to_file(gg_path)
                gg_input = str(gg_path)
            if not ms_chunk.empty:
                ms_chunk.to_file(ms_path)
                ms_input = str(ms_path)
            if not osm_chunk.empty:
                osm_chunk.to_file(osm_path)
                osm_input = str(osm_path)
            roads_chunk.to_file(road_path)
            attribute_sources_text = _write_chunk_attribute_sources(chunk_dir, attribute_frames, chunk_metric)

            chunk_params = dict(params)
            chunk_params.update(
                {
                    "google_building": gg_input,
                    "ms_building": ms_input,
                    "osm_building": osm_input,
                    "road": str(road_path),
                    "fused_output": str(fused_out),
                    "output_csv": str(metric_out),
                    "output_shp": str(conflict_out),
                    "diagnostic_output": str(diag_out),
                    "road_shifted_output": str(out_road_shifted),
                    "road_clean_output": str(out_road_clean),
                    "attribute_sources": attribute_sources_text,
                    "obm_building": "",
                    "_disable_chunk": True,
                }
            )

            run_full_pipeline(chunk_params, progress_callback)
            fused_outputs.append(str(fused_out))
            conflict_outputs.append(str(conflict_out))
            metric_outputs.append(str(metric_out))
            if diag_out.exists():
                diagnostic_outputs.append(str(diag_out))
            if out_road_shifted.exists():
                road_shifted_outputs.append(str(out_road_shifted))
            if out_road_clean.exists():
                road_clean_outputs.append(str(out_road_clean))

        if not fused_outputs:
            raise RuntimeError("No valid chunk outputs were produced for full pipeline.")
        _update(progress_callback, 92, "合并分块完整流程结果...")
        _merge_vectors(fused_outputs, params["fused_output"])
        _merge_vectors(conflict_outputs, params["output_shp"])
        _merge_metric_csv(metric_outputs, params["output_csv"])
        final_diagnostic_output = str(params.get("diagnostic_output") or _derive_sidecar_output_path(params["fused_output"], "diagnostics"))
        if diagnostic_outputs:
            _merge_vectors(diagnostic_outputs, final_diagnostic_output)
        final_road_shifted_output, final_road_clean_output = _derive_road_output_paths(params, "fused_output")
        if road_shifted_outputs:
            _merge_vectors(road_shifted_outputs, final_road_shifted_output)
        if road_clean_outputs:
            _merge_vectors(road_clean_outputs, final_road_clean_output)
    _update(progress_callback, 100, "Chunked full pipeline completed.")
    outputs = [params["fused_output"], params["output_csv"], params["output_shp"]]
    final_diagnostic_output = str(params.get("diagnostic_output") or _derive_sidecar_output_path(params["fused_output"], "diagnostics"))
    if Path(final_diagnostic_output).exists():
        outputs.append(final_diagnostic_output)
    final_road_shifted_output, final_road_clean_output = _derive_road_output_paths(params, "fused_output")
    if Path(final_road_shifted_output).exists():
        outputs.append(final_road_shifted_output)
    if Path(final_road_clean_output).exists():
        outputs.append(final_road_clean_output)
    return {
        "outputs": outputs,
        "message": f"Chunked full pipeline completed (valid chunks: {used}).",
    }


def run_matching_fusion(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    _ensure_core_imported()
    local_params = dict(params)
    if str(local_params.get("geometry_sources") or "").strip() and not _to_bool(
        local_params.get("allow_multi_source_chunk"), False
    ):
        local_params["_disable_chunk"] = True
    if not bool(local_params.get("_disable_chunk")):
        return _run_matching_fusion_chunked(params, progress_callback)
    fused_final_raw, _roads, _missing, used_engine = _run_matching_pipeline_v2(local_params, progress_callback)
    _update(progress_callback, 100, "写出匹配融合结果...")
    fused_final_raw.to_file(local_params["output"])
    return {"outputs": [local_params["output"]], "message": f"匹配融合完成（引擎: {used_engine}，输出契约与原流程兼容）"}

def run_conflict_processing(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    _ensure_core_imported()
    if not bool(params.get("_disable_chunk")):
        return _run_conflict_chunked(params, progress_callback)
    target_crs = str(params.get("target_crs") or "EPSG:32643")
    n_jobs = _resolve_n_jobs(params)
    _update(progress_callback, 5, "读取融合输入与道路...")
    fused_input = _read_vector(params["input"], target_crs)
    roads = _read_vector(params["road"], target_crs)
    fused_input = _mark_toll_candidates(fused_input, roads)
    final_adjusted, roads_shifted, roads_clean, metrics, _remaining_conflicts = _run_conflict_same_pipeline(
        fused_input=fused_input,
        roads=roads,
        progress_callback=progress_callback,
        r_height=str(params.get("r_height") or "").strip() or None,
        n_jobs=n_jobs,
    )
    _write_vector_normalized(final_adjusted, params["output_shp"], ensure_final_delivery_columns)
    diagnostic_output = str(params.get("diagnostic_output") or _derive_sidecar_output_path(params["output_shp"], "diagnostics"))
    conflict_output = str(params.get("conflict_output") or _derive_sidecar_output_path(params["output_shp"], "conflicts"))
    diagnostic_written = _write_vector_if_nonempty(ensure_diagnostic_delivery_columns(final_adjusted), diagnostic_output)
    conflict_written = None
    if _remaining_conflicts is not None and not _remaining_conflicts.empty:
        conflict_written = _write_vector_if_nonempty(ensure_conflict_delivery_columns(_remaining_conflicts), conflict_output)
    roads_shifted_output, roads_clean_output = _derive_road_output_paths(params, "output_shp")
    roads_shifted_written = _write_vector_if_nonempty(roads_shifted, roads_shifted_output)
    roads_clean_written = _write_vector_if_nonempty(roads_clean, roads_clean_output)
    metrics["diagnostic_output"] = diagnostic_written
    metrics["conflict_output"] = conflict_written
    metrics["roads_shifted_output"] = roads_shifted_written
    metrics["roads_clean_output"] = roads_clean_written
    pd.DataFrame([metrics]).to_csv(params["output_csv"], index=False, encoding="utf-8-sig")
    _update(progress_callback, 100, "Conflict processing completed and outputs written.")
    outputs = [params["output_csv"], params["output_shp"]]
    if diagnostic_written:
        outputs.append(diagnostic_written)
    if conflict_written:
        outputs.append(conflict_written)
    if roads_shifted_written:
        outputs.append(roads_shifted_written)
    if roads_clean_written:
        outputs.append(roads_clean_written)
    return {
        "outputs": outputs,
        "message": "冲突处理完成（与服务端冲突链路一致，包含道路约束）",
    }


def run_full_pipeline(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    _ensure_core_imported()
    local_params = dict(params)
    if str(local_params.get("geometry_sources") or "").strip() and not _to_bool(
        local_params.get("allow_multi_source_chunk"), False
    ):
        local_params["_disable_chunk"] = True
    if not bool(local_params.get("_disable_chunk")):
        return _run_full_pipeline_chunked(params, progress_callback)
    n_jobs = _resolve_n_jobs(local_params)
    fused_final_raw, roads, missing_records, used_engine = _run_matching_pipeline_v2(local_params, progress_callback)
    final_adjusted, roads_shifted, roads_clean, metrics, remaining_conflicts = _run_conflict_same_pipeline(
        fused_input=fused_final_raw,
        roads=roads,
        progress_callback=progress_callback,
        r_height=str(local_params.get("r_height") or "").strip() or None,
        n_jobs=n_jobs,
    )
    metrics["missing_deleted_count"] = int(len(missing_records))
    metrics["match_engine"] = used_engine
    metrics["match_workers"] = int(_resolve_match_workers(local_params, n_jobs))
    metrics["n_jobs"] = int(n_jobs)
    if "source_priority_order" in fused_final_raw.columns and not fused_final_raw.empty:
        metrics["source_priority_order"] = str(fused_final_raw["source_priority_order"].iloc[0])
    if "priority_rule" in fused_final_raw.columns and not fused_final_raw.empty:
        metrics["priority_rule"] = str(fused_final_raw["priority_rule"].iloc[0])

    _update(progress_callback, 96, "写出完整流程结果...")
    _write_vector_normalized(final_adjusted, local_params["fused_output"], ensure_final_delivery_columns)
    diagnostic_output = str(local_params.get("diagnostic_output") or _derive_sidecar_output_path(local_params["fused_output"], "diagnostics"))
    diagnostic_written = _write_vector_if_nonempty(ensure_diagnostic_delivery_columns(final_adjusted), diagnostic_output)
    roads_shifted_output, roads_clean_output = _derive_road_output_paths(local_params, "fused_output")
    roads_shifted_written = _write_vector_if_nonempty(roads_shifted, roads_shifted_output)
    roads_clean_written = _write_vector_if_nonempty(roads_clean, roads_clean_output)
    metrics["diagnostic_output"] = diagnostic_written
    metrics["roads_shifted_output"] = roads_shifted_written
    metrics["roads_clean_output"] = roads_clean_written
    pd.DataFrame([metrics]).to_csv(local_params["output_csv"], index=False, encoding="utf-8-sig")
    if remaining_conflicts is not None and not remaining_conflicts.empty:
        _write_vector_normalized(remaining_conflicts, local_params["output_shp"], ensure_conflict_delivery_columns)
    else:
        # Keep behavior deterministic for downstream UI: output file always exists.
        _write_vector_normalized(final_adjusted.iloc[0:0].copy(), local_params["output_shp"], ensure_conflict_delivery_columns)

    _update(progress_callback, 100, "完整流程完成。")
    outputs = [local_params["fused_output"], local_params["output_csv"], local_params["output_shp"]]
    if diagnostic_written:
        outputs.append(diagnostic_written)
    if roads_shifted_written:
        outputs.append(roads_shifted_written)
    if roads_clean_written:
        outputs.append(roads_clean_written)
    return {
        "outputs": outputs,
        "message": f"完整流程完成（匹配引擎: {used_engine}，路径与输出契约保持原版一致）",
    }

def run_river_fusion(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    final_rivers, merged_rivers = perform_river_fusion(
        params["osm_line"],
        params["new_line"],
        params["water_area"],
        progress_callback=progress_callback,
    )
    default_crs = "EPSG:4326"
    if merged_rivers.crs is None:
        merged_rivers = merged_rivers.set_crs(default_crs)
    target_crs = merged_rivers.crs
    if final_rivers.crs is None:
        final_rivers = final_rivers.set_crs(target_crs)
    else:
        final_rivers = final_rivers.to_crs(target_crs)
    merged_rivers.to_file(params["merged_output"])
    final_rivers.to_file(params["final_output"])
    return {
        "outputs": [params["merged_output"], params["final_output"]],
        "message": "水系线面融合完成",
    }


def run_road_fusion(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    process_road_fusion(
        params["osm_road"],
        params["ms_road"],
        params["output"],
        progress_callback=progress_callback,
    )
    return {"outputs": [params["output"]], "message": "道路融合完成"}


def run_lake_fusion(params: dict[str, Any], progress_callback: ProgressCallback) -> dict[str, Any]:
    _, stats = process_lake_fusion(
        params["osm_lake"],
        params["new_lake"],
        params["output"],
        progress_callback=progress_callback,
    )
    return {"outputs": [params["output"]], "message": "湖泊融合完成", "stats": stats}

