param(
    [int]$Threads = 8
)

$ErrorActionPreference = "Stop"

$Repo = "C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport"
$Build = Join-Path $Repo "build_idexport"
$Exe = Join-Path $Build "Release\TCPolygonMatching.exe"
$Road = "D:\毕业论文\范围\osm_road1.shp"
$TargetCrs = "EPSG:32643"

$env:PATH = "C:\gurobi1301\win64\bin;$Build\lib\shapelib\dll\Release;$env:PATH"

Write-Host "Repo: $Repo"
Write-Host "Executable: $Exe"
Write-Host "Road rules source: $Road"

if (-not (Test-Path -LiteralPath $Exe)) {
    throw "TCPolygonMatching.exe not found: $Exe"
}
if (-not (Test-Path -LiteralPath $Road)) {
    throw "Road shapefile not found: $Road"
}

function Run-Python {
    param([string[]]$Args)
    & python @Args
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed: python $($Args -join ' ')"
    }
}

function Run-Matcher {
    param([string[]]$Args)
    Push-Location $Build
    try {
        & $Exe @Args
        if ($LASTEXITCODE -ne 0) {
            throw "Matcher failed: $Exe $($Args -join ' ')"
        }
    }
    finally {
        Pop-Location
    }
}

# ---------------------------------------------------------------------------
# Stage 1: MS + GG matching result.
# This workflow reuses the existing staged MS-GG matching result. The C++ road
# output in that folder is ignored; road diagnosis is recomputed by Python v1.
# ---------------------------------------------------------------------------

$Stage1Groups = Join-Path $Repo "export\ms_gg_ready\lambda30_staged1to1_fanaware_iou30_cpproad_utm_v1\ms_gg_ready_data_NtoM_groups.csv"
$MsShp = Join-Path $Repo "input\ms_gg_ready\ms_gg_ready_1.shp"
$GgShp = Join-Path $Repo "input\ms_gg_ready\ms_gg_ready_2.shp"
$Stage1RoadOut = Join-Path $Repo "diagnostics\ms_gg_ready_lambda30_road_side_rules_v1"
$Stage1FusionOut = Join-Path $Repo "diagnostics\cascade_fusion_ms_gg_roadrules_v1"

Run-Python @(
    (Join-Path $Repo "scripts\extract_road_anomalies_side_rules.py"),
    "--groups", $Stage1Groups,
    "--buildings1", $MsShp,
    "--buildings2", $GgShp,
    "--roads", $Road,
    "--out-dir", $Stage1RoadOut,
    "--target-crs", $TargetCrs,
    "--id1", "FID_1",
    "--id2", "full_plus_"
)

Run-Python @(
    (Join-Path $Repo "scripts\cascade_fusion_prototype.py"),
    "--groups", $Stage1Groups,
    "--buildings1", $MsShp,
    "--buildings2", $GgShp,
    "--road-cases", (Join-Path $Stage1RoadOut "road_side_rule_cases.csv"),
    "--out-dir", $Stage1FusionOut,
    "--source1-name", "MS",
    "--source2-name", "GG",
    "--source1-id-field", "FID_1",
    "--source2-id-field", "full_plus_",
    "--detail-preference", "source2",
    "--suppress-unmatched-overlap"
)

# ---------------------------------------------------------------------------
# Prepare OSM + GGMS input for the second-stage C++ matcher.
# ---------------------------------------------------------------------------

$env:FULLFLOW_REPO = $Repo
Run-Python @(
    "-c",
@'
import os
import geopandas as gpd
from pathlib import Path

repo = Path(os.environ["FULLFLOW_REPO"])
out_dir = repo / "input" / "osm_ggms_roadrules_v1"
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "tmp").mkdir(parents=True, exist_ok=True)

def clear_shp(stem):
    for ext in [".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix"]:
        p = out_dir / f"{stem}{ext}"
        if p.exists():
            p.unlink()

osm = gpd.read_file(repo / "input" / "osm_ms_ready" / "osm_ms_ready_1.shp")
clear_shp("osm_ggms_roadrules_v1_1")
osm.to_file(out_dir / "osm_ggms_roadrules_v1_1.shp", encoding="utf-8")

ggms = gpd.read_file(
    repo / "diagnostics" / "cascade_fusion_ms_gg_roadrules_v1" / "cascade_fusion_prototype.gpkg",
    layer="final_fused_buildings",
)
if ggms.crs != osm.crs:
    ggms = ggms.to_crs(osm.crs)
if "fusion_id" not in ggms.columns:
    ggms["fusion_id"] = [f"ggms_{i}" for i in range(len(ggms))]
keep = [
    "fusion_id", "relation_type", "match_weight", "geometry_from", "geometry_policy",
    "attribute_from", "source_priority_order", "name_fused", "class_fused",
    "height_fused", "levels_fused", "confidence_mean", "support_sources",
    "source_name", "source_id", "geometry",
]
keep = [c for c in keep if c in ggms.columns]
ggms = ggms[keep].copy()
ggms["fusion_id"] = ggms["fusion_id"].astype(str)
clear_shp("osm_ggms_roadrules_v1_2")
ggms.to_file(out_dir / "osm_ggms_roadrules_v1_2.shp", encoding="utf-8")
print(f"Prepared {out_dir}")
'@
)

# ---------------------------------------------------------------------------
# Stage 2: OSM + GGMS matching. C++ roads are intentionally not used here.
# Road diagnosis is recomputed by Python side-rules v1.
# ---------------------------------------------------------------------------

$InputDir = Join-Path $Repo "input\osm_ggms_roadrules_v1\tmp"
if (-not (Test-Path -LiteralPath $InputDir)) {
    New-Item -ItemType Directory -Path $InputDir | Out-Null
}

Run-Matcher @(
    "-d", "osm_ggms_roadrules_v1",
    "-l", "0.3",
    "-s",
    "-t", "$Threads",
    "--id1", "osm_id",
    "--id2", "fusion_id",
    "--stage-1to1",
    "--stage-fan-aware",
    "--stage-suffix", "staged1to1_fanaware_iou30_t8_roadrules_v1"
)

$Stage2Groups = Join-Path $Repo "export\osm_ggms_roadrules_v1\lambda30_staged1to1_fanaware_iou30_t8_roadrules_v1\osm_ggms_roadrules_v1_data_NtoM_groups.csv"
$OsmShp = Join-Path $Repo "input\osm_ggms_roadrules_v1\osm_ggms_roadrules_v1_1.shp"
$GgmsShp = Join-Path $Repo "input\osm_ggms_roadrules_v1\osm_ggms_roadrules_v1_2.shp"
$Stage2RoadOut = Join-Path $Repo "diagnostics\osm_ggms_roadrules_v1_lambda30_road_side_rules_v1"
$FinalFusionOut = Join-Path $Repo "diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1"

Run-Python @(
    (Join-Path $Repo "scripts\extract_road_anomalies_side_rules.py"),
    "--groups", $Stage2Groups,
    "--buildings1", $OsmShp,
    "--buildings2", $GgmsShp,
    "--roads", $Road,
    "--out-dir", $Stage2RoadOut,
    "--target-crs", $TargetCrs,
    "--id1", "osm_id",
    "--id2", "fusion_id"
)

Run-Python @(
    (Join-Path $Repo "scripts\cascade_fusion_prototype.py"),
    "--groups", $Stage2Groups,
    "--buildings1", $OsmShp,
    "--buildings2", $GgmsShp,
    "--road-cases", (Join-Path $Stage2RoadOut "road_side_rule_cases.csv"),
    "--out-dir", $FinalFusionOut,
    "--source1-name", "OSM",
    "--source2-name", "GGMS",
    "--source1-id-field", "osm_id",
    "--source2-id-field", "fusion_id",
    "--detail-preference", "source2",
    "--suppress-unmatched-overlap"
)

# ---------------------------------------------------------------------------
# Full-flow road summary.
# ---------------------------------------------------------------------------

Run-Python @(
    "-c",
@'
import os
import pandas as pd
from pathlib import Path

repo = Path(os.environ["FULLFLOW_REPO"])
out = repo / "diagnostics" / "fullflow_road_side_rules_v1"
out.mkdir(parents=True, exist_ok=True)
inputs = [
    ("stage1_MS_GG", repo / "diagnostics" / "ms_gg_ready_lambda30_road_side_rules_v1" / "road_side_rule_cases.csv"),
    ("stage2_OSM_GGMS", repo / "diagnostics" / "osm_ggms_roadrules_v1_lambda30_road_side_rules_v1" / "road_side_rule_cases.csv"),
]
frames = []
summary = []
for stage, path in inputs:
    df = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("")
    df.insert(0, "stage", stage)
    frames.append(df)
    summary.append({"metric": f"{stage}_flagged_total", "value": len(df)})
    for rule, count in df["rule"].value_counts().sort_index().items():
        summary.append({"metric": f"{stage}_{rule}", "value": int(count)})
combined = pd.concat(frames, ignore_index=True)
combined.to_csv(out / "fullflow_road_side_rule_cases.csv", index=False, encoding="utf-8-sig")
summary.append({"metric": "fullflow_stage_cases_total", "value": len(combined)})
for rule, count in combined["rule"].value_counts().sort_index().items():
    summary.append({"metric": f"fullflow_{rule}", "value": int(count)})
pd.DataFrame(summary).to_csv(out / "fullflow_road_side_rule_summary.csv", index=False, encoding="utf-8-sig")
print(f"Wrote {out}")
'@
)

Write-Host "Full flow completed."
Write-Host "Final GPKG:"
Write-Host (Join-Path $FinalFusionOut "cascade_fusion_prototype.gpkg")
