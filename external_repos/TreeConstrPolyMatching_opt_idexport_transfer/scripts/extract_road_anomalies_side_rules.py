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
        src_id = source_ids[pos] if pos < len(source_ids) else ""
        if not src_id and id_field and id_field in gdf.columns:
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


def nearest_segment(road, point):
    best_segment = None
    best_dist = float("inf")
    for segment in iter_segments(road):
        dist = segment.distance(point)
        if dist < best_dist:
            best_dist = dist
            best_segment = segment
    return best_segment, best_dist


def signed_side(segment, point, min_side_dist):
    if segment is None:
        return 0
    distance = segment.distance(point)
    if distance < min_side_dist:
        return 0
    x1, y1 = segment.coords[0]
    x2, y2 = segment.coords[-1]
    value = (x2 - x1) * (point.y - y1) - (y2 - y1) * (point.x - x1)
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0


def side_distribution(points, road, min_side_dist, max_road_dist):
    pos = 0
    neg = 0
    near = 0
    far = 0
    for item in points:
        segment, dist = nearest_segment(road, item["point"])
        if max_road_dist > 0 and dist > max_road_dist:
            far += 1
            continue
        side = signed_side(segment, item["point"], min_side_dist)
        if side > 0:
            pos += 1
        elif side < 0:
            neg += 1
        else:
            near += 1
    return {
        "pos": pos,
        "neg": neg,
        "near": near,
        "far": far,
        "split": pos > 0 and neg > 0,
    }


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
    core = polygon.buffer(-inset) if inset > 0 else polygon
    if core is None or core.is_empty:
        return False, 0.0
    inside = road.intersection(core)
    inside_length = inside.length if not inside.is_empty else 0.0
    return inside_length >= min_inside_length, inside_length


def evaluate_mst(points, roads, min_edge_length, min_angle, endpoint_margin, selected_road_indices=None):
    edges = mst_edges(points, min_edge_length)
    edge_rows = []
    crossed_edges = 0
    crossed_road_indices = set()
    if selected_road_indices is None:
        road_view = roads
        road_map = None
    else:
        selected_road_indices = sorted(set(selected_road_indices))
        road_view = roads.iloc[selected_road_indices]
        road_map = {local_idx: global_idx for local_idx, global_idx in enumerate(selected_road_indices)}

    for edge_idx, (i, j, length) in enumerate(edges):
        p1 = points[i]
        p2 = points[j]
        line = LineString([p1["point"], p2["point"]])
        local_crossed = centerline_crossing_road_indices(line, road_view, min_angle, endpoint_margin)
        global_crossed = [road_map[idx] for idx in local_crossed] if road_map is not None else local_crossed
        if global_crossed:
            crossed_edges += 1
            crossed_road_indices.update(global_crossed)
        edge_rows.append(
            {
                "from_side": p1["side"],
                "to_side": p2["side"],
                "from_poly": p1["poly_idx"],
                "to_poly": p2["poly_idx"],
                "edge_len": length,
                "road_cross": int(bool(global_crossed)),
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


def add_layers(layer_data, case_rank, case, points, edge_rows, roads, road_indices):
    for point in points:
        layer_data["buildings"]["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "side": point["side"],
                "poly_idx": point["poly_idx"],
                "src_id": point["src_id"],
            }
        )
        layer_data["buildings"]["geometries"].append(point["geometry"])

    for edge in edge_rows:
        layer_data["edges"]["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "from_side": edge["from_side"],
                "to_side": edge["to_side"],
                "from_poly": edge["from_poly"],
                "to_poly": edge["to_poly"],
                "edge_len": edge["edge_len"],
                "road_cross": edge["road_cross"],
            }
        )
        layer_data["edges"]["geometries"].append(edge["geometry"])

    for road_idx in sorted(set(road_indices)):
        layer_data["roads"]["records"].append(
            {
                "case_rank": case_rank,
                "match_id": case["match_id"],
                "rule": case["rule"],
                "type": case["type"],
                "road_idx": int(road_idx),
            }
        )
        layer_data["roads"]["geometries"].append(roads.geometry.iloc[road_idx])


def write_gis(out_dir, target_crs, layer_data):
    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = out_dir / "road_side_rule_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    layers = {
        "case_buildings": gpd.GeoDataFrame(
            layer_data["buildings"]["records"],
            geometry=layer_data["buildings"]["geometries"],
            crs=target_crs,
        ),
        "case_edges": gpd.GeoDataFrame(
            layer_data["edges"]["records"],
            geometry=layer_data["edges"]["geometries"],
            crs=target_crs,
        ),
        "case_roads": gpd.GeoDataFrame(
            layer_data["roads"]["records"],
            geometry=layer_data["roads"]["geometries"],
            crs=target_crs,
        ),
    }
    for layer_name, gdf in layers.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Extract road anomalies using road-side tests.")
    parser.add_argument("--groups", required=True)
    parser.add_argument("--buildings1", required=True)
    parser.add_argument("--buildings2", required=True)
    parser.add_argument("--roads", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--target-crs", default="EPSG:32643")
    parser.add_argument("--one-side-inset", type=float, default=2.0)
    parser.add_argument("--min-inside-length", type=float, default=3.0)
    parser.add_argument("--min-edge-length", type=float, default=1.0)
    parser.add_argument("--min-angle", type=float, default=25.0)
    parser.add_argument("--endpoint-margin", type=float, default=0.5)
    parser.add_argument("--min-side-dist", type=float, default=2.0)
    parser.add_argument("--max-road-dist", type=float, default=80.0)
    parser.add_argument("--id1", default="")
    parser.add_argument("--id2", default="")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()

    cases = []
    evaluated = {"1to1": 0, "1toN": 0, "MtoN": 0}
    pending = {}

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
            base = {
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
                "split_pos": 0,
                "split_neg": 0,
                "note": "",
                "set1_poly_ids": row.get("set1_poly_ids", ""),
                "set2_poly_ids": row.get("set2_poly_ids", ""),
                "set1_source_ids": row.get("set1_source_ids", ""),
                "set2_source_ids": row.get("set2_source_ids", ""),
            }

            if n1 == 1 and n2 == 1:
                evaluated["1to1"] += 1
                line = LineString([points1[0]["point"], points2[0]["point"]])
                road_indices = centerline_crossing_road_indices(line, roads, args.min_angle, args.endpoint_margin)
                confirmed = []
                for road_idx in road_indices:
                    dist = side_distribution(points1 + points2, roads.geometry.iloc[road_idx], args.min_side_dist, args.max_road_dist)
                    if dist["split"]:
                        confirmed.append(road_idx)
                if confirmed:
                    case = dict(base)
                    case.update(
                        {
                            "rule": "1to1_opposite_sides",
                            "road_count": len(set(confirmed)),
                            "crossed_edges": 1,
                            "split_pos": 1,
                            "split_neg": 1,
                            "note": "centroids are on opposite sides of a road",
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
                    pending[match_id] = (case, points1 + points2, edge_rows, confirmed)

            elif (n1 == 1 and n2 > 1) or (n2 == 1 and n1 > 1):
                evaluated["1toN"] += 1
                if n1 == 1:
                    one_point = points1[0]
                    many_points = points2
                else:
                    one_point = points2[0]
                    many_points = points1

                road_inside_indices = []
                candidate_indices = roads.sindex.query(one_point["geometry"], predicate="intersects")
                for road_idx in candidate_indices:
                    passed, _ = road_inside_polygon(
                        roads.geometry.iloc[road_idx],
                        one_point["geometry"],
                        args.one_side_inset,
                        args.min_inside_length,
                    )
                    if passed:
                        road_inside_indices.append(int(road_idx))

                edge_rows, crossed_edges, crossed_roads = evaluate_mst(
                    many_points,
                    roads,
                    args.min_edge_length,
                    args.min_angle,
                    args.endpoint_margin,
                    road_inside_indices,
                )
                side_confirmed = []
                side_pos = 0
                side_neg = 0
                for road_idx in crossed_roads:
                    dist = side_distribution(many_points, roads.geometry.iloc[road_idx], args.min_side_dist, args.max_road_dist)
                    if dist["split"]:
                        side_confirmed.append(road_idx)
                        side_pos = max(side_pos, dist["pos"])
                        side_neg = max(side_neg, dist["neg"])
                if road_inside_indices and crossed_edges > 0 and side_confirmed:
                    case = dict(base)
                    case.update(
                        {
                            "rule": "1toN_one_inside_many_opposite_sides",
                            "road_count": len(set(side_confirmed)),
                            "crossed_edges": crossed_edges,
                            "split_pos": side_pos,
                            "split_neg": side_neg,
                            "note": "road passes one-side polygon and separates many-side centroids",
                        }
                    )
                    cases.append(case)
                    pending[match_id] = (case, [one_point] + many_points, edge_rows, side_confirmed)

            else:
                evaluated["MtoN"] += 1
                edge_rows1, crossed1, roads1 = evaluate_mst(
                    points1, roads, args.min_edge_length, args.min_angle, args.endpoint_margin
                )
                edge_rows2, crossed2, roads2 = evaluate_mst(
                    points2, roads, args.min_edge_length, args.min_angle, args.endpoint_margin
                )
                confirmed = []
                best_pos = 0
                best_neg = 0
                rule = ""
                for road_idx in roads1 | roads2:
                    dist1 = side_distribution(points1, roads.geometry.iloc[road_idx], args.min_side_dist, args.max_road_dist)
                    dist2 = side_distribution(points2, roads.geometry.iloc[road_idx], args.min_side_dist, args.max_road_dist)
                    split1 = dist1["split"] and road_idx in roads1
                    split2 = dist2["split"] and road_idx in roads2
                    if split1 or split2:
                        confirmed.append(road_idx)
                        best_pos = max(best_pos, dist1["pos"], dist2["pos"])
                        best_neg = max(best_neg, dist1["neg"], dist2["neg"])
                        if split1 and split2:
                            rule = "MtoN_both_sides_opposite"
                        elif split1 and not rule:
                            rule = "MtoN_set1_opposite_only"
                        elif split2 and not rule:
                            rule = "MtoN_set2_opposite_only"
                if confirmed:
                    case = dict(base)
                    case.update(
                        {
                            "rule": rule,
                            "road_count": len(set(confirmed)),
                            "crossed_edges": crossed1 + crossed2,
                            "split_pos": best_pos,
                            "split_neg": best_neg,
                            "note": "one or both many-side sets have centroids on opposite road sides",
                        }
                    )
                    cases.append(case)
                    pending[match_id] = (case, points1 + points2, edge_rows1 + edge_rows2, confirmed)

    cases.sort(
        key=lambda item: (
            {"1toN_one_inside_many_opposite_sides": 3, "MtoN_both_sides_opposite": 2}.get(item["rule"], 1),
            item["crossed_edges"],
            item["group_size"],
            item["weight"],
        ),
        reverse=True,
    )

    layer_data = {
        "buildings": {"records": [], "geometries": []},
        "edges": {"records": [], "geometries": []},
        "roads": {"records": [], "geometries": []},
    }
    for rank, case in enumerate(cases, start=1):
        case["case_rank"] = rank
        _, points, edge_rows, road_indices = pending[case["match_id"]]
        add_layers(layer_data, rank, case, points, edge_rows, roads, road_indices)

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
        "split_pos",
        "split_neg",
        "note",
        "set1_poly_ids",
        "set2_poly_ids",
        "set1_source_ids",
        "set2_source_ids",
    ]
    write_csv(out_dir / "road_side_rule_cases.csv", fields, cases)

    by_rule = {}
    for case in cases:
        by_rule[case["rule"]] = by_rule.get(case["rule"], 0) + 1
    summary = [
        {"metric": "road_file", "value": args.roads},
        {"metric": "target_crs", "value": args.target_crs},
        {"metric": "one_side_inset", "value": args.one_side_inset},
        {"metric": "min_inside_length", "value": args.min_inside_length},
        {"metric": "min_edge_length", "value": args.min_edge_length},
        {"metric": "min_angle", "value": args.min_angle},
        {"metric": "endpoint_margin", "value": args.endpoint_margin},
        {"metric": "min_side_dist", "value": args.min_side_dist},
        {"metric": "max_road_dist", "value": args.max_road_dist},
        {"metric": "evaluated_1to1", "value": evaluated["1to1"]},
        {"metric": "evaluated_1toN", "value": evaluated["1toN"]},
        {"metric": "evaluated_MtoN", "value": evaluated["MtoN"]},
        {"metric": "flagged_total", "value": len(cases)},
    ]
    for rule in sorted(by_rule):
        summary.append({"metric": f"flagged_{rule}", "value": by_rule[rule]})
    write_csv(out_dir / "road_side_rule_summary.csv", ["metric", "value"], summary)
    write_gis(out_dir / "cases_gis", args.target_crs, layer_data)

    print(f"Evaluated 1:1={evaluated['1to1']}, 1:N/N:1={evaluated['1toN']}, M:N={evaluated['MtoN']}")
    print(f"Flagged total: {len(cases)}")
    for rule in sorted(by_rule):
        print(f"{rule}: {by_rule[rule]}")
    print(f"Output: {out_dir}")


if __name__ == "__main__":
    main()
