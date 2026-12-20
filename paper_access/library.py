"""Only the local CLI can configure file access. No directory scans during agent calls."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, local
from weakref import WeakSet

from .documents import PARSER, SUPP, Document, normalize, read_pdf

# Each DOI keeps one cache file per edition. A forced online read never replaces another.
SLOTS = ("browser", "campus", "local", "open")
# Locks this thread holds, by (cache root, bucket). flock on a second descriptor in the same
# process would deadlock, so nested use only counts. A forked child holds none of them.
_held = local()


def held_locks():
    """This thread's lock counts, reset in a process forked while a lock was held."""
    if getattr(_held, "pid", None) != os.getpid():
        _held.pid, _held.counts = os.getpid(), {}
    return _held.counts


# Stores in this process. A forked child gets fresh thread locks for each of them.
_stores = WeakSet()


def _forked():
    _held.__dict__.clear()
    for store in list(_stores):
        store._reset_locks()


os.register_at_fork(after_in_child=_forked)
MEDIA = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def slot_of(source):
    if source.startswith("browser"):
        return "browser"
    if source == "local":
        return "local"
    return "campus" if source in ("nature", "elsevier") else "open"


def safe_write(path, data):
    """Atomically replace path with JSON."""
    safe_write_bytes(path, json.dumps(data, ensure_ascii=False).encode("utf8"))


def safe_write_bytes(path, data):
    """Atomically replace path. A failed write leaves no temporary file."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(name)
        raise


def read_json(path):
    """Parsed JSON, or None when the file is missing or corrupt."""
    try:
        return json.loads(Path(path).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None


def cells(line):
    """Markdown table cells. An escaped pipe stays inside its cell."""
    parts = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]
    if parts and not parts[0]:
        parts = parts[1:]
    if parts and not parts[-1]:
        parts = parts[:-1]
    return parts


def index_library(path):
    """Map DOIs to local files. Returns the index and a report of skipped rows."""
    path = Path(path).resolve()
    base = (path.parent / "Papers").resolve()
    index, warnings, skipped = {}, [], 0
    for number, line in enumerate(path.read_text(encoding="utf8").splitlines(), 1):
        if "doi.org/" not in line or not line.lstrip().startswith("|"):
            continue
        row = cells(line)
        link = (
            re.search(r"https?://(?:dx\.)?doi\.org/(\S+)\)", row[5])
            if len(row) == 7
            else None
        )
        if not link:
            skipped += 1
            warnings.append(f"line {number}: expected 7 columns with a DOI link")
            continue
        try:
            doi = normalize(link[1])
        except ValueError:
            skipped += 1
            warnings.append(f"line {number}: malformed DOI")
            continue
        folder = (base / row[0]).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            skipped += 1
            warnings.append(f"line {number}: folder not found")
            continue
        listed = row[6]
        entry = index.setdefault(
            doi,
            {
                "title": row[1],
                "authors": row[2],
                "journal": row[3],
                "year": row[4],
                "papers": [],
                "supplements": [],
                "supp_paths": {},
            },
        )
        if entry["title"] != row[1]:
            warnings.append(f"line {number}: duplicate DOI merged")
        for name in re.findall(r"`([^`]+)`", listed) or [listed]:
            p = (folder / name).resolve()
            if not p.is_relative_to(folder) or not p.is_file():
                warnings.append(f"line {number}: listed file not found")
                continue
            if (
                "supplement only" in listed.lower()
                or SUPP.search(p.stem)
                or p.suffix.lower() in MEDIA
            ):
                if str(p) in entry["supp_paths"].values():
                    continue
                record = {"file": p.name, "local": True}
                key = p.name
                if key in entry["supp_paths"]:
                    # Same name in another folder of a merged DOI: keep both, by path.
                    key = record["key"] = p.relative_to(base).as_posix()
                    warnings.append(
                        f"line {number}: supplement file name repeats one in another "
                        "folder; both kept, address them by number"
                    )
                entry["supp_paths"][key] = str(p)
                entry["supplements"].append(record)
            elif p.suffix.lower() == ".pdf" and str(p) not in entry["papers"]:
                entry["papers"].append(str(p))
    return index, {"skipped": skipped, "warnings": warnings}


class Store:
    def __init__(self, root=None):
        self.root = Path(
            root
            or os.getenv("PAPER_ACCESS_HOME")
            or Path.home() / ".cache" / "paper-access"
        ).expanduser()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / "locks").mkdir(exist_ok=True, mode=0o700)
        self.index_path = self.root / "library.json"
        # Keep the tokenizer vocabulary beside the cache, never in a shared temp folder.
        os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(self.root / "tiktoken"))
        self._reset_locks()
        self._lock_root = str(self.root.resolve())
        _stores.add(self)

    def _reset_locks(self):
        self._pid = os.getpid()
        self._locks = [Lock() for _ in range(128)]
        self._chrome_lock = Lock()

    @staticmethod
    def key(doi):
        return hashlib.sha256(doi.encode()).hexdigest()

    @contextmanager
    def chrome_lock(self):
        """Serialize access to the persistent Chrome profile across threads and processes."""
        if self._pid != os.getpid():
            self._reset_locks()
        held = held_locks()
        name = (self._lock_root, "chrome")
        owner = os.getpid()
        if held.get(name):
            held[name] += 1
            try:
                yield
            finally:
                if os.getpid() == owner:
                    held[name] -= 1
            return
        with (
            self._chrome_lock,
            open(self.root / "locks" / "chrome.lock", "a") as f,
        ):
            fcntl.flock(f, fcntl.LOCK_EX)
            held[name] = 1
            try:
                yield
            finally:
                if os.getpid() == owner:
                    held.pop(name, None)
                    fcntl.flock(f, fcntl.LOCK_UN)

    @contextmanager
    def lock(self, doi):
        """Serialize work on one DOI bucket across threads and processes. Re-entrant."""
        if self._pid != os.getpid():
            # A thread lock copied by fork may be held by a thread that does not exist here.
            self._reset_locks()
        bucket = int(self.key(doi)[:8], 16) % len(self._locks)
        held = held_locks()
        name = (self._lock_root, bucket)
        owner = os.getpid()
        if held.get(name):
            held[name] += 1
            try:
                yield
            finally:
                if os.getpid() == owner:
                    held[name] -= 1
            return
        with (
            self._locks[bucket],
            open(self.root / "locks" / f"{bucket}.lock", "a") as f,
        ):
            fcntl.flock(f, fcntl.LOCK_EX)
            held[name] = 1
            try:
                yield
            finally:
                if os.getpid() == owner:
                    held.pop(name, None)
                    fcntl.flock(f, fcntl.LOCK_UN)

    def library(self):
        data = read_json(self.index_path)
        return data if isinstance(data, dict) else {}

    def path(self, doi, slot):
        return self.root / f"{self.key(doi)}.{slot}.json"

    def cached(self, doi, slot):
        # Releases before 0.2 kept one shared file. Read it only for its own slot.
        for path in (self.path(doi, slot), self.root / f"{self.key(doi)}.json"):
            with suppress(TypeError, ValueError):
                doc = Document.load(read_json(path))
                if doc.doi == doi and slot_of(doc.source) == slot:
                    return doc
        return None

    def save(self, doc):
        doc.extracted_utc = datetime.now(UTC).isoformat(timespec="seconds")
        with self.lock(doc.doi):
            safe_write(self.path(doc.doi, slot_of(doc.source)), doc.record())
            if doc.retracted:
                self.mark_retracted(doc.doi, doc.retraction_source)

    def mark_retracted(self, doi, source):
        """Remember a retraction for the DOI, whichever edition is read later."""
        path = self.root / f"{self.key(doi)}.retraction.json"
        record = {
            "doi": doi,
            "retracted": True,
            "retraction_source": source or "unknown",
        }
        with self.lock(doi):
            if read_json(path) != record:
                safe_write(path, record)

    def retraction(self, doi):
        """The source that reported this DOI retracted, or None. Checks every edition."""
        data = read_json(self.root / f"{self.key(doi)}.retraction.json")
        if (
            isinstance(data, dict)
            and data.get("doi") == doi
            and data.get("retracted") is True
        ):
            return str(data.get("retraction_source") or "unknown")[:80]
        # Editions cached before retractions were kept per DOI. The flag follows the
        # sections in each record, so reading the tail finds it without parsing the text.
        paths = [self.path(doi, slot) for slot in SLOTS]
        paths.append(self.root / f"{self.key(doi)}.json")
        for path in paths:
            try:
                with open(path, "rb") as f:
                    f.seek(max(0, f.seek(0, os.SEEK_END) - 16384))
                    if b'"retracted": true' not in f.read():
                        continue
            except OSError:
                continue
            for slot in SLOTS:
                doc = self.cached(doi, slot)
                if doc and doc.retracted:
                    return doc.retraction_source or "unknown"
            break
        return None

    @staticmethod
    def stamp(row):
        """Parser version, indexed title and file stamps that produced a local edition."""
        files = []
        for path in row.get("papers", []):
            try:
                st = Path(path).stat()
                files.append([path, st.st_size, st.st_mtime_ns])
            except OSError:
                files.append([path, None, None])
        return [PARSER, row.get("title", ""), files]

    def local(self, doi, row, *, extract=True):
        """The local PDF edition and whether it was just extracted.

        A cached copy is used only while the indexed files, title and parser are unchanged.
        """
        if not row.get("papers"):
            # The PDF left the index. Never serve the edition extracted from it.
            return None, False
        doc = self.cached(doi, "local")
        stamp = self.stamp(row)
        if doc and doc.stamp == stamp:
            return doc, False
        miss = self.root / f"{self.key(doi)}.miss"
        if not extract or read_json(miss) == stamp:
            return None, False
        complete = True
        for path in row["papers"]:
            try:
                if doc := read_pdf(doi, row.get("title", ""), path):
                    doc.stamp = stamp
                    self.save(doc)
                    return doc, True
            except (OSError, subprocess.SubprocessError):
                complete = False
        if complete:
            safe_write(miss, stamp)
        return None, False
