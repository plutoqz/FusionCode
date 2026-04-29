import numpy as np
import cv2
from osgeo import gdal,ogr

gdal.DontUseExceptions()

def GetBuildFx(InputPath,OutPutPath,callback=None):
    # 加载TIF图像
    dataset = gdal.Open(InputPath, gdal.GA_ReadOnly)

    # 获取图像的地理参数
    geotransform = dataset.GetGeoTransform()
    projection = dataset.GetProjection()

    total_steps = 100
    current_step = 0

    # 读取图像数据
    width = dataset.RasterXSize
    height = dataset.RasterYSize
    bands = dataset.RasterCount
    data = np.zeros((height, width, bands), dtype=np.uint8)
    for band in range(bands):
        band_data = dataset.GetRasterBand(band + 1).ReadAsArray()
        data[:, :, band] = band_data

    current_step=20
    progress = min(100, int((current_step / total_steps) * 100 + 0.5))
    if callback:
        callback(progress)

    # 对图像进行处理
    black_pixels = [
        [232, 233, 237],
        [233, 234, 239],
        [233, 233, 239],
        [231, 231, 235],
        [250, 245, 235],
        [253, 249, 239],
        [232, 232, 235]
    ]
    data_reshaped = data.reshape(-1, 3)
    black_array = np.array(black_pixels)
    is_black = np.all(data_reshaped[:, None, :] == black_array[None, :, :], axis=2)
    is_black = np.any(is_black, axis=1)

    data_reshaped[is_black] = [0, 0, 0]
    data_reshaped[~is_black] = [255, 255, 255]

    data = data_reshaped.reshape(height, width, bands)

    # for i in range(height):
    #     for j in range(width):
    #         rgb = data[i, j, :3]
    #         if rgb[0] == 232 and rgb[1] == 233 and rgb[2] == 237:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 233 and rgb[1] == 234 and rgb[2] == 239:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 233 and rgb[1] == 233 and rgb[2] == 239:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 231 and rgb[1] == 231 and rgb[2] == 235:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 250 and rgb[1] == 245 and rgb[2] == 235:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 253 and rgb[1] == 249 and rgb[2] == 239:
    #             data[i, j, :] = [0,0,0]
    #         elif rgb[0] == 232 and rgb[1] == 232 and rgb[2] == 235:
    #             data[i, j, :] = [0,0,0]
    #         else:
    #             data[i, j, :] = [255,255,255]

    # 创建输出图像
    outputif_path = OutPutPath.split('.')[0] + '.tif'
    driver = gdal.GetDriverByName('GTiff')
    output_dataset = driver.Create(outputif_path, width, height, bands, gdal.GDT_Byte)
    output_dataset.SetGeoTransform(geotransform)
    output_dataset.SetProjection(projection)

    # 将处理后的数据写入输出图像
    for band in range(bands):
        output_dataset.GetRasterBand(band + 1).WriteArray(data[:, :, band])

    # 关闭数据集
    dataset = None
    output_dataset = None

    input_tif = outputif_path
    output_shapefile = OutPutPath

    # 打开tif文件
    dataset = gdal.Open(input_tif)

    # 获取图像的地理参数
    geotransform = dataset.GetGeoTransform()
    projection = dataset.GetProjection()

    # 读取tif文件的黑色部分并转换为面矢量
    band = dataset.GetRasterBand(1)
    mask = band.ReadAsArray()

    # 创建输出矢量文件
    driver = ogr.GetDriverByName('ESRI Shapefile')
    output_ds = driver.CreateDataSource(output_shapefile)

    # 创建图层
    output_layer = output_ds.CreateLayer('polygon', geom_type=ogr.wkbPolygon, srs=ogr.osr.SpatialReference(projection))

    # 定义要素字段
    field_defn = ogr.FieldDefn('id', ogr.OFTInteger)
    output_layer.CreateField(field_defn)

    # 使用Polygonize算法将黑色像素合并为多边形
    gdal.Polygonize(band, None, output_layer, 0, [], callback=None)

    current_step = 70
    progress = min(100, int((current_step / total_steps) * 100 + 0.5))
    if callback:
        callback(progress)

    # 对生成的面矢量进行简化并删除id不为0的要素
    simplification_distance = 1   # 简化距离，根据需要进行调整
    for feature in output_layer:
        geometry = feature.GetGeometryRef()
        simplified_geometry = geometry.Simplify(simplification_distance)
        feature.SetGeometry(simplified_geometry)

        # 获取id字段的值
        id_value = feature.GetField('id')

        # 如果id不为0，则删除要素
        if id_value != 0:
            output_layer.DeleteFeature(feature.GetFID())

        output_layer.SetFeature(feature)

    # 保存并关闭数据源
    output_ds = None
    dataset = None

    # 确保进度条最终显示为100%
    if callback:
        callback(100)


# # 加载TIF图像
# img_path =  r'E:\Document-wl\projectfile\Pro1\code\learn-pyqgis-master\Lesson-6\resources\巴基斯坦Balochistan谷歌地图_无标签12152127.tif'
# dataset = gdal.Open(img_path, gdal.GA_ReadOnly)
#
# # 获取图像的地理参数
# geotransform = dataset.GetGeoTransform()
# projection = dataset.GetProjection()
#
# # 读取图像数据
# width = dataset.RasterXSize
# height = dataset.RasterYSize
# bands = dataset.RasterCount
# data = np.zeros((height, width, bands), dtype=np.uint8)
# for band in range(bands):
#     band_data = dataset.GetRasterBand(band + 1).ReadAsArray()
#     data[:, :, band] = band_data
#
# # 对图像进行处理
# for i in range(height):
#     for j in range(width):
#         rgb = data[i, j, :3]
#         if rgb[0] == 232 and rgb[1] == 233 and rgb[2] == 237:
#             data[i, j, :] = [0,0,0 ]
#         else:
#             data[i, j, :] = [255,255,255 ]

# # 创建输出图像
# output_path = '建筑.tif'
# driver = gdal.GetDriverByName('GTiff')
# output_dataset = driver.Create(output_path, width, height, bands, gdal.GDT_Byte)
# output_dataset.SetGeoTransform(geotransform)
# output_dataset.SetProjection(projection)
#
# # 将处理后的数据写入输出图像
# for band in range(bands):
#     output_dataset.GetRasterBand(band + 1).WriteArray(data[:, :, band])
#
# # 关闭数据集
# dataset = None
# output_dataset = None
#
# input_tif = '建筑.tif'
# output_shapefile = '巴建筑output_.shp'
#
# # 打开tif文件
# dataset = gdal.Open(input_tif)
#
# # 获取图像的地理参数
# geotransform = dataset.GetGeoTransform()
# projection = dataset.GetProjection()
#
# # 读取tif文件的黑色部分并转换为面矢量
# band = dataset.GetRasterBand(1)
# mask = band.ReadAsArray()
#
# # 创建输出矢量文件
# driver = ogr.GetDriverByName('ESRI Shapefile')
# output_ds = driver.CreateDataSource(output_shapefile)
#
# # 创建图层
# output_layer = output_ds.CreateLayer('polygon', geom_type=ogr.wkbPolygon, srs=ogr.osr.SpatialReference(projection))
#
# # 定义要素字段
# field_defn = ogr.FieldDefn('id', ogr.OFTInteger)
# output_layer.CreateField(field_defn)
#
# # 使用Polygonize算法将黑色像素合并为多边形
# gdal.Polygonize(band, None, output_layer, 0, [], callback=None)
#
# # 对生成的面矢量进行简化并删除id不为0的要素
# simplification_distance = 2  # 简化距离，根据需要进行调整
# for feature in output_layer:
#     geometry = feature.GetGeometryRef()
#     simplified_geometry = geometry.Simplify(simplification_distance)
#     feature.SetGeometry(simplified_geometry)
#
#     # 获取id字段的值
#     id_value = feature.GetField('id')
#
#     # 如果id不为0，则删除要素
#     if id_value != 0:
#         output_layer.DeleteFeature(feature.GetFID())
#
#     output_layer.SetFeature(feature)
#
# # 保存并关闭数据源
# output_ds = None
# dataset = None