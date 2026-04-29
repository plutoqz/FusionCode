from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, UploadFile

from app.services.results import export_result_table, publish_uploaded_result


router = APIRouter()


@router.post("/upload")
async def upload_result(
    file: UploadFile = File(...),
    title: str = Form(""),
    role: str = Form("local_result"),
) -> dict:
    return await publish_uploaded_result(file, title=title, role=role)


@router.post("/export/{table}")
def export_result(
    table: str,
    fmt: str = Query(default="gpkg", alias="format"),
) -> dict:
    return export_result_table(table, fmt)
