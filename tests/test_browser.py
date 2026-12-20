import base64
import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from paper_access import browser
from paper_access.browser import (
    import_article_pdf,
    import_download,
    ingest,
    receive,
    supplement,
    target,
)
from paper_access.documents import Document
from paper_access.library import Store, safe_write
from paper_access.service import get, review

DOI = "10.1073/pnas.1234"
URL = "https://www.pnas.org/doi/" + DOI
PDF = "https://www.pnas.org/doi/suppl/" + DOI + "/suppl_file/test.pdf"
BODY = "A long article. " * 200


def page(**changes):
    data = {
        "title": "Sample paper",
        "doi": DOI,
        "url": URL,
        "sections": [["Abstract", "Short abstract."], ["Cell growth", BODY]],
        "figures": [["Figure 2", "Caption"], ["Extended Data Figure 1", "ED"]],
        "supplements": [PDF, PDF],
        "huji": False,
    }
    return json.dumps({**data, **changes}).encode()


def capture(store, **changes):
    raw = page(**changes)
    return ingest(store, DOI, raw, hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize(
    "changes",
    [
        {"doi": "10.1073/other"},
        {"url": URL + "?token=abc"},
        {"url": "https://other.org/doi/" + DOI},
        {"url": URL.replace("/doi/", "/doi/epdf/")},
        {"sections": [["Abstract", "abstract " * 400], ["References", "ref " * 400]]},
        {"sections": [["Main", "Short teaser"]]},
        {"title": " "},
        {"figures": [["Results", "fake"]]},
        {"figures": [["Fig. 2", "not canonical"]]},
    ],
)
def test_reject_partial_and_wrong_page(tmp_path, changes):
    store = Store(tmp_path)
    saved = capture(store)
    with pytest.raises(ValueError):
        capture(store, **changes)
    assert store.cached(DOI, "browser").revision.startswith(saved["revision"])


@pytest.mark.parametrize(
    "changes",
    [
        {"url": URL.replace("/doi/", "/doi/full/")},
        {"url": URL.replace("/doi/", "/doi/abs/").upper()},
        {"doi": DOI.upper()},
        {"sections": [["Bacterial persistence", BODY]]},  # topical heading only
    ],
)
def test_accept_canonical_pages(tmp_path, changes):
    assert capture(Store(tmp_path), **changes)["status"] == "captured"


def test_capture_keeps_abstract_and_extended_data(tmp_path):
    store = Store(tmp_path)
    capture(store)
    assert "Short abstract" in get(store, DOI, "Abstract", route="browser")["text"]
    assert "ED" in get(store, DOI, "Extended Data Fig. 1", route="browser")["text"]


def test_article_and_pdf_pages_coexist(tmp_path):
    store = Store(tmp_path)
    assert get(store, DOI, route="browser")["status"] == "browser_required"
    # A browser PDF edition supplies pages when the rendered capture has none.
    store.save(
        Document(DOI, "Old", "browser PDF: x", "browser PDF", [["Page 3", "pdf page"]])
    )
    assert "pdf page" in get(store, DOI, "Page 3")["text"]
    store.save(
        Document(DOI, "Old", "open PDF x", "preprint", [["Page 3", "local page"]])
    )
    assert capture(store)["supplements"] == 1
    assert "local page" in get(store, DOI, "Page 3")["text"]
    assert "Caption" in get(store, DOI, "Figure 2", route="browser")["text"]
    assert review(store, [DOI])["rows"][0][1] == "browser_cache"
    result = get(store, DOI, "supplement 1")
    assert result["status"] == "browser_supplement_required"
    assert result["supplement_file"] == "test.pdf" and result["number"] == 1
    with pytest.raises(ValueError):
        ingest(store, DOI, b"{}", "wrong digest")
    with pytest.raises(ValueError):
        ingest(store, "10.1016/j.cell.2020.01.001", b"{}", "x")


def test_target_modes():
    assert target(DOI) == (DOI, URL, "html")
    assert target("10.1038/s41586-020-1234-5")[2] == "html"
    assert target("10.1016/J.CELL.2020.01.001") == (
        "10.1016/j.cell.2020.01.001",
        "https://doi.org/10.1016/j.cell.2020.01.001",
        "pdf",
    )


@pytest.mark.parametrize(
    "link",
    [
        PDF + "?secret=s",
        PDF + "#x",
        PDF.replace("/test", "/../test"),
        PDF.replace("www.pnas.org", "www.pnas.org.evil.net"),
        PDF.replace(DOI, DOI + "9"),
        PDF.replace("test.pdf", "te st.pdf"),
        "file:///etc/passwd",
    ],
)
def test_reject_unsafe_supplements(link):
    assert supplement(DOI, link) is None


def test_download_bound_to_approved_filename(tmp_path, monkeypatch):
    store = Store(tmp_path)
    capture(store)
    path = tmp_path / "test.pdf"
    path.write_bytes(b"%PDF-first")
    link = "https://www.pnas.org/action/downloadSupplement?doi=10.1073%2FPNAS.1234&file=test.pdf"
    for name, wrong in (
        ("test.pdf", link.replace("1234", "2345")),
        ("test.pdf", link.replace("test.pdf", "bad.pdf")),
        ("test.pdf", PDF + "#bad"),
        ("bad.pdf", link),
    ):
        with pytest.raises(ValueError):
            import_download(store, DOI, name, path, wrong)
    pages = ["Verified page"]
    monkeypatch.setattr("paper_access.service.pdftotext", lambda raw, **kw: pages)
    first = import_download(store, DOI, "test.pdf", path, link)
    assert first["pages_with_text"] == 1
    result = get(store, DOI, "supplement 1", route="offline")
    assert "Verified page" in result["text"]
    assert result["supplement_source"] == "browser"
    assert result["supplement_revision"] == first["supplement_revision"]
    # New browser bytes are always hashed; a stale cache never wins.
    path.write_bytes(b"%PDF-second")
    pages[:] = ["Updated page"]
    second = import_download(store, DOI, "test.pdf", path, PDF)
    assert second["supplement_revision"] != first["supplement_revision"]
    assert "Updated page" in get(store, DOI, "supplement 1", route="offline")["text"]


def test_local_and_browser_supplements_keep_their_provenance(tmp_path, monkeypatch):
    store = Store(tmp_path)
    capture(store)
    local = tmp_path / "test.pdf"
    local.write_bytes(b"%PDF-local")
    safe_write(
        store.index_path,
        {
            DOI: {
                "supplements": [{"file": "test.pdf", "local": True}],
                "supp_paths": {"test.pdf": str(local)},
            }
        },
    )
    result = get(store, DOI, "supplements")
    assert result["supplements_found"] == 2
    assert result["items"] == [
        {"number": 1, "file": "test.pdf", "url": PDF, "supp_source": "browser"},
        {"number": 2, "file": "test.pdf", "local": True, "supp_source": "local"},
    ]
    monkeypatch.setattr(
        "paper_access.service.pdftotext", lambda raw, **kw: ["local text"]
    )
    read = get(store, DOI, "supplement 2")
    assert read["supplement_source"] == "local" and "local text" in read["text"]
    assert read["source"] == "browser: www.pnas.org"
    assert read["supplement_revision"] != read["revision"]
    assert get(store, DOI, "supplement 1")["status"] == "browser_supplement_required"


def test_universal_article_pdf_import(tmp_path, monkeypatch):
    store = Store(tmp_path)
    doi = "10.1016/j.cell.2020.01.001"
    path = tmp_path / "article.pdf"
    path.write_bytes(b"%PDF-1.7")
    text = ["Cell article doi:10.1016/J.CELL.2020.01.001", BODY]
    monkeypatch.setattr(browser, "pdftotext", lambda raw, **kw: text)
    with pytest.raises(ValueError):
        import_article_pdf(store, doi, path, "http://www.cell.com/a.pdf")
    receipt = import_article_pdf(
        store, doi, path, "https://www.cell.com/action/showPdf"
    )
    assert receipt["status"] == "captured"
    result = get(store, doi, "Page 2", route="offline")
    assert result["source"] == "browser PDF: www.cell.com" and result["text"]
    text[0] = "An unrelated cover"
    with pytest.raises(ValueError):
        import_article_pdf(store, doi, path, "https://www.cell.com/a.pdf")
    # A rendered capture is never replaced by a PDF.
    capture(store)
    text[0] = "doi:" + DOI
    with pytest.raises(ValueError):
        import_article_pdf(store, DOI, path, "https://www.pnas.org/doi/pdf/" + DOI)


def test_receiver_accepts_base64_lines(tmp_path, monkeypatch):
    raw = page(title="Ünïcode title — ok")
    line = base64.b64encode(raw) + b"\r\n"
    stdin = SimpleNamespace(buffer=io.BytesIO(line), isatty=lambda: False)
    monkeypatch.setattr("sys.stdin", stdin)
    store = Store(tmp_path)
    result = receive(store, DOI, hashlib.sha256(raw).hexdigest(), "base64")
    assert result["status"] == "captured"
    assert store.cached(DOI, "browser").title == "Ünïcode title — ok"
    monkeypatch.setattr(
        "sys.stdin", SimpleNamespace(buffer=io.BytesIO(b"!!!\n"), isatty=lambda: False)
    )
    with pytest.raises(ValueError):
        receive(store, DOI, "0" * 64, "base64")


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
