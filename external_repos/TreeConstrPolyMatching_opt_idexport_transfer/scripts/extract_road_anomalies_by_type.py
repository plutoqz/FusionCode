import argparse
import csv
import math
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString, Point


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


def centerline_crossing_road_indices(edge, roads, min_angle, endpoint_margin):
    crossed = []
    candidate_indices = roads.sindex.query(edge, predicate="intersects")
    for road_idx in candidate_indices:
        road = roads.geometry.iloc[road_idx]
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
                crossed.append(int(road_idx))
                break
    return crossed


def road_inside_polygon(road, polygon, inset, min_inside_length):
    check_geom = polygon.buffer(-inset) if inset > 0 else polygon
    if check_geom is None or check_geom.is_empty:
        return False, 0.0
    inside = road.intersection(check_geom)
    inside_length = inside.length if not inside.is_empty else 0.0
    return inside_length >= min_inside_length, inside_length


def evaluate_mst(points, roads, min_edge_length, min_angle, endpoint_margin, selected_road_indices=None):
    edges = mst_edges(points, min_edge_length)
    edge_rows = []
    crossed_edges = 0
    crossed_road_indices = set()
    if selected_road_indices is None:
        road_view = roads
        road_index_map = None
    else:
        selected_road_indices = sorted(set(selected_road_indices))
        road_view = roads.iloc[selected_road_indices]
        road_index_map = {local_idx: global_idx for local_idx, global_idx in enumerate(selected_road_indices)}

    for edge_idx, (i, j, length) in enumerate(edges):
        p1 = points[i]
        p2 = points[j]
        line = LineString([p1["point"], p2["point"]])
        local_crossed = centerline_crossing_road_indices(line, road_view, min_angle, endpoint_margin)
        if road_index_map is not None:
            global_crossed = [road_index_map[idx] for idx in local_crossed]
        else:
            global_crossed = local_crossed
        if global_crossed:
            crossed_edges += 1
            crossed_road_indices.update(global_crossed)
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
                "road_cross": int(bool(global_crossed)),
                "cross_roads": "|".join(str(idx) for idx in global_crossed),
                "geometry": line,
            }
        )
    return edge_rows, crossed_edges, crossed_road_indices


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def add_case_buildings(storage, case_rank, case, points):
    for point in points:
        storage["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "side": point["side"],
                "poly_idx": point["poly_idx"],
                "src_id": point["src_id"],
                "weight": case["weight"],
                "grp_size": case["group_size"],
            }
        )
        storage["geometries"].append(point["geometry"])


def add_edges(storage, case_rank, case, edge_rows, edge_role):
    for edge in edge_rows:
        storage["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "edge_role": edge_role,
                "from_side": edge["from_side"],
                "to_side": edge["to_side"],
                "from_poly": edge["from_poly"],
                "to_poly": edge["to_poly"],
                "edge_len": edge["edge_len"],
                "road_cross": edge["road_cross"],
            }
        )
        storage["geometries"].append(edge["geometry"])


def add_roads(storage, case_rank, case, roads, road_indices, road_role, inside_lengths=None):
    inside_lengths = inside_lengths or {}
    for road_idx in sorted(set(road_indices)):
        storage["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "road_idx": int(road_idx),
                "road_role": road_role,
                "inside_len": inside_lengths.get(road_idx, 0.0),
            }
        )
        storage["geometries"].append(roads.geometry.iloc[road_idx])


def write_gis_layers(out_dir, target_crs, building_layer, edge_layer, road_layer):
    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = out_dir / "road_anomaly_cases_by_type.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    layers = {
        "case_buildings": gpd.GeoDataFrame(
            building_layer["records"], geometry=building_layer["geometries"], crs=target_crs
        ),
        "case_edges": gpd.GeoDataFrame(edge_layer["records"], geometry=edge_layer["geometries"], crs=target_crs),
        "case_roads": gpd.GeoDataFrame(road_layer["records"], geometry=road_layer["geometries"], crs=target_crs),
    }

    for layer_name, gdf in layers.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Extract 1:1, 1:N/N:1, and M:N road-anomaly cases.")
    parser.add_argument("--groups", required=True, help="Path to *_data_NtoM_groups.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road centerline shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS")
    parser.add_argument("--one-side-inset", type=float, default=2.0, help="Negative buffer for the one-side polygon")
    parser.add_argument("--min-inside-length", type=float, default=3.0, help="Minimum road length inside eroded one-side polygon")
    parser.add_argument("--min-edge-length", type=float, default=1.0, help="Ignore very short MST/centroid edges")
    parser.add_argument("--min-angle", type=float, default=25.0, help="Minimum crossing angle")
    parser.add_argument("--endpoint-margin", type=float, default=0.5, help="Ignore intersections too close to edge endpoints")
    parser.add_argument("--id1", default="", help="Optional ID field for dataset 1")
    parser.add_argument("--id2", default="", help="Optional ID field for dataset 2")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()

    cases = []
    all_evaluated = {"1to1": 0, "1toN": 0, "MtoN": 0}
    building_layer = {"records": [], "geometries": []}
    edge_layer = {"records": [], "geometries": []}
    road_layer = {"records": [], "geometries": []}
    pending_layers = {}

    with Path(args.groups).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("type", "") == "unmatched":
                continue

            ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
            ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
            points1 = get_points(buildings1, ids1, split_pipe(row.get("set1_source_ids", "")), "MS", args.id1)
            points2 = get_points(buildings2, ids2, split_pipe(row.get("set2_source_ids", "")), "GG", args.id2)
            n1 = len(points1)
            n2 = len(points2)
            if n1 == 0 or n2 == 0:
                continue

            match_id = int(row.get("match_id", -1))
            base_case = {
                "case_rank": "",
                "match_id": match_id,
                "type": row.get("type", ""),
                "weight": to_float(row.get("weight")),
                "n_set1": n1,
                "n_set2": n2,
                "group_size": n1 + n2,
                "rule": "",
                "road_count": 0,
                "crossed_edges": 0,
                "one_side": "",
                "many_side": "",
                "note": "",
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_source_ids": row.get("set2_source_ids", ""),
                "set1_poly_ids": row.get("set1_poly_ids", ""),
                "set2_poly_ids": row.get("set2_poly_ids", ""),
            }

            if n1 == 1 and n2 == 1:
                all_evaluated["1to1"] += 1
                line = LineString([points1[0]["point"], points2[0]["point"]])
                road_indices = centerline_crossing_road_indices(line, roads, args.min_angle, args.endpoint_margin)
                if road_indices:
                    case = dict(base_case)
                    case.update(
                        {
                            "rule": "1to1_centerline_cross",
                            "road_count": len(set(road_indices)),
                            "crossed_edges": 1,
                            "note": "centroid link crosses road centerline",
                        }
                    )
                    edge_rows = [
                        {
                            "from_side": "MS",
                            "to_side": "GG",
                            "from_poly": points1[0]["poly_idx"],
                            "to_poly": points2[0]["poly_idx"],
                            "edge_len": line.length,
                            "road_cross": 1,
                            "geometry": line,
                        }
                    ]
                    cases.append(case)
                    pending_layers[match_id] = (case, points1 + points2, edge_rows, road_indices, {}, "crossing_1to1_link")

            elif (n1 == 1 and n2 > 1) or (n2 == 1 and n1 > 1):
                all_evaluated["1toN"] += 1
                if n1 == 1:
                    one_side = "MS"
                    many_side = "GG"
                    one_point = points1[0]
                    many_points = points2
                else:
                    one_side = "GG"
                    many_side = "MS"
                    one_point = points2[0]
                    many_points = points1

                candidate_indices = roads.sindex.query(one_point["geometry"], predicate="intersects")
                selected_roads = []
                inside_lengths = {}
                for road_idx in candidate_indices:
                    passed, inside_len = road_inside_polygon(
                        roads.geometry.iloc[road_idx],
                        one_point["geometry"],
                        args.one_side_inset,
                        args.min_inside_length,
                    )
                    if passed:
                        selected_roads.append(int(road_idx))
                        inside_lengths[int(road_idx)] = inside_len

                edge_rows, crossed_edges, crossed_road_indices = evaluate_mst(
                    many_points,
                    roads,
                    args.min_edge_length,
                    args.min_angle,
                    args.endpoint_margin,
                    selected_roads,
                )
                if selected_roads and crossed_edges > 0:
                    case = dict(base_case)
                    case.update(
                        {
                            "rule": "1toN_road_through_one_split_many",
                            "road_count": len(set(selected_roads)),
                            "crossed_edges": crossed_edges,
                            "one_side": one_side,
                            "many_side": many_side,
                            "note": "road passes through one-side polygon and splits many-side MST",
                        }
                    )
                    cases.append(case)
                    pending_layers[match_id] = (
                        case,
                        [one_point] + many_points,
                        edge_rows,
                        crossed_road_indices or selected_roads,
                        inside_lengths,
                        "through_one_and_split_many",
                    )

            else:
                all_evaluated["MtoN"] += 1
                edge_rows1, crossed1, roads1 = evaluate_mst(
                    points1, roads, args.min_edge_length, args.min_angle, args.endpoint_margin
                )
                edge_rows2, crossed2, roads2 = evaluate_mst(
                    points2, roads, args.min_edge_length, args.min_angle, args.endpoint_margin
                )
                if crossed1 > 0 or crossed2 > 0:
                    if crossed1 > 0 and crossed2 > 0:
                        rule = "MtoN_both_sides_split"
                    elif crossed1 > 0:
                        rule = "MtoN_set1_split_only"
                    else:
                        rule = "MtoN_set2_split_only"
                    case = dict(base_case)
                    case.update(
                        {
                            "rule": rule,
                            "road_count": len(roads1 | roads2),
                            "crossed_edges": crossed1 + crossed2,
                            "note": "one or both source-side MSTs are split by road centerlines",
                        }
                    )
                    cases.append(case)
                    pending_layers[match_id] = (
                        case,
                        points1 + points2,
                        edge_rows1 + edge_rows2,
                        roads1 | roads2,
                        {},
                        "split_mton_mst",
                    )

    cases.sort(
        key=lambda item: (
            {"1toN_road_through_one_split_many": 3, "MtoN_both_sides_split": 2}.get(item["rule"], 1),
            item["crossed_edges"],
            item["group_size"],
            item["weight"],
        ),
        reverse=True,
    )

    for case_rank, case in enumerate(cases, start=1):
        case["case_rank"] = case_rank
        original = pending_layers[case["match_id"]]
        _, points, edge_rows, road_indices, inside_lengths, road_role = original
        add_case_buildings(building_layer, case_rank, case, points)
        add_edges(edge_layer, case_rank, case, edge_rows, case["rule"])
        add_roads(road_layer, case_rank, case, roads, road_indices, road_role, inside_lengths)

    fields = [
        "case_rank",
        "match_id",
        "type",
        "weight",
        "n_set1",
        "n_set2",
        "group_size",
        "rule",
        "road_count",
        "crossed_edges",
        "one_side",
        "many_side",
        "note",
        "set1_source_ids",
        "set2_source_ids",
        "set1_poly_ids",
        "set2_poly_ids",
    ]
    write_csv(out_dir / "road_anomaly_cases_by_type.csv", fields, cases)

    summary = [
        {"metric": "road_file", "value": args.roads},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "one_side_inset", "value": args.one_side_inset},
        {"metric": "min_inside_length", "value": args.min_inside_length},
        {"metric": "min_edge_length", "value": args.min_edge_length},
        {"metric": "min_angle", "value": args.min_angle},
        {"metric": "endpoint_margin", "value": args.endpoint_margin},
        {"metric": "evaluated_1to1", "value": all_evaluated["1to1"]},
        {"metric": "evaluated_1toN", "value": all_evaluated["1toN"]},
        {"metric": "evaluated_MtoN", "value": all_evaluated["MtoN"]},
        {"metric": "flagged_total", "value": len(cases)},
    ]
    by_rule = {}
    for case in cases:
        by_rule[case["rule"]] = by_rule.get(case["rule"], 0) + 1
    for rule in sorted(by_rule):
        summary.append({"metric": f"flagged_{rule}", "value": by_rule[rule]})
    write_csv(out_dir / "road_anomaly_summary_by_type.csv", ["metric", "value"], summary)
    write_gis_layers(out_dir / "cases_gis", args.target_crs, building_layer, edge_layer, road_layer)

    print(f"Evaluated 1:1={all_evaluated['1to1']}, 1:N/N:1={all_evaluated['1toN']}, M:N={all_evaluated['MtoN']}")
    print(f"Flagged total: {len(cases)}")
    for rule in sorted(by_rule):
        print(f"{rule}: {by_rule[rule]}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
