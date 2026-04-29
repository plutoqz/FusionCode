import logging
import math

import geopandas as gpd
import numpy as np
import rasterio
from joblib import Parallel, delayed
from rasterio.mask import mask
from shapely.affinity import translate
from shapely.geometry import mapping
from shapely.ops import unary_union
from shapely.strtree import STRtree

logger = logging.getLogger(__name__)


def get_utm_epsg(gdf):
    gdf_4326 = gdf.to_crs(epsg=4326)
    bounds = gdf_4326.total_bounds
    lon = (bounds[0] + bounds[2]) / 2
    lat = (bounds[1] + bounds[3]) / 2
    zone = int((lon + 180) / 6) + 1
    return 32600 + zone if lat >= 0 else 32700 + zone


def ensure_utm(gdf):
    if gdf.crs is None:
        raise ValueError("Data has no CRS")
    if gdf.crs.is_geographic:
        utm_crs = gdf.estimate_utm_crs()
        return gdf.to_crs(utm_crs if utm_crs else "EPSG:32643")
    return gdf


def _get_raster_resolution(src):
    return float(max(abs(src.transform.a), abs(src.transform.e)))


def _extract_valid_pixels(masked_band, nodata, positive_only=False):
    if np.ma.isMaskedArray(masked_band):
        values = masked_band.compressed()
    else:
        values = np.asarray(masked_band).ravel()

    if values.size == 0:
        return values

    values = values[~np.isnan(values)]
    if nodata is not None:
        values = values[values != nodata]
    if positive_only:
        values = values[values > 0]
    return values.astype(float, copy=False)


def _sample_single_pixel(src, geom, nodata, positive_only=False):
    sample = next(src.sample([(geom.centroid.x, geom.centroid.y)]), None)
    if sample is None or len(sample) == 0:
        return np.array([], dtype=float)
    value = float(sample[0])
    if nodata is not None and value == nodata:
        return np.array([], dtype=float)
    if math.isnan(value):
        return np.array([], dtype=float)
    if positive_only and value <= 0:
        return np.array([], dtype=float)
    return np.array([value], dtype=float)


def _adaptive_core_geom(geom, pixel_size):
    pixel_area = pixel_size * pixel_size
    if geom is None or geom.is_empty:
        return geom

    if geom.area <= pixel_area * 1.5:
        return geom
    if geom.area <= pixel_area * 6.0:
        erosion = -0.25 * pixel_size
    elif geom.area <= pixel_area * 20.0:
        erosion = -0.50 * pixel_size
    else:
        erosion = -1.00 * pixel_size

    eroded = geom.buffer(erosion)
    return geom if eroded.is_empty else eroded


def _sample_geom_pixels(src, geom, nodata, pixel_size, positive_only=False):
    if geom is None or geom.is_empty:
        return np.array([], dtype=float)

    pixel_area = pixel_size * pixel_size
    if geom.area <= pixel_area * 0.75:
        return _sample_single_pixel(src, geom, nodata, positive_only=positive_only)

    all_touched = geom.area <= pixel_area * 4.0
    out_image, _ = mask(src, [mapping(geom)], crop=True, all_touched=all_touched, filled=False)
    return _extract_valid_pixels(out_image[0], nodata, positive_only=positive_only)


def _sample_height_value(src, geom, nodata, pixel_size):
    try:
        values = _sample_geom_pixels(src, geom, nodata, pixel_size, positive_only=True)
    except Exception:
        return 0.0

    if values.size == 0:
        return 0.0
    return float(np.median(values))


def _probability_features_from_values(values, prob_threshold):
    if values.size == 0:
        return {
            "score": 0.0,
            "avg_prob": 0.0,
            "p90_prob": 0.0,
            "max_prob": 0.0,
            "px_count": 0,
            "support_ratio": 0.0,
        }

    avg_prob = float(np.mean(values))
    p90_prob = float(np.quantile(values, 0.90)) if values.size > 1 else avg_prob
    max_prob = float(np.max(values))
    support_ratio = float(np.mean(values >= prob_threshold))
    px_count = int(values.size)

    if px_count <= 1:
        score = max_prob
    elif px_count <= 4:
        score = 0.50 * support_ratio + 0.30 * p90_prob + 0.20 * avg_prob
    else:
        score = 0.60 * support_ratio + 0.20 * p90_prob + 0.20 * avg_prob

    return {
        "score": round(float(score), 4),
        "avg_prob": round(avg_prob, 4),
        "p90_prob": round(p90_prob, 4),
        "max_prob": round(max_prob, 4),
        "px_count": px_count,
        "support_ratio": round(support_ratio, 4),
    }


def _sample_probability_features(src, geom, nodata, prob_threshold, pixel_size):
    try:
        core_geom = _adaptive_core_geom(geom, pixel_size)
        values = _sample_geom_pixels(src, core_geom, nodata, pixel_size, positive_only=False)
    except Exception:
        values = np.array([], dtype=float)
    return _probability_features_from_values(values, prob_threshold)


def _build_missing_mask(gdf_raster):
    px_count = gdf_raster["core_px_count"]
    score = gdf_raster["core_score"]
    p90_prob = gdf_raster["core_p90_prob"]
    max_prob = gdf_raster["core_max_prob"]
    support_ratio = gdf_raster["core_support_ratio"]

    # No valid pixels means "no reliable raster evidence", not "confirmed missing".
    no_effective_support = px_count <= 0

    single_pixel_missing = (
        (px_count == 1) &
        (max_prob <= 0.03)
    )

    small_building_missing = (
        (px_count >= 2) &
        (px_count <= 4) &
        (score <= 0.03) &
        (max_prob <= 0.05) &
        (support_ratio <= 0.0)
    )

    large_building_missing = (
        (px_count > 4) &
        (score <= 0.05) &
        (max_prob <= 0.08) &
        (p90_prob <= 0.05) &
        (support_ratio <= 0.05)
    )

    missing = (~no_effective_support) & (
        single_pixel_missing |
        small_building_missing |
        large_building_missing
    )
    return missing, no_effective_support


def _process_height_chunk(geoms, raster_path, pixel_size):
    results = []
    try:
        with rasterio.open(raster_path) as src:
            nodata = src.nodata if src.nodata is not None else -9999
            for geom in geoms:
                results.append(_sample_height_value(src, geom, nodata, pixel_size))
    except Exception:
        return [0.0] * len(geoms)
    return results


def extract_height_parallel(gdf, raster_path, n_jobs=-1):
    logger.info(">>> Running height extraction with resolution-aware sampling...")
    original_crs = gdf.crs

    with rasterio.open(raster_path) as src:
        target_crs = src.crs
        pixel_size = _get_raster_resolution(src)

    gdf_raster = gdf.to_crs(target_crs)
    geoms = gdf_raster.geometry.values
    chunk_size = 5000
    chunks = [geoms[i:i + chunk_size] for i in range(0, len(geoms), chunk_size)]
    results = Parallel(n_jobs=n_jobs, backend="loky")(
        delayed(_process_height_chunk)(chunk, raster_path, pixel_size) for chunk in chunks
    )

    extracted_heights = [val for sublist in results for val in sublist]
    gdf_raster["H_Raster"] = extracted_heights
    if "height" not in gdf_raster.columns:
        gdf_raster["height"] = gdf_raster["H_Raster"]

    valid_h = [h for h in extracted_heights if h > 0]
    mean_h = np.mean(valid_h) if valid_h else 0.0
    logger.info(
        "    - [height] valid extraction rate: %.1f%% | median-based mean height: %.2fm | raster cell: %.2fm",
        (len(valid_h) / max(len(gdf_raster), 1)) * 100.0,
        mean_h,
        pixel_size,
    )

    return gdf_raster.to_crs(original_crs) if original_crs is not None else ensure_utm(gdf_raster)


def _process_base_validation_chunk(geoms, raster_path, prob_threshold, pixel_size):
    results = []
    try:
        with rasterio.open(raster_path) as src:
            nodata = src.nodata if src.nodata is not None else -9999
            for geom in geoms:
                results.append(_sample_probability_features(src, geom, nodata, prob_threshold, pixel_size))
    except Exception:
        empty = {
            "score": 0.0,
            "avg_prob": 0.0,
            "p90_prob": 0.0,
            "max_prob": 0.0,
            "px_count": 0,
            "support_ratio": 0.0,
        }
        return [empty.copy() for _ in geoms]
    return results


def _build_shift_offsets(max_shift, pixel_size):
    effective_max_shift = max(float(max_shift), float(pixel_size))
    step = max(float(pixel_size), 0.5)
    values = [0.0]
    current = step
    while current <= effective_max_shift + 1e-9:
        values.extend([-current, current])
        current += step
    return sorted(set(round(v, 6) for v in values))


def _build_exclusion_geometries(geoms, candidate_indices, search_radius, exclusion_buffer):
    if len(candidate_indices) == 0:
        return {}

    tree = STRtree(geoms)
    exclusion_map = {}
    for idx in candidate_indices:
        geom = geoms[idx]
        if geom is None or geom.is_empty:
            exclusion_map[idx] = None
            continue

        query_geom = geom.buffer(search_radius + exclusion_buffer)
        neighbor_idx = tree.query(query_geom, predicate="intersects")
        buffered_neighbors = []
        for neighbor in neighbor_idx:
            if int(neighbor) == int(idx):
                continue
            neighbor_geom = geoms[int(neighbor)]
            if neighbor_geom is None or neighbor_geom.is_empty:
                continue
            buffered_neighbors.append(neighbor_geom.buffer(exclusion_buffer))
        exclusion_map[idx] = unary_union(buffered_neighbors) if buffered_neighbors else None
    return exclusion_map


def _search_best_shift(src, geom, exclusion_geom, nodata, prob_threshold, pixel_size, shift_offsets):
    best = {
        "shift_score": 0.0,
        "shift_avg_prob": 0.0,
        "shift_p90_prob": 0.0,
        "shift_max_prob": 0.0,
        "shift_px_count": 0,
        "shift_support_ratio": 0.0,
        "shift_dx": 0.0,
        "shift_dy": 0.0,
        "shift_distance": 0.0,
    }
    best_rank = -1.0

    for dx in shift_offsets:
        for dy in shift_offsets:
            if dx == 0.0 and dy == 0.0:
                continue

            shifted_geom = translate(geom, xoff=dx, yoff=dy)
            if exclusion_geom is not None and shifted_geom.intersects(exclusion_geom):
                continue

            features = _sample_probability_features(src, shifted_geom, nodata, prob_threshold, pixel_size)
            distance = math.hypot(dx, dy)
            rank_score = features["score"] - 0.03 * (distance / max(pixel_size, 1e-6))
            if rank_score <= best_rank:
                continue

            best_rank = rank_score
            best.update({
                "shift_score": features["score"],
                "shift_avg_prob": features["avg_prob"],
                "shift_p90_prob": features["p90_prob"],
                "shift_max_prob": features["max_prob"],
                "shift_px_count": features["px_count"],
                "shift_support_ratio": features["support_ratio"],
                "shift_dx": round(float(dx), 3),
                "shift_dy": round(float(dy), 3),
                "shift_distance": round(float(distance), 3),
            })

    return best


def _process_shift_chunk(entries, raster_path, prob_threshold, pixel_size, shift_offsets):
    results = []
    try:
        with rasterio.open(raster_path) as src:
            nodata = src.nodata if src.nodata is not None else -9999
            for idx, geom, exclusion_geom in entries:
                results.append((idx, _search_best_shift(
                    src, geom, exclusion_geom, nodata, prob_threshold, pixel_size, shift_offsets
                )))
    except Exception:
        for idx, _, _ in entries:
            results.append((idx, {
                "shift_score": 0.0,
                "shift_avg_prob": 0.0,
                "shift_p90_prob": 0.0,
                "shift_max_prob": 0.0,
                "shift_px_count": 0,
                "shift_support_ratio": 0.0,
                "shift_dx": 0.0,
                "shift_dy": 0.0,
                "shift_distance": 0.0,
            }))
    return results


def validate_existence_parallel(
    gdf,
    raster_path,
    prob_threshold=0.2,
    search_dist_m=4.0,
    height_thresh=2.0,
    n_jobs=-1,
    confirmed_score_threshold=None,
    confirmed_p90_threshold=None,
    confirmed_support_threshold=0.50,
    uncertain_score_threshold=None,
    uncertain_max_threshold=None,
    uncertain_support_threshold=None,
):
    logger.info(">>> Running 2023 presence scoring with resolution-aware core sampling...")
    original_crs = gdf.crs

    with rasterio.open(raster_path) as src:
        target_crs = src.crs
        pixel_size = _get_raster_resolution(src)

    gdf_raster = gdf.to_crs(target_crs).copy()
    geoms = gdf_raster.geometry.values
    chunk_size = 4000
    chunks = [geoms[i:i + chunk_size] for i in range(0, len(geoms), chunk_size)]

    base_results = Parallel(n_jobs=n_jobs, backend="loky")(
        delayed(_process_base_validation_chunk)(chunk, raster_path, prob_threshold, pixel_size) for chunk in chunks
    )
    flat_base = [item for sublist in base_results for item in sublist]

    gdf_raster["core_score"] = [r["score"] for r in flat_base]
    gdf_raster["core_avg_prob"] = [r["avg_prob"] for r in flat_base]
    gdf_raster["core_p90_prob"] = [r["p90_prob"] for r in flat_base]
    gdf_raster["core_max_prob"] = [r["max_prob"] for r in flat_base]
    gdf_raster["core_px_count"] = [r["px_count"] for r in flat_base]
    gdf_raster["core_support_ratio"] = [r["support_ratio"] for r in flat_base]

    confirm_score_threshold = (
        max(0.55, prob_threshold + 0.25)
        if confirmed_score_threshold is None else float(confirmed_score_threshold)
    )
    confirmed_p90_threshold = (
        max(0.45, prob_threshold + 0.15)
        if confirmed_p90_threshold is None else float(confirmed_p90_threshold)
    )
    confirmed_support_threshold = float(confirmed_support_threshold)
    uncertain_score_threshold = (
        max(0.30, prob_threshold + 0.08)
        if uncertain_score_threshold is None else float(uncertain_score_threshold)
    )
    uncertain_max_threshold = (
        max(0.45, prob_threshold + 0.15)
        if uncertain_max_threshold is None else float(uncertain_max_threshold)
    )
    uncertain_support_threshold = (
        max(0.15, prob_threshold * 0.60)
        if uncertain_support_threshold is None else float(uncertain_support_threshold)
    )

    confirmed = (
        (gdf_raster["core_score"] >= confirm_score_threshold) |
        (
            (gdf_raster["core_p90_prob"] >= confirmed_p90_threshold) &
            (gdf_raster["core_support_ratio"] >= confirmed_support_threshold)
        )
    )
    uncertain = (
        (~confirmed) &
        (
            (gdf_raster["core_score"] >= uncertain_score_threshold) |
            (gdf_raster["core_max_prob"] >= uncertain_max_threshold) |
            (
                (gdf_raster["core_support_ratio"] >= uncertain_support_threshold) &
                (gdf_raster["core_px_count"] > 0)
            )
        )
    )
    missing, no_effective_support = _build_missing_mask(gdf_raster)
    missing = (~confirmed) & missing
    residual_uncertain = (~confirmed) & (~missing)

    gdf_raster["wzp_score"] = gdf_raster["core_score"]
    gdf_raster["avg_prob"] = gdf_raster["core_avg_prob"]
    gdf_raster["exist_stat"] = np.select(
        [confirmed, residual_uncertain],
        ["Confirmed", "Uncertain"],
        default="Missing",
    )
    gdf_raster["eligible_for_fusion"] = gdf_raster["exist_stat"] != "Missing"
    gdf_raster["raster_cell_m"] = round(pixel_size, 3)

    logger.info(
        "    - [presence] cell: %.2fm | Confirmed: %d | Uncertain: %d | Missing: %d | NoSupport: %d",
        pixel_size,
        int((gdf_raster["exist_stat"] == "Confirmed").sum()),
        int((gdf_raster["exist_stat"] == "Uncertain").sum()),
        int((gdf_raster["exist_stat"] == "Missing").sum()),
        int(no_effective_support.sum()),
    )

    return gdf_raster.to_crs(original_crs) if original_crs is not None else ensure_utm(gdf_raster)
