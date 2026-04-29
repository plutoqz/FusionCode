# Building Matching and Cascade Fusion Workflow, Road-Side Rules v1

本文档整理当前试验区已经跑通的完整流程、关键代码、结果目录和论文写作口径。当前推荐版本为 `roadrules_v1`：C++ 负责高效匹配，Python 负责跨道路疑似匹配诊断和级联融合。

## 1. 当前结论

当前试验区的三源建筑物匹配与融合流程已经跑通：

```text
MS + GG 匹配
-> MS-GG 跨道路疑似匹配诊断
-> MS+GG 级联融合为 GGMS 中间层
-> OSM + GGMS 匹配
-> OSM-GGMS 跨道路疑似匹配诊断
-> OSM>GG>MS 三源最终融合
```

最终结果目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1
```

最终可视化文件：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1\cascade_fusion_prototype.gpkg
```

主要图层：

```text
final_fused_buildings
road_conflict_members
suppressed_unmatched_overlap
```

注意：`road_conflict_members` 是最后一阶段 `OSM-GGMS` 的道路疑似异常成员。完整两阶段道路诊断汇总见：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\fullflow_road_side_rules_v1
```

## 2. 关键代码

### C++ 匹配框架

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\src\main.cpp
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\src\command_line_parser.cpp
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\include\command_line_parser.h
```

本次使用的 C++ 功能：

```text
--id1 / --id2
导出源数据稳定 ID，便于解释“谁和谁匹配”。

--stage-1to1
启用分级 1:1 预匹配。

--stage-fan-aware
启用 fan-aware 规则，避免把明显 1:N / N:1 关系误拆成 1:1。

-t 8
使用多线程。
```

当前不推荐把 C++ 内置 `--roads` 结果作为论文主结果。原因是：你人工检查过并认可的是 Python `road_side_rules_v1` 版本，C++ 道路模块是后续工程化移植版本，两者不是完全等价。

### Python 道路诊断

推荐使用：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\scripts\extract_road_anomalies_side_rules.py
```

该脚本是当前论文主用道路规则版本，输出：

```text
road_side_rule_cases.csv
road_side_rule_summary.csv
cases_gis\road_side_rule_cases.gpkg
```

### Python 级联融合

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\scripts\cascade_fusion_prototype.py
```

该脚本负责：

```text
1. 根据 C++ 匹配组选择融合几何。
2. 按 OSM>GG>MS 信任链融合属性。
3. 对未匹配但与已保留对象重叠的残差建筑进行抑制。
4. 保留道路疑似异常诊断字段和诊断图层，但不直接删除、不拆分、不改变融合几何选择。
```

### 完整复现脚本

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\scripts\run_fullflow_roadrules_v1.ps1
```

## 3. 输入数据

原始数据：

```text
OSM 建筑：
D:\毕业论文\范围\osm_clip.shp

Google 建筑：
D:\毕业论文\范围\gg_clip.shp

Microsoft 建筑：
D:\毕业论文\范围\ms_clip.shp

OSM 道路：
D:\毕业论文\范围\osm_road1.shp
```

当前流程使用的目标坐标系：

```text
EPSG:32643
```

已经整理好的 C++ 输入目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\input\ms_gg_ready
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\input\osm_ms_ready
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\input\osm_ggms_roadrules_v1
```

字段说明：

```text
OSM 稳定 ID：osm_id
GG 稳定 ID：full_plus_
MS 稳定 ID：FID_1
GGMS 中间层稳定 ID：fusion_id
```

## 4. 方法流程

### 4.1 数据预处理

对输入建筑物数据进行坐标统一、几何修复和多部件拆分：

```text
1. 统一投影到 EPSG:32643。
2. 对无效几何进行 make_valid 修复。
3. 对 MultiPolygon 进行 explode 拆分。
4. 保留 Polygon/MultiPolygon 类型。
5. 以固定命名规则写入 C++ input 目录。
```

这样做的目的是降低几何布尔运算错误，保证 C++ 匹配、Python 道路诊断和最终 GIS 输出处于同一坐标空间。

### 4.2 分级 1:1 预匹配

在进入复杂 N:M 树约束求解前，先锁定高置信 1:1 关系。当前使用的核心条件包括：

```text
mutual best
strict_score 达标
双侧 coverage 达标
area_ratio / area_similarity 达标
fan_degree_set1 <= 1
fan_degree_set2 <= 1
```

其中 fan-aware 规则用于避免一个对象周围存在多个明显候选时，过早把关系锁成 1:1。这样可以把简单、稳定的 1:1 关系提前剥离，把复杂关系留给后续 N:M 匹配。

论文表述建议：

```text
针对大规模建筑物匹配中大量简单一一对应关系与少量复杂多对多关系并存的特点，本文在树约束匹配框架前引入分级预匹配策略。该策略优先识别双向最优且几何覆盖关系稳定的 1:1 候选，并通过 fan-aware 约束避免将潜在 1:N 或 N:1 关系误拆为单一 1:1 匹配。预匹配结果被锁定后，剩余对象继续进入树约束 N:M 求解，从而在保持复杂关系表达能力的同时降低后续求解规模。
```

### 4.3 树约束 N:M 匹配

预匹配后，剩余建筑物继续使用 TreeConstrPolyMatching 的树约束 N:M 匹配框架。该框架将空间相交关系组织为连通组件和树结构，在组件内部求解 1:1、1:N、M:N 关系。

本研究中 C++ 匹配框架主要承担：

```text
1. 高效计算大规模候选空间。
2. 输出 N:M 匹配关系表。
3. 保留源数据稳定 ID。
4. 为后续道路诊断和融合提供匹配组。
```

### 4.4 跨道路疑似匹配诊断

道路诊断使用脚本：

```text
extract_road_anomalies_side_rules.py
```

该模块不是检测“建筑物压盖道路”，而是检测“匹配关系是否跨越道路阻隔”。因此建议论文中称为：

```text
基于道路阻隔关系的疑似错误匹配诊断
```

或：

```text
跨道路匹配异常识别
```

规则分三类：

```text
1:1：
两个匹配建筑代表点连线穿过道路，并且两个代表点位于道路两侧。

1:N / N:1：
道路穿过 1 侧建筑的内部核心区域，同时 N 侧建筑的最小生成树边穿过该道路，且 N 侧质心被道路分布到两侧。

M:N：
分别检查两侧建筑群的最小生成树。如果某一侧或两侧的组内连接关系被道路切断，并且质心在道路两侧分布，则标记为疑似跨道路匹配。
```

当前参数：

```text
road_file = D:\毕业论文\范围\osm_road1.shp
target_crs = EPSG:32643
one_side_inset = 2.0
min_inside_length = 3.0
min_edge_length = 1.0
min_angle = 25.0
endpoint_margin = 0.5
min_side_dist = 2.0
max_road_dist = 80.0
```

重要口径：

```text
道路异常只作为疑似错误匹配诊断，不直接删除建筑物，不强制拆分匹配组，也不改变最终融合几何。最终是否修正可作为人工检查、质量控制或后续规则优化依据。
```

### 4.5 级联融合

当前采用两阶段级联融合：

```text
第一阶段：MS + GG -> GGMS
第二阶段：OSM + GGMS -> OSM-GG-MS
```

原因：

```text
1. MS 和 GG 都是大规模自动提取数据，优先在低信任源之间进行融合，可以减少第二阶段候选规模。
2. OSM 通常具有更高的人工编辑可靠性，因此在最终融合阶段作为最高信任源。
3. 级联方式更符合 OSM>GG>MS 的源数据信任链。
```

属性融合规则：

```text
信任链：OSM > GG > MS
文本类属性：优先使用高信任源的非空字段。
高度/层数字段：当前取可用值中的较大值，同时记录来源。
置信度字段：取均值作为辅助字段。
```

几何融合规则：

```text
1:1：
保留更高信任源几何。若 OSM 与 GGMS 匹配，则保留 OSM。

1:N / N:1 / M:N：
保留更细的一侧。判断顺序为：
1. 成员数量更多的一侧。
2. 若数量相同，保留平均面积更小的一侧。
3. 若仍无法区分，使用 detail_preference。

未匹配：
默认保留，但进入残差重叠检查。
```

未匹配残差重叠抑制：

```text
仅针对未匹配保留对象。
若其与已保留匹配对象发生明显重叠，则抑制低优先级残差对象。
当前阈值：
residual_overlap_area = 6.0
residual_overlap_cover = 0.15
```

## 5. 当前结果

### 5.1 第一阶段 MS-GG 道路诊断

目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\ms_gg_ready_lambda30_road_side_rules_v1
```

统计：

```text
评估 1:1：31030
评估 1:N/N:1：25995
评估 M:N：1669

总异常：151
1:1 异常：1
1:N/N:1 异常：128
M:N 异常：22
```

细分：

```text
1to1_opposite_sides：1
1toN_one_inside_many_opposite_sides：128
MtoN_both_sides_opposite：7
MtoN_set1_opposite_only：2
MtoN_set2_opposite_only：13
```

### 5.2 第二阶段 OSM-GGMS 道路诊断

目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\osm_ggms_roadrules_v1_lambda30_road_side_rules_v1
```

统计：

```text
评估 1:1：6075
评估 1:N/N:1：3316
评估 M:N：309

总异常：14
1:1 异常：1
1:N/N:1 异常：10
M:N 异常：4
```

细分：

```text
1to1_opposite_sides：1
1toN_one_inside_many_opposite_sides：10
MtoN_both_sides_opposite：1
MtoN_set1_opposite_only：1
MtoN_set2_opposite_only：1
```

### 5.3 两阶段道路诊断汇总

目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\fullflow_road_side_rules_v1
```

统计：

```text
阶段性跨道路疑似异常总数：165
1:1 异常：2
1:N/N:1 异常：138
M:N 异常：25
```

论文口径建议：

```text
在两个级联匹配阶段中，本文共识别出 165 个阶段性跨道路疑似匹配关系。其中 1:N/N:1 类异常占主导，说明道路阻隔问题主要发生在建筑物聚合与拆分关系中，而非简单的一一匹配关系。
```

注意：`165` 是两个级联阶段累计发现的阶段性异常关系，不应直接写成最终图层中存在 165 个独立错误对象。

### 5.4 最终三源融合结果

目录：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1
```

统计：

```text
输入匹配组：256387
抑制前融合要素：263798
最终融合建筑：263233
第二阶段道路疑似异常成员：320
第二阶段道路疑似异常组：14
被抑制的未匹配重叠残差：565
```

几何选择策略统计：

```text
1:1 保留 OSM：6075
多对象关系保留 GGMS：3079
多对象关系保留 OSM：333
数量相同但保留平均面积更小的 GGMS：56
数量相同但保留平均面积更小的 OSM：91
未匹配保留 OSM：744
未匹配保留 GGMS：245943
```

## 6. 论文方法写法建议

### 6.1 方法总述

可写为：

```text
本文面向多源建筑物数据融合任务，在树约束多边形匹配框架的基础上，构建了面向应用的级联匹配与融合流程。首先，针对大规模建筑物数据中大量明确一一对应关系，设计基于双向最优、覆盖度、面积一致性和 fan-aware 约束的分级 1:1 预匹配策略，以降低复杂 N:M 求解规模。其次，针对建筑物匹配中容易出现的跨道路错误关联，提出基于道路阻隔关系的疑似错误匹配诊断方法，分别对 1:1、1:N/N:1 和 M:N 关系建立道路侧向分布判定规则。最后，结合 OSM>GG>MS 的数据源信任链，构建级联融合策略，实现属性优先级融合、复杂匹配关系中细粒度几何保留，以及未匹配残差重叠抑制。
```

### 6.2 创新点表述

建议写成三个层次：

```text
1. 面向大规模建筑物融合的分级匹配策略。
通过高置信 1:1 预匹配与树约束 N:M 匹配结合，在保持复杂匹配表达能力的同时降低后续求解规模。

2. 基于道路阻隔关系的跨道路疑似匹配诊断。
将道路网络作为空间上下文约束，引入道路侧向分布、建筑组最小生成树和一侧建筑核心穿越等条件，识别传统几何相似度难以发现的跨道路错误匹配。

3. 基于信任链和细粒度保留的级联融合策略。
采用 OSM>GG>MS 的属性信任链，并在多对多关系中优先保留更细粒度一侧几何，同时对未匹配重叠残差进行抑制，提升最终融合图层的一致性。
```

### 6.3 道路规则不要写成硬删除

推荐表述：

```text
道路阻隔规则在本文中作为质量诊断与疑似错误匹配识别模块，而非直接删除规则。被标记的匹配关系保留其匹配与融合结果，同时输出独立诊断图层，供后续人工核查、规则修正或融合质量控制使用。
```

不建议写成：

```text
发现跨道路就删除建筑。
发现道路冲突就拆分匹配组。
```

因为当前流程没有这样做，也不应该这样做。

## 7. 可做的实验对比

建议论文中至少设置以下对比：

```text
实验 1：原始树约束匹配 vs 分级 1:1 + 树约束匹配
指标：运行时间、匹配组数量、1:1/1:N/M:N 关系数量、与原始结果的关系一致率。

实验 2：无道路诊断 vs 加入道路诊断
指标：跨道路疑似异常数量、各类型异常占比、典型案例可视化。

实验 3：两源融合 vs 级联三源融合
指标：最终融合建筑数量、未匹配残差数量、残差重叠抑制数量、典型区域视觉对比。

实验 4：道路异常案例人工核查
指标：抽样正确率，重点展示 1:N/N:1 异常，因为该类占比最高且最能体现道路阻隔规则的作用。
```

## 8. 当前限制

当前尚未纳入：

```text
1. 影像/栅格存在性检验。
2. 道路异常后的自动拆分或重匹配。
3. C++ 道路模块与 Python road_side_rules_v1 的完全一致性校准。
```

论文中可将存在性检验作为后续扩展，或作为另一个独立模块再补。

## 9. 推荐引用的结果文件

### 匹配结果

MS-GG 匹配组：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\export\ms_gg_ready\lambda30_staged1to1_fanaware_iou30_cpproad_utm_v1\ms_gg_ready_data_NtoM_groups.csv
```

OSM-GGMS 匹配组：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\export\osm_ggms_roadrules_v1\lambda30_staged1to1_fanaware_iou30_t8_roadrules_v1\osm_ggms_roadrules_v1_data_NtoM_groups.csv
```

### 道路诊断

MS-GG：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\ms_gg_ready_lambda30_road_side_rules_v1
```

OSM-GGMS：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\osm_ggms_roadrules_v1_lambda30_road_side_rules_v1
```

全流程汇总：

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\fullflow_road_side_rules_v1
```

### 最终融合

```text
C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport\diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1
```

