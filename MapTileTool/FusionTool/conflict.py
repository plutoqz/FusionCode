from __future__ import annotations

import time
from typing import Optional

import geopandas as gpd
import pandas as pd


class UserCanceledError(Exception):
    pass


def _ensure_polygon_layer(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if gdf.empty:
        return gdf
    return gdf[gdf.geometry.geom_type.isin({"Polygon", "MultiPolygon"})].copy()


def _ensure_road_layer(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if gdf.empty:
        return gdf
    return gdf[gdf.geometry.geom_type.isin({"LineString", "MultiLineString", "Polygon", "MultiPolygon"})].copy()


def detect_conflicts(
    input_shp_path: str,
    output_csv_path: str,
    output_shp_path: str,
    road_shp_path: Optional[str] = None,
    progress_callback=None,
):
    def update_progress(percent: int, message: str) -> bool:
        if progress_callback and callable(progress_callback):
            return progress_callback(percent, message)
        return True

    start_time = time.time()
    if not update_progress(3, "读取建筑图层..."):
        raise UserCanceledError("用户取消操作")

    buildings = gpd.read_file(input_shp_path)
    buildings = _ensure_polygon_layer(buildings)
    if buildings.empty:
        raise ValueError("建筑输入为空，或不包含有效面几何。")

    if "FID" not in buildings.columns:
        buildings["FID"] = range(len(buildings))
    if "confidence" not in buildings.columns:
        buildings["confidence"] = None
    buildings["area"] = buildings.geometry.area

    roads = None
    if road_shp_path:
        if not update_progress(8, "读取道路图层..."):
            raise UserCanceledError("用户取消操作")
        roads = gpd.read_file(road_shp_path)
        roads = _ensure_road_layer(roads)
        if roads is not None and not roads.empty and roads.crs != buildings.crs:
            roads = roads.to_crs(buildings.crs)

    conflicts: list[dict] = []
    conflict_building_ids: set[int] = set()

    # 建筑-建筑冲突
    sindex = buildings.sindex
    processed_pairs = set()
    total = len(buildings)
    for i, row in buildings.iterrows():
        if not update_progress(10 + int((i + 1) / max(total, 1) * 70), f"建筑冲突检测 {i + 1}/{total}"):
            raise UserCanceledError("用户取消操作")

        candidate_indices = [idx for idx in sindex.intersection(row.geometry.bounds) if idx != i]
        for j in candidate_indices:
            pair = tuple(sorted((i, j)))
            if pair in processed_pairs:
                continue
            processed_pairs.add(pair)

            other = buildings.iloc[j]
            if not row.geometry.intersects(other.geometry):
                continue
            inter = row.geometry.intersection(other.geometry)
            if inter.is_empty:
                continue
            inter_area = float(inter.area)
            if inter_area <= 0:
                continue

            area_1 = float(row["area"]) if row["area"] else 0.0
            area_2 = float(other["area"]) if other["area"] else 0.0
            conflicts.append(
                {
                    "conflict_type": "building_building",
                    "building_id_1": row["FID"],
                    "building_id_2": other["FID"],
                    "road_id": None,
                    "area_1_m2": area_1,
                    "area_2_m2": area_2,
                    "conflict_area_m2": inter_area,
                    "conflict_length_m": None,
                    "ratio_1_pct": (inter_area / area_1 * 100.0) if area_1 > 0 else None,
                    "ratio_2_pct": (inter_area / area_2 * 100.0) if area_2 > 0 else None,
                    "confidence_1": row.get("confidence"),
                    "confidence_2": other.get("confidence"),
                }
            )
            conflict_building_ids.add(int(row["FID"]))
            conflict_building_ids.add(int(other["FID"]))

    # 建筑-道路冲突
    if roads is not None and not roads.empty:
        if "RID" not in roads.columns:
            roads = roads.copy()
            roads["RID"] = range(len(roads))
        road_sindex = roads.sindex
        total_b = len(buildings)
        for i, b_row in buildings.iterrows():
            if not update_progress(80 + int((i + 1) / max(total_b, 1) * 15), f"道路冲突检测 {i + 1}/{total_b}"):
                raise UserCanceledError("用户取消操作")
            candidate_rids = list(road_sindex.intersection(b_row.geometry.bounds))
            for ridx in candidate_rids:
                r_row = roads.iloc[ridx]
                if not b_row.geometry.intersects(r_row.geometry):
                    continue
                inter = b_row.geometry.intersection(r_row.geometry)
                if inter.is_empty:
                    continue
                conflict_area = float(inter.area) if inter.area > 0 else 0.0
                conflict_length = float(inter.length)
                if conflict_area <= 0 and conflict_length <= 0:
                    continue

                b_area = float(b_row["area"]) if b_row["area"] else 0.0
                conflicts.append(
                    {
                        "conflict_type": "building_road",
                        "building_id_1": b_row["FID"],
                        "building_id_2": None,
                        "road_id": r_row["RID"],
                        "area_1_m2": b_area,
                        "area_2_m2": None,
                        "conflict_area_m2": conflict_area,
                        "conflict_length_m": conflict_length,
                        "ratio_1_pct": (conflict_area / b_area * 100.0) if b_area > 0 and conflict_area > 0 else None,
                        "ratio_2_pct": None,
                        "confidence_1": b_row.get("confidence"),
                        "confidence_2": None,
                    }
                )
                conflict_building_ids.add(int(b_row["FID"]))

    if not update_progress(96, "写出冲突结果..."):
        raise UserCanceledError("用户取消操作")

    if not conflicts:
        return None, None

    conflict_df = pd.DataFrame(conflicts)
    conflict_df.to_csv(output_csv_path, index=False, encoding="utf_8_sig")

    conflict_buildings = buildings[buildings["FID"].isin(conflict_building_ids)].copy()
    conflict_buildings["has_conflict"] = 1
    conflict_buildings.to_file(output_shp_path)

    elapsed = time.time() - start_time
    update_progress(100, f"冲突处理完成，耗时 {elapsed:.2f} 秒")
    return output_csv_path, output_shp_path
