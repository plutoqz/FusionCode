import copy
import math
import time

import numpy as np
import pandas as pd
import shapely
from shapely.affinity import scale, translate
from shapely.ops import nearest_points, unary_union
from shapely.strtree import STRtree

import models.spatial_optimizer as spatial_optimizer


def z1r3_overrides():
    return {
        "overlap_min_area": 0.0,
        "road_conflict_road_expulsion_multiplier": 2.0,
        "road_conflict_road_barrier_multiplier": 1.6,
        "road_conflict_neighbor_multiplier": 0.45,
        "road_conflict_small_overlap_multiplier": 0.5,
        "road_conflict_small_overlap_area": 0.5,
    }


def snapshot_config():
    return copy.deepcopy(spatial_optimizer.CONFIG)


def restore_config(snapshot):
    for key, value in vars(snapshot).items():
        setattr(spatial_optimizer.CONFIG, key, value)


def apply_overrides(overrides):
    for key, value in overrides.items():
        setattr(spatial_optimizer.CONFIG, key, value)


def ensure_opt_fields(gdf):
    out = gdf.copy()
    defaults = {
        "opt_dx": 0.0,
        "opt_dy": 0.0,
        "opt_ds": 1.0,
        "final_ds": 1.0,
    }
    for column, default_value in defaults.items():
        if column not in out.columns:
            out[column] = default_value
        else:
            out[column] = out[column].fillna(default_value)
    return out


def road_pair_summary(bldg_gdf, road_gdf):
    if bldg_gdf is None or bldg_gdf.empty or road_gdf is None or road_gdf.empty:
        return {"pairs": 0, "buildings": 0, "area": 0.0}
    b_geoms = bldg_gdf.geometry.values
    r_geoms = road_gdf.geometry.values
    rtree = STRtree(r_geoms)
    b_idx, r_idx = rtree.query(b_geoms, predicate="intersects")
    if len(b_idx) == 0:
        return {"pairs": 0, "buildings": 0, "area": 0.0}
    try:
        inter = shapely.intersection(b_geoms[b_idx], r_geoms[r_idx])
        areas = np.nan_to_num(shapely.area(inter), nan=0.0, posinf=0.0, neginf=0.0)
        area = float(np.sum(areas))
    except Exception:
        area = 0.0
        for i, j in zip(b_idx, r_idx):
            try:
                area += float(b_geoms[int(i)].intersection(r_geoms[int(j)]).area)
            except Exception:
                pass
    return {
        "pairs": int(len(b_idx)),
        "buildings": int(len(set(map(int, b_idx.tolist() if hasattr(b_idx, "tolist") else b_idx)))),
        "area": float(area),
    }


def road_conflict_indices(bldg_gdf, road_gdf):
    if bldg_gdf is None or bldg_gdf.empty or road_gdf is None or road_gdf.empty:
        return []
    b_geoms = bldg_gdf.geometry.values
    r_geoms = road_gdf.geometry.values
    rtree = STRtree(r_geoms)
    b_idx, r_idx = rtree.query(b_geoms, predicate="intersects")
    if len(b_idx) == 0:
        return []
    stats = {}
    for bi, ri in zip(b_idx, r_idx):
        bi = int(bi)
        ri = int(ri)
        stats.setdefault(bi, {"count": 0, "area": 0.0})
        stats[bi]["count"] += 1
        try:
            stats[bi]["area"] += float(b_geoms[bi].intersection(r_geoms[ri]).area)
        except Exception:
            pass
    ordered_pos = sorted(stats.keys(), key=lambda p: (stats[p]["count"], stats[p]["area"]), reverse=True)
    index_arr = bldg_gdf.index.to_numpy()
    return [index_arr[pos] for pos in ordered_pos]


def single_geom_road_stats(geom, road_geoms, road_tree):
    if geom is None or geom.is_empty:
        return 0, 0.0, []
    hit = road_tree.query(geom, predicate="intersects")
    count = int(len(hit))
    area = 0.0
    for ri in hit:
        try:
            area += float(geom.intersection(road_geoms[int(ri)]).area)
        except Exception:
            pass
    return count, float(area), [int(x) for x in hit]


def local_building_overlap_stats(candidate_geom, gdf, bldg_tree, self_pos, radius):
    geoms = gdf.geometry.values
    idxs = bldg_tree.query(candidate_geom.buffer(float(radius)), predicate="intersects")
    pair_count = 0
    area_sum = 0.0
    for pos in idxs:
        pos = int(pos)
        if pos == self_pos:
            continue
        other = geoms[pos]
        try:
            if not candidate_geom.intersects(other):
                continue
            inter_area = float(candidate_geom.intersection(other).area)
            pair_count += 1
            area_sum += max(0.0, inter_area)
        except Exception:
            continue
    return int(pair_count), float(area_sum)


def safe_iou(g1, g2):
    try:
        union_area = g1.union(g2).area
        if union_area <= 0:
            return 1.0
        return float(g1.intersection(g2).area / union_area)
    except Exception:
        return 0.0


def escape_direction(building_geom, local_road_geoms):
    centroid = building_geom.centroid
    if not local_road_geoms:
        return 0.0, 0.0
    try:
        boundary_parts = []
        for road_geom in local_road_geoms:
            boundary_parts.append(road_geom.boundary if hasattr(road_geom, "boundary") else road_geom)
        road_boundary = unary_union(boundary_parts)
        p_road, _ = nearest_points(road_boundary, centroid)
        vx = centroid.x - p_road.x
        vy = centroid.y - p_road.y
        norm = math.hypot(vx, vy)
        if norm > 1e-8:
            return vx / norm, vy / norm
    except Exception:
        pass
    try:
        road_union = unary_union(local_road_geoms)
        vx = centroid.x - road_union.centroid.x
        vy = centroid.y - road_union.centroid.y
        norm = math.hypot(vx, vy)
        if norm > 1e-8:
            return vx / norm, vy / norm
    except Exception:
        pass
    return 0.0, 0.0


def road_tail_refinement(
    gdf,
    roads,
    max_passes=2,
    max_buildings=6000,
    steps=(0.2, 0.4, 0.6, 0.8, 1.0),
    scales=(1.0, 0.995, 0.99, 0.985, 0.98),
    local_radius=12.0,
    min_iou=0.955,
    max_extra_area_loss_pct=1.5,
    allow_building_pair_increase=0,
    area_regression_tol=0.02,
    silent=True,
):
    out = ensure_opt_fields(gdf)
    if roads is None or roads.empty or out.empty:
        return out, {"enabled": True, "skipped": True, "reason": "empty buildings or roads"}

    before_global = road_pair_summary(out, roads)
    road_geoms = roads.geometry.values
    road_tree = STRtree(road_geoms)

    tested = 0
    accepted = 0
    pass_logs = []
    start = time.time()

    for pass_no in range(int(max_passes)):
        conflict_ids = road_conflict_indices(out, roads)
        if max_buildings and len(conflict_ids) > int(max_buildings):
            conflict_ids = conflict_ids[: int(max_buildings)]
        if not conflict_ids:
            pass_logs.append({"pass": pass_no + 1, "candidates": 0, "accepted": 0})
            break

        bldg_tree = STRtree(out.geometry.values)
        index_arr = out.index.to_numpy()
        index_to_pos = {idx: pos for pos, idx in enumerate(index_arr)}
        pass_accept = 0

        for idx in conflict_ids:
            if idx not in index_to_pos:
                continue
            self_pos = index_to_pos[idx]
            orig_geom = out.at[idx, "geometry"]
            if orig_geom is None or orig_geom.is_empty:
                continue

            before_pair, before_road_area, hit_roads = single_geom_road_stats(orig_geom, road_geoms, road_tree)
            if before_pair <= 0:
                continue

            local_roads = [road_geoms[i] for i in hit_roads]
            ux, uy = escape_direction(orig_geom, local_roads)
            if abs(ux) + abs(uy) <= 1e-8:
                continue

            before_bpair, before_barea = local_building_overlap_stats(orig_geom, out, bldg_tree, self_pos, local_radius)
            base_area = float(orig_geom.area) if orig_geom.area > 0 else 1.0

            best = None
            for step in steps:
                for ds in scales:
                    tested += 1
                    try:
                        cand = orig_geom
                        if abs(float(ds) - 1.0) > 1e-9:
                            cand = scale(cand, xfact=float(ds), yfact=float(ds), origin="centroid")
                        if abs(float(step)) > 1e-9:
                            cand = translate(cand, xoff=float(step) * ux, yoff=float(step) * uy)
                        if cand is None or cand.is_empty or not cand.is_valid:
                            cand = cand.buffer(0)
                        if cand is None or cand.is_empty:
                            continue
                    except Exception:
                        continue

                    iou = safe_iou(orig_geom, cand)
                    if iou < float(min_iou):
                        continue
                    area_loss_pct = ((base_area - float(cand.area)) / base_area) * 100.0
                    if area_loss_pct > float(max_extra_area_loss_pct):
                        continue

                    after_pair, after_road_area, _ = single_geom_road_stats(cand, road_geoms, road_tree)
                    if after_pair >= before_pair:
                        continue
                    if after_road_area > before_road_area + float(area_regression_tol):
                        continue

                    after_bpair, after_barea = local_building_overlap_stats(cand, out, bldg_tree, self_pos, local_radius)
                    if after_bpair > before_bpair + int(allow_building_pair_increase):
                        continue
                    if after_barea > before_barea + float(area_regression_tol):
                        continue

                    score = (
                        (before_pair - after_pair) * 10000.0
                        + (before_road_area - after_road_area) * 10.0
                        - max(0.0, after_barea - before_barea) * 100.0
                        + iou
                    )
                    if best is None or score > best[0]:
                        best = (score, cand, float(step) * ux, float(step) * uy, float(ds))

            if best is not None:
                _, best_geom, dx, dy, ds = best
                out.at[idx, "geometry"] = best_geom
                out.at[idx, "opt_dx"] = float(out.at[idx, "opt_dx"]) + float(dx)
                out.at[idx, "opt_dy"] = float(out.at[idx, "opt_dy"]) + float(dy)
                out.at[idx, "opt_ds"] = float(out.at[idx, "opt_ds"]) * float(ds)
                if "final_ds" in out.columns:
                    out.at[idx, "final_ds"] = float(out.at[idx, "final_ds"]) * float(ds)
                accepted += 1
                pass_accept += 1

        pass_after = road_pair_summary(out, roads)
        pass_logs.append(
            {
                "pass": pass_no + 1,
                "candidates": int(len(conflict_ids)),
                "accepted": int(pass_accept),
                "road_pairs_after": int(pass_after["pairs"]),
                "road_area_after": float(pass_after["area"]),
            }
        )
        if not silent:
            print(
                f"    RoadTail pass {pass_no + 1}: candidates={len(conflict_ids)} accepted={pass_accept} "
                f"road_pairs={pass_after['pairs']} road_area={pass_after['area']:.3f}",
                flush=True,
            )
        if pass_accept == 0:
            break

    after_global = road_pair_summary(out, roads)
    summary = {
        "enabled": True,
        "skipped": False,
        "elapsed_sec": float(time.time() - start),
        "tested_candidates": int(tested),
        "accepted_buildings": int(accepted),
        "road_pairs_before": int(before_global["pairs"]),
        "road_pairs_after": int(after_global["pairs"]),
        "road_pairs_delta": int(before_global["pairs"] - after_global["pairs"]),
        "road_buildings_before": int(before_global["buildings"]),
        "road_buildings_after": int(after_global["buildings"]),
        "road_area_before_m2": float(before_global["area"]),
        "road_area_after_m2": float(after_global["area"]),
        "road_area_delta_m2": float(before_global["area"] - after_global["area"]),
        "passes": pass_logs,
    }
    return out, summary
