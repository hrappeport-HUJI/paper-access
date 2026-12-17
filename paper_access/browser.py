"""Validate a narrow rendered article snapshot before making it available to MCP."""

import base64
import binascii
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .documents import (
    Document,
    clean,
    figure_label,
    normalize,
    pdf_document,
    pdftotext,
    substantial,
)
from .library import Store
from .publishers import LIMITS, SAFE_FILE, article_url, publisher, supplement_origin

RENDERED = ("nature", "pnas", "science")


def target(identifier):
    """DOI, article URL and capture mode. Unsupported publishers use the article PDF."""
    doi = normalize(identifier)
    found = publisher(doi)
    mode = "html" if found and found[0] in RENDERED else "pdf"
    return doi, article_url(doi), mode


def same_article(doi, link):
    """The article URL or a canonical publisher redirect (/doi/full/, /doi/abs/)."""
    expected = article_url(doi)
    variants = {expected}
    if "/doi/" in expected:
        variants |= {
            expected.replace("/doi/", f"/doi/{k}/", 1) for k in ("full", "abs")
        }
    return isinstance(link, str) and link.lower() in {v.lower() for v in variants}


def supplement(doi, link):
    """A manifest record for a publisher supplement link, or None if unsafe."""
    origin = supplement_origin(doi, link)
    if origin not in ("nature", "browser"):
        return None
    return {
        "file": urlsplit(link).path.rsplit("/", 1)[1],
        "url": link,
        "supp_source": origin,
    }


def pairs(items):
    if not isinstance(items, list) or len(items) > 500:
        raise ValueError("Invalid sections")
    for row in items:
        if (
            not isinstance(row, list)
            or len(row) != 2
            or not all(isinstance(v, str) and v.strip() for v in row)
            or len(row[0]) > 300
        ):
            raise ValueError("Invalid section")
    return items


def parse(identifier, raw, digest):
    doi, url, mode = target(identifier)
    if mode != "html":
        raise ValueError("Unsupported publisher for rendered capture")
    if len(raw) > LIMITS["capture"] or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Incomplete browser capture")
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("doi"), str)
        or normalize(data["doi"]) != doi
        or not same_article(doi, data.get("url"))
    ):
        raise ValueError("Publisher or DOI mismatch")
    title = data.get("title")
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 700:
        raise ValueError("Missing article title")
    body = pairs(data.get("sections"))
    figures = pairs(data.get("figures"))
    # Abstracts stay readable, but only prose outside them shows an article body.
    if not substantial(body):
        raise ValueError("No substantial article body")
    if not all(figure_label(k, whole=True) == k for k, _ in figures):
        raise ValueError("Invalid figure label")
    links = data.get("supplements")
    if not isinstance(links, list) or len(links) > 500:
        raise ValueError("Invalid supplement manifest")
    files = {}
    for link in links:
        if entry := supplement(doi, link):
            files[link] = entry
    return Document(
        doi,
        title,
        "browser: " + urlsplit(url).hostname,
        "published",
        body + figures,
        list(files.values()),
        "HUJI" if data.get("huji") is True else "publisher",
    )


def receipt(doc):
    return {
        "status": "captured",
        "doi": doc.doi,
        "revision": doc.revision[:16],
        "sections": len(doc.sections),
        "supplements": len(doc.supplements),
        "access": doc.access,
        "files": [s["file"] for s in doc.supplements],
    }


def ingest(store, identifier, raw, digest):
    doc = parse(identifier, raw, digest)
    # Keep browser text as a separate edition. A failed capture leaves all existing copies intact.
    with store.lock(doc.doi):
        store.save(doc)
    return receipt(doc)


def import_download(store, doi, name, path, download_url):
    """Bind a completed browser download to one exact DOI and approved filename."""
    with store.lock(doi):
        return _import_download(store, doi, name, path, download_url)


def _import_download(store, doi, name, path, download_url):
    from .service import read_supplement, supplement_cache, supplement_revision

    doc = store.cached(doi, "browser")
    item = (
        next((s for s in doc.supplements if s.get("file") == name), None)
        if doc
        else None
    )
    if not item or not SAFE_FILE.fullmatch(name):
        raise ValueError("Unknown browser supplement")
    u = urlsplit(download_url)
    args = parse_qs(u.query)
    direct = download_url.lower() == item["url"].lower() and download_url.endswith(
        "/" + name
    )
    if not direct and not (
        u.scheme == "https"
        and u.netloc == urlsplit(article_url(doi)).netloc
        and u.path == "/action/downloadSupplement"
        and [d.lower() for d in args.get("doi", [])] == [doi]
        and args.get("file") == [name]
    ):
        raise ValueError("Download does not match supplement")
    if not name.lower().endswith(".pdf") or not path.is_file():
        raise ValueError("Expected a PDF under 16 MB")
    if path.stat().st_size > LIMITS["supplement_pdf"]:
        # New bytes that cannot be read make an older extraction of this file stale.
        supplement_cache(store, doi, item["url"]).unlink(missing_ok=True)
        return {"status": "too_large", "file": name}
    record, problem = read_supplement(
        store, doi, item, {}, "offline", browser_pdf=path.read_bytes()
    )
    if not record:
        return {"status": problem or "no_text", "file": name}
    return {
        "status": "supplement_text",
        "file": name,
        "pages_with_text": len(record["pages"]),
        "supplement_revision": supplement_revision(
            doi, doc.revision[:16], record, name
        ),
    }


def import_article_pdf(store, identifier, path, url, title=""):
    """Store a browser-downloaded article PDF that identifies this DOI on its opening pages.

    The DOI must be printed there, together with the indexed or page title when one is
    known. A PDF whose first page prints another DOI is rejected.
    """
    doi = normalize(identifier)
    u = urlsplit(url) if isinstance(url, str) else None
    if (
        not u
        or u.scheme != "https"
        or not u.hostname
        or u.username
        or u.password
        or len(url) > 1024
    ):
        raise ValueError("Expected the https URL the browser downloaded")
    if not isinstance(title, str) or len(title) > 700:
        raise ValueError("Invalid title")
    path = Path(path)
    if not path.is_file() or path.stat().st_size > LIMITS["open_pdf"]:
        raise ValueError("Expected a PDF under 40 MB")
    raw = path.read_bytes()
    if b"%PDF-" not in raw[:1024]:
        raise ValueError("Not a PDF")
    row = store.library().get(doi)
    indexed = row.get("title", "") if isinstance(row, dict) else ""
    titles = [t for t in dict.fromkeys((clean(title), clean(indexed))) if t] or [""]
    pages = pdftotext(raw)
    preprint = doi.startswith(("10.1101/", "10.64898/"))
    doc = None
    for wanted in titles:
        doc = pdf_document(
            doi,
            wanted,
            pages,
            source="browser PDF: " + u.hostname.lower(),
            version="preprint" if preprint else "browser PDF",
        )
        if doc and "DOI" in doc.identity:
            break
        doc = None
    if not doc:
        raise ValueError(
            "The PDF does not show this DOI and title with substantial text"
        )
    with store.lock(doi):
        existing = store.cached(doi, "browser")
        if existing and not existing.source.startswith("browser PDF"):
            raise ValueError("A rendered capture exists. It is kept.")
        store.save(doc)
    return receipt(doc)


def receive(store, doi, digest, encoding):
    # The T3 tool transport supplies a pseudo-terminal. Disable echo before
    # accepting text and keep article content out of argv and stdout.
    if sys.stdin.isatty():
        import signal
        import tty

        tty.setraw(sys.stdin.fileno())
        signal.alarm(60)
        print("READY", flush=True)
    limit = (
        LIMITS["capture"] * 4 // 3 + 8 if encoding == "base64" else LIMITS["capture"]
    )
    line = sys.stdin.buffer.readline(limit + 2).rstrip(b"\r\n")
    if encoding == "base64":
        try:
            line = base64.b64decode(line, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Invalid base64 capture") from None
    return ingest(store, doi, line, digest)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("doi")
    parser.add_argument("--digest")
    parser.add_argument("--encoding", choices=["utf8", "base64"], default="utf8")
    parser.add_argument("--pdf", nargs=3, metavar=("FILE", "PATH", "URL"))
    parser.add_argument("--article-pdf", nargs=2, metavar=("PATH", "URL"))
    parser.add_argument("--title", default="", help="Article title shown by the page")
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    try:
        doi, url, mode = target(args.doi)
        if args.article_pdf:
            result = import_article_pdf(
                Store(args.home), doi, *args.article_pdf, title=args.title
            )
        elif args.pdf:
            name, path, download_url = args.pdf
            result = import_download(
                Store(args.home), doi, name, Path(path), download_url
            )
        elif args.digest:
            result = receive(Store(args.home), doi, args.digest, args.encoding)
        else:
            script = Path(__file__).with_name("extract.js").read_text()
            result = {"url": url, "doi": doi, "mode": mode, "script": script}
        print(json.dumps(result), flush=True)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
