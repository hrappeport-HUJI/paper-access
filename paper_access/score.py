"""Compare private benchmark answers with a publisher reference. Output counts only."""

import argparse
import json
import re
from pathlib import Path


def tokens(text):
    return re.sub(r"[^\w\s]", "", (text or "").casefold()).split()


def by_doi(rows):
    index = {r["doi"].lower(): r for r in rows}
    if not rows or len(index) != len(rows):
        raise ValueError("Missing or duplicate DOI")
    return index


def score(reference, answers):
    truth, predictions = by_doi(reference), by_doi(answers)
    if truth.keys() != predictions.keys():
        raise ValueError("DOI sets differ. Use null for unanswered fields.")
    summary = {
        "papers": len(truth),
        "body": 0,
        "figure": 0,
        "both": 0,
        "exact_length_both": 0,
        "with_supplements": 0,
        "filename_matches": 0,
    }
    for doi, item in truth.items():
        body, fig = map(tokens, item["base"])
        if len(body) != 6 or len(fig) != 6:
            raise ValueError("Each reference must contain two six-word excerpts")
        row = predictions[doi]
        b, f = tokens(row["body"]), tokens(row["fig"])
        summary["body"] += b[:6] == body
        summary["figure"] += f[:6] == fig
        summary["both"] += b[:6] == body and f[:6] == fig
        summary["exact_length_both"] += b == body and f == fig
        summary["with_supplements"] += bool(item["supp"])
        summary["filename_matches"] += row["supp"] in item["supp"]
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("answers", type=Path, nargs="+")
    args = parser.parse_args()
    reference = json.loads(args.reference.read_text())
    for path in args.answers:
        print(path.stem, json.dumps(score(reference, json.loads(path.read_text()))))
