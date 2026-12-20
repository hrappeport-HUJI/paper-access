"""Offline benchmark using an isolated temporary cache. Prints aggregate metrics only."""

import argparse
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic

from . import tokens
from .library import SLOTS, Store, index_library, safe_write
from .service import count, encode, read_supplement, review


def run(index):
    Store()  # Keep the tokenizer vocabulary in the user's cache, not the temporary one.
    with TemporaryDirectory() as tmp:
        store = Store(tmp)
        tokens.prepare(download=False)
        safe_write(store.index_path, index)
        identifiers = list(index)
        cold = review(store, identifiers)
        print(f"Cold pass complete ({cold['bodies']}/{cold['unique']})", flush=True)
        warm = []
        for _ in range(5):
            result = review(store, identifiers)
            assert result["bodies"] == cold["bodies"]
            warm.append(result["ms"])
        # Count extracted article payload separately. Never send it to a model.
        total = 0
        for doi in index:
            doc = next(filter(None, (store.cached(doi, s) for s in SLOTS)), None)
            if doc:
                total += sum(
                    count(heading + "\n" + text) for heading, text in doc.sections
                )
        supplements = pdfs = readable = records = 0
        start = monotonic()
        for doi, row in index.items():
            found = False
            for item in row["supplements"]:
                supplements += 1
                if item["file"].lower().endswith(".pdf"):
                    pdfs += 1
                    if read_supplement(store, doi, item, row, "offline")[0]:
                        readable += 1
                        found = True
            records += int(found)
        return {
            "dois": len(index),
            "indexed_main_pdf": sum(bool(r["papers"]) for r in index.values()),
            "bodies": cold["bodies"],
            "title_only": sum(row[3] == "title" for row in cold["rows"]),
            "cold_ms": cold["ms"],
            "warm_ms": warm,
            "warm_median_ms": median(warm),
            "tokenizer": tokens.name(),
            "review_tokens": count(encode(cold)),
            "article_text_tokens": total,
            "records_with_supplements": cold["with_supplements"],
            "supplement_files": supplements,
            "supplement_pdfs": pdfs,
            "readable_supplement_pdfs": readable,
            "records_with_readable_supplement": records,
            "supplement_ms": round(1000 * (monotonic() - start)),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("index", type=Path)
    index, report = index_library(parser.parse_args().index)
    print(encode({**run(index), "index_skipped": report["skipped"]}))
