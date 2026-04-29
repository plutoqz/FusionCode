import argparse
import csv
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString


def split_ids(value):
    if value is None or pd.isna(value) or value == "":
        return []
    value = str(value)
    sep = "|" if "|" in value else ";"
    return [item for item in value.split(sep) if item != ""]


def group_signature(row):
    return (
        tuple(sorted(split_ids(row.get("set1_poly_ids", "")))),
        tuple(sorted(split_ids(row.get("set2_poly_ids", "")))),
    )


def read_groups(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def build_object_index(groups):
    index = {1: {}, 2: {}}
    for row in groups:
        s1 = tuple(sorted(split_ids(row.get("set1_poly_ids", ""))))
        s2 = tuple(sorted(split_ids(row.get("set2_poly_ids", ""))))
        record = {
            "match_id": row["match_id"],
            "type": row["type"],
            "set1": s1,
            "set2": s2,
            "weight": row.get("weight", ""),
        }
        for item in s1:
            index[1][item] = record
        for item in s2:
            index[2][item] = record
    return index


def classify_changed_1ton(row, staged_index):
    set1 = tuple(sorted(split_ids(row.get("set1_poly_ids", ""))))
    set2 = tuple(sorted(split_ids(row.get("set2_poly_ids", ""))))
    if len(set1) == 1 and len(set2) > 1:
        single_side, single_id = 1, set1[0]
        many_side, many_ids = 2, set2
    elif len(set2) == 1 and len(set1) > 1:
        single_side, single_id = 2, set2[0]
        many_side, many_ids = 1, set1
    else:
        return "not_1toN"

    single_record = staged_index[single_side].get(single_id)
    if not single_record or single_record["type"] == "unmatched":
        if all(
            (not staged_index[many_side].get(mid)) or staged_index[many_side].get(mid)["type"] == "unmatched"
            for mid in many_ids
        ):
            return "all_unmatched"
        return "single_unmatched_many_changed"

    staged_single_counterparts = single_record["set2"] if single_side == 1 else single_record["set1"]
    staged_single_counterparts = tuple(sorted(staged_single_counterparts))
    remaining_many = [mid for mid in many_ids if mid not in staged_single_counterparts]
    remaining_unmatched = [
        mid
        for mid in remaining_many
        if (not staged_index[many_side].get(mid)) or staged_index[many_side].get(mid)["type"] == "unmatched"
    ]

    if single_record["type"] == "1to1" and len(staged_single_counterparts) == 1:
        if staged_single_counterparts[0] in many_ids and len(remaining_unmatched) == len(remaining_many):
            return "downgraded_to_1to1_plus_unmatched"
        return "single_to_1to1_reorganized"

    if single_record["type"] == "1toN" and set(staged_single_counterparts).issubset(set(many_ids)):
        if len(remaining_unmatched) == len(remaining_many):
            return "reduced_1toN_plus_unmatched"
        return "reduced_1toN_plus_changed"

    return "reorganized"


def classify_changed_1to1(row, staged_index):
    set1 = tuple(sorted(split_ids(row.get("set1_poly_ids", ""))))
    set2 = tuple(sorted(split_ids(row.get("set2_poly_ids", ""))))
    if len(set1) != 1 or len(set2) != 1:
        return "not_1to1"
    rec1 = staged_index[1].get(set1[0])
    rec2 = staged_index[2].get(set2[0])
    rec1_unmatched = (not rec1) or rec1["type"] == "unmatched"
    rec2_unmatched = (not rec2) or rec2["type"] == "unmatched"
    if rec1_unmatched and rec2_unmatched:
        return "both_unmatched"
    if rec1_unmatched or rec2_unmatched:
        return "one_side_unmatched"
    return "repaired_to_different_match"


def centroid_line(gdf_a, id_a, gdf_b, id_b):
    geom_a = gdf_a.loc[int(id_a), "geometry"]
    geom_b = gdf_b.loc[int(id_b), "geometry"]
    return LineString([geom_a.centroid, geom_b.centroid])


def add_case_buildings(rows, side, ids, gdf, case_id, case_type, change_class, role, staged_index):
    for poly_id in ids:
        record = staged_index[side].get(poly_id)
        if record:
            staged_match_id = record["match_id"]
            staged_type = record["type"]
            staged_set1 = "|".join(record["set1"])
            staged_set2 = "|".join(record["set2"])
        else:
            staged_match_id = ""
            staged_type = ""
            staged_set1 = ""
            staged_set2 = ""
        src_id = gdf.loc[int(poly_id)].get("src_id", "")
        rows.append(
            {
                "case_id": case_id,
                "case_type": case_type,
                "change_cls": change_class,
                "side": side,
                "role": role,
                "poly_id": int(poly_id),
                "src_id": src_id,
                "stg_match": staged_match_id,
                "stg_type": staged_type,
                "stg_set1": staged_set1,
                "stg_set2": staged_set2,
                "geometry": gdf.loc[int(poly_id), "geometry"],
            }
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-groups", required=True)
    parser.add_argument("--staged-groups", required=True)
    parser.add_argument("--buildings1", required=True)
    parser.add_argument("--buildings2", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--target-crs", default="")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    baseline = read_groups(args.baseline_groups)
    staged = read_groups(args.staged_groups)
    staged_sigs = {group_signature(row) for row in staged if row["type"] != "unmatched"}
    staged_index = build_object_index(staged)

    gdf1 = gpd.read_file(args.buildings1)
    gdf2 = gpd.read_file(args.buildings2)
    if args.target_crs:
        gdf1 = gdf1.to_crs(args.target_crs)
        gdf2 = gdf2.to_crs(args.target_crs)

    case_rows = []
    building_rows = []
    baseline_line_rows = []
    staged_line_rows = []
    summary_rows = []
    case_id = 0

    for row in baseline:
        if row["type"] not in {"1toN", "1to1"}:
            continue
        if group_signature(row) in staged_sigs:
            continue

        set1 = tuple(sorted(split_ids(row.get("set1_poly_ids", ""))))
        set2 = tuple(sorted(split_ids(row.get("set2_poly_ids", ""))))
        if row["type"] == "1toN":
            change_class = classify_changed_1ton(row, staged_index)
            if len(set1) == 1:
                add_case_buildings(building_rows, 1, set1, gdf1, case_id, "baseline_1toN_changed", change_class, "single", staged_index)
                add_case_buildings(building_rows, 2, set2, gdf2, case_id, "baseline_1toN_changed", change_class, "many", staged_index)
            else:
                add_case_buildings(building_rows, 1, set1, gdf1, case_id, "baseline_1toN_changed", change_class, "many", staged_index)
                add_case_buildings(building_rows, 2, set2, gdf2, case_id, "baseline_1toN_changed", change_class, "single", staged_index)
        else:
            change_class = classify_changed_1to1(row, staged_index)
            add_case_buildings(building_rows, 1, set1, gdf1, case_id, "baseline_1to1_changed", change_class, "one", staged_index)
            add_case_buildings(building_rows, 2, set2, gdf2, case_id, "baseline_1to1_changed", change_class, "one", staged_index)

        for i in set1:
            for j in set2:
                baseline_line_rows.append(
                    {
                        "case_id": case_id,
                        "line_type": "baseline",
                        "base_type": row["type"],
                        "change_cls": change_class,
                        "set1_id": int(i),
                        "set2_id": int(j),
                        "geometry": centroid_line(gdf1, i, gdf2, j),
                    }
                )

        staged_pairs = set()
        for i in set1:
            rec = staged_index[1].get(i)
            if rec and rec["type"] != "unmatched":
                for j in rec["set2"]:
                    staged_pairs.add((i, j))
        for j in set2:
            rec = staged_index[2].get(j)
            if rec and rec["type"] != "unmatched":
                for i in rec["set1"]:
                    staged_pairs.add((i, j))
        for i, j in sorted(staged_pairs):
            staged_line_rows.append(
                {
                    "case_id": case_id,
                    "line_type": "staged",
                    "base_type": row["type"],
                    "change_cls": change_class,
                    "set1_id": int(i),
                    "set2_id": int(j),
                    "geometry": centroid_line(gdf1, i, gdf2, j),
                }
            )

        case_rows.append(
            {
                "case_id": case_id,
                "baseline_type": row["type"],
                "change_class": change_class,
                "baseline_match_id": row["match_id"],
                "baseline_weight": row.get("weight", ""),
                "set1_poly_ids": "|".join(set1),
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_poly_ids": "|".join(set2),
                "set2_source_ids": row.get("set2_source_ids", ""),
                "n_set1": len(set1),
                "n_set2": len(set2),
            }
        )
        case_id += 1

    case_df = pd.DataFrame(case_rows)
    case_df.to_csv(out_dir / "changed_1toN_and_1to1_cases.csv", index=False, encoding="utf-8-sig")

    if not case_df.empty:
        summary = case_df.groupby(["baseline_type", "change_class"]).size().reset_index(name="count")
        summary.to_csv(out_dir / "changed_1toN_and_1to1_summary.csv", index=False, encoding="utf-8-sig")

    gpkg = out_dir / "changed_1toN_and_1to1_cases.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    if building_rows:
        gpd.GeoDataFrame(building_rows, geometry="geometry", crs=gdf1.crs).to_file(gpkg, layer="case_buildings", driver="GPKG")
    if baseline_line_rows:
        gpd.GeoDataFrame(baseline_line_rows, geometry="geometry", crs=gdf1.crs).to_file(gpkg, layer="baseline_lines", driver="GPKG")
    if staged_line_rows:
        gpd.GeoDataFrame(staged_line_rows, geometry="geometry", crs=gdf1.crs).to_file(gpkg, layer="staged_lines", driver="GPKG")

    print(f"Wrote {len(case_rows)} changed cases to {out_dir}")
    if not case_df.empty:
        print(case_df.groupby(["baseline_type", "change_class"]).size())


if __name__ == "__main__":
    main()
