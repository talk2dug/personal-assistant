"""Vault notes for the phone's teleprompter (ios_app/Jarvis/Teleprompter.swift), under
/api/headset/notes so the paired-device token works.

  GET /api/headset/notes?q=        recent notes (newest first), or notes whose title/text matches q
  GET /api/headset/notes/read?path=<folder/title>   one note's text, frontmatter removed

Read-only. Paths are vault-relative and must resolve inside the vault.
"""
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from ..auth import require_owner

router = APIRouter(prefix="/api/headset/notes", tags=["headset"])

_SKIP = {"_Index", "Index"}


def _vault(request: Request) -> Path:
    ctx = getattr(request.app.state, "obsidian", None)
    client = getattr(ctx, "mcp_client", None)
    root = getattr(client, "vault_path", None)
    if root is None:
        raise HTTPException(503, "the Obsidian vault isn't connected")
    return Path(root)


def _entry(root: Path, p: Path) -> dict:
    rel = p.relative_to(root).with_suffix("")
    return {"path": rel.as_posix(), "title": p.stem, "folder": rel.parent.as_posix() if rel.parent != Path(".") else "",
            "updated": int(p.stat().st_mtime)}


def strip_frontmatter(text: str) -> str:
    text = text.lstrip("﻿")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            nl = text.find("\n", end + 4)
            return text[nl + 1:] if nl >= 0 else ""
    return text


@router.get("")
def list_notes(request: Request, q: str = "", limit: int = 40):
    require_owner(request)
    root = _vault(request)
    limit = max(1, min(limit, 200))
    files = [p for p in root.rglob("*.md") if p.stem not in _SKIP and not any(
        part.startswith(".") for part in p.relative_to(root).parts)]
    q = q.strip().lower()
    if not q:
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return {"notes": [_entry(root, p) for p in files[:limit]]}
    titled, texted = [], []
    for p in files:
        if q in p.stem.lower():
            titled.append(p)
            continue
        try:
            if q in p.read_text(encoding="utf-8", errors="ignore").lower():
                texted.append(p)
        except OSError:
            continue
    by_new = lambda p: -p.stat().st_mtime
    hits = sorted(titled, key=by_new) + sorted(texted, key=by_new)
    return {"notes": [_entry(root, p) for p in hits[:limit]]}


@router.get("/read")
def read_note(request: Request, path: str):
    require_owner(request)
    root = _vault(request).resolve()
    target = (root / f"{path}.md").resolve()
    if root not in target.parents or not target.is_file() or target.stem in _SKIP:
        raise HTTPException(404, "no such note")
    text = strip_frontmatter(target.read_text(encoding="utf-8", errors="replace"))
    return {**_entry(root, target), "text": text}
