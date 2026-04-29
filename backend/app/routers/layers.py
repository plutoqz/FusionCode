from __future__ import annotations

from fastapi import APIRouter, Query, Response

from app.services.postgis import get_layer_geojson, get_layer_mvt, get_layer_summary, list_layers


router = APIRouter()


@router.get("")
def layers() -> list[dict]:
    return list_layers()


@router.get("/{table}/summary")
def layer_summary(table: str) -> dict:
    return get_layer_summary(table)


@router.get("/{table}/geojson")
def layer_geojson(
    table: str,
    bbox: str | None = Query(default=None, description="minx,miny,maxx,maxy in EPSG:4326"),
    limit: int = Query(default=5000, ge=1, le=20000),
) -> dict:
    parsed_bbox = None
    if bbox:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) != 4:
            raise ValueError("bbox must contain four numbers")
        parsed_bbox = tuple(parts)  # type: ignore[assignment]
    return get_layer_geojson(table, parsed_bbox, limit)


@router.get("/{table}/tiles/{z}/{x}/{y}.pbf")
def layer_tile(table: str, z: int, x: int, y: int) -> Response:
    tile = get_layer_mvt(table, z, x, y)
    return Response(
        content=tile,
        media_type="application/vnd.mapbox-vector-tile",
        headers={"Cache-Control": "public, max-age=300"},
    )
