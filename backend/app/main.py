"""Unmark API (local dev build): scan and clean images via remove-ai-watermarks."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from . import auth
from .db import init_db

MAX_BYTES = 20 * 1024 * 1024  # 20 MB per image
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

app = FastAPI(title="Unmark API", version="0.1.0")
init_db()
app.include_router(auth.router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:5500"],
    allow_credentials=True,
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


def _save_upload(file: UploadFile, workdir: Path) -> Path:
    """Validate and write the upload into workdir; never trust the client filename."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(415, f"Unsupported file type. Use one of: {', '.join(sorted(IMAGE_EXTS))}")
    dest = workdir / f"input{ext}"
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise HTTPException(413, "File too large (max 20 MB).")
            out.write(chunk)
    if size == 0:
        raise HTTPException(400, "Empty file.")
    return dest


def _cleanup(workdir: Path) -> None:
    shutil.rmtree(workdir, ignore_errors=True)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/scan")
def scan(file: UploadFile = File(...)) -> dict:
    """Report what AI marks an image carries. Does not modify or keep the file."""
    from remove_ai_watermarks import identify

    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir)
        rep = identify.identify(src, check_visible=True, check_invisible=False)
        return {
            "is_ai_generated": rep.is_ai_generated,
            "platform": rep.platform,
            "confidence": rep.confidence,
            "watermarks": list(rep.watermarks),
            "caveats": list(rep.caveats),
        }
    finally:
        _cleanup(workdir)


@app.post("/v1/visible")
def visible(file: UploadFile = File(...)) -> FileResponse:
    """Remove known visible AI marks and AI metadata. Returns the cleaned image."""
    import remove_ai_watermarks as raiw

    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir)
        out = workdir / f"clean{src.suffix}"
        _, removed = raiw.remove_visible(src, out)
    except HTTPException:
        _cleanup(workdir)
        raise
    except Exception:
        _cleanup(workdir)
        raise HTTPException(422, "Could not process this image.")
    return FileResponse(
        out,
        filename=f"unmarked{src.suffix}",
        headers={"X-Unmark-Removed": ",".join(removed) or "none"},
        background=BackgroundTask(_cleanup, workdir),
    )


@app.post("/v1/metadata")
def metadata(file: UploadFile = File(...)) -> FileResponse:
    """Strip AI provenance metadata (C2PA, EXIF, XMP, IPTC) without touching pixels."""
    from remove_ai_watermarks.metadata import remove_ai_metadata

    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir)
        out = workdir / f"clean{src.suffix}"
        remove_ai_metadata(src, out)
    except HTTPException:
        _cleanup(workdir)
        raise
    except Exception:
        _cleanup(workdir)
        raise HTTPException(422, "Could not process this image.")
    return FileResponse(
        out,
        filename=f"unmarked{src.suffix}",
        background=BackgroundTask(_cleanup, workdir),
    )
