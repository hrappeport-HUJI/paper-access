import argparse
import sys
from pathlib import Path

from . import history
from .library import Store, index_library, safe_write
from .service import encode, get, review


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
    cmd.add_argument(
        "--route",
        choices=["auto", "offline", "campus", "open", "browser"],
        default="auto",
    )
    cmd.add_argument("--check-caption", default="")
    cmd.add_argument("--budget", type=int, default=1200)
    cmd.add_argument("--offset", type=int, default=0)
    cmd = sub.add_parser("review", help="One DOI per line on stdin or --library")
    cmd.add_argument(
        "--online",
        action="store_true",
        help="Use OpenAlex and PMC on misses (10 DOI batch limit)",
    )
    cmd.add_argument("--library", action="store_true")
    cmd = sub.add_parser(
        "cache", help="Preview cleanup. Add --apply to remove disposable extractions"
    )
    cmd.add_argument("--apply", action="store_true")
    cmd.add_argument(
        "--clear", action="store_true", help="Select all cached extractions"
    )
    cmd = sub.add_parser(
        "suggest", help="List repeated reads for possible Zotero import"
    )
    cmd.add_argument(
        "--exclude",
        type=Path,
        help="Zotero CSL JSON export or one existing DOI per line",
    )
    args = parser.parse_args()
    store = Store(args.home)
    try:
        if args.action == "cache":
            data = history.sweep(store.root, apply=args.apply, clear=args.clear)
        elif args.action == "suggest":
            data = history.suggestions(store.root, args.exclude)
        elif args.action == "index":
            rows = index_library(args.file)
            if not rows:
                parser.error("No mapped DOI folders found")
            safe_write(store.index_path, rows)
            data = {"indexed": len(rows)}
        elif args.action == "get":
            data = get(
                store,
                args.doi,
                args.part,
                args.budget,
                args.offset,
                args.route,
                args.check_caption,
            )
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
