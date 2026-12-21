from __future__ import annotations

import os
import shutil
from pathlib import Path


def commit_without_overwrite(temporary: Path, destination: Path) -> None:
    """Publish a staged file without replacing a destination created concurrently."""
    try:
        os.link(temporary, destination)
    except FileExistsError:
        raise
    except OSError:
        # Some authorized roots (for example, network or non-NTFS volumes) do not
        # support hard links. O_EXCL maps to CREATE_NEW on Windows and stays safe.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(str(destination), flags, 0o600)
        try:
            with temporary.open("rb") as source, os.fdopen(descriptor, "wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
        except Exception:
            destination.unlink(missing_ok=True)
            raise
    finally:
        temporary.unlink(missing_ok=True)
