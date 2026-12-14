"""Shared CLI and MCP logic. Review mode does not contact publishers."""

import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from time import monotonic

import tiktoken

from .documents import clean, normalize
from .library import safe_write
from .routes import (
    alternatives,
    attempt,
    campus,
    download,
    huji_link,
    open_text,
    publisher,
)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@lru_cache(maxsize=1)
def tokenizer():
    return tiktoken.get_encoding("o200k_base")


def count(text):
    return len(tokenizer().encode_ordinary(text))


def resolve(store, doi, row, route):
    problems = {}
    with store.lock(doi):
        if route in ("auto", "offline", "browser"):
            if doc := store.cached(doi, browser=True):
                return doc, "browser_cache", problems
            if route == "browser":
                return None, "browser", problems
        if route in ("auto", "offline"):
            if doc := store.cached(doi):
                return doc, "cache", problems
            if doc := store.local(doi, row):
                store.save(doc)
                return doc, "local", problems
        if route == "offline":
            return None, "offline", problems
        routes = {"auto": [campus, open_text], "campus": [campus], "open": [open_text]}[
            route
        ]
        for fetch in routes:
            if fetch == campus and not publisher(doi).startswith(
                "https://www.nature.com/"
            ):
                continue
            doc, error = attempt(fetch, doi)
            if doc:
                store.save(doc)
                return doc, doc.source, problems
            problems[fetch.__name__] = error or "no_verified_body"
        return None, route, problems


def manifest(doc, row):
    items = [dict(item) for item in doc.supplements] if doc else []
    for item in row.get("supplements", []):
        match = next(
            (
                f
                for f in items
                if item.get("file")
                and (f.get("file") or f.get("url", "").split("/")[-1]) == item["file"]
            ),
            None,
        )
        if match is not None:
            match.update(item)
        elif item not in items:
            items.append(item)
    return items


def evidence(doc, part):
    if part == "full_text":
        return doc.sections
    key = part.casefold()
    if re.fullmatch(r"page \d+", key):
        return [pair for pair in doc.sections if pair[0].casefold() == key]
    if match := re.fullmatch(r"fig(?:ure|\.)?\s*(\d+)", key):
        pattern = rf"fig(?:ure|\.)?\s*{match[1]}\b"
        matches = [
            pair for pair in doc.sections if re.match(pattern, pair[0], re.IGNORECASE)
        ]
        if matches:
            return matches
    exact = [pair for pair in doc.sections if key in pair[0].casefold()]
    if exact:
        return exact
    # Page-only PDFs have no section tree. Expose matches as page hits.
    if doc.source == "local":
        return [pair for pair in doc.sections if key in pair[1].casefold()]
    return []


def read_supplement(store, doi, item, row, route, *, browser_pdf=None):
    """Only fetch files from publisher/PMC manifests. Return page text, never execute media."""
    name = item.get("file") or item.get("url", "").split("/")[-1]
    if not name.lower().endswith(".pdf"):
        return None
    url = item.get("url", "")
    if item.get("local"):
        source = row.get("supp_paths", {}).get(name)
        if not source:
            return None
        path = Path(source)
        if not path.is_file() or path.stat().st_size > 16_000_000:
            return None
        key = source + str(path.stat().st_mtime_ns)
    elif url.startswith(
        ("https://www.science.org/doi/suppl/", "https://www.pnas.org/doi/suppl/")
    ):
        key = url
        # These links belong to the signed-in browser. Do not re-fetch them.
        route = "offline"
    elif url.startswith(
        (
            "https://pmc-oa-opendata.s3.amazonaws.com/PMC",
            "https://static-content.springer.com/esm/",
            "https://media.springernature.com/",
        )
    ):
        key = url
    else:
        return None
    cached = store.root / (
        "supp-" + hashlib.sha256((doi + key).encode()).hexdigest() + ".json"
    )
    if cached.exists():
        return json.loads(cached.read_text())
    if browser_pdf is not None:
        raw = browser_pdf
    elif item.get("local"):
        raw = path.read_bytes()
    elif route == "offline":
        return None
    else:
        raw, error = attempt(lambda u: download(u, limit=16_000_000), url)
        if error:
            return None
    if b"%PDF-" not in raw[:1024]:
        return None
    try:
        text = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-raw", "-", "-"],
            input=raw,
            timeout=12,
            capture_output=True,
            check=True,
        ).stdout.decode("utf8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    pages = [
        [f"Supplement page {i}", clean(page)]
        for i, page in enumerate(text.split("\f"), 1)
        if clean(page)
    ]
    if not pages:
        return None
    safe_write(cached, pages)
    return pages


def get(store, identifier, part="overview", budget=1200, offset=0, route="auto"):
    start = monotonic()
    doi = normalize(identifier)
    if not 256 <= budget <= 16000 or offset < 0 or not 1 <= len(part) <= 80:
        raise ValueError("Invalid budget, offset or part")
    row = store.library().get(doi, {})
    if (
        part.startswith("supplement")
        and row.get("supplements")
        and route == "auto"
        and not store.cached(doi, browser=True)
    ):
        route = "offline"
    doc, via, issues = resolve(store, doi, row, route)
    if (
        doc
        and via == "browser_cache"
        and route in {"auto", "offline"}
        and re.fullmatch(r"page \d+", part, re.IGNORECASE)
    ):
        alternate = store.cached(doi)
        if not alternate or alternate.source != "local":
            alternate = store.local(doi, row)
        if alternate and evidence(alternate, part):
            doc, via = alternate, "local"
    extras = manifest(doc, row)
    result = {
        "doi": doi,
        "status": "body" if doc else "unresolved",
        "via": via,
        "supplements_found": len(extras),
    }
    if doc:
        result.update(
            title=doc.title[:240],
            source=doc.source,
            version=doc.version,
            identity=doc.identity,
        )
        if doc.access:
            result["access"] = doc.access
        if doc.text_sha256:
            result["revision"] = doc.text_sha256[:12]
    else:
        result.update(huji=huji_link(doi), issues=issues)
        if route != "offline" and not publisher(doi).startswith("https://doi.org/"):
            result["browser_url"] = publisher(doi)
            if route == "browser":
                result["status"] = "browser_required"
        if route in {"auto", "open"} and "retracted" not in issues.values():
            links, _ = attempt(alternatives, doi)
            if links:
                result["open_links"] = links
    requested = re.fullmatch(r"supplement ([1-9][0-9]{0,3})", part, re.IGNORECASE)
    if part == "supplements":
        result["items"] = []
        for i, item in enumerate(extras[offset:], offset):
            if count(encode(result)) + count(encode(item)) + 40 > budget:
                result["next_offset"] = i
                break
            result["items"].append({"number": i + 1, **item})
        if result.get("next_offset") == offset:
            raise ValueError("Increase budget to fit a supplement record")
    elif doc and part == "overview":
        result["sections"] = [k for k, _ in doc.sections][:60]
        result["section_count"] = len(doc.sections)
    elif doc or requested:
        if requested:
            index = int(requested[1]) - 1
            sections = []
            if index < len(extras):
                item = extras[index]
                result["supplement_file"] = (
                    item.get("file") or item.get("url", "").split("/")[-1]
                )[:130]
                sections = read_supplement(store, doi, item, row, route)
                if sections:
                    result["status"] = "supplement_text"
                    result.pop("open_links", None)
                    result.pop("huji", None)
                    result.pop("issues", None)
        else:
            sections = evidence(doc, part)
        if not sections:
            result["status"] = "part_not_found"
            if (
                requested
                and index < len(extras)
                and item.get("file", "").lower().endswith(".pdf")
                and item.get("url", "").startswith(
                    (
                        "https://www.science.org/doi/suppl/",
                        "https://www.pnas.org/doi/suppl/",
                    )
                )
            ):
                result.update(status="browser_supplement_required", number=index + 1)
        else:
            text = "\n\n".join(f"## {k}\n{v}" for k, v in sections)
            result["part"] = part
            if offset:
                # Preserve the page or section anchor when continuing mid-paragraph.
                position = 0
                for label, body in sections:
                    position += len(f"## {label}\n{body}") + 2
                    if position > offset:
                        result["continues"] = label[:95]
                        break
            # Binary search a character boundary. Return a resumable Unicode offset.
            if offset >= len(text):
                raise ValueError("Offset outside requested part")
            remaining = budget - count(encode(result)) - 35
            if remaining < 16:
                raise ValueError("Increase budget to fit evidence")
            lo, hi = offset, min(len(text), offset + remaining * 10)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if count(encode(text[offset:mid])) <= remaining:
                    lo = mid
                else:
                    hi = mid - 1
            result["text"] = text[offset:lo]
            if lo < len(text):
                result["next_offset"] = lo
    result["ms"] = round((monotonic() - start) * 1000)
    while count(encode(result)) > budget:
        if result.get("sections"):
            result["sections"].pop()
        elif result.get("open_links"):
            result["open_links"].pop()
        else:
            raise ValueError("Increase budget to fit metadata")
    return result


def review(store, identifiers, online=False):
    if not 1 <= len(identifiers) <= 200:
        raise ValueError("Use 1–200 DOI values per batch")
    start = monotonic()
    dois = list(dict.fromkeys(normalize(d) for d in identifiers))
    if online and len(dois) > 10:
        raise ValueError("Use at most 10 unique DOIs per online call")
    index = store.library()

    def check(doi):
        row = index.get(doi, {})
        doc, via, _ = resolve(store, doi, row, "offline")
        if online and doc is None:
            doc, via, _ = resolve(store, doi, row, "open")
        return [
            doi,
            via if doc else "unresolved",
            len(manifest(doc, row)),
            ("title" if doc.identity == "indexed title only" else "doi")
            if doc
            else None,
        ]

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(check, dois))
    return {
        "requested": len(identifiers),
        "unique": len(rows),
        "bodies": sum(r[1] != "unresolved" for r in rows),
        "with_supplements": sum(r[2] > 0 for r in rows),
        "ms": round((monotonic() - start) * 1000),
        "columns": ["doi", "body_via", "supplement_records", "match"],
        "rows": rows,
    }
