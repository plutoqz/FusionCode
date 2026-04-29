from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from psycopg2.extras import Json

from app.core.config import settings
from app.db.postgres import get_cursor
from app.services.job_config import FusionJobConfig
from app.services.postgis import count_sources_in_area, diagnose_inputs, quote_ident
from app.services.results import publish_task_results


CHUNK_DEGREE_THRESHOLD = 0.4
TERMINAL_STATUSES = {"SUCCESS", "FAILED", "CANCELED"}
AREA_WHERE_SAFE_RE = re.compile(r"^[A-Za-z0-9_ .<>=!'\"]*$")

_running_tasks_lock = threading.Lock()
_running_tasks: dict[str, dict[str, Any]] = {}


def ensure_task_table() -> None:
    with get_cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.system_fusion_tasks (
                id text PRIMARY KEY,
                name text NOT NULL,
                mode text NOT NULL,
                status text NOT NULL,
                area_table text NOT NULL,
                area_where text NOT NULL DEFAULT '',
                out_dir text NOT NULL,
                out_prefix text NOT NULL,
                command text NOT NULL DEFAULT '',
                log text NOT NULL DEFAULT '',
                result jsonb NOT NULL DEFAULT '{}'::jsonb,
                job_config jsonb NOT NULL DEFAULT '{}'::jsonb,
                source_tables jsonb NOT NULL DEFAULT '{}'::jsonb,
                diagnostics jsonb NOT NULL DEFAULT '{}'::jsonb,
                result_layers jsonb NOT NULL DEFAULT '[]'::jsonb,
                stage text NOT NULL DEFAULT 'PENDING',
                progress integer NOT NULL DEFAULT 0,
                publish_policy text NOT NULL DEFAULT 'auto_publish_to_postgis',
                cancel_requested boolean NOT NULL DEFAULT false,
                return_code integer,
                created_at timestamptz NOT NULL DEFAULT now(),
                started_at timestamptz,
                finished_at timestamptz
            )
            """
        )
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS job_config jsonb NOT NULL DEFAULT '{}'::jsonb")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS source_tables jsonb NOT NULL DEFAULT '{}'::jsonb")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS diagnostics jsonb NOT NULL DEFAULT '{}'::jsonb")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS result_layers jsonb NOT NULL DEFAULT '[]'::jsonb")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS stage text NOT NULL DEFAULT 'PENDING'")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS progress integer NOT NULL DEFAULT 0")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS publish_policy text NOT NULL DEFAULT 'auto_publish_to_postgis'")
        cur.execute("ALTER TABLE public.system_fusion_tasks ADD COLUMN IF NOT EXISTS cancel_requested boolean NOT NULL DEFAULT false")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _job_to_dict(job: FusionJobConfig) -> dict[str, Any]:
    return {
        "task_type": job.task_type,
        "input_mode": job.input_mode,
        "output_mode": job.output_mode,
        "name": job.name,
        "area_table": job.area_table,
        "area_where": job.area_where,
        "target_crs": job.target_crs,
        "source_tables": job.source_tables,
        "source_files": job.source_files,
        "output_files": job.output_files,
        "raster_config": job.raster_config,
        "algorithm_params": job.algorithm_params,
        "publish_policy": job.publish_policy,
    }


def create_task(payload: dict[str, Any]) -> dict[str, Any]:
    ensure_task_table()
    task_id = uuid.uuid4().hex
    job = FusionJobConfig.from_payload(payload)
    name = str(job.name or f"fusion-{task_id[:8]}")
    mode = str(job.task_type or "profile")
    publish_policy = str(job.publish_policy or "auto_publish_to_postgis")
    if mode not in {"profile", "fusion"}:
        raise HTTPException(status_code=400, detail="mode must be profile or fusion")
    area_table = str(job.area_table or "pak_boundary")
    quote_ident(area_table)
    area_where = _sanitize_area_where(str(job.area_where or ""))
    out_dir = str(settings.output_root / task_id)
    out_prefix = str(payload.get("outPrefix") or f"fusion_{task_id[:8]}")
    source_tables = _normalize_source_tables(job.source_tables)

    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.system_fusion_tasks
                (id, name, mode, status, stage, progress, area_table, area_where, out_dir, out_prefix, job_config, source_tables, publish_policy)
            VALUES (%s, %s, %s, 'PENDING', 'PENDING', 0, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                task_id,
                name,
                mode,
                area_table,
                area_where,
                out_dir,
                out_prefix,
                Json(_job_to_dict(job)),
                Json(source_tables),
                publish_policy,
            ),
        )

    thread = threading.Thread(target=_run_task, args=(task_id, payload), daemon=True)
    thread.start()
    return get_task(task_id)


def list_tasks() -> list[dict[str, Any]]:
    ensure_task_table()
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT *
            FROM public.system_fusion_tasks
            ORDER BY created_at DESC
            LIMIT 50
            """
        )
        return [dict(row) for row in cur.fetchall()]


def get_task(task_id: str) -> dict[str, Any]:
    ensure_task_table()
    with get_cursor() as cur:
        cur.execute("SELECT * FROM public.system_fusion_tasks WHERE id = %s", (task_id,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Task not found")
    return dict(row)


def cancel_task(task_id: str) -> dict[str, Any]:
    ensure_task_table()
    task = get_task(task_id)
    if task.get("status") in TERMINAL_STATUSES:
        return task
    _set_task(task_id, cancel_requested=True)
    _append_log(task_id, "[SYSTEM] Cancel requested.\n")
    with _running_tasks_lock:
        runtime = _running_tasks.get(task_id)
        if runtime:
            runtime["cancel_event"].set()
            process = runtime.get("process")
            if process is not None and process.poll() is None:
                process.terminate()
    return get_task(task_id)


def cleanup_task(task_id: str, drop_published: bool = False) -> dict[str, Any]:
    ensure_task_table()
    task = get_task(task_id)
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    cleanup_meta = result.get("cleanup") if isinstance(result.get("cleanup"), dict) else {}

    removed_dirs: list[str] = []
    missing_dirs: list[str] = []
    removed_tables: list[str] = []
    missing_tables: list[str] = []

    directories = [str(task.get("out_dir") or "")]
    chunk_dirs = cleanup_meta.get("chunkOutDirs") if isinstance(cleanup_meta.get("chunkOutDirs"), list) else []
    directories.extend(str(x) for x in chunk_dirs if x)
    for directory in sorted(set(directories)):
        if not directory:
            continue
        path = Path(directory)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            removed_dirs.append(str(path))
        else:
            missing_dirs.append(str(path))

    temp_tables = cleanup_meta.get("tempTables") if isinstance(cleanup_meta.get("tempTables"), list) else []
    for table_name in temp_tables:
        table = str(table_name or "").strip()
        if not table:
            continue
        if _table_exists(table):
            _drop_table(table)
            removed_tables.append(table)
        else:
            missing_tables.append(table)

    if drop_published:
        for layer in task.get("result_layers") or []:
            if not isinstance(layer, dict):
                continue
            table = str(layer.get("table") or "").strip()
            if not table:
                continue
            if _table_exists(table):
                _drop_table(table)
                removed_tables.append(table)
            else:
                missing_tables.append(table)
            with get_cursor() as cur:
                cur.execute("DELETE FROM public.system_result_layers WHERE table_name = %s", (table,))
        _set_task(task_id, result_layers=Json([]))

    report = {
        "taskId": task_id,
        "removedDirs": removed_dirs,
        "missingDirs": missing_dirs,
        "removedTables": sorted(set(removed_tables)),
        "missingTables": sorted(set(missing_tables)),
        "dropPublished": bool(drop_published),
    }
    _append_log(task_id, "[SYSTEM] Cleanup report:\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def _set_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    names = list(fields)
    assignments = ", ".join(f"{name} = %s" for name in names)
    values = [fields[name] for name in names]
    with get_cursor() as cur:
        cur.execute(
            f"UPDATE public.system_fusion_tasks SET {assignments} WHERE id = %s",
            [*values, task_id],
        )


def _append_log(task_id: str, message: str) -> None:
    with get_cursor() as cur:
        cur.execute("UPDATE public.system_fusion_tasks SET log = log || %s WHERE id = %s", (message, task_id))


def _run_task(task_id: str, payload: dict[str, Any]) -> None:
    _register_runtime(task_id)
    task = get_task(task_id)
    _set_task(task_id, status="RUNNING", stage="VALIDATING", progress=5, started_at=_now())
    cleanup_meta: dict[str, Any] = {"tempTables": [], "chunkOutDirs": []}
    try:
        job_payload = dict(payload)
        stored_job = task.get("job_config")
        if isinstance(stored_job, dict) and stored_job:
            job_payload["jobConfig"] = stored_job
        job = FusionJobConfig.from_payload(job_payload)
        source_tables = _normalize_source_tables(job.source_tables)
        diagnostics = diagnose_inputs(task["area_table"], task["area_where"], source_tables)
        _set_task(
            task_id,
            diagnostics=Json(diagnostics),
            source_tables=Json(source_tables),
            publish_policy=str(job.publish_policy or task.get("publish_policy") or "auto_publish_to_postgis"),
        )
        if not diagnostics.get("valid"):
            _append_log(task_id, json.dumps(diagnostics, ensure_ascii=False, indent=2) + "\n")
            _set_task(
                task_id,
                status="FAILED",
                stage="INPUT_FAILED",
                progress=100,
                finished_at=_now(),
                return_code=-2,
            )
            return

        if task["mode"] == "profile":
            _set_task(task_id, stage="DATA_PROFILING", progress=35)
            counts = count_sources_in_area(task["area_table"], task["area_where"], source_tables)
            result = {
                "areaTable": task["area_table"],
                "sourceTables": source_tables,
                "sourceCounts": counts,
                "message": "Source data profiling finished.",
                "cleanup": cleanup_meta,
            }
            _append_log(task_id, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            _set_task(
                task_id,
                status="SUCCESS",
                stage="SUCCESS",
                progress=100,
                result=Json(result),
                result_layers=Json([]),
                finished_at=_now(),
                return_code=0,
            )
            return

        Path(task["out_dir"]).mkdir(parents=True, exist_ok=True)
        cancel_event = _get_cancel_event(task_id)

        chunk_plan = _plan_chunks(task["area_table"], task["area_where"], task_id)
        cleanup_meta["tempTables"] = chunk_plan.get("temp_tables", [])
        if chunk_plan.get("enabled"):
            _append_log(task_id, "[SYSTEM] Auto chunking enabled (> 0.4 deg).\n")
            _append_log(task_id, json.dumps(chunk_plan, ensure_ascii=False, indent=2) + "\n")
            return_code, summary_payload, cleanup_meta = _run_fusion_chunked(task_id, task, job, chunk_plan, cleanup_meta, cancel_event)
        else:
            return_code, summary_payload, cleanup_meta = _run_fusion_single(task_id, task, job, cleanup_meta, cancel_event)

        _drop_temp_tables_from_meta(cleanup_meta)

        is_canceled = return_code == -9 or cancel_event.is_set() or bool(get_task(task_id).get("cancel_requested"))
        if is_canceled:
            summary_payload.setdefault("cleanup", cleanup_meta)
            _set_task(
                task_id,
                status="CANCELED",
                stage="CANCELED",
                progress=100,
                result=Json(summary_payload),
                result_layers=Json([]),
                finished_at=_now(),
                return_code=-9,
            )
            return

        result_payload: dict[str, Any] = summary_payload
        result_layers: list[dict[str, Any]] = []
        publish_policy = str(job.publish_policy or task.get("publish_policy") or "auto_publish_to_postgis")
        if return_code == 0:
            if publish_policy == "auto_publish_to_postgis":
                _set_task(task_id, stage="RESULT_PUBLISHING", progress=94)
                result_payload = publish_task_results(task_id, task["out_dir"], task["out_prefix"])
                result_payload["cleanup"] = cleanup_meta
                result_payload["publishPolicy"] = publish_policy
                result_layers = result_payload.get("publishedLayers", [])
            else:
                result_payload = _summary_payload(task["out_dir"], task["out_prefix"])
                result_payload["cleanup"] = cleanup_meta
                result_payload["publishSkipped"] = True
                result_payload["publishPolicy"] = publish_policy
                result_payload["publishedLayers"] = []
                result_layers = []
        else:
            result_payload.setdefault("cleanup", cleanup_meta)

        _set_task(
            task_id,
            status="SUCCESS" if return_code == 0 else "FAILED",
            stage="SUCCESS" if return_code == 0 else "FAILED",
            progress=100,
            result=Json(result_payload),
            result_layers=Json(result_layers),
            finished_at=_now(),
            return_code=return_code,
        )
    except Exception as exc:
        _append_log(task_id, f"\n[ERROR] {exc}\n")
        _set_task(
            task_id,
            status="FAILED",
            stage="FAILED",
            progress=100,
            result=Json({"cleanup": cleanup_meta}),
            finished_at=_now(),
            return_code=-1,
        )
    finally:
        _cleanup_runtime(task_id)


def _run_fusion_single(
    task_id: str,
    task: dict[str, Any],
    job: FusionJobConfig,
    cleanup_meta: dict[str, Any],
    cancel_event: threading.Event,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    _set_task(task_id, stage="DATA_PREPARATION", progress=10)
    command = _build_fusion_command(
        job=job,
        area_table=task["area_table"],
        area_where=task["area_where"],
        out_dir=task["out_dir"],
        out_prefix=task["out_prefix"],
    )
    _set_task(task_id, command=" ".join(command))
    return_code = _run_process(task_id, command, cancel_event)
    summary_payload = _summary_payload(task["out_dir"], task["out_prefix"])
    summary_payload["cleanup"] = cleanup_meta
    return return_code, summary_payload, cleanup_meta


def _run_fusion_chunked(
    task_id: str,
    task: dict[str, Any],
    job: FusionJobConfig,
    chunk_plan: dict[str, Any],
    cleanup_meta: dict[str, Any],
    cancel_event: threading.Event,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    chunks = chunk_plan.get("chunks") or []
    if not chunks:
        return _run_fusion_single(task_id, task, job, cleanup_meta, cancel_event)

    summaries: list[dict[str, Any]] = []
    chunk_out_dirs: list[str] = []
    total = len(chunks)
    for index, chunk in enumerate(chunks, start=1):
        if cancel_event.is_set():
            return -9, {"chunking": chunk_plan, "message": "canceled"}, cleanup_meta
        progress = min(85, 12 + int((index - 1) * 70 / max(total, 1)))
        _set_task(task_id, stage="CHUNK_EXECUTION", progress=progress)
        chunk_out_dir = str(Path(task["out_dir"]) / "chunks" / f"chunk_{index:04d}")
        chunk_out_dirs.append(chunk_out_dir)
        cleanup_meta["chunkOutDirs"] = chunk_out_dirs
        Path(chunk_out_dir).mkdir(parents=True, exist_ok=True)
        chunk_prefix = f"{task['out_prefix']}_chunk_{index:04d}"
        _append_log(
            task_id,
            f"[SYSTEM] Chunk {index}/{total}: table={chunk['area_table']} where={chunk['area_where']}\n",
        )
        command = _build_fusion_command(
            job=job,
            area_table=chunk["area_table"],
            area_where=chunk["area_where"],
            out_dir=chunk_out_dir,
            out_prefix=chunk_prefix,
        )
        _set_task(task_id, command=" ".join(command))
        return_code = _run_process(task_id, command, cancel_event)
        if return_code != 0:
            return return_code, {"chunking": chunk_plan, "cleanup": cleanup_meta}, cleanup_meta
        chunk_summary = _read_summary_file(chunk_out_dir, chunk_prefix)
        chunk_summary["_chunk_label"] = chunk.get("label")
        summaries.append(chunk_summary)

    _set_task(task_id, stage="CHUNK_MERGING", progress=90)
    merged = _merge_chunk_summaries(task["out_dir"], task["out_prefix"], summaries, chunk_plan)
    merged["cleanup"] = cleanup_meta
    return 0, merged, cleanup_meta


def _run_process(task_id: str, command: list[str], cancel_event: threading.Event) -> int:
    env = os.environ.copy()
    env["PGPASSWORD"] = settings.db_password or "local_trust"
    process = subprocess.Popen(
        command,
        cwd=str(settings.algorithm_root),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    _set_runtime_process(task_id, process)
    assert process.stdout is not None
    current_stage = "DATA_PREPARATION"
    for line in process.stdout:
        _append_log(task_id, line)
        next_stage, next_progress = _infer_stage_from_log(line, current_stage)
        if next_stage != current_stage:
            current_stage = next_stage
            _set_task(task_id, stage=next_stage, progress=next_progress)
        if cancel_event.is_set():
            if process.poll() is None:
                process.terminate()
            _append_log(task_id, "[SYSTEM] Process terminated by cancel request.\n")
            _set_runtime_process(task_id, None)
            return -9
    return_code = process.wait()
    _set_runtime_process(task_id, None)
    if cancel_event.is_set():
        return -9
    return int(return_code)


def _build_fusion_command(
    job: FusionJobConfig,
    area_table: str,
    area_where: str,
    out_dir: str,
    out_prefix: str,
) -> list[str]:
    algorithm_params = dict(job.algorithm_params or {})
    algo_mode = str(
        algorithm_params.get("algorithmMode")
        or os.getenv("FUSION_SERVER_ALGO_MODE")
        or "drs4br_cpp_z1r3"
    ).strip().lower()
    if algo_mode in {"drs4br", "drs4br_cpp_z1r3", "adapter", "local_adapter"}:
        script = settings.algorithm_root / "run_drs4br_from_postgis.py"
    else:
        script = settings.algorithm_root / "run_gb_from_postgis.py"
    if not script.exists():
        raise RuntimeError(f"Cannot find algorithm script: {script}")
    source_tables = _normalize_source_tables(job.source_tables)
    db_password = settings.db_password or "local_trust"
    r_prob = str(job.raster_config.get("rProb") or settings.default_r_prob or "")
    r_height = str(job.raster_config.get("rHeight") or settings.default_r_height or "")
    command = [
        settings.python_executable,
        str(script),
        "--host",
        settings.db_host,
        "--port",
        str(settings.db_port),
        "--db",
        settings.db_name,
        "--user",
        settings.db_user,
        "--password",
        db_password,
        "--area-table",
        area_table,
        "--area-where",
        area_where,
        "--google-table",
        source_tables["google_building"],
        "--ms-table",
        source_tables["ms_building"],
        "--osm-table",
        source_tables["osm_building"],
        "--obm-table",
        source_tables["obm_building"],
        "--road-table",
        source_tables["osm_road"],
        "--r-prob",
        r_prob,
        "--r-height",
        r_height,
        "--out-dir",
        out_dir,
        "--out-prefix",
        out_prefix,
        "--target-crs",
        str(job.target_crs or "EPSG:32643"),
        "--n-jobs",
        str(int(algorithm_params.get("nJobs") or 4)),
        "--match-workers",
        str(int(algorithm_params.get("matchWorkers") or 4)),
        "--spatial-n-jobs",
        str(int(algorithm_params.get("spatialNJobs") or 4)),
        "--blas-threads",
        "1",
        "--parallel-min-nodes",
        "1",
        "--repair-invalid",
    ]
    if script.name == "run_drs4br_from_postgis.py":
        command.extend(
            [
                "--match-backend",
                str(algorithm_params.get("matchBackend") or "process"),
                "--match-engine",
                str(algorithm_params.get("matchEngine") or "cpp"),
            ]
        )
        cpp_repo = str(algorithm_params.get("cppRepo") or os.getenv("DRS4BR_CPP_REPO") or "").strip()
        cpp_exe = str(algorithm_params.get("cppExe") or os.getenv("DRS4BR_CPP_EXE") or "").strip()
        if cpp_repo:
            command.extend(["--cpp-repo", cpp_repo])
        if cpp_exe:
            command.extend(["--cpp-exe", cpp_exe])
    return command


def _plan_chunks(area_table: str, area_where: str, task_id: str) -> dict[str, Any]:
    bounds = _fetch_area_bounds(area_table, area_where)
    if not bounds:
        return {"enabled": False, "reason": "empty_area"}
    width = float(bounds["maxx"] - bounds["minx"])
    height = float(bounds["maxy"] - bounds["miny"])
    if width <= CHUNK_DEGREE_THRESHOLD and height <= CHUNK_DEGREE_THRESHOLD:
        return {"enabled": False, "reason": "small_extent", "bounds": bounds}

    if _table_exists("processing_grids_04"):
        grid_ids = _fetch_intersecting_grid_ids(area_table, area_where, "processing_grids_04")
        if len(grid_ids) > 1:
            return {
                "enabled": True,
                "source": "processing_grids_04",
                "bounds": bounds,
                "temp_tables": [],
                "chunks": [
                    {
                        "label": f"grid_{grid_id}",
                        "area_table": "processing_grids_04",
                        "area_where": f"grid_id = {int(grid_id)}",
                    }
                    for grid_id in grid_ids
                ],
            }

    temp_table = f"task_chunks_{task_id[:10]}"
    chunk_ids = _create_bbox_chunk_table(area_table, area_where, temp_table, CHUNK_DEGREE_THRESHOLD)
    if len(chunk_ids) <= 1:
        _drop_table(temp_table)
        return {"enabled": False, "reason": "single_chunk", "bounds": bounds}
    return {
        "enabled": True,
        "source": "bbox_grid",
        "bounds": bounds,
        "temp_tables": [temp_table],
        "chunks": [
            {
                "label": f"chunk_{chunk_id}",
                "area_table": temp_table,
                "area_where": f"chunk_id = {int(chunk_id)}",
            }
            for chunk_id in chunk_ids
        ],
    }


def _create_bbox_chunk_table(area_table: str, area_where: str, temp_table: str, step_deg: float) -> list[int]:
    area_table_q = quote_ident(area_table)
    temp_table_q = quote_ident(temp_table)
    area_filter = f"WHERE {area_where}" if area_where else ""
    with get_cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {quote_ident(settings.schema)}.{temp_table_q}")
        cur.execute(
            f"""
            CREATE TABLE {quote_ident(settings.schema)}.{temp_table_q} AS
            WITH area AS (
                SELECT ST_UnaryUnion(ST_Collect(geom)) AS geom
                FROM {quote_ident(settings.schema)}.{area_table_q}
                {area_filter}
            ),
            bounds AS (
                SELECT
                    ST_XMin(ext)::double precision AS minx,
                    ST_YMin(ext)::double precision AS miny,
                    ST_XMax(ext)::double precision AS maxx,
                    ST_YMax(ext)::double precision AS maxy
                FROM (SELECT ST_Extent(geom)::box2d AS ext FROM area) b
            ),
            cells AS (
                SELECT ST_MakeEnvelope(
                    x,
                    y,
                    LEAST(x + {float(step_deg)}, b.maxx),
                    LEAST(y + {float(step_deg)}, b.maxy),
                    4326
                ) AS geom
                FROM bounds b,
                LATERAL generate_series(b.minx, b.maxx, {float(step_deg)}::double precision) AS x,
                LATERAL generate_series(b.miny, b.maxy, {float(step_deg)}::double precision) AS y
            ),
            clipped AS (
                SELECT ST_Multi(ST_Intersection(a.geom, c.geom))::geometry(MultiPolygon, 4326) AS geom
                FROM area a
                JOIN cells c ON ST_Intersects(a.geom, c.geom)
            )
            SELECT
                row_number() OVER ()::integer AS chunk_id,
                geom
            FROM clipped
            WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
            """
        )
        cur.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{temp_table}_geom "
            f"ON {quote_ident(settings.schema)}.{temp_table_q} USING GIST (geom)"
        )
        cur.execute(f"ANALYZE {quote_ident(settings.schema)}.{temp_table_q}")
        cur.execute(f"SELECT chunk_id FROM {quote_ident(settings.schema)}.{temp_table_q} ORDER BY chunk_id")
        return [int(row["chunk_id"]) for row in cur.fetchall()]


def _fetch_area_bounds(area_table: str, area_where: str) -> dict[str, float] | None:
    area_table_q = quote_ident(area_table)
    area_filter = f"AND ({area_where})" if area_where else ""
    with get_cursor() as cur:
        cur.execute(
            f"""
            SELECT
                ST_XMin(ext)::double precision AS minx,
                ST_YMin(ext)::double precision AS miny,
                ST_XMax(ext)::double precision AS maxx,
                ST_YMax(ext)::double precision AS maxy
            FROM (
                SELECT ST_Extent(geom)::box2d AS ext
                FROM {quote_ident(settings.schema)}.{area_table_q}
                WHERE geom IS NOT NULL {area_filter}
            ) t
            """
        )
        row = cur.fetchone()
    if not row or row["minx"] is None:
        return None
    return {
        "minx": float(row["minx"]),
        "miny": float(row["miny"]),
        "maxx": float(row["maxx"]),
        "maxy": float(row["maxy"]),
    }


def _fetch_intersecting_grid_ids(area_table: str, area_where: str, grid_table: str) -> list[int]:
    area_table_q = quote_ident(area_table)
    grid_table_q = quote_ident(grid_table)
    area_filter = f"WHERE {area_where}" if area_where else ""
    with get_cursor() as cur:
        cur.execute(
            f"""
            WITH area AS (
                SELECT ST_UnaryUnion(ST_Collect(geom)) AS geom
                FROM {quote_ident(settings.schema)}.{area_table_q}
                {area_filter}
            )
            SELECT g.grid_id
            FROM {quote_ident(settings.schema)}.{grid_table_q} g, area a
            WHERE g.geom && a.geom
              AND ST_Intersects(g.geom, a.geom)
            ORDER BY g.grid_id
            """
        )
        rows = cur.fetchall()
    return [int(row["grid_id"]) for row in rows if row.get("grid_id") is not None]


def _merge_chunk_summaries(
    out_dir: str,
    out_prefix: str,
    summaries: list[dict[str, Any]],
    chunk_plan: dict[str, Any],
) -> dict[str, Any]:
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    vector_targets = {
        "output_gpkg": out_root / f"{out_prefix}.gpkg",
        "excluded_output": out_root / f"{out_prefix}_excluded_records.gpkg",
        "missing_deleted_output": out_root / f"{out_prefix}_missing_deleted_records.gpkg",
        "severe_conflict_deleted_output": out_root / f"{out_prefix}_severe_conflict_deleted_records.gpkg",
        "remaining_conflict_buildings_output": out_root / f"{out_prefix}_remaining_conflict_buildings.gpkg",
        "extent_markers_gpkg": out_root / f"{out_prefix}_extent_markers.gpkg",
    }
    merged_paths: dict[str, str | None] = {}
    for key, target in vector_targets.items():
        sources = [str(s.get(key)) for s in summaries if s.get(key)]
        merged_paths[key] = _merge_vector_files(sources, str(target)) if sources else None

    metric_sources = [str(s.get("metrics_json")) for s in summaries if s.get("metrics_json")]
    merged_metrics = _merge_metric_json(metric_sources)
    metrics_json = out_root / f"{out_prefix}_metrics_7d.json"
    metrics_csv = out_root / f"{out_prefix}_metrics_7d.csv"
    if merged_metrics:
        metrics_json.write_text(json.dumps(merged_metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            import pandas as pd  # type: ignore

            pd.DataFrame([merged_metrics]).to_csv(metrics_csv, index=False, encoding="utf-8-sig")
            merged_paths["metrics_csv"] = str(metrics_csv)
        except Exception:
            merged_paths["metrics_csv"] = None
        merged_paths["metrics_json"] = str(metrics_json)
    else:
        merged_paths["metrics_json"] = None
        merged_paths["metrics_csv"] = None

    counts: dict[str, int] = {}
    for summary in summaries:
        chunk_counts = summary.get("counts") if isinstance(summary.get("counts"), dict) else {}
        for key, value in chunk_counts.items():
            try:
                counts[key] = counts.get(key, 0) + int(value)
            except Exception:
                continue

    raster_any_prob = any(
        bool((s.get("raster_resolution") or {}).get("r_prob_available")) for s in summaries
    )
    raster_any_height = any(
        bool((s.get("raster_resolution") or {}).get("r_height_available")) for s in summaries
    )
    skipped_steps: list[str] = []
    if not raster_any_prob:
        skipped_steps.append("existence_validation_skipped")
    if not raster_any_height:
        skipped_steps.append("height_extraction_skipped")

    summary = {
        "status": "ok",
        "chunking": {
            "enabled": True,
            "source": chunk_plan.get("source"),
            "chunkCount": len(summaries),
            "bounds": chunk_plan.get("bounds"),
        },
        "counts": counts,
        "raster_resolution": {
            "r_prob_available": raster_any_prob,
            "r_height_available": raster_any_height,
        },
        "skippedSteps": skipped_steps,
    }
    summary.update(merged_paths)

    summary_path = out_root / f"{out_prefix}_run_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "summaryPath": str(summary_path),
        "summary": summary,
        "publishedLayers": [],
    }


def _merge_vector_files(paths: list[str], output_path: str) -> str | None:
    try:
        import geopandas as gpd  # type: ignore
        import pandas as pd  # type: ignore
    except Exception:
        return None
    frames = []
    for path in paths:
        file_path = Path(path)
        if not file_path.exists() or file_path.stat().st_size == 0:
            continue
        try:
            frames.append(gpd.read_file(file_path))
        except Exception:
            continue
    if not frames:
        return None
    merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=frames[0].crs)
    if not merged.empty:
        merged["_geom_wkb"] = merged.geometry.apply(lambda geom: geom.wkb_hex if geom is not None else "")
        dedupe_cols = [col for col in ["_geom_wkb", "ms_ids_lineage", "gg_ids_lineage", "osm_ids_lineage"] if col in merged.columns]
        if dedupe_cols:
            merged = merged.drop_duplicates(subset=dedupe_cols)
        merged = merged.drop(columns=["_geom_wkb"], errors="ignore")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    merged.to_file(out)
    return str(out)


def _merge_metric_json(paths: list[str]) -> dict[str, Any]:
    metrics: list[dict[str, Any]] = []
    for path in paths:
        file_path = Path(path)
        if not file_path.exists():
            continue
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            metrics.append(data)
    if not metrics:
        return {}
    merged: dict[str, Any] = {}
    numeric_values: dict[str, list[float]] = {}
    for item in metrics:
        for key, value in item.items():
            if isinstance(value, (int, float)):
                numeric_values.setdefault(key, []).append(float(value))
            elif key not in merged:
                merged[key] = value
    for key, values in numeric_values.items():
        lower = key.lower()
        if any(token in lower for token in ["count", "pairs", "deleted", "total"]):
            merged[key] = float(sum(values))
        else:
            merged[key] = float(sum(values) / max(len(values), 1))
    merged["chunk_metric_count"] = len(metrics)
    return merged


def _summary_payload(out_dir: str, out_prefix: str) -> dict[str, Any]:
    summary = _read_summary_file(out_dir, out_prefix)
    summary = _augment_summary(summary)
    summary_path = str(Path(out_dir) / f"{out_prefix}_run_summary.json")
    return {"summaryPath": summary_path, "summary": summary, "publishedLayers": []}


def _drop_temp_tables_from_meta(cleanup_meta: dict[str, Any]) -> None:
    temp_tables = cleanup_meta.get("tempTables")
    if not isinstance(temp_tables, list) or not temp_tables:
        return
    dropped: list[str] = []
    failed: list[str] = []
    for table_name in temp_tables:
        table = str(table_name or "").strip()
        if not table:
            continue
        try:
            if _table_exists(table):
                _drop_table(table)
                dropped.append(table)
        except Exception:
            failed.append(table)
    cleanup_meta["tempTablesDropped"] = dropped
    cleanup_meta["tempTables"] = failed


def _read_summary_file(out_dir: str, out_prefix: str) -> dict[str, Any]:
    path = Path(out_dir) / f"{out_prefix}_run_summary.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _augment_summary(summary: dict[str, Any]) -> dict[str, Any]:
    out = dict(summary or {})
    raster = out.get("raster_resolution") if isinstance(out.get("raster_resolution"), dict) else {}
    skipped = list(out.get("skippedSteps") or [])
    if raster and not raster.get("r_prob_available"):
        if "existence_validation_skipped" not in skipped:
            skipped.append("existence_validation_skipped")
    if raster and not raster.get("r_height_available"):
        if "height_extraction_skipped" not in skipped:
            skipped.append("height_extraction_skipped")
    out["skippedSteps"] = skipped
    return out


def _register_runtime(task_id: str) -> None:
    with _running_tasks_lock:
        _running_tasks[task_id] = {"cancel_event": threading.Event(), "process": None}


def _cleanup_runtime(task_id: str) -> None:
    with _running_tasks_lock:
        _running_tasks.pop(task_id, None)


def _get_cancel_event(task_id: str) -> threading.Event:
    with _running_tasks_lock:
        runtime = _running_tasks.get(task_id)
        if runtime is None:
            event = threading.Event()
            _running_tasks[task_id] = {"cancel_event": event, "process": None}
            return event
        return runtime["cancel_event"]


def _set_runtime_process(task_id: str, process: subprocess.Popen[str] | None) -> None:
    with _running_tasks_lock:
        runtime = _running_tasks.get(task_id)
        if runtime is not None:
            runtime["process"] = process


def _normalize_source_tables(raw: Any) -> dict[str, str]:
    defaults = {
        "google_building": "google_building",
        "ms_building": "ms_building",
        "osm_building": "osm_building",
        "obm_building": "obm_building",
        "osm_road": "osm_road",
    }
    if not isinstance(raw, dict):
        return defaults
    normalized = defaults.copy()
    for key in defaults:
        value = raw.get(key)
        if value:
            quote_ident(str(value))
            normalized[key] = str(value)
    return normalized


def diagnose_task_payload(payload: dict[str, Any]) -> dict[str, Any]:
    job = FusionJobConfig.from_payload(payload)
    area_table = str(job.area_table or "pak_boundary")
    area_where = _sanitize_area_where(str(job.area_where or ""))
    source_tables = _normalize_source_tables(job.source_tables)
    return diagnose_inputs(area_table, area_where, source_tables)


def _sanitize_area_where(area_where: str) -> str:
    text = str(area_where or "").strip()
    if not text:
        return ""
    if not AREA_WHERE_SAFE_RE.match(text):
        raise HTTPException(status_code=400, detail="area_where contains unsupported characters")
    return text


def _table_exists(table: str) -> bool:
    quote_ident(table)
    with get_cursor() as cur:
        cur.execute("SELECT to_regclass(%s) AS reg", (f"{settings.schema}.{table}",))
        row = cur.fetchone()
    return bool(row and row["reg"])


def _drop_table(table: str) -> None:
    quote_ident(table)
    with get_cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {quote_ident(settings.schema)}.{quote_ident(table)}")


def _infer_stage_from_log(line: str, current_stage: str) -> tuple[str, int]:
    text = line.lower()
    if any(key in text for key in ["chunk", "grid_id"]):
        return "CHUNK_EXECUTION", 20
    if any(key in text for key in ["matching", "match", "execute_v8_fusion", "级联匹配", "匹配"]):
        return "MATCHING", 35
    if any(key in text for key in ["existence", "presence", "raster", "存在性"]):
        return "EXISTENCE_VALIDATION", 52
    if any(key in text for key in ["conflict", "optimization", "optimize", "冲突", "平差"]):
        return "CONFLICT_PROCESSING", 72
    if any(key in text for key in ["metrics", "quality", "评价", "指标"]):
        return "QUALITY_EVALUATION", 86
    if any(key in text for key in ["summary", "finished", "output", "输出"]):
        return "WRITING_OUTPUTS", 90
    progress_by_stage = {
        "DATA_PREPARATION": 10,
        "CHUNK_EXECUTION": 20,
        "MATCHING": 35,
        "EXISTENCE_VALIDATION": 52,
        "CONFLICT_PROCESSING": 72,
        "QUALITY_EVALUATION": 86,
        "WRITING_OUTPUTS": 90,
        "CHUNK_MERGING": 90,
    }
    return current_stage, progress_by_stage.get(current_stage, 10)
