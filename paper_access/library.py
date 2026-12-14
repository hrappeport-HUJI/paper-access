"""Only the local CLI can configure file access. No directory scans during agent calls."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from .documents import SUPP, Document, normalize, read_pdf


def safe_write(path, data):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf8"
    ) as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(f.name, path)


def index_library(path):
    path = Path(path).resolve()
    base = (path.parent / "Papers").resolve()
    index = {}
    for line in path.read_text(encoding="utf8").splitlines():
        match = re.search(r"\(https://doi\.org/([^\s]+)\)", line)
        if not match:
            continue
        cells = [x.strip() for x in line.split("|")]
        if len(cells) != 9:
            continue
        folder = (base / cells[1]).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            continue
        files = re.findall(r"\x60([^\x60]+)\x60", cells[-2]) or [cells[-2]]
        row = {"title": cells[2], "papers": [], "supplements": [], "supp_paths": {}}
        for name in files:
            p = (folder / name).resolve()
            if not p.is_relative_to(folder) or not p.is_file():
                continue
            if (
                "supplement only" in cells[-2].lower()
                or SUPP.search(p.stem)
                or p.suffix.lower() in {".mp4", ".mov", ".avi"}
            ):
                row["supp_paths"][p.name] = str(p)
                row["supplements"].append({"file": p.name, "local": True})
            elif p.suffix.lower() == ".pdf":
                row["papers"].append(str(p))
        index[normalize(match[1])] = row
    return index


class Store:
    def __init__(self, root=None):
        self.root = Path(
            root
            or os.getenv("PAPER_ACCESS_HOME")
            or Path.home() / ".cache" / "paper-access"
        ).expanduser()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.index_path = self.root / "library.json"
        self._locks = [Lock() for _ in range(128)]

    def lock(self, doi):
        return self._locks[hash(doi) % len(self._locks)]

    def library(self):
        if self.index_path.exists():
            return json.loads(self.index_path.read_text())
        return {}

    def path(self, doi):
        return self.root / (hashlib.sha256(doi.encode()).hexdigest() + ".json")

    def browser_path(self, doi):
        return self.path(doi).with_suffix(".browser.json")

    def cached(self, doi, *, browser=False):
        path = self.browser_path(doi) if browser else self.path(doi)
        with suppress(FileNotFoundError, ValueError, TypeError):
            doc = Document(**json.loads(path.read_text()))
            if doc.doi == doi:
                return doc
        return None

    def save(self, doc, *, browser=False):
        doc.extracted_utc = datetime.now(UTC).isoformat(timespec="seconds")
        doc.text_sha256 = hashlib.sha256(
            json.dumps(doc.sections, ensure_ascii=False).encode()
        ).hexdigest()
        safe_write(
            self.browser_path(doc.doi) if browser else self.path(doc.doi), doc.record()
        )

    def local(self, doi, row):
        paths = row.get("papers", [])
        if not paths:
            return None
        stamp = []
        for path in paths:
            with suppress(OSError):
                st = Path(path).stat()
                stamp.append([path, st.st_size, st.st_mtime_ns, row["title"]])
        negative = self.path(doi).with_suffix(".miss")
        if negative.exists() and json.loads(negative.read_text()) == stamp:
            return None
        cache_miss = True
        for path in paths:
            try:
                if doc := read_pdf(doi, row["title"], path, row["supplements"]):
                    return doc
            except (OSError, subprocess.SubprocessError):
                cache_miss = False
        if cache_miss:
            safe_write(negative, stamp)
        return None
