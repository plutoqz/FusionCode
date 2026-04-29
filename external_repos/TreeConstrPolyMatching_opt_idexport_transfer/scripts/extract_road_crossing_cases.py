import argparse
import csv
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
    return Point(weighted_x / total_weight, weighted_y / total_weight)


def short_source_id(value, max_len=80):
    value = str(value or "")
    return value[:max_len]


def read_cases(path, limit):
    rows = []
    with Path(path).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
            if limit and len(rows) >= limit:
                break
    return rows


def add_case_buildings(rows, source_gdf, side_name, id_field, target_crs):
    records = []
    geometries = []
    for case_rank, row in enumerate(rows, start=1):
        ids_key = "set1_poly_ids" if side_name == "MS" else "set2_poly_ids"
        source_ids_key = "set1_source_ids" if side_name == "MS" else "set2_source_ids"
        poly_ids = split_int_pipe(row.get(ids_key, ""))
        source_ids = split_pipe(row.get(source_ids_key, ""))

        for pos, poly_idx in enumerate(poly_ids):
            if poly_idx < 0 or poly_idx >= len(source_gdf):
                continue
            feature = source_gdf.iloc[poly_idx]
            src_id = ""
            if pos < len(source_ids):
                src_id = source_ids[pos]
            elif id_field and id_field in source_gdf.columns:
                src_id = feature.get(id_field, "")

            records.append(
                {
                    "case_rank": case_rank,
                    "match_id": int(row.get("match_id", -1)),
                    "side": side_name,
                    "poly_idx": int(poly_idx),
                    "src_id": short_source_id(src_id),
                    "m_type": row.get("type", ""),
                    "weight": float(row.get("weight", 0) or 0),
                    "n1": int(row.get("n_set1", 0) or 0),
                    "n2": int(row.get("n_set2", 0) or 0),
                    "grp_size": int(row.get("group_size", 0) or 0),
                    "link_len": float(row.get("link_length", 0) or 0),
                }
            )
            geometries.append(feature.geometry)

    return gpd.GeoDataFrame(records, geometry=geometries, crs=target_crs)


def make_links_and_centroids(rows, buildings1, buildings2, target_crs):
    link_records = []
    link_geometries = []
    point_records = []
    point_geometries = []

    for case_rank, row in enumerate(rows, start=1):
        ids1 = split_int_pipe(row.get("set1_poly_ids", ""))
        ids2 = split_int_pipe(row.get("set2_poly_ids", ""))
        geoms1 = [buildings1.geometry.iloc[idx] for idx in ids1 if 0 <= idx < len(buildings1)]
        geoms2 = [buildings2.geometry.iloc[idx] for idx in ids2 if 0 <= idx < len(buildings2)]
        centroid1 = weighted_centroid(geoms1)
        centroid2 = weighted_centroid(geoms2)
        if centroid1 is None or centroid2 is None or centroid1.equals(centroid2):
            continue

        common = {
            "case_rank": case_rank,
            "match_id": int(row.get("match_id", -1)),
            "m_type": row.get("type", ""),
            "weight": float(row.get("weight", 0) or 0),
            "n1": int(row.get("n_set1", 0) or 0),
            "n2": int(row.get("n_set2", 0) or 0),
            "grp_size": int(row.get("group_size", 0) or 0),
            "link_len": float(row.get("link_length", 0) or 0),
        }

        link_records.append(common)
        link_geometries.append(LineString([centroid1, centroid2]))

        point_records.append({**common, "side": "MS"})
        point_geometries.append(centroid1)
        point_records.append({**common, "side": "GG"})
        point_geometries.append(centroid2)

    links = gpd.GeoDataFrame(link_records, geometry=link_geometries, crs=target_crs)
    centroids = gpd.GeoDataFrame(point_records, geometry=point_geometries, crs=target_crs)
    return links, centroids


def make_case_roads(roads, links, road_buffer):
    if len(roads) == 0 or len(links) == 0:
        return roads.iloc[0:0].copy()

    search_geoms = links.geometry.buffer(road_buffer)
    search_area = unary_union(list(search_geoms))
    candidates = roads[roads.geometry.intersects(search_area)].copy()
    if len(candidates) == 0:
        return candidates

    joined = gpd.sjoin(
        candidates.reset_index().rename(columns={"index": "road_idx"}),
        gpd.GeoDataFrame(
            links[["case_rank", "match_id"]].copy(),
            geometry=search_geoms,
            crs=links.crs,
        ),
        how="inner",
        predicate="intersects",
    )
    if len(joined) == 0:
        return candidates.iloc[0:0].copy()

    rows = []
    geometries = []
    for _, joined_row in joined.iterrows():
        rows.append(
            {
                "case_rank": int(joined_row["case_rank"]),
                "match_id": int(joined_row["match_id"]),
                "road_idx": int(joined_row["road_idx"]),
            }
        )
        geometries.append(joined_row.geometry)
    return gpd.GeoDataFrame(rows, geometry=geometries, crs=roads.crs).drop_duplicates(
        subset=["case_rank", "match_id", "road_idx"]
    )


def write_outputs(out_dir, buildings, links, centroids, roads):
    out_dir.mkdir(parents=True, exist_ok=True)
    shp_dir = out_dir / "shp"
    shp_dir.mkdir(parents=True, exist_ok=True)

    layers = {
        "case_buildings": buildings,
        "case_links": links,
        "case_centroids": centroids,
        "case_roads": roads,
    }

    gpkg_path = out_dir / "road_crossing_cases.gpkg"
    if gpkg_path.exists():
        gpkg_path.unlink()

    for layer_name, gdf in layers.items():
        gdf.to_file(gpkg_path, layer=layer_name, driver="GPKG")
        gdf.to_file(shp_dir / f"{layer_name}.shp", encoding="UTF-8")


def main():
    parser = argparse.ArgumentParser(description="Extract road-crossing cases as GIS layers.")
    parser.add_argument("--cases", required=True, help="Path to road_crossing_groups_top.csv")
    parser.add_argument("--buildings1", required=True, help="Dataset 1 shapefile")
    parser.add_argument("--buildings2", required=True, help="Dataset 2 shapefile")
    parser.add_argument("--roads", required=True, help="Road line shapefile")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--limit", type=int, default=100, help="Number of top cases to export")
    parser.add_argument("--road-buffer", type=float, default=5.0, help="Road buffer used to pick nearby roads")
    parser.add_argument("--target-crs", default="EPSG:32643", help="Projected CRS for exported layers")
    parser.add_argument("--id1", default="", help="Optional ID field for dataset 1")
    parser.add_argument("--id2", default="", help="Optional ID field for dataset 2")
    args = parser.parse_args()

    rows = read_cases(args.cases, args.limit)
    buildings1 = gpd.read_file(args.buildings1).to_crs(args.target_crs)
    buildings2 = gpd.read_file(args.buildings2).to_crs(args.target_crs)
    roads = gpd.read_file(args.roads).to_crs(args.target_crs)
    roads = roads[roads.geometry.notnull() & ~roads.geometry.is_empty].copy()

    case_buildings = gpd.GeoDataFrame(
        [],
        geometry=[],
        crs=args.target_crs,
    )
    b1 = add_case_buildings(rows, buildings1, "MS", args.id1, args.target_crs)
    b2 = add_case_buildings(rows, buildings2, "GG", args.id2, args.target_crs)
    case_buildings = gpd.GeoDataFrame(
        list(b1.drop(columns="geometry").to_dict("records"))
        + list(b2.drop(columns="geometry").to_dict("records")),
        geometry=list(b1.geometry) + list(b2.geometry),
        crs=args.target_crs,
    )

    links, centroids = make_links_and_centroids(rows, buildings1, buildings2, args.target_crs)
    case_roads = make_case_roads(roads, links, args.road_buffer)

    write_outputs(Path(args.out_dir), case_buildings, links, centroids, case_roads)

    print(f"Exported {len(rows)} cases")
    print(f"Buildings: {len(case_buildings)}; links: {len(links)}; roads: {len(case_roads)}")
    print(f"Output: {args.out_dir}")


if __name__ == "__main__":
    main()
