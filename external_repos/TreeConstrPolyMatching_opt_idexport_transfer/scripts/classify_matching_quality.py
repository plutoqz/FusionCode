import argparse
import csv
import math
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString
from shapely.ops import unary_union


def split_pipe(value):
    value = (value or "").strip()
    if not value:
        return []
    return [item for item in value.split("|") if item != ""]


def split_int_pipe(value):
    return [int(item) for item in split_pipe(value)]


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_div(num, den):
    return num / den if den else 0.0


def union_geometries(gdf, ids):
    geoms = []
    for idx in ids:
        if 0 <= idx < len(gdf):
            geom = gdf.geometry.iloc[idx]
            if geom is not None and not geom.is_empty:
                geoms.append(geom)
    if not geoms:
        return None
    if len(geoms) == 1:
        return geoms[0]
    return unary_union(geoms)


def read_road_cases(path):
    road_cases = {}
    if not path:
        return road_cases
    road_path = Path(path)
    if not road_path.exists():
        return road_cases
    with road_path.open("r", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            match_id = int(row["match_id"])
            road_cases[match_id] = {
                "road_rule": row.get("rule", ""),
                "road_case_rank": row.get("case_rank", ""),
                "road_count": row.get("road_count", ""),
                "road_crossed_edges": row.get("crossed_edges", ""),
            }
    return road_cases


def classify_row(row, lam, area_ratio_limit, road_info):
    match_type = row["type"]
    if match_type == "unmatched":
        return "unmatched", "unmatched"

    if road_info:
        return "road_blocked", "reject_auto_fuse"

    containment_suspicious = (
        row["real_iou"] < lam
        and row["containment_min"] >= row["containment_threshold"]
        and row["area_ratio"] > area_ratio_limit
    )
    if containment_suspicious:
        return "containment_suspicious", "review_or_rematch"

    if match_type == "1to1":
        if (
            row["real_iou"] >= lam
            and row["coverage_set1"] >= lam
            and row["coverage_set2"] >= lam
            and row["area_ratio"] <= area_ratio_limit
        ):
            return "trusted_1to1", "auto_fuse"
        return "weak_1to1", "review"

    if match_type in {"1toN", "MtoN"}:
        if max(row["real_iou"], row["cover_balance"]) >= lam:
            return "valid_complex", "auto_fuse_complex"
        return "weak_complex", "review"

    return "weak_match", "review"


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_gis_layers(out_dir, buildings1, buildings2, classified_rows, max_cases):
    selected = [
        row
        for row in classified_rows
        if row["quality_class"] in {"road_blocked", "containment_suspicious", "weak_1to1", "weak_complex"}
    ]
    selected.sort(
        key=lambda row: (
            {"road_blocked": 4, "containment_suspicious": 3, "weak_1to1": 2, "weak_complex": 1}.get(
                row["quality_class"], 0
            ),
            row["group_size"],
            row["area_ratio"],
        ),
        reverse=True,
    )
    if max_cases:
        selected = selected[:max_cases]

    building_records = []
    building_geoms = []
    link_records = []
    link_geoms = []
    for case_rank, row in enumerate(selected, start=1):
        ids1 = split_int_pipe(row["set1_poly_ids"])
        ids2 = split_int_pipe(row["set2_poly_ids"])
        src1 = split_pipe(row["set1_source_ids"])
        src2 = split_pipe(row["set2_source_ids"])

        geom1 = union_geometries(buildings1, ids1)
        geom2 = union_geometries(buildings2, ids2)
        if geom1 is not None and geom2 is not None:
            link_records.append(
                {
                    "case_rank": case_rank,
                    "match_id": row["match_id"],
                    "type": row["type"],
                    "q_class": row["quality_class"],
                    "action": row["action"],
                    "real_iou": row["real_iou"],
                    "base_iou": row["baseline_iou_est"],
                    "area_ratio": row["area_ratio"],
                    "road_rule": row["road_rule"],
                }
            )
            link_geoms.append(LineString([geom1.centroid, geom2.centroid]))

        for pos, idx in enumerate(ids1):
            if 0 <= idx < len(buildings1):
                building_records.append(
                    {
                        "case_rank": case_rank,
                        "match_id": row["match_id"],
                        "type": row["type"],
                        "q_class": row["quality_class"],
                        "side": "MS",
                        "poly_idx": idx,
                        "src_id": (src1[pos] if pos < len(src1) else "")[:80],
                        "real_iou": row["real_iou"],
                        "area_ratio": row["area_ratio"],
                    }
                )
                building_geoms.append(buildings1.geometry.iloc[idx])
        for pos, idx in enumerate(ids2):
            if 0 <= idx < len(buildings2):
                building_records.append(
                    {
                        "case_rank": case_rank,
                        "match_id": row["match_id"],
                        "type": row["type"],
                        "q_class": row["quality_class"],
                        "side": "GG",
                        "poly_idx": idx,
                        "src_id": (src2[pos] if pos < len(src2) else "")[:80],
                        "real_iou": row["real_iou"],
                        "area_ratio": row["area_ratio"],
                    }
                )
                building_geoms.append(buildings2.geometry.iloc[idx])

    gis_dir = out_dir / "cases_gis"
    shp_dir = gis_dir / "shp"
    gis_dir.mkdir(parents=True, exist_ok=True)
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = gis_dir / "matching_quality_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    layers = {
        "case_buildings": gpd.GeoDataFrame(building_records, geometry=building_geoms, crs=buildings1.crs),
        "case_links": gpd.GeoDataFrame(link_records, geometry=link_geoms, crs=buildings1.crs),
    }
    for layer_name, gdf in layers.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Classify C++ matching results with robust geometry and road rules.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--road-cases", default="", help="Optional road_side_rule_cases.csv")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS for geometry metrics")
    parser.add_argument("--lambda-value", type=float, default=0.3, help="Original lambda threshold")
    parser.add_argument("--containment-threshold", type=float, default=0.95, help="Containment threshold")
    parser.add_argument("--area-ratio-limit", type=float, default=0.0, help="0 means use 1/lambda")
    parser.add_argument("--road-penalty", type=float, default=1.0)
    parser.add_argument("--containment-penalty", type=float, default=1.0)
    parser.add_argument("--max-gis-cases", type=int, default=500)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    lam = args.lambda_value
    area_ratio_limit = args.area_ratio_limit if args.area_ratio_limit > 0 else 1.0 / lam

    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    road_cases = read_road_cases(args.road_cases)

    classified_rows = []
    with Path(args.groups).open("r", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            match_id = int(row["match_id"])
            match_type = row.get("type", "")
            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            baseline_weight = to_float(row.get("weight"))
            baseline_iou_est = baseline_weight + lam if match_id >= 0 else 0.0

            metrics = {
                "area_set1": 0.0,
                "area_set2": 0.0,
                "intersection_area": 0.0,
                "union_area": 0.0,
                "real_iou": 0.0,
                "coverage_set1": 0.0,
                "coverage_set2": 0.0,
                "cover_balance": 0.0,
                "containment_min": 0.0,
                "area_ratio": 0.0,
            }

            if match_id >= 0 and ids1 and ids2:
                geom1 = union_geometries(buildings1, ids1)
                geom2 = union_geometries(buildings2, ids2)
                if geom1 is not None and geom2 is not None and not geom1.is_empty and not geom2.is_empty:
                    inter_area = geom1.intersection(geom2).area
                    union_area = geom1.union(geom2).area
                    area1 = geom1.area
                    area2 = geom2.area
                    min_area = min(area1, area2)
                    max_area = max(area1, area2)
                    cov1 = safe_div(inter_area, area1)
                    cov2 = safe_div(inter_area, area2)
                    metrics.update(
                        {
                            "area_set1": area1,
                            "area_set2": area2,
                            "intersection_area": inter_area,
                            "union_area": union_area,
                            "real_iou": safe_div(inter_area, union_area),
                            "coverage_set1": cov1,
                            "coverage_set2": cov2,
                            "cover_balance": math.sqrt(max(cov1, 0.0) * max(cov2, 0.0)),
                            "containment_min": safe_div(inter_area, min_area),
                            "area_ratio": safe_div(max_area, min_area),
                        }
                    )

            road_info = road_cases.get(match_id, {})
            quality_input = {
                **metrics,
                "type": match_type,
                "containment_threshold": args.containment_threshold,
            }
            quality_class, action = classify_row(quality_input, lam, area_ratio_limit, road_info)
            road_penalty = args.road_penalty if quality_class == "road_blocked" else 0.0
            containment_penalty = args.containment_penalty if quality_class == "containment_suspicious" else 0.0
            robust_geo_score = max(metrics["real_iou"], metrics["cover_balance"])
            corrected_weight = robust_geo_score - lam - road_penalty - containment_penalty

            classified_rows.append(
                {
                    "match_id": match_id,
                    "type": match_type,
                    "n_set1": len(ids1),
                    "n_set2": len(ids2),
                    "group_size": len(ids1) + len(ids2),
                    "baseline_weight": baseline_weight,
                    "baseline_iou_est": baseline_iou_est,
                    "real_iou": metrics["real_iou"],
                    "coverage_set1": metrics["coverage_set1"],
                    "coverage_set2": metrics["coverage_set2"],
                    "cover_balance": metrics["cover_balance"],
                    "containment_min": metrics["containment_min"],
                    "area_set1": metrics["area_set1"],
                    "area_set2": metrics["area_set2"],
                    "area_ratio": metrics["area_ratio"],
                    "robust_geo_score": robust_geo_score,
                    "corrected_weight": corrected_weight,
                    "quality_class": quality_class,
                    "action": action,
                    "road_rule": road_info.get("road_rule", ""),
                    "road_case_rank": road_info.get("road_case_rank", ""),
                    "road_count": road_info.get("road_count", ""),
                    "road_crossed_edges": road_info.get("road_crossed_edges", ""),
                    "set1_poly_ids": row.get("set1_poly_ids", ""),
                    "set1_source_ids": row.get("set1_source_ids", ""),
                    "set2_poly_ids": row.get("set2_poly_ids", ""),
                    "set2_source_ids": row.get("set2_source_ids", ""),
                }
            )

    fields = list(classified_rows[0].keys()) if classified_rows else []
    write_csv(out_dir / "matching_quality_groups.csv", fields, classified_rows)
    write_csv(
        out_dir / "accepted_auto_fuse_groups.csv",
        fields,
        [row for row in classified_rows if row["action"] in {"auto_fuse", "auto_fuse_complex"}],
    )
    write_csv(
        out_dir / "rejected_or_review_groups.csv",
        fields,
        [row for row in classified_rows if row["action"] not in {"auto_fuse", "auto_fuse_complex", "unmatched"}],
    )

    class_counts = {}
    type_class_counts = {}
    for row in classified_rows:
        cls = row["quality_class"]
        class_counts[cls] = class_counts.get(cls, 0) + 1
        key = (row["type"], cls)
        type_class_counts[key] = type_class_counts.get(key, 0) + 1

    summary = [
        {"metric": "lambda", "value": lam},
        {"metric": "area_ratio_limit", "value": area_ratio_limit},
        {"metric": "containment_threshold", "value": args.containment_threshold},
        {"metric": "total_groups", "value": len(classified_rows)},
        {"metric": "auto_fuse_groups", "value": sum(1 for row in classified_rows if row["action"] in {"auto_fuse", "auto_fuse_complex"})},
        {"metric": "review_or_reject_groups", "value": sum(1 for row in classified_rows if row["action"] in {"review", "review_or_rematch", "reject_auto_fuse"})},
    ]
    for cls in sorted(class_counts):
        summary.append({"metric": f"class_{cls}", "value": class_counts[cls]})
    write_csv(out_dir / "matching_quality_summary.csv", ["metric", "value"], summary)

    distribution = [
        {"type": match_type, "quality_class": cls, "count": count}
        for (match_type, cls), count in sorted(type_class_counts.items())
    ]
    write_csv(out_dir / "matching_quality_distribution.csv", ["type", "quality_class", "count"], distribution)
    write_gis_layers(out_dir, buildings1, buildings2, classified_rows, args.max_gis_cases)

    print(f"Wrote quality classification to {out_dir}")
    for item in summary:
        print(f"{item['metric']}: {item['value']}")


if __name__ == "__main__":
    main()
