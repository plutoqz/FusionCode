import pandas as pd
import numpy as np
import geohash
import geopandas as gpd
from shapely.geometry import Point

# 查询当前文件和剩余文件的匹配项
def PiPei(file_list,file_pipei_save,file_RH_save,callback=None):

    df_GNG = pd.read_excel(file_list[0])
    df_Google = pd.read_excel(file_list[1])
    df_OSM = pd.read_excel(file_list[2])

    GNG_hash=df_GNG['GeoHash'].values
    Google_hash=df_Google['GeoHash'].values
    OSM_hash=df_OSM['GeoHash'].values

    # 存储匹配点
    df_rslt=pd.DataFrame(columns=df_GNG.columns)
    rslt_num=0   #结果计数
    PipeiPOINum=[]  #标记匹配的POI
    PoiNum=1

    # 存储融合后点，Google>osm>gns
    df_RH=pd.DataFrame(columns=df_GNG.columns)
    RH_rslt_num=0

    # 是否已经找到了匹配点
    Is_In_File_GNG = [0] * df_GNG.shape[0]
    Is_In_File_OSM = [0] * df_OSM.shape[0]

    total_steps = df_Google.shape[0] + df_GNG.shape[0]
    current_step = 0

    # 第一次循环从google文件开始，循环第文件的所有点
    # 查询在该点周围的 其余两个文件里的点
    # 判断周围点的类型是否与当前点相同 若该点类型为空，大类为空，则不判断label
    # 判断类型相同点 ‘Name’是否相似
    for i in range(df_Google.shape[0]):
        Is_PIPEI=False
        neighbors_hash=geohash.neighbors(Google_hash[i])
        POI_Label=df_Google.loc[i,'label']
        POI_Class=df_Google.loc[i,'class']
        POI_Name=df_Google.loc[i,'name']

        # 保存空间和类型都相似的点索引
        Is_space_type_GNG_idx=[]
        Is_space_type_OSM_idx=[]
        # 查找其余文件中的邻近点
        for hash in neighbors_hash:
            GNG_neibor_idx=np.where(GNG_hash==hash)[0]
            for idx in GNG_neibor_idx:
                if Is_In_File_GNG[idx]==1:
                    continue
                # google的label为空时，可与所有label匹配
                if type(POI_Label)==float and type(POI_Class)==float:
                    Is_space_type_GNG_idx.append(idx)
                    continue
                Label=str(df_GNG.loc[idx,'label'])
                Class=df_GNG.loc[idx,'class']
                if Is_same_type_Google(POI_Label,POI_Class,Label,Class):
                    Is_space_type_GNG_idx.append(idx)

            OSM_neibor_idx=np.where(OSM_hash==hash)[0]
            for idx in OSM_neibor_idx:
                if Is_In_File_OSM[idx]==1:
                    continue
                if type(POI_Label) == float and type(POI_Class) == float:
                    Is_space_type_OSM_idx.append(idx)
                    continue
                Label=str(df_OSM.loc[idx,'label'])
                Class=df_OSM.loc[idx,'class']
                if Is_same_type_Google(POI_Label,POI_Class,Label,Class):
                    Is_space_type_OSM_idx.append(idx)

        # 计算GNG和Google名称相似度
        for idx in Is_space_type_GNG_idx:
            name_neibor=df_GNG.loc[idx,'name']
            alter_name_neibor=df_GNG.loc[idx,'alternatenames']
            if type(alter_name_neibor)!=float:
                name_list=alter_name_neibor.split(',')
            else:
                name_list=[]
            name_list.append(name_neibor)
            for name in name_list:
                if Is_Same_Name(POI_Name,name):
                    df_rslt.loc[rslt_num]=df_GNG.iloc[idx]
                    rslt_num+=1
                    Is_In_File_GNG[idx]=1
                    PipeiPOINum.append(PoiNum)
                    Is_PIPEI=True
                    break
        # 计算OSM和Google名称相似度
        for idx in Is_space_type_OSM_idx:
            name_neibor=df_OSM.loc[idx,'name']
            alter_name_neibor=df_OSM.loc[idx,'alternatenames']
            if type(alter_name_neibor)!=float:
                name_list=alter_name_neibor.split(',')
            else:
                name_list=[]
            name_list.append(name_neibor)
            for name in name_list:
                if Is_Same_Name(POI_Name,name):
                    df_rslt.loc[rslt_num]=df_OSM.iloc[idx]
                    rslt_num += 1
                    Is_In_File_OSM[idx]=1
                    PipeiPOINum.append(PoiNum)
                    Is_PIPEI = True
                    break

        if Is_PIPEI:
            df_rslt.loc[rslt_num]=df_Google.iloc[i]
            rslt_num+=1
            PipeiPOINum.append(PoiNum)
            PoiNum+=1

        current_step += 1
        # 使用更精确的进度计算方式
        progress = min(100, int((current_step / total_steps) * 100 + 0.5))
        if callback:
            callback(progress)

    # 第二次循环从gng文件开始，匹配OSM里的点
    for i in range(df_GNG.shape[0]):
        if Is_In_File_GNG[i]==1:
            continue
        Is_PIPEI = False
        neighbors_hash = geohash.neighbors(GNG_hash[i])
        POI_Label = df_GNG.loc[i, 'label']
        POI_Class = df_GNG.loc[i, 'class']
        POI_Name = df_GNG.loc[i, 'name']
        if type(df_GNG.loc[i,'alternatenames'])!=float:
            POI_Name=POI_Name+','+df_GNG.loc[i,'alternatenames']

        # 保存空间和类型都相似的点索引
        Is_space_type_OSM_idx = []
        # 查找其余文件中的邻近点
        for hash in neighbors_hash:
            OSM_neibor_idx = np.where(OSM_hash == hash)[0]
            for idx in OSM_neibor_idx:
                if Is_In_File_OSM[idx] == 1:
                    continue
                if type(POI_Label) == float and type(POI_Class) == float:
                    Is_space_type_OSM_idx.append(idx)
                    continue
                Label = df_OSM.loc[idx, 'label']
                Class = df_OSM.loc[idx, 'class']
                if Is_same_type(POI_Label, POI_Class, Label, Class):
                    Is_space_type_OSM_idx.append(idx)

        # 计算OSM和GNG名称相似度
        POI_Name_list=POI_Name.split(',')
        for idx in Is_space_type_OSM_idx:
            name_neibor=df_OSM.loc[idx,'name']
            alter_name_neibor=df_OSM.loc[idx,'alternatenames']
            if type(alter_name_neibor)!=float:
                name_list=alter_name_neibor.split(',')
            else:
                name_list=[]
            name_list.append(name_neibor)
            for name in name_list:
                for POI_Name in POI_Name_list:
                    if Is_Same_Name(POI_Name,name):
                        df_rslt.loc[rslt_num]=df_OSM.iloc[idx]
                        rslt_num += 1
                        Is_In_File_GNG[i]=1
                        PipeiPOINum.append(PoiNum)
                        Is_PIPEI = True
                        break

        if Is_PIPEI:
            df_rslt.loc[rslt_num]=df_GNG.iloc[i]
            rslt_num+=1
            PipeiPOINum.append(PoiNum)
            PoiNum+=1

        current_step += 1
        # 使用更精确的进度计算方式
        progress = min(100, int((current_step / total_steps) * 100 + 0.5))
        if callback:
            callback(progress)

    df_Google.drop(columns='dem', axis=1, inplace=True)
    for idx,row in df_OSM.iterrows():
        if Is_In_File_OSM[idx]==0:
            df_RH.loc[RH_rslt_num]=row
            RH_rslt_num+=1
    for idx,row in df_GNG.iterrows():
        if Is_In_File_GNG[idx]==0:
            df_RH.loc[RH_rslt_num]=row
            RH_rslt_num+=1
    df_RH=pd.concat([df_RH,df_Google],ignore_index=True)

    try:
        df_rslt.insert(loc=1, column='same_poi_idx', value=PipeiPOINum)
    except:
        print('False')

    # df_rslt.to_excel(file_pipei_save,index=False)
    # df_RH.to_excel(file_RH_save,index=False)

    geometry=[Point(xy) for xy in zip(df_RH['lon'], df_RH['lat'])]
    gdf_RH=gpd.GeoDataFrame(df_RH,geometry=geometry,crs='EPSG:4326')

    geometry = [Point(xy) for xy in zip(df_rslt['lon'], df_rslt['lat'])]
    gdf_pipei=gpd.GeoDataFrame(df_rslt,geometry=geometry,crs='EPSG:4326')

    gdf_RH.to_file(file_RH_save)
    gdf_pipei.to_file(file_pipei_save)

    print('原点数据个数GNG、OSM、Google:',df_GNG.shape[0],df_OSM.shape[0],df_Google.shape[0])
    print('原点数据总数:',df_GNG.shape[0]+df_OSM.shape[0]+df_Google.shape[0])
    print('匹配点数，点对:',df_rslt.shape[0],PipeiPOINum[-1])
    print('融合后点数:',df_RH.shape[0])

    # 确保进度条最终显示为100%
    if callback:
        callback(100)



'''查找匹配点'''
# 判断当前邻近点的类型是否与待匹配点一致
def Is_same_type(label_poi,class_poi,label_neibor,class_neibor):
    if label_poi==label_neibor:
        return True
    if class_poi==label_poi:
        if class_neibor==class_poi:
            return True
    if label_neibor==class_neibor:
        if class_neibor==class_poi:
            return True
    return False

# 判断当前邻近点的类型是否与待匹配google点一致
def Is_same_type_Google(label_google_list,class_google_list,label_neibor,class_neibor):
    # label_google_list=label_google_list.split(';')
    # class_google_list=class_google_list.split(';')
    if label_neibor in label_google_list:
        return True
    if type(class_google_list)==float or type(class_neibor)==float:
        return False
    if class_neibor in class_google_list:
        if class_neibor in label_google_list:
            return True
        if label_neibor==class_neibor:
            return True
    return False

# 编辑距离算法
def edit_distance(str1, str2):
    """
    计算两个字符串之间的编辑距离（Levenshtein 距离）
    :param str1: 第一个字符串
    :param str2: 第二个字符串
    :return: 编辑距离
    """
    # 获取字符串长度
    m, n = len(str1), len(str2)

    # 创建一个 (m+1) x (n+1) 的二维数组，用于存储子问题结果
    dp = [[0] * (n + 1) for _ in range(m + 1)]

    # 初始化边界条件：一个字符串为空时，编辑距离为另一个字符串的长度
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j

    # 填充 DP 表
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if str1[i - 1] == str2[j - 1]:  # 字符相等，无需操作
                dp[i][j] = dp[i - 1][j - 1]
            else:
                # 计算插入、删除、替换操作的最小值
                dp[i][j] = min(
                    dp[i - 1][j],    # 删除
                    dp[i][j - 1],    # 插入
                    dp[i - 1][j - 1] # 替换
                ) + 1

    # 返回编辑距离
    return dp[m][n]

# 把字符映射为发音字符
def Soundex(word):
    """
    计算字符串的 Soundex 编码
    :param word: 输入的字符串
    :return: Soundex 编码
    """
    # 字母到数字的映射
    soundex_map = {
        'a': '0', 'b': '1', 'c': '2', 'd': '3', 'e': '0', 'f': '1', 'g': '2', 'h': '3', 'i': '0', 'j': '1', 'k': '2',
        'l': '4', 'm': '5', 'n': '5', 'o': '0', 'p': '1', 'q': '2', 'r': '6', 's': '2', 't': '3', 'u': '0', 'v': '1',
        'w': '2', 'x': '3', 'y': '0', 'z': '2'
    }

    # 转小写并去掉非字母字符
    word = word.lower()

    # 获取首字母并开始构建 Soundex 编码
    soundex_code = word[0].upper()  # 保留首字母的大写
    prev_digit = soundex_map[word[0]]

    for char in word[1:]:
        digit = soundex_map.get(char, '')
        if digit != prev_digit and digit != '0':  # 跳过重复的数字和 '0'（元音字母）
            soundex_code += digit
        prev_digit = digit

    # 补充到4位，不足则用0填充
    soundex_code = soundex_code[:4].ljust(4, '0')

    return soundex_code

# 对比名称语音相似度
def Compare_Soudex(POIName,NerborName):
    alpha_list = 'qazwsxedcrfvtgbyhnujmikolp'
    WordList_1=POIName.split(' ')
    WordList_2=NerborName.split(' ')

    POIName_WordList=[]
    for word in WordList_1:
        word=word.lower()
        is_word=True
        for zm in word:
            if zm not in alpha_list:
                is_word=False
                break
        if is_word:
            POIName_WordList.append(word)

    NerborName_WordList=[]
    for word in WordList_2:
        word=word.lower()
        is_word=True
        for zm in word:
            if zm not in alpha_list:
                is_word=False
                break
        if is_word:
            NerborName_WordList.append(word)

    Same_Word_Num=0
    for NerborName_Word in NerborName_WordList:
        if NerborName_Word == '':
              continue
        for POIName_Word in POIName_WordList:
            if POIName_Word=='':
                continue
            if Soundex(NerborName_Word)==Soundex(POIName_Word):
                Same_Word_Num+=1
                break

    # for i in range(len(NerborName_WordList)):
    #     for j in range(len(POIName_WordList)):
    #         if Soundex(NerborName_WordList[i])==Soundex(POIName_WordList[j]):
    #             Same_Word_Num+=1
    #             break

    MinNum=min(len(POIName_WordList),len(NerborName_WordList))
    if MinNum>0 and Same_Word_Num/MinNum>=0.5:
        return True
    return False

# 名称是否匹配
def Is_Same_Name(POIName,NeiborName):
    LevenshteinDis=edit_distance(POIName,NeiborName)
    NameLength=max(len(POIName),len(NeiborName))
    # 编辑距离阈值，可设定
    if LevenshteinDis/NameLength<=0.35:
        return True
    if Compare_Soudex(POIName,NeiborName):
        print(POIName,',,',NeiborName)
        return True
    return False

if __name__ == '__main__':
    GNG_file=r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_GNG.xlsx'
    osm_tabel_file = r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_OSM.xlsx'
    Google_table_file = r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_Google.xlsx'

    file_list=[GNG_file,Google_table_file,osm_tabel_file]
    file_pipei_rslt=r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_PIPEI.shp' # 保存匹配结果
    file_rh_rslt=r'E:\Document-wl\projectfile\pro2\RH_POI_END\test_data\output\NPS_RH.shp'  # 保存融合后结果

    PiPei(file_list,file_pipei_rslt,file_rh_rslt)