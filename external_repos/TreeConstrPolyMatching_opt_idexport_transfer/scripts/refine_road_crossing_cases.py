import argparse
import csv
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString
from shapely.ops import nearest_points, unary_union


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
            geom = gdf.geometry.iloc[idx]
            if geom is not None and not geom.is_empty:
                geometries.append(geom)
    return geometries


def make_connector(geom1, geom2, min_gap):
    if geom1 is None or geom2 is None or geom1.is_empty or geom2.is_empty:
        return None
    p1, p2 = nearest_points(geom1, geom2)
    line = LineString([p1, p2])
    if line.length < min_gap:
        return None
    return line


def intersects_any_road(line, road_buffers):
    if line is None or line.is_empty:
        return False
    candidate_indices = road_buffers.sindex.query(line, predicate="intersects")
    return len(candidate_indices) > 0


def pair_connector_stats(geoms1, geoms2, road_buffers, min_gap, max_pairs):
    pair_count = len(geoms1) * len(geoms2)
    if pair_count == 0:
        return 0, 0, 0.0

    tested = 0
    crossed = 0
    # For unusually large groups, test the closest pairs from each side instead
    # of exploding into a very large Cartesian product.
    if pair_count > max_pairs:
        pairs = []
        for geom1 in geoms1:
            nearest = min(geoms2, key=lambda geom2: geom1.distance(geom2))
            pairs.append((geom1, nearest))
        for geom2 in geoms2:
            nearest = min(geoms1, key=lambda geom1: geom2.distance(geom1))
            pairs.append((nearest, geom2))
    else:
        pairs = [(geom1, geom2) for geom1 in geoms1 for geom2 in geoms2]

    for geom1, geom2 in pairs:
        connector = make_connector(geom1, geom2, min_gap)
        if connector is None:
            continue
        tested += 1
        if intersects_any_road(connector, road_buffers):
            crossed += 1

    rate = crossed / tested if tested else 0.0
    return tested, crossed, rate


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="Refine road-crossing cases with stricter geometry checks.")
    parser.add_argument("--cases", required=True, help="road_crossing_groups_top.csv from the first-pass diagnosis")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road line shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--road-buffer", type=float, default=5.0, help="Road buffer distance in CRS units")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS for distance checks")
    parser.add_argument("--min-gap", type=float, default=1.0, help="Ignore connector lines shorter than this distance")
    parser.add_argument("--max-pairs", type=int, default=5000, help="Maximum all-pair connector checks per group")
    parser.add_argument("--pair-min-cross", type=int, default=1, help="Minimum crossing pair connectors for strict flag")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()
    road_buffers = gpd.GeoDataFrame(geometry=roads.geometry.buffer(args.road_buffer), crs=args.target_crs)

    rows = []
    with Path(args.cases).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        input_fieldnames = reader.fieldnames or []
        for row in reader:
            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            geoms1 = get_geometries(buildings1, ids1)
            geoms2 = get_geometries(buildings2, ids2)

            centroid_cross = False
            centroid1 = weighted_centroid(geoms1)
            centroid2 = weighted_centroid(geoms2)
            if centroid1 is not None and centroid2 is not None and centroid1 != centroid2:
                centroid_line = LineString([centroid1, centroid2])
                centroid_cross = intersects_any_road(centroid_line, road_buffers)

            union_cross = False
            union_gap = 0.0
            if geoms1 and geoms2:
                union1 = unary_union(geoms1)
                union2 = unary_union(geoms2)
                union_connector = make_connector(union1, union2, args.min_gap)
                if union_connector is not None:
                    union_gap = union_connector.length
                    union_cross = intersects_any_road(union_connector, road_buffers)

            pair_tested, pair_crossed, pair_rate = pair_connector_stats(
                geoms1, geoms2, road_buffers, args.min_gap, args.max_pairs
            )
            strict_cross = union_cross or pair_crossed >= args.pair_min_cross

            enriched = dict(row)
            enriched.update(
                {
                    "strict_cross": int(strict_cross),
                    "centroid_cross": int(centroid_cross),
                    "union_gap_cross": int(union_cross),
                    "union_gap_len": f"{union_gap:.6f}",
                    "pair_tested": pair_tested,
                    "pair_crossed": pair_crossed,
                    "pair_cross_rate": f"{pair_rate:.6f}",
                }
            )
            rows.append(enriched)

    strict_rows = [row for row in rows if int(row["strict_cross"]) == 1]
    strict_rows.sort(
        key=lambda row: (
            int(row.get("pair_crossed", 0)),
            int(row.get("group_size", 0) or 0),
            to_float(row.get("weight")),
        ),
        reverse=True,
    )

    extra_fields = [
        "strict_cross",
        "centroid_cross",
        "union_gap_cross",
        "union_gap_len",
        "pair_tested",
        "pair_crossed",
        "pair_cross_rate",
    ]
    fieldnames = input_fieldnames + [field for field in extra_fields if field not in input_fieldnames]
    write_csv(out_dir / "road_crossing_refined_all.csv", fieldnames, rows)
    write_csv(out_dir / "road_crossing_strict_cases.csv", fieldnames, strict_rows)

    summary = [
        {"metric": "input_cases", "value": len(rows)},
        {"metric": "strict_cases", "value": len(strict_rows)},
        {"metric": "strict_rate", "value": len(strict_rows) / len(rows) if rows else 0},
        {"metric": "road_file", "value": args.roads},
        {"metric": "road_buffer", "value": args.road_buffer},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "min_gap", "value": args.min_gap},
        {"metric": "pair_min_cross", "value": args.pair_min_cross},
    ]
    write_csv(out_dir / "road_crossing_strict_summary.csv", ["metric", "value"], summary)

    print(f"Input cases: {len(rows)}")
    print(f"Strict road-crossing cases: {len(strict_rows)}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
