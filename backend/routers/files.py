from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from backend.authentication import AuthContext, get_auth, record_audit
from backend.config import get_settings
from backend.database import get_db
from backend.services.file_service import commit_without_overwrite
from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/files", tags=["file transfer"])


def roots_by_id() -> dict[str, Path]:
    return dict(get_settings().configured_roots())


def _root(root_id: str) -> Path:
    root = roots_by_id().get(root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="Authorized folder not found.")
    return root


def _inside(root: Path, relative: str) -> Path:
    if "\x00" in relative or Path(relative).is_absolute() or re.match(r"^[A-Za-z]:", relative):
        raise HTTPException(status_code=400, detail="Use a relative path inside an authorized folder.")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Path escapes the authorized folder.") from exc
    return candidate


def _safe_filename(filename: str | None) -> str:
    name = (filename or "").replace("\\", "/").split("/")[-1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,119}", name) or name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Unsupported filename. Use letters, numbers, spaces, dots, dashes, or underscores.")
    return name


@router.get("/roots")
def list_roots(_: AuthContext = Depends(get_auth)):
    return {"roots": [{"id": root_id, "name": path.name or str(path)} for root_id, path in get_settings().configured_roots()]}


@router.get("/browse/{root_id}")
def browse(root_id: str, path: str = "", _: AuthContext = Depends(get_auth)):
    root = _root(root_id)
    directory = _inside(root, path)
    if not directory.exists() or not directory.is_dir():
        raise HTTPException(status_code=404, detail="Folder not found.")
    entries = []
    try:
        for item in directory.iterdir():
            try:
                resolved = item.resolve()
                resolved.relative_to(root.resolve())
            except (OSError, ValueError):
                continue
            if not item.is_file() and not item.is_dir():
                continue
            stat = item.stat()
            entries.append({"name": item.name, "path": str(item.relative_to(root)).replace("\\", "/"), "directory": item.is_dir(), "size": stat.st_size if item.is_file() else None, "modified": stat.st_mtime})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Windows denied access to this folder.") from exc
    entries.sort(key=lambda item: (not item["directory"], item["name"].casefold()))
    return {"root": root_id, "path": path, "entries": entries[:1000]}


@router.get("/download/{root_id}")
def download(root_id: str, path: str, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    root = _root(root_id)
    target = _inside(root, path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    record_audit(db, "files.download", context.device.id, f"Downloaded {path[:250]}")
    db.commit()
    return FileResponse(target, filename=target.name, media_type="application/octet-stream")


@router.post("/upload")
async def upload(root_id: str = Form(..., max_length=32), directory: str = Form(default="", max_length=1024), file: UploadFile = File(...), context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    root = _root(root_id)
    folder = _inside(root, directory)
    if not folder.exists() or not folder.is_dir():
        raise HTTPException(status_code=404, detail="Destination folder not found.")
    filename = _safe_filename(file.filename)
    destination = _inside(root, str(Path(directory) / filename))
    if destination.exists():
        raise HTTPException(status_code=409, detail="A file with that name already exists.")
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    fd, temp_name = tempfile.mkstemp(prefix="remote-upload-", suffix=".part", dir=str(folder))
    size = 0
    try:
        with os.fdopen(fd, "wb") as target:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail=f"Upload exceeds {get_settings().max_upload_mb} MB.")
                target.write(chunk)
        try:
            commit_without_overwrite(Path(temp_name), destination)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail="A file with that name already exists.") from exc
    except Exception:
        Path(temp_name).unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    record_audit(db, "files.upload", context.device.id, f"Uploaded {filename} ({size} bytes)")
    db.commit()
    return {"name": filename, "size": size, "path": str(destination.relative_to(root)).replace("\\", "/")}
