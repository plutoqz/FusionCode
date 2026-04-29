import os
from dataclasses import dataclass


@dataclass
class FusionConfig:
    BASE_DIR = r"D:\毕业论文\范围"
    SAMPLE_DIR = r"D:\毕业论文\范围\resuult\吉尔吉特"
    RAW_CLIPPED_DIR = os.path.join(SAMPLE_DIR, "raw_clipped_vectors")

    RASTER_DIR = r"H:\raster\Processed_4m\VRT_fixed"
    RASTER_DIR_CANDIDATES = (
        RASTER_DIR,
        r"/mnt/h/raster/Processed_4m/VRT_fixed",
    )

    V_IN_GG = os.path.join(RAW_CLIPPED_DIR, "google_building_gilgit.gpkg")
    V_IN_MS = os.path.join(RAW_CLIPPED_DIR, "ms_building_gilgit.gpkg")
    V_IN_OSM = os.path.join(RAW_CLIPPED_DIR, "osm_building_gilgit.gpkg")
    V_IN_ROAD = os.path.join(RAW_CLIPPED_DIR, "osm_road1.shp")
    V_IN_OBM = os.path.join(RAW_CLIPPED_DIR, "default=None")

    PRESENCE_VRT_TEMPLATE = "Presence_zone{zone}{hemisphere}.vrt"
    HEIGHT_VRT_TEMPLATE = "Height_zone{zone}{hemisphere}.vrt"
    R_PROB = os.path.join(RASTER_DIR, "Presence_zone43N.vrt")
    R_HEIGHT = os.path.join(RASTER_DIR, "Height_zone43N.vrt")
    B_BOUNDARY = os.path.join(SAMPLE_DIR, "range.shp")

    OUT_DIR = os.path.join(SAMPLE_DIR, "local_fusion_output")

    TARGET_CRS = "EPSG:32643"
    N_JOBS = -1

    PROB_THRESHOLD = 0.20
    SEARCH_DIST_M = 4.0
    HEIGHT_THRESH = 2.0
    AI_MIN_BUILDING_AREA = 6.0
    OSM_MAX_BUILDING_AREA = 200000.0
    PRESENCE_CONFIRMED_SCORE = 0.55
    PRESENCE_CONFIRMED_P90 = 0.45
    PRESENCE_CONFIRMED_SUPPORT = 0.50
    PRESENCE_UNCERTAIN_SCORE = 0.30
    PRESENCE_UNCERTAIN_MAX = 0.45
    PRESENCE_UNCERTAIN_SUPPORT = 0.15

    SHIFT_ANCHOR_IOU = 0.40
    SHIFT_GRID_SIZE = 300.0
    ENABLE_ROAD_CUT = True

    GLOBAL_MAX_SHIFT = 5.0
    ROAD_BUFFER_WIDTH = 0.1
    MAX_TOLERABLE_DEPTH = 2.5
    W_ROAD_EXPULSION = 4267.96
    ENABLE_POST_CONFLICT_SHRINK = True
    POST_SHRINK_THRESHOLD_M2 = 5.0
    POST_SHRINK_SCALE_CAP_PCT = 0.05
    POST_SHRINK_SCALE_STEP_PCT = 0.005


CONFIG = FusionConfig()
