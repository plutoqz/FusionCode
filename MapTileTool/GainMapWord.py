from osgeo import gdal
from paddleocr import PaddleOCR
import osgeo.osr as osr
import os
import shapefile
import shutil
from pathlib import Path


# 获取tif的范围,像元宽度和长度

def get_tif_extent(path):
    ds = gdal.Open(path)
    adfGeoTransform = ds.GetGeoTransform()  # 获取仿射矩阵信息
    minx = adfGeoTransform[0]
    maxy = adfGeoTransform[3]
    maxx = minx + adfGeoTransform[1] * ds.RasterXSize
    miny = maxy + adfGeoTransform[5] * ds.RasterYSize

    return [minx, miny, maxx, maxy, adfGeoTransform[1], adfGeoTransform[5]]  # adfGeoTransform[5]为负


# 使用PaddleOCR识别文本
def recognize_label_by_ocr(tif_path, lange):
    ocr = PaddleOCR(use_angle_cls=True, lang=lange)
    data = ocr.ocr(tif_path, cls=True)  # 识别图片中的文本
    return data


#  中间点的像素坐标
def getcentrepix(xmin, xmax, ymin, ymax):
    cen_x = (xmin + xmax) / 2
    cen_y = (ymin + ymax) / 2
    return cen_x, cen_y


# 中间点的经纬度
def getcentrelon(tifrange, pixx, pixy):
    lon = tifrange[0] + pixx * tifrange[4]
    lat = tifrange[3] + pixy * tifrange[5]
    return lon, lat

# 将识别结果放入txt
def totxt(ocresult, tifrange, txtpath):
    fw = open(txtpath, 'w', encoding='utf=8')
    fw.write('label' + ',' + 'lon' + ',' + 'lat' + '\n')
    print(ocresult)
    endnum = len(ocresult[0])
    for i in range(0, endnum):
        x_, y_ = getcentrepix(ocresult[0][i][0][0][0], ocresult[0][i][0][2][0], ocresult[0][i][0][3][1],
                              ocresult[0][i][0][1][1])
        lon, lat = getcentrelon(tifrange, x_, y_)
        fw.write(ocresult[0][i][1][0])
        fw.write(',')
        fw.write(str(lon) + ',' + str(lat) + '\n')
    fw.close()

# 将识别结果放入txt和shp
def toTxtAndShp(ocresult, tifrange, rsltpathos):
    txtpath = rsltpathos + 'pinjie_rslt.txt'
    fw = open(txtpath, 'w', encoding='utf=8')
    fw.write('label' + ',' + 'lon' + ',' + 'lat' + '\n')

    shppath =rsltpathos + 'pinjie_rslt.shp'
    file = shapefile.Writer(shppath, encoding='utf-8')
    file.field('Lon')
    file.field('Lat')
    file.field('Label')

    endnum = len(ocresult[0])
    for i in range(0, endnum):
        x_, y_ = getcentrepix(ocresult[0][i][0][0][0], ocresult[0][i][0][2][0], ocresult[0][i][0][3][1],
                              ocresult[0][i][0][1][1])
        lon, lat = getcentrelon(tifrange, x_, y_)

        fw.write(ocresult[0][i][1][0])
        fw.write(',')
        fw.write(str(lon) + ',' + str(lat) + '\n')

        file.point(lon, lat)
        file.record(str(lon), str(lat), ocresult[0][i][1][0])
    fw.close()
    file.close()
    # 定义投影
    proj = osr.SpatialReference()
    proj.ImportFromEPSG(4326)  # 4326-GCS_WGS_1984; 4490- GCS_China_Geodetic_Coordinate_System_2000
    wkt = proj.ExportToWkt()
    # 写入投影
    f = open(shppath.replace(".shp", ".prj"), 'w')
    f.write(wkt)  # 写入投影信息
    f.close()  # 关闭操作流
    print("txt和shp输出完成")

def toShp(pathin, pathout, lang, callback=None):
    tifrange = get_tif_extent(pathin)
    ocrslt = recognize_label_by_ocr(pathin, lang)

    file = shapefile.Writer(pathout, encoding='utf-8')
    file.field('Lon')
    file.field('Lat')
    file.field('Label')

    endnum = len(ocrslt[0])

    total_steps=endnum*2
    current_step=endnum

    for i in range(0, endnum):
        x_, y_ = getcentrepix(ocrslt[0][i][0][0][0], ocrslt[0][i][0][2][0], ocrslt[0][i][0][3][1],
                              ocrslt[0][i][0][1][1])
        lon, lat = getcentrelon(tifrange, x_, y_)
        file.point(lon, lat)
        file.record(str(lon), str(lat), ocrslt[0][i][1][0])

        current_step += 1
        progress = min(100, int((current_step / total_steps) * 100 + 0.5))
        if callback:
            callback(progress)

    file.close()
    # 定义投影
    proj = osr.SpatialReference()
    proj.ImportFromEPSG(4326)  # 4326-GCS_WGS_1984; 4490- GCS_China_Geodetic_Coordinate_System_2000
    wkt = proj.ExportToWkt()
    # 写入投影
    f = open(pathout.replace(".shp", ".prj"), 'w')
    f.write(wkt)  # 写入投影信息
    f.close()  # 关闭操作流

    current_dir = Path(__file__).parent
    cpg_file = os.path.join(current_dir, "pingjie_2.cpg")
    name,end=pathout.rsplit('.',1)
    dst=name+'.cpg'
    shutil.copy2(cpg_file, dst)

    # 确保进度条最终显示为100%
    if callback:
        callback(100)

    print("识别完成")



if __name__ == '__main__':
    path = "E:\Document-wl\projectfile\Pro1\code\QGISProject\resource\pinjie_rslt.tif"
    # print(get_tif_extent(path))
    print(path.replace('\\', '/'))


