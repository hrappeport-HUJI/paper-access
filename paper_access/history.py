"""Bound disposable extractions. Never follow library paths or remove originals."""

import json
import os
import re
import sqlite3
import stat
import time
from contextlib import closing, suppress
from pathlib import Path

from .documents import normalize

DAY = 86400
OWNED = re.compile(
    r"(?:[0-9a-f]{64}(?:\.browser\.json|\.json|\.miss)|(?:supp|fig)-[0-9a-f]{64}\.json)"
)


def sweep(root, *, apply=False, clear=False, now=None):
    now = time.time() if now is None else now
    limit = int(os.environ.get("PAPER_ACCESS_CACHE_MB", "1000")) * 1_000_000
    if limit < 1_000_000:
        raise ValueError("Set PAPER_ACCESS_CACHE_MB to at least 1")
    files = []
    for path in root.iterdir():
        if not OWNED.fullmatch(path.name):
            continue
        with suppress(FileNotFoundError):
            meta = path.lstat()
            if stat.S_ISREG(meta.st_mode):
                days = (
                    1
                    if path.suffix == ".miss"
                    else 14
                    if path.name.startswith("supp-")
                    else 90
                )
                files.append((meta.st_mtime, path, meta.st_size, days, meta.st_ino))
    total = sum(row[2] for row in files)
    remaining = total
    selected = 0
    for stamp, path, size, days, inode in sorted(
        files, key=lambda x: (x[0] + x[3] * DAY > now, x[0])
    ):
        if not clear and remaining <= limit and stamp + days * DAY > now:
            continue
        if apply:
            with suppress(FileNotFoundError):
                current = path.lstat()
                if current.st_ino != inode or current.st_mtime != stamp:
                    continue
                path.unlink()
        remaining -= size
        selected += 1
    return {
        "files": len(files),
        "bytes": total,
        "selected": selected,
        "selected_bytes": total - remaining,
        "limit_bytes": limit,
        "applied": apply,
    }


def connect(root):
    db = sqlite3.connect(root / "usage.sqlite", timeout=0.25)
    db.execute(
        "CREATE TABLE IF NOT EXISTS reads(doi TEXT PRIMARY KEY,title TEXT, last REAL, sessions INTEGER)"
    )
    return db


def record(root, doi, title, *, now=None):
    # Count a fresh consultation after 30 minutes of inactivity for this DOI.
    now = time.time() if now is None else now
    with closing(connect(root)) as db, db:
        db.execute(
            """INSERT INTO reads VALUES (?,?,?,1)
          ON CONFLICT(doi) DO UPDATE SET last=excluded.last, title=excluded.title,
          sessions=sessions+(excluded.last-reads.last>=1800)""",
            (doi, title, now),
        )


def suggestions(root, exclude=None):
    known = set()
    if exclude:
        raw = Path(exclude).read_text(encoding="utf-8-sig")
        if raw.lstrip().startswith("["):
            # Zotero's CSL JSON export. Only use the DOI field.
            items = json.loads(raw)
            if not all(isinstance(item, dict) for item in items):
                raise ValueError("Expected CSL JSON objects")
            lines = [item["DOI"] for item in items if item.get("DOI")]
        else:
            lines = raw.splitlines()
        for line in lines:
            if line.strip():
                known.add(normalize(line))
    with closing(connect(root)) as db:
        rows = db.execute(
            "SELECT doi,title,sessions FROM reads WHERE sessions>=2 AND last>? ORDER BY sessions DESC,last DESC",
            (time.time() - 365 * DAY,),
        )
        return [
            {"doi": d, "title": t, "sessions": n} for d, t, n in rows if d not in known
        ]


def maintain(root):
    stamp = root / ".maintenance"
    now = time.time()
    with suppress(OSError, sqlite3.Error, ValueError):
        if stamp.exists() and now - stamp.stat().st_mtime < DAY:
            return
        sweep(root, apply=True, now=now)
        with closing(connect(root)) as db, db:
            db.execute("DELETE FROM reads WHERE last<?", (now - 365 * DAY,))
        stamp.touch()


def touch(path):
    with suppress(OSError):
        os.utime(path, follow_symlinks=False)
