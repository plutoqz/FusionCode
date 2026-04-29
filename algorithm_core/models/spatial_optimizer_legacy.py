import os
import logging
import math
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
# 警告屏蔽与日志配置
# ==========================================
warnings.filterwarnings("ignore")
warnings.filterwarnings("ignore", message="invalid value encountered in multiply", category=RuntimeWarning)
logger = logging.getLogger(__name__)


# ==========================================
# 0. 总开关与配置中心
# ==========================================
@dataclass
class OptConfig:
    global_max_shift: float = 5.0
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


CONFIG = OptConfig()


# ==========================================
# 1. 几何辅助函数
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
# 2. 路网预处理与零断点对齐
# ==========================================
def optimize_road_topology(gdf_road_raw, gdf_bldg):
    if gdf_road_raw is None or gdf_road_raw.empty: return None
    logger.info(">>> [Phase 0] 启动路网预校准：执行拓扑零断点锁定与拉伸...")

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

        orig_collision_len = sum(orig_geom.intersection(bldg_geoms[i]).length for i in hit_idx)
        if orig_collision_len / orig_geom.length < CONFIG.pr_threshold:
            road_shifts[idx] = (0.0, 0.0, 0.0)
            continue

        local_bldgs = [bldg_geoms[i] for i in
                       bldg_tree.query(orig_geom.buffer(CONFIG.buffer_limit + 2.0), predicate='intersects')]
        normal_angle = math.radians(get_line_angle(orig_geom) + 90.0)
        vx, vy = float(math.cos(normal_angle)), float(math.sin(normal_angle))

        best_shift, min_score = 0.0, float('inf')
        for d in np.arange(-CONFIG.buffer_limit, CONFIG.buffer_limit + CONFIG.shift_step, CONFIG.shift_step):
            if abs(d) < 1e-3: continue
            try:
                test_geom = shapely.affinity.translate(orig_geom, xoff=float(d * vx), yoff=float(d * vy))
                if test_geom is None or test_geom.is_empty: continue
                test_collision_len = sum(
                    test_geom.intersection(bg).length for bg in local_bldgs if not test_geom.intersection(bg).is_empty)
                score = test_collision_len + 0.1 * abs(d)
                if score < min_score:
                    min_score = score
                    best_shift = float(d)
            except Exception:
                continue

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

    # 【V6.9 修复】保留原始线段，用于提供极其精准的排斥向量方向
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
                # 【完美修复】：安全提取相交线段，忽略 Point 擦边盲区
                # ========================================================
                if pierced_geom.geom_type == 'LineString':
                    lines = [pierced_geom]
                elif hasattr(pierced_geom, 'geoms'):
                    lines = [g for g in pierced_geom.geoms if g.geom_type == 'LineString']
                else:
                    lines = []  # 遇到 Point 等零维几何体，直接忽略，不参与长度计算

                for line_seg in lines:
                    if line_seg.geom_type != 'LineString':
                        continue
                    boundary_geom = b_geom.boundary
                    if line_seg.centroid.distance(boundary_geom) > CONFIG.max_tolerable_depth:
                        deep_piercing_length += line_seg.length

            deep_lpr = deep_piercing_length / (centerline.length + 1e-9)
            if deep_lpr > CONFIG.phantom_lpr_threshold:
                gdf_road.at[idx, 'weight_discount'] = CONFIG.phantom_weight_discount

    gdf_road['geometry'] = gdf_road.geometry.buffer(CONFIG.road_buffer_width)
    return gdf_road


# ==========================================
# 3. 构建空间约束引力图网络
# ==========================================
def build_constraint_graph(gdf_bldg, gdf_road=None):
    G = nx.Graph()
    gdf_bldg['cx'], gdf_bldg['cy'] = gdf_bldg.geometry.centroid.x, gdf_bldg.geometry.centroid.y
    gdf_bldg['area'] = gdf_bldg.geometry.area
    gdf_bldg['perimeter'] = gdf_bldg.geometry.length

    gdf_bldg['complexity'] = (gdf_bldg['perimeter'] ** 2) / (4 * np.pi * gdf_bldg['area'] + 1e-9)
    median_area = gdf_bldg['area'].median() + 1e-9

    # 【V6.9 收费站特权】如果是收费站，将其强行转化为不可移动的最强锚点
    is_toll = gdf_bldg.get('is_toll', pd.Series('No', index=gdf_bldg.index)) == 'Yes'
    history_anchor = gdf_bldg.get('history_anchor', pd.Series(False, index=gdf_bldg.index)).fillna(False)
    match_rel = gdf_bldg.get('match_rel', pd.Series('', index=gdf_bldg.index)).fillna('')
    is_high_pri = history_anchor | match_rel.isin(['1:1', '1:1(R)']) | is_toll
    gdf_bldg['is_anchor'] = is_high_pri

    # 优先级：收费站无限大 > 历史锚点大 > 普通建筑视面积而定
    gdf_bldg['priority_val'] = np.where(is_toll, 100000.0, np.where(is_high_pri, 1000.0,
                                                                    np.sqrt(gdf_bldg['area'] / median_area) * gdf_bldg[
                                                                        'complexity']))

    # 收费站默认安全，充当障碍物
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
    # Some pandas/numpy paths return a read-only view here; make it writable
    # because toll handling may temporarily raise priorities before deletion.
    pri_array = np.array(gdf_bldg['priority_val'].values, dtype=float, copy=True)

    for i, j in zip(left_idx, right_idx):
        if i in drop_indices or j in drop_indices: continue
        try:
            inter = geoms[i].intersection(geoms[j])
            if inter.is_empty: continue
            inter_area = inter.area
        except:
            continue

        min_area = min(area_array[i], area_array[j])
        if min_area > 0 and (inter_area / min_area) > CONFIG.overlap_delete_threshold:
            # 收费站绝对不被删除
            if is_toll.iloc[i]: pri_array[i] = 100000.0
            if is_toll.iloc[j]: pri_array[j] = 100000.0
            drop_indices.add(j if pri_array[i] >= pri_array[j] else i)
        elif inter_area > CONFIG.overlap_min_area:
            overlap_edges_list.append((i, j, inter_area))

    if drop_indices: gdf_bldg.loc[list(drop_indices), 'c_status'] = 'Deleted'

    overlap_edges_set = set()
    for u, v, _ in overlap_edges_list:
        if u not in drop_indices and v not in drop_indices:
            gdf_bldg.loc[[u, v], 'c_status'] = 'Conflict'
            overlap_edges_set.update([(u, v), (v, u)])

    valid_indices = [idx for idx in gdf_bldg.index if idx not in drop_indices]

    valid_bldg_geoms = gdf_bldg.loc[valid_indices, 'geometry'].values if len(valid_indices) > 0 else np.array([], dtype=object)

    for idx in valid_indices:
        row = gdf_bldg.loc[idx]
        G.add_node(idx, geom=row.geometry, cx=row['cx'], cy=row['cy'], area=row['area'],
                   is_anchor=row['is_anchor'], priority=row['priority_val'], c_status=row['c_status'],
                   is_toll=row.get('is_toll', 'No'),
                   final_ds=row['final_ds'], total_dx=row['total_dx'], total_dy=row['total_dy'],
                   road_expulsion=[], road_barrier=[])

    if road_tree is not None and len(valid_bldg_geoms) > 0:
        valid_bldg_tree = STRtree(valid_bldg_geoms)
        b_idx_query, r_idx_query = road_tree.query(shapely.buffer(valid_bldg_geoms, CONFIG.neighbor_search_radius),
                                                   predicate='intersects')

        for b_idx_mapped, r_idx in zip(b_idx_query, r_idx_query):
            real_b_idx = valid_indices[b_idx_mapped]

            # 【V6.9】如果该建筑是收费站，免疫一切马路排斥力！
            if G.nodes[real_b_idx]['is_toll'] == 'Yes': continue

            b_geom = valid_bldg_geoms[b_idx_mapped]
            r_geom, r_discount = road_geoms[r_idx], road_discounts[r_idx]
            c_line = road_centerlines[r_idx]  # 使用路网中心线提供准确的斥力方向

            try:
                if b_geom.intersects(r_geom):
                    # 【V6.9】修复梯度消失：从马路中心线寻找最近点，保证方向必定朝外
                    nearest_pt_on_line = shapely.ops.nearest_points(c_line, b_geom.centroid)[0]
                    gx, gy = b_geom.centroid.x - nearest_pt_on_line.x, b_geom.centroid.y - nearest_pt_on_line.y
                    norm_g = math.hypot(gx, gy)
                    if norm_g < 1e-5: gx, gy, norm_g = 1e-5, 1e-5, 1.0  # 兜底防止除0
                    gx_norm, gy_norm = gx / norm_g, gy / norm_g

                    pierced_geom = b_geom.intersection(r_geom)
                    lines = [pierced_geom] if pierced_geom.geom_type in ['LineString', 'MultiLineString'] else []
                    if hasattr(pierced_geom, 'geoms'): lines = [g for g in pierced_geom.geoms if
                                                                g.geom_type == 'LineString']
                    max_pierce_depth = max(
                        [seg.centroid.distance(b_geom.exterior) for seg in lines if seg.length >= 0.01], default=0.0)

                    if max_pierce_depth > CONFIG.max_tolerable_depth:
                        b_buffer = b_geom.buffer(max_pierce_depth * 1.2)
                        neighbors_idx = valid_bldg_tree.query(b_buffer, predicate='intersects')
                        occupied_area = sum(
                            b_buffer.intersection(valid_bldg_geoms[n]).area for n in neighbors_idx if n != b_idx_mapped)
                        if (occupied_area / (b_buffer.area - b_geom.area + 1e-9)) <= CONFIG.max_crowd_ratio:
                            G.nodes[real_b_idx]['road_expulsion'].append(
                                {'geom': r_geom, 'gx': gx_norm, 'gy': gy_norm, 'discount': r_discount})
                            G.nodes[real_b_idx]['c_status'] = 'Conflict'
                    else:
                        G.nodes[real_b_idx]['road_expulsion'].append(
                            {'geom': r_geom, 'gx': gx_norm, 'gy': gy_norm, 'discount': r_discount})
                        G.nodes[real_b_idx]['c_status'] = 'Conflict'
                else:
                    dist = b_geom.distance(r_geom)
                    G.nodes[real_b_idx]['road_barrier'].append(
                        {'geom': r_geom, 'orig_dist': dist, 'discount': r_discount})
            except:
                pass

    for u, v, weight in overlap_edges_list:
        if u not in drop_indices and v not in drop_indices:
            G.add_edge(u, v, edge_type='overlap', weight=weight)

    if len(valid_bldg_geoms) > 0:
        n_left, n_right = tree.query(shapely.buffer(valid_bldg_geoms, CONFIG.neighbor_search_radius),
                                     predicate='intersects')
        mask_n = n_left < n_right
        valid_idx_map = {i: idx for i, idx in enumerate(valid_indices)}

        for i, j in zip(n_left[mask_n], n_right[mask_n]):
            u, v = valid_idx_map.get(i), valid_idx_map.get(j)
            if u is None or v is None: continue
            if (u, v) not in overlap_edges_set:
                dist = geoms[u].distance(geoms[v])
                if dist <= CONFIG.neighbor_search_radius:
                    if road_tree is not None and len(
                            road_tree.query(shapely.LineString([geoms[u].centroid, geoms[v].centroid]),
                                            predicate='intersects')) > 0:
                        continue
                    G.add_edge(u, v, edge_type='neighbor', orig_dist=dist, weight=1.0 / (dist + 1.0))
    return G, gdf_bldg


# ==========================================
# 4. [V6.9 能量耦合智能引擎核心算法]
# ==========================================
def _optimize_single_component(subgraph):
    nodes = list(subgraph.nodes())
    n_nodes = len(nodes)
    if n_nodes < 1 or not any(subgraph.nodes[n].get('c_status') == 'Conflict' for n in nodes): return None

    node_to_idx = {n: i for i, n in enumerate(nodes)}
    priorities = np.array([subgraph.nodes[n]['priority'] for n in nodes])
    is_anchor = np.array([subgraph.nodes[n]['is_anchor'] for n in nodes])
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
            jit = np.random.uniform(-CONFIG.jitter_mag, CONFIG.jitter_mag)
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

        # 1. 缩放应变能 (防过度缩小)
        scale_strain = 1.0 - ds
        res_scale = ((np.exp(
            CONFIG.k_strain_hardening * scale_strain) - 1.0) / CONFIG.k_strain_hardening) * base_w_ds * stiffness_multiplier

        # 2. 缩放诱导平移润滑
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
                edge_res_ovp[overlap_mask] = CONFIG.w_overlap * (1.0 - np.exp(-CONFIG.k_penalty_steepness * rovp))
            if np.any(~overlap_mask):
                edge_res_ovp[~overlap_mask] = np.maximum(0, 1.0 - dists[~overlap_mask]) * (CONFIG.w_overlap * 0.05)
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
                        # 【V6.9】主动逃逸场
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
# 5. 平差管线调度与精度评价
# ==========================================
def run_graph_optimization_v5(gdf, road_gdf=None, silent=False):
    if not silent: logger.info(">>> [Phase 2] 启动图网引擎：解算能量耦合全局引力场...")

    current_gdf = gdf.copy()
    current_gdf['orig_idx'] = current_gdf.index
    current_gdf['total_dx'], current_gdf['total_dy'], current_gdf['final_ds'] = 0.0, 0.0, 1.0

    orig_w_barrier, orig_w_overlap = CONFIG.w_neighbor_barrier, CONFIG.w_overlap

    for iteration in range(CONFIG.max_outer_iterations):
        if not silent: logger.info(
            f"\n[======== 开始第 {iteration + 1}/{CONFIG.max_outer_iterations} 轮全局平差 ========]")

        if iteration == 0:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = orig_w_barrier * CONFIG.relax_phase1_barrier_ratio, orig_w_overlap * CONFIG.relax_phase1_overlap_ratio
        elif iteration == 1:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = orig_w_barrier * 0.8, orig_w_overlap * 1.0
        else:
            CONFIG.w_neighbor_barrier, CONFIG.w_overlap = orig_w_barrier * CONFIG.relax_phase3_barrier_ratio, orig_w_overlap * CONFIG.relax_phase3_overlap_ratio

        current_gdf = current_gdf.reset_index(drop=True)
        G, current_gdf = build_constraint_graph(current_gdf, road_gdf)

        if iteration > 0:
            safe_locked_count = 0
            for n_id in list(G.nodes()):
                if G.nodes[n_id].get('c_status') == 'Safe':
                    G.nodes[n_id]['is_anchor'] = True
                    G.nodes[n_id]['priority'] *= 100.0
                    current_gdf.at[n_id, 'is_anchor'] = True
                    safe_locked_count += 1
            if not silent:
                logger.info(f"   -> 🔒 绝对锚点生效：本轮将 {safe_locked_count} 个已处于安全状态的建筑固化为墙。")

        components = list(nx.connected_components(G))
        task_subgraphs = [G.subgraph(c).copy() for c in components if
                          len(c) >= 1 and any(G.nodes[n].get('c_status') == 'Conflict' for n in c)]
        if not task_subgraphs: break

        with parallel_backend('loky', n_jobs=CONFIG.n_jobs):
            results = Parallel(verbose=0 if silent else 1)(
                delayed(_optimize_single_component)(sub) for sub in task_subgraphs)

        moved_count = 0
        for r in results:
            if r is not None:
                for n_id, data in r.items():
                    current_gdf.at[n_id, 'geometry'] = data['geom']
                    current_gdf.at[n_id, 'total_dx'] += data['dx']
                    current_gdf.at[n_id, 'total_dy'] += data['dy']
                    current_gdf.at[n_id, 'final_ds'] *= data['ds']
                    moved_count += 1

        if not silent: logger.info(f"   -> 本轮成功平差了 {moved_count} 个多边形。")
        current_gdf = current_gdf[current_gdf['c_status'] != 'Deleted'].copy()

    CONFIG.w_neighbor_barrier, CONFIG.w_overlap = orig_w_barrier, orig_w_overlap
    current_gdf = current_gdf.set_index('orig_idx')
    current_gdf.index.name = None
    current_gdf['opt_dx'], current_gdf['opt_dy'], current_gdf['opt_ds'] = current_gdf['total_dx'].round(3), current_gdf[
        'total_dy'].round(3), current_gdf['final_ds'].round(3)

    return current_gdf


def calculate_metrics(gdf_orig, gdf_opt, gdf_road=None, silent=False):
    if not silent: logger.info(">>> 正在生成七维深度量化精度评估报告...")

    def get_overlap_pairs_with_area(gdf):
        geoms, idx_array = gdf.geometry.values, gdf.index.values
        tree = STRtree(geoms)
        left_idx, right_idx = tree.query(geoms, predicate='intersects')
        mask = left_idx < right_idx
        left_idx, right_idx = left_idx[mask], right_idx[mask]
        overlaps = {}
        for i, j in zip(left_idx, right_idx):
            try:
                ia = geoms[i].intersection(geoms[j]).area
                if ia > 0.01: overlaps[tuple(sorted([idx_array[i], idx_array[j]]))] = ia
            except:
                pass
        return overlaps

    def get_road_encroachment(bldg_gdf, road_gdf):
        if road_gdf is None or road_gdf.empty: return 0.0
        b_geoms = bldg_gdf.geometry.values
        r_geoms = road_gdf.geometry.values
        tree = STRtree(r_geoms)
        b_idx, r_idx = tree.query(b_geoms, predicate='intersects')
        total_overlap = 0.0
        for i, j in zip(b_idx, r_idx):
            try:
                total_overlap += b_geoms[i].intersection(r_geoms[j]).area
            except:
                pass
        return total_overlap

    deleted_count = len(gdf_orig) - len(gdf_opt)
    retention_rate = (len(gdf_opt) / len(gdf_orig)) * 100
    survivor_indices = gdf_opt.index
    gdf_orig_survivors = gdf_orig.loc[survivor_indices].copy()

    overlaps_before = get_overlap_pairs_with_area(gdf_orig_survivors)
    overlaps_after = get_overlap_pairs_with_area(gdf_opt)

    ovp_area_before = sum(overlaps_before.values())
    ovp_area_after = sum(overlaps_after.values())
    crr = ((ovp_area_before - ovp_area_after) / max(ovp_area_before, 1e-9)) * 100

    pairs_before, pairs_after = set(overlaps_before.keys()), set(overlaps_after.keys())
    total_initial_pairs = len(pairs_before)

    resolved_pairs = pairs_before - pairs_after
    completely_resolved_count = len(resolved_pairs)
    resolved_area_cleared = sum(overlaps_before[p] for p in resolved_pairs)

    new_conflict_pairs = pairs_after - pairs_before
    new_conflicts_count = len(new_conflict_pairs)
    ripple_area_created = sum(overlaps_after[p] for p in new_conflict_pairs)

    remaining_pairs = pairs_before & pairs_after
    partially_reduced_count = sum(1 for p in remaining_pairs if overlaps_after[p] < overlaps_before[p] - 0.05)

    pct_resolved = (completely_resolved_count / max(total_initial_pairs, 1)) * 100
    pct_reduced = (partially_reduced_count / max(total_initial_pairs, 1)) * 100

    dx, dy = gdf_opt['opt_dx'].fillna(0).values, gdf_opt['opt_dy'].fillna(0).values
    displacements = np.hypot(dx, dy)
    rmse = np.sqrt(np.mean(displacements ** 2)) if len(displacements) > 0 else 0.0
    max_shift = np.max(displacements) if len(displacements) > 0 else 0.0

    avg_iou = 1.0
    moved_mask = displacements > 0.05
    moved_indices = gdf_opt[moved_mask].index
    if len(moved_indices) > 0:
        sample_indices = np.random.choice(moved_indices, min(1000, len(moved_indices)), replace=False)
        iou_list = []
        for idx in sample_indices:
            try:
                g_orig, g_new = gdf_orig_survivors.loc[idx, 'geometry'], gdf_opt.loc[idx, 'geometry']
                union_a = g_orig.union(g_new).area
                if union_a > 0: iou_list.append(g_orig.intersection(g_new).area / union_a)
            except:
                pass
        if iou_list: avg_iou = np.mean(iou_list)

    road_encroach_before = get_road_encroachment(gdf_orig_survivors, gdf_road)
    road_encroach_after = get_road_encroachment(gdf_opt, gdf_road)
    rer = ((
                       road_encroach_before - road_encroach_after) / road_encroach_before) * 100 if road_encroach_before > 0 else 0.0

    ds = gdf_opt['opt_ds'].fillna(1.0).values
    avg_scale = np.mean(ds) if len(ds) > 0 else 1.0
    min_scale_used = np.min(ds) if len(ds) > 0 else 1.0
    area_before_scale = gdf_orig_survivors.geometry.area.sum()
    area_after_scale = gdf_opt.geometry.area.sum()
    area_loss_pct = ((area_before_scale - area_after_scale) / area_before_scale) * 100 if area_before_scale > 0 else 0.0

    metrics_dict = {'crr': crr, 'rmse': rmse, 'iou': avg_iou, 'pct_resolved': pct_resolved,
                    'new_conflicts': new_conflicts_count, 'road_encroach_after': road_encroach_after}

    if not silent:
        logger.info("=" * 75)
        logger.info("📐 空间平差引擎 - 能量耦合智能终版 (主动逃逸 + 收费站豁免)")
        logger.info("-" * 75)
        logger.info(f" [维 1] 数据留存率 (Retention)    : {retention_rate:.2f}% (熔断删除 {deleted_count} 栋碎片)")
        logger.info(
            f" [维 2] 宏观冲突消除率 (Area CRR) : {crr:.2f}% ({ovp_area_before:.1f} -> {ovp_area_after:.1f} m²)")
        logger.info(f" [维 3] 微观冲突演化与溯源 (Conflict Evolution):")
        logger.info(f"        ▶ 初始存在冲突 : {total_initial_pairs} 对建筑")
        logger.info(
            f"        ✅ 彻底分离     : {completely_resolved_count} 对 (占比 {pct_resolved:.1f}%) -> 释放死锁面积: {resolved_area_cleared:.1f} m²")
        logger.info(f"        📉 面积缓解     : {partially_reduced_count} 对 (占比 {pct_reduced:.1f}%)")
        logger.info(
            f"        🚨 涟漪新生     : {new_conflicts_count} 对 -> 仅产生擦边面积: {ripple_area_created:.1f} m²")
        logger.info(f" [维 4] 位置保真度 (Positional)   : RMSE = {rmse:.3f} m, 最大单体漂移 = {max_shift:.3f} m")
        logger.info(f" [维 5] 形态保持度 (Avg IoU)      : {avg_iou:.4f}")
        logger.info(
            f" [维 6] 路网侵占消除率 (Road RER) : {rer:.2f}% ({road_encroach_before:.1f} -> {road_encroach_after:.1f} m²)")
        logger.info(
            f" [维 7] 面积保真度 (Area Scale)   : 平均缩放率 = {avg_scale:.4f} (极限下探 {min_scale_used:.4f}) | 全局损耗 = {area_loss_pct:.2f}%")
        logger.info("=" * 75)
    return metrics_dict
