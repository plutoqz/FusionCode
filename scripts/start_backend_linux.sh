#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$PROJECT_ROOT/backend"
ALGO_ROOT="$PROJECT_ROOT/algorithm_core"
RUNTIME_ROOT="$PROJECT_ROOT/runtime"

# --- Database ---
export GIS_DB_HOST="${GIS_DB_HOST:-127.0.0.1}"
export GIS_DB_PORT="${GIS_DB_PORT:-6543}"
export GIS_DB_NAME="${GIS_DB_NAME:-pk_building}"
export GIS_DB_USER="${GIS_DB_USER:-pk_user}"
export GIS_DB_PASSWORD="${GIS_DB_PASSWORD:-123456}"
export GIS_DB_SCHEMA="${GIS_DB_SCHEMA:-public}"

# Compatibility aliases
export POSTGRES_HOST="${POSTGRES_HOST:-$GIS_DB_HOST}"
export POSTGRES_PORT="${POSTGRES_PORT:-$GIS_DB_PORT}"
export POSTGRES_DB="${POSTGRES_DB:-$GIS_DB_NAME}"
export POSTGRES_USER="${POSTGRES_USER:-$GIS_DB_USER}"
export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-$GIS_DB_PASSWORD}"
export PGPASSWORD="${PGPASSWORD:-$GIS_DB_PASSWORD}"

# --- Runtime paths ---
export FUSION_ALGORITHM_ROOT="${FUSION_ALGORITHM_ROOT:-$ALGO_ROOT}"
export WEBGIS_RUNTIME_ROOT="${WEBGIS_RUNTIME_ROOT:-$RUNTIME_ROOT}"
export FUSION_PYTHON="${FUSION_PYTHON:-python}"
export OGR2OGR_PATH="${OGR2OGR_PATH:-ogr2ogr}"

# --- C++ + Z1R3 ---
export FUSION_SERVER_ALGO_MODE="${FUSION_SERVER_ALGO_MODE:-drs4br_cpp_z1r3}"
export DRS4BR_MATCH_ENGINE="${DRS4BR_MATCH_ENGINE:-cpp}"

if [[ -z "${DRS4BR_CPP_REPO:-}" ]]; then
  if [[ -d "$PROJECT_ROOT/external_repos/TreeConstrPolyMatching_opt_idexport_transfer" ]]; then
    export DRS4BR_CPP_REPO="$PROJECT_ROOT/external_repos/TreeConstrPolyMatching_opt_idexport_transfer"
  elif [[ -d "$PROJECT_ROOT/external_repos/TreeConstrPolyMatching_opt_idexport" ]]; then
    export DRS4BR_CPP_REPO="$PROJECT_ROOT/external_repos/TreeConstrPolyMatching_opt_idexport"
  fi
fi

if [[ -z "${DRS4BR_CPP_EXE:-}" && -n "${DRS4BR_CPP_REPO:-}" ]]; then
  if [[ -x "$DRS4BR_CPP_REPO/build_linux/TCPolygonMatching" ]]; then
    export DRS4BR_CPP_EXE="$DRS4BR_CPP_REPO/build_linux/TCPolygonMatching"
  fi
fi

echo "[INFO] PROJECT_ROOT=$PROJECT_ROOT"
echo "[INFO] DB=${GIS_DB_HOST}:${GIS_DB_PORT}/${GIS_DB_NAME} user=${GIS_DB_USER}"
echo "[INFO] DRS4BR_CPP_REPO=${DRS4BR_CPP_REPO:-<auto/empty>}"
echo "[INFO] DRS4BR_CPP_EXE=${DRS4BR_CPP_EXE:-<auto/empty>}"

cd "$BACKEND_DIR"
pkill -f "uvicorn app.main:app --host 0.0.0.0 --port 8000" || true
nohup "$FUSION_PYTHON" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 >/tmp/drs4br_uvicorn.log 2>&1 &
sleep 2
curl -sS http://127.0.0.1:8000/api/system/health || (echo "[ERROR] startup failed"; tail -n 120 /tmp/drs4br_uvicorn.log; exit 1)
echo "[OK] backend started"
