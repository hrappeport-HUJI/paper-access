import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import browser, chrome, tokens
from .library import Store, index_library, safe_write
from .publishers import article_url
from .service import ROUTES, encode, get, review


def doctor(store):
    """Local readiness checks. Makes no network requests."""
    checks = {}
    found = shutil.which("pdftotext")
    try:
        ok = bool(found) and subprocess.run(
            [found, "-v"], capture_output=True, timeout=10, check=False
        ).returncode in (0, 99)
    except (OSError, subprocess.SubprocessError):
        ok = False
    checks["pdftotext"] = {"ok": ok, "path": found}
    mode = stat.S_IMODE(store.root.stat().st_mode)
    checks["cache"] = {
        "ok": os.access(store.root, os.W_OK) and not mode & 0o077,
        "path": str(store.root),
        "mode": oct(mode),
    }
    if mode & 0o077:
        checks["cache"]["hint"] = "chmod 700 the cache: it holds private text"
    rows = store.library()
    papers = [
        p
        for row in rows.values()
        if isinstance(row, dict)
        for p in row.get("papers", [])
    ]
    missing = sum(not Path(p).is_file() for p in papers)
    checks["index"] = {
        "ok": not (papers and missing == len(papers)),
        "configured": bool(rows),
        "entries": len(rows),
        "main_pdfs": len(papers),
        "missing_pdfs": missing,
    }
    if not rows:
        checks["index"]["hint"] = (
            "Optional: run `paper-access index /path/to/INDEX.md` to map a local PDF folder"
        )
    elif missing:
        checks["index"]["hint"] = (
            "Indexed PDFs are missing: reindex after moving the library"
        )
    tokens.prepare(download=False)
    checks["tokenizer"] = {
        "ok": tokens.name() == "o200k_base",
        "counting": tokens.name(),
        "vocabulary": str(tokens.vocab_path()),
    }
    if not checks["tokenizer"]["ok"]:
        checks["tokenizer"]["hint"] = "Run one online get to fetch the vocabulary"
    profile = store.root / "chrome-profile"
    checks["chrome"] = {
        "ok": True,
        "available": chrome.available(),
        "binary": chrome.chrome_binary(),
        "profile_initialized": profile.is_dir(),
        "cdp_opt_in": chrome.cdp_enabled(),
        "cdp_active": bool(chrome.cdp_endpoint()),
    }
    has_elsevier = bool((os.getenv("ELSEVIER_API_KEY") or "").strip())
    checks["elsevier_api"] = {"ok": True, "configured": has_elsevier}
    if not has_elsevier:
        checks["elsevier_api"]["hint"] = (
            "Optional: set ELSEVIER_API_KEY (from dev.elsevier.com) for campus Cell/Elsevier XML"
        )
    return {"ok": all(c["ok"] for c in checks.values()), "checks": checks}


def main():
    parser = argparse.ArgumentParser(
        description="Local DOI evidence, review triage and supplement manifests"
    )
    parser.add_argument("--home", type=Path, help="Private cache and index directory")
    sub = parser.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("index", help="Build a local map from Literature/INDEX.md")
    cmd.add_argument("file", type=Path)
    cmd = sub.add_parser("get", help="Read one DOI")
    cmd.add_argument("doi")
    cmd.add_argument("--part", default="overview")
    cmd.add_argument("--route", choices=ROUTES, default="auto")
    cmd.add_argument("--budget", type=int, default=1200)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--cursor", default="", help="next_cursor from the previous page")
    cmd = sub.add_parser("review", help="One DOI per line on stdin or --library")
    cmd.add_argument(
        "--online",
        action="store_true",
        help="Use OpenAlex and PMC on misses (10 DOI batch limit)",
    )
    cmd.add_argument("--library", action="store_true")
    sub.add_parser("doctor", help="Check pdftotext, cache, index, tokenizer and Chrome")
    sub.add_parser(
        "login",
        help="Sign into your institution once in Chrome to warm off-campus headless access",
    )
    cmd = sub.add_parser(
        "import", help="Import a manually downloaded article PDF into the browser cache"
    )
    cmd.add_argument("doi")
    cmd.add_argument("pdf", type=Path)
    cmd.add_argument("--url", default="", help="Source https URL (defaults to doi.org)")
    cmd.add_argument("--title", default="", help="Optional article title")
    args = parser.parse_args()
    store = Store(args.home)
    try:
        if args.action == "index":
            rows, report = index_library(args.file)
            if not rows:
                parser.error("No mapped DOI folders found")
            safe_write(store.index_path, rows)
            data = {"indexed": len(rows), **report}
        elif args.action == "get":
            data = get(
                store,
                args.doi,
                args.part,
                args.budget,
                args.offset,
                args.route,
                args.cursor,
            )
        elif args.action == "import":
            data = browser.import_article_pdf(
                store,
                args.doi,
                args.pdf,
                args.url or article_url(args.doi),
                title=args.title,
            )
        elif args.action == "doctor":
            data = doctor(store)
        elif args.action == "login":
            data = chrome.login(store)
        else:
            ids = (
                list(store.library())
                if args.library
                else [line.strip() for line in sys.stdin if line.strip()]
            )
            data = review(store, ids, args.online)
    except ValueError as exc:
        parser.error(str(exc))
    print(encode(data))


if __name__ == "__main__":
    main()
