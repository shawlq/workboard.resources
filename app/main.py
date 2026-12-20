from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import metrics, windows
from app.config import ROOT

STATIC_DIR = ROOT / "static"

app = FastAPI(title="Resources", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    return HTMLResponse(
        index_path.read_text(encoding="utf-8"),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/api/resources")
async def api_resources() -> dict:
    resources, win = await asyncio.gather(
        metrics.get_resources(),
        windows.get_windows_status(),
    )
    payload = dict(resources)
    payload["windows"] = win
    return payload
