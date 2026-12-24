"""Regression tests for the iteration 3 audit: PDF identity, budgets, retractions, cursors."""

import json
import os
import signal
import threading
import time

import pytest
from test_regressions import (
    BODY,
    DOI,
    ENCODER,
    PNAS,
    PNAS_PDF,
    TITLE,
    capture,
    fake_pages,
    fallback,
    indexed,
    needs_vocab,
)

from paper_access import library, routes, service, tokens
from paper_access.browser import import_download
from paper_access.documents import (
    SUPP,
    Document,
    figure_label,
    figure_mentions,
    jats,
    pdf_identity,
)
from paper_access.library import Store, index_library, safe_write
from paper_access.publishers import LIMITS, validate_https_url
from paper_access.service import encode, get

PROSE = "Bacterial cells were grown overnight in rich medium. " * 30


def fits(result, budget):
    """The response obeys the budget under the active counter and, when known, o200k."""
    payload = encode(result)
    assert tokens.count(payload) <= budget
    if ENCODER:
        assert len(ENCODER.encode_ordinary(payload)) <= budget
    return True


@pytest.fixture(params=["fallback", "o200k"])
def counter(request, monkeypatch):
    """Run a test under the vocabulary-free bound and under the real encoder."""
    if request.param == "o200k":
        if ENCODER is None:
            pytest.skip("o200k_base vocabulary absent")
        monkeypatch.setattr(tokens, "_state", {"encoder": ENCODER, "next_fetch": 1e18})
        monkeypatch.setattr(tokens, "prepare", lambda download=False: ENCODER)
    else:
        fallback(monkeypatch)
    return request.param


# P0.1 A browser or local PDF is never identified by a neighbour or a citation

D = "10.1038/s41586-024-00001-x"
N = "10.1038/s41586-024-00002-x"
T = "Coordinated regulation of bacterial persistence by toxin antitoxin modules"


@pytest.mark.parametrize(
    "pages",
    [
        [f"{N}\nCorrection to: {T}\n{PROSE}"],
        [f"{PROSE}\nReferences\n1. Smith et al.\n{T}. Journal (2024). {D}"],
        [f"{PROSE} doi {D[:-1]}", f"{T} {D}\n{PROSE}"],
        [PROSE, f"{N}\n{PROSE} as reported in {T} {D}"],
        [f"{N}\n{T}\n{PROSE} as shown before ({T} {D})"],
    ],
    ids=["correction", "references", "truncated-p1", "neighbour-p2", "inline-cite"],
)
def test_astra_identity_repros(pages):
    assert pdf_identity(D, T, pages) is None
    assert pdf_identity(D, "", pages) is None


@pytest.mark.parametrize(
    "suffix", [":part2", "+suppl", "(2)", ";part2", "Part2", "/part2", ".2024"]
)
def test_doi_boundary(suffix):
    doi = "10.1038/demo"
    assert pdf_identity(doi, T, [f"{T}\ndoi {doi}{suffix}\n{PROSE}"]) is None
    assert pdf_identity(doi, "", [f"doi:{doi}{suffix}\n{PROSE}"]) is None


def test_doi_boundary_accepts_sentence_punctuation():
    doi = "10.1038/demo"
    for end in (".", ",", ";", ")", "\n"):
        page = f"{T}\n(doi {doi}{end} {PROSE}"
        assert pdf_identity(doi, T, [page]) == "opening-page DOI and title", end


# P0.2 Every response obeys the budget; revision_changed reports retractions

LONG = "10.12345678/" + "a1b2c3-d4" * 24 + "xy"  # 230 characters


def test_long_doi_responses_fit_256(tmp_path, monkeypatch, counter):
    assert len(LONG) == 230
    store = Store(tmp_path)
    doc = Document(LONG, TITLE, "nature", "published", [["Methods", BODY * 4]])
    doc.supplements = [{"file": "SI.pdf"}]
    store.save(doc)
    folder = tmp_path / "Papers"
    folder.mkdir()
    (folder / "SI.pdf").write_bytes(b"%PDF-x")
    row = {
        "title": TITLE,
        "papers": [],
        "supplements": [{"file": "SI.pdf", "local": True}],
        "supp_paths": {"SI.pdf": str(folder / "SI.pdf")},
    }
    safe_write(store.index_path, {LONG: row})
    store.mark_retracted(LONG, "OpenAlex")
    # This DOI alone is about 200 tokens: evidence needs a larger budget.
    first = get(store, LONG, "Methods", budget=600, route="offline")
    assert first["text"] and fits(first, 600)
    slot, _, bound, end = first["next_cursor"].split(":")
    # A cursor for another part, and a stale revision, both answer revision_changed.
    for part, cursor in (
        ("Results", first["next_cursor"]),
        ("Methods", f"{slot}:{'0' * 16}:{bound}:{end}"),
    ):
        moved = get(store, LONG, part, budget=256, cursor=cursor)
        assert moved["status"] == "revision_changed" and fits(moved, 256)
        assert moved["retracted"] is True and moved["retraction_source"] == "OpenAlex"
    twin = get(store, LONG, "supplement:SI.pdf", budget=600, route="offline")
    assert twin["status"] == "ambiguous_supplement" and fits(twin, 600)
    assert twin["retracted"] is True
    # Any response fits, or asks for a larger budget: never over budget.
    parts = ("supplement:SI.pdf", "overview", "supplements", "supplement 2", "Methods")
    for part in (*parts, "find:medium"):
        try:
            result = get(store, LONG, part, budget=256, route="offline")
        except ValueError as error:
            assert "Increase budget" in str(error)
        else:
            assert fits(result, 256)


def test_long_word_doi_evidence_fits_256(tmp_path, counter):
    doi = "10.123456/" + "-".join(["persister"] * 25)[:220]
    assert len(doi) == 230
    store = Store(tmp_path)
    store.save(Document(doi, TITLE, "nature", "published", [["Methods", BODY * 4]]))
    # The vocabulary-free bound counts this DOI as 160 tokens, o200k as about 50.
    budget = 256 if counter == "o200k" else 600
    first = get(store, doi, "Methods", budget=budget, route="offline")
    assert first["text"] and fits(first, budget)
    moved = get(store, doi, "Results", budget=256, cursor=first["next_cursor"])
    assert moved["status"] == "revision_changed" and fits(moved, 256)
    folder = tmp_path / "Papers"
    folder.mkdir()
    (folder / "SI.pdf").write_bytes(b"%PDF-x")
    row = {
        "title": TITLE,
        "papers": [],
        "supplements": [{"file": "SI.pdf", "local": True}] * 2,
        "supp_paths": {"SI.pdf": str(folder / "SI.pdf")},
    }
    safe_write(store.index_path, {doi: row})
    twin = get(store, doi, "supplement:SI.pdf", budget=256, route="offline")
    assert twin["status"] == "ambiguous_supplement" and fits(twin, 256)


def test_revision_changed_reports_edition_retraction(tmp_path):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY * 3]]))
    first = get(store, DOI, "Methods", budget=300)
    newer = Document(DOI, TITLE, "nature", "published", [["Methods", BODY]])
    newer.retracted, newer.retraction_source = True, "Crossref"
    store.save(newer)
    moved = get(store, DOI, "Methods", cursor=first["next_cursor"])
    assert moved["status"] == "revision_changed"
    assert moved["retraction_source"] == "Crossref"


# P0.3 The OpenAlex lookup in alternatives() records a retraction


def test_alternatives_retry_persists_retraction(tmp_path, monkeypatch):
    calls = []

    def openalex(doi):
        calls.append(doi)
        if len(calls) == 1:  # The first lookup, in open_text, fails transiently.
            raise routes.Unavailable("http_503")
        return {"is_retracted": True, "locations": []}

    monkeypatch.setattr(routes, "openalex", openalex)
    for name in ("ncbi_pmc", "europe_pmc", "preprint", "open_pdf"):
        monkeypatch.setattr(routes, name, lambda *a, **kw: None)
    store = Store(tmp_path)
    result = get(store, DOI, route="open")
    assert len(calls) == 2
    assert result["status"] == "unresolved"
    assert result["retracted"] is True and result["retraction_source"] == "OpenAlex"
    assert (store.root / f"{store.key(DOI)}.retraction.json").is_file()
    assert get(store, DOI, route="offline")["retraction_source"] == "OpenAlex"


# P1.1 A filename shared by two records is ambiguous; duplicate local names are kept


def test_ambiguous_supplement_lists_candidates(tmp_path, monkeypatch):
    store, _ = indexed(tmp_path, supplements=[("SI.pdf", b"%PDF-local")])
    remote = "https://static-content.springer.com/esm/art:" + DOI + "/SI.pdf"
    doc = Document(DOI, TITLE, "nature", "published", [["Main", BODY]])
    doc.supplements = [{"file": "SI.pdf", "url": remote}]
    store.save(doc)
    result = get(store, DOI, "supplement:SI.pdf", route="offline")
    assert result["status"] == "ambiguous_supplement" and "text" not in result
    assert [c["number"] for c in result["candidates"]] == [1, 2]
    assert {c["supp_source"] for c in result["candidates"]} == {"nature", "local"}
    fake_pages(monkeypatch, "paper_access.service", "local supplement text")
    chosen = get(store, DOI, "supplement 2", route="offline")
    assert (
        chosen["supplement_source"] == "local" and "local supplement" in chosen["text"]
    )


def test_index_keeps_duplicate_local_basenames(tmp_path):
    papers = tmp_path / "Papers"
    for folder in ("A", "B"):
        (papers / folder).mkdir(parents=True)
        (papers / folder / "SI.pdf").write_bytes(b"%PDF-" + folder.encode())
    link = f"[doi](https://doi.org/{DOI})"
    index = tmp_path / "INDEX.md"
    index.write_text(
        "| Folder | Title | Authors | Journal | Year | DOI | Files |\n"
        "|---|---|---|---|---|---|---|\n"
        f"| A | {TITLE} | X | Y | 2020 | {link} | `SI.pdf` |\n"
        f"| B | {TITLE} | X | Y | 2020 | {link} | `SI.pdf` |\n"
    )
    result, report = index_library(index)
    row = result[DOI]
    assert [s["file"] for s in row["supplements"]] == ["SI.pdf", "SI.pdf"]
    assert len(set(row["supp_paths"].values())) == 2
    assert any("both kept" in w for w in report["warnings"])
    store = Store(tmp_path / "home")
    safe_write(store.index_path, result)
    assert get(store, DOI, "supplement:SI.pdf", route="offline")["status"] == (
        "ambiguous_supplement"
    )


# P1.3 An oversized refresh invalidates the earlier extraction


def test_oversized_refresh_drops_cached_supplement(tmp_path, monkeypatch):
    store = Store(tmp_path)
    capture(store)
    path = tmp_path / "test.pdf"
    path.write_bytes(b"%PDF-first")
    monkeypatch.setattr("paper_access.service.pdftotext", lambda raw, **kw: ["old"])
    assert import_download(store, PNAS, "test.pdf", path, PNAS_PDF)["status"] == (
        "supplement_text"
    )
    assert get(store, PNAS, "supplement 1", route="offline")["text"]
    with open(path, "r+b") as f:
        f.truncate(LIMITS["supplement_pdf"] + 1)
    assert import_download(store, PNAS, "test.pdf", path, PNAS_PDF)["status"] == (
        "too_large"
    )
    result = get(store, PNAS, "supplement 1", route="offline")
    assert result["status"] == "browser_supplement_required" and "text" not in result


# P1.4 Manifest cursors belong to one DOI


def test_manifest_cursor_never_crosses_dois(tmp_path):
    store = Store(tmp_path)
    other = "10.1038/demo999"
    files = [{"file": f"file{i}.mov"} for i in range(40)]
    for doi in (DOI, other):
        store.save(Document(doi, TITLE, "nature", "published", [["Main", BODY]], files))
    first = get(store, DOI, "supplements", budget=300)
    assert first["next_cursor"]
    assert get(store, DOI, "supplements", cursor=first["next_cursor"])["items"]
    crossed = get(store, other, "supplements", cursor=first["next_cursor"])
    assert crossed["status"] == "revision_changed" and "items" not in crossed


# P1.5 find: cursors use the same normalization as the search


def test_find_cursor_normalization(tmp_path):
    store = Store(tmp_path)
    text = " ".join(f"straße{i} strasse{i}" for i in range(400))
    store.save(Document(DOI, TITLE, "nature", "published", [["Main", text]]))
    first = get(store, DOI, "find:ß", budget=300)
    assert first["next_cursor"]
    assert get(store, DOI, "find:ss", cursor=first["next_cursor"])["status"] == (
        "revision_changed"
    )
    assert get(store, DOI, "FIND: ß ", cursor=first["next_cursor"])["text"]
    assert service.part_key("find:ß") != service.part_key("find:ss")


# P1.6 Offline token preparation never waits for a download


def test_offline_prepare_does_not_wait_for_download(monkeypatch):
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 0.0})
    monkeypatch.setattr(tokens, "_load", lambda: None)
    done = threading.Event()
    with tokens._fetch_lock:  # An online caller is downloading.
        worker = threading.Thread(
            target=lambda: (tokens.prepare(download=False), done.set()), daemon=True
        )
        worker.start()
        worker.join(2)
        assert done.is_set()


# P1.7 The minimum budget fits ordinary metadata


def test_minimum_budget_fits_metadata(tmp_path, counter):
    store, row = indexed(tmp_path, supplements=[("SI.pdf", b"%PDF-x")])
    title = ("Persister formation in Escherichia coli populations " * 5)[:220]
    row.update(
        title=title,
        authors="Rappeport H, Balaban NQ, et al.",
        journal="Nature Communications",
        year="2024",
        papers=[],
    )
    safe_write(store.index_path, {DOI: row})
    store.save(Document(DOI, title, "nature", "published", [["Methods", BODY]]))
    for part in ("overview", "supplements", "Methods"):
        assert fits(get(store, DOI, part, budget=256, route="offline"), 256)
    listing = get(store, DOI, "supplements", budget=256, route="offline")
    assert [i["file"] for i in listing["items"]] == ["SI.pdf"]
    emoji = "🧪" * 300
    store.save(Document(DOI, emoji, "nature", "published", [["Methods", BODY]]))
    for part in ("overview", "supplements", "Methods"):
        assert fits(get(store, DOI, part, budget=256, route="offline"), 256)


# P1.8 Only <body> prose before <back> counts, outside summary sections


@pytest.mark.parametrize(
    "kind",
    [
        "abstract",
        "summary",
        "significance",
        "data-availability",
        "author-summary",
        "teaser",
    ],
)
def test_jats_summary_sections_never_count(kind):
    meta = f"""<front><article-meta>
    <article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group>
    </article-meta></front>"""
    xml = f"""<article>{meta}<body><sec sec-type="{kind}"><p>{BODY}</p></sec>
    <p>Short.</p></body><back><sec><p>{BODY}</p></sec><ack><p>{BODY}</p></ack></back>
    </article>"""
    assert jats(DOI, xml) is None
    real = f"<article>{meta}<body><sec><title>Results</title><p>{BODY}</p></sec></body></article>"
    assert jats(DOI, real)


def test_jats_back_matter_never_counts():
    xml = f"""<article><front><article-meta>
    <article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group>
    </article-meta></front><body><p>Short.</p></body>
    <back><sec><title>Methods</title><p>{BODY}</p></sec></back></article>"""
    assert jats(DOI, xml) is None


# P1.9 A forked child starts with no lock held


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_store_lock_after_fork(tmp_path):
    store = Store(tmp_path)
    with store.lock(DOI):
        pid = os.fork()
        if pid == 0:  # pragma: no cover - child
            code = 1
            try:
                signal.alarm(5)
                if not library.held_locks() and not any(
                    lock.locked() for lock in store._locks
                ):
                    with store.lock(DOI):
                        code = 0
            finally:
                os._exit(code)
    # The parent released the lock: the child can now take it.
    deadline = time.monotonic() + 10
    while (done := os.waitpid(pid, os.WNOHANG)) == (0, 0):
        assert time.monotonic() < deadline, "child deadlocked"
        time.sleep(0.05)
    assert os.waitstatus_to_exitcode(done[1]) == 0


# P1.10 A PDF in place of preprint JATS is refused before its body is read


def test_preprint_refuses_pdf_jats_url(monkeypatch):
    fetched = []
    listing = {"collection": [{"doi": "10.1101/x", "jatsxml": "", "version": 1}]}

    def download(url, **kw):
        fetched.append(url)
        return json.dumps(listing).encode()

    monkeypatch.setattr(routes, "download", download)
    for url in (
        "https://www.biorxiv.org/content/10.1101/x.full.pdf",
        "https://www.biorxiv.org/content/10.1101/x.source.xml?download=1",
        "https://evil.example/x.source.xml",
    ):
        fetched.clear()
        listing["collection"][0]["jatsxml"] = url
        assert routes.preprint_server("10.1101/x", "biorxiv") is None
        assert len(fetched) == 1  # Only the API listing.


class FakeResponse:
    def __init__(self, kind, blocks):
        self.status_code, self.headers, self.blocks = (
            200,
            {"Content-Type": kind},
            blocks,
        )
        self.read = 0
        self.is_redirect = False

    def iter_content(self, size):
        for block in self.blocks:
            self.read += 1
            yield block

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_session(monkeypatch, response):
    class Session:
        hooks, max_redirects = {}, 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **kw):
            return response

    monkeypatch.setattr(routes.requests, "Session", Session)


def test_download_rejects_pdf_in_place_of_xml(monkeypatch):
    url = "https://www.biorxiv.org/content/x.source.xml"
    typed = FakeResponse("application/pdf", [b"<xml/>"] * 3)
    fake_session(monkeypatch, typed)
    with pytest.raises(routes.Unavailable, match="pdf_not_xml"):
        routes.download(url, reject_pdf=True)
    assert typed.read == 0
    sniffed = FakeResponse("application/xml", [b"%PDF-1.7 ...", b"x" * 10, b"y"])
    fake_session(monkeypatch, sniffed)
    with pytest.raises(routes.Unavailable, match="pdf_not_xml"):
        routes.download(url, reject_pdf=True)
    assert sniffed.read == 1
    fake_session(monkeypatch, FakeResponse("text/xml", [b"<article/>"]))
    assert routes.download(url, reject_pdf=True) == b"<article/>"


# P1.11 Long safe filenames are listed and addressable whole


def test_long_supplement_filenames_kept_whole(tmp_path, monkeypatch):
    name = "x" * 190 + "_SI.pdf"
    assert len(name) == 197
    store, _ = indexed(tmp_path, supplements=[(name, b"%PDF-x")])
    listing = get(store, DOI, "supplements", budget=600, route="offline")
    assert listing["items"][0]["file"] == name
    fake_pages(monkeypatch, "paper_access.service", "long name text")
    result = get(store, DOI, f"supplement:{name}", budget=600, route="offline")
    assert result["supplement_file"] == name and "long name" in result["text"]


# P2


def test_lone_surrogates_are_counted():
    for text in ("\ud800", "\udfff", "a\ud800b", "\udfff\ud800"):
        assert tokens.bound(text) >= 1
        if ENCODER:
            assert tokens.bound(text) >= len(ENCODER.encode_ordinary(text))


def test_float_panels_and_plos_supplements():
    assert figure_mentions("as in Figure 1(a), and Fig. 2(b–d)") >= {
        "Figure 1",
        "Figure 2",
    }
    assert figure_label("Figure 1(a)", whole=True) == "Figure 1"
    assert SUPP.search("journal.pone.0105501.s001")
    assert not SUPP.search("journal.pone.0105501")


def test_empty_explicit_port_rejected():
    for url in ("https://arxiv.org:/", "https://arxiv.org:/pdf/1.pdf"):
        assert not validate_https_url(url, {"arxiv.org"})
    assert validate_https_url("https://arxiv.org/pdf/1.pdf", {"arxiv.org"})


@needs_vocab
def test_fallback_bound_covers_surrogates_in_json():
    payload = encode({"title": "\ud800" * 5})
    assert tokens.bound(payload) >= len(ENCODER.encode_ordinary(payload))


# Iteration 3 follow-up regressions (wrapped DOI suffixes, notices, fork unlock)


def test_wrapped_doi_suffixes_rejected():
    d = "10.1038/demo"
    for suffix in (":\npart2", ".\n2024", ".\n2024A", ".\nPart2"):
        assert pdf_identity(d, TITLE, [f"{TITLE}\n{d}{suffix}\n{PROSE}"]) is None
        assert pdf_identity(d, "", [f"{d}{suffix}\n{PROSE}"]) is None
    # Sentence-ending period before capitalized prose still identifies the article.
    assert (
        pdf_identity(d, TITLE, [f"{TITLE}\n{d}.\nIntroduction\n{PROSE}"])
        == "opening-page DOI and title"
    )


def test_correction_and_letter_notices_rejected():
    d = "10.1038/s41586-024-00001-x"
    assert (
        pdf_identity(d, TITLE, [f"Correction: {TITLE}\nOriginal article: {d}\n{PROSE}"])
        is None
    )
    letter = (
        f"Letter to the editor\nWe read with interest the following study:\n"
        f"{TITLE}\ndoi: {d}\n{PROSE}"
    )
    assert pdf_identity(d, TITLE, [letter]) is None
    assert pdf_identity(d, "", [f"Correction to: {TITLE}\n{d}\n{PROSE}"]) is None
    # Masthead before notice, and behind a repository cover sheet on page 2.
    masthead_letter = f"Journal of Research 2024\n{letter}"
    assert pdf_identity(d, TITLE, [masthead_letter]) is None
    assert pdf_identity(d, TITLE, ["Repository cover sheet", masthead_letter]) is None
    masthead_corr = f"Journal of Research 2024\nCorrection to: {TITLE}\n{d}\n{PROSE}"
    assert pdf_identity(d, "", [masthead_corr]) is None
    assert pdf_identity(d, "", ["Repository cover sheet", masthead_corr]) is None
    # If the user intentionally requests a correction paper by its own title, allow it.
    corr_title = f"Correction: {TITLE}"
    assert (
        pdf_identity(d, corr_title, [f"{corr_title}\n{d}\n{PROSE}"])
        == "opening-page DOI and title"
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork required")
def test_forked_child_exiting_inherited_lock_keeps_parent_lock(tmp_path):
    store = Store(tmp_path)
    with store.lock(DOI):
        pid1 = os.fork()
        if pid1 == 0:
            # Exiting the inherited context must NOT release the parent's flock.
            os._exit(0)
        _, status1 = os.waitpid(pid1, 0)
        assert os.WIFEXITED(status1) and os.WEXITSTATUS(status1) == 0

        # Also test explicit exit from an inherited lock context in a child.
        r_fd, w_fd = os.pipe()
        pid2 = os.fork()
        if pid2 == 0:
            os.close(r_fd)
            # Re-check non-blocking flock from a fresh child while parent holds it.
            import fcntl

            bucket = int(store.key(DOI)[:8], 16) % len(store._locks)
            with open(store.root / "locks" / f"{bucket}.lock", "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    os.write(w_fd, b"UNLOCKED")
                except BlockingIOError:
                    os.write(w_fd, b"HELD")
            os.close(w_fd)
            os._exit(0)
        os.close(w_fd)
        state = os.read(r_fd, 16)
        os.close(r_fd)
        os.waitpid(pid2, 0)
        assert state == b"HELD"

    # Also test a child that actually unwinds the inherited `with store.lock(DOI)` block!
    entered_r, entered_w = os.pipe()
    done_r, done_w = os.pipe()

    def run_unwind():
        with store.lock(DOI):
            pid = os.fork()
            if pid == 0:
                os.close(entered_r)
                os.close(done_r)
                return "child"
            os.close(entered_w)
            os.close(done_w)
            # Wait for child to finish unwinding the inherited `with` block.
            assert os.read(done_r, 8) == b"DONE"
            os.close(done_r)
            os.close(entered_r)
            os.waitpid(pid, 0)
            # Parent still holds lock: a second child must NOT acquire it non-blocking!
            check_r, check_w = os.pipe()
            pid2 = os.fork()
            if pid2 == 0:
                os.close(check_r)
                import fcntl

                bucket = int(store.key(DOI)[:8], 16) % len(store._locks)
                with open(store.root / "locks" / f"{bucket}.lock", "a") as f:
                    try:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        os.write(check_w, b"UNLOCKED")
                    except BlockingIOError:
                        os.write(check_w, b"HELD")
                os.close(check_w)
                os._exit(0)
            os.close(check_w)
            res = os.read(check_r, 16)
            os.close(check_r)
            os.waitpid(pid2, 0)
            return res

    res = run_unwind()
    if res == "child":
        os.write(done_w, b"DONE")
        os.close(done_w)
        os.close(entered_w)
        os._exit(0)
    assert res == b"HELD"
