import logging
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import geopandas as gpd
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


OBM_OUTPUT_COLUMNS = [
    "obm_match_flag",
    "obm_match_method",
    "obm_match_confidence",
    "obm_match_count",
    "obm_id",
    "obm_occupancy_raw",
    "obm_floorspace_raw",
    "obm_height_raw",
    "obm_relation_id",
    "obm_quadkey",
    "obm_last_update",
    "obm_source_id",
]


def _first_existing_column(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    for col in candidates:
        if col in df.columns:
            return col
    return None


def _series_or_none(df: pd.DataFrame, col_name: Optional[str]):
    if col_name is None:
        return pd.Series([None] * len(df), index=df.index, dtype="object")
    return df[col_name]


def _ensure_columns(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    out = gdf.copy()
    for col in OBM_OUTPUT_COLUMNS:
        if col not in out.columns:
            out[col] = None
    out["obm_match_flag"] = out["obm_match_flag"].where(out["obm_match_flag"].notna(), False).astype(bool)
    out["obm_match_count"] = pd.to_numeric(out["obm_match_count"], errors="coerce").fillna(0).astype(int)
    return out


def _prepare_metrics(gdf: gpd.GeoDataFrame) -> pd.DataFrame:
    bounds = gdf.geometry.bounds
    cent = gdf.geometry.centroid
    area = gdf.geometry.area.astype(float)
    width = (bounds["maxx"] - bounds["minx"]).astype(float)
    height = (bounds["maxy"] - bounds["miny"]).astype(float)

    frame = pd.DataFrame(index=gdf.index)
    frame["area_val"] = area
    frame["cx"] = cent.x.astype(float)
    frame["cy"] = cent.y.astype(float)
    frame["width_val"] = width
    frame["height_val"] = height
    frame["exact_key"] = (
        area.round(1).astype(str)
        + "|"
        + cent.x.round(1).astype(str)
        + "|"
        + cent.y.round(1).astype(str)
        + "|"
        + width.round(1).astype(str)
        + "|"
        + height.round(1).astype(str)
    )
    frame["bucket_x"] = np.round(cent.x).astype(int)
    frame["bucket_y"] = np.round(cent.y).astype(int)
    return frame


def _passes_relaxed_filters(src_row: pd.Series, obm_row: pd.Series,
                            centroid_tol_m: float, area_tol_ratio: float,
                            size_tol_ratio: float) -> bool:
    dx = float(src_row["cx"] - obm_row["cx"])
    dy = float(src_row["cy"] - obm_row["cy"])
    if np.hypot(dx, dy) > centroid_tol_m:
        return False

    src_area = max(float(src_row["area_val"]), 1e-9)
    obm_area = max(float(obm_row["area_val"]), 1e-9)
    area_ratio = min(src_area, obm_area) / max(src_area, obm_area)
    if area_ratio < (1.0 - area_tol_ratio):
        return False

    src_w = max(float(src_row["width_val"]), 1e-9)
    obm_w = max(float(obm_row["width_val"]), 1e-9)
    src_h = max(float(src_row["height_val"]), 1e-9)
    obm_h = max(float(obm_row["height_val"]), 1e-9)
    width_ratio = min(src_w, obm_w) / max(src_w, obm_w)
    height_ratio = min(src_h, obm_h) / max(src_h, obm_h)
    return width_ratio >= (1.0 - size_tol_ratio) and height_ratio >= (1.0 - size_tol_ratio)


def attach_obm_attributes(
    buildings_gdf: gpd.GeoDataFrame,
    obm_gdf: gpd.GeoDataFrame,
    source_name: str,
    target_crs: Optional[str] = None,
    centroid_tol_m: float = 1.5,
    area_tol_ratio: float = 0.08,
    size_tol_ratio: float = 0.20,
) -> gpd.GeoDataFrame:
    out = _ensure_columns(buildings_gdf)
    if out.empty or obm_gdf is None or obm_gdf.empty:
        return out

    src_metric = out.to_crs(target_crs) if target_crs and str(out.crs) != str(target_crs) else out.copy()
    obm_metric = obm_gdf.to_crs(src_metric.crs) if str(obm_gdf.crs) != str(src_metric.crs) else obm_gdf.copy()

    src_metrics = _prepare_metrics(src_metric)
    obm_metrics = _prepare_metrics(obm_metric)

    # OBM schema may differ between versions; resolve by aliases and backfill missing.
    col_id = _first_existing_column(obm_metric, ["id", "ID", "fid", "FID", "osm_id", "source_id"])
    col_occ = _first_existing_column(obm_metric, ["occupancy", "Occupancy", "use", "function"])
    col_floor = _first_existing_column(obm_metric, ["floorspace", "floor_area", "FloorSpace", "floorspace_"])
    col_h = _first_existing_column(obm_metric, ["height", "Height", "H_Raster", "building_h"])
    col_rel = _first_existing_column(obm_metric, ["relation_i", "relation_id", "relationid", "rel_id"])
    col_quad = _first_existing_column(obm_metric, ["quadkey", "QuadKey", "qk"])
    col_last = _first_existing_column(obm_metric, ["last_updat", "last_update", "updated_at", "timestamp"])
    col_src = _first_existing_column(obm_metric, ["source_id", "src_id", "source", "src"])

    obm_attrs = pd.DataFrame(index=obm_metric.index)
    obm_attrs["id"] = _series_or_none(obm_metric, col_id)
    obm_attrs["occupancy"] = _series_or_none(obm_metric, col_occ)
    obm_attrs["floorspace"] = _series_or_none(obm_metric, col_floor)
    obm_attrs["height"] = _series_or_none(obm_metric, col_h)
    obm_attrs["relation_i"] = _series_or_none(obm_metric, col_rel)
    obm_attrs["quadkey"] = _series_or_none(obm_metric, col_quad)
    obm_attrs["last_updat"] = _series_or_none(obm_metric, col_last)
    obm_attrs["source_id"] = _series_or_none(obm_metric, col_src)
    obm_frame = pd.concat([obm_attrs, obm_metrics], axis=1)

    key_counts = obm_frame["exact_key"].value_counts()
    unique_exact_keys = set(key_counts[key_counts == 1].index.tolist())
    exact_lookup = obm_frame[obm_frame["exact_key"].isin(unique_exact_keys)].copy()

    src_frame = pd.concat([src_metrics], axis=1)
    exact_join = src_frame.merge(
        exact_lookup.drop(columns=["bucket_x", "bucket_y"]),
        how="left",
        on="exact_key",
        suffixes=("", "_obm")
    )

    exact_matched = exact_join["id"].notna()
    if exact_matched.any():
        matched_idx = exact_join.index[exact_matched]
        out.loc[matched_idx, "obm_match_flag"] = True
        out.loc[matched_idx, "obm_match_method"] = "fingerprint_exact"
        out.loc[matched_idx, "obm_match_confidence"] = "high"
        out.loc[matched_idx, "obm_match_count"] = 1
        out.loc[matched_idx, "obm_id"] = exact_join.loc[matched_idx, "id"].astype(str)
        out.loc[matched_idx, "obm_occupancy_raw"] = exact_join.loc[matched_idx, "occupancy"]
        out.loc[matched_idx, "obm_floorspace_raw"] = exact_join.loc[matched_idx, "floorspace"]
        out.loc[matched_idx, "obm_height_raw"] = exact_join.loc[matched_idx, "height"]
        out.loc[matched_idx, "obm_relation_id"] = exact_join.loc[matched_idx, "relation_i"]
        out.loc[matched_idx, "obm_quadkey"] = exact_join.loc[matched_idx, "quadkey"]
        out.loc[matched_idx, "obm_last_update"] = exact_join.loc[matched_idx, "last_updat"]
        out.loc[matched_idx, "obm_source_id"] = exact_join.loc[matched_idx, "source_id"]

    unresolved = src_frame.index[~exact_matched]
    bucket_lookup: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for idx, row in obm_frame.iterrows():
        bucket_lookup[(int(row["bucket_x"]), int(row["bucket_y"]))].append(idx)

    relaxed_hits = 0
    for idx in unresolved:
        src_row = src_frame.loc[idx]
        candidate_ids: List[int] = []
        bx = int(src_row["bucket_x"])
        by = int(src_row["bucket_y"])
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                candidate_ids.extend(bucket_lookup.get((bx + dx, by + dy), []))
        if not candidate_ids:
            continue

        filtered = []
        for cand_idx in candidate_ids:
            obm_row = obm_frame.loc[cand_idx]
            if _passes_relaxed_filters(src_row, obm_row, centroid_tol_m, area_tol_ratio, size_tol_ratio):
                filtered.append(obm_row)

        if len(filtered) != 1:
            if filtered:
                out.at[idx, "obm_match_count"] = len(filtered)
            continue

        obm_row = filtered[0]
        out.at[idx, "obm_match_flag"] = True
        out.at[idx, "obm_match_method"] = "centroid_area_relaxed"
        out.at[idx, "obm_match_confidence"] = "medium"
        out.at[idx, "obm_match_count"] = 1
        out.at[idx, "obm_id"] = str(obm_row["id"])
        out.at[idx, "obm_occupancy_raw"] = obm_row["occupancy"]
        out.at[idx, "obm_floorspace_raw"] = obm_row["floorspace"]
        out.at[idx, "obm_height_raw"] = obm_row["height"]
        out.at[idx, "obm_relation_id"] = obm_row["relation_i"]
        out.at[idx, "obm_quadkey"] = obm_row["quadkey"]
        out.at[idx, "obm_last_update"] = obm_row["last_updat"]
        out.at[idx, "obm_source_id"] = obm_row["source_id"]
        relaxed_hits += 1

    total_hits = int(out["obm_match_flag"].sum())
    logger.info(
        "    -> [%s] OBM pre-attach matched %d/%d | exact: %d | relaxed: %d",
        source_name, total_hits, len(out), int(exact_matched.sum()), relaxed_hits
    )
    return out
