"""Chrome starts this local host. One private Unix socket, one request at a time."""

import base64
import fcntl
import json
import os
import re
import secrets
import select
import signal
import socket
import struct
import sys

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
            client.settimeout(36)
            client.connect(str(path))
            client.sendall(json.dumps([doi, number]).encode())
            client.shutdown(socket.SHUT_WR)
            return client.makefile("rb").read(64).decode() or "disconnected"
    except OSError:
        return "disconnected"


def job_for(store, doi, number):
    doi, url = target(doi)
    if not re.fullmatch(r"10\.\d+/[a-z0-9][a-z0-9._-]*", doi):
        raise ValueError("Unsupported DOI")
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
    if state in ("disabled", "timeout", "oversize", "no_body"):
        return state
    return "handoff"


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
            listener.listen(1)
            send({"state": "ready"})
            while True:
                readable, _, _ = select.select([listener, sys.stdin], [], [])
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
                        job = job_for(store, doi, number)
                        send(job)
                        signal.alarm(24)
                        try:
                            reply = receive()
                        finally:
                            signal.alarm(0)
                        outcome = accept(store, job, reply)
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
