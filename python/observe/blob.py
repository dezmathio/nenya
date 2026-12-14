from __future__ import annotations

import hashlib
from pathlib import Path

INLINE_LIMIT = 4096


def blob_ref(data: str | bytes, blobs_dir: Path) -> str | dict:
    """Return inline string if small enough, else write blob and return ref dict."""
    if isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raw = data
    if len(raw) <= INLINE_LIMIT:
        return data if isinstance(data, str) else data.decode("utf-8", errors="replace")
    digest = hashlib.sha256(raw).hexdigest()
    blobs_dir.mkdir(parents=True, exist_ok=True)
    path = blobs_dir / digest
    if not path.exists():
        path.write_bytes(raw)
    return {"blob": f"sha256:{digest}"}


def resolve_blob(ref: dict, base: Path) -> bytes | None:
    key = ref.get("blob", "")
    if not key.startswith("sha256:"):
        return None
    digest = key.removeprefix("sha256:")
    path = base / "blobs" / digest
    if path.is_file():
        return path.read_bytes()
    return None
