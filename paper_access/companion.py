"""Chrome starts this local host. One private Unix socket, one request at a time."""

import base64
import fcntl
import json
import os
import secrets
import select
import signal
import socket
import struct
import sys
from time import monotonic

from .browser import ingest, supplement, target
from .library import Store

HOST = "org.paper_access.chrome"


def endpoint(store):
    return store.root / "chrome.sock"


def request(store, doi, number=None):
    """Ask an already running extension. No Chrome launch or permission prompts."""
    try:
        path = endpoint(store)
        if not path.is_socket():
            return "disconnected"
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(60)
            client.connect(str(path))
            client.sendall(json.dumps([doi, number]).encode())
            client.shutdown(socket.SHUT_WR)
            return client.makefile("rb").read(64).decode() or "disconnected"
    except OSError:
        return "disconnected"


def job_for(store, doi, number):
    doi, url = target(doi)
    job = {"id": secrets.token_hex(16), "doi": doi}
    if number is not None:
        doc = store.cached(doi, browser=True)
        if (
            type(number) is not int
            or not doc
            or not 1 <= number <= len(doc.supplements)
        ):
            raise ValueError("Unknown supplement")
        item = doc.supplements[number - 1]
        if (
            url.startswith("https://www.nature.com/")
            or not item["file"].lower().endswith(".pdf")
            or supplement(doi, item["url"]) != item
        ):
            raise ValueError("Invalid PDF link")
        job["pdf"] = item["url"]
    return job


def receive():
    header = sys.stdin.buffer.read(4)
    if len(header) != 4:
        raise EOFError
    (length,) = struct.unpack("=I", header)
    if not 0 < length <= 22_000_000:
        raise EOFError
    return json.loads(sys.stdin.buffer.read(length))


def send(job):
    data = json.dumps(job).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


def accept(store, job, reply):
    if reply.get("id") != job["id"]:
        raise ValueError("Unexpected response")
    state = reply["state"]
    if (
        "pdf" not in job
        and state == "article_pdf"
        and job["doi"].startswith("10.1007/")
    ):
        from .documents import publisher_pdf

        doc = publisher_pdf(
            job["doi"], reply["title"], base64.b64decode(reply["data"], validate=True)
        )
        if not doc:
            return "invalid"
        store.save(doc, browser=True)
        return "captured"
    if "pdf" in job and state == "pdf":
        from .service import read_supplement

        raw = base64.b64decode(reply["data"], validate=True)
        if len(raw) > 16_000_000 or not raw.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
        item = supplement(job["doi"], job["pdf"])
        pages = read_supplement(store, job["doi"], item, {}, "offline", browser_pdf=raw)
        return "captured" if pages else "no_text"
    if "pdf" not in job and state == "ready":
        ingest(store, job["doi"], reply["chunk"].encode(), reply["hash"])
        return "captured"
    if state in (
        "disabled",
        "timeout",
        "oversize",
        "no_body",
        "access_required",
        "subscription_denied",
        "publisher_error",
        "rate_limited",
        "challenge",
        "verification_pending",
        "invalid",
    ):
        return state
    return "handoff"


def exchange(job):
    send(job)
    signal.alarm(24)
    try:
        reply = receive()
        if reply.get("id") != job["id"]:
            raise ValueError("Unexpected response")
        return reply
    finally:
        signal.alarm(0)


class Recovery:
    """One sign-in per Chrome connection. Pending work is memory-only."""

    def __init__(self, store):
        self.store = store
        self.waiting = {}
        self.pending_reason = "login_pending"
        self.resuming = {}
        self.backoff = {}
        self.next_check = 0
        self.silent_until = 0

    def control(self, action, **fields):
        return exchange({"id": secrets.token_hex(16), "action": action, **fields})[
            "state"
        ]

    def capture(self, job):
        result = accept(self.store, job, exchange(job))
        if result in ("publisher_error", "rate_limited", "challenge"):
            self.pause(job, result)
        return result

    def pause(self, job, result):
        publisher = job["doi"].split("/")[0]
        self.backoff[publisher] = (
            monotonic() + (300 if result == "rate_limited" else 60),
            result,
        )

    def handle(self, job, *, replay=False):
        key = (job["doi"], job.get("pdf"))
        if key in self.waiting:
            return self.pending_reason
        if (
            self.waiting
            and self.pending_reason == "verification_pending"
            and any(
                d.split("/")[0] == job["doi"].split("/")[0] for d, _ in self.waiting
            )
        ):
            if len(self.waiting) >= 200:
                return "queue_full"
            self.waiting[key] = job
            return self.pending_reason
        if key in self.resuming:
            return "resuming"
        until, reason = self.backoff.get(job["doi"].split("/")[0], (0, None))
        if monotonic() < until:
            return reason

        result = self.capture({**job, "replay": True} if replay else job)
        if result == "verification_pending":
            self.pending_reason = result
            self.waiting[key] = job
            self.next_check = monotonic() + 1
            return result
        if result not in ("access_required", "no_body"):
            return result
        if self.waiting:
            if len(self.waiting) >= 200:
                return "queue_full"
            self.waiting[key] = job
            return self.pending_reason

        state = self.control(
            "institution",
            doi=job["doi"],
            silentOnly=replay or monotonic() < self.silent_until,
        )
        if state == "institution_disabled":
            return result
        if state == "returned":
            # A redirect is never proof of access. Validate a new direct capture.
            retry = self.capture({**job, "id": secrets.token_hex(16)})
            if retry == "verification_pending":
                self.pending_reason = retry
                self.waiting[key] = job
                self.next_check = monotonic() + 1
            return "access_unconfirmed" if retry == "access_required" else retry
        if state == "login_pending":
            self.pending_reason = state
            self.waiting[key] = job
            self.next_check = monotonic() + 1
        if state in ("publisher_error", "rate_limited"):
            self.pause(job, state)
        return (
            state
            if state
            in ("login_pending", "publisher_error", "rate_limited", "cancelled")
            else "handoff"
        )

    def delay(self):
        if self.waiting:
            return max(0, self.next_check - monotonic())
        return 0 if self.resuming else None

    def advance(self):
        if self.waiting:
            state = self.control("check")
            if state == "waiting":
                self.next_check = monotonic() + 1
                return
            if self.pending_reason == "login_pending":
                self.silent_until = monotonic() + 60
            if state == "returned":
                self.resuming.update(self.waiting)
            elif state in ("publisher_error", "rate_limited"):
                self.pause(next(iter(self.waiting.values())), state)
            self.waiting.clear()
        elif self.resuming:
            # Yield to other clients between jobs. Recheck grants and only
            # reuse immutable DOI-bound requests already validated by job_for.
            key = next(iter(self.resuming))
            job = self.resuming.pop(key)
            self.handle({**job, "id": secrets.token_hex(16)}, replay=True)


def serve(store):
    root = store.root
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Use a private cache directory")
    path = endpoint(store)
    with (
        (root / "chrome.lock").open("a") as lock,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket():
            path.unlink()
        listener.bind(str(path))
        try:
            listener.listen(16)
            recovery = Recovery(store)
            send({"state": "ready"})
            while True:
                readable, _, _ = select.select(
                    [listener, sys.stdin], [], [], recovery.delay()
                )
                if not readable or (recovery.waiting and recovery.delay() == 0):
                    try:
                        recovery.advance()
                    except (
                        ValueError,
                        KeyError,
                        TypeError,
                        AttributeError,
                        OSError,
                        RecursionError,
                    ):
                        recovery.waiting.clear()
                    continue
                if sys.stdin in readable:
                    return  # Chrome closed the port or sent an unsolicited message.
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(2)
                    try:
                        data = conn.makefile("rb").read(1025)
                        if len(data) > 1024:
                            raise ValueError("Large request")
                        doi, number = json.loads(data)
                        if doi == "sites" and number is None:
                            result = exchange(
                                {"id": secrets.token_hex(16), "action": "sites"}
                            )
                            outcome = "sites:" + str(int(result["count"]))
                        else:
                            job = job_for(store, doi, number)
                            outcome = recovery.handle(job)
                    except (
                        OSError,
                        ValueError,
                        KeyError,
                        TypeError,
                        AttributeError,
                        RecursionError,
                    ):
                        outcome = "invalid"
                    try:
                        conn.sendall(outcome.encode())
                    except OSError:
                        pass
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != sys.argv[2]:
        sys.exit("Unexpected extension origin")
    try:
        serve(Store())
    except (EOFError, BrokenPipeError):
        pass
