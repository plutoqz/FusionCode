import numpy as np
import geopandas as gpd
from scipy.spatial.distance import directed_hausdorff
from shapely.geometry import LineString, Point, MultiPoint, MultiLineString
from shapely.ops import split, linemerge
from rtree import index
import logging
import math
import time
import pandas as pd
import os
import sys

"""
   道路融合无输出版本（修复版）
   作者:陈诺
   联系方式:13627482865
"""

# ----------------------
# 配置参数
# ----------------------
PAKISTAN_CRS = "EPSG:32643"  # 巴基斯坦 UTM Zone 43N
OSM_ID_START = 10000  # OSM ID 起始编号
TOLERANCE = 0.5  # 坐标容差（米）
SNAP_TOLERANCE = 1.0  # 端点捕捉容差（米）
ANGLE_THRESHOLD = 135  # 分割角度阈值（度）
BUFFER_DIST = 20  # 缓冲区半径（米），宽松匹配可适当增大
MAX_HAUSDORFF = 15  # 最大Hausdorff距离（米）

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ----------------------
# 分割相关函数
# ----------------------
def calculate_angle(p1, p2, p3):
    vec1 = (p1[0] - p2[0], p1[1] - p2[1])
    vec2 = (p3[0] - p2[0], p3[1] - p2[1])
    dot_product = vec1[0] * vec2[0] + vec1[1] * vec2[1]
    mod1 = math.hypot(vec1[0], vec1[1])
    mod2 = math.hypot(vec2[0], vec2[1])
    if mod1 == 0 or mod2 == 0:
        return 180.0
    cos_theta = dot_product / (mod1 * mod2)
    angle = math.degrees(math.acos(max(min(cos_theta, 1.0), -1.0)))
    return angle


def split_at_sharp_turns(line, angle_threshold=ANGLE_THRESHOLD):
    if line.geom_type == 'MultiLineString':
        parts = [split_at_sharp_turns(part, angle_threshold) for part in line.geoms]
        return MultiLineString(
            [geom for part in parts for geom in (part.geoms if part.geom_type == 'MultiLineString' else [part])])

    if line.geom_type != 'LineString':
        return line

    coords = list(line.coords)
    split_points = []
    for i in range(1, len(coords) - 1):
        p1 = coords[i - 1]
        p2 = coords[i]
        p3 = coords[i + 1]
        angle = calculate_angle(p1, p2, p3)
        if angle < angle_threshold:
            split_point = Point(p2)
            split_points.append(split_point)

    if not split_points:
        return MultiLineString([line])

    split_lines = line
    for point in sorted(split_points, key=lambda p: line.project(p)):
        split_result = split(split_lines, point)
        split_lines = MultiLineString([geom for geom in split_result.geoms if geom.length > 0])
    return split_lines


def split_features_in_gdf(gdf, angle_threshold=ANGLE_THRESHOLD):
    new_rows = []
    for idx, row in gdf.iterrows():
        geom = row.geometry
        if geom.geom_type not in ['LineString', 'MultiLineString']:
            new_rows.append(row)
            continue

        split_geom = split_at_sharp_turns(geom, angle_threshold)
        if split_geom.geom_type == 'MultiLineString':
            for part in split_geom.geoms:
                new_row = row.copy()
                new_row.geometry = part
                new_rows.append(new_row)
        else:
            new_rows.append(row)
    return gpd.GeoDataFrame(new_rows, crs=gdf.crs)


# ----------------------
# 几何处理工具函数
# ----------------------
def snap_lines(lines, snap_tolerance):
    idx = index.Index()
    for i, line in enumerate(lines):
        idx.insert(i, line.bounds)

    snapped = []
    for i, line in enumerate(lines):
        coords = list(line.coords)
        start, end = Point(coords[0]), Point(coords[-1])

        near_start = list(idx.intersection(start.buffer(snap_tolerance).bounds))
        for j in near_start:
            if j == i:
                continue
            other_line = lines[j]
            if start.distance(other_line) <= snap_tolerance:
                new_start = other_line.interpolate(other_line.project(start))
                coords[0] = (new_start.x, new_start.y)

        near_end = list(idx.intersection(end.buffer(snap_tolerance).bounds))
        for j in near_end:
            if j == i:
                continue
            other_line = lines[j]
            if end.distance(other_line) <= snap_tolerance:
                new_end = other_line.interpolate(other_line.project(end))
                coords[-1] = (new_end.x, new_end.y)

        snapped.append(LineString(coords))
    return snapped


def planarize(lines, tolerance):
    idx = index.Index()
    for i, line in enumerate(lines):
        idx.insert(i, line.bounds)

    intersection_points = []
    for i, line1 in enumerate(lines):
        for j in list(idx.intersection(line1.bounds)):
            if j <= i:
                continue
            line2 = lines[j]
            intersect = line1.intersection(line2)
            if not intersect.is_empty:
                if intersect.geom_type == 'Point':
                    intersection_points.append(intersect)
                elif intersect.geom_type == 'MultiPoint':
                    intersection_points.extend(list(intersect.geoms))

    unique_points = []
    seen = set()
    for p in intersection_points:
        key = (round(p.x / tolerance), round(p.y / tolerance))
        if key not in seen:
            seen.add(key)
            unique_points.append(p)

    split_geoms = []
    for line in lines:
        cut_points = [p for p in unique_points if line.distance(p) <= tolerance]
        if cut_points:
            splitter = MultiPoint(cut_points)
            segments = split(line, splitter)
            for seg in segments.geoms:
                if isinstance(seg, LineString):
                    split_geoms.append(seg)
                elif isinstance(seg, MultiLineString):
                    split_geoms.extend(list(seg.geoms))
        else:
            split_geoms.append(line)
    return split_geoms


def merge_lines(lines):
    try:
        merged = linemerge(lines)
        final = []
        if merged.is_empty:
            return []
        if merged.geom_type == 'MultiLineString':
            final.extend(list(merged.geoms))
        elif merged.geom_type == 'LineString':
            final.append(merged)
        else:
            for geom in merged.geoms:
                if geom.geom_type == 'LineString':
                    final.append(geom)
        return final
    except Exception as e:
        logger.error(f"合并失败: {e}")
        return lines


# ----------------------
# 数据处理主函数
# ----------------------
def process_osm_data(gdf):
    attr_records = []
    for _, row in gdf.iterrows():
        if not row.geometry.is_empty and isinstance(row.geometry, LineString):
            orig_attrs = row.to_dict()
            orig_attrs['original_geometry'] = orig_attrs['geometry']  # 原始几何
            # 记录原始 osm_id（如果存在）
            orig_attrs['osm_old'] = orig_attrs.get('osm_id')  # 新增：保存原始osm_id到osm_old
            attr_records.append(orig_attrs)

    if not attr_records:
        return gpd.GeoDataFrame(columns=['osm_id', 'osm_old', 'geometry'], crs=PAKISTAN_CRS)  # 新增osm_old列

    lines = [LineString(geom) for geom in gdf.geometry if not geom.is_empty and isinstance(geom, LineString)]
    lines = snap_lines(lines, SNAP_TOLERANCE)
    lines = planarize(lines, TOLERANCE)
    lines = merge_lines(lines)

    sindex = index.Index()
    for idx, orig_attr in enumerate(attr_records):
        sindex.insert(idx, orig_attr['original_geometry'].bounds)

    processed_data = []
    for new_osm_id, line in enumerate(lines, start=OSM_ID_START):
        max_overlap_ratio = 0.0
        matched_orig_idx = -1

        candidate_indices = list(sindex.intersection(line.bounds))
        for orig_idx in candidate_indices:
            orig_attr = attr_records[orig_idx]
            orig_line = orig_attr['original_geometry']

            if not line.intersects(orig_line):
                continue
            overlap = line.intersection(orig_line)
            overlap_length = overlap.length if overlap.geom_type in ['LineString', 'MultiLineString'] else 0.0
            current_line_length = line.length if line.length > 0 else 1e-9
            overlap_ratio = overlap_length / current_line_length

            if overlap_ratio > max_overlap_ratio:
                max_overlap_ratio = overlap_ratio
                matched_orig_idx = orig_idx

        if matched_orig_idx != -1:
            attrs = attr_records[matched_orig_idx].copy()
            attrs['geometry'] = line
            attrs['osm_id'] = new_osm_id  # 新生成的osm_id
            # 保留原始osm_id到osm_old（若原始记录有osm_id）
            attrs['osm_old'] = attrs.get('osm_old')  # 新增：从原始记录中获取osm_old
            attrs.pop('original_geometry')
        else:
            default_attrs = {k: None for k in attr_records[0].keys() if k != 'original_geometry'}
            default_attrs['geometry'] = line
            default_attrs['osm_id'] = new_osm_id
            default_attrs['osm_old'] = None  # 无原始OSM ID时设为None
            default_attrs['fclass'] = 'new_road'
            attrs = default_attrs

        processed_data.append(attrs)

    return gpd.GeoDataFrame(processed_data, crs=PAKISTAN_CRS)  # 输出包含osm_old列


def process_msft_data(gdf):
    original_records = []
    for _, row in gdf.iterrows():
        if not row.geometry.is_empty and isinstance(row.geometry, LineString):
            original_records.append({
                'original_FID_1': row['FID_1'],
                'original_geometry': row.geometry
            })

    if not original_records:
        return gpd.GeoDataFrame(columns=['FID_1', 'original_FID_1', 'geometry'], crs=PAKISTAN_CRS)

    lines = [LineString(geom) for geom in gdf.geometry if not geom.is_empty and isinstance(geom, LineString)]
    lines = snap_lines(lines, SNAP_TOLERANCE)
    lines = planarize(lines, TOLERANCE)
    lines = merge_lines(lines)

    sindex = index.Index()
    for idx, record in enumerate(original_records):
        sindex.insert(idx, record['original_geometry'].bounds)

    processed_data = []
    for new_fid, line in enumerate(lines, start=1):
        max_overlap_ratio = 0.0
        matched_original_FID = None

        candidate_indices = list(sindex.intersection(line.bounds))
        for orig_idx in candidate_indices:
            orig_record = original_records[orig_idx]
            orig_line = orig_record['original_geometry']

            if not line.intersects(orig_line):
                continue
            overlap = line.intersection(orig_line)
            overlap_length = overlap.length if overlap.geom_type in ['LineString', 'MultiLineString'] else 0.0
            current_line_length = line.length if line.length > 0 else 1e-9
            overlap_ratio = overlap_length / current_line_length

            if overlap_ratio > max_overlap_ratio:
                max_overlap_ratio = overlap_ratio
                matched_original_FID = orig_record['original_FID_1']

        processed_data.append({
            'FID_1': new_fid,
            'original_FID_1': matched_original_FID if matched_original_FID is not None else 'new',
            'geometry': line
        })

    return gpd.GeoDataFrame(processed_data, crs=PAKISTAN_CRS)


# ----------------------
# 几何计算工具函数
# ----------------------
def line_angle(line):
    coords = list(line.coords)
    dx = coords[-1][0] - coords[0][0]
    dy = coords[-1][1] - coords[0][1]
    return math.degrees(math.atan2(dy, dx)) % 180


def hausdorff_distance(line1, line2):
    coords1 = np.array(line1.coords)
    coords2 = np.array(line2.coords)
    return max(
        directed_hausdorff(coords1, coords2)[0],
        directed_hausdorff(coords2, coords1)[0]
    )


# ----------------------
# 匹配与融合主逻辑（修复版）
# ----------------------
def match_and_fuse(gdf_osm, gdf_msft):
    # 为MSFT数据创建空间索引（使用iterrows()直接访问几何）
    idx = index.Index()
    for fid, row in gdf_msft.iterrows():
        geom = row.geometry
        idx.insert(int(row['FID_1']), geom.buffer(BUFFER_DIST).bounds)

    # 初始化标签列为字符串类型
    gdf_osm['label1'] = ''
    gdf_osm['label2'] = ''
    gdf_osm['label3'] = ''
    matched_msft_fids = set()

    # 遍历OSM道路
    for osm_idx, osm_row in gdf_osm.iterrows():
        osm_line = osm_row.geometry
        buffer_geom = osm_line.buffer(BUFFER_DIST)

        # 获取候选的MSFT道路FID
        candidate_fids = list(idx.intersection(buffer_geom.bounds))
        for fid in candidate_fids:
            # 使用loc直接访问，避免重复筛选
            msft_road = gdf_msft.loc[gdf_msft['FID_1'] == fid].iloc[0]
            msft_line = msft_road.geometry

            # 检查是否相交
            if buffer_geom.intersects(msft_line):
                # 计算Hausdorff距离
                hd = hausdorff_distance(osm_line, msft_line)
                if hd <= MAX_HAUSDORFF:
                    # 更新label1
                    current_label = str(gdf_osm.at[osm_idx, 'label1'])
                    if current_label and current_label != 'nan':
                        gdf_osm.at[osm_idx, 'label1'] = f"{current_label},{fid}"
                    else:
                        gdf_osm.at[osm_idx, 'label1'] = str(fid)
                    matched_msft_fids.add(fid)
                else:
                    # 计算长度相似度和角度差异
                    len_osm = osm_line.length
                    len_msft = msft_line.length
                    len_sim = min(len_osm, len_msft) / max(len_osm, len_msft) if max(len_osm, len_msft) > 0 else 0
                    angle_diff = abs(line_angle(osm_line) - line_angle(msft_line)) % 180
                    angle_diff = min(angle_diff, 180 - angle_diff)

                    if len_sim > 0.2 and angle_diff < 45:
                        # 更新label2
                        current_label = str(gdf_osm.at[osm_idx, 'label2'])
                        if current_label and current_label != 'nan':
                            gdf_osm.at[osm_idx, 'label2'] = f"{current_label},{fid}"
                        else:
                            gdf_osm.at[osm_idx, 'label2'] = str(fid)
                        matched_msft_fids.add(fid)

    # 找出未匹配的MSFT道路
    unmatched_msft = gdf_msft[~gdf_msft['FID_1'].isin(matched_msft_fids)]
    num_unmatched = len(unmatched_msft)
    num_matched = len(matched_msft_fids)
    num_completed = len(unmatched_msft)

    # 将未匹配的MSFT道路添加到OSM数据中
    for _, row in unmatched_msft.iterrows():
        new_row = row.copy()
        new_row['osm_id'] = None
        new_row['label1'] = ''
        new_row['label2'] = ''
        new_row['label3'] = str(row['FID_1'])  # 确保转换为字符串
        new_row['fclass'] = 'ms_road'

        # 确保新行包含OSM数据的所有列
        for col in gdf_osm.columns:
            if col not in new_row.index:
                if col in gdf_osm.select_dtypes(include='number').columns:
                    new_row[col] = 0
                else:
                    new_row[col] = ''

        # 创建新的GeoDataFrame并合并
        new_row_df = pd.DataFrame([new_row])
        new_gdf = gpd.GeoDataFrame(new_row_df, geometry='geometry', crs=gdf_osm.crs)
        gdf_osm = pd.concat([gdf_osm, new_gdf], ignore_index=True)

    return gdf_osm, num_unmatched, num_matched, num_completed


# 后处理调整拓扑关系
def adjust_road_endpoints(gdfa, gdfb, buffer_radius=15, progress_callback=None):
    if gdfa.crs != gdfb.crs:
        gdfb = gdfb.to_crs(gdfa.crs)
    if gdfa.crs.is_geographic:
        raise ValueError("错误：数据必须为投影坐标系（单位：米）")

    sindex = gdfa.sindex
    new_features = []

    total_b = len(gdfb)

    for idx, (index, row) in enumerate(gdfb.iterrows()):
        line = row.geometry
        if line.geom_type != 'LineString':
            continue

        start_point = Point(line.coords[0])
        end_point = Point(line.coords[-1])

        def get_nearest_projection(point):
            buffer_geom = point.buffer(buffer_radius)
            intersect_ids = list(sindex.intersection(buffer_geom.bounds))
            candidates = gdfa.iloc[intersect_ids]
            candidates = candidates[candidates.geometry.intersects(buffer_geom)]

            if candidates.empty:
                return point, float('inf')

            min_dist = float('inf')
            nearest_proj = point
            for _, candidate in candidates.iterrows():
                proj_dist = candidate.geometry.project(point)
                proj_point = candidate.geometry.interpolate(proj_dist)
                dist = point.distance(proj_point)
                if dist < min_dist:
                    min_dist = dist
                    nearest_proj = proj_point
            return nearest_proj, min_dist

        start_proj, start_dist = get_nearest_projection(start_point)
        adjusted_start = start_proj if start_dist <= buffer_radius else start_point

        end_proj, end_dist = get_nearest_projection(end_point)
        adjusted_end = end_proj if end_dist <= buffer_radius else end_point

        new_coords = [adjusted_start] + list(line.coords[1:-1]) + [adjusted_end]
        new_line = LineString(new_coords)

        new_row = row.copy()
        new_row.geometry = new_line
        new_features.append(new_row)

        # 更新进度
        if progress_callback:
            progress = int((idx + 1) / total_b * 100)
            progress_callback(progress, f"调整道路端点: {idx + 1}/{total_b}")

    return gpd.GeoDataFrame(new_features, geometry='geometry', crs=gdfb.crs)


# 删除重复的道路（内存版本）
def remove_duplicate_roads(gdf, buffer_distance=10, progress_callback=None):
    gdfa = gdf[gdf['fclass'] != 'ms_road'].copy()
    gdfb = gdf[gdf['fclass'] == 'ms_road'].copy()

    if gdfb.empty:
        return gdf

    # 构建空间索引
    idx = index.Index()
    for fid, geometry in zip(gdfb['FID_1'], gdfb.geometry):
        idx.insert(int(fid), geometry.bounds)

    removed_fids = set()

    total_a = len(gdfa)

    # 处理要素 - 使用row_idx作为循环变量名，避免覆盖空间索引
    for row_idx, a_feature in enumerate(gdfa.itertuples()):
        buffer_geom = a_feature.geometry.buffer(buffer_distance)
        candidate_ids = list(idx.intersection(buffer_geom.bounds))  # 使用正确的idx（空间索引）

        for fid in candidate_ids:
            b_feature = gdfb[gdfb['FID_1'] == fid].iloc[0]
            if buffer_geom.contains(b_feature.geometry) and \
                    b_feature.geometry.length < a_feature.geometry.length:
                removed_fids.add(fid)

        # 更新进度
        if progress_callback and row_idx % 10 == 0:  # 每10条更新一次
            progress = int((row_idx + 1) / total_a * 100)
            progress_callback(progress, f"检查重复道路: {row_idx + 1}/{total_a}")

    # 清理并合并结果
    gdfb_clean = gdfb[~gdfb['FID_1'].isin(removed_fids)]
    result_gdf = pd.concat([gdfa, gdfb_clean], ignore_index=True)

    return result_gdf


# ----------------------
# 主处理流程
# ----------------------
def process_road_fusion(osm_path, ms_path, output_path, progress_callback=None):
    """处理道路融合功能，带进度回调支持"""
    start_time = time.time()

    # 定义各步骤的进度权重
    STEP_WEIGHTS = {
        'load': 10,  # 加载数据
        'osm_process': 20,  # 处理OSM数据
        'msft_process': 20,  # 处理微软数据
        'match_fuse': 20,  # 匹配融合
        'clean_roads': 10,  # 处理重复道路
        'adjust_endpoints': 10,  # 调整端点
        'remove_duplicates': 5,  # 删除被包含的道路
        'save_result': 5  # 保存结果
    }

    total_progress = 0

    def update_progress(message, increment):
        nonlocal total_progress
        total_progress += increment
        if progress_callback:
            progress_callback(total_progress, message)

    try:
        # 1. 加载数据
        update_progress("正在加载OSM和MS道路数据...", STEP_WEIGHTS['load'])
        gdf_osm = gpd.read_file(osm_path).to_crs(PAKISTAN_CRS)
        gdf_msft = gpd.read_file(ms_path).to_crs(PAKISTAN_CRS)

        # 2. 处理OSM数据
        update_progress("正在处理OSM数据...", STEP_WEIGHTS['osm_process'])
        osm_processed = process_osm_data(gdf_osm)
        if 'centroid' in osm_processed.columns:
            osm_processed = osm_processed.drop(columns=['centroid'], errors='ignore')
        osm_processed = osm_processed.set_geometry('geometry')
        osm_split = split_features_in_gdf(osm_processed, angle_threshold=ANGLE_THRESHOLD)

        # 3. 处理微软数据
        update_progress("正在处理微软数据...", STEP_WEIGHTS['msft_process'])
        msft_processed = process_msft_data(gdf_msft)
        if 'centroid' in msft_processed.columns:
            msft_processed = msft_processed.drop(columns=['centroid'], errors='ignore')
        msft_processed = msft_processed.set_geometry('geometry')
        msft_split = split_features_in_gdf(msft_processed, angle_threshold=ANGLE_THRESHOLD)

        # 4. 匹配融合
        update_progress("正在匹配融合道路数据...", STEP_WEIGHTS['match_fuse'])
        fused_roads, _, _, _ = match_and_fuse(osm_split, msft_split)

        # 5. 处理重复道路
        update_progress("正在处理重复道路...", STEP_WEIGHTS['clean_roads'])
        cleaned_roads = remove_duplicate_roads(fused_roads, buffer_distance=15)

        # 6. 调整端点
        update_progress("正在调整道路端点...", STEP_WEIGHTS['adjust_endpoints'])
        gdfa = cleaned_roads[cleaned_roads['fclass'] != 'ms_road']
        gdfb = cleaned_roads[cleaned_roads['fclass'] == 'ms_road']

        if not gdfb.empty:
            gdfb_adjusted = adjust_road_endpoints(gdfa, gdfb, buffer_radius=15)
            gdfa_adjusted = adjust_road_endpoints(gdfb_adjusted, gdfa, buffer_radius=15)
        else:
            gdfa_adjusted = gdfa
            gdfb_adjusted = gdfb

        # 7. 删除被包含的MS道路
        update_progress("正在删除被包含的MS道路...", STEP_WEIGHTS['remove_duplicates'])
        if not gdfb_adjusted.empty:
            buffer_distance = 10
            gdfa_buffer = gdfa_adjusted.copy()
            gdfa_buffer.geometry = gdfa_adjusted.geometry.buffer(buffer_distance)

            to_delete = []
            for index_b, row_b in gdfb_adjusted.iterrows():
                line_b = row_b.geometry
                possible_matches = gdfa_buffer[gdfa_buffer.geometry.intersects(line_b.buffer(0.1))]
                for _, row_a in possible_matches.iterrows():
                    buffer_a = row_a.geometry
                    if line_b.within(buffer_a) and line_b.length < gdfa_adjusted.loc[row_a.name].geometry.length:
                        to_delete.append(index_b)
                        break

            gdfb_adjusted = gdfb_adjusted.drop(to_delete)

        # 8. 合并最终结果并保存
        update_progress("正在合并最终结果...", STEP_WEIGHTS['save_result'])
        final_gdf = pd.concat([gdfa_adjusted, gdfb_adjusted], ignore_index=True)

        # 确保有有效的坐标系
        if final_gdf.crs is None:
            final_gdf = final_gdf.set_crs(PAKISTAN_CRS)

        # 保存结果
        final_gdf.to_file(output_path)

        # 输出统计信息
        logger.info(f"原始OSM道路数量: {len(gdf_osm)}")
        logger.info(f"原始微软道路数量: {len(gdf_msft)}")
        logger.info(f"最终道路数量: {len(final_gdf)}")
        logger.info(f"处理耗时: {time.time() - start_time:.2f}秒")

        return final_gdf

    except Exception as e:
        if progress_callback:
            progress_callback(100, f"发生错误: {str(e)}")
        raise