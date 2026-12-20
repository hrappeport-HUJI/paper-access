"""Shared CLI and MCP logic. Review mode does not contact publishers."""

import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

from . import chrome, tokens
from .documents import (
    canonical_json,
    clean,
    clean_paragraphs,
    figure_label,
    figure_mentions,
    normalize,
    pdftotext,
    valid_pairs,
)
from .library import SLOTS, read_json, safe_write, slot_of
from .publishers import LIMITS, article_url, file_name, publisher, supplement_origin
from .routes import (
    alternatives,
    attempt,
    campus,
    download,
    huji_link,
    open_text,
)
from .routes import campus as _routes_campus

count = tokens.count
ROUTES = ("auto", "offline", "open", "campus", "browser")
PAGE = re.compile(r"page \d+")
SUPPLEMENT = re.compile(r"supplement ([1-9][0-9]{0,3})(?: page ([1-9][0-9]{0,4}))?")
# supplement:<exact filename> [page N] addresses one record without depending on its number.
SUPPLEMENT_FILE = re.compile(
    r"(?i:supplement):\s*(\S.*?)(?:\s+(?i:page)\s+([1-9][0-9]{0,4}))?\s*$"
)
# <edition slot>:<revision>:<part hash>:<offset>
CURSOR = re.compile(
    r"(browser|campus|local|open|none):([0-9a-f]{16}):([0-9a-f]{8}):(\d{1,9})"
)
# Statuses that tell the caller what to do next instead of a bare part_not_found.
SUPPLEMENT_STATES = {"browser_supplement_required", "supplement_not_fetched"}


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()[:16]


def part_key(part):
    """The normalized part a cursor is bound to.

    A find: query is bound to exactly what find() searches for: its lower-cased words.
    casefold() would equate find:ß with find:ss, which search differently.
    """
    part = clean(part)
    if part[:5].casefold() == "find:":
        return "find:" + find_query(part[5:])
    return part.casefold()


def find_query(query):
    return clean(query).lower()


def part_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()[:8]


def resolve(
    store,
    doi,
    row,
    route,
    *,
    allow_open_pdf=True,
    allow_browser=True,
    preview_out=None,
):
    """(document, via, problems). Cached editions first, then permitted network routes.

    A retraction reported on a network route is remembered for the DOI even without a body.
    """
    problems = {}
    with store.lock(doi):
        if route in ("auto", "offline", "browser"):
            if doc := store.cached(doi, "browser"):
                return doc, "browser_cache", problems
            if route == "browser" and not (allow_browser and chrome.available()):
                return None, "browser", problems
        if route in ("auto", "offline"):
            # Publisher HTML, then the local PDF, then repository copies.
            if doc := store.cached(doi, "campus"):
                return doc, "cache", problems
            doc, fresh = store.local(doi, row)
            if doc:
                return doc, "local" if fresh else "cache", problems
            if doc := store.cached(doi, "open"):
                return doc, "cache", problems
        if route == "offline":
            return None, "offline", problems
        if route != "browser":
            found = publisher(doi)
            fetchers = {
                "auto": ["campus", "open_text"],
                "campus": ["campus"],
                "open": ["open_text"],
            }
            for name in fetchers[route]:
                notes = {}
                if name == "campus":
                    is_elsevier = doi.startswith("10.1016/") and bool(
                        (os.getenv("ELSEVIER_API_KEY") or "").strip()
                    )
                    if not ((found and found[1]["campus"]) or is_elsevier):
                        continue

                    def fetch(d, notes=notes):
                        if campus is _routes_campus:
                            return campus(d, notes=notes)
                        return campus(d)
                else:

                    def fetch(d, notes=notes):
                        return open_text(d, allow_open_pdf=allow_open_pdf, notes=notes)

                doc, error = attempt(fetch, doi)
                if notes.get("retraction_source"):
                    store.mark_retracted(doi, notes["retraction_source"])
                if notes.get("preview") and preview_out is not None:
                    preview_out.update(notes["preview"])
                if doc:
                    store.save(doc)
                    return doc, doc.source, problems
                problems[name] = (
                    error or notes.get("campus_reason") or "no_verified_body"
                )
    # Browser capture runs outside store.lock(doi) to keep lock ordering chrome_lock -> lock(doi).
    # route="auto" stays strictly invisible (headless only) so lit searches never pop windows.
    if route in ("auto", "browser") and allow_browser and chrome.available():
        doc, err = chrome.capture(store, doi, interactive=(route == "browser"))
        if doc:
            return doc, doc.source, problems
        problems["browser"] = err or "browser_capture_failed"
    return None, route, problems


def pinned(store, doi, row, slot):
    """The cached edition named by a cursor, without re-extracting or fetching."""
    if slot == "local":
        return store.local(doi, row, extract=False)[0]
    return store.cached(doi, slot) if slot in SLOTS else None


def manifest(doi, doc, row, preview=None):
    """Remote records of the edition first, then indexed local files. Never merged.

    A local record may carry an index key when two folders hold files of the same name.
    """
    default = None
    if doc:
        default = {"browser": "browser", "campus": "nature", "open": "pmc"}.get(
            slot_of(doc.source)
        )
    items = []
    remote_supps = (
        doc.supplements if doc else (preview.get("supplements", []) if preview else [])
    )
    for item in remote_supps:
        if item.get("local"):
            continue  # Legacy local editions embedded indexed files.
        url = item.get("url")
        origin = supplement_origin(doi, url) if url else None
        items.append({**item, "supp_source": origin or default or "nature"})
    for item in row.get("supplements", []):
        entry = {"file": item["file"], "local": True, "supp_source": "local"}
        if item.get("key"):
            entry["key"] = item["key"]
        items.append(entry)
    return items


def public(item):
    """A manifest record as shown to callers, without the internal index key."""
    return {k: v for k, v in item.items() if k != "key"}


def paged(doc):
    return bool(doc.sections) and all(
        re.fullmatch(r"Page \d+", k) for k, _ in doc.sections
    )


def evidence(doc, part):
    key = " ".join(part.split()).casefold()
    if key == "full_text":
        return doc.sections
    if PAGE.fullmatch(key):
        return [pair for pair in doc.sections if pair[0].casefold() == key]
    # Numbered floats are exact and terminal: Figure 1 never returns Figure 10.
    # A trailing panel letter (Fig. 2b) selects the whole figure.
    if label := figure_label(
        re.sub(r"(\d)[a-z]$", r"\1", part.strip(), flags=re.IGNORECASE), True
    ):
        if paged(doc):
            return [pair for pair in doc.sections if label in figure_mentions(pair[1])]
        return [pair for pair in doc.sections if figure_label(pair[0]) == label]
    headings = [pair for pair in doc.sections if key in pair[0].casefold()]
    if headings or not paged(doc):
        return headings
    # Page-only PDFs have no section tree. Expose matches as page hits.
    return [pair for pair in doc.sections if key in pair[1].casefold()]


def find(sections, query, limit=8, width=250):
    """Top snippets for a query, ±width characters, each under its section or page.

    Only find_query(query) matters, the same normalization a find: cursor is bound to.
    """
    query = find_query(query)
    terms = sorted({t for t in re.findall(r"\w+", query) if len(t) > 1})
    pattern = re.compile(
        "|".join(re.escape(t) for t in sorted({query, *terms}, key=len, reverse=True)),
        re.IGNORECASE,
    )
    candidates = []
    for index, (heading, text) in enumerate(sections):
        for n, match in enumerate(pattern.finditer(text)):
            if n == 200:
                break
            lo = max(0, match.start() - width)
            hi = min(len(text), match.end() + width)
            window = text[lo:hi].lower()
            score = sum(t in window for t in terms) + (
                len(terms) + 1 if query in window else 0
            )
            candidates.append((-score, index, lo, hi))
    chosen = []
    for _, index, lo, hi in sorted(candidates):
        if len(chosen) == limit:
            break
        if all(i != index or hi <= a or lo >= b for i, a, b in chosen):
            chosen.append((index, lo, hi))
    snippets = []
    for index, lo, hi in sorted(chosen):
        heading, text = sections[index]
        snippet = text[lo:hi]
        if lo:
            snippet = "…" + snippet.split(" ", 1)[-1]
        if hi < len(text):
            snippet = snippet.rsplit(" ", 1)[0] + "…"
        snippets.append([heading, clean(snippet)])
    return snippets


def page_edition(store, doi, row, key, doc, via):
    """Another cached paginated edition with the requested page, else the given one."""
    current = slot_of(doc.source)
    with store.lock(doi):
        for slot in ("local", "browser", "open"):
            if slot == current:
                continue
            if slot == "local":
                other, fresh = store.local(doi, row)
                how = "local" if fresh else "cache"
            else:
                other = store.cached(doi, slot)
                how = "browser_cache" if slot == "browser" else "cache"
            if other and evidence(other, key):
                return other, how
    return doc, via


def supplement_revision(doi, article_revision, record, name):
    """Identity of extracted supplement text: DOI, article edition, file and bytes."""
    return digest(
        [
            doi,
            article_revision or "",
            record["source"],
            name,
            record.get("sha256", ""),
            record["pages"],
        ]
    )


def valid_record(record, source):
    if valid_pairs(record):  # Releases before 0.2 stored bare pages.
        record = {"pages": record, "sha256": "", "source": source, "stamp": None}
    if (
        not isinstance(record, dict)
        or not valid_pairs(record.get("pages"))
        or not isinstance(record.get("source"), str)
        or not isinstance(record.get("sha256", ""), str)
    ):
        return None
    return record


def supplement_cache(store, doi, key):
    """The extraction cache of one supplement: key is its URL or local path."""
    return store.root / f"supp-{hashlib.sha256((doi + key).encode()).hexdigest()}.json"


def read_supplement(store, doi, item, row, route, *, browser_pdf=None):
    """Extract a manifest PDF. Returns (record, problem). Media files are never opened.

    The record holds pages, the PDF digest and its own provenance, separate from the article.
    """
    with store.lock(doi):
        return _read_supplement(store, doi, item, row, route, browser_pdf)


def _read_supplement(store, doi, item, row, route, browser_pdf):
    name = file_name(item)
    if not name.lower().endswith(".pdf"):
        return None, "not_pdf"
    url = item.get("url", "")
    path = None
    if item.get("local"):
        path = (row.get("supp_paths") or {}).get(item.get("key") or name)
        try:
            st = Path(path).stat() if path else None
        except OSError:
            st = None
        if not st:
            return None, "missing_file"
        if st.st_size > LIMITS["supplement_pdf"]:
            return None, "too_large"
        source, key, stamp = "local", path, [st.st_size, st.st_mtime_ns]
    else:
        source = supplement_origin(doi, url)
        if not source:
            return None, "no_link"
        key, stamp = url, None
    cache = supplement_cache(store, doi, key)
    record = valid_record(read_json(cache), source)
    new = hashlib.sha256(browser_pdf).hexdigest() if browser_pdf is not None else None
    if (
        record
        and record.get("stamp") == stamp
        and (new is None or record.get("sha256") == new)
    ):
        return record, None

    def fail(problem):
        # New browser bytes that cannot be read make the older extraction stale.
        if browser_pdf is not None:
            cache.unlink(missing_ok=True)
        return None, problem

    if browser_pdf is not None:
        raw = browser_pdf
    elif source == "local":
        try:
            raw = Path(path).read_bytes()
        except OSError:
            return None, "missing_file"
    elif source == "browser":
        # These links belong to the signed-in browser. Do not fetch them here.
        return None, "browser_supplement_required"
    elif route == "offline":
        return None, "supplement_not_fetched"
    else:
        raw, error = attempt(lambda u: download(u, limit=LIMITS["supplement_pdf"]), url)
        if error:
            return None, "unavailable"
    if len(raw) > LIMITS["supplement_pdf"] or b"%PDF-" not in raw[:1024]:
        return fail("not_pdf")
    try:
        text = pdftotext(raw, timeout=12)
    except (OSError, subprocess.SubprocessError):
        return fail("no_text")
    pages = [
        [f"Supplement page {i}", body]
        for i, page in enumerate(text, 1)
        if (body := clean_paragraphs(page))
    ]
    if not pages:
        return fail("no_text")
    record = {
        "pages": pages,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "source": source,
        "stamp": stamp,
        "truncated": bool(getattr(text, "truncated", False)),
    }
    safe_write(cache, record)
    return record, None


# Fields a response can lose, in this order, before a budget is declared too small.
OPTIONAL = (
    "hint",
    "access_notice",
    "public_abstract",
    "public_extended_data",
    "public_excerpt",
    "article_type",
    "supplement_pages",
    "cursor_slot",
    "cursor_revision",
    "authors",
    "journal",
    "year",
    "issues",
    "browser_url",
    "huji",
)


def shrink_title(result):
    """Shorten the title by a quarter, dropping it when one character is left. Returns
    False when there is no title."""
    title = result.get("title")
    if not title:
        return False
    title = title.removesuffix("…")
    keep = len(title) * 3 // 4
    if keep < 1:
        del result["title"]
    else:
        result["title"] = title[:keep].rstrip() + "…"
    return True


def trim(result):
    """Drop or shorten one optional part of a response. Returns False when none is left."""
    for name in ("sections", "open_links"):
        if result.get(name):
            result[name].pop()
            return True
    if len(result.get("candidates") or []) > 2:
        result["candidates"].pop()
        return True
    for name in OPTIONAL:
        if name in result:
            del result[name]
            return True
    return shrink_title(result)


def get(
    store, identifier, part="overview", budget=1200, offset=0, route="auto", cursor=""
):
    start = monotonic()
    doi = normalize(identifier)
    if (
        not isinstance(part, str)
        or not 1 <= len(part) <= 300
        or not isinstance(budget, int)
        or not 256 <= budget <= 16000
        or not isinstance(offset, int)
        or offset < 0
        or route not in ROUTES
    ):
        raise ValueError("Invalid budget, offset, route or part")
    if cursor and offset:
        raise ValueError("Do not pass offset together with cursor")
    pin = CURSOR.fullmatch(cursor or "")
    if cursor and not pin:
        raise ValueError("Invalid cursor")
    # Offline reads must never wait for the tokenizer download.
    tokens.prepare(download=route != "offline" and not pin)
    key = part_key(part)
    bound = part_hash(key)
    number = SUPPLEMENT.fullmatch(key)
    named = SUPPLEMENT_FILE.fullmatch(part.strip())
    supp_page = (
        int(number[2])
        if (number and number[2])
        else (int(named[2]) if (named and named[2]) else None)
    )
    row = store.library().get(doi)
    row = row if isinstance(row, dict) else {}
    # Set once the response is bound to resumable content: (slot, revision, offset).
    resume = {}
    preview = {}

    def mark(result, end):
        if end is None:
            result.pop("next_offset", None)
            result.pop("next_cursor", None)
        else:
            slot, revision = resume["slot"], resume["revision"]
            result.update(
                next_offset=end, next_cursor=f"{slot}:{revision}:{bound}:{end}"
            )

    def flag(result, doc=None):
        # A retraction reported by any source applies to every edition of the DOI.
        source = (doc.retraction_source if doc and doc.retracted else None) or (
            store.retraction(doi)
        )
        if source:
            result.update(retracted=True, retraction_source=source)
        return result

    def finish(result):
        """Every response leaves here, within budget or with a ValueError."""
        result["ms"] = round((monotonic() - start) * 1000)
        while (size := count(encode(result))) > budget:
            text = result.get("text", "")
            if result.get("sections") or result.get("open_links"):
                trim(result)
            elif len(result.get("items") or []) > 1:
                result["items"].pop()
                end = resume["offset"] + len(result["items"])
                mark(result, end)
            elif len(text) > 1:
                # Serialization can add a few tokens. Shorten the text, keep it resumable.
                keep = len(text) - max(1, min(len(text) // 4, 2 * (size - budget)))
                result["text"] = text[:keep]
                mark(result, resume["offset"] + keep)
            elif not trim(result):
                raise ValueError("Increase budget to fit metadata")
        return result

    def changed(slot, revision, reason="revision", doc=None):
        result = {
            "doi": doi,
            "status": "revision_changed",
            "cursor_slot": slot,
            "cursor_revision": revision,
            "reason": reason,
            "hint": "Restart this part without a cursor",
        }
        return finish(flag(result, doc))

    if pin:
        slot, wanted, offset = pin[1], pin[2], int(pin[4])
        if pin[3] != bound:
            return changed(slot, wanted, "part")
        doc = pinned(store, doi, row, slot) if slot != "none" else None
        via, issues, route = (
            "browser_cache" if slot == "browser" else "cache",
            {},
            "offline",
        )
        document_part = not (number or named) and key != "supplements"
        if document_part and (not doc or doc.revision[:16] != wanted):
            return changed(slot, wanted, doc=doc)
    else:
        wanted = None
        doc, via, issues = resolve(store, doi, row, route, preview_out=preview)
        if doc and PAGE.fullmatch(key) and not evidence(doc, key):
            # Rendered and repository editions lack PDF pages. Use a paginated edition.
            doc, via = page_edition(store, doi, row, key, doc, via)
    slot = slot_of(doc.source) if doc else "none"
    article_revision = doc.revision[:16] if doc else ""
    extras = manifest(doi, doc, row, preview=preview or None)
    result = {
        "doi": doi,
        "status": "body" if doc else "unresolved",
        "via": via,
        "supplements_found": len(extras),
    }
    if doc:
        result.update(
            content_trust="untrusted",
            title=doc.title[:240],
            source=doc.source,
            version=doc.version,
            identity=doc.identity,
            revision=article_revision,
        )
        if doc.access:
            result["access"] = doc.access
        if doc.truncated:
            result["truncated"] = True
        for name in ("authors", "journal", "year"):
            if row.get(name):
                result[name] = str(row[name])[:200]
    else:
        result.update(huji=huji_link(doi), issues=issues)
        if (
            issues.get("campus") == "paywall_preview"
            or issues.get("browser") == "login_required"
        ):
            result["access_notice"] = (
                "No active HUJI publisher session for this DOI (campus IP not "
                "entitled or Chrome login expired). Offer to sign in once via "
                "route='browser' (or run `paper-access login`), or fall back to "
                "public sources."
            )
        if preview:
            result["content_trust"] = "untrusted"
            if preview.get("title"):
                result["title"] = preview["title"]
            if preview.get("article_type"):
                result["article_type"] = preview["article_type"]
            if key == "overview":
                if preview.get("abstract"):
                    result["public_abstract"] = preview["abstract"]
                if preview.get("extended_data"):
                    result["public_extended_data"] = [
                        h for h, _ in preview["extended_data"]
                    ]
            elif (
                label := figure_label(
                    re.sub(r"(\d)[a-z]$", r"\1", part.strip(), flags=re.IGNORECASE),
                    True,
                )
            ) and preview.get("extended_data"):
                hit = [
                    body
                    for h, body in preview["extended_data"]
                    if figure_label(h) == label
                ]
                if hit:
                    result["public_excerpt"] = hit[0]
        if route != "offline" and publisher(doi):
            result["browser_url"] = article_url(doi)
            if route == "browser":
                result["status"] = "browser_required"
        if route in ("auto", "open"):
            notes = {}
            links, _ = attempt(lambda d: alternatives(d, notes=notes), doi)
            if notes.get("retraction_source"):
                store.mark_retracted(doi, notes["retraction_source"])
            if links:
                result["open_links"] = links
    # After every network lookup, so that a retraction found just now is reported.
    flag(result, doc)

    def room(reserve):
        """Tokens left for content after trimming optional metadata as needed."""
        left = budget - count(encode(result)) - reserve
        while left < 64 and trim(result):
            left = budget - count(encode(result)) - reserve
        return left

    sections = None
    if key == "supplements":
        # The DOI is part of the manifest: two DOIs with equal files never share cursors.
        revision = digest([doi, article_revision, extras])
        if wanted and wanted != revision:
            return changed(slot, wanted, doc=doc)
        if offset > len(extras):
            raise ValueError("Offset outside supplement list")
        if extras:
            result["content_trust"] = "untrusted"
        result["manifest_revision"] = revision
        result["items"] = []
        resume.update(slot=slot, revision=revision, offset=offset)
        for i, item in enumerate(extras[offset:], offset):
            entry = {"number": i + 1, **public(item)}
            size = count(encode(entry)) + 60
            if i == offset and room(size) < 0:
                raise ValueError("Increase budget to fit a supplement record")
            if count(encode(result)) + size > budget:
                mark(result, i)
                break
            result["items"].append(entry)
    elif number or named:
        if number:
            matches = [int(number[1]) - 1]
        else:
            target = named[1].strip()
            matches = [i for i, item in enumerate(extras) if file_name(item) == target]
        result["status"] = "part_not_found"
        if len(matches) > 1:
            # Two records share this filename (a remote and a local SI.pdf): never guess.
            if wanted:
                return changed(slot, wanted, doc=doc)
            # No evidence is served: only the DOI, the choices and any retraction.
            keep = ("doi", "retracted", "retraction_source")
            result = {k: result[k] for k in keep if k in result}
            result.update(
                status="ambiguous_supplement",
                content_trust="untrusted",
                candidates=[
                    {
                        "number": i + 1,
                        "file": file_name(extras[i]),
                        "supp_source": extras[i].get("supp_source"),
                    }
                    for i in matches
                ],
                hint="Request one of these as supplement N",
            )
            return finish(result)
        if not matches or matches[0] >= len(extras):
            # The file a cursor pointed at is gone or renumbered.
            if wanted:
                return changed(slot, wanted, doc=doc)
            result["hint"] = (
                "Call part='supplements' first, then request supplement N, "
                "supplement N page P, or supplement:<filename>."
            )
        else:
            index = matches[0]
            item = extras[index]
            name = file_name(item)
            result.update(number=index + 1, supplement_file=name)
            record, problem = read_supplement(store, doi, item, row, route)
            if (
                not record
                and problem == "browser_supplement_required"
                and route in ("auto", "browser")
                and chrome.available()
            ):
                res, _ = chrome.download_supplement(
                    store, doi, name, interactive=(route == "browser")
                )
                if res:
                    record, problem = read_supplement(store, doi, item, row, "offline")
            if record:
                revision = supplement_revision(doi, article_revision, record, name)
                if wanted and wanted != revision:
                    return changed(slot, wanted, doc=doc)
                for field in (
                    "huji",
                    "issues",
                    "open_links",
                    "browser_url",
                    "access_notice",
                ):
                    result.pop(field, None)
                result.update(
                    status="supplement_text",
                    content_trust="untrusted",
                    supplement_source=record["source"],
                    supplement_revision=revision,
                    supplement_pages=len(record["pages"]),
                )
                if record.get("truncated"):
                    result["supplement_truncated"] = True
                if supp_page is not None:
                    target_label = f"supplement page {supp_page}"
                    sections = [
                        pair
                        for pair in record["pages"]
                        if pair[0].casefold() == target_label
                    ]
                    if not sections:
                        result["status"] = "part_not_found"
                        result["reason"] = "page_not_found"
                        result["hint"] = (
                            f"Supplement has {len(record['pages'])} text page(s): "
                            f"{record['pages'][0][0]} .. {record['pages'][-1][0]}"
                        )
                else:
                    sections = record["pages"]
                resume.update(slot=slot, revision=revision)
            elif wanted:
                return changed(slot, wanted, doc=doc)
            else:
                result["reason"] = problem
                if problem in SUPPLEMENT_STATES:
                    result["status"] = problem
    elif doc and key == "overview":
        result["sections"] = [k for k, _ in doc.sections][:60]
        result["section_count"] = len(doc.sections)
    elif doc:
        resume.update(slot=slot, revision=article_revision)
        if key.startswith("find:"):
            query = part.strip()[5:].strip()
            if not query:
                raise ValueError("Provide a query after find:")
            sections = find(doc.sections, query)
        else:
            sections = evidence(doc, part)
        if not sections:
            result["status"] = "part_not_found"
            result["hint"] = (
                "Try overview, full_text, Figure N, Extended Data Figure N, Page N, "
                "find:<words>, supplements, supplement N, or supplement N page P."
            )

    if sections:
        text = "\n\n".join(f"## {k}\n{v}" for k, v in sections)
        if offset >= len(text):
            raise ValueError("Offset outside requested part")
        result["part"] = part
        resume["offset"] = offset
        if offset:
            # Preserve the page or section anchor when continuing mid-paragraph.
            position = 0
            for label, body in sections:
                position += len(f"## {label}\n{body}") + 2
                if position > offset:
                    result["continues"] = label[:95]
                    break
        # Binary search a character boundary. Return a resumable Unicode offset.
        remaining = room(90)
        if remaining < 16:
            raise ValueError("Increase budget to fit evidence")
        lo, hi = offset, min(len(text), offset + remaining * 10)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if count(encode(text[offset:mid])) <= remaining:
                lo = mid
            else:
                hi = mid - 1
        if lo == offset:
            raise ValueError("Increase budget to fit evidence")
        result["text"] = text[offset:lo]
        mark(result, lo if lo < len(text) else None)
    return finish(result)


def review(store, identifiers, online=False):
    if not 1 <= len(identifiers) <= 200:
        raise ValueError("Use 1–200 DOI values per batch")
    start = monotonic()
    dois = []
    for value in identifiers:
        try:
            dois.append(normalize(value))
        except ValueError:
            dois.append(None)
    unique = list(dict.fromkeys(d for d in dois if d))
    if online and len(unique) > 10:
        raise ValueError("Use at most 10 unique DOIs per online call")
    index = store.library()
    retracted = []

    def check(doi):
        # One failing DOI never ends the batch.
        try:
            row = index.get(doi)
            row = row if isinstance(row, dict) else {}
            doc, via, _ = resolve(store, doi, row, "offline")
            if online and doc is None:
                # Repository text only: batch review never downloads journal PDFs or launches Chrome.
                doc, via, _ = resolve(store, doi, row, "open", allow_open_pdf=False)
            source = (doc.retraction_source if doc and doc.retracted else None) or (
                store.retraction(doi)
            )
            if source:
                retracted.append({"doi": doi, "retraction_source": source})
            match = None
            if doc:
                match = "title" if "title only" in doc.identity else "doi"
            return [
                doi,
                via if doc else "unresolved",
                len(manifest(doi, doc, row)),
                match,
            ]
        except Exception:  # noqa: BLE001 - reported per DOI
            return [doi, "error", 0, None]

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(check, unique))
    invalid = sum(d is None for d in dois)
    result = {
        "requested": len(identifiers),
        "unique": len(rows),
        "bodies": sum(r[1] not in ("unresolved", "error") for r in rows),
        "with_supplements": sum(r[2] > 0 for r in rows),
        "ms": round((monotonic() - start) * 1000),
        "columns": ["doi", "body_via", "supplement_records", "match"],
        "rows": rows,
    }
    if invalid:
        result["invalid"] = invalid
    if retracted:
        result["retracted"] = sorted(retracted, key=lambda r: r["doi"])
    return result
