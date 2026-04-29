import pandas as pd
import numpy as np
import geopandas as gpd
from shapely.geometry import Point

def Get_Facility(facility_type_file,poi_file,facility_poi_file,callback=None):
    '''
    依据表格facility_type中的类型提取poi_file表格中的设施，保存到facility_poi_file
    :param facility_type_file:
    :param poi_file:
    :param facility_poi_file:
    :return:
    '''
    # file_fctype=r'test_data\input\Facility.xlsx'
    fc_df=pd.read_excel(facility_type_file)

    fc_type_code=fc_df['type_en'].values.tolist()
    fc_type_code=np.array(fc_type_code)

    fc_type_list=fc_df['type'].values.tolist()

    # RH_file=r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_RH.xlsx'
    # RH_df=pd.read_excel(poi_file)
    RH_gpd = gpd.read_file(poi_file)
    RH_df = pd.DataFrame(RH_gpd.drop(columns="geometry"))

    copy_list=[]
    type_zh_list=[]

    total_steps = RH_df.shape[0]
    current_step = 0

    for idx in range(0,RH_df.shape[0]):
        row=RH_df.loc[idx]

        if row['source']=='GOOGLE':
            type_list=row['type'].split(';')
            for type_code in type_list:
                indices = np.where(fc_type_code == type_code)[0].tolist()
                if len(indices) > 0:
                    type_zh_list.append(fc_type_list[indices[0]])
                    copy_list.append(idx)
                    break


        else:
            try:
                if row['source']=='OSM':
                    type_list=row['type'].split('.')
                    type_code=type_list[0]+'.'+type_list[1].replace('_',' ')
                else:
                    type_code=row['type'].split('.')[1]
            except:
                print(idx,type_code)

            indices = np.where(fc_type_code == type_code)[0].tolist()
            if len(indices)>0:
                type_zh_list.append(fc_type_list[indices[0]])
                copy_list.append(idx)
                continue

        current_step+=1
        progress = min(100, int((current_step / total_steps) * 100 + 0.5))
        if callback:
            callback(progress)

    facility_df=RH_df.iloc[copy_list].copy()
    facility_df['facility']=type_zh_list

    geometry=[Point(xy) for xy in zip(facility_df['lon'], facility_df['lat'])]
    # file_facility=r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\RH_facility_NPS.xlsx'
    # facility_df.to_excel(facility_poi_file,index=False)
    gdf_facility = gpd.GeoDataFrame(facility_df, geometry=geometry, crs='EPSG:4326')
    gdf_facility.to_file(facility_poi_file)

    # 2. 统计数组中各个值的数量
    value_counts = facility_df['facility'].value_counts()  # 统计各值出现次数
    unique_values = facility_df['facility'].unique()      # 获取唯一值列表

    print("\n值统计结果:")
    print(value_counts)

    print("\n所有唯一值:")
    print(unique_values)

    # 3. 将统计结果转换为DataFrame
    stats_df = value_counts.reset_index()
    stats_df.columns = ['value', 'count']  # 重命名列

    # 确保进度条最终显示为100%
    if callback:
        callback(100)
    # print("\n统计结果DataFrame:")
    # print(stats_df)

# stats_df.to_excel('stats_new.xlsx',index=False)

if __name__=='__main__':
    file_fctype = r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\input\Facility.xlsx'
    RH_file = r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_RH.xlsx'
    file_facility = r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\RH_facility_NPS.xlsx'

    Get_Facility(file_fctype,RH_file,file_facility)