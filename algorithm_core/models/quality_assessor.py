import geopandas as gpd
import rasterio
from rasterio.mask import mask
import numpy as np
import pandas as pd
from shapely.geometry import mapping
from sklearn.metrics import r2_score, mean_squared_error, mean_absolute_error
import os


def calculate_consistency_metrics(y_true, y_pred):
    """计算学术级统计指标"""
    mask = (y_true > 0) & (y_pred > 0)
    y_t = y_true[mask]
    y_p = y_pred[mask]

    if len(y_t) < 2:
        return None

    return {
        "R2": r2_score(y_t, y_p),
        "RMSE": np.sqrt(mean_squared_error(y_t, y_p)),
        "MAE": mean_absolute_error(y_t, y_p),
        "MBE": np.mean(y_p - y_t),  # 平均偏差
        "Count": len(y_t)
    }


def run_height_validation(vector_path, raster_path, boundary_path, output_path):
    """
    高度验证核心逻辑 (增强版):
    1. 引入研究区边界裁剪优化
    2. 区域统计聚合栅格至矢量
    3. 统计学评估
    """
    print(f"正在读取建筑物矢量数据...")
    gdf = gpd.read_file(vector_path)

    # --- 新增：研究区裁剪逻辑 ---
    if boundary_path and os.path.exists(boundary_path):
        print(f"正在读取边界文件并裁剪矢量: {os.path.basename(boundary_path)}")
        boundary_gdf = gpd.read_file(boundary_path)

        # 确保边界与矢量坐标系一致
        if boundary_gdf.crs != gdf.crs:
            boundary_gdf = boundary_gdf.to_crs(gdf.crs)

        # 执行裁剪
        gdf = gpd.clip(gdf, boundary_gdf)
        print(f"裁剪完成，剩余要素数量: {len(gdf)}")

        if len(gdf) == 0:
            print("警告: 裁剪后要素数量为 0，请检查边界文件与建筑物的重叠情况。")
            return
    # -----------------------

    # 字段标准化
    height_col = 'Height' if 'Height' in gdf.columns else 'height'
    if height_col not in gdf.columns:
        print(f"警告: 找不到 'Height' 字段。当前字段有: {gdf.columns.tolist()}")
        raise ValueError(f"矢量数据中找不到高度字段，请确认字段名")

    with rasterio.open(raster_path) as src:
        # 坐标系统一
        if gdf.crs != src.crs:
            print(f"坐标系转换 (矢量 -> 栅格): {gdf.crs} -> {src.crs}")
            gdf = gdf.to_crs(src.crs)

        nodata = src.nodata if src.nodata is not None else -9999
        extracted_heights = []

        print(f"正在进行空间区域统计采样 (总计 {len(gdf)} 个要素)...")
        for idx, row in gdf.iterrows():
            if idx % 5000 == 0 and idx > 0:
                print(f"  已采样: {idx}")

            geom = row.geometry
            if geom is None or geom.is_empty:
                extracted_heights.append(0.0)
                continue

            try:
                # 采样该多边形覆盖的像素
                out_image, _ = mask(src, [mapping(geom)], crop=True)
                pixels = out_image[0].flatten()

                # 过滤无效像元
                valid_p = pixels[(pixels != nodata) & (~np.isnan(pixels)) & (pixels > 0)]

                if valid_p.size > 0:
                    extracted_heights.append(float(np.mean(valid_p)))
                else:
                    extracted_heights.append(0.0)
            except Exception:
                extracted_heights.append(0.0)

        # 写入结果
        gdf['H_Raster'] = extracted_heights
        gdf['H_Diff'] = gdf[height_col] - gdf['H_Raster']

        # 指标评价
        print("\n" + "=" * 30)
        print("裁剪后研究区一致性评估结果")
        print("=" * 30)
        metrics = calculate_consistency_metrics(gdf[height_col].values, gdf['H_Raster'].values)
        if metrics:
            for k, v in metrics.items():
                print(f"{k}: {v:.4f}")

        # 分层误差分析
        low_rise = gdf[gdf[height_col] <= 10]
        high_rise = gdf[gdf[height_col] > 10]

        m_low = calculate_consistency_metrics(low_rise[height_col].values, low_rise['H_Raster'].values)
        m_high = calculate_consistency_metrics(high_rise[height_col].values, high_rise['H_Raster'].values)

        if m_low: print(f"低层建筑 (<=10m) RMSE: {m_low['RMSE']:.2f}m")
        if m_high: print(f"中高层建筑 (>10m) RMSE: {m_high['RMSE']:.2f}m")

        # 保存结果
        out_dir = os.path.dirname(output_path)
        if out_dir and not os.path.exists(out_dir):
            os.makedirs(out_dir)

        print(f"\n正在保存结果至: {output_path}")
        gdf.to_file(output_path)

    return gdf


if __name__ == "__main__":
    # 配置路径
    V_IN = r"D:\毕业论文\1839_72.5_32.5_73.75_33.75_PK.shp"
    R_IN = r"D:\毕业论文\范围\resuult\fusion_h.tif"
    B_IN = r"D:\毕业论文\范围\Islamabad_20km_boundary.shp"  # 裁剪边界
    V_OUT = r"D:\毕业论文\范围\validated_results\Height_Validation_Clipped.shp"

    if os.path.exists(V_IN) and os.path.exists(R_IN):
        run_height_validation(V_IN, R_IN, B_IN, V_OUT)
    else:
        print("错误: 请检查 V_IN 和 R_IN 路径。")