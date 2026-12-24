"""Regression tests for the iteration 2 audit: tokenizer, identity, cursors, locks, routes."""

import hashlib
import json
import os
import random
import string
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from paper_access import browser, documents, routes, service, tokens
from paper_access.browser import import_article_pdf, import_download, ingest
from paper_access.cli import doctor
from paper_access.documents import (
    SUPP,
    Document,
    body_chars,
    figure_label,
    figure_mentions,
    jats,
    pdf_document,
    pdf_identity,
    pdftotext,
)
from paper_access.library import Store, safe_write
from paper_access.publishers import redirect_hosts, validate_https_url
from paper_access.service import encode, get, review

DOI = "10.1038/demo123"
TITLE = "A test of selective evidence retrieval over very long documents"
BODY = "Long αβγ results, with quoted text and multiple paragraphs.\n" * 85
PNAS = "10.1073/pnas.1234"
PNAS_URL = "https://www.pnas.org/doi/" + PNAS
PNAS_PDF = "https://www.pnas.org/doi/suppl/" + PNAS + "/suppl_file/test.pdf"


def real_vocabulary():
    name = tokens.vocab_path().name
    for folder in (
        Path.home() / ".cache" / "paper-access" / "tiktoken",
        Path(tempfile.gettempdir()) / "data-gym-cache",
    ):
        if data := tokens._verified(folder / name):
            return data
    return None


VOCAB = real_vocabulary()
ENCODER = tokens.build(VOCAB) if VOCAB else None
needs_vocab = pytest.mark.skipif(VOCAB is None, reason="o200k_base vocabulary absent")


def no_network(monkeypatch):
    def fail(*a, **kw):
        pytest.fail("network request")

    monkeypatch.setattr(routes, "download", fail)
    monkeypatch.setattr(routes.requests, "Session", fail)
    monkeypatch.setattr(routes.requests, "get", fail)
    monkeypatch.setattr(tokens.tiktoken, "get_encoding", fail)


def fallback(monkeypatch):
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 1e18})
    monkeypatch.setattr(tokens, "prepare", lambda download=False: None)


def fake_pages(monkeypatch, where, *pages):
    monkeypatch.setattr(where + ".pdftotext", lambda source, **kw: list(pages))


def indexed(tmp_path, supplements=(), title=TITLE):
    folder = tmp_path / "Papers" / "P"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "paper.pdf").write_bytes(b"%PDF-main")
    row = {
        "title": title,
        "papers": [str(folder / "paper.pdf")],
        "supplements": [],
        "supp_paths": {},
    }
    for name, data in supplements:
        (folder / name).write_bytes(data)
        row["supplements"].append({"file": name, "local": True})
        row["supp_paths"][name] = str(folder / name)
    store = Store(tmp_path / "home")
    safe_write(store.index_path, {DOI: row})
    return store, row


def capture(store, **changes):
    data = {
        "title": "Sample paper",
        "doi": PNAS,
        "url": PNAS_URL,
        "sections": [["Abstract", "Short."], ["Cell growth", "A long article. " * 200]],
        "figures": [],
        "supplements": [PNAS_PDF],
        "huji": False,
    }
    raw = json.dumps({**data, **changes}).encode()
    return ingest(store, PNAS, raw, hashlib.sha256(raw).hexdigest())


# P0.1 Offline tokenizer never touches the network


@needs_vocab
def test_empty_cache_dir_builds_encoder_from_local_bytes(tmp_path, monkeypatch):
    no_network(monkeypatch)
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 0.0})
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    monkeypatch.setattr(tokens.tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "data-gym-cache").mkdir()
    (tmp_path / "data-gym-cache" / tokens.vocab_path().name).write_bytes(VOCAB)
    for download in (False, True):
        tokens._state["encoder"] = None
        encoder = tokens.prepare(download=download)
        assert encoder and tokens.name() == "o200k_base"
    text = "persister 🧪 ∑∫⟂ 汉字"
    assert encoder.encode_ordinary(text) == ENCODER.encode_ordinary(text)


@needs_vocab
def test_read_only_cache_dir_falls_back_cleanly(tmp_path, monkeypatch):
    no_network(monkeypatch)
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 0.0})
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(locked / "sub"))
        monkeypatch.setattr(tokens.tempfile, "gettempdir", lambda: str(tmp_path))
        (tmp_path / "data-gym-cache").mkdir()
        (tmp_path / "data-gym-cache" / tokens.vocab_path().name).write_bytes(VOCAB)
        assert tokens.prepare(download=False)  # No PermissionError.
    finally:
        locked.chmod(0o700)


def test_failed_download_retries_after_cooldown(tmp_path, monkeypatch):
    calls = []

    def down(url, **kw):
        calls.append(url)
        raise routes.Unavailable("dns")

    monkeypatch.setattr(routes, "download", down)
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 0.0})
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "v"))
    monkeypatch.setattr(tokens.tempfile, "gettempdir", lambda: str(tmp_path / "t"))
    now = [1000.0]
    monkeypatch.setattr(tokens, "monotonic", lambda: now[0])
    assert tokens.prepare(download=True) is None
    assert tokens.prepare(download=True) is None
    assert len(calls) == 1
    now[0] += tokens.RETRY_SECONDS + 1
    assert tokens.prepare(download=True) is None
    assert len(calls) == 2


# P0.2 The fallback is an upper bound on o200k_base


@needs_vocab
def test_pair_table_matches_vocabulary():
    ranks = ENCODER._mergeable_ranks
    for a in range(128):
        for b in range(128):
            assert tokens.pair_token(a, b) == (bytes([a, b]) in ranks)
    for piece, n in tokens._EXACT.items():
        assert tokens._PIECES.fullmatch(piece), piece
        assert len(ENCODER.encode_ordinary(piece)) == n, piece
    for width in (1, 2, 3):
        for n in range(10**width):
            assert len(ENCODER.encode_ordinary(f"{n:0{width}d}")) == 1


@needs_vocab
def test_fallback_never_undercounts_o200k():
    cases = [
        "汉字" * 300,
        "🧪" * 300,
        "∑∫⟂" * 200,
        "亖" * 400,
        "The persister fraction rose sharply after ampicillin. " * 40,
        "!@#$%^&*()_+{}|:<>?~`-=[]\\;',./" * 40,
        '{"a":"b","c":[1,2,3],"d":{"e":null}}' * 50,
        "".join(chr(i) for i in range(128)) * 10,
        "a1b2c3d4e5f60718" * 30,
        "x\u0301" * 200 + "e\u0300\u0301" * 100,
        "\r\n\t  \n\n " * 100,
    ]
    rng = random.Random(7)
    alphabet = string.printable + "汉字🧪∑∫⟂亖éü—’“”…ßΩ\u0301"
    for _ in range(3000):
        cases.append("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 80))))
    for letters in ("qxzj", "bqkv", "QXZJ", "a1_-", "'s"):
        for _ in range(300):
            cases.append("".join(rng.choice(letters + " ") for _ in range(60)))
    for text in cases:
        assert tokens.bound(text) >= len(ENCODER.encode_ordinary(text)), repr(text)


@needs_vocab
@pytest.mark.parametrize("title", [TITLE, "Λ-phage 🧪 kinetics ∑∫⟂ " * 12])
@pytest.mark.parametrize("budget", [256, 300, 600])
def test_budget_holds_under_fallback_and_real_counts(
    tmp_path, monkeypatch, title, budget
):
    fallback(monkeypatch)
    store = Store(tmp_path)
    text = "数据 🧪 ∑∫⟂ 亖 persister fraction rose. " * 200
    store.save(Document(DOI, title, "nature", "published", [["Methods", text]]))
    result = get(store, DOI, "Methods", budget=budget, route="offline")
    payload = encode(result)
    assert result["text"]
    assert len(ENCODER.encode_ordinary(payload)) <= tokens.bound(payload) <= budget
    # Normal metadata fits at the minimum budget.
    for part in ("overview", "supplements"):
        small = encode(get(store, DOI, part, budget=256, route="offline"))
        assert tokens.bound(small) <= 256
    assert tokens.bound(encode(get(store, "10.1038/x", budget=256, route="offline")))


# P0.3 A cited paper is never accepted as the requested one


def test_cited_papers_never_identify_the_pdf():
    prose = "Body of another article. " * 40
    other = "10.1038/other999"
    # Page 1 is another article; page 2 cites the requested title and DOI.
    assert pdf_identity(DOI, TITLE, [f"doi:{other}\n{prose}", f"{TITLE} {DOI}"]) is None
    assert pdf_identity(DOI, "", [f"doi:{other}\n{prose}", f"doi:{DOI}"]) is None
    # 10.1038/demo/part2 is not 10.1038/demo.
    assert pdf_identity("10.1038/demo", "", ["doi:10.1038/demo/part2 " + prose]) is None
    # A neighbouring article number blocks the page 2 fallback.
    near = DOI[:-1] + "4"
    assert pdf_identity(DOI, TITLE, [f"doi:{near} {prose}", f"{TITLE} {DOI}"]) is None
    # Citations after a References heading never count.
    refs = f"Our article\nReferences\n1. {TITLE}. doi:{DOI}\n"
    assert pdf_identity(DOI, TITLE, [refs, f"{TITLE} {DOI}"]) is None
    assert pdf_identity(DOI, "", [refs]) is None
    # Legitimate copies still pass.
    assert pdf_identity(DOI, TITLE, [f"{TITLE}\ndoi:{DOI}\n{prose}"]) == (
        "opening-page DOI and title"
    )
    assert pdf_identity(DOI, TITLE, ["Downloaded from a repository", f"{TITLE} {DOI}"])
    # Any other complete DOI on page 1 is a conflict, even beside this one. So is a DOI
    # run into the next word: the printed token is not this DOI.
    assert pdf_identity(DOI, TITLE, [f"{TITLE} doi:{DOI} cites doi:{other}"]) is None
    assert pdf_identity(DOI, "", [f"doi:{DOI}Received 1 May 2020"]) is None
    assert pdf_identity(DOI, "", [f"doi:{DOI} Received 1 May 2020"]) == (
        "opening-page DOI"
    )
    # Short titles are fine together with the printed DOI.
    assert pdf_identity(DOI, "Drift", [f"Drift\ndoi:{DOI}"]) == (
        "opening-page DOI and title"
    )
    assert pdf_identity(DOI, "Drift", [f"Other\ndoi:{DOI}"]) is None


def test_browser_pdf_checks_doi_title_and_conflicts(tmp_path, monkeypatch):
    store = Store(tmp_path)
    doi = "10.1016/j.cell.2020.01.001"
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1.7")
    body = "A long article. " * 200
    pages = [f"Cell title here\ndoi:10.1016/j.cell.2019.12.999\n{body}", f"doi:{doi}"]
    monkeypatch.setattr(browser, "pdftotext", lambda raw, **kw: pages)
    url = "https://www.cell.com/action/showPdf"
    with pytest.raises(ValueError):
        import_article_pdf(store, doi, path, url, title="Cell title here")
    pages[:] = [f"Cell title here\ndoi:{doi}\n{body}"]
    with pytest.raises(ValueError):
        import_article_pdf(store, doi, path, url, title="A different title")
    receipt = import_article_pdf(store, doi, path, url, title="Cell title  here")
    assert receipt["status"] == "captured"
    assert store.cached(doi, "browser").version == "browser PDF"
    pre = "10.1101/2020.01.01.123456"
    pages[:] = [f"doi:{pre}\n{body}"]
    import_article_pdf(store, pre, path, "https://www.biorxiv.org/x.full.pdf")
    assert store.cached(pre, "browser").version == "preprint"


# P0.5 Retractions apply to every edition and survive without a body


def test_retraction_propagates_across_editions(tmp_path):
    store = Store(tmp_path)
    open_copy = Document(DOI, TITLE, "europe_pmc", "repository copy", [["Main", BODY]])
    open_copy.retracted, open_copy.retraction_source = True, "OpenAlex"
    store.save(open_copy)
    store.save(Document(DOI, TITLE, "nature", "published", [["Main", BODY]]))
    store.path(DOI, "open").unlink()
    result = get(store, DOI, route="offline")
    assert result["source"] == "nature" and result["retracted"] is True
    assert result["retraction_source"] == "OpenAlex"
    assert review(store, [DOI])["retracted"] == [
        {"doi": DOI, "retraction_source": "OpenAlex"}
    ]


def test_openalex_retraction_without_body_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "openalex", lambda doi: {"is_retracted": True})
    monkeypatch.setattr(routes, "alternatives", lambda doi: [])
    monkeypatch.setattr(service, "alternatives", lambda doi: [])
    for name in ("ncbi_pmc", "europe_pmc", "preprint", "open_pdf"):
        monkeypatch.setattr(routes, name, lambda *a, **kw: None)
    store = Store(tmp_path)
    online = get(store, DOI, route="open")
    assert online["status"] == "unresolved" and online["retracted"] is True
    assert online["retraction_source"] == "OpenAlex"
    assert get(store, DOI, route="offline")["retraction_source"] == "OpenAlex"
    assert review(store, [DOI])["retracted"][0]["doi"] == DOI


def test_pmc_retraction_noted_without_body(monkeypatch):
    def download(url, params=None, **kw):
        if url == routes.PMC_BUCKET:
            return b"<L><CommonPrefixes><Prefix>PMC8.1/</Prefix></CommonPrefixes></L>"
        if url.endswith(".json"):
            return json.dumps({"is_retracted": True, "doi": DOI}).encode()
        return b"<article/>"

    monkeypatch.setattr(routes, "download", download)
    notes = {}
    assert routes.pmc_cloud(DOI, "PMC8", notes) is None
    assert notes == {"retraction_source": "NLM PMC"}


# P1.1 Cursors are bound to their part


def test_cursor_bound_to_part_and_offset_conflict(tmp_path):
    store = Store(tmp_path)
    words = " ".join(f"alpha{i} beta{i}" for i in range(400))
    sections = [["Methods", BODY], ["Results", BODY], ["Main", words]]
    store.save(Document(DOI, TITLE, "nature", "published", sections))
    methods = get(store, DOI, "Methods", budget=300)
    moved = get(store, DOI, "Results", budget=300, cursor=methods["next_cursor"])
    assert moved["status"] == "revision_changed" and "text" not in moved
    assert get(store, DOI, "  METHODS ", cursor=methods["next_cursor"])["text"]
    alpha = get(store, DOI, "find:alpha", budget=300)
    assert alpha["next_cursor"]
    beta = get(store, DOI, "find:beta", budget=300, cursor=alpha["next_cursor"])
    assert beta["status"] == "revision_changed"
    assert get(store, DOI, "find:  ALPHA", cursor=alpha["next_cursor"])["text"]
    with pytest.raises(ValueError, match="offset together with cursor"):
        get(store, DOI, "Methods", offset=5, cursor=methods["next_cursor"])
    with pytest.raises(ValueError):  # Cursors from earlier releases.
        get(store, DOI, "Methods", cursor="campus:" + "0" * 16 + ":5")


# P1.2 Supplement identity and stable addressing


def test_supplement_identity_and_filename_addressing(tmp_path, monkeypatch):
    same = b"%PDF-same"
    store, row = indexed(tmp_path, supplements=[("a_SI.pdf", same), ("b_SI.pdf", same)])
    fake_pages(monkeypatch, "paper_access.documents", "no identity")
    fake_pages(monkeypatch, "paper_access.service", BODY)
    one = get(store, DOI, "supplement 1", budget=300, route="offline")
    two = get(store, DOI, "Supplement:b_SI.pdf", budget=300, route="offline")
    assert two["number"] == 2 and two["supplement_file"] == "b_SI.pdf"
    # Same bytes, different file: different revisions.
    assert one["supplement_revision"] != two["supplement_revision"]
    wrong_case = get(store, DOI, "supplement:B_SI.pdf", route="offline")
    assert wrong_case["status"] == "part_not_found"
    by_number = get(store, DOI, "supplement 2", budget=300, route="offline")
    listing = get(store, DOI, "supplements", route="offline")
    assert listing["manifest_revision"]
    # The first file leaves the index: numbers shift, cursors must not.
    safe_write(
        store.index_path,
        {
            DOI: {
                **row,
                "supplements": row["supplements"][1:],
                "supp_paths": {"b_SI.pdf": row["supp_paths"]["b_SI.pdf"]},
            }
        },
    )
    gone = get(store, DOI, "supplement 2", cursor=by_number["next_cursor"])
    assert "text" not in gone
    assert gone["status"] == "revision_changed"
    shifted = get(store, DOI, "supplement 1", cursor=one["next_cursor"])
    assert shifted["status"] == "revision_changed"
    stable = get(store, DOI, "supplement:b_SI.pdf", cursor=two["next_cursor"])
    assert stable["text"] and stable["number"] == 1
    assert (
        get(store, DOI, "supplements", route="offline")["manifest_revision"]
        != (listing["manifest_revision"])
    )


def test_manifest_cursor_bound_to_article_edition(tmp_path):
    store = Store(tmp_path)
    files = [{"file": f"file{i}.mov"} for i in range(40)]
    store.save(Document(DOI, TITLE, "nature", "published", [["Main", BODY]], files))
    first = get(store, DOI, "supplements", budget=300)
    assert first["next_cursor"]
    store.save(
        Document(DOI, TITLE, "nature", "published", [["Main", BODY + "x"]], files)
    )
    assert get(store, DOI, "supplements", cursor=first["next_cursor"])["status"] == (
        "revision_changed"
    )


def test_cached_supplement_record_needs_string_source(tmp_path, monkeypatch):
    store, row = indexed(tmp_path, supplements=[("extra_SI.pdf", b"%PDF-x")])
    path = row["supp_paths"]["extra_SI.pdf"]
    cache = (
        store.root / f"supp-{hashlib.sha256((DOI + path).encode()).hexdigest()}.json"
    )
    st = Path(path).stat()
    safe_write(
        cache,
        {"pages": [["Supplement page 1", "old"]], "source": 5, "sha256": "",
         "stamp": [st.st_size, st.st_mtime_ns]},
    )  # fmt: skip
    fake_pages(monkeypatch, "paper_access.documents", "no identity")
    fake_pages(monkeypatch, "paper_access.service", "fresh text")
    result = get(store, DOI, "supplement 1", route="offline")
    assert result["supplement_source"] == "local" and "fresh text" in result["text"]


# P1.3 A PDF removed from the index is never served from cache


def test_removed_local_pdf_not_served(tmp_path, monkeypatch):
    store, row = indexed(tmp_path)
    fake_pages(monkeypatch, "paper_access.documents", TITLE + " " + DOI, BODY)
    assert get(store, DOI, "Page 2", route="offline")["source"] == "local"
    safe_write(store.index_path, {DOI: {**row, "papers": []}})
    assert get(store, DOI, "Page 2", route="offline")["status"] == "unresolved"


# P1.4 Locks: re-entrant in one thread, exclusive across threads


def run_with_timeout(fn, seconds=5):
    box = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - re-raised in the caller
            box["error"] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "deadlock"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def test_store_lock_is_reentrant(tmp_path):
    store, twin = Store(tmp_path), Store(tmp_path)

    def nested():
        with store.lock(DOI), twin.lock(DOI), store.lock(DOI):
            store.save(Document(DOI, TITLE, "nature", "published", [["M", BODY]]))
        return True

    assert run_with_timeout(nested)


@pytest.mark.parametrize("kind", ["ingest", "article_pdf", "supplement"])
def test_browser_writes_wait_for_the_doi_lock(tmp_path, monkeypatch, kind):
    store = Store(tmp_path)
    path = tmp_path / "x.pdf"
    path.write_bytes(b"%PDF-1.7")
    monkeypatch.setattr(
        browser,
        "pdftotext",
        lambda raw, **kw: ["doi:" + PNAS, "A long article. " * 200],
    )
    monkeypatch.setattr("paper_access.service.pdftotext", lambda raw, **kw: ["supp"])
    if kind == "supplement":
        capture(store)
    actions = {
        "ingest": lambda: capture(store),
        "article_pdf": lambda: import_article_pdf(store, PNAS, path, PNAS_URL),
        "supplement": lambda: import_download(store, PNAS, "test.pdf", path, PNAS_PDF),
    }
    done = threading.Event()
    with store.lock(PNAS):
        worker = threading.Thread(
            target=lambda: (actions[kind](), done.set()), daemon=True
        )
        worker.start()
        worker.join(0.4)
        assert not done.is_set()
    worker.join(10)
    assert done.is_set()


# P1.6 Network destinations


def test_https_url_policy_and_provider_groups(monkeypatch):
    assert validate_https_url("https://arxiv.org/pdf/1.pdf", {"arxiv.org"})
    for bad in (
        "http://arxiv.org/x",
        "https://arxiv.org:8443/x",
        "https://user@arxiv.org/x",
        "https://user:pw@arxiv.org/x",
        "https://evil.example/x",
        "https://arxiv.org:bad/x",
        None,
    ):
        assert not validate_https_url(bad, {"arxiv.org"})
    assert "journals.plos.org" not in redirect_hosts("arxiv.org")
    assert "export.arxiv.org" in redirect_hosts("arxiv.org")
    assert "www.ebi.ac.uk" not in redirect_hosts("pmc-oa-opendata.s3.amazonaws.com")
    monkeypatch.setattr(routes.requests, "Session", lambda: pytest.fail("network"))
    with pytest.raises(routes.Unavailable):
        routes.download("https://arxiv.org:8443/x")
    fetched = []
    monkeypatch.setattr(routes, "download", lambda u, **kw: fetched.append(u))
    for url in ("https://arxiv.org:8443/1.pdf", "https://u@arxiv.org/1.pdf"):
        assert routes.open_pdf(DOI, {"best_oa_location": {"pdf_url": url}}) is None
    assert fetched == []


def test_preprint_quotes_doi_and_isolates_servers(monkeypatch):
    doi = "10.1101/2020.01.01.12345<6>"
    seen = []

    def download(url, **kw):
        seen.append(url)
        if "/biorxiv/" in url:
            raise routes.Unavailable("http_500")
        return json.dumps({"collection": []}).encode()

    monkeypatch.setattr(routes, "download", download)
    assert routes.preprint(doi) is None
    assert [u.split("/")[4] for u in seen] == ["biorxiv", "medrxiv"]
    assert all("%3C6%3E" in u for u in seen)


def test_review_online_never_downloads_journal_pdfs(tmp_path, monkeypatch):
    record = {"best_oa_location": {"pdf_url": "https://arxiv.org/pdf/1.pdf"}}
    monkeypatch.setattr(routes, "openalex", lambda doi: record)
    monkeypatch.setattr(routes, "ncbi_pmc", lambda *a: None)
    monkeypatch.setattr(routes, "europe_pmc", lambda *a: None)
    monkeypatch.setattr(routes, "preprint", lambda *a: None)
    calls = []
    monkeypatch.setattr(routes, "open_pdf", lambda *a: calls.append(a) and None)
    assert review(Store(tmp_path), [DOI], online=True)["bodies"] == 0
    assert calls == []
    monkeypatch.setattr(service, "alternatives", lambda doi: [])
    get(Store(tmp_path), DOI, route="open")
    assert len(calls) == 1


# P1.7 Abstract-only JATS and curly apostrophes


def test_jats_abstract_never_counts_as_body():
    xml = f"""<article><front><article-meta>
    <article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group>
    <abstract><title>Background</title><p>{BODY}</p></abstract>
    <abstract abstract-type="editor-summary"><title>Editor’s Summary</title><p>{BODY}</p></abstract>
    </article-meta></front><body><p>Short.</p></body></article>"""
    assert jats(DOI, xml) is None
    assert body_chars([["Editor’s Summary", BODY], ["Editors’ summary", BODY]]) == 0


# P1.8 Truncation is explicit and never splits a character


def test_pdftotext_truncation_is_reported(tmp_path, monkeypatch):
    fake = tmp_path / "pdftotext"
    fake.write_text("#!/bin/sh\nyes 'é' | head -n 100000 | tr -d '\\n'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    pages = pdftotext(b"%PDF-1.4", limit=5001)
    assert pages.truncated and pages[-1] and not pages[-1].endswith("\ufffd")
    assert len(pages[-1]) == 2500
    assert not pdftotext(b"%PDF-1.4", limit=10**7).truncated
    doc = pdf_document(
        DOI, TITLE, pages, source="local", version="local copy"
    ) or Document(DOI, TITLE, "local", "local copy", [["Page 1", "x"]], truncated=True)
    assert doc.truncated
    store = Store(tmp_path / "home")
    store.save(
        Document(DOI, TITLE, "nature", "published", [["M", BODY]], truncated=True)
    )
    assert get(store, DOI, route="offline")["truncated"] is True


def test_revision_covers_title_retraction_source_and_truncation():
    doc = Document(DOI, TITLE, "nature", "published", [["Methods", BODY]])
    for change in (
        {"title": "Other"},
        {"retraction_source": "OpenAlex"},
        {"truncated": True},
    ):
        assert Document(**{**doc.record(), **change}).revision != doc.revision


# P1.9 A failed browser refresh drops the stale extraction


def test_failed_supplement_refresh_drops_stale_text(tmp_path, monkeypatch):
    store = Store(tmp_path)
    capture(store)
    path = tmp_path / "test.pdf"
    path.write_bytes(b"%PDF-first")
    monkeypatch.setattr("paper_access.service.pdftotext", lambda raw, **kw: ["old"])
    assert import_download(store, PNAS, "test.pdf", path, PNAS_PDF)["status"] == (
        "supplement_text"
    )
    path.write_bytes(b"%PDF-second")

    def broken(raw, **kw):
        raise subprocess.CalledProcessError(1, "pdftotext")

    monkeypatch.setattr("paper_access.service.pdftotext", broken)
    assert (
        import_download(store, PNAS, "test.pdf", path, PNAS_PDF)["status"] == "no_text"
    )
    result = get(store, PNAS, "supplement 1", route="offline")
    assert result["status"] == "browser_supplement_required" and "text" not in result


# P1.11 Page N from any cached paginated edition


def test_page_fallback_searches_cached_editions(tmp_path):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Main", BODY]]))
    store.save(
        Document(DOI, TITLE, "open PDF arxiv.org", "preprint", [["Page 4", "p4"]])
    )
    result = get(store, DOI, "Page 4", route="offline")
    assert result["source"] == "open PDF arxiv.org" and "p4" in result["text"]
    assert get(store, DOI, "Page 5", route="offline")["status"] == "part_not_found"


# P2


def test_float_and_supplement_patterns():
    assert figure_mentions("S1 Fig. and Extended-Data Fig. 2, see Figs. 1–3") == {
        "Supplementary Figure 1",
        "Extended Data Figure 2",
        "Figure 1",
        "Figure 2",
        "Figure 3",
    }
    assert figure_label("S2 Table", whole=True) == "Supplementary Table 2"
    assert figure_label("Extended-Data Fig. 4", whole=True) == "Extended Data Figure 4"
    assert figure_label("Figs. 1-3", whole=True) is None
    for stem in (
        "SI",
        "mmc1",
        "paper_supp",
        "paper_SI",
        "41586_2020_1234_MOESM1_ESM",
        "Supplementary Information",
        "Supporting_Information",
        "Suppl. data",
        "Supplement_2",
    ):
        assert SUPP.search(stem), stem
    for stem in (
        "Protein Supplement Effects",
        "Dietary Supplementation in mice",
        "Si nanowire growth",
        "Simulation of drift",
        "Smith 2020",
    ):
        assert not SUPP.search(stem), stem


def test_receiver_utf8_limit(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace

    raw = json.dumps(
        {
            "title": "Sample paper",
            "doi": PNAS,
            "url": PNAS_URL,
            "sections": [["Cell growth", "A long article. " * 70000]],
            "figures": [],
            "supplements": [],
        }
    ).encode()
    assert len(raw) > documents.LIMITS["capture"] // 3 + 8
    stdin = SimpleNamespace(buffer=io.BytesIO(raw + b"\n"), isatty=lambda: False)
    monkeypatch.setattr("sys.stdin", stdin)
    result = browser.receive(
        Store(tmp_path), PNAS, hashlib.sha256(raw).hexdigest(), "utf8"
    )
    assert result["status"] == "captured"


def test_doctor_flags_missing_main_pdfs(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "download", lambda *a, **kw: pytest.fail("network"))
    store, row = indexed(tmp_path)
    Path(row["papers"][0]).unlink()
    index = doctor(store)["checks"]["index"]
    assert index["ok"] is False and index["missing_pdfs"] == 1 and index["hint"]
