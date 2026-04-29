import logging
import math
import time

import numpy as np
from shapely.affinity import scale

from models.spatial_optimizer import _get_overlap_pairs_with_area, summarize_conflict_pairs


logger = logging.getLogger(__name__)


def _count_conflict_buildings(overlaps_map):
    touched = set()
    for a, b in overlaps_map.keys():
        touched.add(a)
        touched.add(b)
    return int(len(touched))


def _pick_first_valid(row, fields, default=None):
    for field in fields:
        if field not in row.index:
            continue
        value = row.get(field)
        if value is None:
            continue
        try:
            if np.isnan(value):
                continue
        except Exception:
            pass
        return value
    return default


def _effective_confidence(row):
    source_fields = []
    for field in ("gg_confidence_raw", "ms_confidence_raw"):
        if field in row.index:
            value = row.get(field)
            if value is None:
                continue
            try:
                value = float(value)
            except Exception:
                continue
            if np.isfinite(value):
                source_fields.append(max(0.0, min(1.0, value)))
    if source_fields:
        return float(max(source_fields))

    fallback = _pick_first_valid(
        row,
        (
            "presence_score_2023",
            "wzp_score",
            "presence_core_score_2023",
            "core_score",
            "presence_mean_prob_2023",
            "avg_prob",
            "presence_core_mean_prob_2023",
            "core_avg_prob",
        ),
        default=0.5,
    )
    try:
        fallback = float(fallback)
    except Exception:
        fallback = 0.5
    if not np.isfinite(fallback):
        fallback = 0.5
    return float(max(0.0, min(1.0, fallback)))


def _pair_shrink_priority(current_gdf, a, b):
    geom_a = current_gdf.at[a, "geometry"]
    geom_b = current_gdf.at[b, "geometry"]
    area_a = float(max(geom_a.area, 1e-9))
    area_b = float(max(geom_b.area, 1e-9))
    area_sum = max(area_a + area_b, 1e-9)

    conf_a = _effective_confidence(current_gdf.loc[a])
    conf_b = _effective_confidence(current_gdf.loc[b])
    area_ratio_a = area_a / area_sum
    area_ratio_b = area_b / area_sum

    score_a = 0.65 * (1.0 - conf_a) + 0.35 * area_ratio_a
    score_b = 0.65 * (1.0 - conf_b) + 0.35 * area_ratio_b
    conf_gap = abs(conf_a - conf_b)

    if conf_gap >= 0.15:
        primary, secondary = (a, b) if conf_a < conf_b else (b, a)
    elif abs(score_a - score_b) > 1e-9:
        primary, secondary = (a, b) if score_a > score_b else (b, a)
    elif area_a >= area_b:
        primary, secondary = a, b
    else:
        primary, secondary = b, a

    return {
        "primary": primary,
        "secondary": secondary,
        "score_a": float(score_a),
        "score_b": float(score_b),
        "conf_a": float(conf_a),
        "conf_b": float(conf_b),
        "area_a": float(area_a),
        "area_b": float(area_b),
        "conf_gap": float(conf_gap),
    }


def _select_target_buildings(current_gdf, overlaps_map, threshold_area_m2, cumulative_area_change_pct, scale_cap_pct):
    selected = set()
    all_candidate_ids = set()
    targeted_pairs = 0
    primary_only_pairs = 0
    dual_side_pairs = 0
    threshold_area_m2 = float(threshold_area_m2)

    for (a, b), area in overlaps_map.items():
        if area > threshold_area_m2:
            continue
        targeted_pairs += 1
        all_candidate_ids.add(a)
        all_candidate_ids.add(b)
        decision = _pair_shrink_priority(current_gdf, a, b)
        primary = decision["primary"]
        secondary = decision["secondary"]
        primary_cap = cumulative_area_change_pct.get(primary, 0.0) >= scale_cap_pct - 1e-9
        secondary_cap = cumulative_area_change_pct.get(secondary, 0.0) >= scale_cap_pct - 1e-9

        if not primary_cap:
            selected.add(primary)
            primary_only_pairs += 1
            continue

        if not secondary_cap:
            selected.add(secondary)
            primary_only_pairs += 1
            continue

        selected.add(primary)
        selected.add(secondary)
        dual_side_pairs += 1

    return {
        "selected_ids": selected,
        "all_candidate_ids": all_candidate_ids,
        "targeted_pairs": int(targeted_pairs),
        "primary_only_pairs": int(primary_only_pairs),
        "dual_side_pairs": int(dual_side_pairs),
    }


def run_post_conflict_shrink_refinement(
    gdf_bldg,
    threshold_area_m2,
    scale_cap_pct,
    scale_step_pct,
    silent=False,
):
    current_gdf = gdf_bldg.copy()
    current_gdf["post_shrink_applied"] = False
    current_gdf["post_shrink_pct"] = 0.0

    baseline_overlaps = _get_overlap_pairs_with_area(current_gdf)
    baseline_summary = summarize_conflict_pairs(current_gdf)
    threshold_area_m2 = float(threshold_area_m2)
    scale_cap_pct = float(scale_cap_pct)
    scale_step_pct = float(scale_step_pct)

    targeted_pairs = [(a, b) for (a, b), area in baseline_overlaps.items() if area <= threshold_area_m2]
    all_candidate_ids = set()
    for a, b in targeted_pairs:
        all_candidate_ids.add(a)
        all_candidate_ids.add(b)

    summary = {
        "enabled": True,
        "threshold_area_m2": threshold_area_m2,
        "scale_cap_pct": scale_cap_pct,
        "scale_step_pct": scale_step_pct,
        "selection_strategy": "uniform_all_within_threshold_stepwise",
        "confidence_margin_prefer_single_side": 0.0,
        "selected_buildings": int(len(all_candidate_ids)),
        "target_pairs_before": int(len(targeted_pairs)),
        "target_pairs_after": int(len(targeted_pairs)),
        "primary_only_pairs_before": 0,
        "dual_side_pairs_before": int(len(targeted_pairs)),
        "primary_only_pairs_after": 0,
        "dual_side_pairs_after": 0,
        "scaled_buildings": 0,
        "initial_conflict_pairs": int(baseline_summary["pair_count"]),
        "final_conflict_pairs": int(baseline_summary["pair_count"]),
        "initial_conflict_buildings": int(_count_conflict_buildings(baseline_overlaps)),
        "final_conflict_buildings": int(_count_conflict_buildings(baseline_overlaps)),
        "initial_overlap_area_m2": float(baseline_summary["overlap_area_m2"]),
        "final_overlap_area_m2": float(baseline_summary["overlap_area_m2"]),
        "pairs_reduced": 0,
        "pairs_reduced_pct": 0.0,
        "area_loss_m2_subset": 0.0,
        "area_loss_pct_subset": 0.0,
        "max_area_change_pct_used": 0.0,
        "mean_area_change_pct_used": 0.0,
        "elapsed_sec": 0.0,
    }

    if not all_candidate_ids:
        if not silent:
            logger.info(">>> [Post Shrink] skipped: no conflict buildings matched threshold <= %.2f m^2", threshold_area_m2)
        return current_gdf, summary

    start = time.time()
    orig_geoms = {idx: current_gdf.at[idx, "geometry"] for idx in all_candidate_ids}
    cumulative_area_change_pct = {idx: 0.0 for idx in all_candidate_ids}
    subset_area_before = float(sum(orig_geoms[idx].area for idx in all_candidate_ids))
    max_steps = max(1, int(math.ceil(scale_cap_pct / max(scale_step_pct, 1e-9))))

    for _ in range(max_steps):
        overlaps_now = _get_overlap_pairs_with_area(current_gdf)
        targeted_pairs_now = [(a, b) for (a, b), area in overlaps_now.items() if area <= threshold_area_m2]
        if not targeted_pairs_now:
            break

        conflict_nodes_now = set()
        for a, b in targeted_pairs_now:
            conflict_nodes_now.add(a)
            conflict_nodes_now.add(b)

        new_candidate_ids = conflict_nodes_now - set(cumulative_area_change_pct.keys())
        for idx in new_candidate_ids:
            cumulative_area_change_pct[idx] = 0.0
            orig_geoms[idx] = current_gdf.at[idx, "geometry"]
            all_candidate_ids.add(idx)
            subset_area_before += float(orig_geoms[idx].area)

        shrink_ids = []
        for idx in conflict_nodes_now:
            next_pct = cumulative_area_change_pct.get(idx, 0.0) + scale_step_pct
            if next_pct <= scale_cap_pct + 1e-9:
                shrink_ids.append(idx)

        if not shrink_ids:
            break

        for idx in shrink_ids:
            new_pct = min(scale_cap_pct, cumulative_area_change_pct.get(idx, 0.0) + scale_step_pct)
            ds_val = math.sqrt(max(1.0 - new_pct, 1e-9))
            current_gdf.at[idx, "geometry"] = scale(orig_geoms[idx], xfact=ds_val, yfact=ds_val, origin="centroid")
            current_gdf.at[idx, "post_shrink_applied"] = True
            current_gdf.at[idx, "post_shrink_pct"] = float(new_pct)
            if "final_ds" in current_gdf.columns:
                base_final_ds = float(gdf_bldg.at[idx, "final_ds"]) if "final_ds" in gdf_bldg.columns else 1.0
                current_gdf.at[idx, "final_ds"] = base_final_ds * ds_val
            cumulative_area_change_pct[idx] = float(new_pct)

    if "opt_ds" in current_gdf.columns and "final_ds" in current_gdf.columns:
        current_gdf["opt_ds"] = current_gdf["final_ds"].round(3)

    overlaps_after = _get_overlap_pairs_with_area(current_gdf)
    after_summary = summarize_conflict_pairs(current_gdf)
    target_pairs_after = int(sum(1 for area in overlaps_after.values() if area <= threshold_area_m2))
    subset_area_after = float(current_gdf.loc[list(all_candidate_ids)].geometry.area.sum()) if all_candidate_ids else 0.0
    changed_pcts = [pct for pct in cumulative_area_change_pct.values() if pct > 1e-9]

    summary.update({
        "selected_buildings": int(len(all_candidate_ids)),
        "scaled_buildings": int(len(changed_pcts)),
        "final_conflict_pairs": int(after_summary["pair_count"]),
        "final_conflict_buildings": int(_count_conflict_buildings(overlaps_after)),
        "final_overlap_area_m2": float(after_summary["overlap_area_m2"]),
        "target_pairs_after": target_pairs_after,
        "primary_only_pairs_after": 0,
        "dual_side_pairs_after": target_pairs_after,
        "pairs_reduced": int(baseline_summary["pair_count"] - after_summary["pair_count"]),
        "pairs_reduced_pct": float(((baseline_summary["pair_count"] - after_summary["pair_count"]) / max(baseline_summary["pair_count"], 1)) * 100.0),
        "area_loss_m2_subset": float(max(subset_area_before - subset_area_after, 0.0)),
        "area_loss_pct_subset": float((max(subset_area_before - subset_area_after, 0.0) / max(subset_area_before, 1e-9)) * 100.0 if subset_area_before > 0 else 0.0),
        "max_area_change_pct_used": float(max(changed_pcts) if changed_pcts else 0.0),
        "mean_area_change_pct_used": float(np.mean(changed_pcts) if changed_pcts else 0.0),
        "elapsed_sec": float(time.time() - start),
    })

    if not silent:
        logger.info(
            ">>> [Post Shrink] threshold<=%.2f m^2 | cap=%.2f%% | selected=%d | scaled=%d | conflict_pairs %d -> %d",
            summary["threshold_area_m2"],
            summary["scale_cap_pct"] * 100.0,
            summary["selected_buildings"],
            summary["scaled_buildings"],
            summary["initial_conflict_pairs"],
            summary["final_conflict_pairs"],
        )

    return current_gdf, summary
