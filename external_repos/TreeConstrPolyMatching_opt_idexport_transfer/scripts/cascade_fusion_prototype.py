import argparse
import csv
from pathlib import Path

import geopandas as gpd
import pandas as pd


SOURCE_PRIORITY = {"OSM": 3, "GG": 2, "GOOGLE": 2, "GGMS": 2, "MS": 1, "MICROSOFT": 1}
NAME_FIELDS = ("name_fused", "name", "Name", "NAME", "bld_name", "building_n", "osm_name_raw")
HEIGHT_FIELDS = ("height_fused", "height_fus", "height", "Height", "HEIGHT", "building_h", "bld_h", "H_Raster")
LEVEL_FIELDS = ("levels_fused", "levels_fus", "levels", "Levels", "LEVELS", "floors", "num_floors", "building_l")
CLASS_FIELDS = ("class_fused", "class_fuse", "building", "type", "class", "use", "function", "CATEGORY", "osm_type_raw")
CONFIDENCE_FIELDS = ("confidence_mean", "confidence", "gg_confidence_raw", "ms_confidence_raw", "obm_match_confidence")


def split_pipe(value):
    if value is None or pd.isna(value):
        return []
    text = str(value).strip()
    if not text:
        return []
    return [item for item in text.split("|") if item != ""]


def split_int_pipe(value):
    ids = []
    for item in split_pipe(value):
        try:
            ids.append(int(float(item)))
        except ValueError:
            continue
    return ids


def safe_float(value, default=0.0):
    try:
        if value is None or pd.isna(value):
            return default
        return float(value)
    except ValueError:
        return default


def short_join(values, limit=240):
    text = "|".join(str(v) for v in values)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def source_priority(source_name):
    return SOURCE_PRIORITY.get(str(source_name).upper(), 0)


def source_rank_label(source_names):
    ordered = sorted(set(source_names), key=lambda name: (-source_priority(name), str(name)))
    return ">".join(ordered)


def first_existing_field(frame, aliases):
    for field in aliases:
        if field in frame.columns:
            return field
    return ""


def clean_value(value):
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    if text.lower() in {"", "nan", "none", "null"}:
        return ""
    return text


def collect_member_records(frame, ids, source_name, id_field):
    records = []
    name_field = first_existing_field(frame, NAME_FIELDS)
    height_field = first_existing_field(frame, HEIGHT_FIELDS)
    level_field = first_existing_field(frame, LEVEL_FIELDS)
    class_field = first_existing_field(frame, CLASS_FIELDS)
    confidence_field = first_existing_field(frame, CONFIDENCE_FIELDS)
    for idx in ids:
        if idx < 0 or idx >= len(frame):
            continue
        row = frame.iloc[idx]
        records.append(
            {
                "source": source_name,
                "source_priority": source_priority(source_name),
                "poly_id": int(idx),
                "source_id": clean_value(row.get(id_field, idx)) if id_field else str(idx),
                "name": clean_value(row.get(name_field)) if name_field else "",
                "height": safe_float(row.get(height_field), None) if height_field else None,
                "levels": safe_float(row.get(level_field), None) if level_field else None,
                "class": clean_value(row.get(class_field)) if class_field else "",
                "confidence": safe_float(row.get(confidence_field), None) if confidence_field else None,
            }
        )
    return records


def choose_text_by_priority(records, key):
    candidates = [r for r in records if clean_value(r.get(key))]
    if not candidates:
        return "", ""
    candidates.sort(key=lambda r: (-r["source_priority"], -len(str(r[key])), str(r[key])))
    chosen = candidates[0]
    return str(chosen[key]), chosen["source"]


def choose_numeric_max(records, key):
    values = [r for r in records if r.get(key) is not None]
    if not values:
        return None, ""
    chosen = max(values, key=lambda r: (float(r[key]), r["source_priority"]))
    return float(chosen[key]), chosen["source"]


def choose_numeric_mean(records, key):
    values = [float(r[key]) for r in records if r.get(key) is not None]
    if not values:
        return None
    return float(sum(values) / len(values))


def build_fused_attribute_record(
    buildings1,
    buildings2,
    set1_ids,
    set2_ids,
    source1_name,
    source2_name,
    source1_id_field,
    source2_id_field,
):
    records = []
    records.extend(collect_member_records(buildings1, set1_ids, source1_name, source1_id_field))
    records.extend(collect_member_records(buildings2, set2_ids, source2_name, source2_id_field))

    present_sources = [r["source"] for r in records]
    attr_source = max(set(present_sources), key=source_priority) if present_sources else ""
    name, name_source = choose_text_by_priority(records, "name")
    building_class, class_source = choose_text_by_priority(records, "class")
    height, height_source = choose_numeric_max(records, "height")
    levels, levels_source = choose_numeric_max(records, "levels")
    confidence = choose_numeric_mean(records, "confidence")

    return {
        "attribute_policy": "trust_chain_OSM_GT_GG_GT_MS",
        "attribute_from": attr_source,
        "source_priority_order": source_rank_label(present_sources),
        "name_fused": name,
        "name_from": name_source,
        "class_fused": building_class,
        "class_from": class_source,
        "height_fused": height,
        "height_from": height_source,
        "levels_fused": levels,
        "levels_from": levels_source,
        "confidence_mean": confidence,
    }


def relation_has_no_counterpart(row):
    relation_type = str(row.get("relation_type", ""))
    policy = str(row.get("geometry_policy", ""))
    return relation_type == "unmatched" or policy.startswith("unmatched_keep_")


def suppress_overlapping_unmatched(
    rows,
    geometries,
    min_overlap_area=6.0,
    min_overlap_cover=0.15,
):
    if not rows:
        return rows, geometries, [], []

    gdf = gpd.GeoDataFrame(rows, geometry=geometries)
    gdf["row_pos"] = range(len(gdf))
    gdf["source_priority"] = gdf["source_name"].map(source_priority).fillna(0).astype(int)
    gdf["suppress_flag"] = 0
    gdf["suppress_reason"] = ""
    gdf["suppress_by_fusion_id"] = ""

    protected = gdf[~gdf.apply(relation_has_no_counterpart, axis=1)].copy()
    unmatched = gdf[gdf.apply(relation_has_no_counterpart, axis=1)].copy()
    if unmatched.empty or protected.empty:
        kept = gdf.drop(columns=["row_pos", "source_priority"])
        return kept.drop(columns="geometry").to_dict("records"), list(kept.geometry), [], []

    protected = protected.sort_values(by="source_priority", ascending=False).reset_index(drop=True)
    protected_sidx = protected.sindex
    suppressed_records = []
    suppressed_geometries = []

    for low_idx, low_row in unmatched.iterrows():
        geom_i = low_row.geometry
        if geom_i is None or geom_i.is_empty:
            continue
        hits = list(protected_sidx.intersection(geom_i.bounds))
        if not hits:
            continue

        low_priority = int(low_row["source_priority"])
        low_area = float(geom_i.area)
        for hit in hits:
            high_row = protected.iloc[int(hit)]
            high_priority = int(high_row["source_priority"])
            if high_priority < low_priority:
                continue
            geom_j = high_row.geometry
            if geom_j is None or geom_j.is_empty or not geom_i.intersects(geom_j):
                continue
            inter_area = float(geom_i.intersection(geom_j).area)
            if inter_area < min_overlap_area:
                continue
            high_area = float(geom_j.area)
            cover_i = inter_area / (low_area + 1e-9)
            cover_j = inter_area / (high_area + 1e-9)
            if max(cover_i, cover_j) < min_overlap_cover:
                continue

            gdf.at[low_idx, "suppress_flag"] = 1
            gdf.at[low_idx, "suppress_reason"] = "unmatched_overlaps_kept_geometry"
            gdf.at[low_idx, "suppress_by_fusion_id"] = high_row.get("fusion_id", "")
            suppressed_records.append(gdf.loc[low_idx].drop(labels=["geometry", "row_pos", "source_priority"]).to_dict())
            suppressed_geometries.append(geom_i)
            break

    kept = gdf[gdf["suppress_flag"] == 0].drop(columns=["row_pos", "source_priority"])
    return kept.drop(columns="geometry").to_dict("records"), list(kept.geometry), suppressed_records, suppressed_geometries


def mean_area(frame, ids):
    areas = []
    for idx in ids:
        if 0 <= idx < len(frame):
            areas.append(float(frame.geometry.iloc[idx].area))
    if not areas:
        return float("inf")
    return float(sum(areas) / len(areas))


def row_value(frame, idx, field, default=""):
    if field and field in frame.columns:
        value = frame.at[idx, field]
        if value is not None and not pd.isna(value):
            return value
    return default


def choose_geometry_side(row, set1_ids, set2_ids, buildings1, buildings2, road_blocked, source1_name, source2_name, detail_preference):
    # Road conflicts are diagnostics only. They should not delete, split, or
    # force-retain both sides in the final fusion output.
    if not set1_ids:
        return "set2", "unmatched_keep_source2"
    if not set2_ids:
        return "set1", "unmatched_keep_source1"

    relation_type = str(row.get("type", ""))
    if relation_type == "1to1":
        p1, p2 = source_priority(source1_name), source_priority(source2_name)
        if p1 != p2:
            return ("set1", f"1to1_keep_trusted_{source1_name}") if p1 > p2 else ("set2", f"1to1_keep_trusted_{source2_name}")
        if detail_preference == "source1":
            return "set1", f"1to1_keep_{source1_name}"
        return "set2", f"1to1_keep_{source2_name}"

    if len(set1_ids) > len(set2_ids):
        return "set1", f"many_side_keep_{source1_name}"
    if len(set2_ids) > len(set1_ids):
        return "set2", f"many_side_keep_{source2_name}"

    mean_area1 = mean_area(buildings1, set1_ids)
    mean_area2 = mean_area(buildings2, set2_ids)
    if mean_area1 < mean_area2 * 0.90:
        return "set1", f"many_tie_keep_smaller_mean_area_{source1_name}"
    if mean_area2 < mean_area1 * 0.90:
        return "set2", f"many_tie_keep_smaller_mean_area_{source2_name}"

    if detail_preference == "source1":
        return "set1", f"tie_keep_{source1_name}"
    return "set2", f"tie_keep_{source2_name}"


def append_feature(
    rows,
    geometries,
    source_frame,
    source_idx,
    source_name,
    source_id_field,
    fusion_group_id,
    output_part_index,
    group_row,
    set1_ids,
    set2_ids,
    source1_name,
    source2_name,
    source1_id_field,
    source2_id_field,
    geometry_policy,
    geometry_from,
    attr_record,
    road_info,
):
    source_id = row_value(source_frame, source_idx, source_id_field, source_idx)
    rows.append(
        {
            "fusion_id": f"{fusion_group_id}_{output_part_index}",
            "fusion_group_id": fusion_group_id,
            "relation_type": group_row.get("type", ""),
            "match_weight": safe_float(group_row.get("weight", 0.0)),
            "geometry_from": geometry_from,
            "geometry_policy": geometry_policy,
            **attr_record,
            "support_sources": "|".join(
                [name for name, ids in [(source1_name, set1_ids), (source2_name, set2_ids)] if ids]
            ),
            "road_blocked": int(road_info is not None),
            "road_rule": "" if road_info is None else road_info.get("rule", ""),
            "road_count": 0 if road_info is None else int(safe_float(road_info.get("road_count", 0), 0)),
            "member_count_set1": len(set1_ids),
            "member_count_set2": len(set2_ids),
            "set1_poly_ids": short_join(set1_ids),
            "set1_source_ids": short_join(split_pipe(group_row.get("set1_source_ids", ""))),
            "set2_poly_ids": short_join(set2_ids),
            "set2_source_ids": short_join(split_pipe(group_row.get("set2_source_ids", ""))),
            "source_name": source_name,
            "source_poly_id": int(source_idx),
            "source_id": str(source_id),
            "source1_id_field": source1_id_field,
            "source2_id_field": source2_id_field,
            "fusion_confidence": "conflict" if road_info is not None else "auto",
            "suppress_flag": 0,
            "suppress_reason": "",
            "suppress_by_fusion_id": "",
        }
    )
    geometries.append(source_frame.geometry.iloc[source_idx])


def main():
    parser = argparse.ArgumentParser(description="Prototype cascade fusion from C++ matching groups.")
    parser.add_argument("--groups", required=True, help="C++ *_data_NtoM_groups.csv file.")
    parser.add_argument("--buildings1", required=True, help="Source 1 building shapefile.")
    parser.add_argument("--buildings2", required=True, help="Source 2 building shapefile.")
    parser.add_argument("--road-cases", default="", help="Optional C++ road postprocess CSV.")
    parser.add_argument("--out-dir", required=True, help="Output directory.")
    parser.add_argument("--source1-name", default="MS")
    parser.add_argument("--source2-name", default="GG")
    parser.add_argument("--source1-id-field", default="")
    parser.add_argument("--source2-id-field", default="")
    parser.add_argument("--suppress-unmatched-overlap", action="store_true", help="Drop unmatched retained geometries that overlap already kept matched/conflict geometries.")
    parser.add_argument("--residual-overlap-area", type=float, default=6.0, help="Min overlap area for suppressing unmatched residuals.")
    parser.add_argument("--residual-overlap-cover", type=float, default=0.15, help="Min max coverage ratio for suppressing unmatched residuals.")
    parser.add_argument(
        "--detail-preference",
        choices=["source1", "source2"],
        default="source2",
        help="Tie-breaker and 1:1 geometry source preference. For MS-GG, source2/GG is usually finer.",
    )
    parser.add_argument("--limit-groups", type=int, default=0, help="Debug only: process first N groups.")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    groups = pd.read_csv(args.groups, dtype=str).fillna("")
    if args.limit_groups > 0:
        groups = groups.head(args.limit_groups).copy()

    buildings1 = gpd.read_file(args.buildings1)
    buildings2 = gpd.read_file(args.buildings2)
    if buildings1.crs != buildings2.crs:
        buildings2 = buildings2.to_crs(buildings1.crs)

    road_by_match = {}
    if args.road_cases:
        road_path = Path(args.road_cases)
        if road_path.exists():
            roads = pd.read_csv(road_path, dtype=str).fillna("")
            for _, road_row in roads.iterrows():
                road_by_match[str(road_row.get("match_id", ""))] = road_row.to_dict()

    fused_rows = []
    fused_geometries = []
    conflict_rows = []
    conflict_geometries = []
    suppressed_rows = []
    suppressed_geometries = []
    summary_counts = {}

    for _, group_row in groups.iterrows():
        match_id = str(group_row.get("match_id", ""))
        set1_ids = split_int_pipe(group_row.get("set1_poly_ids", ""))
        set2_ids = split_int_pipe(group_row.get("set2_poly_ids", ""))
        road_info = road_by_match.get(match_id)

        side, policy = choose_geometry_side(
            group_row,
            set1_ids,
            set2_ids,
            buildings1,
            buildings2,
            road_info is not None,
            args.source1_name,
            args.source2_name,
            args.detail_preference,
        )
        summary_counts[policy] = summary_counts.get(policy, 0) + 1
        attr_record = build_fused_attribute_record(
            buildings1,
            buildings2,
            set1_ids,
            set2_ids,
            args.source1_name,
            args.source2_name,
            args.source1_id_field,
            args.source2_id_field,
        )

        selected = []
        if side in ("set1", "separate"):
            selected.extend((args.source1_name, buildings1, idx, args.source1_id_field) for idx in set1_ids)
        if side in ("set2", "separate"):
            selected.extend((args.source2_name, buildings2, idx, args.source2_id_field) for idx in set2_ids)

        for part_index, (source_name, frame, source_idx, id_field) in enumerate(selected):
            if source_idx < 0 or source_idx >= len(frame):
                continue
            append_feature(
                fused_rows,
                fused_geometries,
                frame,
                source_idx,
                source_name,
                id_field,
                match_id,
                part_index,
                group_row,
                set1_ids,
                set2_ids,
                args.source1_name,
                args.source2_name,
                args.source1_id_field,
                args.source2_id_field,
                policy,
                source_name,
                attr_record,
                road_info,
            )
            if road_info is not None:
                conflict_rows.append(fused_rows[-1].copy())
                conflict_geometries.append(fused_geometries[-1])

    raw_fused_count = len(fused_rows)
    if args.suppress_unmatched_overlap:
        fused_rows, fused_geometries, suppressed_rows, suppressed_geometries = suppress_overlapping_unmatched(
            fused_rows,
            fused_geometries,
            min_overlap_area=args.residual_overlap_area,
            min_overlap_cover=args.residual_overlap_cover,
        )

    fused = gpd.GeoDataFrame(fused_rows, geometry=fused_geometries, crs=buildings1.crs)
    conflicts = gpd.GeoDataFrame(conflict_rows, geometry=conflict_geometries, crs=buildings1.crs)
    suppressed = gpd.GeoDataFrame(suppressed_rows, geometry=suppressed_geometries, crs=buildings1.crs)

    gpkg_path = out_dir / "cascade_fusion_prototype.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()
    fused.to_file(gpkg_path, layer="final_fused_buildings", driver="GPKG")
    if len(conflicts) > 0:
        conflicts.to_file(gpkg_path, layer="road_conflict_members", driver="GPKG")
    if len(suppressed) > 0:
        suppressed.to_file(gpkg_path, layer="suppressed_unmatched_overlap", driver="GPKG")

    fused.drop(columns="geometry").to_csv(out_dir / "final_fused_buildings_attributes.csv", index=False, encoding="utf-8-sig")
    if len(conflicts) > 0:
        conflicts.drop(columns="geometry").to_csv(out_dir / "road_conflict_members_attributes.csv", index=False, encoding="utf-8-sig")
    if len(suppressed) > 0:
        suppressed.drop(columns="geometry").to_csv(out_dir / "suppressed_unmatched_overlap_attributes.csv", index=False, encoding="utf-8-sig")

    with open(out_dir / "cascade_fusion_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        writer.writerow(["groups_input", len(groups)])
        writer.writerow(["raw_fused_features_before_suppression", raw_fused_count])
        writer.writerow(["fused_features", len(fused)])
        writer.writerow(["road_conflict_features", len(conflicts)])
        writer.writerow(["road_conflict_groups", len(road_by_match)])
        writer.writerow(["suppressed_unmatched_overlap_features", len(suppressed)])
        writer.writerow(["suppress_unmatched_overlap", int(args.suppress_unmatched_overlap)])
        writer.writerow(["residual_overlap_area", args.residual_overlap_area])
        writer.writerow(["residual_overlap_cover", args.residual_overlap_cover])
        writer.writerow(["source1", args.source1_name])
        writer.writerow(["source2", args.source2_name])
        writer.writerow(["trust_chain", "OSM>GG>MS"])
        writer.writerow(["multi_match_geometry_rule", "keep_finer_side_by_member_count_then_smaller_mean_area"])
        writer.writerow(["multi_match_attribute_rule", "fuse_attributes_by_trust_chain"])
        writer.writerow(["detail_preference", args.detail_preference])
        for key, value in sorted(summary_counts.items()):
            writer.writerow([f"policy_{key}", value])

    print(f"Wrote {len(fused)} fused features.")
    print(f"Wrote {len(conflicts)} road conflict member features.")
    print(f"Suppressed {len(suppressed)} unmatched overlap features.")
    print(f"Output: {gpkg_path}")


if __name__ == "__main__":
    main()
