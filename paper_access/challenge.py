"""Score a private, blind native screen and export the misses as a new task set."""

import argparse
import json
import re
from pathlib import Path

from .score import by_doi, tokens

FIELDS = ("fig2", "fig3", "supp", "page2")


def match(field, answer, expected):
    if field == "supp":
        return answer == expected
    return tokens(answer)[:6] == tokens(expected)


def evaluate(reference, providers):
    truth = by_doi(reference)
    if not providers:
        raise ValueError("Need native answers")
    failures = {d: {} for d in truth}
    results = {}
    for name, rows in providers.items():
        answers = by_doi(rows)
        if answers.keys() != truth.keys():
            raise ValueError(f"DOI set differs for {name}")
        total = {key: 0 for key in (*FIELDS, "pair", "complete", "calls", "errors")}
        for doi, ref in truth.items():
            if any(len(tokens(ref[f])) != 6 for f in ("fig2", "fig3")) or (
                bool(ref["page2"]) != bool(ref["supp"])
                or (ref["page2"] and len(tokens(ref["page2"])) != 6)
            ):
                raise ValueError(
                    "Expected two six-word captions and optional SI filename/page pair"
                )
            answer = answers[doi]
            misses = []
            for field in FIELDS:
                if ref[field] is None:
                    continue
                if match(field, answer[field], ref[field]):
                    total[field] += 1
                else:
                    misses.append(field)
            total["pair"] += not {"fig2", "fig3"}.intersection(misses)
            total["complete"] += not misses
            for key in ("calls", "errors"):
                total[key] += answer[key]
            if misses:
                failures[doi][name] = misses
        results[name] = total
    hard = []
    for doi, misses in failures.items():
        if not misses:
            continue
        common = [f for f in FIELDS if all(f in misses.get(n, []) for n in providers)]
        hard.append({"doi": doi, "missed": misses, "common": common})
    hard.sort(key=lambda x: (-len(x["common"]), -len(x["missed"]), x["doi"]))
    return {
        "papers": len(truth),
        "supplements": sum(bool(r["supp"]) for r in truth.values()),
        "scores": results,
        "any_miss": len(hard),
        "all_incomplete": sum(len(x["missed"]) == len(providers) for x in hard),
        "same_field_missed_by_all": sum(bool(x["common"]) for x in hard),
        "all_missed_caption_pair": sum(
            all(
                {"fig2", "fig3"}.intersection(x["missed"].get(n, [])) for n in providers
            )
            for x in hard
        ),
    }, hard


def replay(tasks, library):
    """A deterministic offline control. No reference text or preloaded extractions."""
    from tempfile import TemporaryDirectory
    from time import perf_counter

    from .library import Store, safe_write
    from .service import count, encode, get, tokenizer

    tokenizer()
    with TemporaryDirectory() as tmp:
        store = Store(tmp)
        safe_write(store.index_path, {r["doi"]: library[r["doi"]] for r in tasks})
        for temperature in ("cold", "warm"):
            rows = []
            payload = 0
            start = perf_counter()
            for task in tasks:
                doi = task["doi"]
                calls = []

                def read(part, doi=doi, calls=calls):
                    result = get(store, doi, part, budget=320, route="offline")
                    calls.append(count(encode(result)))
                    return result

                row = {"doi": doi, "supp": None, "page2": None, "errors": 0}
                for n in (2, 3):
                    text = read(f"Figure {n}").get("text", "")
                    m = re.search(
                        rf"^## Page \d+ caption candidate\n(?:Fig\.|Figure)\s*{n}\s*[|.:]?\s*([^\n]+)",
                        text,
                        re.MULTILINE,
                    )
                    row[f"fig{n}"] = " ".join(m[1].split()[:6]) if m else None
                if task["si"]:
                    for item in read("supplements").get("items", []):
                        if not re.search(
                            r"(?:_sm|\.sapp|_esm)\.pdf$", item["file"], re.IGNORECASE
                        ):
                            continue
                        row["supp"] = item["file"]
                        text = read(f"supplement {item['number']} page 2").get(
                            "text", ""
                        )
                        page = re.search(
                            r"## Supplement page 2\n(?:\d+\s+)?([^\n]+)", text
                        )
                        if page:
                            row["page2"] = " ".join(page[1].split()[:6])
                        break
                row["calls"] = len(calls)
                payload += sum(calls)
                rows.append(row)
            yield (
                temperature,
                rows,
                {
                    "seconds": round(perf_counter() - start, 3),
                    "response_tokens": payload,
                },
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("answers", nargs="+", type=Path)
    parser.add_argument("--misses", type=Path)
    parser.add_argument("--local-control", action="store_true")
    args = parser.parse_args()
    truth = json.loads(args.reference.read_text())
    providers = {p.stem: json.loads(p.read_text()) for p in args.answers}
    if len(providers) != len(args.answers):
        parser.error("Use distinct provider filenames")
    totals, misses = evaluate(truth, providers)
    print(json.dumps(totals), flush=True)
    if args.misses:
        with args.misses.open("x") as f:
            json.dump(misses, f, indent=2)
    if args.local_control:
        from .library import Store

        tasks = [{"doi": r["doi"], "si": bool(r["supp"])} for r in truth]
        for mode, rows, metrics in replay(tasks, Store().library()):
            summary, gaps = evaluate(truth, {mode: rows})
            print(json.dumps({mode: summary["scores"][mode], **metrics}), flush=True)
