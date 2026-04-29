from __future__ import annotations

from fastapi import APIRouter

from app.services.tasks import cancel_task, cleanup_task, create_task, diagnose_task_payload, get_task, list_tasks


router = APIRouter()


@router.get("")
def tasks() -> list[dict]:
    return list_tasks()


@router.post("")
def submit_task(payload: dict) -> dict:
    return create_task(payload)


@router.post("/diagnose")
def diagnose_task(payload: dict) -> dict:
    return diagnose_task_payload(payload)


@router.get("/{task_id}")
def task_detail(task_id: str) -> dict:
    return get_task(task_id)


@router.post("/{task_id}/cancel")
def task_cancel(task_id: str) -> dict:
    return cancel_task(task_id)


@router.post("/{task_id}/cleanup")
def task_cleanup(task_id: str, payload: dict | None = None) -> dict:
    body = payload or {}
    drop_published = bool(body.get("dropPublished") or body.get("drop_published") or False)
    return cleanup_task(task_id, drop_published=drop_published)
