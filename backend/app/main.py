from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routers import areas, layers, results, system, tasks


app = FastAPI(
    title="Pakistan Building Fusion WebGIS API",
    version="0.1.0",
    description="Local API wrapper for PostGIS source layers and building fusion jobs.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(system.router, prefix="/api/system", tags=["system"])
app.include_router(layers.router, prefix="/api/layers", tags=["layers"])
app.include_router(areas.router, prefix="/api/areas", tags=["areas"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["tasks"])
app.include_router(results.router, prefix="/api/results", tags=["results"])
