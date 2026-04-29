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


def get_feature_points(gdf, ids, source_ids, side_name, id_field):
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
    if geom.geom_type == "LineString":
        yield geom
    elif geom.geom_type == "MultiLineString":
        for part in geom.geoms:
            yield part
    elif geom.geom_type == "GeometryCollection":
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


def is_point_like_intersection(intersection):
    if intersection.is_empty:
        return False
    return intersection.geom_type in {"Point", "MultiPoint"}


def point_near_endpoint(intersection, edge, endpoint_margin):
    if endpoint_margin <= 0:
        return False
    for endpoint in [edge.coords[0], edge.coords[-1]]:
        if intersection.distance(Point(endpoint)) <= endpoint_margin:
            return True
    return False


def road_inside_single_polygon(road, polygon, inset, min_inside_length):
    check_geom = polygon.buffer(-inset) if inset > 0 else polygon
    if check_geom is None or check_geom.is_empty:
        return False, 0.0
    inside = road.intersection(check_geom)
    inside_length = inside.length if not inside.is_empty else 0.0
    return inside_length >= min_inside_length, inside_length


def edge_crosses_selected_roads(edge, road_geoms, min_angle, endpoint_margin):
    for road in road_geoms:
        if road is None or road.is_empty or not edge.intersects(road):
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
            if acute_angle_degrees(edge, segment) >= min_angle:
                return True
    return False


def evaluate_many_mst(points, selected_roads, min_edge_length, min_angle, endpoint_margin):
    edges = mst_edges(points, min_edge_length)
    edge_rows = []
    crossed = 0
    for edge_idx, (i, j, length) in enumerate(edges):
        p1 = points[i]
        p2 = points[j]
        line = LineString([p1["point"], p2["point"]])
        is_crossed = edge_crosses_selected_roads(line, selected_roads, min_angle, endpoint_margin)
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


def write_case_layers(case_rows, buildings_by_match, edges_by_match, roads_by_match, out_dir, target_crs):
    selected = {row["match_id"]: row["case_rank"] for row in case_rows}

    building_records = []
    building_geoms = []
    edge_records = []
    edge_geoms = []
    road_records = []
    road_geoms = []

    for match_id, points in buildings_by_match.items():
        if match_id not in selected:
            continue
        for point in points:
            building_records.append(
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
            edge_records.append(
                {
                    "case_rank": selected[match_id],
                    "match_id": int(match_id),
                    "from_side": edge["from_side"],
                    "to_side": edge["to_side"],
                    "from_poly": int(edge["from_poly"]),
                    "to_poly": int(edge["to_poly"]),
                    "edge_len": float(edge["edge_len"]),
                    "road_cross": int(edge["road_cross"]),
                }
            )
            edge_geoms.append(edge["geometry"])

    for match_id, roads in roads_by_match.items():
        if match_id not in selected:
            continue
        for road_idx, road_geom, inside_len in roads:
            road_records.append(
                {
                    "case_rank": selected[match_id],
                    "match_id": int(match_id),
                    "road_idx": int(road_idx),
                    "inside_len": float(inside_len),
                }
            )
            road_geoms.append(road_geom)

    buildings = gpd.GeoDataFrame(building_records, geometry=building_geoms, crs=target_crs)
    edges = gpd.GeoDataFrame(edge_records, geometry=edge_geoms, crs=target_crs)
    roads = gpd.GeoDataFrame(road_records, geometry=road_geoms, crs=target_crs)

    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = out_dir / "one_side_road_split_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    for layer_name, gdf in {
        "case_buildings": buildings,
        "many_side_mst": edges,
        "roads_through_one": roads,
    }.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(
        description="Diagnose 1:N groups where roads pass through the one-side polygon and split the N-side MST."
    )
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road centerline shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS")
    parser.add_argument("--one-side-inset", type=float, default=2.0, help="Negative buffer on one-side polygon to avoid edge grazes")
    parser.add_argument("--min-inside-length", type=float, default=3.0, help="Minimum road length inside eroded one-side polygon")
    parser.add_argument("--min-edge-length", type=float, default=1.0, help="Ignore very short N-side MST edges")
    parser.add_argument("--min-angle", type=float, default=25.0, help="Minimum crossing angle between N-side MST edge and road")
    parser.add_argument("--endpoint-margin", type=float, default=0.5, help="Ignore intersections too close to MST edge endpoints")
    parser.add_argument("--export-limit", type=int, default=300, help="Number of cases to export as GIS layers")
    parser.add_argument("--id1", default="", help="Optional ID field for dataset 1")
    parser.add_argument("--id2", default="", help="Optional ID field for dataset 2")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()

    rows = []
    buildings_by_match = {}
    edges_by_match = {}
    roads_by_match = {}

    with Path(args.groups).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("type", "") == "unmatched":
                continue

            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            if not ((len(ids1) == 1 and len(ids2) > 1) or (len(ids2) == 1 and len(ids1) > 1)):
                continue

            points1 = get_feature_points(
                buildings1, ids1, split_pipe(row.get("set1_source_ids", "")), "MS", args.id1
            )
            points2 = get_feature_points(
                buildings2, ids2, split_pipe(row.get("set2_source_ids", "")), "GG", args.id2
            )
            if len(points1) == 1 and len(points2) > 1:
                one_side = "MS"
                many_side = "GG"
                one_feature = points1[0]
                many_points = points2
            elif len(points2) == 1 and len(points1) > 1:
                one_side = "GG"
                many_side = "MS"
                one_feature = points2[0]
                many_points = points1
            else:
                continue

            one_geom = one_feature["geometry"]
            candidate_indices = roads.sindex.query(one_geom, predicate="intersects")
            selected_roads = []
            selected_road_records = []
            total_inside_length = 0.0
            for road_idx in candidate_indices:
                road_geom = roads.geometry.iloc[road_idx]
                passes, inside_len = road_inside_single_polygon(
                    road_geom, one_geom, args.one_side_inset, args.min_inside_length
                )
                if not passes:
                    continue
                selected_roads.append(road_geom)
                selected_road_records.append((road_idx, road_geom, inside_len))
                total_inside_length += inside_len

            edge_rows, crossed_edges = evaluate_many_mst(
                many_points, selected_roads, args.min_edge_length, args.min_angle, args.endpoint_margin
            )

            match_id = int(row.get("match_id", -1))
            road_through_one = int(len(selected_roads) > 0)
            n_side_split = int(crossed_edges > 0)
            flagged = int(road_through_one and n_side_split)
            result = {
                "case_rank": "",
                "match_id": match_id,
                "type": row.get("type", ""),
                "weight": to_float(row.get("weight")),
                "one_side": one_side,
                "many_side": many_side,
                "n_set1": len(points1),
                "n_set2": len(points2),
                "group_size": len(points1) + len(points2),
                "roads_through_one": len(selected_roads),
                "road_inside_length": total_inside_length,
                "many_mst_edges": len(edge_rows),
                "many_mst_crossed_edges": crossed_edges,
                "road_through_one": road_through_one,
                "n_side_split": n_side_split,
                "flagged": flagged,
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_source_ids": row.get("set2_source_ids", ""),
                "set1_poly_ids": row.get("set1_poly_ids", ""),
                "set2_poly_ids": row.get("set2_poly_ids", ""),
            }
            rows.append(result)

            if flagged:
                buildings_by_match[match_id] = [one_feature] + many_points
                edges_by_match[match_id] = edge_rows
                roads_by_match[match_id] = selected_road_records

    flagged_rows = [row for row in rows if row["flagged"]]
    flagged_rows.sort(
        key=lambda row: (
            row["many_mst_crossed_edges"],
            row["roads_through_one"],
            row["group_size"],
            row["weight"],
        ),
        reverse=True,
    )
    for case_rank, row in enumerate(flagged_rows, start=1):
        row["case_rank"] = case_rank

    fields = [
        "case_rank",
        "match_id",
        "type",
        "weight",
        "one_side",
        "many_side",
        "n_set1",
        "n_set2",
        "group_size",
        "roads_through_one",
        "road_inside_length",
        "many_mst_edges",
        "many_mst_crossed_edges",
        "road_through_one",
        "n_side_split",
        "flagged",
        "set1_source_ids",
        "set2_source_ids",
        "set1_poly_ids",
        "set2_poly_ids",
    ]
    write_csv(out_dir / "one_side_road_split_all.csv", fields, rows)
    write_csv(out_dir / "one_side_road_split_cases.csv", fields, flagged_rows)

    total = len(rows)
    road_through = sum(row["road_through_one"] for row in rows)
    n_split = sum(row["n_side_split"] for row in rows)
    summary = [
        {"metric": "road_file", "value": args.roads},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "one_side_inset", "value": args.one_side_inset},
        {"metric": "min_inside_length", "value": args.min_inside_length},
        {"metric": "min_edge_length", "value": args.min_edge_length},
        {"metric": "min_angle", "value": args.min_angle},
        {"metric": "one_to_many_groups_evaluated", "value": total},
        {"metric": "groups_with_road_through_one", "value": road_through},
        {"metric": "groups_with_road_through_one_rate", "value": road_through / total if total else 0},
        {"metric": "groups_with_n_side_split", "value": n_split},
        {"metric": "groups_with_n_side_split_rate", "value": n_split / total if total else 0},
        {"metric": "flagged_groups", "value": len(flagged_rows)},
        {"metric": "flagged_rate", "value": len(flagged_rows) / total if total else 0},
    ]
    write_csv(out_dir / "one_side_road_split_summary.csv", ["metric", "value"], summary)

    export_rows = flagged_rows[: args.export_limit] if args.export_limit else flagged_rows
    write_case_layers(export_rows, buildings_by_match, edges_by_match, roads_by_match, out_dir / "cases_gis", args.target_crs)

    print(f"Evaluated 1:N/N:1 groups: {total}")
    print(f"Groups with road through one-side polygon: {road_through}")
    print(f"Groups with N-side MST split by those roads: {len(flagged_rows)}")
    print(f"Exported GIS cases: {len(export_rows)}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
