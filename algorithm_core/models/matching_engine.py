#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Cartographic Prior-Constrained Matcher V8 (The Ultimate Fusion Engine)
[动态级联扩展版：支持按输入顺序动态继承与几何优先]
"""

import os
import math
import logging
import concurrent.futures
import re
from dataclasses import dataclass
from typing import Dict, List, Tuple, Any, Optional

import numpy as np
import pandas as pd
import geopandas as gpd
import networkx as nx
from shapely.geometry import LineString
from shapely.validation import make_valid
from shapely.ops import unary_union
import shapely.affinity

logger = logging.getLogger(__name__)


# =========================================================
# 参数配置
# =========================================================
@dataclass
class MatchConfig:
    parallel_backend: str = "process"
    workers: int = max(1, min(12, (os.cpu_count() or 4) - 1))

    # Shift 召回容差
    shift_anchor_iou: float = 0.40
    shift_grid_size: float = 300.0
    max_shift_residual_norm: float = 6.0
    enable_anchor_recall: bool = True
    anchor_min_groups: int = 1
    anchor_recall_min_group_score: float = 0.42
    anchor_recall_max_shift_m: float = 12.0
    anchor_recall_min_cover: float = 0.20
    anchor_recall_min_iou: float = 0.10
    anchor_recall_min_explain: float = 0.24
    anchor_recall_min_area_ratio: float = 0.28
    anchor_recall_min_fit: float = 0.30

    fan_min_cover_small: float = 0.20
    fan_min_iou_fallback: float = 0.10
    weak_min_cover: float = 0.05
    weak_min_iou: float = 0.05

    enable_road_cut: bool = True
    road_highway_col: str = "highway"
    major_roads: Tuple[str, ...] = ("motorway", "trunk", "primary", "secondary")
    exemption_cover_small: float = 0.15

    # 预锁与阈值
    lock_single_min_strict_score: float = 0.46
    lock_single_min_cover: float = 0.32
    lock_single_min_iou: float = 0.20
    lock_single_min_fit: float = 0.35
    lock_single_min_area_ratio: float = 0.28
    lock_single_min_mutual_explain: float = 0.26
    lock_mutual_min_gap: float = 0.15
    lock_mutual_min_adv_ratio: float = 2.50

    thresh_1_to_1: float = 0.40
    thresh_1_to_N: float = 0.44
    thresh_M_to_N: float = 0.47
    large_group_penalty: float = 0.005
    max_dynamic_threshold: float = 0.58

    min_closure_accept_1to1: float = 0.30
    min_closure_accept_multi: float = 0.25
    min_purity_accept_multi: float = 0.12
    min_coarse_accept_multi: float = 0.18
    min_detail_accept_multi: float = 0.18

    min_macro_iou_accept_multi: float = 0.20
    min_explain_accept_multi: float = 0.25
    max_dominant_edge_ratio: float = 0.85
    max_weak_member_ratio: float = 0.40

    min_support_accept_1to1: float = 0.36
    min_fit_accept_1to1: float = 0.30
    min_explain_accept_1to1: float = 0.24
    min_macro_iou_accept_1to1: float = 0.18
    min_support_accept_multi: float = 0.30

    split_margin_reward: float = 0.015
    split_margin_soft: float = 0.005
    max_split_candidates: int = 5
    cycle_peel_top_k: int = 3
    cycle_peel_gain: float = 0.006
    cut_bridge_top_k: int = 2
    invalid_child_penalty: float = 0.08

    enable_residual_priority_resolve: bool = True
    residual_conflict_cover: float = 0.60
    residual_overlap_cover: float = 0.15
    residual_overlap_area_min: float = 6.0
    residual_overlap_iou: float = 0.18

    weak_member_cover_threshold: float = 0.22
    min_detail_q25_accept_1toN: float = 0.30
    min_detail_min_accept_1toN: float = 0.12
    max_weak_detail_area_share: float = 0.12

    weak_core_join_min_cover: float = 0.10
    weak_core_join_min_leaf_explain: float = 0.20
    weak_core_join_min_strict_score: float = 0.26
    weak_core_join_reject_leaf_explain: float = 0.16
    weak_core_join_reject_strict_score: float = 0.22

    name_aliases: Tuple[str, ...] = ("name", "Name", "NAME", "bld_name", "building_n")
    height_aliases: Tuple[str, ...] = ("height", "Height", "HEIGHT", "building_h", "bld_h", "H_Raster")
    levels_aliases: Tuple[str, ...] = ("levels", "Levels", "LEVELS", "floors", "num_floors", "building_l")
    class_aliases: Tuple[str, ...] = ("building", "type", "class", "use", "function", "CATEGORY")


# =========================================================
# Geometry / CRS / Helpers
# =========================================================
def safe_make_valid(geom):
    if geom is None: return None
    try:
        if geom.is_empty: return None
        if geom.is_valid: return geom
        fixed = make_valid(geom)
        if fixed is not None and not fixed.is_empty and fixed.is_valid: return fixed
        fixed = geom.buffer(0)
        if fixed is not None and not fixed.is_empty and fixed.is_valid: return fixed
    except Exception:
        pass
    return None


def extract_base_features(gdf: gpd.GeoDataFrame, prefix: str) -> pd.DataFrame:
    df = pd.DataFrame(index=gdf.index)
    df[f"{prefix}_id"] = np.arange(len(gdf), dtype=np.int64)
    df["area"] = gdf.geometry.area
    df["length"] = gdf.geometry.length
    cent = gdf.geometry.centroid
    df["cx"], df["cy"] = cent.x, cent.y
    df["compactness"] = (4.0 * math.pi * df["area"]) / (df["length"] ** 2 + 1e-9)

    bounds = gdf.geometry.bounds
    df["minx"], df["miny"] = bounds["minx"].to_numpy(), bounds["miny"].to_numpy()
    df["maxx"], df["maxy"] = bounds["maxx"].to_numpy(), bounds["maxy"].to_numpy()
    df["width"] = df["maxx"] - df["minx"]
    df["height_box"] = df["maxy"] - df["miny"]
    df["aspect_ratio"] = np.maximum(df["width"], df["height_box"]) / (np.minimum(df["width"], df["height_box"]) + 1e-9)
    df["quality"] = np.where(df["area"] < 10, 0.50, np.where(df["compactness"] < 0.05, 0.80, 1.00))
    return df


def area_ratio_similarity(a1: np.ndarray, a2: np.ndarray) -> np.ndarray:
    return np.minimum(a1, a2) / (np.maximum(a1, a2) + 1e-9)


def dynamic_group_threshold(n_g: int, n_m: int, cfg: MatchConfig) -> float:
    base = cfg.thresh_1_to_1 if n_g == 1 and n_m == 1 else (
        cfg.thresh_1_to_N if n_g == 1 or n_m == 1 else cfg.thresh_M_to_N)
    thr = base + cfg.large_group_penalty * math.log1p(max(0, n_g + n_m - 2))
    return min(cfg.max_dynamic_threshold, thr)


def decide_rel_type(g_ids: List[int], m_ids: List[int]) -> str:
    if len(g_ids) == 1 and len(m_ids) == 1: return "1:1"
    if len(g_ids) == 1 and len(m_ids) > 1: return "1:N"
    if len(g_ids) > 1 and len(m_ids) == 1: return "N:1"
    return "M:N"


def tokenize_source_tokens(*values: Any) -> List[str]:
    tokens: List[str] = []
    for value in values:
        if value is None or pd.isna(value):
            continue
        tokens.extend([tok for tok in re.split(r"[^A-Z0-9]+", str(value).upper()) if tok])
    return tokens


def source_priority_from_values(*values: Any) -> int:
    priority = 0
    for token in tokenize_source_tokens(*values):
        if token == "OSM":
            priority = max(priority, 3)
        elif token in {"GG", "GOOGLE"}:
            priority = max(priority, 2)
        elif token in {"MS", "MICROSOFT"}:
            priority = max(priority, 1)
    return priority


def normalize_source_labels(*values: Any) -> List[str]:
    tokens = set(tokenize_source_tokens(*values))
    labels: List[str] = []
    if "OSM" in tokens:
        labels.append("OSM")
    if "GG" in tokens or "GOOGLE" in tokens:
        labels.append("GG")
    if "MS" in tokens or "MICROSOFT" in tokens:
        labels.append("MS")
    return labels


def merge_source_labels(*values: Any, default: Optional[str] = None) -> Optional[str]:
    labels = normalize_source_labels(*values)
    if labels:
        return "+".join(labels)
    return default


def choose_detail_side(g_ids: List[int], m_ids: List[int], g_nodes: dict, m_nodes: dict) -> str:
    # In the current pipeline, target is always the higher-priority source for 1:1.
    if len(g_ids) == 1 and len(m_ids) == 1:
        return "M"

    if len(g_ids) > len(m_ids):
        return "G"
    if len(m_ids) > len(g_ids):
        return "M"

    mean_area_g = np.mean([g_nodes[g]["area"] for g in g_ids]) if g_ids else 1e18
    mean_area_m = np.mean([m_nodes[m]["area"] for m in m_ids]) if m_ids else 1e18
    if mean_area_g < mean_area_m * 0.90:
        return "G"
    if mean_area_m < mean_area_g * 0.90:
        return "M"

    mean_q_g = np.mean([g_nodes[g]["quality"] for g in g_ids]) if g_ids else 0.0
    mean_q_m = np.mean([m_nodes[m]["quality"] for m in m_ids]) if m_ids else 0.0
    if abs(mean_q_g - mean_q_m) < 0.10:
        return "M"

    return "M" if mean_q_m > mean_q_g else "G"


def weighted_mean(vals, weights) -> float:
    vals, weights = np.asarray(vals, dtype=float), np.asarray(weights, dtype=float)
    if vals.size == 0: return 0.0
    sw = weights.sum()
    if sw <= 1e-9: return float(vals.mean())
    return float(np.dot(vals, weights) / (sw + 1e-9))


# =========================================================
# 边缘生成与候选对计算
# =========================================================
def build_shift_grid_from_raw_overlap(raw_join: pd.DataFrame, gg: gpd.GeoDataFrame, ms: gpd.GeoDataFrame,
                                      cfg: MatchConfig) -> Tuple[pd.DataFrame, float, float]:
    anchors = raw_join[raw_join["iou"] >= cfg.shift_anchor_iou].copy()
    if anchors.empty: return pd.DataFrame(columns=["grid_x", "grid_y", "dx", "dy"]), 0.0, 0.0
    gg_cx, gg_cy = gg["cx"].to_numpy(), gg["cy"].to_numpy()
    ms_cx, ms_cy = ms["cx"].to_numpy(), ms["cy"].to_numpy()
    anchors["dx"] = ms_cx[anchors["m_id"].to_numpy()] - gg_cx[anchors["g_id"].to_numpy()]
    anchors["dy"] = ms_cy[anchors["m_id"].to_numpy()] - gg_cy[anchors["g_id"].to_numpy()]
    anchors["grid_x"] = (gg_cx[anchors["g_id"].to_numpy()] // cfg.shift_grid_size).astype(int)
    anchors["grid_y"] = (gg_cy[anchors["g_id"].to_numpy()] // cfg.shift_grid_size).astype(int)
    grid_shift = anchors.groupby(["grid_x", "grid_y"])[["dx", "dy"]].median().reset_index()
    return grid_shift, float(anchors["dx"].median()), float(anchors["dy"].median())


def generate_candidate_edges_v8(gg: gpd.GeoDataFrame, ms: gpd.GeoDataFrame, roads: Optional[gpd.GeoDataFrame],
                                cfg: MatchConfig) -> Tuple[pd.DataFrame, gpd.GeoSeries]:
    raw_join = gpd.sjoin(gg[["g_id", "geometry"]], ms[["m_id", "geometry"]], predicate="intersects",
                         how="inner").reset_index(drop=True)
    g_geom, m_geom = gg.geometry.reset_index(drop=True), ms.geometry.reset_index(drop=True)
    g_area, m_area = gg["area"].to_numpy(), ms["area"].to_numpy()

    if raw_join.empty:
        return raw_join, gpd.GeoSeries([], crs=gg.crs)

    g_idx_raw, m_idx_raw = raw_join["g_id"].to_numpy(), raw_join["m_id"].to_numpy()
    gs_g_raw = gpd.GeoSeries(g_geom.iloc[g_idx_raw].values, crs=gg.crs)
    gs_m_raw = gpd.GeoSeries(m_geom.iloc[m_idx_raw].values, crs=ms.crs)
    inter_raw = gs_g_raw.intersection(gs_m_raw).area.to_numpy()

    raw_join["inter_area"] = inter_raw
    raw_join["g_area"] = g_area[g_idx_raw]
    raw_join["m_area"] = m_area[m_idx_raw]
    raw_join["cover_small"] = raw_join["inter_area"] / (np.minimum(raw_join["g_area"], raw_join["m_area"]) + 1e-9)
    raw_join["iou"] = raw_join["inter_area"] / (raw_join["g_area"] + raw_join["m_area"] - raw_join["inter_area"] + 1e-9)
    raw_join["g_explain"] = raw_join["inter_area"] / (raw_join["g_area"] + 1e-9)
    raw_join["m_explain"] = raw_join["inter_area"] / (raw_join["m_area"] + 1e-9)

    exact_edges = raw_join[
        (raw_join["cover_small"] >= cfg.weak_min_cover) | (raw_join["iou"] >= cfg.weak_min_iou)
    ].copy()
    if exact_edges.empty:
        return exact_edges, gpd.GeoSeries([], crs=gg.crs)

    exact_edges["is_strong"] = ((exact_edges["cover_small"] >= cfg.fan_min_cover_small) | (
                exact_edges["iou"] >= cfg.fan_min_iou_fallback))
    g_idx_ex, m_idx_ex = exact_edges["g_id"].to_numpy(), exact_edges["m_id"].to_numpy()
    exact_edges["pure_support"] = (0.65 * exact_edges["cover_small"] + 0.35 * exact_edges["iou"])

    area_ratio = area_ratio_similarity(g_area[g_idx_ex], m_area[m_idx_ex])
    compact_sim = area_ratio_similarity(gg["compactness"].to_numpy()[g_idx_ex], ms["compactness"].to_numpy()[m_idx_ex])
    aspect_sim = area_ratio_similarity(gg["aspect_ratio"].to_numpy()[g_idx_ex], ms["aspect_ratio"].to_numpy()[m_idx_ex])
    exact_edges["fit_score"] = 0.50 * area_ratio + 0.25 * compact_sim + 0.25 * aspect_sim
    exact_edges["area_ratio"] = area_ratio
    exact_edges["strict_1to1_score"] = 0.60 * exact_edges["pure_support"] + 0.40 * exact_edges["fit_score"]

    if cfg.enable_road_cut and roads is not None and not roads.empty:
        major_roads = (roads[roads[cfg.road_highway_col].astype(str).isin(
            cfg.major_roads)].copy() if cfg.road_highway_col in roads.columns else roads.iloc[0:0].copy())
        if not major_roads.empty:
            major_union = major_roads.unary_union
            gg_cx, gg_cy = gg["cx"].to_numpy(), gg["cy"].to_numpy()
            ms_cx, ms_cy = ms["cx"].to_numpy(), ms["cy"].to_numpy()
            lines_gs = gpd.GeoSeries([LineString([(gx, gy), (mx, my)]) for gx, gy, mx, my in
                                      zip(gg_cx[g_idx_ex], gg_cy[g_idx_ex], ms_cx[m_idx_ex], ms_cy[m_idx_ex])],
                                     crs=gg.crs)
            exact_edges = exact_edges[~(lines_gs.intersects(major_union).to_numpy() & (
                        exact_edges["cover_small"] < cfg.exemption_cover_small))].copy()

    return exact_edges.drop_duplicates(subset=["g_id", "m_id"]).reset_index(drop=True), gpd.GeoSeries([], crs=gg.crs)


# =========================================================
# 图网分析与打分算法 (V8核心)
# =========================================================
def extract_ids_from_graph(G: nx.Graph) -> Tuple[List[int], List[int]]:
    return (
    [int(n[2:]) for n in G.nodes if str(n).startswith("g_")], [int(n[2:]) for n in G.nodes if str(n).startswith("m_")])


def component_mass_from_graph(G: nx.Graph, g_nodes: dict, m_nodes: dict) -> float:
    g_ids, m_ids = extract_ids_from_graph(G)
    return sum(g_nodes[g]["area"] for g in g_ids) + sum(m_nodes[m]["area"] for m in m_ids)


def score_group_metrics(g_ids: List[int], m_ids: List[int], sub_edges: List[dict], g_nodes: dict, m_nodes: dict,
                        full_g_adj: dict, full_m_adj: dict, cfg: MatchConfig) -> Dict[str, float]:
    if not g_ids or not m_ids or not sub_edges: return {"score": -1e9, "coarse_mean": 0.0, "detail_mean": 0.0,
                                                        "purity": 0.0, "closure": 0.0, "support_mean": 0.0,
                                                        "fit_mean": 0.0, "detail_side": "G", "macro_iou": 0.0,
                                                        "explain_balance": 0.0}
    rel_type = decide_rel_type(g_ids, m_ids)
    detail_side = choose_detail_side(g_ids, m_ids, g_nodes, m_nodes)

    g_acc, m_acc = {g: 0.0 for g in g_ids}, {m: 0.0 for m in m_ids}
    for e in sub_edges: g_acc[int(e["g_id"])] += float(e["inter_area"]); m_acc[int(e["m_id"])] += float(e["inter_area"])

    area_sum_g = float(sum(g_nodes[g]["area"] for g in g_ids))
    area_sum_m = float(sum(m_nodes[m]["area"] for m in m_ids))
    total_effective_inter = float(min(sum(min(g_acc[g], g_nodes[g]["area"]) for g in g_ids),
                                      sum(min(m_acc[m], m_nodes[m]["area"]) for m in m_ids)))

    true_g_cover_dict = {g: min(g_acc[g], g_nodes[g]["area"]) / (g_nodes[g]["area"] + 1e-9) for g in g_ids}
    true_m_cover_dict = {m: min(m_acc[m], m_nodes[m]["area"]) / (m_nodes[m]["area"] + 1e-9) for m in m_ids}

    true_g_cover_group = total_effective_inter / (area_sum_g + 1e-9)
    true_m_cover_group = total_effective_inter / (area_sum_m + 1e-9)
    coverage_bi = float(min(true_g_cover_group, true_m_cover_group))
    macro_iou = total_effective_inter / (area_sum_g + area_sum_m - total_effective_inter + 1e-9)

    detail_mean, coarse_mean = (true_g_cover_group, true_m_cover_group) if detail_side == "G" else (
    true_m_cover_group, true_g_cover_group)

    cur_g, cur_m = set(g_ids), set(m_ids)
    g_exc = [sum(float(e["pure_support"]) for m, e in full_g_adj.get(g, {}).items() if m in cur_m) / (
                sum(float(e["pure_support"]) for m, e in full_g_adj.get(g, {}).items()) + 1e-9) for g in g_ids]
    m_exc = [sum(float(e["pure_support"]) for g, e in full_m_adj.get(m, {}).items() if g in cur_g) / (
                sum(float(e["pure_support"]) for g, e in full_m_adj.get(m, {}).items()) + 1e-9) for m in m_ids]

    exclusivity_q25 = min(float(np.quantile(g_exc, 0.25)) if g_exc else 0.0,
                          float(np.quantile(m_exc, 0.25)) if m_exc else 0.0)
    purity = float(0.65 * coverage_bi + 0.35 * exclusivity_q25)
    closure = float(min(np.mean(g_exc) if g_exc else 0.0, np.mean(m_exc) if m_exc else 0.0))

    w = np.array([max(float(e["inter_area"]), 1e-6) for e in sub_edges], dtype=float)
    support_core = float(0.72 * weighted_mean([float(e["pure_support"]) for e in sub_edges], w) + 0.28 * closure)

    if rel_type == "1:1":
        fit_core = float(0.60 * weighted_mean([float(e["fit_score"]) for e in sub_edges], w) + 0.40 * macro_iou)
        score = 0.34 * support_core + 0.28 * fit_core + 0.18 * coverage_bi + 0.10 * closure + 0.07 * macro_iou
    else:
        fit_core = float(0.55 * macro_iou)
        score = 0.22 * support_core + 0.12 * fit_core + 0.24 * coverage_bi + 0.12 * closure + 0.08 * purity

    return {
        "score": float(score), "coarse_mean": float(coarse_mean), "detail_mean": float(detail_mean),
        "purity": float(purity), "closure": float(closure), "support_mean": float(support_core),
        "fit_mean": float(fit_core), "detail_side": detail_side, "macro_iou": float(macro_iou),
        "explain_balance": float(coverage_bi), "g_area_sum": area_sum_g, "m_area_sum": area_sum_m
    }


def group_is_acceptable(metrics: dict, n_g: int, n_m: int, cfg: MatchConfig) -> bool:
    thr = dynamic_group_threshold(n_g, n_m, cfg)
    if n_g == 1 and n_m == 1:
        return all([
            metrics["support_mean"] >= cfg.min_support_accept_1to1,
            metrics["closure"] >= cfg.min_closure_accept_1to1,
            metrics["fit_mean"] >= cfg.min_fit_accept_1to1,
            metrics["explain_balance"] >= cfg.min_explain_accept_1to1,
            metrics["macro_iou"] >= cfg.min_macro_iou_accept_1to1,
        ])
    if metrics["support_mean"] < cfg.min_support_accept_multi or metrics["closure"] < cfg.min_closure_accept_multi:
        return False
    if metrics["purity"] < cfg.min_purity_accept_multi:
        return False
    if metrics["coarse_mean"] < cfg.min_coarse_accept_multi or metrics["detail_mean"] < cfg.min_detail_accept_multi:
        return False
    if metrics["macro_iou"] < cfg.min_macro_iou_accept_multi or metrics["explain_balance"] < cfg.min_explain_accept_multi:
        return False
    return metrics["score"] >= thr


# =========================================================
# Divisive Solver 切边逻辑
# =========================================================
def edge_conflict_score(u: str, v: str, G: nx.Graph, best_info: dict) -> float:
    e = G.edges[u, v]["data"]
    pure_support = float(e["pure_support"])
    asym = abs(float(e["g_explain"]) - float(e["m_explain"]))
    mutual_best = int(best_info[u]["best_nbr"] == v and best_info[v]["best_nbr"] == u)
    base = 0.40 * (1.0 - pure_support) + 0.20 * asym + 0.10 * (1.0 - mutual_best)
    if G.degree(u) > 1 and G.degree(v) > 1: base += 10.0
    return float(base)


def process_worker_v8(args):
    comp_edges, comp_g_nodes, comp_m_nodes, cfg = args
    if not comp_edges: return []

    # 建立邻接表
    g_adj, m_adj = {}, {}
    for e in comp_edges:
        g_adj.setdefault(int(e["g_id"]), {})[int(e["m_id"])] = e
        m_adj.setdefault(int(e["m_id"]), {})[int(e["g_id"])] = e

    G = nx.Graph()
    for e in comp_edges: G.add_edge(f"g_{int(e['g_id'])}", f"m_{int(e['m_id'])}", weight=float(e["pure_support"]),
                                    data=e)

    queue, valid_groups, seen = [G], [], set()
    while queue:
        G_curr = queue.pop(0)
        if G_curr.number_of_edges() == 0: continue
        state_key = tuple(sorted([(u, v) if u < v else (v, u) for u, v in G_curr.edges()]))
        if state_key in seen: continue
        seen.add(state_key)

        g_ids, m_ids = extract_ids_from_graph(G_curr)
        if not g_ids or not m_ids: continue

        metrics = score_group_metrics(g_ids, m_ids, [data["data"] for _, _, data in G_curr.edges(data=True)],
                                      comp_g_nodes, comp_m_nodes, g_adj, m_adj, cfg)
        current_good = group_is_acceptable(metrics, len(g_ids), len(m_ids), cfg)

        best_info = {}
        for n in G_curr.nodes:
            inc = sorted(
                [(nbr, float(G_curr.edges[n, nbr]["data"]["strict_1to1_score"])) for nbr in G_curr.neighbors(n)],
                key=lambda x: x[1], reverse=True)
            best_info[n] = {"best_nbr": inc[0][0] if inc else None}

        cut_candidates = sorted(list(G_curr.edges()), key=lambda e: edge_conflict_score(e[0], e[1], G_curr, best_info),
                                reverse=True)[:3]

        best_action, best_obj = None, -1e9
        for cut_edge in cut_candidates:
            G_sim = G_curr.copy();
            G_sim.remove_edge(*cut_edge)
            comps = [G_sim.subgraph(n).copy() for n in nx.connected_components(G_sim)]
            obj = 0.0
            for sub in comps:
                sg, sm = extract_ids_from_graph(sub)
                if not sg or not sm: continue
                sm_metrics = score_group_metrics(sg, sm, [data["data"] for _, _, data in sub.edges(data=True)],
                                                 comp_g_nodes, comp_m_nodes, g_adj, m_adj, cfg)
                obj += component_mass_from_graph(sub, comp_g_nodes, comp_m_nodes) * (
                            sm_metrics["score"] - dynamic_group_threshold(len(sg), len(sm),
                                                                          cfg)) if group_is_acceptable(sm_metrics,
                                                                                                       len(sg), len(sm),
                                                                                                       cfg) else -cfg.invalid_child_penalty
            if obj > best_obj: best_obj = obj; best_action = comps

        curr_obj = component_mass_from_graph(G_curr, comp_g_nodes, comp_m_nodes) * (
                    metrics["score"] - dynamic_group_threshold(len(g_ids), len(m_ids),
                                                               cfg)) if current_good else -cfg.invalid_child_penalty

        if current_good and (not best_action or best_obj <= curr_obj + cfg.split_margin_reward):
            metrics.update({"g_ids": sorted(g_ids), "m_ids": sorted(m_ids)})
            valid_groups.append(metrics)
        elif best_action:
            for sub in best_action:
                if sub.number_of_edges() > 0: queue.append(sub)

    return valid_groups


def weak_edge_can_attach_to_core(e: dict, outside_side: str, cfg: MatchConfig) -> bool:
    outside_explain = float(e["g_explain"] if outside_side == "G" else e["m_explain"])
    strict_score = float(e["strict_1to1_score"])
    return sum([float(e["cover_small"]) >= cfg.weak_core_join_min_cover,
                outside_explain >= cfg.weak_core_join_min_leaf_explain,
                strict_score >= cfg.weak_core_join_min_strict_score]) >= 2


# =========================================================
# 属性组装与动态级联融合封装
# =========================================================
def build_local_anchor_maps(final_groups: List[dict], gg_rows: pd.DataFrame, ms_rows: pd.DataFrame,
                            cfg: MatchConfig) -> Tuple[Dict[Tuple[int, int], List[Tuple[float, float]]],
                                                       Dict[Tuple[int, int], List[Tuple[float, float]]]]:
    g_anchor_map: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    m_anchor_map: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    for grp in final_groups:
        if decide_rel_type(grp["g_ids"], grp["m_ids"]) != "1:1":
            continue
        if float(grp.get("score", 0.0)) < cfg.anchor_recall_min_group_score:
            continue
        if float(grp.get("support_mean", 0.0)) < cfg.min_support_accept_1to1:
            continue
        if float(grp.get("fit_mean", 0.0)) < cfg.min_fit_accept_1to1:
            continue
        if float(grp.get("macro_iou", 0.0)) < cfg.min_macro_iou_accept_1to1:
            continue
        if float(grp.get("explain_balance", 0.0)) < cfg.min_explain_accept_1to1:
            continue
        gid = grp["g_ids"][0]
        mid = grp["m_ids"][0]
        if gid not in gg_rows.index or mid not in ms_rows.index:
            continue

        dx = float(ms_rows.at[mid, "cx"] - gg_rows.at[gid, "cx"])
        dy = float(ms_rows.at[mid, "cy"] - gg_rows.at[gid, "cy"])
        g_key = (int(gg_rows.at[gid, "cx"] // cfg.shift_grid_size), int(gg_rows.at[gid, "cy"] // cfg.shift_grid_size))
        m_key = (int(ms_rows.at[mid, "cx"] // cfg.shift_grid_size), int(ms_rows.at[mid, "cy"] // cfg.shift_grid_size))
        g_anchor_map.setdefault(g_key, []).append((dx, dy))
        m_anchor_map.setdefault(m_key, []).append((dx, dy))
    return g_anchor_map, m_anchor_map


def lookup_local_anchor_shift(anchor_map: Dict[Tuple[int, int], List[Tuple[float, float]]], x: float, y: float,
                              cfg: MatchConfig) -> Optional[Tuple[float, float]]:
    if not anchor_map:
        return None

    grid_x = int(x // cfg.shift_grid_size)
    grid_y = int(y // cfg.shift_grid_size)
    shifts: List[Tuple[float, float]] = []
    for ix in (grid_x - 1, grid_x, grid_x + 1):
        for iy in (grid_y - 1, grid_y, grid_y + 1):
            shifts.extend(anchor_map.get((ix, iy), []))

    if len(shifts) < cfg.anchor_min_groups:
        return None

    dx_vals = np.array([pair[0] for pair in shifts], dtype=float)
    dy_vals = np.array([pair[1] for pair in shifts], dtype=float)
    dx = float(np.median(dx_vals))
    dy = float(np.median(dy_vals))
    if math.hypot(dx, dy) > cfg.anchor_recall_max_shift_m:
        return None
    return dx, dy


def evaluate_shift_recall_candidate(base_row: pd.Series, target_row: pd.Series, shifted_geom, cfg: MatchConfig) -> Optional[dict]:
    if shifted_geom is None or shifted_geom.is_empty:
        return None

    target_geom = target_row.geometry
    if target_geom is None or target_geom.is_empty or not shifted_geom.intersects(target_geom):
        return None

    inter_area = float(shifted_geom.intersection(target_geom).area)
    if inter_area <= 0:
        return None

    g_area = float(base_row["area"])
    m_area = float(target_row["area"])
    cover_small = inter_area / (min(g_area, m_area) + 1e-9)
    iou = inter_area / (g_area + m_area - inter_area + 1e-9)
    g_explain = inter_area / (g_area + 1e-9)
    m_explain = inter_area / (m_area + 1e-9)
    area_ratio = min(g_area, m_area) / (max(g_area, m_area) + 1e-9)
    compact_sim = min(float(base_row["compactness"]), float(target_row["compactness"])) / (
        max(float(base_row["compactness"]), float(target_row["compactness"])) + 1e-9
    )
    aspect_sim = min(float(base_row["aspect_ratio"]), float(target_row["aspect_ratio"])) / (
        max(float(base_row["aspect_ratio"]), float(target_row["aspect_ratio"])) + 1e-9
    )
    fit_score = 0.50 * area_ratio + 0.25 * compact_sim + 0.25 * aspect_sim
    pure_support = 0.65 * cover_small + 0.35 * iou
    strict_score = 0.60 * pure_support + 0.40 * fit_score

    if not (
        (cover_small >= cfg.anchor_recall_min_cover or iou >= cfg.anchor_recall_min_iou)
        and min(g_explain, m_explain) >= cfg.anchor_recall_min_explain
        and area_ratio >= cfg.anchor_recall_min_area_ratio
        and fit_score >= cfg.anchor_recall_min_fit
    ):
        return None

    return {"strict_1to1_score": strict_score}


def run_anchor_recall_for_unmatched(final_groups: List[dict], gg: gpd.GeoDataFrame, ms: gpd.GeoDataFrame,
                                    gg_geom_dict: Dict[int, Any], ms_geom_dict: Dict[int, Any],
                                    g_nodes_dict: dict, m_nodes_dict: dict,
                                    cfg: MatchConfig) -> List[dict]:
    if not cfg.enable_anchor_recall or gg.empty or ms.empty:
        return []

    gg_rows = gg.set_index("g_id")
    ms_rows = ms.set_index("m_id")
    matched_g = {gid for grp in final_groups for gid in grp["g_ids"]}
    matched_m = {mid for grp in final_groups for mid in grp["m_ids"]}
    unmatched_g = sorted(set(gg["g_id"].tolist()) - matched_g)
    unmatched_m = sorted(set(ms["m_id"].tolist()) - matched_m)
    if not unmatched_g and not unmatched_m:
        return []

    g_anchor_map, m_anchor_map = build_local_anchor_maps(final_groups, gg_rows, ms_rows, cfg)
    if not g_anchor_map and not m_anchor_map:
        return []

    rescued_groups: List[dict] = []
    rescued_g: set = set()
    rescued_m: set = set()

    unmatched_m_gdf = ms[ms["m_id"].isin(unmatched_m)].copy()
    unmatched_g_gdf = gg[gg["g_id"].isin(unmatched_g)].copy()
    unmatched_m_sidx = unmatched_m_gdf.sindex if not unmatched_m_gdf.empty else None
    unmatched_g_sidx = unmatched_g_gdf.sindex if not unmatched_g_gdf.empty else None
    unmatched_m_ids = unmatched_m_gdf["m_id"].tolist()
    unmatched_g_ids = unmatched_g_gdf["g_id"].tolist()

    for gid in unmatched_g:
        if gid in rescued_g or unmatched_m_sidx is None:
            continue
        local_shift = lookup_local_anchor_shift(g_anchor_map, float(gg_rows.at[gid, "cx"]), float(gg_rows.at[gid, "cy"]), cfg)
        if local_shift is None:
            continue
        dx, dy = local_shift
        shifted_geom = shapely.affinity.translate(gg_geom_dict[gid], xoff=dx, yoff=dy)
        candidate_hits = list(unmatched_m_sidx.intersection(shifted_geom.bounds))
        valid = []
        for hit in candidate_hits:
            mid = unmatched_m_ids[int(hit)]
            if mid in rescued_m:
                continue
            metrics = evaluate_shift_recall_candidate(gg_rows.loc[gid], ms_rows.loc[mid], shifted_geom, cfg)
            if metrics is not None:
                valid.append((mid, metrics))
        if len(valid) != 1:
            continue
        mid, metrics = valid[0]
        rescued_groups.append({
            "g_ids": [gid],
            "m_ids": [mid],
            "detail_side": choose_detail_side([gid], [mid], g_nodes_dict, m_nodes_dict),
            "score": float(metrics["strict_1to1_score"]),
        })
        rescued_g.add(gid)
        rescued_m.add(mid)

    for mid in unmatched_m:
        if mid in rescued_m or unmatched_g_sidx is None:
            continue
        local_shift = lookup_local_anchor_shift(m_anchor_map, float(ms_rows.at[mid, "cx"]), float(ms_rows.at[mid, "cy"]), cfg)
        if local_shift is None:
            continue
        dx, dy = local_shift
        shifted_geom = shapely.affinity.translate(ms_geom_dict[mid], xoff=-dx, yoff=-dy)
        candidate_hits = list(unmatched_g_sidx.intersection(shifted_geom.bounds))
        valid = []
        for hit in candidate_hits:
            gid = unmatched_g_ids[int(hit)]
            if gid in rescued_g:
                continue
            metrics = evaluate_shift_recall_candidate(gg_rows.loc[gid], ms_rows.loc[mid], shifted_geom, cfg)
            if metrics is not None:
                valid.append((gid, metrics))
        if len(valid) != 1:
            continue
        gid, metrics = valid[0]
        rescued_groups.append({
            "g_ids": [gid],
            "m_ids": [mid],
            "detail_side": choose_detail_side([gid], [mid], g_nodes_dict, m_nodes_dict),
            "score": float(metrics["strict_1to1_score"]),
        })
        rescued_g.add(gid)
        rescued_m.add(mid)

    return rescued_groups


def first_existing_field(df: pd.DataFrame, aliases: Tuple[str, ...]) -> Optional[str]:
    cols = set(df.columns)
    for a in aliases:
        if a in cols: return a
    return None


def clean_text(v) -> Optional[str]:
    if pd.isna(v): return None
    s = str(v).strip()
    return None if s == "" or s.lower() in {"nan", "none", "null"} else s


def to_float_safe(v) -> Optional[float]:
    if pd.isna(v): return None
    try:
        return float(v)
    except Exception:
        return None


def collect_values(indexed_df: pd.DataFrame, ids: List[int], field: Optional[str]) -> List[Any]:
    return [indexed_df.at[i, field] for i in ids if i in indexed_df.index] if field and ids else []


def choose_name(vals1: List[Any], vals2: List[Any]) -> Optional[str]:
    vals = [s for v in vals1 + vals2 if (s := clean_text(v)) is not None]
    return sorted(set(vals), key=lambda x: (len(x), x), reverse=True)[0] if vals else None


def choose_numeric_max(vals1: List[Any], vals2: List[Any]) -> Optional[float]:
    nums = [x for v in vals1 + vals2 if (x := to_float_safe(v)) is not None]
    return float(max(nums)) if nums else None


def choose_numeric_mean(vals1: List[Any], vals2: List[Any]) -> Optional[float]:
    nums = [x for v in vals1 + vals2 if (x := to_float_safe(v)) is not None]
    return float(np.mean(nums)) if nums else None


def choose_status(vals1: List[Any], vals2: List[Any]) -> Optional[str]:
    ordered = {"Confirmed": 3, "Uncertain": 2, "Missing": 1}
    vals = [str(v).strip() for v in vals1 + vals2 if clean_text(v) is not None]
    if not vals:
        return None
    vals = [v for v in vals if v in ordered]
    if not vals:
        return None
    return max(vals, key=lambda x: ordered[x])


def choose_bool_any(vals1: List[Any], vals2: List[Any]) -> Optional[bool]:
    vals = []
    for value in vals1 + vals2:
        if pd.isna(value):
            continue
        if isinstance(value, (bool, np.bool_)):
            vals.append(bool(value))
        else:
            s = str(value).strip().lower()
            if s in {"true", "1", "yes"}:
                vals.append(True)
            elif s in {"false", "0", "no"}:
                vals.append(False)
    if not vals:
        return None
    return any(vals)


def join_unique_values(vals1: List[Any], vals2: List[Any]) -> Optional[str]:
    uniq = []
    seen = set()
    for value in vals1 + vals2:
        if pd.isna(value):
            continue
        if isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool):
            num = float(value)
            text = str(int(num)) if num.is_integer() else f"{num:.3f}".rstrip("0").rstrip(".")
        else:
            text = clean_text(value)
        if text is None or text in seen:
            continue
        seen.add(text)
        uniq.append(text)
    return ";".join(uniq) if uniq else None


def count_true_values(vals1: List[Any], vals2: List[Any]) -> int:
    count = 0
    for value in vals1 + vals2:
        if pd.isna(value):
            continue
        if isinstance(value, (bool, np.bool_)):
            count += int(bool(value))
        else:
            s = str(value).strip().lower()
            if s in {"true", "1", "yes"}:
                count += 1
    return count


def derive_match_confidence(rel_type: str, metrics: dict) -> Tuple[str, str]:
    return ("high" if metrics["score"] > 0.50 else "medium"), "stable"


def collect_source_values(indexed_df: pd.DataFrame, ids: List[int]) -> List[Any]:
    if not ids:
        return []
    values: List[Any] = []
    for row_id in ids:
        if row_id not in indexed_df.index:
            continue
        row = indexed_df.loc[row_id]
        for field in ("src_flag", "source_layer"):
            if field in indexed_df.columns:
                values.append(row.get(field))
    return values


def build_group_attr_record(g_ids, m_ids, rel_type, detail_side, gg_rows, ms_rows, field_map, base_name, target_name):
    g_flag = merge_source_labels(*collect_source_values(gg_rows, g_ids), base_name, default=base_name)
    m_flag = merge_source_labels(*collect_source_values(ms_rows, m_ids), target_name, default=target_name)
    src_flag = merge_source_labels(g_flag, m_flag, default=(g_flag if g_ids else m_flag))

    return {"src_flag": src_flag,
            "name_fused": choose_name(collect_values(gg_rows, g_ids, field_map["g_name"]),
                                      collect_values(ms_rows, m_ids, field_map["m_name"])),
            "name_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_name"]),
                                                  collect_values(ms_rows, m_ids, field_map["m_name"])),
            "osm_name_raw": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_osm_name_raw"]),
                                               collect_values(ms_rows, m_ids, field_map["m_osm_name_raw"])),
            "osm_type_raw": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_osm_type_raw"]),
                                               collect_values(ms_rows, m_ids, field_map["m_osm_type_raw"])),
            "gg_confidence_raw": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_gg_conf_raw"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_gg_conf_raw"])),
            "ms_confidence_raw": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_ms_conf_raw"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_ms_conf_raw"])),
            "height_fused": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_height"]),
                                               collect_values(ms_rows, m_ids, field_map["m_height"])),
            "height_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_height"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_height"])),
            "levels_fused": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_levels"]),
                                               collect_values(ms_rows, m_ids, field_map["m_levels"])),
            "levels_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_levels"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_levels"])),
            "wzp_score": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_presence_score"]),
                                            collect_values(ms_rows, m_ids, field_map["m_presence_score"])),
            "avg_prob": choose_numeric_mean(collect_values(gg_rows, g_ids, field_map["g_presence_avg"]),
                                            collect_values(ms_rows, m_ids, field_map["m_presence_avg"])),
            "exist_stat": choose_status(collect_values(gg_rows, g_ids, field_map["g_presence_status"]),
                                        collect_values(ms_rows, m_ids, field_map["m_presence_status"])),
            "core_score": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_core_score"]),
                                             collect_values(ms_rows, m_ids, field_map["m_core_score"])),
            "core_avg_prob": choose_numeric_mean(collect_values(gg_rows, g_ids, field_map["g_core_avg"]),
                                                 collect_values(ms_rows, m_ids, field_map["m_core_avg"])),
            "core_p90_prob": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_core_p90"]),
                                                collect_values(ms_rows, m_ids, field_map["m_core_p90"])),
            "core_max_prob": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_core_max"]),
                                                collect_values(ms_rows, m_ids, field_map["m_core_max"])),
            "core_px_count": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_core_px_count"]),
                                                collect_values(ms_rows, m_ids, field_map["m_core_px_count"])),
            "core_support_ratio": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_core_support"]),
                                                     collect_values(ms_rows, m_ids, field_map["m_core_support"])),
            "history_anchor": choose_bool_any(collect_values(gg_rows, g_ids, field_map["g_history_anchor"]),
                                              collect_values(ms_rows, m_ids, field_map["m_history_anchor"])),
            "eligible_for_fusion": choose_bool_any(collect_values(gg_rows, g_ids, field_map["g_eligible"]),
                                                   collect_values(ms_rows, m_ids, field_map["m_eligible"])),
            "gg_ids_lineage": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_gg_ids_lineage"]),
                                                 collect_values(ms_rows, m_ids, field_map["m_gg_ids_lineage"])),
            "ms_ids_lineage": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_ms_ids_lineage"]),
                                                 collect_values(ms_rows, m_ids, field_map["m_ms_ids_lineage"])),
            "osm_ids_lineage": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_osm_ids_lineage"]),
                                                  collect_values(ms_rows, m_ids, field_map["m_osm_ids_lineage"])),
            "round1_relation": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_round1_relation"]),
                                                  collect_values(ms_rows, m_ids, field_map["m_round1_relation"])),
            "round1_fusion_type": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_round1_fusion_type"]),
                                                     collect_values(ms_rows, m_ids, field_map["m_round1_fusion_type"])),
            "obm_match_flag": choose_bool_any(collect_values(gg_rows, g_ids, field_map["g_obm_flag"]),
                                              collect_values(ms_rows, m_ids, field_map["m_obm_flag"])),
            "obm_match_count": count_true_values(collect_values(gg_rows, g_ids, field_map["g_obm_flag"]),
                                                 collect_values(ms_rows, m_ids, field_map["m_obm_flag"])),
            "obm_match_methods": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_method"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_obm_method"])),
            "obm_match_confidences": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_conf"]),
                                                        collect_values(ms_rows, m_ids, field_map["m_obm_conf"])),
            "obm_id_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_id"]),
                                                    collect_values(ms_rows, m_ids, field_map["m_obm_id"])),
            "obm_occupancy_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_occupancy"]),
                                                           collect_values(ms_rows, m_ids, field_map["m_obm_occupancy"])),
            "obm_floorspace_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_floorspace"]),
                                                            collect_values(ms_rows, m_ids, field_map["m_obm_floorspace"])),
            "obm_height_candidates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_height"]),
                                                        collect_values(ms_rows, m_ids, field_map["m_obm_height"])),
            "obm_relation_ids": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_relation"]),
                                                   collect_values(ms_rows, m_ids, field_map["m_obm_relation"])),
            "obm_quadkeys": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_quadkey"]),
                                               collect_values(ms_rows, m_ids, field_map["m_obm_quadkey"])),
            "obm_last_updates": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_last_update"]),
                                                   collect_values(ms_rows, m_ids, field_map["m_obm_last_update"])),
            "obm_source_ids": join_unique_values(collect_values(gg_rows, g_ids, field_map["g_obm_source_id"]),
                                                 collect_values(ms_rows, m_ids, field_map["m_obm_source_id"])),
            "raster_cell_m": choose_numeric_max(collect_values(gg_rows, g_ids, field_map["g_raster_cell"]),
                                                collect_values(ms_rows, m_ids, field_map["m_raster_cell"]))}


def build_single_source_attr_record(side, source_id, rows_df, field_map, default_name):
    prefix = "g" if side == "G" else "m"

    def side_field(base_name):
        return field_map.get(f"{prefix}_{base_name}", field_map.get(base_name))

    n, h, l = (field_map["g_name"], field_map["g_height"], field_map["g_levels"]) if side == "G" else (
        field_map["m_name"], field_map["m_height"], field_map["m_levels"])
    presence_score_f = side_field("presence_score")
    presence_avg_f = side_field("presence_avg")
    presence_status_f = side_field("presence_status")
    core_score_f = side_field("core_score")
    core_avg_f = side_field("core_avg")
    core_p90_f = side_field("core_p90")
    core_max_f = side_field("core_max")
    core_px_count_f = side_field("core_px_count")
    core_support_f = side_field("core_support")
    history_anchor_f = side_field("history_anchor")
    eligible_f = side_field("eligible")
    raster_cell_f = side_field("raster_cell")
    gg_ids_lineage_f = side_field("gg_ids_lineage")
    ms_ids_lineage_f = side_field("ms_ids_lineage")
    osm_ids_lineage_f = side_field("osm_ids_lineage")
    round1_relation_f = side_field("round1_relation")
    round1_fusion_type_f = side_field("round1_fusion_type")
    obm_flag_f = side_field("obm_flag")
    obm_method_f = side_field("obm_method")
    obm_conf_f = side_field("obm_conf")
    obm_id_f = side_field("obm_id")
    obm_occupancy_f = side_field("obm_occupancy")
    obm_floorspace_f = side_field("obm_floorspace")
    obm_height_f = side_field("obm_height")
    obm_relation_f = side_field("obm_relation")
    obm_quadkey_f = side_field("obm_quadkey")
    obm_last_update_f = side_field("obm_last_update")
    obm_source_id_f = side_field("obm_source_id")
    src_flag = merge_source_labels(
        rows_df.at[source_id, "src_flag"] if "src_flag" in rows_df.columns and source_id in rows_df.index else None,
        rows_df.at[source_id, "source_layer"] if "source_layer" in rows_df.columns and source_id in rows_df.index else None,
        default_name,
        default=default_name
    )
    row = rows_df.loc[source_id] if source_id in rows_df.index else {}
    name_val = clean_text(row.get(n)) if n else None
    height_val = to_float_safe(row.get(h)) if h else None
    levels_val = to_float_safe(row.get(l)) if l else None
    obm_flag_val = row.get(obm_flag_f) if obm_flag_f else None
    obm_id_val = clean_text(row.get(obm_id_f)) if obm_id_f else None
    obm_occ_val = clean_text(row.get(obm_occupancy_f)) if obm_occupancy_f else None
    obm_floor_val = to_float_safe(row.get(obm_floorspace_f)) if obm_floorspace_f else None
    obm_height_val = clean_text(row.get(obm_height_f)) if obm_height_f else None
    obm_relation_val = clean_text(row.get(obm_relation_f)) if obm_relation_f else None
    obm_quadkey_val = clean_text(row.get(obm_quadkey_f)) if obm_quadkey_f else None
    obm_last_update_val = clean_text(row.get(obm_last_update_f)) if obm_last_update_f else None
    obm_source_val = clean_text(row.get(obm_source_id_f)) if obm_source_id_f else None
    osm_name_raw_f = side_field("osm_name_raw")
    osm_type_raw_f = side_field("osm_type_raw")
    gg_conf_raw_f = side_field("gg_conf_raw")
    ms_conf_raw_f = side_field("ms_conf_raw")
    return {"src_flag": src_flag, "name_fused": name_val,
            "name_candidates": name_val,
            "osm_name_raw": clean_text(row.get(osm_name_raw_f)) if osm_name_raw_f else None,
            "osm_type_raw": clean_text(row.get(osm_type_raw_f)) if osm_type_raw_f else None,
            "gg_confidence_raw": to_float_safe(row.get(gg_conf_raw_f)) if gg_conf_raw_f else None,
            "ms_confidence_raw": to_float_safe(row.get(ms_conf_raw_f)) if ms_conf_raw_f else None,
            "height_fused": height_val,
            "height_candidates": height_val,
            "levels_fused": levels_val,
            "levels_candidates": levels_val,
            "wzp_score": to_float_safe(row.get(presence_score_f)) if presence_score_f else None,
            "avg_prob": to_float_safe(row.get(presence_avg_f)) if presence_avg_f else None,
            "exist_stat": clean_text(row.get(presence_status_f)) if presence_status_f else None,
            "core_score": to_float_safe(row.get(core_score_f)) if core_score_f else None,
            "core_avg_prob": to_float_safe(row.get(core_avg_f)) if core_avg_f else None,
            "core_p90_prob": to_float_safe(row.get(core_p90_f)) if core_p90_f else None,
            "core_max_prob": to_float_safe(row.get(core_max_f)) if core_max_f else None,
            "core_px_count": to_float_safe(row.get(core_px_count_f)) if core_px_count_f else None,
            "core_support_ratio": to_float_safe(row.get(core_support_f)) if core_support_f else None,
            "history_anchor": choose_bool_any([row.get(history_anchor_f)] if history_anchor_f else [], []),
            "eligible_for_fusion": row.get(eligible_f) if eligible_f else None,
            "gg_ids_lineage": clean_text(row.get(gg_ids_lineage_f)) if gg_ids_lineage_f else None,
            "ms_ids_lineage": clean_text(row.get(ms_ids_lineage_f)) if ms_ids_lineage_f else None,
            "osm_ids_lineage": clean_text(row.get(osm_ids_lineage_f)) if osm_ids_lineage_f else None,
            "round1_relation": clean_text(row.get(round1_relation_f)) if round1_relation_f else None,
            "round1_fusion_type": clean_text(row.get(round1_fusion_type_f)) if round1_fusion_type_f else None,
            "obm_match_flag": obm_flag_val,
            "obm_match_count": int(bool(obm_flag_val)) if obm_flag_f else 0,
            "obm_match_methods": clean_text(row.get(obm_method_f)) if obm_method_f else None,
            "obm_match_confidences": clean_text(row.get(obm_conf_f)) if obm_conf_f else None,
            "obm_id_candidates": obm_id_val,
            "obm_occupancy_candidates": obm_occ_val,
            "obm_floorspace_candidates": obm_floor_val,
            "obm_height_candidates": obm_height_val,
            "obm_relation_ids": obm_relation_val,
            "obm_quadkeys": obm_quadkey_val,
            "obm_last_updates": obm_last_update_val,
            "obm_source_ids": obm_source_val,
            "raster_cell_m": to_float_safe(row.get(raster_cell_f)) if raster_cell_f else None}


def build_fusion_rows(final_groups, gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name, target_name):
    out_rows, gg_rows, ms_rows = [], gg.set_index("g_id"), ms.set_index("m_id")
    field_map = {"g_name": first_existing_field(gg, cfg.name_aliases),
                 "m_name": first_existing_field(ms, cfg.name_aliases),
                 "g_osm_name_raw": first_existing_field(gg, ("osm_name_raw",)),
                 "m_osm_name_raw": first_existing_field(ms, ("osm_name_raw",)),
                 "g_osm_type_raw": first_existing_field(gg, ("osm_type_raw",)),
                 "m_osm_type_raw": first_existing_field(ms, ("osm_type_raw",)),
                 "g_gg_conf_raw": first_existing_field(gg, ("gg_confidence_raw",)),
                 "m_gg_conf_raw": first_existing_field(ms, ("gg_confidence_raw",)),
                 "g_ms_conf_raw": first_existing_field(gg, ("ms_confidence_raw",)),
                 "m_ms_conf_raw": first_existing_field(ms, ("ms_confidence_raw",)),
                 "g_height": first_existing_field(gg, cfg.height_aliases),
                 "m_height": first_existing_field(ms, cfg.height_aliases),
                 "g_levels": first_existing_field(gg, cfg.levels_aliases),
                 "m_levels": first_existing_field(ms, cfg.levels_aliases),
                 "g_obm_flag": first_existing_field(gg, ("obm_match_flag",)),
                 "m_obm_flag": first_existing_field(ms, ("obm_match_flag",)),
                 "g_obm_method": first_existing_field(gg, ("obm_match_method",)),
                 "m_obm_method": first_existing_field(ms, ("obm_match_method",)),
                 "g_obm_conf": first_existing_field(gg, ("obm_match_confidence",)),
                 "m_obm_conf": first_existing_field(ms, ("obm_match_confidence",)),
                 "g_obm_id": first_existing_field(gg, ("obm_id",)),
                 "m_obm_id": first_existing_field(ms, ("obm_id",)),
                 "g_obm_occupancy": first_existing_field(gg, ("obm_occupancy_raw",)),
                 "m_obm_occupancy": first_existing_field(ms, ("obm_occupancy_raw",)),
                 "g_obm_floorspace": first_existing_field(gg, ("obm_floorspace_raw",)),
                 "m_obm_floorspace": first_existing_field(ms, ("obm_floorspace_raw",)),
                 "g_obm_height": first_existing_field(gg, ("obm_height_raw",)),
                 "m_obm_height": first_existing_field(ms, ("obm_height_raw",)),
                 "g_obm_relation": first_existing_field(gg, ("obm_relation_id",)),
                 "m_obm_relation": first_existing_field(ms, ("obm_relation_id",)),
                 "g_obm_quadkey": first_existing_field(gg, ("obm_quadkey",)),
                 "m_obm_quadkey": first_existing_field(ms, ("obm_quadkey",)),
                 "g_obm_last_update": first_existing_field(gg, ("obm_last_update",)),
                 "m_obm_last_update": first_existing_field(ms, ("obm_last_update",)),
                 "g_obm_source_id": first_existing_field(gg, ("obm_source_id",)),
                 "m_obm_source_id": first_existing_field(ms, ("obm_source_id",)),
                 "g_presence_score": first_existing_field(gg, ("wzp_score",)),
                 "m_presence_score": first_existing_field(ms, ("wzp_score",)),
                 "g_presence_avg": first_existing_field(gg, ("avg_prob",)),
                 "m_presence_avg": first_existing_field(ms, ("avg_prob",)),
                 "g_presence_status": first_existing_field(gg, ("exist_stat",)),
                 "m_presence_status": first_existing_field(ms, ("exist_stat",)),
                 "g_gg_ids_lineage": first_existing_field(gg, ("gg_ids_lineage",)),
                 "m_gg_ids_lineage": first_existing_field(ms, ("gg_ids_lineage",)),
                 "g_ms_ids_lineage": first_existing_field(gg, ("ms_ids_lineage",)),
                 "m_ms_ids_lineage": first_existing_field(ms, ("ms_ids_lineage",)),
                 "g_osm_ids_lineage": first_existing_field(gg, ("osm_ids_lineage",)),
                 "m_osm_ids_lineage": first_existing_field(ms, ("osm_ids_lineage",)),
                 "g_round1_relation": first_existing_field(gg, ("round1_relation",)),
                 "m_round1_relation": first_existing_field(ms, ("round1_relation",)),
                 "g_round1_fusion_type": first_existing_field(gg, ("round1_fusion_type",)),
                 "m_round1_fusion_type": first_existing_field(ms, ("round1_fusion_type",)),
                 "g_core_score": first_existing_field(gg, ("core_score",)),
                 "m_core_score": first_existing_field(ms, ("core_score",)),
                 "g_core_avg": first_existing_field(gg, ("core_avg_prob",)),
                 "m_core_avg": first_existing_field(ms, ("core_avg_prob",)),
                 "g_core_p90": first_existing_field(gg, ("core_p90_prob",)),
                 "m_core_p90": first_existing_field(ms, ("core_p90_prob",)),
                 "g_core_max": first_existing_field(gg, ("core_max_prob",)),
                 "m_core_max": first_existing_field(ms, ("core_max_prob",)),
                 "g_core_px_count": first_existing_field(gg, ("core_px_count",)),
                 "m_core_px_count": first_existing_field(ms, ("core_px_count",)),
                 "g_core_support": first_existing_field(gg, ("core_support_ratio",)),
                 "m_core_support": first_existing_field(ms, ("core_support_ratio",)),
                 "g_history_anchor": first_existing_field(gg, ("history_anchor",)),
                 "m_history_anchor": first_existing_field(ms, ("history_anchor",)),
                 "g_eligible": first_existing_field(gg, ("eligible_for_fusion",)),
                 "m_eligible": first_existing_field(ms, ("eligible_for_fusion",)),
                 "g_raster_cell": first_existing_field(gg, ("raster_cell_m",)),
                 "m_raster_cell": first_existing_field(ms, ("raster_cell_m",))}
    matched_g, matched_m, out_id = set(), set(), 0

    for grp_id, grp in enumerate(final_groups):
        g_ids, m_ids = grp["g_ids"], grp["m_ids"]
        matched_g.update(g_ids);
        matched_m.update(m_ids)
        rel_type = decide_rel_type(g_ids, m_ids)
        detail_side = grp["detail_side"]
        if rel_type == "1:1" and g_ids and m_ids:
            g_priority = source_priority_from_values(
                gg_rows.at[g_ids[0], "source_layer"] if "source_layer" in gg_rows.columns else None,
                gg_rows.at[g_ids[0], "src_flag"] if "src_flag" in gg_rows.columns else None,
            )
            m_priority = source_priority_from_values(
                ms_rows.at[m_ids[0], "source_layer"] if "source_layer" in ms_rows.columns else None,
                ms_rows.at[m_ids[0], "src_flag"] if "src_flag" in ms_rows.columns else None,
            )
            if g_priority != m_priority:
                detail_side = "G" if g_priority > m_priority else "M"
        attr_record = build_group_attr_record(g_ids, m_ids, rel_type, detail_side, gg_rows, ms_rows, field_map,
                                              base_name, target_name)

        detail_ids, support_ids = (g_ids, m_ids) if detail_side == "G" else (m_ids, g_ids)
        for d_id in detail_ids:
            geom = gg_geom_dict[d_id] if detail_side == "G" else ms_geom_dict[d_id]
            ref_df = gg_rows if detail_side == "G" else ms_rows
            orig_src = ref_df.at[d_id, "source_layer"] if "source_layer" in ref_df.columns and pd.notna(
                ref_df.at[d_id, "source_layer"]) else (base_name if detail_side == "G" else target_name)

            out_rows.append({
                "fusion_id": out_id, "group_id": grp_id, "fusion_type": "matched_detail_member",
                "rel_type": rel_type, "detail_side": detail_side, "source_layer": orig_src,
                "g_ids": ",".join(map(str, g_ids)), "m_ids": ",".join(map(str, m_ids)),
                "geom_area": round(geom.area, 2) if geom else 0.0,
                "group_score": round(grp["score"], 6),
                "suppress_flag": 0, **attr_record, "geometry": geom
            })
            out_id += 1
    return out_rows, matched_g, matched_m


def append_unmatched_rows(fusion_rows, matched_g, matched_m, gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name,
                          target_name):
    gg_rows, ms_rows = gg.set_index("g_id"), ms.set_index("m_id")
    field_map = {"g_name": first_existing_field(gg, cfg.name_aliases),
                 "m_name": first_existing_field(ms, cfg.name_aliases),
                 "g_osm_name_raw": first_existing_field(gg, ("osm_name_raw",)),
                 "m_osm_name_raw": first_existing_field(ms, ("osm_name_raw",)),
                 "g_osm_type_raw": first_existing_field(gg, ("osm_type_raw",)),
                 "m_osm_type_raw": first_existing_field(ms, ("osm_type_raw",)),
                 "g_gg_conf_raw": first_existing_field(gg, ("gg_confidence_raw",)),
                 "m_gg_conf_raw": first_existing_field(ms, ("gg_confidence_raw",)),
                 "g_ms_conf_raw": first_existing_field(gg, ("ms_confidence_raw",)),
                 "m_ms_conf_raw": first_existing_field(ms, ("ms_confidence_raw",)),
                 "g_height": first_existing_field(gg, cfg.height_aliases),
                 "m_height": first_existing_field(ms, cfg.height_aliases),
                 "g_levels": first_existing_field(gg, cfg.levels_aliases),
                 "m_levels": first_existing_field(ms, cfg.levels_aliases),
                 "g_obm_flag": first_existing_field(gg, ("obm_match_flag",)),
                 "m_obm_flag": first_existing_field(ms, ("obm_match_flag",)),
                 "g_obm_method": first_existing_field(gg, ("obm_match_method",)),
                 "m_obm_method": first_existing_field(ms, ("obm_match_method",)),
                 "g_obm_conf": first_existing_field(gg, ("obm_match_confidence",)),
                 "m_obm_conf": first_existing_field(ms, ("obm_match_confidence",)),
                 "g_obm_id": first_existing_field(gg, ("obm_id",)),
                 "m_obm_id": first_existing_field(ms, ("obm_id",)),
                 "g_obm_occupancy": first_existing_field(gg, ("obm_occupancy_raw",)),
                 "m_obm_occupancy": first_existing_field(ms, ("obm_occupancy_raw",)),
                 "g_obm_floorspace": first_existing_field(gg, ("obm_floorspace_raw",)),
                 "m_obm_floorspace": first_existing_field(ms, ("obm_floorspace_raw",)),
                 "g_obm_height": first_existing_field(gg, ("obm_height_raw",)),
                 "m_obm_height": first_existing_field(ms, ("obm_height_raw",)),
                 "g_obm_relation": first_existing_field(gg, ("obm_relation_id",)),
                 "m_obm_relation": first_existing_field(ms, ("obm_relation_id",)),
                 "g_obm_quadkey": first_existing_field(gg, ("obm_quadkey",)),
                 "m_obm_quadkey": first_existing_field(ms, ("obm_quadkey",)),
                 "g_obm_last_update": first_existing_field(gg, ("obm_last_update",)),
                 "m_obm_last_update": first_existing_field(ms, ("obm_last_update",)),
                 "g_obm_source_id": first_existing_field(gg, ("obm_source_id",)),
                 "m_obm_source_id": first_existing_field(ms, ("obm_source_id",)),
                 "g_presence_score": first_existing_field(gg, ("wzp_score",)),
                 "m_presence_score": first_existing_field(ms, ("wzp_score",)),
                 "g_presence_avg": first_existing_field(gg, ("avg_prob",)),
                 "m_presence_avg": first_existing_field(ms, ("avg_prob",)),
                 "g_presence_status": first_existing_field(gg, ("exist_stat",)),
                 "m_presence_status": first_existing_field(ms, ("exist_stat",)),
                 "g_gg_ids_lineage": first_existing_field(gg, ("gg_ids_lineage",)),
                 "m_gg_ids_lineage": first_existing_field(ms, ("gg_ids_lineage",)),
                 "g_ms_ids_lineage": first_existing_field(gg, ("ms_ids_lineage",)),
                 "m_ms_ids_lineage": first_existing_field(ms, ("ms_ids_lineage",)),
                 "g_osm_ids_lineage": first_existing_field(gg, ("osm_ids_lineage",)),
                 "m_osm_ids_lineage": first_existing_field(ms, ("osm_ids_lineage",)),
                 "g_round1_relation": first_existing_field(gg, ("round1_relation",)),
                 "m_round1_relation": first_existing_field(ms, ("round1_relation",)),
                 "g_round1_fusion_type": first_existing_field(gg, ("round1_fusion_type",)),
                 "m_round1_fusion_type": first_existing_field(ms, ("round1_fusion_type",)),
                 "g_core_score": first_existing_field(gg, ("core_score",)),
                 "m_core_score": first_existing_field(ms, ("core_score",)),
                 "g_core_avg": first_existing_field(gg, ("core_avg_prob",)),
                 "m_core_avg": first_existing_field(ms, ("core_avg_prob",)),
                 "g_core_p90": first_existing_field(gg, ("core_p90_prob",)),
                 "m_core_p90": first_existing_field(ms, ("core_p90_prob",)),
                 "g_core_max": first_existing_field(gg, ("core_max_prob",)),
                 "m_core_max": first_existing_field(ms, ("core_max_prob",)),
                 "g_core_px_count": first_existing_field(gg, ("core_px_count",)),
                 "m_core_px_count": first_existing_field(ms, ("core_px_count",)),
                 "g_core_support": first_existing_field(gg, ("core_support_ratio",)),
                 "m_core_support": first_existing_field(ms, ("core_support_ratio",)),
                 "g_history_anchor": first_existing_field(gg, ("history_anchor",)),
                 "m_history_anchor": first_existing_field(ms, ("history_anchor",)),
                 "g_eligible": first_existing_field(gg, ("eligible_for_fusion",)),
                 "m_eligible": first_existing_field(ms, ("eligible_for_fusion",)),
                 "g_raster_cell": first_existing_field(gg, ("raster_cell_m",)),
                 "m_raster_cell": first_existing_field(ms, ("raster_cell_m",))}
    next_id = len(fusion_rows)
    matched_g_set = matched_g if isinstance(matched_g, set) else set(matched_g)
    matched_m_set = matched_m if isinstance(matched_m, set) else set(matched_m)
    has_g_source_layer = "source_layer" in gg_rows.columns
    has_m_source_layer = "source_layer" in ms_rows.columns

    for g_id in gg_rows.index:
        if g_id in matched_g_set:
            continue
        geom = gg_geom_dict[g_id]
        g_source = gg_rows.at[g_id, "source_layer"] if has_g_source_layer else None
        orig_src = g_source if pd.notna(g_source) else base_name
        fusion_rows.append({
            "fusion_id": next_id, "fusion_type": f"{base_name}_only", "rel_type": "1:0",
            "detail_side": "G", "source_layer": orig_src, "g_ids": str(g_id), "m_ids": "",
            "geom_area": round(geom.area, 2) if geom else 0.0,
            "suppress_flag": 0, **build_single_source_attr_record("G", g_id, gg_rows, field_map, base_name),
            "geometry": geom})
        next_id += 1

    for m_id in ms_rows.index:
        if m_id in matched_m_set:
            continue
        geom = ms_geom_dict[m_id]
        m_source = ms_rows.at[m_id, "source_layer"] if has_m_source_layer else None
        orig_src = m_source if pd.notna(m_source) else target_name
        fusion_rows.append({
            "fusion_id": next_id, "fusion_type": f"{target_name}_only", "rel_type": "0:1",
            "detail_side": "M", "source_layer": orig_src, "g_ids": "", "m_ids": str(m_id),
            "geom_area": round(geom.area, 2) if geom else 0.0,
            "suppress_flag": 0, **build_single_source_attr_record("M", m_id, ms_rows, field_map, target_name),
            "geometry": geom})
        next_id += 1
    return fusion_rows


def resolve_residual_conflicts_by_priority(fusion_rows: List[dict], cfg: MatchConfig, base_name: str,
                                           target_name: str) -> List[dict]:
    if not cfg.enable_residual_priority_resolve:
        return fusion_rows

    residual_records = []
    for row in fusion_rows:
        if int(row.get("suppress_flag", 0)) != 0:
            continue
        if not str(row.get("fusion_type", "")).endswith("_only"):
            continue
        geom = row.get("geometry", None)
        if geom is None or geom.is_empty:
            continue
        priority = source_priority_from_values(row.get("source_layer", ""), row.get("src_flag", ""))
        if priority <= 0:
            continue
        residual_records.append({"row_ref": row, "priority": priority, "geometry": geom, "geom_area": float(geom.area)})

    if len(residual_records) <= 1:
        return fusion_rows

    residual_gdf = gpd.GeoDataFrame(residual_records, geometry="geometry")

    for lower_priority in sorted(residual_gdf["priority"].unique()):
        lower_gdf = residual_gdf[residual_gdf["priority"] == lower_priority].copy().reset_index(drop=True)
        higher_gdf = residual_gdf[residual_gdf["priority"] > lower_priority].copy().reset_index(drop=True)
        if lower_gdf.empty or higher_gdf.empty:
            continue

        higher_gdf = higher_gdf.sort_values(by="priority", ascending=False).reset_index(drop=True)
        higher_sidx = higher_gdf.sindex

        for low_row in lower_gdf.itertuples(index=False):
            row_ref = low_row.row_ref
            if int(row_ref.get("suppress_flag", 0)) == 1:
                continue

            geom_i = low_row.geometry
            candidate_hits = list(higher_sidx.intersection(geom_i.bounds))
            if not candidate_hits:
                continue

            for hit in candidate_hits:
                high_row = higher_gdf.iloc[int(hit)]
                high_ref = high_row["row_ref"]
                if int(high_ref.get("suppress_flag", 0)) == 1:
                    continue

                geom_j = high_row.geometry
                if not geom_i.intersects(geom_j):
                    continue

                inter_area = geom_i.intersection(geom_j).area
                if inter_area <= 0 or inter_area < cfg.residual_overlap_area_min:
                    continue

                cover_i = inter_area / (low_row.geom_area + 1e-9)
                cover_j = inter_area / (float(high_row["geom_area"]) + 1e-9)
                if max(cover_i, cover_j) < cfg.residual_overlap_cover:
                    continue

                row_ref["suppress_flag"] = 1
                break

    return fusion_rows


# =========================================================
# V8 引擎对外开放的高级桥接函数
# =========================================================
def execute_v8_fusion(base_gdf, target_gdf, roads, cfg, base_name="Base", target_name="Target"):
    """
    ??????????? V8 ???????????????????? base_name ??target_name ?????????????????
    """
    logger.info(f"   -> [V8 Engine] ??????: {base_name} + {target_name} ...")
    gg, ms = base_gdf.copy(), target_gdf.copy()

    gg["geometry"] = gg.geometry.apply(safe_make_valid)
    ms["geometry"] = ms.geometry.apply(safe_make_valid)
    gg = gg[gg.geometry.notnull()].reset_index(drop=True)
    ms = ms[ms.geometry.notnull()].reset_index(drop=True)

    gg_df, ms_df = extract_base_features(gg, "g"), extract_base_features(ms, "m")
    gg, ms = pd.concat([gg, gg_df], axis=1), pd.concat([ms, ms_df], axis=1)

    g_nodes_dict = gg_df.set_index("g_id")[["area", "quality", "cx", "cy", "minx", "miny", "maxx", "maxy"]].to_dict("index")
    m_nodes_dict = ms_df.set_index("m_id")[["area", "quality", "cx", "cy", "minx", "miny", "maxx", "maxy"]].to_dict("index")
    gg_geom_dict = gg.set_index("g_id")["geometry"].to_dict()
    ms_geom_dict = ms.set_index("m_id")["geometry"].to_dict()

    if gg.empty or ms.empty:
        fusion_rows = append_unmatched_rows([], set(), set(), gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name, target_name)
        fusion_rows = resolve_residual_conflicts_by_priority(fusion_rows, cfg, base_name, target_name)
        fusion_export_rows = [r for r in fusion_rows if int(r.get("suppress_flag", 0)) == 0]
        if not fusion_export_rows:
            return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=gg.crs if gg.crs else ms.crs)
        return gpd.GeoDataFrame(fusion_export_rows, geometry="geometry", crs=gg.crs if gg.crs else ms.crs)

    edges, _ = generate_candidate_edges_v8(gg, ms, roads, cfg)
    if edges.empty:
        fusion_rows = append_unmatched_rows([], set(), set(), gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name, target_name)
        fusion_rows = resolve_residual_conflicts_by_priority(fusion_rows, cfg, base_name, target_name)
        fusion_export_rows = [r for r in fusion_rows if int(r.get("suppress_flag", 0)) == 0]
        if not fusion_export_rows:
            return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=gg.crs if gg.crs else ms.crs)
        return gpd.GeoDataFrame(fusion_export_rows, geometry="geometry", crs=gg.crs if gg.crs else ms.crs)

    edges_records = edges.to_dict("records")
    G_final = nx.Graph()

    for e in [e for e in edges_records if e["is_strong"]]:
        G_final.add_edge(f"g_{int(e['g_id'])}", f"m_{int(e['m_id'])}", weight=float(e["pure_support"]), data=e)

    core_components = list(nx.connected_components(G_final))
    node_to_core_id = {node: idx for idx, comp in enumerate(core_components) for node in comp}
    pseudo_core_id = len(core_components)

    for e in [e for e in edges_records if not e["is_strong"]]:
        u, v = f"g_{int(e['g_id'])}", f"m_{int(e['m_id'])}"
        u_core, v_core = node_to_core_id.get(u), node_to_core_id.get(v)
        if u_core is not None and v_core is None:
            if weak_edge_can_attach_to_core(e, outside_side="M", cfg=cfg): G_final.add_edge(u, v, weight=float(e["pure_support"]), data=e); node_to_core_id[v] = u_core
        elif v_core is not None and u_core is None:
            if weak_edge_can_attach_to_core(e, outside_side="G", cfg=cfg): G_final.add_edge(u, v, weight=float(e["pure_support"]), data=e); node_to_core_id[u] = v_core
        elif u_core is None and v_core is None:
            G_final.add_edge(u, v, weight=float(e["pure_support"]), data=e)
            node_to_core_id[u] = node_to_core_id[v] = pseudo_core_id
            pseudo_core_id += 1
        elif u_core == v_core:
            G_final.add_edge(u, v, weight=float(e["pure_support"]), data=e)

    components = list(nx.connected_components(G_final))
    edge_by_g = {}
    for _, _, data in G_final.edges(data=True):
        edge_by_g.setdefault(int(data["data"]["g_id"]), []).append(data["data"])

    comp_payloads = []
    for comp in components:
        comp_g = [int(n[2:]) for n in comp if str(n).startswith("g_")]
        comp_m_set = {int(n[2:]) for n in comp if str(n).startswith("m_")}
        comp_edges = [e for g in comp_g for e in edge_by_g.get(g, []) if int(e["m_id"]) in comp_m_set]
        if comp_edges:
            comp_payloads.append((comp_edges, {g: g_nodes_dict[g] for g in comp_g}, {m: m_nodes_dict[m] for m in comp_m_set}, cfg))

    final_groups = []
    if cfg.parallel_backend == "process" and cfg.workers > 1:
        with concurrent.futures.ProcessPoolExecutor(max_workers=cfg.workers) as executor:
            for res in executor.map(process_worker_v8, comp_payloads):
                final_groups.extend(res)
    else:
        for payload in comp_payloads:
            final_groups.extend(process_worker_v8(payload))

    rescued_groups = run_anchor_recall_for_unmatched(
        final_groups, gg, ms, gg_geom_dict, ms_geom_dict, g_nodes_dict, m_nodes_dict, cfg
    )
    if rescued_groups:
        logger.info("   -> [Anchor Recall] rescued %d unmatched singleton pairs", len(rescued_groups))
        final_groups.extend(rescued_groups)

    fusion_rows, matched_g, matched_m = build_fusion_rows(final_groups, gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name, target_name)
    fusion_rows = append_unmatched_rows(fusion_rows, matched_g, matched_m, gg, ms, gg_geom_dict, ms_geom_dict, cfg, base_name, target_name)
    fusion_rows = resolve_residual_conflicts_by_priority(fusion_rows, cfg, base_name, target_name)

    fusion_export_rows = [r for r in fusion_rows if int(r.get("suppress_flag", 0)) == 0]
    if not fusion_export_rows:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=gg.crs)
    return gpd.GeoDataFrame(fusion_export_rows, geometry="geometry", crs=gg.crs)
