"""Shared CLI and MCP logic. Review mode does not contact publishers."""

import hashlib
import io
import json
import re
import sqlite3
import subprocess
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from time import monotonic

import tiktoken

from . import companion, history
from .documents import clean, folded, normalize
from .library import caption_candidates, safe_write
from .routes import (
    alternatives,
    attempt,
    browser_supported,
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


def browser_read(store, doi, problems):
    if browser_supported(doi):
        outcome = companion.request(store, doi)
        if outcome == "captured":
            return store.cached(doi, browser=True)
        if outcome != "disconnected":
            problems["browser"] = outcome
    return None


def resolve(store, doi, row, route, *, touch=False):
    problems = {}
    with store.lock(doi):
        if route in ("auto", "offline", "browser"):
            if doc := store.cached(doi, browser=True, touch=touch):
                return doc, "browser_cache", problems
            if route == "browser":
                if doc := browser_read(store, doi, problems):
                    return doc, "chrome", problems
                return None, "browser", problems
        if route in ("auto", "offline"):
            if doc := store.cached(doi, touch=touch):
                return doc, "cache", problems
            if doc := store.local(doi, row):
                store.save(doc)
                return doc, "local", problems
        if route == "offline":
            return None, "offline", problems
        routes = {"auto": [open_text, campus], "campus": [campus], "open": [open_text]}[
            route
        ]
        for fetch in routes:
            if fetch == campus and not publisher(doi).startswith(
                ("https://www.nature.com/", "https://link.springer.com/")
            ):
                continue
            doc, error = attempt(fetch, doi)
            if doc:
                store.save(doc)
                return doc, doc.source, problems
            problems[fetch.__name__] = error or "no_verified_body"
            if error == "retracted":
                break
        if (
            route == "auto"
            and "retracted" not in problems.values()
            and (doc := browser_read(store, doi, problems))
        ):
            return doc, "chrome", problems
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
        if doc.source == "local":
            # Keep the page anchor and show candidate caption starts before prose
            # mentions. A page can have multiple mentions or multiple columns.
            label = re.compile(
                rf"(?<![\w])(?:fig\.\s*{match[1]}\s*[.|:]|figure\s*{match[1]}(?:\s*[.|:]|\s+(?=[A-Z])))",
                re.IGNORECASE,
            )
            hits = []
            for page, text in doc.sections:
                for m in label.finditer(text):
                    if (
                        text[max(0, m.start() - 14) : m.start()]
                        .lower()
                        .rstrip()
                        .endswith("extended data")
                    ):
                        continue
                    hits.append((page, text[m.start() : m.start() + 900]))
            if hits:
                return hits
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
    if not name.lower().endswith((".pdf", ".zip")):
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
        (
            "https://www.science.org/doi/suppl/",
            "https://www.pnas.org/doi/suppl/",
            "https://journals.asm.org/doi/suppl/",
            "https://onlinelibrary.wiley.com/doi/suppl/",
        )
    ):
        key = url
        # These links belong to the signed-in browser. Do not re-fetch them.
        route = "offline"
    elif url.startswith(
        (
            "https://pmc-oa-opendata.s3.amazonaws.com/PMC",
            "https://pmc.ncbi.nlm.nih.gov/articles/instance/",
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
    with suppress(FileNotFoundError, ValueError):
        pages = json.loads(cached.read_text())
        history.touch(cached)
        return pages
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
    if name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                pdfs = [
                    f
                    for f in bundle.infolist()
                    if f.filename.lower().endswith(".pdf")
                    and not f.filename.startswith("__MACOSX/")
                ]
                if (
                    len(pdfs) != 1
                    or pdfs[0].file_size > 16_000_000
                    or pdfs[0].compress_type
                    not in {zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED}
                    or pdfs[0].flag_bits & 1
                ):
                    return None
                with bundle.open(pdfs[0]) as f:
                    raw = f.read(16_000_001)
                if len(raw) > 16_000_000:
                    return None
        except (
            zipfile.BadZipFile,
            ValueError,
            RuntimeError,
            EOFError,
            OSError,
            zlib.error,
        ):
            return None
    if not raw.startswith(b"%PDF-"):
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


def compare_caption(doc, part, candidate):
    """Only compare with numbered captions from an identified published edition."""

    def prefix(text):
        return folded(
            re.sub(
                r"^\s*fig(?:ure|\.)?\s*\d+\b\s*[.:|-]?\s*",
                "",
                text,
                flags=re.IGNORECASE,
            )
        )[:48]

    key = prefix(candidate)
    if len(key) < 28 or not doc or doc.version != "published":
        return "unverified"
    expected = int(re.search(r"\d+", part)[0])
    numbers = set()
    labels = set()
    for label, caption in doc.sections:
        m = re.fullmatch(r"fig(?:ure|\.)?\s*(\d+)[.:]?", label.strip(), re.IGNORECASE)
        if not m:
            continue
        labels.add(int(m[1]))
        if prefix(caption).startswith(key):
            numbers.add(int(m[1]))
    if len(numbers) == 1:
        n = numbers.pop()
        return (
            "same caption prefix"
            if n == expected
            else f"prefix matches published Figure {n}"
        )
    return "different prefix" if expected in labels and not numbers else "unverified"


def get(
    store,
    identifier,
    part="overview",
    budget=1200,
    offset=0,
    route="auto",
    check_caption="",
):
    start = monotonic()
    doi = normalize(identifier)
    if not 256 <= budget <= 16000 or offset < 0 or not 1 <= len(part) <= 80:
        raise ValueError("Invalid budget, offset or part")
    if check_caption and (
        len(check_caption) > 500
        or not re.fullmatch(r"fig(?:ure|\.)?\s*\d+", part, re.IGNORECASE)
    ):
        raise ValueError(
            "Compare a caption of up to 500 characters with a numbered figure"
        )
    row = store.library().get(doi, {})
    if (
        part.lower().startswith("supplement")
        and row.get("supplements")
        and route == "auto"
        and not store.cached(doi, browser=True)
    ):
        route = "offline"
    history.maintain(store.root)
    if part == "sources":
        if route not in {"open", "auto"}:
            raise ValueError("Use auto or open for source discovery")
        links, error = attempt(lambda key: alternatives(key, extended=True), doi)
        result = {"doi": doi, "status": "leads_only", "items": []}
        if error:
            result["issue"] = error
        for i, item in enumerate((links or [])[offset:], offset):
            if count(encode(result)) + count(encode(item)) + 35 > budget:
                result["next_offset"] = i
                break
            result["items"].append(item)
        if result.get("next_offset") == offset:
            raise ValueError("Increase budget to fit a source")
        result["ms"] = round((monotonic() - start) * 1000)
        return result
    doc, via, issues = resolve(store, doi, row, route, touch=True)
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
    if check_caption:
        result["caption_comparison"] = compare_caption(doc, part, check_caption)
    if doc:
        result.update(
            title=doc.title[:240],
            source=doc.source,
            version=doc.version,
            identity=doc.identity,
        )
        if doc.version != "published" and re.fullmatch(
            r"fig(?:ure|\.)?\s*\d+", part, re.IGNORECASE
        ):
            result["edition_check"] = (
                "Verify figure numbering against published version before citing."
            )
        if doc.access:
            result["access"] = doc.access
        if doc.text_sha256:
            result["revision"] = doc.text_sha256[:12]
    else:
        result.update(huji=huji_link(doi), issues=issues)
        if route != "offline" and browser_supported(doi):
            result["browser_url"] = publisher(doi)
            if route == "browser":
                result["status"] = "browser_required"
        if route in {"auto", "open"} and "retracted" not in issues.values():
            links, _ = attempt(alternatives, doi)
            if links:
                result["open_links"] = links
    requested = re.fullmatch(
        r"supplement ([1-9][0-9]{0,3})(?: page ([1-9][0-9]{0,4}))?", part, re.IGNORECASE
    )
    if part == "supplements":
        if extras:
            result.pop("open_links", None)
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
                if (
                    not sections
                    and route in {"browser", "auto"}
                    and doc
                    and item.get("url", "").startswith(
                        (
                            "https://www.science.org/doi/suppl/",
                            "https://www.pnas.org/doi/suppl/",
                            "https://journals.asm.org/doi/suppl/",
                            "https://onlinelibrary.wiley.com/doi/suppl/",
                        )
                    )
                    and item.get("file", "").lower().endswith(".pdf")
                ):
                    outcome = companion.request(store, doi, index + 1)
                    if outcome == "captured":
                        sections = read_supplement(store, doi, item, row, "offline")
                    elif outcome != "disconnected":
                        result.setdefault("issues", {})["browser"] = outcome
                if not sections and item.get("url", "").startswith(
                    "https://pmc.ncbi.nlm.nih.gov/articles/instance/"
                ):
                    result["download"] = item["url"]
                    result["next"] = (
                        "Open the PMC file in your browser if verification is required."
                    )
                if sections and requested[2]:
                    sections = [
                        x for x in sections if x[0] == f"Supplement page {requested[2]}"
                    ]
                    if not sections:
                        result["status"] = "page_not_found"
                if sections:
                    result["status"] = "supplement_text"
                    result.pop("open_links", None)
                    result.pop("huji", None)
                    result.pop("issues", None)
        else:
            sections = evidence(doc, part)
            if doc.source == "local" and re.fullmatch(
                r"fig(?:ure|\.)?\s*\d+", part, re.IGNORECASE
            ):
                number = re.search(r"\d+", part)[0]
                labels = caption_candidates(store, doc, row, number)
                if labels:
                    sections = [
                        (p + " caption candidate", text) for p, text in labels
                    ] + sections
                result["match"] = "page excerpts, check caption"
        if not sections and result["status"] != "page_not_found":
            result["status"] = "part_not_found"
            if (
                requested
                and index < len(extras)
                and item.get("file", "").lower().endswith(".pdf")
                and item.get("url", "").startswith(
                    (
                        "https://www.science.org/doi/suppl/",
                        "https://www.pnas.org/doi/suppl/",
                        "https://journals.asm.org/doi/suppl/",
                        "https://onlinelibrary.wiley.com/doi/suppl/",
                    )
                )
            ):
                result.update(status="browser_supplement_required", number=index + 1)
        if sections:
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
    browser_issue = result.get("issues", {}).get("browser")
    guidance = {
        "login_pending": "Use the single HUJI tab via Paper Access. Requests resume into cache. Recheck offline.",
        "resuming": "Automatic retry in progress. Recheck offline.",
        "publisher_error": "Publisher error. Try open sources or retry later.",
        "rate_limited": "Publisher rate limit. Try open sources or wait.",
        "subscription_denied": "Publisher indicates a subscription restriction. Try other sources.",
        "access_unconfirmed": "University redirect completed but access is unconfirmed. Try another source.",
        "verification_pending": "Open Paper Access, finish publisher verification yourself, then select Verification done. Recheck offline.",
        "challenge": "A publisher challenge needs human review. Do not retry automatically.",
        "cancelled": "Sign-in stopped. Retry when ready.",
        "queue_full": "Sign-in queue full. Continue after pending requests finish.",
    }
    if browser_issue in guidance:
        result.pop("huji", None)
        result.pop("browser_url", None)
        result["next"] = guidance[browser_issue]
    result["ms"] = round((monotonic() - start) * 1000)
    while count(encode(result)) > budget:
        if result.get("sections"):
            result["sections"].pop()
        elif result.get("open_links"):
            result["open_links"].pop()
        elif result.get("next"):
            result.pop("next")
        elif result.get("issues") and result.get("title"):
            result.pop("title")
        else:
            raise ValueError("Increase budget to fit metadata")
    if result.get("text"):
        with suppress(sqlite3.Error, OSError):
            history.record(store.root, doi, result.get("title") or row.get("title", ""))
    return result


def review(store, identifiers, online=False):
    if not 1 <= len(identifiers) <= 200:
        raise ValueError("Use 1–200 DOI values per batch")
    start = monotonic()
    dois = list(dict.fromkeys(normalize(d) for d in identifiers))
    if online and len(dois) > 10:
        raise ValueError("Use at most 10 unique DOIs per online call")
    history.maintain(store.root)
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
