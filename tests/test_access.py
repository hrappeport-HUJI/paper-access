import asyncio
import hashlib
import json
import os
import subprocess
import sys
from typing import ClassVar

import pytest
import requests
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from paper_access import routes, service, tokens
from paper_access.cli import doctor
from paper_access.documents import (
    PARSER,
    Document,
    jats,
    nature,
    normalize,
    pdftotext,
    read_pdf,
)
from paper_access.library import Store, index_library, safe_write, safe_write_bytes
from paper_access.service import count, encode, evidence, get, review

DOI = "10.1038/demo123"
TITLE = "A test of selective evidence retrieval over very long documents"
BODY = "Long αβγ results, with quoted text and multiple paragraphs.\n" * 85
PMC = routes.PMC_BUCKET + "PMC999.1/extra.pdf"


def offline(monkeypatch):
    monkeypatch.setattr(routes, "download", lambda *a, **kw: pytest.fail("network"))


def fake_pages(monkeypatch, where, *pages, calls=None):
    def run(source, **kw):
        if calls is not None:
            calls.append(source)
        return list(pages)

    monkeypatch.setattr(where + ".pdftotext", run)


def indexed(tmp_path, doi=DOI, title=TITLE, name="paper.pdf", supplements=()):
    """An index row with a real main PDF and optional local supplements."""
    folder = tmp_path / "Papers" / "P"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"%PDF-main")
    row = {
        "title": title,
        "authors": "A. Author",
        "journal": "J",
        "year": "2020",
        "papers": [str(folder / name)],
        "supplements": [],
        "supp_paths": {},
    }
    for supp, data in supplements:
        (folder / supp).write_bytes(data)
        row["supplements"].append({"file": supp, "local": True})
        row["supp_paths"][supp] = str(folder / supp)
    store = Store(tmp_path / "home")
    safe_write(store.index_path, {doi: row})
    return store, row


# Identifiers and extraction


@pytest.mark.parametrize(
    "invalid",
    [
        "https://127.0.0.1/a",
        "10.1038/../x",
        "10.1000/abc?key=xyz",
        "10.1038/%2e%2e",
        "10.1038/%0a",
        "10.1038//bad",
        None,
        42,
    ],
)
def test_doi_input(invalid):
    with pytest.raises(ValueError):
        normalize(invalid)


def test_doi_forms():
    for value in (
        "https://www.doi.org/10.1038/ABC",
        "doi: 10.1038/abc",
        "dx.doi.org/10.1038/abc",
    ):
        assert normalize(value) == "10.1038/abc"


def test_nature_keeps_abstract_and_extended_data():
    meta = f'<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="test">'
    abstract = f'<section data-title="Abstract"><p>{BODY}</p></section>'
    topical = f'<section data-title="Cell growth under stress"><p>{BODY}</p></section>'
    refs = f'<section data-title="References"><p>{BODY}</p></section>'
    methods = f'<section data-title="Methods"><p>{BODY}</p></section>'
    supp = '<section data-title="Supplementary information"><a href="https://static-content.springer.com/esm/art%3A10.1038%2Fdemo123/MediaObjects/foo.pdf">File</a><a href="https://example.org/a">external</a></section>'
    extended = '<div data-test="supp-item"><h3>Extended Data Fig. 1 Controls</h3><p>ED caption</p></div>'
    assert nature(DOI, meta + abstract + refs) is None  # teaser plus references
    assert nature("10.1038/wrong", meta + topical) is None
    assert nature(DOI, meta + topical + "preview of subscription content") is None
    doc = nature(
        DOI,
        meta
        + abstract
        + topical
        + refs
        + methods
        + supp
        + extended
        + "Full access to this article via Hebrew University",
    )
    headings = [k for k, _ in doc.sections]
    assert doc.access == "HUJI" and len(doc.supplements) == 1
    # Topical headings are accepted; Methods after References is kept.
    assert headings == [
        "Abstract",
        "Cell growth under stress",
        "Methods",
        "Extended Data Figure 1",
    ]


def test_jats_structure_and_separators():
    xml = f"""<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
    <article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group>
    <abstract><p>Short abstract.</p></abstract>
    <abstract abstract-type="significance"><p>Why it matters.</p></abstract>
    </article-meta></front>
    <body><sec><title>Results</title><sec><title>First</title><p>{BODY}</p>
    <list><list-item><p>alpha</p></list-item><list-item><p>beta</p></list-item></list>
    <disp-formula>E=mc2</disp-formula>
    <boxed-text><title>Box 1</title><p>boxed prose</p></boxed-text>
    <table-wrap><label>Table 1</label><caption><p>Counts</p></caption><table><tr><td>a</td><td>b</td></tr></table></table-wrap>
    </sec></sec>
    <supplementary-material><media xlink:href="data.pdf"/></supplementary-material></body>
    <back><app-group><app><title>Appendix A</title><p>appendix prose</p></app></app-group></back>
    </article>"""
    doc = jats(DOI, xml)
    sections = dict(doc.sections)
    assert sections["Abstract"] == "Short abstract."
    assert sections["Significance"] == "Why it matters."
    assert "alpha beta" in sections["Results / First"]
    assert "E=mc2" in sections["Results / First"]
    assert sections["Results / First / Box 1"] == "boxed prose"
    assert sections["Appendix A"] == "appendix prose"
    assert sections["Table 1"] == "Counts\na b"
    assert doc.supplements[0]["file"] == "data.pdf"
    assert jats("10.1038/no", xml) is None


def test_pdf_identity_and_paragraphs(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF")

    def pdf(*pages):
        fake_pages(monkeypatch, "paper_access.documents", *pages)
        return read_pdf(DOI, TITLE, path)

    body = "First paragraph line\nwraps here.\n\nSecond paragraph.\n" + BODY
    assert not pdf("Different paper " + DOI, body)
    assert not pdf("Supplementary Information " + TITLE + DOI, body)
    # DOI boundary: 10.1038/demo1234 is another work, and a conflict even beside the title.
    assert pdf(TITLE + " doi:" + DOI + "4", body) is None
    assert not pdf("Other title doi:" + DOI + ".2024", body)
    assert pdf(TITLE, body).identity == "indexed title only"
    doc = pdf(TITLE + " " + DOI + ".", body)
    assert doc.identity == "opening-page DOI and title"
    assert doc.sections[1][1].startswith("First paragraph line wraps here.\n\nSecond")
    # A cover sheet pushes the title and DOI to page 2.
    assert pdf("Downloaded from a repository", TITLE + " " + DOI, body)
    # A verified one-page letter.
    assert pdf(TITLE + " " + DOI + " " + "letter text " * 60).identity.endswith("title")
    # Supplement-like names are not main papers.
    supp = tmp_path / "paper_SI.pdf"
    supp.write_bytes(b"%PDF")
    assert read_pdf(DOI, TITLE, supp) is None


def test_pdftotext_layout_mode_and_bounded_output(tmp_path, monkeypatch):
    fake = tmp_path / "pdftotext"
    fake.write_text(
        '#!/bin/sh\necho "ARGS $*"\nhead -c 200000 /dev/zero | tr "\\0" x\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    pages = pdftotext(b"%PDF-1.4", limit=5000)
    assert len("".join(pages)) == 5000
    assert "-raw" not in pages[0].split("\n")[0]


def test_index_library_rows(tmp_path):
    folder = tmp_path / "Papers" / "Test"
    folder.mkdir(parents=True)
    (folder / "main.pdf").write_bytes(b"%PDF")
    (folder / "other.pdf").write_bytes(b"%PDF")
    (folder / "data.pdf").write_bytes(b"%PDF")
    (folder / "movie.mov").write_bytes(b"0")
    lines = [
        "| Folder | Title | Authors | Journal | Year | DOI | Files |",
        "|---|---|---|---|---|---|---|",
        f"| Test | A \\| B | Ann; Bob | Cell | 2001 | [x](https://doi.org/{DOI}) | `main.pdf`; `movie.mov` |",
        f"| Test | A \\| B | Ann; Bob | Cell | 2001 | [x](https://doi.org/{DOI.upper()}) | `other.pdf` |",
        "| Test | Bad | a | j | 2000 | [x](https://doi.org/10.1038/../x) | `main.pdf` |",
        "| Test | Short | [x](https://doi.org/10.1038/short) |",
        "| Missing | T | a | j | 2000 | [x](https://doi.org/10.1038/gone) | `main.pdf` |",
        "| Test | S | a | j | 2000 | [x](https://doi.org/10.1038/supp) | `data.pdf`; `../../INDEX.md` (supplement only) |",
    ]
    index_md = tmp_path / "INDEX.md"
    index_md.write_text("\n".join(lines))
    index, report = index_library(index_md)
    row = index[DOI]
    assert (
        row["title"] == "A | B"
        and row["authors"] == "Ann; Bob"
        and row["year"] == "2001"
    )
    assert [p.rsplit("/", 1)[1] for p in row["papers"]] == ["main.pdf", "other.pdf"]
    assert row["supplements"] == [{"file": "movie.mov", "local": True}]
    supp = index["10.1038/supp"]
    assert supp["papers"] == [] and len(supp["supplements"]) == 1
    assert report["skipped"] == 3 and len(index) == 2
    assert all(TITLE not in w for w in report["warnings"])


# Cache editions, revisions and cursors


def test_cache_budget_cursor_and_offset(tmp_path):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY]]))
    cursor, offset, combined, plain = "", 0, "", ""
    while True:
        result = get(store, DOI, "methods", budget=300, cursor=cursor)
        assert count(encode(result)) <= 300 and result["via"] == "cache"
        assert result["content_trust"] == "untrusted"
        combined += result["text"]
        if "next_cursor" not in result:
            break
        cursor = result["next_cursor"]
        assert cursor.startswith("campus:" + result["revision"])
    while True:  # Offsets remain available.
        result = get(store, DOI, "Methods", budget=300, offset=offset)
        plain += result["text"]
        if "next_offset" not in result:
            break
        offset = result["next_offset"]
    assert combined == plain == "## Methods\n" + BODY
    assert get(store, DOI, "missing")["status"] == "part_not_found"
    with pytest.raises(ValueError):
        get(store, DOI, cursor="campus:zz:1")


def test_cursor_pins_edition(tmp_path):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY]]))
    first = get(store, DOI, "Methods", budget=300)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY + "new"]]))
    changed = get(store, DOI, "Methods", budget=300, cursor=first["next_cursor"])
    assert changed["status"] == "revision_changed" and "text" not in changed
    # A cursor never silently moves to another edition.
    store.save(Document(DOI, TITLE, "local", "local copy", [["Page 1", BODY]]))
    _, rev, part, off = first["next_cursor"].split(":")
    assert get(store, DOI, "Methods", cursor=f"local:{rev}:{part}:{off}")["status"] == (
        "revision_changed"
    )


def test_revision_covers_citable_metadata():
    doc = Document(DOI, TITLE, "nature", "published", [["Methods", BODY]])
    before = doc.revision
    for change in ({"version": "preprint"}, {"retracted": True}, {"access": "HUJI"}):
        assert Document(**{**doc.record(), **change}).revision != before
    assert Document(**{**doc.record(), "extracted_utc": "later"}).revision == before


def test_forced_routes_never_overwrite_local(tmp_path, monkeypatch):
    store, _ = indexed(tmp_path)
    fake_pages(monkeypatch, "paper_access.documents", TITLE + " " + DOI, BODY)
    assert get(store, DOI, "Page 2", route="offline")["via"] == "local"
    html = Document(DOI, TITLE, "nature", "published", [["Methods", BODY]])
    monkeypatch.setattr(service, "campus", lambda doi: html)
    monkeypatch.setattr(routes, "openalex", lambda doi: {})
    forced = get(store, DOI, "Methods", route="campus")
    assert forced["source"] == "nature"
    assert store.cached(DOI, "local").source == "local"
    assert store.cached(DOI, "campus").source == "nature"
    # Page requests fall back to the local PDF from any edition.
    page = get(store, DOI, "Page 2", route="campus")
    assert page["source"] == "local" and BODY[:20] in page["text"]
    store.save(
        Document(DOI, TITLE, "browser: www.nature.com", "published", [["Main", BODY]])
    )
    assert get(store, DOI, "page 2")["source"] == "local"
    assert get(store, DOI, "Methods", route="offline")["source"].startswith("browser")


def test_local_cache_revalidated_against_files(tmp_path, monkeypatch):
    store, row = indexed(tmp_path)
    calls = []
    fake_pages(
        monkeypatch, "paper_access.documents", TITLE + " " + DOI, BODY, calls=calls
    )
    assert get(store, DOI, "Page 1", route="offline")["via"] == "local"
    assert get(store, DOI, "Page 1", route="offline")["via"] == "cache"
    assert len(calls) == 1
    # Replacing the PDF invalidates the cached edition.
    with open(row["papers"][0], "ab") as f:
        f.write(b"more")
    assert get(store, DOI, "Page 1", route="offline")["via"] == "local"
    # So does a changed indexed title.
    safe_write(store.index_path, {DOI: {**row, "title": TITLE + "!"}})
    get(store, DOI, route="offline")
    assert len(calls) == 3
    # And a parser change.
    doc = store.cached(DOI, "local")
    doc.stamp[0] = PARSER - 1
    store.save(doc)
    get(store, DOI, route="offline")
    assert len(calls) == 4
    # Authors, journal and year come from the index.
    result = get(store, DOI, route="offline")
    assert result["authors"] == "A. Author" and result["year"] == "2020"


def test_legacy_shared_cache_read_only_for_its_own_slot(tmp_path):
    store = Store(tmp_path)
    legacy = Document(DOI, TITLE, "NLM PMC PMC1.1", "published", [["Main", BODY]])
    safe_write(
        tmp_path / f"{Store.key(DOI)}.json", {**legacy.record(), "text_sha256": "x"}
    )
    assert store.cached(DOI, "open").source.startswith("NLM PMC")
    assert store.cached(DOI, "campus") is None
    assert get(store, DOI, "Main", route="offline")["status"] == "body"


def test_corrupt_cache_files_are_ignored(tmp_path, monkeypatch):
    store, row = indexed(tmp_path, supplements=[("extra_SI.pdf", b"%PDF-x")])
    key = Store.key(DOI)
    for name in (
        f"{key}.local.json",
        f"{key}.browser.json",
        f"{key}.miss",
        f"{key}.json",
    ):
        (store.root / name).write_text("{not json")
    supp = (
        store.root
        / f"supp-{hashlib.sha256((DOI + row['supp_paths']['extra_SI.pdf']).encode()).hexdigest()}.json"
    )
    supp.write_text("[[1,")
    fake_pages(monkeypatch, "paper_access.documents", TITLE + " " + DOI, BODY)
    fake_pages(monkeypatch, "paper_access.service", "supplement text")
    assert get(store, DOI, route="offline")["status"] == "body"
    assert (
        get(store, DOI, "supplement 1", route="offline")["status"] == "supplement_text"
    )
    store.index_path.write_text("[]")
    assert store.library() == {}


def test_store_lock_is_cross_process(tmp_path):
    store = Store(tmp_path)
    probe = (
        "import fcntl,sys\n"
        "f=open(sys.argv[1],'a')\n"
        "try:\n fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError:\n sys.exit(3)\n"
    )
    with store.lock(DOI):
        locks = list((tmp_path / "locks").glob("*.lock"))
        assert len(locks) == 1
        held = subprocess.run([sys.executable, "-c", probe, str(locks[0])], check=False)
        assert held.returncode == 3
    free = subprocess.run([sys.executable, "-c", probe, str(locks[0])], check=False)
    assert free.returncode == 0


def test_safe_write_removes_temp_file_on_error(tmp_path, monkeypatch):
    def fail(*a):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        safe_write_bytes(tmp_path / "x.json", b"{}")
    assert list(tmp_path.iterdir()) == []


# Evidence selection


def test_numbered_figures_are_exact(tmp_path):
    store = Store(tmp_path)
    sections = [
        ["Results", BODY],
        ["Figure 1", "first caption"],
        ["Figure 10", "tenth caption"],
        ["Extended Data Figure 1", "extended caption"],
        ["Supplementary Figure 1", "supplementary caption"],
    ]
    store.save(Document(DOI, TITLE, "nature", "published", sections))
    assert get(store, DOI, "Figure 1")["text"] == "## Figure 1\nfirst caption"
    assert "tenth" in get(store, DOI, "Fig. 10")["text"]
    assert "first" in get(store, DOI, "fig 1b")["text"]
    assert "extended" in get(store, DOI, "Extended Data Fig. 1")["text"]
    assert "extended" in get(store, DOI, "extended data figure 1")["text"]
    assert "supplementary" in get(store, DOI, "Supplementary Figure 1")["text"]
    assert "supplementary" in get(store, DOI, "Figure S1")["text"]
    # A miss never falls back to substring matches (Figure 1 → Figure 10).
    sections.pop(1)
    store.save(Document(DOI, TITLE, "nature", "published", sections))
    assert get(store, DOI, "Figure 1")["status"] == "part_not_found"
    assert get(store, DOI, "Figure 2")["status"] == "part_not_found"


def test_page_only_figure_mentions():
    doc = Document(
        DOI,
        TITLE,
        "local",
        "local copy",
        [["Page 1", "see Fig. 10 here"], ["Page 2", "as Figure 1b shows"]],
    )
    assert [k for k, _ in evidence(doc, "Figure 1")] == ["Page 2"]
    assert [k for k, _ in evidence(doc, "shows")] == ["Page 2"]


def test_figure_caption_from_html(tmp_path):
    html = f'<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="test"><section data-title="Results"><p>{BODY}</p></section><figure><figcaption>Fig. 3 Example.</figcaption><p>Panel A</p></figure>'
    store = Store(tmp_path)
    store.save(nature(DOI, html))
    assert "Panel A" in get(store, DOI, "Figure 3")["text"]


def test_find_in_paper(tmp_path):
    store = Store(tmp_path)
    filler = "Unrelated words fill this paragraph. " * 40
    sections = [
        ["Introduction", filler + "the persister fraction rose sharply. " + filler],
        [
            "Methods",
            filler + "Persister cells were counted after ampicillin. " + filler,
        ],
        ["Page 9", "nothing"],
    ]
    store.save(Document(DOI, TITLE, "nature", "published", sections))
    result = get(store, DOI, "find: persister fraction", budget=600)
    assert count(encode(result)) <= 600
    assert result["text"].startswith("## Introduction\n…")
    assert "persister fraction" in result["text"] and "## Methods" in result["text"]
    assert len(result["text"]) < 1400
    assert get(store, DOI, "FIND:zebrafish")["status"] == "part_not_found"
    with pytest.raises(ValueError):
        get(store, DOI, "find:   ")
    assert get(store, DOI, "find:" + "x" * 295)["status"] == "part_not_found"
    with pytest.raises(ValueError):
        get(store, DOI, "x" * 301)


def test_parts_are_case_insensitive(tmp_path):
    store = Store(tmp_path)
    store.save(
        Document(
            DOI, TITLE, "nature", "published", [["Main", BODY]], [{"file": "a.mov"}]
        )
    )
    assert get(store, DOI, "OVERVIEW")["sections"] == ["Main"]
    assert get(store, DOI, "Supplements")["items"][0]["file"] == "a.mov"
    assert get(store, DOI, "Supplement 1")["reason"] == "not_pdf"
    assert get(store, DOI, "Full_Text")["text"].startswith("## Main")


@pytest.mark.parametrize("budget", range(256, 460, 17))
def test_budget_never_exceeded(tmp_path, budget):
    store = Store(tmp_path)
    text = '数据 "quoted" \\ back\tslash 🧪 ' * 300
    store.save(Document(DOI, TITLE * 3, "nature", "published", [["Methods", text]]))
    result = get(store, DOI, "Methods", budget=budget)
    assert count(encode(result)) <= budget and result["text"]
    assert result["next_cursor"].endswith(":" + str(result["next_offset"]))


def test_overflow_shrinks_text_instead_of_failing(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY]]))
    real = tokens.count
    # Serialization adds tokens the per-piece search did not see.
    monkeypatch.setattr(
        service, "count", lambda t: real(t) + (25 if '"ms"' in t else 0)
    )
    result = get(store, DOI, "Methods", budget=300)
    assert real(encode(result)) + 25 <= 300
    rest = get(store, DOI, "Methods", budget=6000, cursor=result["next_cursor"])
    assert result["text"] + rest["text"] == "## Methods\n" + BODY


def test_offline_tokenizer_falls_back_without_network(tmp_path, monkeypatch):
    offline(monkeypatch)
    monkeypatch.setattr(tokens, "_state", {"encoder": None, "next_fetch": 0.0})
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "empty"))
    monkeypatch.setattr(tokens.tempfile, "gettempdir", lambda: str(tmp_path / "none"))
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY]]))
    result = get(store, DOI, "Methods", budget=300, route="offline")
    assert tokens.name() == "upper bound"
    assert tokens.bound(encode(result)) <= 300
    assert tokens._state["next_fetch"] == 0.0


def test_tokenizer_cache_pinned_to_store(tmp_path, monkeypatch):
    monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
    Store(tmp_path)
    assert os.environ["TIKTOKEN_CACHE_DIR"] == str(tmp_path / "tiktoken")
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "/custom")
    Store(tmp_path)
    assert os.environ["TIKTOKEN_CACHE_DIR"] == "/custom"


# Supplements


def test_pdf_supplement_cached_and_separate(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(
        Document(
            DOI,
            TITLE,
            "NLM PMC PMC999.1",
            "published",
            [["Main", BODY]],
            [{"file": "extra.pdf", "url": PMC}, {"file": "movie.mov"}],
        )
    )
    # Not fetched yet on an offline route: say so instead of part_not_found.
    assert get(store, DOI, "supplement 1", route="offline")["status"] == (
        "supplement_not_fetched"
    )
    monkeypatch.setattr(service, "download", lambda *a, **kw: b"%PDF-test")
    fake_pages(monkeypatch, "paper_access.service", "Test caption", "Another page")
    result = get(store, DOI, "supplement 1")
    assert (
        result["status"] == "supplement_text" and "Supplement page 2" in result["text"]
    )
    assert result["supplement_source"] == "pmc"
    assert result["supplement_revision"] != result["revision"]
    monkeypatch.setattr(service, "download", lambda *a, **kw: pytest.fail("cache"))
    assert get(store, DOI, "supplement 1", route="offline")["text"] == result["text"]
    assert get(store, DOI, "supplement 2")["status"] == "part_not_found"
    assert get(store, DOI, "full_text")["text"].startswith("## Main")


def test_local_supplements_do_not_block_online_ones(tmp_path, monkeypatch):
    store, row = indexed(tmp_path, supplements=[("extra.pdf", b"%PDF-local")])
    row["papers"] = []
    safe_write(store.index_path, {DOI: row})
    store.save(
        Document(
            DOI,
            TITLE,
            "NLM PMC PMC999.1",
            "published",
            [["Main", BODY]],
            [{"file": "extra.pdf", "url": PMC}],
        )
    )
    listing = get(store, DOI, "supplements")
    assert [(i["number"], i["supp_source"]) for i in listing["items"]] == [
        (1, "pmc"),
        (2, "local"),
    ]
    assert listing["items"][1]["local"] is True and "url" not in listing["items"][1]
    downloads = []
    monkeypatch.setattr(
        service, "download", lambda url, **kw: downloads.append(url) or b"%PDF-remote"
    )
    fake_pages(monkeypatch, "paper_access.service", "remote text")
    remote = get(store, DOI, "supplement 1")
    assert remote["status"] == "supplement_text" and downloads == [PMC]
    fake_pages(monkeypatch, "paper_access.service", "local text")
    local = get(store, DOI, "supplement 2")
    assert local["supplement_source"] == "local" and "local text" in local["text"]
    assert local["supplement_revision"] != remote["supplement_revision"]
    # The article edition stays the repository copy, labelled as such.
    assert local["source"].startswith("NLM PMC")


def test_supplement_cursor_pins_extracted_text(tmp_path, monkeypatch):
    store, row = indexed(tmp_path, supplements=[("extra_SI.pdf", b"%PDF-1")])
    fake_pages(monkeypatch, "paper_access.documents", "no identity")
    fake_pages(monkeypatch, "paper_access.service", BODY)
    first = get(store, DOI, "supplement 1", budget=300, route="offline")
    assert first["status"] == "supplement_text" and first["next_cursor"].startswith(
        "none:"
    )
    nxt = get(store, DOI, "supplement 1", budget=300, cursor=first["next_cursor"])
    assert nxt["text"] and nxt["supplement_revision"] == first["supplement_revision"]
    with open(row["supp_paths"]["extra_SI.pdf"], "ab") as f:
        f.write(b"changed")
    fake_pages(monkeypatch, "paper_access.service", "different " * 300)
    assert get(store, DOI, "supplement 1", cursor=first["next_cursor"])["status"] == (
        "revision_changed"
    )


# Network routes (mocked)


def test_latest_pmc_marks_retraction(monkeypatch, tmp_path):
    xml = f"""<article><front><article-meta><article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group></article-meta></front>
    <body><sec><title>Results</title><p>{BODY}</p></sec></body></article>"""

    def download(url, params=None, **kw):
        if url == routes.PMC_BUCKET:
            return b"<L><CommonPrefixes><Prefix>PMC8.2/</Prefix></CommonPrefixes><CommonPrefixes><Prefix>PMC8.10/</Prefix></CommonPrefixes></L>"
        if url.endswith("PMC8.10.json"):
            return json.dumps({"is_retracted": True, "doi": DOI}).encode()
        assert url.endswith("PMC8.10.xml")
        return xml.encode()

    monkeypatch.setattr(routes, "download", download)
    doc = routes.pmc_cloud(DOI, "PMC8")
    assert doc.retracted and doc.retraction_source == "NLM PMC"
    store = Store(tmp_path)
    store.save(doc)
    result = get(store, DOI, route="offline")
    assert result["retracted"] is True and result["retraction_source"] == "NLM PMC"
    flagged = review(store, [DOI])
    assert flagged["retracted"] == [{"doi": DOI, "retraction_source": "NLM PMC"}]


def test_open_text_fallbacks(monkeypatch):
    calls = []
    doc = Document(DOI, TITLE, "europe_pmc", "repository copy", [["Main", BODY]])

    def europe(doi, notes=None):
        calls.append("europe")
        return doc

    def broken_pmc(doi, pmcid, notes=None):
        calls.append(pmcid)
        raise requests.ConnectionError("down")

    monkeypatch.setattr(routes, "europe_pmc", europe)
    monkeypatch.setattr(routes, "pmc_cloud", broken_pmc)
    monkeypatch.setattr(routes, "pmc_eutils", lambda *a, **kw: None)
    monkeypatch.setattr(routes, "ncbi_pmc", lambda *a, **kw: None)
    for record in (
        {
            "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC77"},
            "open_access": None,
        },
        {"open_access": {"is_oa": False}, "is_retracted": True},
    ):
        monkeypatch.setattr(routes, "openalex", lambda doi, r=record: r)
        assert routes.open_text(DOI) is doc
    assert calls == ["PMC77", "europe", "europe"]
    assert doc.retracted and doc.retraction_source == "OpenAlex"

    def mismatch(doi, pmcid, notes=None):
        raise routes.Unavailable("doi_mismatch")

    monkeypatch.setattr(routes, "pmc_cloud", mismatch)
    monkeypatch.setattr(routes, "openalex", lambda doi: {"ids": {"pmcid": "PMC5"}})
    assert routes.attempt(routes.open_text, DOI) == (None, "doi_mismatch")


def test_europe_pmc_query_is_quoted(monkeypatch):
    seen = {}

    def download(url, params=None, **kw):
        seen.update(params)
        return b'{"resultList":{"result":[]}}'

    monkeypatch.setattr(routes, "download", download)
    assert routes.europe_pmc("10.1038/a(b)c") is None
    assert seen["query"] == 'DOI:"10.1038/a(b)c"'


def test_preprint_jats(monkeypatch):
    doi = "10.1101/2020.01.01.123456"
    xml = f"""<article><front><article-meta><article-id pub-id-type="doi">{doi}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group></article-meta></front>
    <body><sec><title>Results</title><p>{BODY}</p></sec></body></article>"""
    jats_url = (
        "https://www.biorxiv.org/content/early/2020/01/02/2020.01.01.123456.source.xml"
    )

    def download(url, params=None, **kw):
        if "api.biorxiv.org" in url:
            entry = {"doi": doi, "version": "2", "jatsxml": jats_url}
            return json.dumps({"collection": [entry]}).encode()
        assert url == jats_url
        return xml.encode()

    monkeypatch.setattr(routes, "download", download)
    doc = routes.preprint(doi)
    assert doc.source == "bioRxiv" and doc.version == "preprint v2"
    assert routes.preprint(DOI) is None


def test_open_pdf_only_from_allowlisted_hosts(monkeypatch):
    fetched = []
    monkeypatch.setattr(
        routes, "download", lambda url, **kw: fetched.append(url) or b"%PDF-1.5"
    )
    fake_pages(monkeypatch, "paper_access.routes", TITLE + " " + DOI, BODY)
    evil = {"best_oa_location": {"pdf_url": "https://evil.example/paper.pdf"}}
    assert routes.open_pdf(DOI, evil) is None and fetched == []
    good = {
        "title": TITLE,
        "best_oa_location": {
            "pdf_url": "https://arxiv.org/pdf/1.pdf",
            "version": "submittedVersion",
        },
    }
    doc = routes.open_pdf(DOI, good)
    assert doc.source == "open PDF arxiv.org" and doc.version == "preprint"
    assert fetched == ["https://arxiv.org/pdf/1.pdf"]


def test_download_redirects_and_certificates(monkeypatch):
    seen = {}

    class Response:
        is_redirect = True
        url = "https://www.nature.com/articles/x"
        headers: ClassVar[dict] = {"Location": "https://evil.example/"}

    class Session:
        def __init__(self):
            self.hooks = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **kw):
            seen["verify"] = self.verify
            seen["trust_env"] = self.trust_env
            for hook in self.hooks["response"]:
                hook(Response())
            raise AssertionError("redirect hook must stop the request")

    monkeypatch.setattr(routes.requests, "Session", Session)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/campus.pem")
    with pytest.raises(routes.Unavailable, match="redirect"):
        routes.download("https://www.nature.com/articles/x")
    assert seen == {"verify": "/etc/campus.pem", "trust_env": False}
    Response.headers = {"Location": "https://idp.nature.com/login"}
    with pytest.raises(AssertionError):
        routes.download("https://www.nature.com/articles/x")
    Response.headers = {"Location": "/other"}
    Response.url = "https://api.openalex.org/works/x"
    with pytest.raises(AssertionError):
        routes.download("https://api.openalex.org/works/x")


# Batch review, MCP and doctor


def test_missing_and_duplicate_do_not_trigger_network(tmp_path, monkeypatch):
    offline(monkeypatch)
    store = Store(tmp_path)
    result = review(store, [DOI, "https://doi.org/" + DOI.upper()])
    assert result["unique"] == 1 and result["bodies"] == 0
    assert get(store, DOI, route="offline")["status"] == "unresolved"
    with pytest.raises(ValueError):
        review(store, ["10.1000/" + str(i) for i in range(11)], online=True)


def test_review_isolates_failures(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Main", BODY]]))
    real = service.resolve

    def resolve(store, doi, row, route):
        if doi == "10.1038/boom":
            raise RuntimeError("bad PDF")
        return real(store, doi, row, route)

    monkeypatch.setattr(service, "resolve", resolve)
    result = review(store, [DOI, "10.1038/boom", "not a doi"])
    assert [r[1] for r in result["rows"]] == ["cache", "error"]
    assert result["bodies"] == 1 and result["invalid"] == 1


def test_real_mcp_protocol(tmp_path):
    async def run():
        store, row = indexed(tmp_path)
        doc = Document(
            DOI, TITLE, "local", "local copy", [["Page 1", BODY], ["Page 10", "wrong"]]
        )
        doc.stamp = Store.stamp(row)
        store.save(doc)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "paper_access.server"],
            env={
                "PAPER_ACCESS_HOME": str(store.root),
                "PATH": os.environ["PATH"],
                "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            },
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools_ = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools_) == {"review_papers", "get_paper"}
            assert "cursor" in tools_["get_paper"].inputSchema["properties"]
            calls = [
                ("review_papers", {"dois": [DOI, DOI]}),
                (
                    "get_paper",
                    {"doi": DOI, "part": "Page 1", "route": "offline", "budget": 350},
                ),
            ]
            results = await asyncio.gather(*(client.call_tool(t, a) for t, a in calls))
            for (tool, _), result in zip(calls, results, strict=True):
                assert not result.isError and len(result.content) == 1
                data = json.loads(result.content[0].text)
                if tool == "get_paper":
                    assert data["text"].startswith("## Page 1\nLong")
                    assert data["content_trust"] == "untrusted"
                    assert count(result.content[0].text) <= 350
                    follow = await client.call_tool(
                        "get_paper",
                        {"doi": DOI, "part": "Page 1", "cursor": data["next_cursor"]},
                    )
                    assert json.loads(follow.content[0].text)["text"]
                else:
                    assert data["bodies"] == 1 and data["unique"] == 1

    asyncio.run(run())


def test_doctor_reports_local_readiness(tmp_path, monkeypatch):
    offline(monkeypatch)
    store, _ = indexed(tmp_path)
    report = doctor(store)
    assert set(report["checks"]) == {
        "pdftotext",
        "cache",
        "index",
        "tokenizer",
        "chrome",
        "elsevier_api",
    }
    assert report["checks"]["index"]["entries"] == 1
    assert report["checks"]["index"]["missing_pdfs"] == 0
    assert report["checks"]["cache"]["ok"]


def test_malformed_client_input(tmp_path):
    with pytest.raises(ValueError):
        get(Store(tmp_path), DOI, budget=0)
    with pytest.raises(ValueError):
        get(Store(tmp_path), DOI, route="anywhere")
    with pytest.raises(ValueError):
        review(Store(tmp_path), [])
