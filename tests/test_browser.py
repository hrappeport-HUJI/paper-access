import hashlib
import json
from types import SimpleNamespace

import pytest

from paper_access.browser import import_download, ingest, supplement, target
from paper_access.documents import Document
from paper_access.library import Store
from paper_access.service import get, review

DOI = "10.1073/pnas.1234"
URL = "https://www.pnas.org/doi/" + DOI
PDF = "https://www.pnas.org/doi/suppl/" + DOI + "/suppl_file/test.pdf"


def capture(store, **changes):
    page = {
        "title": "Sample paper",
        "doi": DOI,
        "url": URL,
        "sections": [["Main", "A long article. " * 200]],
        "figures": [["Figure 2", "Caption"]],
        "supplements": [PDF, PDF],
        "huji": False,
    }
    raw = json.dumps({**page, **changes}).encode()
    return ingest(store, DOI, raw, hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize(
    "changes",
    [
        {"doi": "10.1073/other"},
        {"url": URL + "?token=abc"},
        {"url": "https://other.org/doi/" + DOI},
        {"sections": [["Abstract", "abstract" * 400]]},
        {"sections": [["Main", "Short teaser"]]},
        {"title": " "},
        {"figures": [["Results", "fake"]]},
    ],
)
def test_reject_partial_and_wrong_page(tmp_path, changes):
    store = Store(tmp_path)
    saved = capture(store)
    with pytest.raises(ValueError):
        capture(store, **changes)
    assert store.cached(DOI, browser=True).text_sha256.startswith(saved["revision"])


def test_article_and_pdf_pages_coexist(tmp_path):
    store = Store(tmp_path)
    assert get(store, DOI, route="browser")["status"] == "browser_required"
    store.save(Document(DOI, "Old", "local", "local copy", [["Page 3", "local page"]]))
    assert capture(store)["supplements"] == 1
    assert "local page" in get(store, DOI, "Page 3")["text"]
    assert "Caption" in get(store, DOI, "Figure 2", route="browser")["text"]
    assert review(store, [DOI])["rows"][0][1] == "browser_cache"
    assert get(store, DOI, "supplement 1")["status"] == "browser_supplement_required"
    with pytest.raises(ValueError):
        ingest(store, DOI, b"{}", "wrong digest")
    with pytest.raises(ValueError):
        target("10.1000/unsupported")


@pytest.mark.parametrize(
    "link",
    [
        PDF + "?secret=s",
        PDF + "#x",
        PDF.replace("/test", "/../test"),
        PDF.replace("www.pnas.org", "www.pnas.org.evil.net"),
        PDF.replace(DOI, DOI + "9"),
        "file:///etc/passwd",
    ],
)
def test_reject_unsafe_supplements(link):
    assert supplement(DOI, link) is None


def test_download_bound_to_manifest(tmp_path, monkeypatch):
    store = Store(tmp_path)
    capture(store)
    path = tmp_path / "test.pdf"
    path.write_bytes(b"%PDF-mocked")
    link = "https://www.pnas.org/action/downloadSupplement?doi=10.1073%2Fpnas.1234&file=test.pdf"
    for wrong in (
        link.replace("1234", "2345"),
        link.replace("test.pdf", "bad.pdf"),
        PDF + "#bad",
    ):
        with pytest.raises(ValueError):
            import_download(store, DOI, 1, path, wrong)
    monkeypatch.setattr(
        "subprocess.run", lambda *a, **kw: SimpleNamespace(stdout=b"Verified page")
    )
    assert import_download(store, DOI, 1, path, link)["pages_with_text"] == 1
    assert "Verified page" in get(store, DOI, "supplement 1", route="offline")["text"]


def test_merge_local_and_online_file_without_changing_numbers(tmp_path):
    from paper_access.library import safe_write

    store = Store(tmp_path)
    capture(store)
    safe_write(
        store.index_path, {DOI: {"supplements": [{"file": "test.pdf", "local": True}]}}
    )
    result = get(store, DOI, "supplements")
    assert result["supplements_found"] == 1
    assert result["items"] == [
        {"file": "test.pdf", "url": PDF, "number": 1, "local": True}
    ]


def test_score_distinguishes_extra_words_from_wrong_evidence():
    from paper_access.score import score

    words = "One two three four five six"
    truth = [{"doi": DOI, "base": [words, words], "supp": ["data.pdf"]}]
    answers = [
        {"doi": DOI, "fig": words, "body": words + " extra", "supp": "index.html"}
    ]
    s = score(truth, answers)
    assert s["both"] == 1 and s["exact_length_both"] == 0 and s["filename_matches"] == 0
    with pytest.raises(ValueError):
        score(truth, answers * 2)
