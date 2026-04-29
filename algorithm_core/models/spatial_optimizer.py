import os
import logging
import math
import hashlib
import numpy as np
import pandas as pd
import geopandas as gpd
import networkx as nx
import shapely
import warnings

from shapely.geometry import box, LineString, Point
from shapely.ops import unary_union
from shapely.strtree import STRtree
from shapely.affinity import translate, scale
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix
from dataclasses import dataclass
from joblib import Parallel, delayed, parallel_backend

# ==========================================
# 璀﹀憡灞忚斀涓庢棩蹇楅厤缃?
# ==========================================
warnings.filterwarnings("ignore")
warnings.filterwarnings("ignore", message="invalid value encountered in multiply", category=RuntimeWarning)
logger = logging.getLogger(__name__)


# ==========================================
# 0. 鎬诲紑鍏充笌閰嶇疆涓績
# ==========================================
@dataclass
class OptConfig:
    global_max_shift: float = 4.0
    global_area_change_limit: float = 0.10

    simplify_tol: float = 0.3
    cluster_tol: float = 2.0
    snap_tol: float = 0.5
    cpc_threshold: int = 5
    sinuosity_limit: float = 1.05
    pr_threshold: float = 0.20
    buffer_limit: float = 8.0
    shift_step: float = 0.5

    neighbor_search_radius: float = 30.0
    neighbor_max_k: int = 0
    neighbor_area_ratio_max: float = 0.0
    neighbor_weight_mode: str = 'inverse_distance'
    neighbor_distance_weight_power: float = 1.0
    neighbor_area_weight_power: float = 0.0
    neighbor_road_separation_buffer: float = 0.0
    overlap_delete_threshold: float = 0.75
    overlap_min_area: float = 0.0

    road_buffer_width: float = 0.1
    phantom_lpr_threshold: float = 0.15
    phantom_weight_discount: float = 0.1
    max_tolerable_depth: float = 2.5
    max_crowd_ratio: float = 0.15

    w_overlap: float = 2797.45
    w_neighbor_barrier: float = 98.97
    w_road_expulsion: float = 4267.96
    w_road_barrier: float = 6000.0
    buffer_zone: float = 0.32
    w_scale_multiplier: float = 1.08
    road_conflict_road_expulsion_multiplier: float = 1.8
    road_conflict_road_barrier_multiplier: float = 1.5
    road_conflict_neighbor_multiplier: float = 0.5
    road_conflict_small_overlap_multiplier: float = 0.5
    road_conflict_small_overlap_area: float = 0.5

    k_penalty_steepness: float = 5.0
    k_strain_hardening: float = 15.0

    max_translate: float = 20.0
    min_scale: float = 0.85
    max_scale: float = 1.00
    jitter_mag: float = 0.05

    relax_phase1_barrier_ratio: float = 0.2
    relax_phase1_overlap_ratio: float = 1.5
    relax_phase3_barrier_ratio: float = 5.0
    relax_phase3_overlap_ratio: float = 0.2

    max_nfev: int = 30
    ftol: float = 1e-3
    n_jobs: int = -1
    max_outer_iterations: int = 3
    w_prior: float = 2.0
    w_neighbor_spring: float = 1.0
    w_anchor_spring_translate: float = 1000.0
    w_anchor_spring_scale: float = 1000.0
    enable_primary_anchors: bool = True
    enable_safe_anchor_lock: bool = True
    reject_iteration_on_conflict_regression: bool = True
    random_seed: int = 20260322
    blas_threads: int = 1
    parallel_component_min_nodes: int = 1
    tail_conflict_max_area: float = 2.0
    tail_translate_limit: float = 1.0
    tail_min_scale: float = 0.92
    tail_max_scale: float = 1.00
    tail_max_iterations: int = 3
    tail_area_change_limit_pct: float = 0.03
    tail_area_change_step_pct: float = 0.005
    tail_pair_base_penalty: float = 3500.0
    tail_pair_area_penalty: float = 1200.0
    tail_static_collision_penalty: float = 9000.0
    tail_prior_translate_penalty: float = 0.8
    tail_prior_scale_penalty: float = 1.2
    tail_near_miss_buffer: float = 0.08
    tail_component_buffer: float = 1.5


CONFIG = OptConfig()


# ==========================================
# 1. 鍑犱綍杈呭姪鍑芥暟
# ==========================================
def get_mbr_angle(geom):
    try:
        if not geom.is_valid: geom = geom.buffer(0)
        mbr = geom.minimum_rotated_rectangle
        x, y = mbr.exterior.coords.xy
        dx, dy = [x[1] - x[0], x[2] - x[1]], [y[1] - y[0], y[2] - y[1]]
        idx = 0 if (dx[0] ** 2 + dy[0] ** 2) >= (dx[1] ** 2 + dy[1] ** 2) else 1
        return math.degrees(math.atan2(dy[idx], dx[idx])) % 180
    except:
        return 0.0


def get_dynamic_proxy(geom, target_max_vertices=20):
    try:
        if not geom.is_valid: geom = geom.buffer(0)
        if geom.geom_type != 'Polygon':
            if hasattr(geom, 'geoms') and len(geom.geoms) > 0:
                geom = max(geom.geoms, key=lambda a: a.area)
            else:
                return geom.minimum_rotated_rectangle
        if len(geom.exterior.coords) - 1 <= target_max_vertices: return geom
        obb = geom.minimum_rotated_rectangle
        if (geom.area / (obb.area + 1e-9)) >= 0.85: return obb
        for tol in [0.2, 0.5, 1.0, 2.0, 3.0]:
            simplified = geom.simplify(tol, preserve_topology=True)
            if simplified.geom_type == 'Polygon' and len(simplified.exterior.coords) - 1 <= target_max_vertices:
                return simplified
        simplified = geom.simplify(3.0, preserve_topology=True)
        return simplified if simplified.geom_type == 'Polygon' else obb
    except:
        return geom.minimum_rotated_rectangle


def get_line_angle(line):
    try:
        if line.geom_type == 'MultiLineString':
            line = max(line.geoms, key=lambda g: g.length)
        coords = list(line.coords)
        dx = coords[-1][0] - coords[0][0]
        dy = coords[-1][1] - coords[0][1]
        return math.degrees(math.atan2(dy, dx)) % 180
    except:
        return 0.0


def _get_overlap_pairs_with_area(gdf):
    geoms, idx_array = gdf.geometry.values, gdf.index.values
    if len(geoms) < 2:
        return {}
    tree = STRtree(geoms)
    left_idx, right_idx = tree.query(geoms, predicate='intersects')
    mask = left_idx < right_idx
    left_idx, right_idx = left_idx[mask], right_idx[mask]
    overlaps = {}
    if len(left_idx) == 0:
        return overlaps
    try:
        inter_geoms = shapely.intersection(geoms[left_idx], geoms[right_idx])
        inter_areas = np.nan_to_num(shapely.area(inter_geoms), nan=0.0, posinf=0.0, neginf=0.0)
        keep_mask = inter_areas > 0.01
        for i, j, ia in zip(left_idx[keep_mask], right_idx[keep_mask], inter_areas[keep_mask]):
            overlaps[tuple(sorted([idx_array[i], idx_array[j]]))] = float(ia)
    except Exception:
        for i, j in zip(left_idx, right_idx):
            try:
                ia = geoms[i].intersection(geoms[j]).area
                if ia > 0.01:
                    overlaps[tuple(sorted([idx_array[i], idx_array[j]]))] = ia
            except Exception:
                pass
    return overlaps


def _summarize_conflict_transition(gdf_before, gdf_after):
    overlaps_before = _get_overlap_pairs_with_area(gdf_before)
    overlaps_after = _get_overlap_pairs_with_area(gdf_after)
    pairs_before = set(overlaps_before.keys())
    pairs_after = set(overlaps_after.keys())
    resolved_pairs = pairs_before - pairs_after
    new_pairs = pairs_after - pairs_before
    return {
        "initial_pairs": int(len(pairs_before)),
        "final_pairs": int(len(pairs_after)),
        "resolved_pairs": int(len(resolved_pairs)),
        "new_pairs": int(len(new_pairs)),
        "net_gain_pairs": int(len(resolved_pairs) - len(new_pairs)),
        "new_to_resolved_ratio": float(len(new_pairs) / max(len(resolved_pairs), 1)),
    }


def _normalize_pair_token(value):
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value)
    return str(value)


def _pair_record(pair, area_before, area_after):
    a, b = pair
    area_before = float(area_before)
    area_after = float(area_after)
    return {
        "pair_id": f"{_normalize_pair_token(a)}|{_normalize_pair_token(b)}",
        "id_a": _normalize_pair_token(a),
        "id_b": _normalize_pair_token(b),
        "area_before_m2": area_before,
        "area_after_m2": area_after,
        "area_relieved_m2": float(max(area_before - area_after, 0.0)),
        "area_created_m2": float(max(area_after - area_before, 0.0)),
    }


def _build_conflict_pair_details(overlaps_before, overlaps_after):
    pairs_before = set(overlaps_before.keys())
    pairs_after = set(overlaps_after.keys())

    resolved_records = []
    for pair in sorted(pairs_before - pairs_after, key=lambda p: overlaps_before[p], reverse=True):
        resolved_records.append(_pair_record(pair, overlaps_before[pair], 0.0))

    reduced_records = []
    for pair in sorted(pairs_before & pairs_after, key=lambda p: overlaps_before[p] - overlaps_after[p], reverse=True):
        before = overlaps_before[pair]
        after = overlaps_after[pair]
        if after < before - 0.05:
            reduced_records.append(_pair_record(pair, before, after))

    new_records = []
    for pair in sorted(pairs_after - pairs_before, key=lambda p: overlaps_after[p], reverse=True):
        new_records.append(_pair_record(pair, 0.0, overlaps_after[pair]))

    return {
        "resolved_pairs": resolved_records,
        "reduced_pairs": reduced_records,
        "new_pairs": new_records,
    }


def summarize_conflict_pairs(gdf):
    overlaps = _get_overlap_pairs_with_area(gdf)
    return {
        "pair_count": int(len(overlaps)),
        "overlap_area_m2": float(sum(overlaps.values())),
    }


def stable_node_jitter(node_id):
    token = f"{CONFIG.random_seed}:{node_id}".encode("utf-8")
    digest = hashlib.blake2b(token, digest_size=8).digest()
    u = int.from_bytes(digest, byteorder="little", signed=False) / float(2 ** 64)
    return (u * 2.0 - 1.0) * float(CONFIG.jitter_mag)


def get_sinuosity(line):
    try:
        if line.geom_type == 'MultiLineString':
            line = max(line.geoms, key=lambda g: g.length)
        coords = list(line.coords)
        straight_dist = Point(coords[0]).distance(Point(coords[-1]))
        if straight_dist == 0: return float('inf')
        return line.length / straight_dist
    except:
        return float('inf')


# ==========================================
# 2. 璺綉棰勫鐞嗕笌闆舵柇鐐瑰榻?
# ==========================================
def optimize_road_topology(gdf_road_raw, gdf_bldg):
    if gdf_road_raw is None or gdf_road_raw.empty: return None
    logger.info(">>> [Phase 0] Starting road topology preprocessing and topology cleanup...")

    gdf_road = gdf_road_raw.copy()
    if gdf_road.crs != gdf_bldg.crs: gdf_road = gdf_road.to_crs(gdf_bldg.crs)
    gdf_road['geometry'] = gdf_road.geometry.make_valid()
    gdf_road = gdf_road.explode(index_parts=False).reset_index(drop=True)

    def strict_round(c):
        return (round(c[0], 2), round(c[1], 2))

    vertex_line_counts = {}
    for geom in gdf_road.geometry:
        if geom.geom_type != 'LineString': continue
        unique_coords = set(strict_round(c) for c in geom.coords)
        for c in unique_coords:
            vertex_line_counts[c] = vertex_line_counts.get(c, 0) + 1

    control_points = set()
    for geom in gdf_road.geometry:
        if geom.geom_type == 'LineString':
            control_points.add(strict_round(geom.coords[0]))
            control_points.add(strict_round(geom.coords[-1]))
    for rc, count in vertex_line_counts.items():
        if count > 1: control_points.add(rc)

    bldg_geoms = gdf_bldg.geometry.values
    bldg_tree = STRtree(bldg_geoms)
    road_shifts = {}
    fine_step = max(float(CONFIG.shift_step), 1e-6)
    coarse_step = max(fine_step * 4.0, 2.0)

    def evaluate_shift_score(line_geom, local_buildings, shift_dist, vx, vy):
        try:
            test_geom = shapely.affinity.translate(
                line_geom,
                xoff=float(shift_dist * vx),
                yoff=float(shift_dist * vy),
            )
            if test_geom is None or test_geom.is_empty:
                return None

            collision_len = 0.0
            for bg in local_buildings:
                inter = test_geom.intersection(bg)
                if inter.is_empty:
                    continue
                collision_len += inter.length

            return collision_len + 0.1 * abs(shift_dist)
        except Exception:
            return None

    for idx, road_row in gdf_road.iterrows():
        orig_geom = road_row.geometry
        if orig_geom.geom_type != 'LineString' or orig_geom.length < 10.0 or get_sinuosity(
                orig_geom) > CONFIG.sinuosity_limit:
            road_shifts[idx] = (0.0, 0.0, 0.0)
            continue

        hit_idx = bldg_tree.query(orig_geom, predicate='intersects')
        if len(hit_idx) < CONFIG.cpc_threshold:
            road_shifts[idx] = (0.0, 0.0, 0.0)
            continue

        orig_collision_len = 0.0
        for i in hit_idx:
            inter = orig_geom.intersection(bldg_geoms[i])
            if inter.is_empty:
                continue
            orig_collision_len += inter.length
        if orig_collision_len / orig_geom.length < CONFIG.pr_threshold:
            road_shifts[idx] = (0.0, 0.0, 0.0)
            continue

        local_bldgs = [bldg_geoms[i] for i in
                       bldg_tree.query(orig_geom.buffer(CONFIG.buffer_limit + 2.0), predicate='intersects')]
        normal_angle = math.radians(get_line_angle(orig_geom) + 90.0)
        vx, vy = float(math.cos(normal_angle)), float(math.sin(normal_angle))

        best_shift, min_score = 0.0, float('inf')
        coarse_candidates = [
            float(d) for d in np.arange(-CONFIG.buffer_limit, CONFIG.buffer_limit + coarse_step, coarse_step)
            if abs(d) >= 1e-3
        ]
        for d in coarse_candidates:
            score = evaluate_shift_score(orig_geom, local_bldgs, d, vx, vy)
            if score is None:
                continue
            if score < min_score:
                min_score = score
                best_shift = float(d)

        if math.isfinite(min_score):
            fine_min = max(-CONFIG.buffer_limit, best_shift - coarse_step)
            fine_max = min(CONFIG.buffer_limit, best_shift + coarse_step)
            fine_candidates = [
                float(d) for d in np.arange(fine_min, fine_max + fine_step, fine_step)
                if abs(d) >= 1e-3
            ]
            for d in fine_candidates:
                score = evaluate_shift_score(orig_geom, local_bldgs, d, vx, vy)
                if score is None:
                    continue
                if score < min_score:
                    min_score = score
                    best_shift = float(d)

        reduction = orig_collision_len - min_score
        if abs(best_shift) > 0.1 and reduction > 0:
            road_shifts[idx] = (best_shift * vx, best_shift * vy, reduction)
        else:
            road_shifts[idx] = (0.0, 0.0, 0.0)

    cp_votes = {rc: [] for rc in control_points}
    for idx, row in gdf_road.iterrows():
        geom = row.geometry
        if geom.geom_type != 'LineString': continue
        dx, dy, score = road_shifts[idx]
        for c in geom.coords:
            rc = strict_round(c)
            if rc in cp_votes: cp_votes[rc].append((dx, dy, score))

    cp_consensus = {}
    for rc, votes in cp_votes.items():
        max_score = max((v[2] for v in votes), default=0.0)
        if max_score > 0:
            best_votes = [v for v in votes if v[2] >= max_score * 0.95]
            avg_dx = sum(v[0] for v in best_votes) / len(best_votes)
            avg_dy = sum(v[1] for v in best_votes) / len(best_votes)
            cp_consensus[rc] = (avg_dx, avg_dy)
        else:
            cp_consensus[rc] = (0.0, 0.0)

    shifted_count = 0
    for idx, row in gdf_road.iterrows():
        geom = row.geometry
        if geom.geom_type != 'LineString': continue

        coords = list(geom.coords)
        new_coords = list(coords)
        moved = False

        for i, c in enumerate(coords):
            rc = strict_round(c)
            if rc in cp_consensus:
                dx, dy = cp_consensus[rc]
                if abs(dx) > 0.01 or abs(dy) > 0.01:
                    new_coords[i] = (coords[i][0] + dx, coords[i][1] + dy)
                    moved = True

        if moved:
            cp_indices = [i for i, c in enumerate(coords) if strict_round(c) in control_points]
            if len(cp_indices) >= 2:
                for i in range(len(cp_indices) - 1):
                    start_idx, end_idx = cp_indices[i], cp_indices[i + 1]
                    dx_start, dy_start = cp_consensus[strict_round(coords[start_idx])]
                    dx_end, dy_end = cp_consensus[strict_round(coords[end_idx])]

                    if end_idx - start_idx > 1:
                        segment_len = sum(
                            math.hypot(coords[k][0] - coords[k - 1][0], coords[k][1] - coords[k - 1][1]) for k in
                            range(start_idx + 1, end_idx + 1))
                        curr_len = 0.0
                        for k in range(start_idx + 1, end_idx):
                            curr_len += math.hypot(coords[k][0] - coords[k - 1][0], coords[k][1] - coords[k - 1][1])
                            ratio = curr_len / segment_len if segment_len > 0 else 0.5
                            ix = dx_start + (dx_end - dx_start) * ratio
                            iy = dy_start + (dy_end - dy_start) * ratio
                            new_coords[k] = (coords[k][0] + ix, coords[k][1] + iy)

            gdf_road.at[idx, 'geometry'] = LineString(new_coords)
            shifted_count += 1

    return gdf_road


def preprocess_road_network(gdf_road_raw, gdf_bldg):
    if gdf_road_raw is None or gdf_road_raw.empty: return None
    gdf_road = gdf_road_raw.copy()
    if gdf_road.crs != gdf_bldg.crs: gdf_road = gdf_road.to_crs(gdf_bldg.crs)
    gdf_road['geometry'] = gdf_road.geometry.make_valid()
    try:
        gdf_road = gdf_road.explode(index_parts=False).reset_index(drop=True)
    except TypeError:
        gdf_road = gdf_road.explode().reset_index(drop=True)

    # 銆怴6.9 淇銆戜繚鐣欏師濮嬬嚎娈碉紝鐢ㄤ簬鎻愪緵鏋佸叾绮惧噯鐨勬帓鏂ュ悜閲忔柟鍚?
    gdf_road['centerline'] = gdf_road.geometry

    bldg_tree = STRtree(gdf_bldg.geometry.values)
    gdf_road['weight_discount'] = 1.0

    for idx, road_row in gdf_road.iterrows():
        centerline = road_row.geometry
        if centerline.geom_type not in ['LineString', 'MultiLineString']: continue

        intersecting_bldg_idx = bldg_tree.query(centerline, predicate='intersects')
        if len(intersecting_bldg_idx) > 0:
            deep_piercing_length = 0.0
            for b_geom in gdf_bldg.geometry.values[intersecting_bldg_idx]:
                pierced_geom = centerline.intersection(b_geom)
                if pierced_geom.is_empty: continue

                # ========================================================
                # 銆愬畬缇庝慨澶嶃€戯細瀹夊叏鎻愬彇鐩镐氦绾挎锛屽拷鐣?Point 鎿﹁竟鐩插尯
                # ========================================================
                if pierced_geom.geom_type == 'LineString':
                    lines = [pierced_geom]
                elif hasattr(pierced_geom, 'geoms'):
                    lines = [g for g in pierced_geom.geoms if g.geom_type == 'LineString']
                else:
                    lines = []  # 閬囧埌 Point 绛夐浂缁村嚑浣曚綋锛岀洿鎺ュ拷鐣ワ紝涓嶅弬涓庨暱搴﹁绠?

                for line_seg in lines:
                    if line_seg.geom_type != 'LineString': continue
                    if line_seg.centroid.distance(b_geom.boundary) > CONFIG.max_tolerable_depth:
                        deep_piercing_length += line_seg.length

            deep_lpr = deep_piercing_length / (centerline.length + 1e-9)
            if deep_lpr > CONFIG.phantom_lpr_threshold:
                gdf_road.at[idx, 'weight_discount'] = CONFIG.phantom_weight_discount

    gdf_road['geometry'] = gdf_road.geometry.buffer(CONFIG.road_buffer_width)
    return gdf_road


# ==========================================
# 3. 鏋勫缓绌洪棿绾︽潫寮曞姏鍥剧綉缁?
# ==========================================
def build_constraint_graph(gdf_bldg, gdf_road=None):
    G = nx.Graph()
    if gdf_bldg is None:
        return G, gpd.GeoDataFrame()

    gdf_bldg = gdf_bldg.copy()
    if gdf_bldg.empty:
        gdf_bldg['is_anchor'] = pd.Series(dtype=bool)
        gdf_bldg['anchor_tier'] = pd.Series(dtype=str)
        gdf_bldg['priority_val'] = pd.Series(dtype=float)
        gdf_bldg['c_status'] = pd.Series(dtype=str)
        return G, gdf_bldg

    gdf_bldg['cx'], gdf_bldg['cy'] = gdf_bldg.geometry.centroid.x, gdf_bldg.geometry.centroid.y
    gdf_bldg['area'] = gdf_bldg.geometry.area
    gdf_bldg['perimeter'] = gdf_bldg.geometry.length

    gdf_bldg['complexity'] = (gdf_bldg['perimeter'] ** 2) / (4 * np.pi * gdf_bldg['area'] + 1e-9)
    median_area = gdf_bldg['area'].median() + 1e-9

    is_toll = gdf_bldg['is_toll'].astype(str).eq('Yes') if 'is_toll' in gdf_bldg.columns else pd.Series(False, index=gdf_bldg.index)
    history_anchor = gdf_bldg['history_anchor'].fillna(False).astype(bool) if 'history_anchor' in gdf_bldg.columns else pd.Series(False, index=gdf_bldg.index)
    match_rel = gdf_bldg['match_rel'].astype(str) if 'match_rel' in gdf_bldg.columns else pd.Series('', index=gdf_bldg.index, dtype='object')
    if CONFIG.enable_primary_anchors:
        primary_anchor = history_anchor | match_rel.isin(['1:1', '1:1(R)'])
    else:
        primary_anchor = pd.Series(False, index=gdf_bldg.index)
    is_high_pri = primary_anchor | is_toll
    gdf_bldg['is_anchor'] = is_high_pri
    gdf_bldg['anchor_tier'] = np.where(is_toll, 'hard', np.where(is_high_pri, 'soft', 'free'))

    gdf_bldg['priority_val'] = np.where(
        is_toll,
        100000.0,
        np.where(
            is_high_pri,
            1000.0,
            np.sqrt(gdf_bldg['area'] / median_area) * gdf_bldg['complexity'],
        )
    )

    gdf_bldg['c_status'] = 'Safe'

    road_geoms, road_centerlines, road_tree, road_discounts = [], [], None, []
    if gdf_road is not None and not gdf_road.empty:
        road_geoms = gdf_road.geometry.values
        road_centerlines = gdf_road['centerline'].values
        road_discounts = gdf_road['weight_discount'].values
        road_tree = STRtree(road_geoms)

    geoms = gdf_bldg.geometry.values
    tree = STRtree(geoms)
    left_idx, right_idx = tree.query(geoms, predicate='intersects')
    mask = left_idx < right_idx
    left_idx, right_idx = left_idx[mask], right_idx[mask]

    drop_indices, overlap_edges_list = set(), []
    area_array = np.asarray(gdf_bldg['area'].values, dtype=float)
    # Make a writable copy because toll handling may temporarily raise priorities.
    pri_array = np.array(gdf_bldg['priority_val'].values, dtype=float, copy=True)

    for i, j in zip(left_idx, right_idx):
        if i in drop_indices or j in drop_indices:
            continue
        try:
            inter = geoms[i].intersection(geoms[j])
            if inter.is_empty:
                continue
            inter_area = inter.area
        except Exception:
            continue

        min_area = min(area_array[i], area_array[j])
        if min_area > 0 and (inter_area / min_area) > CONFIG.overlap_delete_threshold:
            if is_toll.iloc[i]:
                pri_array[i] = 100000.0
            if is_toll.iloc[j]:
                pri_array[j] = 100000.0
            drop_indices.add(j if pri_array[i] >= pri_array[j] else i)
        elif inter_area > CONFIG.overlap_min_area:
            overlap_edges_list.append((i, j, inter_area))

    if drop_indices:
        gdf_bldg.loc[list(drop_indices), 'c_status'] = 'Deleted'

    overlap_edges_set = set()
    for u, v, _ in overlap_edges_list:
        if u not in drop_indices and v not in drop_indices:
            gdf_bldg.loc[[u, v], 'c_status'] = 'Conflict'
            overlap_edges_set.update([(u, v), (v, u)])

    valid_indices = [idx for idx in gdf_bldg.index if idx not in drop_indices]
    if len(valid_indices) == 0:
        return G, gdf_bldg

    for idx in valid_indices:
        row = gdf_bldg.loc[idx]
        G.add_node(
            idx,
            geom=row.geometry,
            cx=row['cx'],
            cy=row['cy'],
            area=row['area'],
            is_anchor=row['is_anchor'],
            priority=row['priority_val'],
            c_status=row['c_status'],
            is_toll=row.get('is_toll', 'No'),
            anchor_tier=row.get('anchor_tier', 'free'),
            final_ds=row.get('final_ds', 1.0),
            total_dx=row.get('total_dx', 0.0),
            total_dy=row.get('total_dy', 0.0),
            road_expulsion=[],
            road_barrier=[],
            road_conflict_ratio=0.0,
            road_expulsion_multiplier=1.0,
            road_barrier_multiplier=1.0,
            neighbor_multiplier=1.0,
        )

    valid_bldg_geoms = gdf_bldg.loc[valid_indices, 'geometry'].values
    valid_bldg_tree = STRtree(valid_bldg_geoms)
    if road_tree is not None and len(valid_bldg_geoms) > 0:
        b_idx_query, r_idx_query = road_tree.query(
            shapely.buffer(valid_bldg_geoms, CONFIG.neighbor_search_radius), predicate='intersects'
        )

        for b_idx_mapped, r_idx in zip(b_idx_query, r_idx_query):
            real_b_idx = valid_indices[b_idx_mapped]
            if G.nodes[real_b_idx]['is_toll'] == 'Yes':
                continue

            b_geom = valid_bldg_geoms[b_idx_mapped]
            r_geom, r_discount = road_geoms[r_idx], road_discounts[r_idx]
            c_line = road_centerlines[r_idx]

            try:
                if b_geom.intersects(r_geom):
                    nearest_pt_on_line = shapely.ops.nearest_points(c_line, b_geom.centroid)[0]
                    gx, gy = b_geom.centroid.x - nearest_pt_on_line.x, b_geom.centroid.y - nearest_pt_on_line.y
                    norm_g = math.hypot(gx, gy)
                    if norm_g < 1e-5:
                        gx, gy, norm_g = 1e-5, 1e-5, 1.0
                    gx_norm, gy_norm = gx / norm_g, gy / norm_g

                    pierced_geom = b_geom.intersection(r_geom)
                    road_overlap_area = float(pierced_geom.area) if not pierced_geom.is_empty else 0.0
                    road_conflict_ratio = road_overlap_area / (float(b_geom.area) + 1e-9)
                    if road_conflict_ratio > G.nodes[real_b_idx].get('road_conflict_ratio', 0.0):
                        G.nodes[real_b_idx]['road_conflict_ratio'] = road_conflict_ratio
                    if road_conflict_ratio > 0.0:
                        G.nodes[real_b_idx]['road_expulsion_multiplier'] = max(
                            G.nodes[real_b_idx].get('road_expulsion_multiplier', 1.0),
                            float(CONFIG.road_conflict_road_expulsion_multiplier),
                        )
                        G.nodes[real_b_idx]['road_barrier_multiplier'] = max(
                            G.nodes[real_b_idx].get('road_barrier_multiplier', 1.0),
                            float(CONFIG.road_conflict_road_barrier_multiplier),
                        )
                        G.nodes[real_b_idx]['neighbor_multiplier'] = min(
                            G.nodes[real_b_idx].get('neighbor_multiplier', 1.0),
                            float(CONFIG.road_conflict_neighbor_multiplier),
                        )
                    lines = [pierced_geom] if pierced_geom.geom_type in ['LineString', 'MultiLineString'] else []
                    if hasattr(pierced_geom, 'geoms'):
                        lines = [g for g in pierced_geom.geoms if g.geom_type == 'LineString']
                    max_pierce_depth = max(
                        [seg.centroid.distance(b_geom.boundary) for seg in lines if seg.length >= 0.01], default=0.0
                    )

                    if max_pierce_depth > CONFIG.max_tolerable_depth:
                        b_buffer = b_geom.buffer(max_pierce_depth * 1.2)
                        neighbors_idx = valid_bldg_tree.query(b_buffer, predicate='intersects')
                        occupied_area = sum(
                            b_buffer.intersection(valid_bldg_geoms[n]).area for n in neighbors_idx if n != b_idx_mapped
                        )
                        if (occupied_area / (b_buffer.area - b_geom.area + 1e-9)) <= CONFIG.max_crowd_ratio:
                            G.nodes[real_b_idx]['road_expulsion'].append(
                                {
                                    'geom': r_geom,
                                    'gx': gx_norm,
                                    'gy': gy_norm,
                                    'discount': r_discount * G.nodes[real_b_idx].get('road_expulsion_multiplier', 1.0),
                                }
                            )
                            G.nodes[real_b_idx]['c_status'] = 'Conflict'
                    else:
                        G.nodes[real_b_idx]['road_expulsion'].append(
                            {
                                'geom': r_geom,
                                'gx': gx_norm,
                                'gy': gy_norm,
                                'discount': r_discount * G.nodes[real_b_idx].get('road_expulsion_multiplier', 1.0),
                            }
                        )
                        G.nodes[real_b_idx]['c_status'] = 'Conflict'
                else:
                    dist = b_geom.distance(r_geom)
                    G.nodes[real_b_idx]['road_barrier'].append({'geom': r_geom, 'orig_dist': dist, 'discount': r_discount})
            except Exception:
                pass

        for node_id in G.nodes:
            barrier_multiplier = G.nodes[node_id].get('road_barrier_multiplier', 1.0)
            if barrier_multiplier != 1.0:
                for item in G.nodes[node_id]['road_barrier']:
                    item['discount'] *= barrier_multiplier

    for u, v, weight in overlap_edges_list:
        if u not in drop_indices and v not in drop_indices:
            overlap_multiplier = 1.0
            if (
                weight < CONFIG.road_conflict_small_overlap_area
                and (
                    G.nodes[u].get('road_conflict_ratio', 0.0) > 0.0
                    or G.nodes[v].get('road_conflict_ratio', 0.0) > 0.0
                )
            ):
                overlap_multiplier = float(CONFIG.road_conflict_small_overlap_multiplier)
            G.add_edge(u, v, edge_type='overlap', weight=weight, overlap_multiplier=overlap_multiplier)

    if len(valid_bldg_geoms) == 0:
        return G, gdf_bldg

    n_left, n_right = tree.query(shapely.buffer(valid_bldg_geoms, CONFIG.neighbor_search_radius), predicate='intersects')
    mask_n = n_left < n_right
    valid_idx_map = {i: idx for i, idx in enumerate(valid_indices)}
    enhanced_neighbor_mode = any([
        int(CONFIG.neighbor_max_k) > 0,
        float(CONFIG.neighbor_area_ratio_max) > 0.0,
        str(CONFIG.neighbor_weight_mode) != 'inverse_distance',
        float(CONFIG.neighbor_road_separation_buffer) > 0.0,
    ])

    if not enhanced_neighbor_mode:
        for i, j in zip(n_left[mask_n], n_right[mask_n]):
            u, v = valid_idx_map.get(i), valid_idx_map.get(j)
            if u is None or v is None:
                continue
            if (u, v) not in overlap_edges_set:
                dist = geoms[u].distance(geoms[v])
                if dist <= CONFIG.neighbor_search_radius:
                    if road_tree is not None and len(
                        road_tree.query(shapely.LineString([geoms[u].centroid, geoms[v].centroid]), predicate='intersects')
                    ) > 0:
                        continue
                    neighbor_multiplier = min(
                        G.nodes[u].get('neighbor_multiplier', 1.0),
                        G.nodes[v].get('neighbor_multiplier', 1.0),
                    )
                    G.add_edge(u, v, edge_type='neighbor', orig_dist=dist, weight=(1.0 / (dist + 1.0)) * neighbor_multiplier)
        return G, gdf_bldg

    neighbor_candidates = {idx: [] for idx in valid_indices}
    for i, j in zip(n_left[mask_n], n_right[mask_n]):
        u, v = valid_idx_map.get(i), valid_idx_map.get(j)
        if u is None or v is None or (u, v) in overlap_edges_set:
            continue

        dist = geoms[u].distance(geoms[v])
        if dist > CONFIG.neighbor_search_radius:
            continue

        area_ratio = max(area_array[u], area_array[v]) / (min(area_array[u], area_array[v]) + 1e-9)
        if CONFIG.neighbor_area_ratio_max > 0.0 and area_ratio > CONFIG.neighbor_area_ratio_max:
            continue

        if road_tree is not None:
            connector = shapely.LineString([geoms[u].centroid, geoms[v].centroid])
            road_test_geom = connector
            if CONFIG.neighbor_road_separation_buffer > 0.0:
                road_test_geom = connector.buffer(CONFIG.neighbor_road_separation_buffer, cap_style=2)
            if len(road_tree.query(road_test_geom, predicate='intersects')) > 0:
                continue

        if str(CONFIG.neighbor_weight_mode) == 'graded':
            dist_decay = max(1e-3, 1.0 - (dist / (CONFIG.neighbor_search_radius + 1e-9)))
            distance_factor = dist_decay ** max(float(CONFIG.neighbor_distance_weight_power), 1e-6)
            area_factor = 1.0 / (area_ratio ** max(float(CONFIG.neighbor_area_weight_power), 0.0))
            weight = distance_factor * area_factor
        else:
            weight = 1.0 / (dist + 1.0)
        weight *= min(
            G.nodes[u].get('neighbor_multiplier', 1.0),
            G.nodes[v].get('neighbor_multiplier', 1.0),
        )

        neighbor_candidates[u].append((v, dist, weight))
        neighbor_candidates[v].append((u, dist, weight))

    selected_edges = {}
    max_k = int(CONFIG.neighbor_max_k)
    if max_k > 0:
        for u, candidates in neighbor_candidates.items():
            candidates = sorted(candidates, key=lambda item: (item[1], item[0]))
            for v, dist, weight in candidates[:max_k]:
                edge_key = (u, v) if u < v else (v, u)
                existing = selected_edges.get(edge_key)
                if existing is None or dist < existing['orig_dist']:
                    selected_edges[edge_key] = {'orig_dist': dist, 'weight': weight}
    else:
        for u, candidates in neighbor_candidates.items():
            for v, dist, weight in candidates:
                edge_key = (u, v) if u < v else (v, u)
                existing = selected_edges.get(edge_key)
                if existing is None or dist < existing['orig_dist']:
                    selected_edges[edge_key] = {'orig_dist': dist, 'weight': weight}

    for (u, v), edge_attr in selected_edges.items():
        G.add_edge(u, v, edge_type='neighbor', **edge_attr)
    return G, gdf_bldg


# ==========================================
# 4. [V6.9 鑳介噺鑰﹀悎鏅鸿兘寮曟搸鏍稿績绠楁硶]
# ==========================================
def _optimize_single_component(subgraph):
    nodes = list(subgraph.nodes())
    n_nodes = len(nodes)
    if n_nodes < 1 or not any(subgraph.nodes[n].get('c_status') == 'Conflict' for n in nodes): return None

    node_to_idx = {n: i for i, n in enumerate(nodes)}
    priorities = np.array([subgraph.nodes[n]['priority'] for n in nodes])
    is_anchor = np.array([subgraph.nodes[n]['is_anchor'] for n in nodes])
    anchor_tier = np.array([subgraph.nodes[n].get('anchor_tier', 'free') for n in nodes], dtype=object)
    cx, cy = np.array([subgraph.nodes[n]['cx'] for n in nodes]), np.array([subgraph.nodes[n]['cy'] for n in nodes])
    areas = np.array([subgraph.nodes[n]['area'] for n in nodes])
    R_eq = np.sqrt(areas / np.pi)

    proxy_coords_list = [np.array(get_dynamic_proxy(subgraph.nodes[n]['geom']).exterior.coords) for n in nodes]
    centroids_arr = np.array([[cx[i], cy[i]] for i in range(n_nodes)])

    dim = 3
    x0 = np.zeros(n_nodes * dim)
    x0[2::3] = 1.0
    for i, n_id in enumerate(nodes):
        if subgraph.nodes[n_id].get('c_status') == 'Conflict':
            ang = math.radians(get_mbr_angle(subgraph.nodes[n_id]['geom']))
            jit = stable_node_jitter(n_id)
            x0[i * dim], x0[i * dim + 1] = jit * math.cos(ang), jit * math.sin(ang)

    edges = list(subgraph.edges(data=True))
    overlap_edges = [e for e in edges if e[2].get('edge_type') == 'overlap']
    neighbor_edges = [e for e in edges if e[2].get('edge_type') == 'neighbor']
    n_ovp, n_nei = len(overlap_edges), len(neighbor_edges)

    road_exp_list, road_bar_list = [], []
    for n_id in nodes:
        idx = node_to_idx[n_id]
        for r in subgraph.nodes[n_id]['road_expulsion']: road_exp_list.append(
            (idx, r['geom'], areas[idx], r['gx'], r['gy'], r['discount']))
        for r in subgraph.nodes[n_id]['road_barrier']: road_bar_list.append(
            (idx, r['geom'], r['orig_dist'], r['discount']))

    n_rexp, n_rbar = len(road_exp_list), len(road_bar_list)

    if n_ovp > 0:
        ovp_u = np.array([node_to_idx[e[0]] for e in overlap_edges], dtype=int)
        ovp_v = np.array([node_to_idx[e[1]] for e in overlap_edges], dtype=int)
        min_areas_ovp = np.minimum(areas[ovp_u], areas[ovp_v])
        ovp_weight_multiplier = np.array([e[2].get('overlap_multiplier', 1.0) for e in overlap_edges], dtype=float)

    force_degree = np.zeros(n_nodes)
    if n_ovp > 0:
        for u, v in zip(ovp_u, ovp_v):
            force_degree[u] += 1
            force_degree[v] += 1
    for n_id in nodes:
        idx = node_to_idx[n_id]
        force_degree[idx] += len(subgraph.nodes[n_id]['road_barrier'])
        force_degree[idx] += len(subgraph.nodes[n_id]['road_expulsion'])

    is_clamped = force_degree >= 2

    bounds_lb, bounds_ub = np.zeros(n_nodes * dim), np.zeros(n_nodes * dim)
    max_trans = np.clip(R_eq * 0.5, 0.5, CONFIG.global_max_shift)

    bounds_lb[0::3], bounds_ub[0::3] = -max_trans, max_trans
    bounds_lb[1::3], bounds_ub[1::3] = -max_trans, max_trans

    tot_ds = np.array([subgraph.nodes[n]['final_ds'] for n in nodes])

    global_absolute_min_ds = CONFIG.min_scale / (tot_ds + 1e-9)
    local_min_ds = np.where(is_clamped, 0.80, 0.90)
    bounds_lb[2::3] = np.maximum(local_min_ds, global_absolute_min_ds)
    bounds_ub[2::3] = CONFIG.max_scale

    w_dx = np.where(is_anchor, CONFIG.w_anchor_spring_translate, priorities * CONFIG.w_prior)
    w_dy = np.where(is_anchor, CONFIG.w_anchor_spring_translate, priorities * CONFIG.w_prior)
    base_w_ds = np.where(is_anchor, CONFIG.w_anchor_spring_scale,
                         priorities * CONFIG.w_prior * CONFIG.w_scale_multiplier)
    stiffness_multiplier = np.where(is_clamped & (~is_anchor), 0.4, 1.0)

    if n_nei > 0:
        nei_u = np.array([node_to_idx[e[0]] for e in neighbor_edges], dtype=int)
        nei_v = np.array([node_to_idx[e[1]] for e in neighbor_edges], dtype=int)
        nei_w = np.array([e[2]['weight'] for e in neighbor_edges]) * CONFIG.w_neighbor_spring
        nei_orig_dist = np.array([e[2]['orig_dist'] for e in neighbor_edges])
        n_safe_barrier = np.minimum((R_eq[nei_u] + R_eq[nei_v]) * 0.90 + CONFIG.buffer_zone, nei_orig_dist * 0.95)

    def residuals(x):
        dx, dy, ds = x[0::3], x[1::3], x[2::3]

        # 1. 缂╂斁搴斿彉鑳?(闃茶繃搴︾缉灏?
        scale_strain = 1.0 - ds
        res_scale = ((np.exp(
            CONFIG.k_strain_hardening * scale_strain) - 1.0) / CONFIG.k_strain_hardening) * base_w_ds * stiffness_multiplier

        # 2. 缂╂斁璇卞骞崇Щ娑︽粦
        dynamic_w_dx = w_dx * (ds ** 2)
        dynamic_w_dy = w_dy * (ds ** 2)

        norm_dx = (dx / (R_eq + 1e-5)) * dynamic_w_dx
        norm_dy = (dy / (R_eq + 1e-5)) * dynamic_w_dy

        res_list = [norm_dx, norm_dy, res_scale]

        transformed_nodes = None
        if n_ovp > 0 or n_rexp > 0 or n_rbar > 0:
            transformed_nodes = np.array([shapely.Polygon(
                (proxy_coords_list[i] - centroids_arr[i]) * ds[i] + centroids_arr[i] + np.array([dx[i], dy[i]])) for i
                                          in range(n_nodes)])

        if n_ovp > 0:
            g_u_arr, g_v_arr = transformed_nodes[ovp_u], transformed_nodes[ovp_v]
            dists = shapely.distance(g_u_arr, g_v_arr)
            edge_res_ovp = np.zeros(n_ovp)
            overlap_mask = dists <= 0.05

            if np.any(overlap_mask):
                ovp_areas = shapely.area(shapely.intersection(g_u_arr[overlap_mask], g_v_arr[overlap_mask]))
                rovp = ovp_areas / min_areas_ovp[overlap_mask]
                edge_res_ovp[overlap_mask] = (
                    CONFIG.w_overlap
                    * ovp_weight_multiplier[overlap_mask]
                    * (1.0 - np.exp(-CONFIG.k_penalty_steepness * rovp))
                )
            if np.any(~overlap_mask):
                edge_res_ovp[~overlap_mask] = (
                    np.maximum(0, 1.0 - dists[~overlap_mask])
                    * (CONFIG.w_overlap * 0.05)
                    * ovp_weight_multiplier[~overlap_mask]
                )
            res_list.append(edge_res_ovp)

        if n_nei > 0:
            res_list.extend([(norm_dx[nei_u] - norm_dx[nei_v]) * nei_w, (norm_dy[nei_u] - norm_dy[nei_v]) * nei_w])
            new_dist = np.hypot((cx[nei_u] + dx[nei_u]) - (cx[nei_v] + dx[nei_v]),
                                (cy[nei_u] + dy[nei_u]) - (cy[nei_v] + dy[nei_v]))
            res_list.append(np.maximum(0, n_safe_barrier - new_dist) * CONFIG.w_neighbor_barrier)

        if n_rexp > 0:
            res_rexp = np.zeros(n_rexp * 2)
            for k, (b_idx, r_geom, b_area, gx, gy, discount) in enumerate(road_exp_list):
                try:
                    is_intersecting = False
                    if transformed_nodes[b_idx].intersects(r_geom):
                        is_intersecting = True
                        inter_a = transformed_nodes[b_idx].intersection(r_geom).area
                        res_rexp[k * 2] = (inter_a / (b_area + 1e-9)) * CONFIG.w_road_expulsion * discount

                    if is_intersecting:
                        # 銆怴6.9銆戜富鍔ㄩ€冮€稿満
                        actual_escape = dx[b_idx] * gx + dy[b_idx] * gy
                        escape_target = 1.0
                        res_rexp[k * 2 + 1] = np.maximum(0, escape_target - actual_escape) * (
                                    CONFIG.w_road_expulsion * 0.2) * discount
                except:
                    pass
            res_list.append(res_rexp)

        if n_rbar > 0:
            res_rbar = np.zeros(n_rbar)
            for k, (b_idx, r_geom, orig_dist, discount) in enumerate(road_bar_list):
                try:
                    current_dist = transformed_nodes[b_idx].distance(r_geom)
                    safe_dist = orig_dist * 0.95
                    if current_dist < safe_dist:
                        encroach_amount = safe_dist - current_dist
                        penalty = CONFIG.w_road_barrier * (1.0 - np.exp(-CONFIG.k_penalty_steepness * encroach_amount))
                        if transformed_nodes[b_idx].intersects(r_geom):
                            inter_area = transformed_nodes[b_idx].intersection(r_geom).area
                            area_ratio = inter_area / (R_eq[b_idx] ** 2 + 1e-5)
                            penalty += (CONFIG.w_road_barrier * 10.0) * (
                                        1.0 - np.exp(-CONFIG.k_penalty_steepness * area_ratio))

                        mass_scale = np.clip(R_eq[b_idx] / 5.0, 1.0, 5.0)
                        res_rbar[k] = penalty * mass_scale * discount
                except:
                    pass
            res_list.append(res_rbar)

        return np.concatenate(res_list)

    M = (n_nodes * 3) + n_ovp + (n_nei * 3) + (n_rexp * 2) + n_rbar
    jac_sparsity = lil_matrix((M, n_nodes * dim), dtype=int)
    row = 0
    for i in range(n_nodes * dim): jac_sparsity[row, i] = 1; row += 1
    if n_ovp > 0:
        for i in range(n_ovp):
            for d in range(dim): jac_sparsity[row, ovp_u[i] * dim + d] = 1; jac_sparsity[row, ovp_v[i] * dim + d] = 1
            row += 1
    if n_nei > 0:
        row_dx, row_dy, row_dist = row, row + n_nei, row + 2 * n_nei
        for i in range(n_nei):
            u, v = nei_u[i], nei_v[i]
            jac_sparsity[row_dx + i, u * dim], jac_sparsity[row_dx + i, v * dim] = 1, 1
            jac_sparsity[row_dy + i, u * dim + 1], jac_sparsity[row_dy + i, v * dim + 1] = 1, 1
            jac_sparsity[row_dist + i, u * dim], jac_sparsity[row_dist + i, u * dim + 1], jac_sparsity[
                row_dist + i, v * dim], jac_sparsity[row_dist + i, v * dim + 1] = 1, 1, 1, 1
        row += 3 * n_nei
    if n_rexp > 0:
        for k, (b_idx, *_) in enumerate(road_exp_list):
            for d in range(dim): jac_sparsity[row, b_idx * dim + d] = 1; jac_sparsity[row + 1, b_idx * dim + d] = 1
            row += 2
    if n_rbar > 0:
        for k, (b_idx, *_) in enumerate(road_bar_list):
            for d in range(dim): jac_sparsity[row, b_idx * dim + d] = 1
            row += 1

    try:
        result = least_squares(residuals, x0, bounds=(bounds_lb, bounds_ub), method='trf', loss='linear',
                               max_nfev=CONFIG.max_nfev, ftol=CONFIG.ftol, xtol=1e-3, gtol=1e-3,
                               jac_sparsity=jac_sparsity.tocsr())
    except Exception:
        return None

    total_dx_arr = np.array([subgraph.nodes[n]['total_dx'] for n in nodes], dtype=float)
    total_dy_arr = np.array([subgraph.nodes[n]['total_dy'] for n in nodes], dtype=float)

    comp_result = {}
    for n_id in nodes:
        idx = node_to_idx[n_id]
        dx_val, dy_val, ds_val = result.x[idx * 3], result.x[idx * 3 + 1], result.x[idx * 3 + 2]
        proposed_total_dx = total_dx_arr[idx] + dx_val
        proposed_total_dy = total_dy_arr[idx] + dy_val
        proposed_total_shift = math.hypot(proposed_total_dx, proposed_total_dy)
        if proposed_total_shift > CONFIG.global_max_shift:
            current_total_shift = math.hypot(total_dx_arr[idx], total_dy_arr[idx])
            remaining_shift = max(0.0, CONFIG.global_max_shift - current_total_shift)
            step_norm = math.hypot(dx_val, dy_val)
            if remaining_shift <= 1e-9 or step_norm <= 1e-9:
                dx_val, dy_val = 0.0, 0.0
            else:
                scale_ratio = min(1.0, remaining_shift / step_norm)
                dx_val *= scale_ratio
                dy_val *= scale_ratio
        if abs(dx_val) < 1e-3 and abs(dy_val) < 1e-3 and abs(ds_val - 1.0) < 1e-3: continue
        geom = scale(subgraph.nodes[n_id]['geom'], ds_val, ds_val, origin='centroid')
        comp_result[n_id] = {'geom': translate(geom, dx_val, dy_val), 'dx': dx_val, 'dy': dy_val, 'ds': ds_val}
    return comp_result


# ==========================================
# 5. 骞冲樊绠＄嚎璋冨害涓庣簿搴﹁瘎浠?
# ==========================================
def run_graph_optimization_v5(gdf, road_gdf=None, silent=False, return_deleted=False):
    if not silent: logger.info(">>> [Phase 2] Starting graph-based spatial optimization...")

    thread_limit = max(1, int(CONFIG.blas_threads))
    for env_key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[env_key] = str(thread_limit)

    current_gdf = gdf.copy()
    current_gdf['orig_idx'] = current_gdf.index
    current_gdf['total_dx'], current_gdf['total_dy'], current_gdf['final_ds'] = 0.0, 0.0, 1.0
    deleted_snapshots = []

    if current_gdf.empty:
        current_gdf['opt_dx'], current_gdf['opt_dy'], current_gdf['opt_ds'] = 0.0, 0.0, 1.0
        if return_deleted:
            deleted_cols = list(gdf.columns) + ['orig_idx', 'deleted_iter', 'exclude_reason', 'exclude_stage']
            deleted_gdf = gpd.GeoDataFrame(columns=deleted_cols, geometry='geometry', crs=gdf.crs)
            return current_gdf, deleted_gdf
        return current_gdf

    orig_w_barrier, orig_w_overlap = CONFIG.w_neighbor_barrier, CONFIG.w_overlap

    for iteration in range(CONFIG.max_outer_iterations):
        if not silent:
            logger.info(
                "\n[======== Starting global adjustment iteration %d/%d ========]",
                iteration + 1,
                CONFIG.max_outer_iterations,
            )

        if iteration == 0:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = (
                orig_w_barrier * CONFIG.relax_phase1_barrier_ratio,
                orig_w_overlap * CONFIG.relax_phase1_overlap_ratio,
            )
        elif iteration == 1:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = (
                orig_w_barrier * 0.8,
                orig_w_overlap * 1.0,
            )
        else:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = (
                orig_w_barrier * CONFIG.relax_phase3_barrier_ratio,
                orig_w_overlap * CONFIG.relax_phase3_overlap_ratio,
            )

        current_gdf = current_gdf.reset_index(drop=True)
        iter_input_gdf = current_gdf.copy()
        G, current_gdf = build_constraint_graph(current_gdf, road_gdf)
        deleted_this_iter = current_gdf[current_gdf['c_status'] == 'Deleted'].copy()

        if iteration > 0 and CONFIG.enable_safe_anchor_lock:
            safe_locked_count = 0
            for n_id in list(G.nodes()):
                if G.nodes[n_id].get('c_status') == 'Safe':
                    G.nodes[n_id]['is_anchor'] = True
                    G.nodes[n_id]['priority'] *= 100.0
                    current_gdf.at[n_id, 'is_anchor'] = True
                    safe_locked_count += 1
            if not silent:
                logger.info("   -> absolute anchor lock enabled: %d safe buildings hardened this iteration", safe_locked_count)

        components = list(nx.connected_components(G))
        task_subgraphs = [G.subgraph(c).copy() for c in components if
                          len(c) >= 1 and any(G.nodes[n].get('c_status') == 'Conflict' for n in c)]
        if not task_subgraphs: break

        min_nodes_parallel = max(1, int(CONFIG.parallel_component_min_nodes))
        serial_subgraphs = [sub for sub in task_subgraphs if len(sub.nodes) < min_nodes_parallel]
        parallel_subgraphs = [sub for sub in task_subgraphs if len(sub.nodes) >= min_nodes_parallel]

        if not silent:
            logger.info(
                "   -> dynamic scheduling: serial=%d | parallel=%d | min_nodes_parallel=%d",
                len(serial_subgraphs), len(parallel_subgraphs), min_nodes_parallel
            )

        serial_results = [_optimize_single_component(sub) for sub in serial_subgraphs]
        if parallel_subgraphs:
            with parallel_backend('loky', n_jobs=CONFIG.n_jobs):
                parallel_results = Parallel(verbose=0 if silent else 1)(
                    delayed(_optimize_single_component)(sub) for sub in parallel_subgraphs)
        else:
            parallel_results = []
        results = serial_results + parallel_results

        moved_count = 0
        for r in results:
            if r is not None:
                for n_id, data in r.items():
                    current_gdf.at[n_id, 'geometry'] = data['geom']
                    current_gdf.at[n_id, 'total_dx'] += data['dx']
                    current_gdf.at[n_id, 'total_dy'] += data['dy']
                    current_gdf.at[n_id, 'final_ds'] *= data['ds']
                    moved_count += 1

        if not silent:
            logger.info("   -> this iteration moved %d buildings", moved_count)
        candidate_gdf = current_gdf[current_gdf['c_status'] != 'Deleted'].copy()
        iter_conflict = _summarize_conflict_transition(iter_input_gdf, candidate_gdf)

        reject_reasons = []
        if (
            CONFIG.reject_iteration_on_conflict_regression
            and iter_conflict["final_pairs"] > iter_conflict["initial_pairs"]
        ):
            reject_reasons.append("final_conflict_pairs_regressed")

        if reject_reasons:
            if not silent:
                logger.warning(
                    "   -> iteration %d reverted by conflict guard | initial=%d final=%d resolved=%d new=%d net=%d ratio=%.3f | reasons=%s",
                    iteration + 1,
                    iter_conflict["initial_pairs"],
                    iter_conflict["final_pairs"],
                    iter_conflict["resolved_pairs"],
                    iter_conflict["new_pairs"],
                    iter_conflict["net_gain_pairs"],
                    iter_conflict["new_to_resolved_ratio"],
                    ",".join(reject_reasons),
                )
            current_gdf = iter_input_gdf
            break

        if not silent:
            logger.info(
                "   -> conflict guard accepted iteration: initial=%d final=%d resolved=%d new=%d net=%d ratio=%.3f",
                iter_conflict["initial_pairs"],
                iter_conflict["final_pairs"],
                iter_conflict["resolved_pairs"],
                iter_conflict["new_pairs"],
                iter_conflict["net_gain_pairs"],
                iter_conflict["new_to_resolved_ratio"],
            )

        if not deleted_this_iter.empty:
            deleted_this_iter['deleted_iter'] = int(iteration + 1)
            deleted_this_iter['exclude_reason'] = 'spatial_deleted_overlap'
            deleted_this_iter['exclude_stage'] = 'spatial_optimization'
            deleted_snapshots.append(deleted_this_iter)
        current_gdf = candidate_gdf

    CONFIG.w_neighbor_barrier, CONFIG.w_overlap = orig_w_barrier, orig_w_overlap
    current_gdf = current_gdf.set_index('orig_idx')
    current_gdf.index.name = None
    current_gdf['opt_dx'], current_gdf['opt_dy'], current_gdf['opt_ds'] = current_gdf['total_dx'].round(3), current_gdf[
        'total_dy'].round(3), current_gdf['final_ds'].round(3)

    if return_deleted:
        if deleted_snapshots:
            deleted_gdf = pd.concat(deleted_snapshots, ignore_index=True)
            if 'orig_idx' in deleted_gdf.columns:
                deleted_gdf = deleted_gdf.sort_values(['orig_idx', 'deleted_iter']).drop_duplicates(
                    subset=['orig_idx'], keep='first'
                )
            deleted_gdf = gpd.GeoDataFrame(deleted_gdf, geometry='geometry', crs=gdf.crs)
        else:
            deleted_cols = list(gdf.columns) + ['orig_idx', 'deleted_iter', 'exclude_reason', 'exclude_stage']
            deleted_gdf = gpd.GeoDataFrame(columns=deleted_cols, geometry='geometry', crs=gdf.crs)
        return current_gdf, deleted_gdf

    return current_gdf


def calculate_metrics(gdf_orig, gdf_opt, gdf_road=None, silent=False, return_pair_details=False):
    if not silent: logger.info(">>> Generating 7-dimension quality metrics report...")

    def get_road_conflict_stats(bldg_gdf, road_gdf):
        if road_gdf is None or road_gdf.empty:
            return 0.0, 0, 0
        b_geoms = bldg_gdf.geometry.values
        r_geoms = road_gdf.geometry.values
        tree = STRtree(r_geoms)
        b_idx, r_idx = tree.query(b_geoms, predicate='intersects')
        if len(b_idx) == 0:
            return 0.0, 0, 0
        pair_count = int(len(b_idx))
        building_count = int(len(set(map(int, b_idx.tolist() if hasattr(b_idx, "tolist") else b_idx))))
        try:
            inter_geoms = shapely.intersection(b_geoms[b_idx], r_geoms[r_idx])
            inter_areas = np.nan_to_num(shapely.area(inter_geoms), nan=0.0, posinf=0.0, neginf=0.0)
            return float(np.sum(inter_areas)), pair_count, building_count
        except Exception:
            total_overlap = 0.0
            for i, j in zip(b_idx, r_idx):
                try:
                    total_overlap += b_geoms[i].intersection(r_geoms[j]).area
                except:
                    pass
            return total_overlap, pair_count, building_count

    orig_count = int(len(gdf_orig))
    opt_count = int(len(gdf_opt))
    if orig_count == 0:
        metrics_dict = {
            'retention_rate_pct': 0.0,
            'deleted_count': 0,
            'crr_pct': 0.0,
            'overlap_area_before_m2': 0.0,
            'overlap_area_after_m2': 0.0,
            'initial_conflict_pairs': 0,
            'final_conflict_pairs': 0,
            'completely_resolved_pairs': 0,
            'partially_reduced_pairs': 0,
            'new_conflict_pairs': 0,
            'net_conflict_reduction_pairs': 0,
            'net_conflict_reduction_pct': 0.0,
            'net_conflict_gain_pairs': 0,
            'new_to_resolved_ratio': 0.0,
            'resolved_pairs_pct': 0.0,
            'reduced_pairs_pct': 0.0,
            'resolved_area_cleared_m2': 0.0,
            'ripple_area_created_m2': 0.0,
            'rmse_m': 0.0,
            'max_shift_m': 0.0,
            'avg_iou': 1.0,
            'road_rer_pct': 0.0,
            'road_encroach_before_m2': 0.0,
            'road_encroach_after_m2': 0.0,
            'road_conflict_pairs_before': 0,
            'road_conflict_pairs_after': 0,
            'road_conflict_buildings_before': 0,
            'road_conflict_buildings_after': 0,
            'avg_scale': 1.0,
            'min_scale_used': 1.0,
            'area_loss_pct': 0.0,
            'area_before_scale_m2': 0.0,
            'area_after_scale_m2': 0.0,
        }
        empty_details = {"resolved_pairs": [], "reduced_pairs": [], "new_pairs": []}
        if not silent:
            logger.info("metrics skipped: original fused set is empty (all candidates filtered/missing).")
        if return_pair_details:
            return metrics_dict, empty_details
        return metrics_dict

    deleted_count = max(orig_count - opt_count, 0)
    retention_rate = (opt_count / orig_count) * 100
    survivor_indices = gdf_opt.index.intersection(gdf_orig.index)
    gdf_orig_survivors = gdf_orig.loc[survivor_indices].copy()

    overlaps_before = _get_overlap_pairs_with_area(gdf_orig_survivors)
    overlaps_after = _get_overlap_pairs_with_area(gdf_opt)
    pair_details = _build_conflict_pair_details(overlaps_before, overlaps_after)

    ovp_area_before = sum(overlaps_before.values())
    ovp_area_after = sum(overlaps_after.values())
    crr = ((ovp_area_before - ovp_area_after) / max(ovp_area_before, 1e-9)) * 100

    pairs_before, pairs_after = set(overlaps_before.keys()), set(overlaps_after.keys())
    total_initial_pairs = len(pairs_before)
    total_final_pairs = len(pairs_after)

    resolved_pairs = pairs_before - pairs_after
    completely_resolved_count = len(resolved_pairs)
    resolved_area_cleared = sum(overlaps_before[p] for p in resolved_pairs)

    new_conflict_pairs = pairs_after - pairs_before
    new_conflicts_count = len(new_conflict_pairs)
    ripple_area_created = sum(overlaps_after[p] for p in new_conflict_pairs)

    remaining_pairs = pairs_before & pairs_after
    partially_reduced_count = sum(1 for p in remaining_pairs if overlaps_after[p] < overlaps_before[p] - 0.05)
    net_conflict_reduction = total_initial_pairs - total_final_pairs
    net_conflict_gain_pairs = completely_resolved_count - new_conflicts_count

    pct_resolved = (completely_resolved_count / max(total_initial_pairs, 1)) * 100
    pct_reduced = (partially_reduced_count / max(total_initial_pairs, 1)) * 100
    pct_net_reduction = (net_conflict_reduction / max(total_initial_pairs, 1)) * 100
    new_to_resolved_ratio = new_conflicts_count / max(completely_resolved_count, 1)

    dx, dy = gdf_opt['opt_dx'].fillna(0).values, gdf_opt['opt_dy'].fillna(0).values
    displacements = np.hypot(dx, dy)
    rmse = np.sqrt(np.mean(displacements ** 2)) if len(displacements) > 0 else 0.0
    max_shift = np.max(displacements) if len(displacements) > 0 else 0.0

    avg_iou = 1.0
    moved_mask = displacements > 0.05
    moved_indices = gdf_opt[moved_mask].index
    if len(moved_indices) > 0:
        moved_arr = np.array(sorted(moved_indices))
        rng = np.random.default_rng(CONFIG.random_seed)
        sample_indices = rng.choice(moved_arr, min(1000, len(moved_arr)), replace=False)
        iou_list = []
        for idx in sample_indices:
            try:
                g_orig, g_new = gdf_orig_survivors.loc[idx, 'geometry'], gdf_opt.loc[idx, 'geometry']
                union_a = g_orig.union(g_new).area
                if union_a > 0: iou_list.append(g_orig.intersection(g_new).area / union_a)
            except:
                pass
        if iou_list: avg_iou = np.mean(iou_list)

    road_encroach_before, road_pairs_before, road_bldg_before = get_road_conflict_stats(gdf_orig_survivors, gdf_road)
    road_encroach_after, road_pairs_after, road_bldg_after = get_road_conflict_stats(gdf_opt, gdf_road)
    rer = ((
                       road_encroach_before - road_encroach_after) / road_encroach_before) * 100 if road_encroach_before > 0 else 0.0
    road_pair_resolved_pct = (
        ((road_pairs_before - road_pairs_after) / road_pairs_before) * 100.0
        if road_pairs_before > 0 else 0.0
    )
    road_building_resolved_pct = (
        ((road_bldg_before - road_bldg_after) / road_bldg_before) * 100.0
        if road_bldg_before > 0 else 0.0
    )

    ds = gdf_opt['opt_ds'].fillna(1.0).values
    avg_scale = np.mean(ds) if len(ds) > 0 else 1.0
    min_scale_used = np.min(ds) if len(ds) > 0 else 1.0
    area_before_scale = gdf_orig_survivors.geometry.area.sum()
    area_after_scale = gdf_opt.geometry.area.sum()
    area_loss_pct = ((area_before_scale - area_after_scale) / area_before_scale) * 100 if area_before_scale > 0 else 0.0

    metrics_dict = {
        'retention_rate_pct': float(retention_rate),
        'deleted_count': int(deleted_count),

        'crr_pct': float(crr),
        'overlap_area_before_m2': float(ovp_area_before),
        'overlap_area_after_m2': float(ovp_area_after),

        'initial_conflict_pairs': int(total_initial_pairs),
        'final_conflict_pairs': int(total_final_pairs),
        'completely_resolved_pairs': int(completely_resolved_count),
        'partially_reduced_pairs': int(partially_reduced_count),
        'new_conflict_pairs': int(new_conflicts_count),
        'net_conflict_reduction_pairs': int(net_conflict_reduction),
        'net_conflict_reduction_pct': float(pct_net_reduction),
        'net_conflict_gain_pairs': int(net_conflict_gain_pairs),
        'new_to_resolved_ratio': float(new_to_resolved_ratio),
        'resolved_pairs_pct': float(pct_resolved),
        'reduced_pairs_pct': float(pct_reduced),
        'resolved_area_cleared_m2': float(resolved_area_cleared),
        'ripple_area_created_m2': float(ripple_area_created),
        'resolved_pair_area_records_count': int(len(pair_details['resolved_pairs'])),
        'reduced_pair_area_records_count': int(len(pair_details['reduced_pairs'])),
        'new_pair_area_records_count': int(len(pair_details['new_pairs'])),

        'rmse_m': float(rmse),
        'max_shift_m': float(max_shift),
        'avg_iou': float(avg_iou),

        'road_rer_pct': float(rer),
        'road_encroach_before_m2': float(road_encroach_before),
        'road_encroach_after_m2': float(road_encroach_after),
        'road_conflict_pairs_before': int(road_pairs_before),
        'road_conflict_pairs_after': int(road_pairs_after),
        'road_conflict_buildings_before': int(road_bldg_before),
        'road_conflict_buildings_after': int(road_bldg_after),
        'road_conflict_pair_resolved_pct': float(road_pair_resolved_pct),
        'road_conflict_building_resolved_pct': float(road_building_resolved_pct),

        'avg_scale': float(avg_scale),
        'min_scale_used': float(min_scale_used),
        'area_loss_pct': float(area_loss_pct),
        'area_before_scale_m2': float(area_before_scale),
        'area_after_scale_m2': float(area_after_scale),
    }

    if not silent:
        logger.info("=" * 75)
        logger.info("Spatial Optimization Summary")
        logger.info("-" * 75)
        logger.info(" [1] Retention          : %.2f%% (deleted %d buildings)", retention_rate, deleted_count)
        logger.info(
            " [2] Area CRR           : %.2f%% (%.1f -> %.1f m^2)",
            crr, ovp_area_before, ovp_area_after,
        )
        logger.info(" [3] Conflict Evolution:")
        logger.info("        initial conflict pairs: %d", total_initial_pairs)
        logger.info("        final conflict pairs  : %d (net reduction %.1f%%)", total_final_pairs, pct_net_reduction)
        logger.info(
            "        resolved pairs       : %d (%.1f%%) -> cleared overlap %.1f m^2",
            completely_resolved_count, pct_resolved, resolved_area_cleared,
        )
        logger.info(
            "        reduced pairs        : %d (%.1f%%)",
            partially_reduced_count, pct_reduced,
        )
        logger.info(
            "        new conflict pairs   : %d -> created overlap %.1f m^2",
            new_conflicts_count, ripple_area_created,
        )
        logger.info(" [4] Positional        : RMSE = %.3f m, max shift = %.3f m", rmse, max_shift)
        logger.info(" [5] Avg IoU           : %.4f", avg_iou)
        logger.info(
            " [6] Road RER          : %.2f%% (%.1f -> %.1f m^2)",
            rer, road_encroach_before, road_encroach_after,
        )
        logger.info(
            "     Road conflicts    : pairs %d -> %d | buildings %d -> %d",
            road_pairs_before, road_pairs_after, road_bldg_before, road_bldg_after,
        )
        logger.info(
            "     Road resolved     : pairs %.2f%% | buildings %.2f%%",
            road_pair_resolved_pct, road_building_resolved_pct,
        )
        logger.info(
            " [7] Area Scale        : avg scale = %.4f (min %.4f) | area loss = %.2f%%",
            avg_scale, min_scale_used, area_loss_pct,
        )
        logger.info("=" * 75)
    if return_pair_details:
        return metrics_dict, pair_details
    return metrics_dict

