import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from paper_access import companion, history
from paper_access.challenge import evaluate
from paper_access.documents import Document
from paper_access.library import Store
from paper_access.service import get, review

DOI = "10.1073/pnas.1234"
URL = "https://www.pnas.org/doi/" + DOI
PDF = "https://www.pnas.org/doi/suppl/" + DOI + "/suppl_file/si.pdf"


def test_host_roundtrip_and_origin(tmp_path):
    out = tmp_path / "build"
    subprocess.run([sys.executable, "desktop/build.py", str(out)], check=True)
    marketplace = json.loads((out / ".agents/plugins/marketplace.json").read_text())
    [entry] = marketplace["plugins"]
    plugin = out / entry["source"]["path"]
    assert marketplace["name"] == "paper-access-local"
    assert entry["source"]["source"] == "local"
    assert json.loads((plugin / "plugin.json").read_text())["name"] == entry["name"]
    config = json.loads((out / (companion.HOST + ".json")).read_text())
    assert len(config["allowed_origins"]) == 1
    host = config["path"]
    assert subprocess.run(
        [host, "chrome-extension://other/"], timeout=5, check=False
    ).returncode
    with TemporaryDirectory(dir="/tmp") as base:
        store = Store(base)
        with subprocess.Popen(
            [host, *config["allowed_origins"]],
            env={**os.environ, "PAPER_ACCESS_HOME": base},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as proc:

            def read():
                (n,) = struct.unpack("=I", proc.stdout.read(4))
                return json.loads(proc.stdout.read(n))

            try:
                assert read() == {"state": "ready"}
                with ThreadPoolExecutor(1) as worker:
                    future = worker.submit(
                        get, store, DOI, "Figure 2", 350, 0, "browser"
                    )
                    job = read()
                    assert job["doi"] == DOI and set(job) == {"id", "doi"}
                    raw = json.dumps(
                        {
                            "url": URL,
                            "doi": DOI,
                            "title": "Test article",
                            "sections": [["Main", "Test article. " * 200]],
                            "figures": [["Figure 2", "Proof."]],
                            "supplements": [PDF],
                        }
                    )
                    data = json.dumps(
                        {
                            "id": job["id"],
                            "state": "ready",
                            "hash": hashlib.sha256(raw.encode()).hexdigest(),
                            "chunk": raw,
                        }
                    ).encode()
                    proc.stdin.write(struct.pack("=I", len(data)) + data)
                    proc.stdin.flush()
                    result = future.result(timeout=10)
                    assert result["via"] == "chrome" and "Proof." in result["text"]
                    assert get(store, DOI, route="browser")["via"] == "browser_cache"
                proc.stdin.close()
                assert proc.wait(timeout=5) == 0
                assert not companion.endpoint(store).exists()
            finally:
                if proc.poll() is None:
                    proc.kill()


def test_only_verified_numbered_supplements(tmp_path):
    store = Store(tmp_path)
    doc = Document(
        DOI, "demo", "publisher", "published", [], [{"url": PDF, "file": "si.pdf"}]
    )
    store.save(doc, browser=True)
    assert companion.job_for(store, DOI, 1)["pdf"] == PDF
    for bad in [False, 0, 2, "/tmp/anything"]:
        with pytest.raises(ValueError):
            companion.job_for(store, DOI, bad)
    with pytest.raises(ValueError):
        companion.accept(store, companion.job_for(store, DOI, None), {"id": "other"})
    with pytest.raises(ValueError):
        companion.job_for(store, "10.1038/.", None)


def test_offline_never_requests_chrome(tmp_path, monkeypatch):
    store = Store(tmp_path)
    monkeypatch.setattr(companion, "request", lambda *_: pytest.fail("called Chrome"))
    assert get(store, DOI, route="offline")["status"] == "unresolved"
    assert review(store, [DOI])["bodies"] == 0


def test_auto_miss_only(tmp_path, monkeypatch):
    from paper_access import service

    store = Store(tmp_path)
    monkeypatch.setattr(service, "attempt", lambda *a: (None, "unavailable"))
    calls = []

    def simulate(s, d):
        calls.append(d)
        s.save(
            Document(d, "demo", "browser", "published", [["Main", "text"]]),
            browser=True,
        )
        return "captured"

    monkeypatch.setattr(companion, "request", simulate)
    assert get(store, DOI)["via"] == "chrome"
    assert get(store, DOI)["via"] == "browser_cache"
    assert calls == [DOI]


def test_page_specific_supplement(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(
        Document(
            DOI, "demo", "publisher", "published", [], [{"url": PDF, "file": "si.pdf"}]
        ),
        browser=True,
    )
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: SimpleNamespace(stdout=b"First\fSecond\fThird"),
    )
    job = companion.job_for(store, DOI, 1)
    assert (
        companion.accept(
            store, job, {"id": job["id"], "state": "pdf", "data": "JVBERi0="}
        )
        == "captured"
    )
    result = get(store, DOI, "supplement 1 page 2", route="offline")
    assert result["text"] == "## Supplement page 2\nSecond"
    assert (
        get(store, DOI, "supplement 1 page 4", route="offline")["status"]
        == "page_not_found"
    )


def test_sweep_preview_expiry_lru_and_originals(tmp_path, monkeypatch):
    s = Store(tmp_path)
    now = time.time()

    def make(key, age, size=5):
        p = tmp_path / key
        p.write_bytes(b"a" * size)
        os.utime(p, (now - age * history.DAY,) * 2)
        return p

    old = make("a" * 64 + ".browser.json", 91)
    supp = make("supp-" + "b" * 64 + ".json", 15)
    miss = make("c" * 64 + ".miss", 2)
    stale = make("d" * 64 + ".json", 70, 600000)
    fresh = make("fig-" + "e" * 64 + ".json", 2, 600000)
    original = make("paper.pdf", 250)
    symlink = s.path(DOI)
    symlink.symlink_to(original)
    s.index_path.write_text("{}")
    assert history.sweep(tmp_path)["selected"] == 3 and old.exists()
    monkeypatch.setenv("PAPER_ACCESS_CACHE_MB", "1")
    assert history.sweep(tmp_path, apply=True)["selected"] == 4
    assert not any(p.exists() for p in [old, supp, miss, stale])
    assert fresh.exists()
    history.sweep(tmp_path, apply=True, clear=True)
    assert all(p.exists() for p in (s.index_path, original, symlink))


def test_suggestions_not_inflated_by_batch_or_pagination(tmp_path):
    store = Store(tmp_path)
    store.save(
        Document(DOI, "title", "local", "local copy", [["Page 1", "words " * 500]])
    )
    review(store, [DOI])
    assert not (tmp_path / "usage.sqlite").exists() or not history.suggestions(tmp_path)
    now = time.time()
    history.record(tmp_path, DOI, "title", now=now - 3600)
    get(store, DOI, "Page 1")
    get(store, DOI, "Page 1", offset=5)
    assert history.suggestions(tmp_path) == [
        {"doi": DOI, "title": "title", "sessions": 2}
    ]
    known = tmp_path / "known.txt"
    known.write_text(DOI.upper())
    assert history.suggestions(tmp_path, known) == []
    known.write_text(json.dumps([{"DOI": DOI}, {"title": "No DOI"}]))
    assert history.suggestions(tmp_path, known) == []


def test_failure_set_distinguishes_shared_and_different_misses():
    words = "one two three four five six"
    ref = {"doi": DOI, "fig2": words, "fig3": words, "supp": "si.pdf", "page2": words}
    perfect = {**ref, "calls": 3, "errors": 0}
    summary, hard = evaluate(
        [ref], {"a": [{**perfect, "page2": None}], "b": [{**perfect, "fig3": None}]}
    )
    assert summary["all_incomplete"] == 1 and summary["same_field_missed_by_all"] == 0
    assert hard[0]["missed"]["a"] == ["page2"]
    with pytest.raises(ValueError):
        evaluate([ref], {"a": [perfect, perfect]})


def test_one_login_replays_requests_and_checks_each_publisher(tmp_path, monkeypatch):
    store = Store(tmp_path)
    recovery = companion.Recovery(store)
    calls = []
    signed_in = False

    def exchange(job):
        action = job.get("action", "capture")
        calls.append((action, job.get("doi")))
        if action == "check":
            return {"state": "returned" if signed_in else "waiting"}
        if action == "institution":
            return {"state": "login_pending"}
        if not signed_in:
            return {"state": "access_required", "id": job["id"]}
        doi, url = companion.target(job["doi"])
        raw = json.dumps(
            {
                "doi": doi,
                "url": url,
                "title": "Synthetic paper",
                "sections": [["Main", "Paper body " * 210]],
                "figures": [],
                "supplements": [],
            }
        )
        return {
            "id": job["id"],
            "state": "ready",
            "hash": hashlib.sha256(raw.encode()).hexdigest(),
            "chunk": raw,
        }

    monkeypatch.setattr(companion, "exchange", exchange)
    dois = [DOI, "10.1126/science.test"]
    for d in [*dois, DOI]:
        assert recovery.handle(companion.job_for(store, d, None)) == "login_pending"
    assert [a for a, _ in calls] == ["capture", "institution", "capture"]
    recovery.advance()
    assert len(recovery.waiting) == 2
    signed_in = True
    recovery.advance()
    assert not recovery.waiting and len(recovery.resuming) == 2
    for d in dois:
        recovery.advance()
        assert store.cached(d, browser=True).doi == d
    assert recovery.delay() is None


@pytest.mark.parametrize(
    "state",
    ["publisher_error", "rate_limited", "challenge", "invalid", "subscription_denied"],
)
def test_no_auth_for_other_failures(tmp_path, monkeypatch, state):
    store = Store(tmp_path)
    recovery = companion.Recovery(store)
    calls = []

    def exchange(job):
        assert "action" not in job
        calls.append(job["doi"])
        return {"id": job["id"], "state": state}

    monkeypatch.setattr(companion, "exchange", exchange)
    monkeypatch.setattr(
        companion,
        "request",
        lambda s, d: recovery.handle(companion.job_for(s, d, None)),
    )
    result = get(store, DOI, route="browser", budget=256)
    assert result["issues"]["browser"] == state
    if state in ("publisher_error", "rate_limited"):
        assert "huji" not in result and "browser_url" not in result
        get(store, "10.1073/pnas.5678", route="browser")
        get(store, "10.1126/science.demo", route="browser")
        assert calls == [DOI, "10.1126/science.demo"]


def test_institution_return_alone_never_means_access(tmp_path, monkeypatch):
    store = Store(tmp_path)
    recovery = companion.Recovery(store)
    states = iter(["access_required", "returned", "access_required"])
    monkeypatch.setattr(
        companion, "exchange", lambda job: {"id": job["id"], "state": next(states)}
    )
    assert recovery.handle(companion.job_for(store, DOI, None)) == "access_unconfirmed"
    assert not store.cached(DOI, browser=True)
    assert recovery.delay() is None


def test_cancel_releases_all_waiters(tmp_path, monkeypatch):
    store = Store(tmp_path)
    recovery = companion.Recovery(store)
    states = iter(["no_body", "login_pending", "cancelled"])
    monkeypatch.setattr(
        companion, "exchange", lambda job: {"id": job["id"], "state": next(states)}
    )
    assert recovery.handle(companion.job_for(store, DOI, None)) == "login_pending"
    recovery.advance()
    assert recovery.delay() is None
    assert not store.cached(DOI, browser=True)


def test_open_precedes_direct_access_and_retraction_stops_fallback(
    tmp_path, monkeypatch
):
    from paper_access import service

    store = Store(tmp_path)
    calls = []
    doi = "10.1038/demo"

    def attempt(fetch, identifier):
        calls.append(fetch.__name__)
        if fetch is service.open_text:
            return None, "unavailable"
        return Document(
            identifier, "test", "campus", "published", [["Main", "text"]]
        ), None

    monkeypatch.setattr(service, "attempt", attempt)
    assert get(store, doi)["via"] == "campus"
    assert calls == ["open_text", "campus"]

    def retracted(fetch, identifier):
        assert fetch in (service.open_text, service.alternatives)
        return None, "retracted"

    monkeypatch.setattr(service, "attempt", retracted)
    monkeypatch.setattr(
        companion, "request", lambda *_: pytest.fail("Unexpected browser retry")
    )
    assert get(store, "10.1038/another")["issues"]["open_text"] == "retracted"


def test_queued_supplement_reports_existing_login(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(
        Document(
            DOI, "demo", "browser", "published", [], [{"file": "si.pdf", "url": PDF}]
        ),
        browser=True,
    )
    monkeypatch.setattr(companion, "request", lambda *_: "login_pending")
    result = get(store, DOI, "supplement 1 page 2", 256, route="browser")
    assert result["issues"]["browser"] == "login_pending"
    assert "huji" not in result and "browser_url" not in result
    assert "offline" in result["next"]
