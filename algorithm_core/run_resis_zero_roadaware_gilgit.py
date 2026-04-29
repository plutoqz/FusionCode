import copy
import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import pandas as pd

from config import CONFIG
from main import resolve_writable_path, write_conflict_pair_details
from models.post_conflict_shrink_refiner import run_post_conflict_shrink_refinement
import models.spatial_optimizer as spatial_optimizer
from models.spatial_optimizer import calculate_metrics, run_graph_optimization_v5, summarize_conflict_pairs
from run_formal_neighbor_extension_suite import ensure_opt_fields
from run_fusion_and_conflict_experiment import run_pipeline


INPUT_RUN_MARKER = "formal_neighbor_extension_20260410_141429"
FUSED_NAME = "fusion_stage3_before_adjustment.gpkg"
ROADS_NAME = "roads_preprocessed_for_conflict.gpkg"
DEFAULT_DATA_DIR = "D:/\u6bd5\u4e1a\u8bba\u6587/\u8303\u56f4"
DEFAULT_OUT_DIR = "D:/\u6bd5\u4e1a\u8bba\u6587/\u8303\u56f4/resuult/\u5409\u5c14\u5409\u7279/local_fusion_output"


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run zero-overlap and road-aware Gilgit experiments either from cache or through the full formal pipeline."
    )
    parser.add_argument("--full-pipeline", action="store_true", help="Run the formal fusion pipeline first and use in-memory data.")
    parser.add_argument("--gg-path", default=os.path.join(DEFAULT_DATA_DIR, "gg_clip.shp"))
    parser.add_argument("--ms-path", default=os.path.join(DEFAULT_DATA_DIR, "ms_clip.shp"))
    parser.add_argument("--osm-path", default=os.path.join(DEFAULT_DATA_DIR, "osm_clip.shp"))
    parser.add_argument("--road-path", default=os.path.join(DEFAULT_DATA_DIR, "osm_road1.shp"))
    parser.add_argument("--obm-path", default=None)
    parser.add_argument("--prob-path", default=CONFIG.R_PROB)
    parser.add_argument("--height-path", default=CONFIG.R_HEIGHT)
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--n-jobs", type=int, default=4)
    parser.add_argument(
        "--cases",
        default="F0,Z0,Z1,Z2",
        help="Comma-separated case ids to run: F0,Z0,Z1,Z2,Z2L,Z2F.",
    )
    return parser.parse_args()


def find_input_file(filename: str) -> Path:
    search_roots = [
        Path("D:/毕业论文/范围/resuult/吉尔吉特/local_fusion_output"),
        Path("D:/"),
    ]
    matches = []
    for root in search_roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob(filename):
                if INPUT_RUN_MARKER in str(p):
                    matches.append(p)
        except OSError:
            continue
        if matches:
            break
    if not matches:
        raise FileNotFoundError(f"Could not find {filename!r} with marker {INPUT_RUN_MARKER!r}")
    return max(matches, key=lambda p: p.stat().st_mtime)


def restore_config(snapshot) -> None:
    for key, value in vars(snapshot).items():
        setattr(spatial_optimizer.CONFIG, key, value)


def apply_overrides(overrides: dict) -> None:
    for key, value in overrides.items():
        setattr(spatial_optimizer.CONFIG, key, value)


def compact_metrics(metrics: dict, prefix: str) -> dict:
    keys = [
        "retention_rate_pct",
        "deleted_count",
        "crr_pct",
        "overlap_area_before_m2",
        "overlap_area_after_m2",
        "initial_conflict_pairs",
        "final_conflict_pairs",
        "completely_resolved_pairs",
        "partially_reduced_pairs",
        "new_conflict_pairs",
        "net_conflict_reduction_pairs",
        "net_conflict_reduction_pct",
        "rmse_m",
        "max_shift_m",
        "avg_iou",
        "road_rer_pct",
        "road_encroach_before_m2",
        "road_encroach_after_m2",
        "road_conflict_pairs_before",
        "road_conflict_pairs_after",
        "road_conflict_buildings_before",
        "road_conflict_buildings_after",
        "road_conflict_pair_resolved_pct",
        "road_conflict_building_resolved_pct",
        "avg_scale",
        "min_scale_used",
        "area_loss_pct",
    ]
    return {f"{prefix}_{key}": metrics.get(key) for key in keys}


def run_post_shrink(gdf):
    return run_post_conflict_shrink_refinement(
        gdf,
        threshold_area_m2=float(CONFIG.POST_SHRINK_THRESHOLD_M2),
        scale_cap_pct=float(CONFIG.POST_SHRINK_SCALE_CAP_PCT),
        scale_step_pct=float(CONFIG.POST_SHRINK_SCALE_STEP_PCT),
        silent=False,
    )


def evaluate_result(case_name, fused, roads, graph_gdf, graph_elapsed, scenario_dir, config_info):
    graph_gdf = ensure_opt_fields(graph_gdf)
    graph_summary = summarize_conflict_pairs(graph_gdf)
    graph_metrics = calculate_metrics(ensure_opt_fields(fused), graph_gdf, roads, silent=True)

    post_start = time.time()
    final_gdf, post_summary = run_post_shrink(graph_gdf.copy())
    post_elapsed = time.time() - post_start
    final_gdf = ensure_opt_fields(final_gdf)
    post_summary_geom = summarize_conflict_pairs(final_gdf)
    post_metrics, pair_details = calculate_metrics(
        ensure_opt_fields(fused),
        final_gdf,
        roads,
        silent=True,
        return_pair_details=True,
    )
    detail_paths = write_conflict_pair_details(scenario_dir, pair_details)

    output_path = resolve_writable_path(os.path.join(scenario_dir, f"{case_name}_output.gpkg"))
    final_gdf.to_file(output_path, driver="GPKG", engine="pyogrio")

    return {
        "case": case_name,
        "config": config_info,
        "graph_elapsed_sec": float(graph_elapsed),
        "post_shrink_elapsed_sec": float(post_elapsed),
        "graph_conflict_pairs": int(graph_summary["pair_count"]),
        "graph_overlap_area_m2": float(graph_summary["overlap_area_m2"]),
        "post_conflict_pairs": int(post_summary_geom["pair_count"]),
        "post_overlap_area_m2": float(post_summary_geom["overlap_area_m2"]),
        "post_pairs_delta": int(graph_summary["pair_count"] - post_summary_geom["pair_count"]),
        "post_area_delta_m2": float(graph_summary["overlap_area_m2"] - post_summary_geom["overlap_area_m2"]),
        "post_shrink_summary": post_summary,
        "output_gpkg": output_path,
        **detail_paths,
        **compact_metrics(graph_metrics, "graph"),
        **compact_metrics(post_metrics, "post"),
    }


def run_single_case(case_name, fused, roads, out_dir, overrides):
    print(f"\n=== {case_name} ===", flush=True)
    print(overrides, flush=True)
    apply_overrides(overrides)
    scenario_dir = os.path.join(out_dir, case_name)
    os.makedirs(scenario_dir, exist_ok=True)
    start = time.time()
    graph_gdf, _ = run_graph_optimization_v5(fused.copy(), roads, return_deleted=True)
    return evaluate_result(case_name, fused, roads, graph_gdf, time.time() - start, scenario_dir, dict(overrides))


def run_two_stage(case_name, fused, roads, out_dir, stage1_iterations=None, stage2_iterations=None):
    print(f"\n=== {case_name} ===", flush=True)
    base = copy.deepcopy(spatial_optimizer.CONFIG)
    stage1 = {
        "overlap_min_area": 0.5,
        "w_road_expulsion": base.w_road_expulsion * 1.5,
        "w_road_barrier": base.w_road_barrier * 1.5,
        "w_neighbor_spring": base.w_neighbor_spring * 0.5,
    }
    if stage1_iterations is not None:
        stage1["max_outer_iterations"] = int(stage1_iterations)
    stage2 = {
        "overlap_min_area": 0.0,
        "road_conflict_road_expulsion_multiplier": 1.8,
        "road_conflict_road_barrier_multiplier": 1.5,
        "road_conflict_neighbor_multiplier": 0.5,
        "road_conflict_small_overlap_multiplier": 0.5,
        "road_conflict_small_overlap_area": 0.5,
    }
    if stage2_iterations is not None:
        stage2["max_outer_iterations"] = int(stage2_iterations)
    print("stage1", stage1, flush=True)
    print("stage2", stage2, flush=True)
    scenario_dir = os.path.join(out_dir, case_name)
    os.makedirs(scenario_dir, exist_ok=True)
    start = time.time()
    apply_overrides(stage1)
    stage1_gdf, _ = run_graph_optimization_v5(fused.copy(), roads, return_deleted=True)
    restore_config(base)
    apply_overrides(stage2)
    stage2_gdf, _ = run_graph_optimization_v5(stage1_gdf.copy(), roads, return_deleted=True)
    return evaluate_result(case_name, fused, roads, stage2_gdf, time.time() - start, scenario_dir, {
        "stage1": stage1,
        "stage2": stage2,
    })


def write_result_tables(results, out_dir):
    json_path = out_dir / "resis_zero_roadaware_gilgit_results.json"
    csv_path = out_dir / "resis_zero_roadaware_gilgit_summary.csv"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump({"results": results}, f, ensure_ascii=False, indent=2)

    df = pd.DataFrame(results)
    drop_cols = [col for col in ["config", "post_shrink_summary"] if col in df.columns]
    df.drop(columns=drop_cols).to_csv(csv_path, index=False, encoding="utf-8-sig")
    return df, json_path, csv_path


def main():
    args = parse_args()
    CONFIG.N_JOBS = int(args.n_jobs)
    CONFIG.OUT_DIR = args.out_dir

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    if args.full_pipeline:
        out_dir = Path(args.out_dir) / f"resis_zero_roadaware_full_gilgit_{stamp}"
        out_dir.mkdir(parents=True, exist_ok=True)
        pipeline = run_pipeline(args, str(out_dir))
        fused = ensure_opt_fields(pipeline["fused_final_raw"])
        roads = pipeline["roads_clean"]
        fused_path = Path(pipeline["pipeline_summary"]["fused_output_gpkg"])
        roads_path = Path(pipeline["pipeline_summary"]["roads_output_gpkg"]) if pipeline["pipeline_summary"]["roads_output_gpkg"] else None
    else:
        fused_path = find_input_file(FUSED_NAME)
        roads_path = find_input_file(ROADS_NAME)
        out_dir = fused_path.parent / f"resis_zero_roadaware_gilgit_{stamp}"
        out_dir.mkdir(parents=True, exist_ok=True)
        fused = ensure_opt_fields(gpd.read_file(fused_path, engine="pyogrio"))
        roads = gpd.read_file(roads_path, engine="pyogrio")

    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Fused input: {fused_path}", flush=True)
    print(f"Road input : {roads_path}", flush=True)
    print(f"Output dir : {out_dir}", flush=True)

    print(f"Loaded fused={len(fused)} roads={len(roads)}", flush=True)

    original = copy.deepcopy(spatial_optimizer.CONFIG)
    requested_cases = {item.strip().upper() for item in args.cases.split(",") if item.strip()}
    cases = [
        ("F0", "F0_formal_baseline", {}),
        ("Z0", "Z0_zero_overlap", {"overlap_min_area": 0.0}),
        ("Z1", "Z1_road_aware_zero", {
            "overlap_min_area": 0.0,
            "road_conflict_road_expulsion_multiplier": 1.8,
            "road_conflict_road_barrier_multiplier": 1.5,
            "road_conflict_neighbor_multiplier": 0.5,
            "road_conflict_small_overlap_multiplier": 0.5,
            "road_conflict_small_overlap_area": 0.5,
        }),
    ]

    results = []
    try:
        for case_id, case_name, overrides in cases:
            if case_id not in requested_cases:
                continue
            restore_config(original)
            results.append(run_single_case(case_name, fused, roads, str(out_dir), overrides))
            write_result_tables(results, out_dir)
        restore_config(original)
        if "Z2" in requested_cases:
            results.append(run_two_stage("Z2_two_stage_road_first", fused, roads, str(out_dir)))
            write_result_tables(results, out_dir)
        if "Z2L" in requested_cases:
            restore_config(original)
            results.append(run_two_stage(
                "Z2_light_road_first_1plus3",
                fused,
                roads,
                str(out_dir),
                stage1_iterations=1,
                stage2_iterations=3,
            ))
            write_result_tables(results, out_dir)
        if "Z2F" in requested_cases:
            restore_config(original)
            results.append(run_two_stage(
                "Z2_lite_fast_road_first_1plus2",
                fused,
                roads,
                str(out_dir),
                stage1_iterations=1,
                stage2_iterations=2,
            ))
            write_result_tables(results, out_dir)
    finally:
        restore_config(original)

    df, json_path, csv_path = write_result_tables(results, out_dir)
    print("\nSUMMARY", flush=True)
    print(
        df[
            [
                "case",
                "post_final_conflict_pairs",
                "post_net_conflict_reduction_pct",
                "post_crr_pct",
                "post_road_rer_pct",
                "post_road_conflict_pair_resolved_pct",
                "post_road_conflict_building_resolved_pct",
                "post_rmse_m",
                "post_avg_iou",
                "post_area_loss_pct",
            ]
        ].to_string(index=False),
        flush=True,
    )
    print(f"\nWrote: {json_path}", flush=True)
    print(f"Wrote: {csv_path}", flush=True)


if __name__ == "__main__":
    main()
