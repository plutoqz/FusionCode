param(
    [string]$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$OutDir = "",
    [switch]$IncludeCppRepo
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $ProjectRoot "dist"
}

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$stageDir = Join-Path $OutDir "stage_$timestamp"
$zipPath = Join-Path $OutDir "Drs4br_Fusion_sysytem_portable_$timestamp.zip"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null

$excludeDirs = @(
    ".git",
    ".idea",
    "__pycache__",
    "venv",
    "runtime\outputs",
    "runtime\uploads",
    "dist"
)

$excludeFiles = @(
    ".aider.chat.history.md",
    ".aider.input.history"
)

Write-Host "ProjectRoot: $ProjectRoot"
Write-Host "StageDir   : $stageDir"

# Copy directory tree (excluding heavy/runtime artifacts)
Get-ChildItem -LiteralPath $ProjectRoot -Force | ForEach-Object {
    $name = $_.Name
    if ($excludeFiles -contains $name) { return }
    if ($_.PSIsContainer -and ($excludeDirs -contains $name)) { return }

    $src = $_.FullName
    $dst = Join-Path $stageDir $name
    if ($_.PSIsContainer) {
        robocopy $src $dst /E /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
    } else {
        Copy-Item -LiteralPath $src -Destination $dst -Force
    }
}

if (-not $IncludeCppRepo) {
    $cppDir = Join-Path $stageDir "external_repos"
    if (Test-Path $cppDir) {
        Remove-Item -LiteralPath $cppDir -Recurse -Force
    }
} else {
    # Keep C++ runtime artifacts, remove deep build intermediates that often trigger long-path extraction errors.
    $cppRoot = Join-Path $stageDir "external_repos"
    if (Test-Path $cppRoot) {
        # Remove heavy/deep folders
        Get-ChildItem -Path $cppRoot -Recurse -Directory -Force |
            Where-Object {
                $_.Name -match '\.dir$' -or
                $_.Name -in @("CMakeFiles", "x64", "Debug", "RelWithDebInfo", "ALL_BUILD", "ZERO_CHECK")
            } |
            Sort-Object FullName -Descending |
            ForEach-Object {
                Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
            }

        # Remove build intermediates
        Get-ChildItem -Path $cppRoot -Recurse -File -Force |
            Where-Object {
                $_.Extension -in @(".obj", ".tlog", ".idb", ".ilk", ".recipe", ".lastbuildstate", ".pdb", ".log")
            } |
            ForEach-Object {
                Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
            }

        # Keep only runtime files in build directories (exe/dll/lib) and remove VS metadata noise.
        Get-ChildItem -Path $cppRoot -Recurse -File -Force |
            Where-Object {
                $_.Extension -in @(".sln", ".vcxproj", ".filters", ".user")
            } |
            ForEach-Object {
                Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
            }

        # Flatten C++ runtime artifacts to repo root to minimize extraction path length.
        $repoCandidates = @(
            (Join-Path $cppRoot "TreeConstrPolyMatching_opt_idexport_transfer"),
            (Join-Path $cppRoot "TreeConstrPolyMatching_opt_idexport")
        ) | Where-Object { Test-Path $_ }

        foreach ($repo in $repoCandidates) {
            $releaseCandidates = @(
                (Join-Path $repo "build_idexport\Release"),
                (Join-Path $repo "build_vs2019\Release"),
                (Join-Path $repo "build\Release")
            )
            foreach ($rel in $releaseCandidates) {
                if (Test-Path $rel) {
                    $exe = Join-Path $rel "TCPolygonMatching.exe"
                    if (Test-Path $exe) { Copy-Item -LiteralPath $exe -Destination (Join-Path $repo "TCPolygonMatching.exe") -Force }
                    $gmp = Join-Path $rel "gmp-10.dll"
                    if (Test-Path $gmp) { Copy-Item -LiteralPath $gmp -Destination (Join-Path $repo "gmp-10.dll") -Force }
                    $mpfr = Join-Path $rel "mpfr-6.dll"
                    if (Test-Path $mpfr) { Copy-Item -LiteralPath $mpfr -Destination (Join-Path $repo "mpfr-6.dll") -Force }
                }
            }

            # Remove deep build folders completely after flattening.
            foreach ($bd in @("build_idexport", "build_vs2019", "build")) {
                $p = Join-Path $repo $bd
                if (Test-Path $p) {
                    Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
}

# Cleanup nested caches in staged tree
Get-ChildItem -Path $stageDir -Recurse -Directory -Force |
    Where-Object { $_.Name -in @("__pycache__", ".pytest_cache") } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

if (Test-Path $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}

Compress-Archive -Path (Join-Path $stageDir "*") -DestinationPath $zipPath -CompressionLevel Optimal
Write-Host "Portable package created: $zipPath"
Write-Host "IncludeCppRepo: $IncludeCppRepo"
