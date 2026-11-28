from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

FRONTEND_DIRECTORY = Path(__file__).resolve().parents[1] / "dist"


class HealthStatus(BaseModel):
    status: Literal["ok"] = "ok"


def create_app(frontend_directory: Path = FRONTEND_DIRECTORY) -> FastAPI:
    app = FastAPI(title="Photo Triage v2", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    def health() -> HealthStatus:
        return HealthStatus()

    app.mount("/", StaticFiles(directory=frontend_directory, html=True), name="frontend")
    return app
