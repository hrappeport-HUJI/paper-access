"""Validate a narrow rendered article snapshot before making it available to MCP."""

import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .documents import Document, normalize, substantial
from .library import Store
from .routes import browser_supported, publisher

MAX_BYTES = 2_800_000


def target(identifier):
    doi = normalize(identifier)
    url = publisher(doi)
    if not browser_supported(doi):
        raise ValueError("Unsupported publisher for browser capture")
    return doi, url


def supplement(doi, link):
    if not isinstance(link, str) or len(link) > 1024 or not link.isascii():
        return None
    u = urlsplit(link)
    path = unquote(u.path)
    if (
        u.scheme != "https"
        or u.query
        or u.fragment
        or ".." in path
        or not re.fullmatch(r"/[A-Za-z0-9._:/()+-]+", path)
        or not re.fullmatch(r"[A-Za-z0-9_.()+-]+", path.rsplit("/", 1)[-1])
    ):
        return None
    host = urlsplit(publisher(doi)).hostname
    if host in {"www.nature.com", "link.springer.com"}:
        if u.netloc not in {
            "static-content.springer.com",
            "media.springernature.com",
        } or not path.lower().startswith("/esm/art:" + doi + "/"):
            return None
    elif (
        host
        not in {
            "www.science.org",
            "www.pnas.org",
            "journals.asm.org",
            "onlinelibrary.wiley.com",
        }
        or u.netloc != host
        or not path.lower().startswith("/doi/suppl/" + doi + "/suppl_file/")
    ):
        return None
    return {"file": path.rsplit("/", 1)[1], "url": link}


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


def article_url(doi, actual):
    expected = publisher(doi)
    if not isinstance(actual, str) or not actual.isascii() or ".." in actual:
        return False
    if not expected.startswith("https://doi.org/") and actual.lower() == expected:
        return True
    if doi.startswith("10.1109/"):
        return bool(
            re.fullmatch(r"https://ieeexplore\.ieee\.org/document/\d{1,14}/?", actual)
        )
    if doi.startswith("10.1016/"):
        return bool(
            re.fullmatch(
                r"https://www\.sciencedirect\.com/science/article/(?:abs/)?pii/[A-Za-z0-9]{8,30}",
                actual,
            )
        )
    if doi.startswith("10.1093/"):
        return bool(
            re.fullmatch(
                r"https://academic\.oup\.com/[a-zA-Z0-9-]+/(?:advance-)?article/[A-Za-z0-9./_-]+",
                actual,
            )
        )
    return doi.startswith(("10.1002/", "10.1111/", "10.1128/")) and actual.lower() in {
        expected.replace("/doi/", "/doi/full/"),
        expected.replace("/doi/", "/doi/abs/"),
    }


def parse(identifier, raw, digest):
    doi, _url = target(identifier)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Incomplete browser capture")
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("doi"), str)
        or normalize(data["doi"]) != doi
        or not article_url(doi, data.get("url"))
    ):
        raise ValueError("Publisher or DOI mismatch")
    title = data.get("title")
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 700:
        raise ValueError("Missing article title")
    body = pairs(data.get("sections"))
    figures = pairs(data.get("figures"))
    if (
        not substantial(body)
        or not any(
            k.lower() in ("introduction", "main", "results", "methods", "discussion")
            for k, _ in body
        )
        or any(k.lower() in ("abstract", "significance", "references") for k, _ in body)
    ):
        raise ValueError("No substantial article body")
    if not all(re.fullmatch(r"Figure \d+", k) for k, _ in figures):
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
        "browser: " + urlsplit(data["url"]).hostname,
        "published",
        body + figures,
        list(files.values()),
        "HUJI" if data.get("huji") is True else "publisher",
    )


def ingest(store, identifier, raw, digest):
    doc = parse(identifier, raw, digest)
    # Keep browser text as a separate edition. A failed capture leaves all existing copies intact.
    store.save(doc, browser=True)
    return {
        "status": "captured",
        "doi": doc.doi,
        "revision": doc.text_sha256[:12],
        "sections": len(doc.sections),
        "supplements": len(doc.supplements),
        "access": doc.access,
        "files": [s["file"] for s in doc.supplements],
    }


def import_download(store, doi, number, path, download_url):
    """Bind a completed browser download to one exact DOI and indexed filename."""
    from .service import read_supplement

    doc = store.cached(doi, browser=True)
    if not doc or not 1 <= number <= len(doc.supplements):
        raise ValueError("Unknown browser supplement")
    item = doc.supplements[number - 1]
    name = item["file"]
    u = urlsplit(download_url)
    args = parse_qs(u.query)
    if download_url != item["url"] and not (
        u.scheme == "https"
        and u.netloc == urlsplit(publisher(doi)).netloc
        and u.path == "/action/downloadSupplement"
        and args.get("doi") == [doi]
        and args.get("file") == [name]
    ):
        raise ValueError("Download does not match supplement")
    if (
        not name.lower().endswith(".pdf")
        or not path.is_file()
        or path.stat().st_size > 16_000_000
    ):
        raise ValueError("Expected a PDF under 16 MB")
    pages = read_supplement(
        store, doi, item, {}, "offline", browser_pdf=path.read_bytes()
    )
    return {
        "status": "supplement_text" if pages else "no_text",
        "pages_with_text": len(pages or []),
    }


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("doi")
    parser.add_argument("--digest")
    parser.add_argument("--pdf", nargs=3, metavar=("NUMBER", "PATH", "URL"))
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    try:
        doi, url = target(args.doi)
        if args.pdf:
            n, path, download_url = args.pdf
            print(
                json.dumps(
                    import_download(
                        Store(args.home), doi, int(n), Path(path), download_url
                    )
                )
            )
            return
        if not args.digest:
            print(
                json.dumps(
                    {
                        "url": url,
                        "script": Path(__file__).with_name("extract.js").read_text(),
                    }
                )
            )
            return
        # The T3 tool transport supplies a pseudo-terminal. Disable echo before
        # accepting text and keep article content out of argv and stdout.
        if sys.stdin.isatty():
            import signal
            import tty

            tty.setraw(sys.stdin.fileno())
            signal.alarm(25)
            print("READY", flush=True)
        raw = sys.stdin.buffer.readline(MAX_BYTES + 2).removesuffix(b"\n")
        print(json.dumps(ingest(Store(args.home), doi, raw, args.digest)), flush=True)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
