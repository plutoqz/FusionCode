param(
    [string]$CppRepo = "C:\Users\10537\Desktop\pk_building_fusion_system - RESIS\external_repos\TreeConstrPolyMatching_opt_idexport",
    [string]$RunScript = "scripts\run_fullflow_roadrules_v1.ps1",
    [int]$Threads = 8
)

$ErrorActionPreference = "Stop"

$scriptPath = Join-Path $CppRepo $RunScript
if (-not (Test-Path -LiteralPath $scriptPath)) {
    throw "C++ fullflow script not found: $scriptPath"
}

Write-Host "[Integration] C++ repo: $CppRepo"
Write-Host "[Integration] Script  : $scriptPath"
Write-Host "[Integration] Threads : $Threads"

& powershell -ExecutionPolicy Bypass -File $scriptPath -Threads $Threads
if ($LASTEXITCODE -ne 0) {
    throw "C++ fullflow failed with exit code $LASTEXITCODE"
}

$finalGpkg = Join-Path $CppRepo "diagnostics\cascade_fusion_osm_gg_ms_roadrules_v1\cascade_fusion_prototype.gpkg"
if (Test-Path -LiteralPath $finalGpkg) {
    Write-Host "[Integration] Final output: $finalGpkg"
} else {
    Write-Host "[Integration] Fullflow finished, but expected output not found at:"
    Write-Host "             $finalGpkg"
}
