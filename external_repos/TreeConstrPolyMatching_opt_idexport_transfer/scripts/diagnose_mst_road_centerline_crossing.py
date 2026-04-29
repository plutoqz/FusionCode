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
                "point": geom.centroid,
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
            dist = math.hypot(cx - points[idx]["point"].x, cy - points[idx]["point"].y)
            if dist < min_dist[idx]:
                min_dist[idx] = dist
                parent[idx] = current

    return edges


def iter_line_parts(geom):
    if geom is None or geom.is_empty:
        return
    geom_type = geom.geom_type
    if geom_type == "LineString":
        yield geom
    elif geom_type == "MultiLineString":
        for part in geom.geoms:
            yield part
    elif geom_type == "GeometryCollection":
        for part in geom.geoms:
            yield from iter_line_parts(part)


def iter_segments(geom):
    for line in iter_line_parts(geom):
        coords = list(line.coords)
        for start, end in zip(coords[:-1], coords[1:]):
            segment = LineString([start, end])
            if segment.length > 0:
                yield segment


def acute_angle_degrees(line1, line2):
    x1, y1 = line1.coords[0]
    x2, y2 = line1.coords[-1]
    x3, y3 = line2.coords[0]
    x4, y4 = line2.coords[-1]
    v1x = x2 - x1
    v1y = y2 - y1
    v2x = x4 - x3
    v2y = y4 - y3
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 == 0 or n2 == 0:
        return 0.0
    cos_value = abs((v1x * v2x + v1y * v2y) / (n1 * n2))
    cos_value = min(1.0, max(0.0, cos_value))
    return math.degrees(math.acos(cos_value))


def point_near_endpoint(intersection, edge, endpoint_margin):
    if endpoint_margin <= 0:
        return False
    endpoints = [edge.coords[0], edge.coords[-1]]
    for endpoint in endpoints:
        if intersection.distance(Point(endpoint)) <= endpoint_margin:
            return True
    return False


def is_point_like_intersection(intersection):
    if intersection.is_empty:
        return False
    return intersection.geom_type in {"Point", "MultiPoint"}


def edge_crosses_road_centerline(edge, roads, min_angle, endpoint_margin):
    candidate_indices = roads.sindex.query(edge, predicate="intersects")
    for road_idx in candidate_indices:
        road = roads.geometry.iloc[road_idx]
        if road is None or road.is_empty:
            continue
        if not edge.intersects(road):
            continue
        intersection = edge.intersection(road)
        if not is_point_like_intersection(intersection):
            continue
        if point_near_endpoint(intersection, edge, endpoint_margin):
            continue
        for segment in iter_segments(road):
            if not edge.intersects(segment):
                continue
            segment_intersection = edge.intersection(segment)
            if not is_point_like_intersection(segment_intersection):
                continue
            angle = acute_angle_degrees(edge, segment)
            if angle >= min_angle:
                return True
    return False


def evaluate_edges(points, edges, roads, min_angle, endpoint_margin):
    edge_rows = []
    crossed = 0
    for edge_idx, (i, j, length) in enumerate(edges):
        p1 = points[i]
        p2 = points[j]
        line = LineString([p1["point"], p2["point"]])
        is_crossed = edge_crosses_road_centerline(line, roads, min_angle, endpoint_margin)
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


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_case_layers(case_rows, points_by_match, edges_by_match, roads, road_buffer, out_dir, target_crs):
    selected = {row["match_id"]: row["case_rank"] for row in case_rows}

    building_rows = []
    building_geoms = []
    edge_rows = []
    edge_geoms = []

    for match_id, points in points_by_match.items():
        if match_id not in selected:
            continue
        for point in points:
            building_rows.append(
                {
                    "case_rank": selected[match_id],
                    "match_id": int(match_id),
                    "side": point["side"],
                    "poly_idx": int(point["poly_idx"]),
                    "src_id": point["src_id"],
                }
            )
            building_geoms.append(point["geometry"])

    for match_id, edges in edges_by_match.items():
        if match_id not in selected:
            continue
        for edge in edges:
            edge_rows.append(
                {
                    "case_rank": selected[match_id],
                    "match_id": int(match_id),
                    "from_side": edge["from_side"],
                    "to_side": edge["to_side"],
                    "from_poly": int(edge["from_poly"]),
                    "to_poly": int(edge["to_poly"]),
                    "from_id": edge["from_id"],
                    "to_id": edge["to_id"],
                    "edge_len": float(edge["edge_len"]),
                    "road_cross": int(edge["road_cross"]),
                }
            )
            edge_geoms.append(edge["geometry"])

    buildings = gpd.GeoDataFrame(building_rows, geometry=building_geoms, crs=target_crs)
    edges = gpd.GeoDataFrame(edge_rows, geometry=edge_geoms, crs=target_crs)
    if len(edges) > 0 and len(roads) > 0:
        search_area = unary_union(list(edges.geometry.buffer(road_buffer)))
        case_roads = roads[roads.geometry.intersects(search_area)].copy()
    else:
        case_roads = roads.iloc[0:0].copy()

    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = out_dir / "mst_centerline_crossing_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    for layer_name, gdf in {
        "case_buildings": buildings,
        "mst_edges": edges,
        "case_roads": case_roads,
    }.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Diagnose MST edges that truly cross road centerlines.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road centerline shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS")
    parser.add_argument("--min-edge-length", type=float, default=1.0, help="Ignore very short MST edges")
    parser.add_argument("--min-angle", type=float, default=25.0, help="Minimum acute angle between MST edge and road")
    parser.add_argument("--endpoint-margin", type=float, default=0.5, help="Ignore intersections too close to MST endpoints")
    parser.add_argument("--road-buffer", type=float, default=5.0, help="Only used to collect nearby roads for export")
    parser.add_argument("--export-limit", type=int, default=300, help="Number of flagged cases to export as GIS layers")
    parser.add_argument("--id1", default="", help="Optional ID field for dataset 1")
    parser.add_argument("--id2", default="", help="Optional ID field for dataset 2")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()

    rows = []
    points_by_match = {}
    edges_by_match = {}

    with Path(args.groups).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("type", "") == "unmatched":
                continue

            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            points1 = get_points(buildings1, ids1, split_pipe(row.get("set1_source_ids", "")), "MS", args.id1)
            points2 = get_points(buildings2, ids2, split_pipe(row.get("set2_source_ids", "")), "GG", args.id2)
            points = points1 + points2

            whole_edges = mst_edges(points, args.min_edge_length)
            whole_edge_rows, whole_crossed = evaluate_edges(
                points, whole_edges, roads, args.min_angle, args.endpoint_margin
            )
            side1_edges = mst_edges(points1, args.min_edge_length)
            _, side1_crossed = evaluate_edges(points1, side1_edges, roads, args.min_angle, args.endpoint_margin)
            side2_edges = mst_edges(points2, args.min_edge_length)
            _, side2_crossed = evaluate_edges(points2, side2_edges, roads, args.min_angle, args.endpoint_margin)

            match_id = int(row.get("match_id", -1))
            result = {
                "case_rank": "",
                "match_id": match_id,
                "type": row.get("type", ""),
                "weight": to_float(row.get("weight")),
                "n_set1": len(points1),
                "n_set2": len(points2),
                "group_size": len(points1) + len(points2),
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
            rows.append(result)

            if whole_crossed > 0 or side1_crossed > 0 or side2_crossed > 0:
                points_by_match[match_id] = points
                edges_by_match[match_id] = whole_edge_rows

    flagged = [row for row in rows if row["whole_mst_cross"]]
    internal_flagged = [row for row in rows if row["any_internal_cross"]]
    flagged.sort(
        key=lambda row: (
            row["whole_crossed_edges"],
            row["side1_crossed_edges"] + row["side2_crossed_edges"],
            row["group_size"],
            row["weight"],
        ),
        reverse=True,
    )
    for case_rank, row in enumerate(flagged, start=1):
        row["case_rank"] = case_rank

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
    write_csv(out_dir / "mst_centerline_crossing_all.csv", fields, rows)
    write_csv(out_dir / "mst_centerline_crossing_cases.csv", fields, flagged)
    write_csv(out_dir / "mst_centerline_crossing_internal_cases.csv", fields, internal_flagged)

    type_totals = {}
    type_flagged = {}
    for row in rows:
        match_type = row["type"]
        type_totals[match_type] = type_totals.get(match_type, 0) + 1
        if row["whole_mst_cross"]:
            type_flagged[match_type] = type_flagged.get(match_type, 0) + 1

    summary = [
        {"metric": "road_file", "value": args.roads},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "min_edge_length", "value": args.min_edge_length},
        {"metric": "min_angle", "value": args.min_angle},
        {"metric": "endpoint_margin", "value": args.endpoint_margin},
        {"metric": "matched_groups_evaluated", "value": len(rows)},
        {"metric": "whole_centerline_crossed_groups", "value": len(flagged)},
        {"metric": "whole_centerline_crossed_rate", "value": len(flagged) / len(rows) if rows else 0},
        {"metric": "internal_centerline_crossed_groups", "value": len(internal_flagged)},
        {"metric": "internal_centerline_crossed_rate", "value": len(internal_flagged) / len(rows) if rows else 0},
    ]
    for match_type in sorted(type_totals):
        total = type_totals[match_type]
        count = type_flagged.get(match_type, 0)
        summary.append({"metric": f"{match_type}_evaluated", "value": total})
        summary.append({"metric": f"{match_type}_centerline_crossed", "value": count})
        summary.append({"metric": f"{match_type}_centerline_crossed_rate", "value": count / total if total else 0})
    write_csv(out_dir / "mst_centerline_crossing_summary.csv", ["metric", "value"], summary)

    export_rows = flagged[: args.export_limit] if args.export_limit else flagged
    write_case_layers(export_rows, points_by_match, edges_by_match, roads, args.road_buffer, out_dir / "cases_gis", args.target_crs)

    print(f"Evaluated matched groups: {len(rows)}")
    print(f"Whole MST centerline-crossed groups: {len(flagged)}")
    print(f"Internal centerline-crossed groups: {len(internal_flagged)}")
    print(f"Exported GIS cases: {len(export_rows)}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
