from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile

from app.services.areas import import_area_zip, import_vector_file


router = APIRouter()


@router.post("/upload")
async def upload_area(file: UploadFile = File(...)) -> dict:
    return await import_area_zip(file)


@router.post("/upload-vector")
async def upload_vector(role: str = Form("area"), file: UploadFile = File(...)) -> dict:
    return await import_vector_file(file, role)
