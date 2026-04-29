import os
import argparse
import json
import logging
import importlib.util
from datetime import datetime
import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.strtree import STRtree

# 1. 瀵煎叆閰嶇疆
from config import CONFIG

# 2. 瀵煎叆澶氱嚎绋嬫瀬閫熼澶勭悊妯″潡
from models.temporal_validator import extract_height_parallel, validate_existence_parallel
from models.obm_enricher import attach_obm_attributes

# 3. 瀵煎叆 V8 鍖归厤寮曟搸 (鏋佺畝瀵煎叆)
from models.matching_engine import MatchConfig, execute_v8_fusion

# 4. 瀵煎叆绾噣鐨勭┖闂村钩宸墿鐞嗗紩鎿?
# C 方案：沿用当前评估指标，但主平差切换到旧版空间平差实现。
from models.spatial_optimizer import (
    _get_overlap_pairs_with_area,
    calculate_metrics,
    optimize_road_topology,
    preprocess_road_network,
    run_graph_optimization_v5,
    summarize_conflict_pairs,
)
from models.post_conflict_shrink_refiner import run_post_conflict_shrink_refinement
from models.z1r3_conflict import (
    apply_overrides as apply_z1r3_overrides,
    restore_config as restore_z1r3_config,
    road_tail_refinement,
    snapshot_config as snapshot_z1r3_config,
    z1r3_overrides,
)

# 5. 瀵煎叆璇勪及妯″潡
from models.quality_assessor import run_height_validation

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [PK-FUSION] %(message)s')
logger = logging.getLogger(__name__)
HAS_PYOGRIO = importlib.util.find_spec("pyogrio") is not None


def apply_z1r3_conflict_defaults():
    snapshot = snapshot_z1r3_config()
    apply_z1r3_overrides(z1r3_overrides())
    logger.info(
        "Z1R3 conflict defaults enabled: overlap_min_area=0.0, road multipliers=(2.0, 1.6), "
        "neighbor=0.45, small_overlap=0.5@0.5m2, RoadTail=on"
    )
    return snapshot


def parse_args():
    parser = argparse.ArgumentParser(description="Run the Pakistan building fusion pipeline from local files.")
    parser.add_argument(
        "--out-dir",
        default=CONFIG.OUT_DIR,
        help="Override output directory without editing config.py",
    )
    return parser.parse_args()


def iter_path_candidates(path):
    if not path:
        return []

    candidates = [str(path)]
    raw = str(path)
    if len(raw) >= 3 and raw[1] == ":" and raw[2] in ("\\", "/"):
        drive = raw[0].lower()
        suffix = raw[3:].replace("\\", "/")
        candidates.append(f"/mnt/{drive}/{suffix}")

    deduped = []
    seen = set()
    for candidate in candidates:
        if candidate not in seen:
            deduped.append(candidate)
            seen.add(candidate)
    return deduped


def resolve_existing_path(path):
    for candidate in iter_path_candidates(path):
        if os.path.exists(candidate):
            return candidate
    return path


def path_exists(path):
    return any(os.path.exists(candidate) for candidate in iter_path_candidates(path))


def resolve_output_path(path):
    candidates = iter_path_candidates(path)
    if not candidates:
        return path

    for candidate in candidates:
        parent = os.path.dirname(candidate) or "."
        if os.path.exists(parent):
            return candidate

    return candidates[-1]


def infer_utm_zone_from_inputs(*gdfs):
    valid_gdfs = [gdf for gdf in gdfs if gdf is not None and not gdf.empty]
    if not valid_gdfs:
        return 43, "N"

    min_lon = None
    max_lon = None
    min_lat = None
    max_lat = None

    for gdf in valid_gdfs:
        gdf_wgs84 = gdf.to_crs("EPSG:4326")
        bounds = gdf_wgs84.total_bounds
        if min_lon is None:
            min_lon, min_lat, max_lon, max_lat = bounds
            continue
        min_lon = min(min_lon, bounds[0])
        min_lat = min(min_lat, bounds[1])
        max_lon = max(max_lon, bounds[2])
        max_lat = max(max_lat, bounds[3])

    center_lon = float((min_lon + max_lon) / 2.0)
    center_lat = float((min_lat + max_lat) / 2.0)
    zone = int((center_lon + 180.0) / 6.0) + 1
    hemisphere = "N" if center_lat >= 0 else "S"
    return zone, hemisphere


def resolve_zone_raster_path(template, fallback_path, zone, hemisphere):
    requested_name = template.format(zone=zone, hemisphere=hemisphere)
    raster_dirs = getattr(CONFIG, "RASTER_DIR_CANDIDATES", ()) or ()
    if isinstance(raster_dirs, str):
        raster_dirs = (raster_dirs,)

    candidates = []
    for raster_dir in raster_dirs:
        for raster_root in iter_path_candidates(raster_dir):
            candidates.append(os.path.join(raster_root, requested_name))

    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate

    fallback_resolved = resolve_existing_path(fallback_path)
    if os.path.basename(str(fallback_resolved)) == requested_name and path_exists(fallback_resolved):
        return fallback_resolved

    raise FileNotFoundError(
        f"Cannot find raster for zone {zone}{hemisphere} ({requested_name}). Tried: {candidates}"
    )


def read_vector(path, target_crs):
    path = resolve_existing_path(path)
    kwargs = {"engine": "pyogrio"} if HAS_PYOGRIO else {}
    gdf = gpd.read_file(path, **kwargs)
    if target_crs and gdf.crs != target_crs:
        gdf = gdf.to_crs(target_crs)
    return gdf


def prepare_gdf_for_file_export(gdf):
    if gdf is None:
        return gdf

    out = gdf.copy()
    active_geom = out.geometry.name if hasattr(out, "geometry") else "geometry"

    for col in list(out.columns):
        if col == active_geom:
            continue
        dtype = getattr(out[col], "dtype", None)
        if str(dtype) == "geometry":
            out[col] = out[col].to_wkt()

    if active_geom in out.columns and str(getattr(out[active_geom], "dtype", None)) == "geometry":
        return gpd.GeoDataFrame(out, geometry=active_geom, crs=gdf.crs)
    return out


def write_vector(gdf, path, driver="GPKG"):
    path = resolve_writable_path(path)
    kwargs = {"engine": "pyogrio"} if HAS_PYOGRIO else {}
    export_gdf = prepare_gdf_for_file_export(gdf)
    export_gdf.to_file(path, driver=driver, **kwargs)
    return path


def resolve_writable_path(path):
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = f"{stem}_{stamp}{ext}"
    suffix = 1
    while os.path.exists(candidate):
        candidate = f"{stem}_{stamp}_{suffix}{ext}"
        suffix += 1
    return candidate


def write_conflict_pair_details(out_dir, details_dict):
    detail_columns = [
        "pair_id", "id_a", "id_b",
        "area_before_m2", "area_after_m2",
        "area_relieved_m2", "area_created_m2",
    ]
    base_json = resolve_writable_path(os.path.join(out_dir, "Pakistan_Building_Fusion_2023_v2_conflict_pair_details.json"))
    base_resolved_csv = resolve_writable_path(os.path.join(out_dir, "Pakistan_Building_Fusion_2023_v2_resolved_conflict_pairs.csv"))
    base_reduced_csv = resolve_writable_path(os.path.join(out_dir, "Pakistan_Building_Fusion_2023_v2_reduced_conflict_pairs.csv"))
    base_new_csv = resolve_writable_path(os.path.join(out_dir, "Pakistan_Building_Fusion_2023_v2_new_conflict_pairs.csv"))

    with open(base_json, "w", encoding="utf-8") as f:
        json.dump(details_dict, f, ensure_ascii=False, indent=2)

    pd.DataFrame(details_dict.get("resolved_pairs", []), columns=detail_columns).to_csv(base_resolved_csv, index=False, encoding="utf-8-sig")
    pd.DataFrame(details_dict.get("reduced_pairs", []), columns=detail_columns).to_csv(base_reduced_csv, index=False, encoding="utf-8-sig")
    pd.DataFrame(details_dict.get("new_pairs", []), columns=detail_columns).to_csv(base_new_csv, index=False, encoding="utf-8-sig")

    return {
        "conflict_pair_details_json": base_json,
        "resolved_conflict_pairs_csv": base_resolved_csv,
        "reduced_conflict_pairs_csv": base_reduced_csv,
        "new_conflict_pairs_csv": base_new_csv,
    }


def first_existing_column(gdf, candidates):
    for col in candidates:
        if col in gdf.columns:
            return col
    return None


def coerce_bool_series(series, default=False):
    if series is None:
        return pd.Series(default, index=pd.RangeIndex(0), dtype=bool)

    true_tokens = {"true", "1", "yes", "y", "t"}
    false_tokens = {"false", "0", "no", "n", "f"}

    def _coerce(value):
        if pd.isna(value):
            return bool(default)
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        if isinstance(value, (int, float, np.integer, np.floating)):
            return bool(value)
        text = str(value).strip().lower()
        if text in true_tokens:
            return True
        if text in false_tokens:
            return False
        return bool(default)

    return series.apply(_coerce).astype(bool)


def filter_buildings_by_area(gdf, source_name, min_area=None, max_area=None):
    if gdf.empty:
        return gdf

    area_series = gdf.geometry.area
    keep_mask = area_series > 0
    removed_msgs = []

    if min_area is not None:
        min_mask = area_series >= float(min_area)
        removed = int((keep_mask & ~min_mask).sum())
        keep_mask &= min_mask
        removed_msgs.append(f"< {float(min_area):,.1f} m^2: {removed}")

    if max_area is not None:
        max_mask = area_series <= float(max_area)
        removed = int((keep_mask & ~max_mask).sum())
        keep_mask &= max_mask
        removed_msgs.append(f"> {float(max_area):,.1f} m^2: {removed}")

    filtered = gdf.loc[keep_mask].copy().reset_index(drop=True)
    if removed_msgs:
        logger.info(
            "    -> [%s] area filter kept %d/%d | removed %s",
            source_name, len(filtered), len(gdf), "; ".join(removed_msgs)
        )
    return filtered


def remove_contained_buildings(gdf, source_name):
    if gdf.empty or len(gdf) < 2:
        return gdf

    geoms = gdf.geometry.values
    areas = np.array([geom.area if geom is not None and not geom.is_empty else 0.0 for geom in geoms], dtype=float)
    tree = STRtree(geoms)
    drop_idx = set()

    sorted_indices = np.argsort(-areas)
    use_cover_predicate = True

    for idx in sorted_indices:
        geom = geoms[idx]
        if idx in drop_idx or geom is None or geom.is_empty:
            continue

        if use_cover_predicate:
            try:
                candidate_idx = tree.query(geom, predicate='covers')
            except Exception:
                use_cover_predicate = False
                candidate_idx = tree.query(geom)
        else:
            candidate_idx = tree.query(geom)

        for cand in candidate_idx:
            cand = int(cand)
            if cand == idx or cand in drop_idx:
                continue
            if areas[cand] >= areas[idx]:
                continue

            inner_geom = geoms[cand]
            if inner_geom is None or inner_geom.is_empty:
                continue

            if use_cover_predicate:
                drop_idx.add(cand)
            else:
                try:
                    if geom.covers(inner_geom):
                        drop_idx.add(cand)
                except Exception:
                    continue

    if not drop_idx:
        return gdf

    cleaned = gdf.drop(index=list(drop_idx)).reset_index(drop=True)
    logger.info(
        "    -> [%s] containment clean removed %d fully covered duplicates | kept %d/%d",
        source_name, len(drop_idx), len(cleaned), len(gdf)
    )
    return cleaned


def preprocess_buildings_before_validation(gdf, source_name, min_area=None, max_area=None):
    geom_keys = gdf.geometry.apply(lambda geom: geom.wkb if geom is not None and not geom.is_empty else None)
    duplicate_mask = geom_keys.duplicated(keep='first')
    cleaned = gdf.loc[~duplicate_mask].reset_index(drop=True)
    if len(cleaned) != len(gdf):
        logger.info(
            "    -> [%s] exact duplicate clean removed %d | kept %d/%d",
            source_name, len(gdf) - len(cleaned), len(cleaned), len(gdf)
        )

    cleaned = filter_buildings_by_area(cleaned, source_name, min_area=min_area, max_area=max_area)
    cleaned = remove_contained_buildings(cleaned, source_name)
    return cleaned


def attach_source_raw_attributes(gdf, source_name):
    out = gdf.copy()

    if 'source_layer' not in out.columns:
        out['source_layer'] = source_name
    else:
        out['source_layer'] = out['source_layer'].fillna(source_name)

    if 'src_flag' not in out.columns:
        out['src_flag'] = source_name
    else:
        out['src_flag'] = out['src_flag'].fillna(source_name)

    for col in ['osm_name_raw', 'osm_type_raw', 'gg_confidence_raw', 'ms_confidence_raw']:
        if col not in out.columns:
            out[col] = None

    anchor_col = first_existing_column(
        out,
        ['history_anchor', 'history_anch', 'anchor_flag', 'is_anchor', 'anchor_prior']
    )
    if anchor_col is not None:
        out['history_anchor'] = coerce_bool_series(out[anchor_col], default=False)
    else:
        out['history_anchor'] = False

    if source_name == 'OSM':
        name_col = first_existing_column(out, ['name', 'Name', 'NAME'])
        type_col = first_existing_column(out, ['type', 'Type', 'TYPE', 'fclass'])
        if name_col is not None:
            out['osm_name_raw'] = out[name_col]
        if type_col is not None:
            out['osm_type_raw'] = out[type_col]
    elif source_name == 'GG':
        conf_col = first_existing_column(out, ['confidence', 'Confidence', 'CONFIDENCE'])
        if conf_col is not None:
            out['gg_confidence_raw'] = out[conf_col]
    elif source_name == 'MS':
        conf_col = first_existing_column(
            out,
            ['building_confidence', 'building_conf', 'confidence', 'Confidence', 'CONFIDENCE', 'bld_conf']
        )
        if conf_col is not None:
            out['ms_confidence_raw'] = out[conf_col]

    return out


def concat_geodataframes(frames, fallback_crs):
    valid_frames = [f for f in frames if f is not None and not f.empty]
    if not valid_frames:
        return gpd.GeoDataFrame(geometry=[], crs=fallback_crs)
    merged = pd.concat(valid_frames, ignore_index=True, sort=False)
    base_crs = valid_frames[0].crs if valid_frames[0].crs is not None else fallback_crs
    return gpd.GeoDataFrame(merged, geometry='geometry', crs=base_crs)


def build_missing_excluded_records(gdf, source_name):
    if gdf.empty or 'exist_stat' not in gdf.columns:
        return gpd.GeoDataFrame(geometry=[], crs=gdf.crs)

    miss_mask = gdf['exist_stat'].astype(str).str.strip().str.lower() == 'missing'
    missing_gdf = gdf.loc[miss_mask].copy()
    if missing_gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs=gdf.crs)

    if 'source_layer' not in missing_gdf.columns:
        missing_gdf['source_layer'] = source_name
    else:
        missing_gdf['source_layer'] = missing_gdf['source_layer'].fillna(source_name)

    uid_col = first_existing_column(
        missing_gdf,
        ['g_id', 'm_id', 'osm_id', 'id', 'FID', 'FID_1', 'source_id', 'relation_i', 'full_plus_']
    )
    if uid_col is not None:
        missing_gdf['source_uid'] = missing_gdf[uid_col].astype(str)
    else:
        missing_gdf['source_uid'] = missing_gdf.index.astype(str)

    missing_gdf['exclude_reason'] = 'presence_missing_2023'
    missing_gdf['exclude_stage'] = 'pre_fusion_presence'
    missing_gdf['deleted_iter'] = pd.NA
    return missing_gdf


def build_spatial_deleted_records(fused_gdf, adjusted_gdf):
    if fused_gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs=fused_gdf.crs)

    deleted_idx = fused_gdf.index.difference(adjusted_gdf.index)
    if len(deleted_idx) == 0:
        return gpd.GeoDataFrame(geometry=[], crs=fused_gdf.crs)

    deleted_gdf = fused_gdf.loc[deleted_idx].copy()
    if 'source_layer' not in deleted_gdf.columns:
        deleted_gdf['source_layer'] = 'FUSED'
    else:
        deleted_gdf['source_layer'] = deleted_gdf['source_layer'].fillna('FUSED')

    uid_col = first_existing_column(deleted_gdf, ['fusion_id', 'g_ids', 'm_ids', 'orig_idx'])
    if uid_col is not None:
        deleted_gdf['source_uid'] = deleted_gdf[uid_col].astype(str)
    else:
        deleted_gdf['source_uid'] = deleted_gdf.index.astype(str)

    deleted_gdf['exclude_reason'] = 'severe_spatial_conflict_deleted'
    deleted_gdf['exclude_stage'] = 'graph_adjustment'
    deleted_gdf['deleted_iter'] = pd.NA
    return deleted_gdf


def build_conflict_building_records(gdf, stage_name='final_post_shrink'):
    if gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs=gdf.crs)

    overlaps_map = _get_overlap_pairs_with_area(gdf)
    if not overlaps_map:
        return gpd.GeoDataFrame(geometry=[], crs=gdf.crs)

    touched = set()
    overlap_area_by_id = {}
    pair_count_by_id = {}
    for (a, b), area in overlaps_map.items():
        touched.add(a)
        touched.add(b)
        overlap_area_by_id[a] = overlap_area_by_id.get(a, 0.0) + float(area)
        overlap_area_by_id[b] = overlap_area_by_id.get(b, 0.0) + float(area)
        pair_count_by_id[a] = pair_count_by_id.get(a, 0) + 1
        pair_count_by_id[b] = pair_count_by_id.get(b, 0) + 1

    conflict_gdf = gdf.loc[sorted(touched)].copy()
    conflict_gdf['conflict_stage'] = stage_name
    conflict_gdf['conflict_pair_count'] = conflict_gdf.index.map(lambda idx: int(pair_count_by_id.get(idx, 0)))
    conflict_gdf['conflict_overlap_area_m2'] = conflict_gdf.index.map(
        lambda idx: float(overlap_area_by_id.get(idx, 0.0))
    )
    return conflict_gdf


def ensure_final_delivery_columns(gdf):
    out = gdf.copy()

    alias_pairs = {
        'rel_type': 'match_relation',
        'match_rel': 'match_relation_detail',
        'g_ids': 'match_g_ids',
        'm_ids': 'match_m_ids',
        'gg_ids_lineage': 'gg_ids',
        'ms_ids_lineage': 'ms_ids',
        'osm_ids_lineage': 'osm_ids',
        'round1_relation': 'match_relation_r1',
        'round1_fusion_type': 'match_fusion_type_r1',
        'round2_relation': 'match_relation_r2',
        'round2_fusion_type': 'match_fusion_type_r2',
        'osm_name_raw': 'osm_name',
        'osm_type_raw': 'osm_type',
        'gg_confidence_raw': 'gg_confidence',
        'ms_confidence_raw': 'ms_confidence',
        'obm_occupancy_candidates': 'obm_occupancy',
        'obm_height_candidates': 'obm_height',
        'presence_score_2023': 'exist_prob_score',
        'presence_mean_prob_2023': 'exist_prob_mean',
        'presence_status_2023': 'exist_status',
        'height_raster_2023': 'pred_height_raster',
        'height_2023': 'pred_height_final',
        'confidence': 'match_confidence',
        'c_status': 'conflict_status',
    }

    for src_col, dst_col in alias_pairs.items():
        if src_col in out.columns and dst_col not in out.columns:
            out[dst_col] = out[src_col]

    def _select_columns(frame, ordered_cols):
        geom_col = frame.geometry.name if hasattr(frame, "geometry") else "geometry"
        keep = []
        seen = set()
        for col in ordered_cols + [geom_col]:
            if col in frame.columns and col not in seen:
                keep.append(col)
                seen.add(col)
        return gpd.GeoDataFrame(frame[keep].copy(), geometry=geom_col, crs=frame.crs)

    # Production delivery keeps only core geometry, source, confidence, height,
    # existence, and final adjustment fields. Lineage and debug details are
    # intentionally moved to the diagnostic layer to avoid oversized outputs.
    required_cols = [
        'fusion_id',
        'winner_source',
        'source_summary',
        'match_confidence',
        'exist_status',
        'exist_prob_score',
        'pred_height_final',
        'pred_height_raster',
        'history_anchor',
        'is_toll',
        'conflict_status',
        'opt_dx',
        'opt_dy',
        'final_ds',
    ]
    for col in required_cols:
        if col not in out.columns:
            out[col] = False if col == 'history_anchor' else pd.NA

    if 'history_anchor' in out.columns:
        out['history_anchor'] = coerce_bool_series(out['history_anchor'], default=False)

    return _select_columns(out, required_cols)


def ensure_diagnostic_delivery_columns(gdf):
    out = gdf.copy()
    alias_pairs = {
        'rel_type': 'match_relation',
        'match_rel': 'match_relation_detail',
        'g_ids': 'match_g_ids',
        'm_ids': 'match_m_ids',
        'gg_ids_lineage': 'gg_ids',
        'ms_ids_lineage': 'ms_ids',
        'osm_ids_lineage': 'osm_ids',
        'round1_relation': 'match_relation_r1',
        'round1_fusion_type': 'match_fusion_type_r1',
        'round2_relation': 'match_relation_r2',
        'round2_fusion_type': 'match_fusion_type_r2',
        'osm_name_raw': 'osm_name',
        'osm_type_raw': 'osm_type',
        'gg_confidence_raw': 'gg_confidence',
        'ms_confidence_raw': 'ms_confidence',
        'obm_occupancy_candidates': 'obm_occupancy',
        'obm_height_candidates': 'obm_height',
        'presence_score_2023': 'exist_prob_score',
        'presence_mean_prob_2023': 'exist_prob_mean',
        'presence_status_2023': 'exist_status',
        'height_raster_2023': 'pred_height_raster',
        'height_2023': 'pred_height_final',
        'confidence': 'match_confidence',
        'c_status': 'conflict_status',
        'support_sources': 'support_sources_detail',
        'winner_source_1to1': 'winner_source_pair',
        'fusion_type': 'match_fusion_type',
    }
    for src_col, dst_col in alias_pairs.items():
        if src_col in out.columns and dst_col not in out.columns:
            out[dst_col] = out[src_col]
    if 'history_anchor' in out.columns:
        out['history_anchor'] = coerce_bool_series(out['history_anchor'], default=False)
    ordered_cols = [
        'fusion_id', 'winner_source', 'winner_source_pair', 'source_summary',
        'source_priority_order', 'priority_rule', 'support_sources_detail',
        'match_confidence', 'match_relation', 'match_relation_detail',
        'match_relation_r1', 'match_fusion_type_r1',
        'match_relation_r2', 'match_fusion_type_r2', 'match_fusion_type',
        'match_g_ids', 'match_m_ids', 'gg_ids', 'ms_ids', 'osm_ids',
        'source_name', 'source_pol', 'source_id', 'source1_id', 'source2_id',
        'osm_name', 'osm_type',
        'gg_confidence', 'ms_confidence', 'obm_occupancy', 'obm_height',
        'exist_status', 'exist_prob_score', 'exist_prob_mean',
        'pred_height_raster', 'pred_height_final',
        'history_anchor', 'is_toll',
        'road_block', 'road_rule', 'road_count',
        'member_count', 'member_count_r1',
        'set1_poly_ids', 'set1_source_ids', 'set2_poly_ids', 'set2_source_ids',
        'is_anchor', 'anchor_tie', 'priority_v', 'conflict_status',
        'opt_dx', 'opt_dy', 'opt_ds', 'final_ds', 'total_dx', 'total_dy',
        'post_shrink_scale_pct', 'post_shrink_iterations',
    ]
    geom_col = out.geometry.name
    keep = []
    seen = set()
    for col in ordered_cols + [geom_col]:
        if col in out.columns and col not in seen:
            keep.append(col)
            seen.add(col)
    return gpd.GeoDataFrame(out[keep].copy(), geometry=geom_col, crs=out.crs)


def ensure_conflict_delivery_columns(gdf):
    out = gdf.copy()
    if 'history_anchor' in out.columns:
        out['history_anchor'] = coerce_bool_series(out['history_anchor'], default=False)
    ordered_cols = [
        'fusion_id', 'source_summary', 'winner_source',
        'history_anchor', 'is_toll',
        'conflict_stage', 'conflict_pair_count', 'conflict_overlap_area_m2',
        'opt_dx', 'opt_dy', 'final_ds',
    ]
    geom_col = out.geometry.name
    keep = []
    seen = set()
    for col in ordered_cols + [geom_col]:
        if col in out.columns and col not in seen:
            keep.append(col)
            seen.add(col)
    return gpd.GeoDataFrame(out[keep].copy(), geometry=geom_col, crs=out.crs)


def main():
    args = parse_args()
    CONFIG.OUT_DIR = resolve_output_path(args.out_dir)
    if not os.path.exists(CONFIG.OUT_DIR): os.makedirs(CONFIG.OUT_DIR)
    logger.info("========== Pakistan Building Fusion Pipeline Started ==========")
    logger.info("output directory: %s", CONFIG.OUT_DIR)
    apply_z1r3_conflict_defaults()

    # ---------------------------------------------------------
    # 姝ラ 1: 鍩虹璇诲彇
    # ---------------------------------------------------------
    logger.info("[1/6] Loading multi-source buildings and road constraints...")
    gg = read_vector(CONFIG.V_IN_GG, CONFIG.TARGET_CRS)
    ms = read_vector(CONFIG.V_IN_MS, CONFIG.TARGET_CRS)
    osm = read_vector(CONFIG.V_IN_OSM, CONFIG.TARGET_CRS)
    roads = read_vector(CONFIG.V_IN_ROAD, CONFIG.TARGET_CRS) if path_exists(CONFIG.V_IN_ROAD) else None
    obm = read_vector(CONFIG.V_IN_OBM, CONFIG.TARGET_CRS) if path_exists(CONFIG.V_IN_OBM) else None
    raster_zone, raster_hemisphere = infer_utm_zone_from_inputs(gg, ms, osm)
    prob_raster_path = resolve_zone_raster_path(
        CONFIG.PRESENCE_VRT_TEMPLATE, CONFIG.R_PROB, raster_zone, raster_hemisphere
    )
    height_raster_path = resolve_zone_raster_path(
        CONFIG.HEIGHT_VRT_TEMPLATE, CONFIG.R_HEIGHT, raster_zone, raster_hemisphere
    )
    logger.info(
        "resolved rasters by input extent: zone=%d%s | presence=%s | height=%s",
        raster_zone, raster_hemisphere, prob_raster_path, height_raster_path
    )

    # 鍙€変紭鍖栵細鍓旈櫎瀹屽叏鍚屾簮閲嶅鐨勯潰锛屽噺杞诲悗缁浘缃戣绠楀帇鍔?
    logger.info("    -> pre-cleaning source buildings before 2023 presence scoring...")
    gg = preprocess_buildings_before_validation(
        gg, "GG", min_area=CONFIG.AI_MIN_BUILDING_AREA
    )
    ms = preprocess_buildings_before_validation(
        ms, "MS", min_area=CONFIG.AI_MIN_BUILDING_AREA
    )
    osm = preprocess_buildings_before_validation(
        osm, "OSM", max_area=CONFIG.OSM_MAX_BUILDING_AREA
    )

    gg = attach_source_raw_attributes(gg, "GG")
    ms = attach_source_raw_attributes(ms, "MS")
    osm = attach_source_raw_attributes(osm, "OSM")

    if obm is not None and not obm.empty:
        logger.info("    -> pre-attaching OBM semantic attributes before presence scoring...")
        gg = attach_obm_attributes(gg, obm, "GG", target_crs=CONFIG.TARGET_CRS)
        ms = attach_obm_attributes(ms, obm, "MS", target_crs=CONFIG.TARGET_CRS)
        osm = attach_obm_attributes(osm, obm, "OSM", target_crs=CONFIG.TARGET_CRS)
    else:
        logger.info("    -> OBM file not found or empty, skip pre-attach.")

    # ---------------------------------------------------------
    # 姝ラ 2: 澶氳繘绋嬪垎鍧楁彁鍙栭珮搴︿笌鏃舵晥鎬ч獙璇?
    # ---------------------------------------------------------
    logger.info("[2/6] Running parallel presence and height validation...")
    # 鍏堥獙璇侀珮搴︼紝鍥犱负鍚庨潰鐨勯獙璇佸瓨鍦ㄦ€т細鐢ㄥ埌 Height_thresh
    gg = validate_existence_parallel(
        gg, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=CONFIG.N_JOBS,
        confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
        confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
        confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
        uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
        uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
        uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
    )
    ms = validate_existence_parallel(
        ms, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=CONFIG.N_JOBS,
        confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
        confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
        confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
        uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
        uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
        uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
    )
    osm = validate_existence_parallel(
        osm, prob_raster_path, CONFIG.PROB_THRESHOLD, CONFIG.SEARCH_DIST_M, n_jobs=CONFIG.N_JOBS,
        confirmed_score_threshold=CONFIG.PRESENCE_CONFIRMED_SCORE,
        confirmed_p90_threshold=CONFIG.PRESENCE_CONFIRMED_P90,
        confirmed_support_threshold=CONFIG.PRESENCE_CONFIRMED_SUPPORT,
        uncertain_score_threshold=CONFIG.PRESENCE_UNCERTAIN_SCORE,
        uncertain_max_threshold=CONFIG.PRESENCE_UNCERTAIN_MAX,
        uncertain_support_threshold=CONFIG.PRESENCE_UNCERTAIN_SUPPORT,
    )

    missing_gg = build_missing_excluded_records(gg, "GG")
    missing_ms = build_missing_excluded_records(ms, "MS")
    missing_osm = build_missing_excluded_records(osm, "OSM")
    missing_records_gdf = concat_geodataframes([missing_gg, missing_ms, missing_osm], CONFIG.TARGET_CRS)

    gg_active = gg[gg['eligible_for_fusion']].copy()
    ms_active = ms[ms['eligible_for_fusion']].copy()
    osm_active = osm[osm['eligible_for_fusion']].copy()
    logger.info(
        "    -> fusion-ready counts | GG: %d/%d | MS: %d/%d | OSM: %d/%d",
        len(gg_active), len(gg), len(ms_active), len(ms), len(osm_active), len(osm)
    )

    # ---------------------------------------------------------
    # 姝ラ 3: 绾ц仈鍖归厤 (V8 寮曟搸 - 鍔ㄦ€佷紭鍏堢骇 OSM > GG > MS)
    # ---------------------------------------------------------
    logger.info("[3/6] Running Cartographic Prior-Constrained Matcher V8...")
    match_cfg = MatchConfig()
    match_cfg.workers = os.cpu_count() if CONFIG.N_JOBS == -1 else CONFIG.N_JOBS

    logger.info(">>> Starting round 1 fusion (Microsoft + Google) <<<")
    # MS 涓?Base, GG 涓?Target锛屽悓绛夎川閲忎笅浼樺厛淇濈暀 GG
    fused_r1 = execute_v8_fusion(ms_active, gg_active, roads, match_cfg, base_name="MS", target_name="GG")

    logger.info(">>> Starting round 2 fusion (FUSED_MS_GG + OpenStreetMap) <<<")
    # 涓婅疆缁撴灉涓?Base, OSM 涓?Target锛屽悓绛夎川閲忎笅浼樺厛淇濈暀 OSM 鐨勫嚑浣曪紒
    fused_final_raw = execute_v8_fusion(fused_r1, osm_active, roads, match_cfg, base_name="FUSED_MS_GG",
                                        target_name="OSM")

    if 'rel_type' in fused_final_raw.columns:
        fused_final_raw['match_rel'] = fused_final_raw['rel_type']

    # ---------------------------------------------------------
    # 姝ラ 4: 閬撹矾绾︽潫涓庣┖闂寸墿鐞嗗钩宸?
    # ---------------------------------------------------------
    logger.info("[4/6] Running road topology calibration and graph-based adjustment...")

    fused_final_raw['is_toll'] = 'No'
    if roads is not None and not roads.empty and not fused_final_raw.empty:
        road_tree_lines = STRtree(roads.geometry.values)
        try:
            b_idx, _ = road_tree_lines.query(fused_final_raw.geometry.values, predicate='intersects')
            if len(b_idx) > 0:
                hit_counts = np.bincount(b_idx, minlength=len(fused_final_raw))
                fused_final_raw.loc[hit_counts >= 2, 'is_toll'] = 'Yes'
        except Exception:
            for idx, b_row in fused_final_raw.iterrows():
                if len(road_tree_lines.query(b_row.geometry, predicate='intersects')) >= 2:
                    fused_final_raw.at[idx, 'is_toll'] = 'Yes'
        logger.info(
            "    -> detected %d suspected toll-station structures; marked as background-wall exemptions",
            int((fused_final_raw['is_toll'] == 'Yes').sum()),
        )

    roads_clean = None
    if roads is not None:
        roads_shifted = optimize_road_topology(roads, fused_final_raw)
        roads_clean = preprocess_road_network(roads_shifted, fused_final_raw)

    final_adjusted_bldg = run_graph_optimization_v5(fused_final_raw, roads_clean)
    spatial_deleted_bldg = build_spatial_deleted_records(fused_final_raw, final_adjusted_bldg)
    fusion_conflict_summary = summarize_conflict_pairs(fused_final_raw)
    graph_conflict_summary = summarize_conflict_pairs(final_adjusted_bldg)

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
        )
    final_adjusted_bldg, roadtail_summary = road_tail_refinement(final_adjusted_bldg, roads_clean, silent=False)

    final_conflict_summary = summarize_conflict_pairs(final_adjusted_bldg)
    final_conflict_buildings_gdf = build_conflict_building_records(final_adjusted_bldg, stage_name='final_post_shrink')
    logger.info(
        "    -> three-stage conflict pairs | fusion=%d | graph_adjust=%d | post_shrink+roadtail=%d",
        int(fusion_conflict_summary["pair_count"]),
        int(graph_conflict_summary["pair_count"]),
        int(final_conflict_summary["pair_count"]),
    )
    final_adjusted_bldg = extract_height_parallel(final_adjusted_bldg, height_raster_path, n_jobs=CONFIG.N_JOBS)

    # ---------------------------------------------------------
    # 姝ラ 5: 鏁版嵁璐ㄩ噺璇勪及
    # ---------------------------------------------------------
    logger.info("[5/6] Computing quality metrics and height consistency checks...")
    metrics_dict, conflict_pair_details = calculate_metrics(
        fused_final_raw, final_adjusted_bldg, roads_clean, return_pair_details=True
    )
    metrics_dict["fusion_conflict_pairs_before_adjustment"] = int(fusion_conflict_summary["pair_count"])
    metrics_dict["graph_adjust_conflict_pairs"] = int(graph_conflict_summary["pair_count"])
    metrics_dict["post_shrink_conflict_pairs"] = int(final_conflict_summary["pair_count"])
    metrics_dict["post_shrink_conflict_buildings"] = int(len(final_conflict_buildings_gdf))
    metrics_dict["fusion_overlap_area_before_adjustment_m2"] = float(fusion_conflict_summary["overlap_area_m2"])
    metrics_dict["graph_adjust_overlap_area_m2"] = float(graph_conflict_summary["overlap_area_m2"])
    metrics_dict["post_shrink_overlap_area_m2"] = float(final_conflict_summary["overlap_area_m2"])
    metrics_dict["severe_conflict_deleted_count"] = int(len(spatial_deleted_bldg))
    metrics_dict["missing_deleted_count"] = int(len(missing_records_gdf))
    metrics_dict["post_conflict_shrink"] = post_shrink_summary
    metrics_dict["roadtail_summary"] = roadtail_summary
    detail_paths = write_conflict_pair_details(CONFIG.OUT_DIR, conflict_pair_details)
    metrics_dict.update(detail_paths)
    metrics_json = resolve_writable_path(os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_metrics_7d.json"))
    metrics_csv = resolve_writable_path(os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_metrics_7d.csv"))
    with open(metrics_json, "w", encoding="utf-8") as f:
        json.dump(metrics_dict, f, ensure_ascii=False, indent=2)
    pd.DataFrame([metrics_dict]).to_csv(metrics_csv, index=False, encoding="utf-8-sig")

    missing_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_missing_deleted_records.gpkg")
    )
    severe_deleted_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_severe_conflict_deleted_records.gpkg")
    )
    remaining_conflict_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_remaining_conflict_buildings.gpkg")
    )
    roads_shifted_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_roads_shifted.gpkg")
    )
    roads_clean_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_roads_clean.gpkg")
    )
    diagnostic_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_diagnostics.gpkg")
    )

    if not missing_records_gdf.empty:
        write_vector(missing_records_gdf, missing_output, driver="GPKG")
    else:
        missing_output = None

    if spatial_deleted_bldg is None or spatial_deleted_bldg.empty:
        spatial_deleted_out = gpd.GeoDataFrame(geometry=[], crs=CONFIG.TARGET_CRS)
        severe_deleted_output = None
    else:
        spatial_deleted_out = spatial_deleted_bldg.copy()
        write_vector(spatial_deleted_out, severe_deleted_output, driver="GPKG")

    if not final_conflict_buildings_gdf.empty:
        write_vector(ensure_conflict_delivery_columns(final_conflict_buildings_gdf), remaining_conflict_output, driver="GPKG")
    else:
        remaining_conflict_output = None

    if roads_shifted is not None and not roads_shifted.empty:
        write_vector(roads_shifted, roads_shifted_output, driver="GPKG")
    else:
        roads_shifted_output = None

    if roads_clean is not None and not roads_clean.empty:
        write_vector(roads_clean, roads_clean_output, driver="GPKG")
    else:
        roads_clean_output = None

    excluded_records = concat_geodataframes([missing_records_gdf, spatial_deleted_out], CONFIG.TARGET_CRS)
    excluded_output = resolve_writable_path(
        os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2_excluded_records.gpkg")
    )
    if not excluded_records.empty:
        write_vector(excluded_records, excluded_output, driver="GPKG")
        logger.info(
            "    -> excluded records output: %s | missing=%d | spatial_deleted=%d | total=%d",
            excluded_output, len(missing_records_gdf), len(spatial_deleted_out), len(excluded_records)
        )
    else:
        logger.info("    -> excluded records output skipped: no missing/deleted records.")

    metrics_dict["missing_deleted_output"] = missing_output
    metrics_dict["severe_conflict_deleted_output"] = severe_deleted_output
    metrics_dict["remaining_conflict_buildings_output"] = remaining_conflict_output
    metrics_dict["roads_shifted_output"] = roads_shifted_output
    metrics_dict["roads_clean_output"] = roads_clean_output
    metrics_dict["diagnostic_output"] = diagnostic_output
    with open(metrics_json, "w", encoding="utf-8") as f:
        json.dump(metrics_dict, f, ensure_ascii=False, indent=2)
    pd.DataFrame([metrics_dict]).to_csv(metrics_csv, index=False, encoding="utf-8-sig")

    logger.info(f"    -> 7-d metrics (JSON): {metrics_json}")
    logger.info(f"    -> 7-d metrics (CSV): {metrics_csv}")
    logger.info(f"    -> missing-deleted output: {missing_output}")
    logger.info(f"    -> severe-conflict-deleted output: {severe_deleted_output}")
    logger.info(f"    -> remaining-conflict-buildings output: {remaining_conflict_output}")
    logger.info(f"    -> roads-shifted output: {roads_shifted_output}")
    logger.info(f"    -> roads-clean output: {roads_clean_output}")
    logger.info(f"    -> conflict pair details (JSON): {detail_paths['conflict_pair_details_json']}")
    logger.info(f"    -> resolved conflict pairs (CSV): {detail_paths['resolved_conflict_pairs_csv']}")
    logger.info(f"    -> reduced conflict pairs (CSV): {detail_paths['reduced_conflict_pairs_csv']}")
    logger.info(f"    -> new conflict pairs (CSV): {detail_paths['new_conflict_pairs_csv']}")
    #
    # val_out_path = os.path.join(CONFIG.OUT_DIR, "Height_Validation_Stats.shp")
    # # if os.path.exists(CONFIG.B_BOUNDARY) and os.path.exists(CONFIG.R_HEIGHT):
    # #     # 绗竴涓弬鏁板簲璇ヤ紶鍏ュ垰鎵嶅钩宸畬鐨勫缓绛戝彉閲?final_adjusted_bldg
    # #     run_height_validation(final_adjusted_bldg, CONFIG.R_HEIGHT, CONFIG.B_BOUNDARY, val_out_path)

    # ---------------------------------------------------------
    # 姝ラ 6: 鏈€缁堝鍑?
    # ---------------------------------------------------------
    logger.info("[6/6] Normalizing schema and exporting GeoPackage...")
    rename_dict = {
        'wzp_score': 'presence_score_2023',
        'avg_prob': 'presence_mean_prob_2023',
        'exist_stat': 'presence_status_2023',
        'core_score': 'presence_core_score_2023',
        'core_avg_prob': 'presence_core_mean_prob_2023',
        'core_p90_prob': 'presence_core_p90_prob_2023',
        'core_max_prob': 'presence_core_max_prob_2023',
        'core_px_count': 'presence_px_count_2023',
        'core_support_ratio': 'presence_support_ratio_2023',
        'eligible_for_fusion': 'eligible_for_fusion_2023',
        'raster_cell_m': 'raster_cell_m_2023',
        'H_Raster': 'height_raster_2023',
        'height': 'height_2023',
        'src_flag': 'source_summary',
        'match_rel_type': 'm_rel_typ'
    }
    final_adjusted_bldg.rename(columns=rename_dict, inplace=True)
    write_vector(ensure_diagnostic_delivery_columns(final_adjusted_bldg), diagnostic_output, driver="GPKG")
    final_adjusted_bldg = ensure_final_delivery_columns(final_adjusted_bldg)

    output_gpkg = resolve_writable_path(os.path.join(CONFIG.OUT_DIR, "Pakistan_Building_Fusion_2023_v2.gpkg"))
    write_vector(final_adjusted_bldg, output_gpkg, driver="GPKG")
    logger.info(f"========== Run finished. Main dataset written to {output_gpkg} ==========")
    logger.info(f"========== Diagnostic dataset written to {diagnostic_output} ==========")


if __name__ == "__main__":
    main()




