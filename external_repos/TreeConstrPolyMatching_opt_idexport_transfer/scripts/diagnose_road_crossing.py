import argparse
import csv
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString


def split_pipe(value):
    value = (value or "").strip()
    if not value:
        return []
    return [int(item) for item in value.split("|") if item != ""]


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def weighted_centroid(geometries):
    weighted_x = 0.0
    weighted_y = 0.0
    total_weight = 0.0
    for geom in geometries:
        if geom is None or geom.is_empty:
            continue
        weight = geom.area
        point = geom.centroid
        if weight <= 0:
            weight = 1.0
        weighted_x += point.x * weight
        weighted_y += point.y * weight
        total_weight += weight
    if total_weight == 0:
        return None
    return weighted_x / total_weight, weighted_y / total_weight


def get_geometries(gdf, ids):
    geometries = []
    for idx in ids:
        if 0 <= idx < len(gdf):
            geometries.append(gdf.geometry.iloc[idx])
    return geometries


def write_rows(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="Diagnose road-crossing risks in group-level matching results.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile used for matching")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile used for matching")
    parser.add_argument("--roads", required=True, help="Road line shapefile")
    parser.add_argument("--out-dir", required=True, help="Output diagnostics directory")
    parser.add_argument("--road-buffer", type=float, default=5.0, help="Road buffer distance in CRS units")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS for distance/buffer checks")
    parser.add_argument("--top-n", type=int, default=500, help="Rows to keep in ranked report")
    parser.add_argument("--limit", type=int, default=0, help="Optional maximum number of matched groups to evaluate")
    args = parser.parse_args()

    groups_path = Path(args.groups)
    out_dir = Path(args.out_dir)

    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[~roads.geometry.is_empty & roads.geometry.notnull()].copy()
    roads["geometry"] = roads.geometry.buffer(args.road_buffer)

    evaluated = 0
    skipped = 0
    type_totals = {}
    link_rows = []
    link_geometries = []

    with groups_path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            match_type = row.get("type", "")
            if match_type == "unmatched":
                continue

            ids1 = split_pipe(row.get("set1_poly_ids"))
            ids2 = split_pipe(row.get("set2_poly_ids"))
            if not ids1 or not ids2:
                skipped += 1
                continue

            type_totals[match_type] = type_totals.get(match_type, 0) + 1

            centroid1 = weighted_centroid(get_geometries(buildings1, ids1))
            centroid2 = weighted_centroid(get_geometries(buildings2, ids2))
            if centroid1 is None or centroid2 is None or centroid1 == centroid2:
                skipped += 1
                continue

            link = LineString([centroid1, centroid2])
            link_rows.append({
                "match_id": row.get("match_id", ""),
                "type": match_type,
                "weight": row.get("weight", ""),
                "n_set1": len(ids1),
                "n_set2": len(ids2),
                "group_size": len(ids1) + len(ids2),
                "road_buffer": args.road_buffer,
                "link_length": link.length,
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_source_ids": row.get("set2_source_ids", ""),
                "set1_poly_ids": row.get("set1_poly_ids", ""),
                "set2_poly_ids": row.get("set2_poly_ids", ""),
            })
            link_geometries.append(link)
            evaluated += 1
            if args.limit and evaluated >= args.limit:
                break

    links = gpd.GeoDataFrame(link_rows, geometry=link_geometries, crs=args.target_crs)
    if len(links) > 0 and len(roads) > 0:
        joined = gpd.sjoin(
            links.reset_index().rename(columns={"index": "link_index"}),
            roads[["geometry"]],
            how="inner",
            predicate="intersects",
        )
        blocked_indices = set(joined["link_index"].unique().tolist())
    else:
        blocked_indices = set()

    rows_out = []
    type_crossed = {}
    for idx, row in enumerate(link_rows):
        if idx not in blocked_indices:
            continue
        rows_out.append(row)
        match_type = row["type"]
        type_crossed[match_type] = type_crossed.get(match_type, 0) + 1

    road_crossed = len(rows_out)
    rows_out.sort(key=lambda item: (int(item["group_size"]), to_float(item["weight"])), reverse=True)

    summary = [
        {"metric": "road_file", "value": str(args.roads)},
        {"metric": "road_buffer", "value": args.road_buffer},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "matched_groups_evaluated", "value": evaluated},
        {"metric": "matched_groups_skipped", "value": skipped},
        {"metric": "road_crossed_groups", "value": road_crossed},
        {"metric": "road_crossed_rate", "value": road_crossed / evaluated if evaluated else 0},
    ]
    for match_type in sorted(type_totals):
        total = type_totals[match_type]
        crossed = type_crossed.get(match_type, 0)
        summary.append({"metric": f"{match_type}_evaluated", "value": total})
        summary.append({"metric": f"{match_type}_road_crossed", "value": crossed})
        summary.append({"metric": f"{match_type}_road_crossed_rate", "value": crossed / total if total else 0})

    write_rows(out_dir / "road_crossing_summary.csv", ["metric", "value"], summary)
    fields = [
        "match_id",
        "type",
        "weight",
        "n_set1",
        "n_set2",
        "group_size",
        "road_buffer",
        "link_length",
        "set1_source_ids",
        "set2_source_ids",
        "set1_poly_ids",
        "set2_poly_ids",
    ]
    write_rows(out_dir / "road_crossing_groups_top.csv", fields, rows_out[: args.top_n])

    print(f"Wrote road-crossing diagnostics to {out_dir}")
    print(f"Evaluated matched groups: {evaluated}; road-crossed groups: {road_crossed}")


if __name__ == "__main__":
    main()
