import argparse
import csv
import math
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString, Point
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


def short_text(value, max_len=80):
    return str(value or "")[:max_len]


def get_points(gdf, ids, source_ids, side_name, id_field):
    points = []
    for pos, poly_idx in enumerate(ids):
        if poly_idx < 0 or poly_idx >= len(gdf):
            continue
        feature = gdf.iloc[poly_idx]
        geom = feature.geometry
        if geom is None or geom.is_empty:
            continue
        centroid = geom.centroid
        src_id = ""
        if pos < len(source_ids):
            src_id = source_ids[pos]
        elif id_field and id_field in gdf.columns:
            src_id = feature.get(id_field, "")
        points.append(
            {
                "side": side_name,
                "poly_idx": int(poly_idx),
                "src_id": short_text(src_id),
                "point": centroid,
                "geometry": geom,
            }
        )
    return points


def mst_edges(points, min_edge_length):
    n = len(points)
    if n < 2:
        return []

    selected = [False] * n
    min_dist = [float("inf")] * n
    parent = [-1] * n
    min_dist[0] = 0.0
    edges = []

    for _ in range(n):
        current = -1
        current_dist = float("inf")
        for idx in range(n):
            if not selected[idx] and min_dist[idx] < current_dist:
                current = idx
                current_dist = min_dist[idx]

        if current == -1:
            break

        selected[current] = True
        if parent[current] != -1 and current_dist >= min_edge_length:
            edges.append((parent[current], current, current_dist))

        cx = points[current]["point"].x
        cy = points[current]["point"].y
        for idx in range(n):
            if selected[idx]:
                continue
            dx = cx - points[idx]["point"].x
            dy = cy - points[idx]["point"].y
            dist = math.hypot(dx, dy)
            if dist < min_dist[idx]:
                min_dist[idx] = dist
                parent[idx] = current

    return edges


def edge_crosses_road(line, road_buffers):
    if line is None or line.is_empty:
        return False
    candidates = road_buffers.sindex.query(line, predicate="intersects")
    return len(candidates) > 0


def evaluate_edges(points, edges, road_buffers):
    edge_rows = []
    crossed = 0
    for edge_idx, (i, j, length) in enumerate(edges):
        p1 = points[i]
        p2 = points[j]
        line = LineString([p1["point"], p2["point"]])
        is_crossed = edge_crosses_road(line, road_buffers)
        if is_crossed:
            crossed += 1
        edge_rows.append(
            {
                "edge_idx": edge_idx,
                "from_side": p1["side"],
                "to_side": p2["side"],
                "from_poly": p1["poly_idx"],
                "to_poly": p2["poly_idx"],
                "from_id": p1["src_id"],
                "to_id": p2["src_id"],
                "edge_len": length,
                "road_cross": int(is_crossed),
                "geometry": line,
            }
        )
    return edge_rows, crossed


def count_by_type(rows, type_key, flag_key):
    totals = {}
    flagged = {}
    for row in rows:
        match_type = row[type_key]
        totals[match_type] = totals.get(match_type, 0) + 1
        if row[flag_key]:
            flagged[match_type] = flagged.get(match_type, 0) + 1
    return totals, flagged


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def build_case_layers(case_rows, all_case_points, all_case_edges, roads, road_buffer, out_dir, target_crs):
    selected_match_ids = {row["match_id"] for row in case_rows}

    building_records = []
    building_geoms = []
    for match_id, point_rows in all_case_points.items():
        if match_id not in selected_match_ids:
            continue
        case_rank = next(row["case_rank"] for row in case_rows if row["match_id"] == match_id)
        for point_row in point_rows:
            building_records.append(
                {
                    "case_rank": case_rank,
                    "match_id": int(match_id),
                    "side": point_row["side"],
                    "poly_idx": int(point_row["poly_idx"]),
                    "src_id": point_row["src_id"],
                }
            )
            building_geoms.append(point_row["geometry"])

    edge_records = []
    edge_geoms = []
    for match_id, edge_rows in all_case_edges.items():
        if match_id not in selected_match_ids:
            continue
        case_rank = next(row["case_rank"] for row in case_rows if row["match_id"] == match_id)
        for edge_row in edge_rows:
            edge_records.append(
                {
                    "case_rank": case_rank,
                    "match_id": int(match_id),
                    "from_side": edge_row["from_side"],
                    "to_side": edge_row["to_side"],
                    "from_poly": int(edge_row["from_poly"]),
                    "to_poly": int(edge_row["to_poly"]),
                    "from_id": edge_row["from_id"],
                    "to_id": edge_row["to_id"],
                    "edge_len": float(edge_row["edge_len"]),
                    "road_cross": int(edge_row["road_cross"]),
                }
            )
            edge_geoms.append(edge_row["geometry"])

    buildings = gpd.GeoDataFrame(building_records, geometry=building_geoms, crs=target_crs)
    edges = gpd.GeoDataFrame(edge_records, geometry=edge_geoms, crs=target_crs)

    if len(edges) > 0 and len(roads) > 0:
        search_area = unary_union(list(edges.geometry.buffer(road_buffer)))
        case_roads = roads[roads.geometry.intersects(search_area)].copy()
    else:
        case_roads = roads.iloc[0:0].copy()

    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = out_dir / "mst_road_crossing_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    layers = {
        "case_buildings": buildings,
        "mst_edges": edges,
        "case_roads": case_roads,
    }
    for layer_name, gdf in layers.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Diagnose road-crossing matching groups with centroid MST edges.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road line shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--road-buffer", type=float, default=5.0, help="Road buffer distance in CRS units")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS for distance checks")
    parser.add_argument("--min-edge-length", type=float, default=1.0, help="Ignore very short MST edges")
    parser.add_argument("--export-limit", type=int, default=300, help="Number of flagged cases to export as GIS layers")
    parser.add_argument("--id1", default="", help="Optional ID field for dataset 1")
    parser.add_argument("--id2", default="", help="Optional ID field for dataset 2")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()
    road_buffers = gpd.GeoDataFrame(geometry=roads.geometry.buffer(args.road_buffer), crs=args.target_crs)

    result_rows = []
    all_case_points = {}
    all_case_edges = {}

    with Path(args.groups).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("type", "") == "unmatched":
                continue

            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            source_ids1 = split_pipe(row.get("set1_source_ids", ""))
            source_ids2 = split_pipe(row.get("set2_source_ids", ""))
            points1 = get_points(buildings1, ids1, source_ids1, "MS", args.id1)
            points2 = get_points(buildings2, ids2, source_ids2, "GG", args.id2)
            points = points1 + points2

            whole_edges = mst_edges(points, args.min_edge_length)
            whole_edge_rows, whole_crossed = evaluate_edges(points, whole_edges, road_buffers)
            side1_edges = mst_edges(points1, args.min_edge_length)
            _, side1_crossed = evaluate_edges(points1, side1_edges, road_buffers)
            side2_edges = mst_edges(points2, args.min_edge_length)
            _, side2_crossed = evaluate_edges(points2, side2_edges, road_buffers)

            match_id = int(row.get("match_id", -1))
            n1 = len(points1)
            n2 = len(points2)
            result = {
                "match_id": match_id,
                "type": row.get("type", ""),
                "weight": to_float(row.get("weight")),
                "n_set1": n1,
                "n_set2": n2,
                "group_size": n1 + n2,
                "whole_edges": len(whole_edges),
                "whole_crossed_edges": whole_crossed,
                "whole_mst_cross": int(whole_crossed > 0),
                "side1_edges": len(side1_edges),
                "side1_crossed_edges": side1_crossed,
                "side1_internal_cross": int(side1_crossed > 0),
                "side2_edges": len(side2_edges),
                "side2_crossed_edges": side2_crossed,
                "side2_internal_cross": int(side2_crossed > 0),
                "any_internal_cross": int(side1_crossed > 0 or side2_crossed > 0),
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_source_ids": row.get("set2_source_ids", ""),
                "set1_poly_ids": row.get("set1_poly_ids", ""),
                "set2_poly_ids": row.get("set2_poly_ids", ""),
            }
            result_rows.append(result)

            if whole_crossed > 0 or side1_crossed > 0 or side2_crossed > 0:
                all_case_points[match_id] = points
                all_case_edges[match_id] = whole_edge_rows

    whole_flagged = [row for row in result_rows if row["whole_mst_cross"]]
    internal_flagged = [row for row in result_rows if row["any_internal_cross"]]
    whole_flagged.sort(
        key=lambda row: (
            row["whole_crossed_edges"],
            row["side1_crossed_edges"] + row["side2_crossed_edges"],
            row["group_size"],
            row["weight"],
        ),
        reverse=True,
    )
    for case_rank, row in enumerate(whole_flagged, start=1):
        row["case_rank"] = case_rank
    for row in result_rows:
        row.setdefault("case_rank", "")

    fields = [
        "case_rank",
        "match_id",
        "type",
        "weight",
        "n_set1",
        "n_set2",
        "group_size",
        "whole_edges",
        "whole_crossed_edges",
        "whole_mst_cross",
        "side1_edges",
        "side1_crossed_edges",
        "side1_internal_cross",
        "side2_edges",
        "side2_crossed_edges",
        "side2_internal_cross",
        "any_internal_cross",
        "set1_source_ids",
        "set2_source_ids",
        "set1_poly_ids",
        "set2_poly_ids",
    ]
    write_csv(out_dir / "mst_road_crossing_all.csv", fields, result_rows)
    write_csv(out_dir / "mst_road_crossing_cases.csv", fields, whole_flagged)
    write_csv(out_dir / "mst_road_crossing_internal_cases.csv", fields, internal_flagged)

    summary = [
        {"metric": "road_file", "value": args.roads},
        {"metric": "road_buffer", "value": args.road_buffer},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "min_edge_length", "value": args.min_edge_length},
        {"metric": "matched_groups_evaluated", "value": len(result_rows)},
        {"metric": "whole_mst_crossed_groups", "value": len(whole_flagged)},
        {"metric": "whole_mst_crossed_rate", "value": len(whole_flagged) / len(result_rows) if result_rows else 0},
        {"metric": "internal_crossed_groups", "value": len(internal_flagged)},
        {"metric": "internal_crossed_rate", "value": len(internal_flagged) / len(result_rows) if result_rows else 0},
    ]

    for flag_key in ["whole_mst_cross", "any_internal_cross"]:
        totals, flagged = count_by_type(result_rows, "type", flag_key)
        for match_type in sorted(totals):
            total = totals[match_type]
            count = flagged.get(match_type, 0)
            summary.append({"metric": f"{flag_key}_{match_type}_evaluated", "value": total})
            summary.append({"metric": f"{flag_key}_{match_type}_crossed", "value": count})
            summary.append({"metric": f"{flag_key}_{match_type}_rate", "value": count / total if total else 0})

    write_csv(out_dir / "mst_road_crossing_summary.csv", ["metric", "value"], summary)

    export_rows = whole_flagged[: args.export_limit] if args.export_limit else whole_flagged
    build_case_layers(export_rows, all_case_points, all_case_edges, roads, args.road_buffer, out_dir / "cases_gis", args.target_crs)

    print(f"Evaluated matched groups: {len(result_rows)}")
    print(f"Whole MST road-crossed groups: {len(whole_flagged)}")
    print(f"Internal side road-crossed groups: {len(internal_flagged)}")
    print(f"Exported GIS cases: {len(export_rows)}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
