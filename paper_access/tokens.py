"""Response token counts. Offline routes never wait for the tokenizer vocabulary.

The o200k_base encoder is built in memory from verified vocabulary bytes, so tiktoken never
fetches anything itself. Without the vocabulary, count() returns a proven upper bound.
"""

import base64
import hashlib
import json
import os
import tempfile
import zlib
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic

import regex
import tiktoken

VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
# tiktoken_ext.openai_public.o200k_base, copied so that nothing calls tiktoken.load.
PAT_STR = "|".join(  # noqa: FLY002 - one alternative per line, as upstream
    [
        r"""[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?""",
        r"""[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?""",
        r"""\p{N}{1,3}""",
        r""" ?[^\s\p{L}\p{N}]+[\r\n/]*""",
        r"""\s*[\r\n]+""",
        r"""\s+(?!\S)""",
        r"""\s+""",
    ]
)
SPECIAL = {"<|endoftext|>": 199999, "<|endofprompt|>": 200018}
RETRY_SECONDS = 300
_state = {"encoder": None, "next_fetch": 0.0}
# _lock guards _state and is never held across a network request. _fetch_lock lets one
# online caller download at a time; offline callers never wait for it.
_lock = Lock()
_fetch_lock = Lock()

# Which two-byte ASCII strings are o200k_base tokens: bit a*128+b. Generated from the
# vocabulary and checked against it in the tests.
_PAIRS = zlib.decompress(
    base64.b64decode(
        "eNrtVc1rE0EUf5uN2Q0KLjTgejCJsYciWiWnVJMmR72oeBA91BbrwaMoKH40G1REexLx0EBr/cKzSCyl5uNvEAVF"
        "aiMV9SRqN2Sju9nxzWyynQ1SWBD04MBM9sdv3ve8FwF+v+Lwl1YIQMAfmxCJbgj6lO+H/8tnvgkBizhLo/m+bsAj"
        "ZFKMD9JawGLVLM73heUhiqNvWFXkK/GCTL+UF3gG4Nbx5miY4sdnYSALcCh9QhYo3tcHUH04U0g8mGX6ymhvj55q"
        "NfXaLqb/K0yj7Tru0Y49C5RcK7t8bC/FRww4uf6UOrWkOe9h2oT+KPoX1WbEzv0Ilcf3spHihgFj+D2LO9bhy534"
        "mH6LQIMC5A86SSCiNyn/EHb8LZHzW0zSjc8EFRll0I5to/jtffiGsdw8MP6D5d/+CI3Y6WIR77P8WgZY2YubM5vg"
        "BqvfXR1eofxUYH9doTiCVcKeUwtjcqBr1um/tsTjKqmIHl6f8OC8wd03kdc0DrfF6k9OHvHg64rH3txTj711tl1f"
        "xXYbEi8HApx8YE63eCzazQu8PpHNDxe3pWptgsfiojc+0TYt17/hMxpM3k6Dh9dNb7yEhHj9+edfVnmtLS1desfH"
        "L2xf2Bni/U1ezbj38ysjUjIx5NpbaFWkxPIOF698KEvJz++d/nkGQZIfcd/Dne8QicfD6rncZdZvn2j/ALTcHh5n"
        "51Has5QvGZC2nffP+gMOwwY8dwugesY+n79ujGvzPrHhV19N7PFH9OefP3vDeo89k0h/Nj9e//N6Zm19ZoXNv9I9"
        "1q8KTDrz+NpWRitsI26aYCE/L4CcYvV94v6d53rH/y97C4mN"
    )
)
_PIECES = regex.compile(PAT_STR)
# Exact o200k_base counts for pieces of the fixed JSON skeleton (keys, statuses, labels).
# Byte-pair encoding works on each piece alone, so these counts are exact in any text.
# Checked against the vocabulary in the tests.
_EXACT_GROUPS = {
    1: json.loads(
        '[" Abstract"," DOI"," Discussion"," Figure"," Introduction"," Main"," Methods"," '
        'Open"," PDF"," PMC"," Page"," Restart"," Results"," Supplement"," Table"," and"," '
        'article"," author"," auto"," body"," browser"," cache"," copy"," cursor"," doi"," '
        'error"," europe"," full"," http"," https"," indexed"," local"," manuscript"," '
        'match"," missing"," nature"," no"," not"," offline"," only"," open"," opening"," '
        'overview"," page"," part"," published"," publisher"," redirect"," repository"," '
        'revision"," supplement"," supplements"," this"," title"," too"," unavailable"," '
        'unknown"," unresolved"," without"," www","\\",\\"","\\":\\"","-page",".ac",".com",".il",'
        '".net",".org","/\\n\\n","://","=https","Abstract","Alex","Discussion","Figure","Introd'
        'uction","Main","Methods","Open","Page","Restart","Results","Supplement","Table","_bo'
        'dy","_cache","_changed","_count","_cursor","_file","_found","_large","_link","_links'
        '","_not","_offset","_pdf","_records","_required","_revision","_slot","_source","_tex'
        't","_url","_verified","access","article","author","authors","auto","body","browser",'
        '"cache","columns","content","cursor","doi","error","file","full","hint","http","http'
        's","identity","indexed","invalid","issues","items","journal","label","local","manife'
        'st","match","missing","nature","next","not","null","number","offline","open","openin'
        'g","overview","part","published","publisher","reason","redirect","repository","reque'
        'sted","revision","rows","section","sections","source","status","supp","text","title"'
        ',"too","true","unique","unknown","url","version","via","with","www","year"]'
    ),
    2: json.loads(
        '[" HUJI"," NLM"," pmc"," preprint"," untrusted","\\":[[\\"","\\":[],\\"","\\":[]}","\\"]],'
        '\\"","\\"]]}",".nature",".pnas",".science","/\\",\\"","/doi","?url","Farticles","Fwww","'
        'HUJI","_fetched","_mismatch","_pmc","_truncated","_trust","_via","bodies","campus","'
        'continues","europe","huji","preprint","retracted","retraction","supplement","supplem'
        'ents","truncated","unavailable","unresolved","untrusted"]'
    ),
    3: json.loads(
        '["\\":{},\\"",".openathens","/redirector","_supplement","_supplements"]'
    ),
}
_EXACT = {p: n for n, group in _EXACT_GROUPS.items() for p in group}


def pair_token(a, b):
    """Whether the two ASCII bytes a, b form one o200k_base token."""
    i = a * 128 + b
    return bool(_PAIRS[i >> 3] >> (i & 7) & 1)


def vocab_path():
    """Where the vocabulary is kept. Store pins TIKTOKEN_CACHE_DIR to its cache."""
    folder = os.getenv("TIKTOKEN_CACHE_DIR") or os.path.join(
        tempfile.gettempdir(), "data-gym-cache"
    )
    return Path(folder) / hashlib.sha1(VOCAB_URL.encode()).hexdigest()


def _verified(path):
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == VOCAB_SHA256 else None


def build(data):
    """An o200k_base encoder from verified vocabulary bytes. Makes no network request."""
    ranks = {}
    for line in data.splitlines():
        if line:
            token, rank = line.split()
            ranks[base64.b64decode(token)] = int(rank)
    return tiktoken.Encoding(
        name="o200k_base",
        pat_str=PAT_STR,
        mergeable_ranks=ranks,
        special_tokens=SPECIAL,
    )


def _keep(target, data):
    """Best effort: a read-only or missing cache folder only costs a later reload."""
    from .library import safe_write_bytes

    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        safe_write_bytes(target, data)
    except OSError:
        pass


def _load():
    """Build the encoder from a verified local vocabulary. Call with _lock held."""
    if _state["encoder"]:
        return _state["encoder"]
    target = vocab_path()
    data = _verified(target)
    if data is None:
        seed = Path(tempfile.gettempdir()) / "data-gym-cache" / target.name
        data = _verified(seed) if seed != target else None
        if data is None:
            return None
        _keep(target, data)
    return _install(data)


def _install(data):
    try:
        _state["encoder"] = build(data)
    except Exception:  # noqa: BLE001 - any tokenizer failure falls back to the bound
        return None
    return _state["encoder"]


def prepare(download=False):
    """Load o200k_base from disk, seeding it from tiktoken's default cache or, if allowed,
    the network. Returns the encoder, or None to use the conservative bound.

    Only online callers wait for a download in progress. prepare(download=False) checks
    memory and disk and returns at once.
    """
    from .routes import attempt
    from .routes import download as fetch

    with _lock:
        if encoder := _load():
            return encoder
        if not download or monotonic() < _state["next_fetch"]:
            return None
    with _fetch_lock:
        with _lock:
            # Another caller may have fetched it, or failed, while this one waited.
            if encoder := _load():
                return encoder
            if monotonic() < _state["next_fetch"]:
                return None
        raw, _ = attempt(lambda u: fetch(u, limit=8_000_000, seconds=40), VOCAB_URL)
        with _lock:
            if not raw or hashlib.sha256(raw).hexdigest() != VOCAB_SHA256:
                # A transient failure must not disable the tokenizer for good.
                _state["next_fetch"] = monotonic() + RETRY_SECONDS
                return None
            _keep(vocab_path(), raw)
            return _install(raw)


@lru_cache(maxsize=65536)
def _piece_bound(piece):
    """Most tokens byte-pair encoding can leave for one pre-tokenized piece.

    Every byte is a token, so a piece never needs more tokens than bytes. Merging stops only
    when no two adjacent tokens join into a token. Two adjacent single ASCII bytes that form a
    token therefore cannot both remain. A dynamic programme finds the longest split under that
    rule. Tokens longer than one byte are assumed to exist, which only raises the bound.
    """
    if piece in _EXACT:
        return _EXACT[piece]
    # A lone surrogate reaches tiktoken as U+FFFD (3 bytes): count it as 3 bytes too.
    data = piece.encode("utf-8", errors="surrogatepass")
    if not data.isascii():
        return len(data)
    if data.isdigit() and len(data) <= 3:  # Every number 0-999, zero-padded too.
        return 1
    # best[i] = (most tokens over data[:i] ending in a multi-byte token, ... in a single byte)
    none = -1
    best = [(none, none)] * (len(data) + 1)
    best[0] = (0, none)
    for i in range(1, len(data) + 1):
        multi = max(
            (max(best[j]) + 1 for j in (i - 2, i - 3) if j >= 0 and max(best[j]) >= 0),
            default=none,
        )
        single = none
        if best[i - 1][0] >= 0:
            single = best[i - 1][0] + 1
        if best[i - 1][1] >= 0 and not pair_token(data[i - 2], data[i - 1]):
            single = max(single, best[i - 1][1] + 1)
        best[i] = (multi, single)
    return max(best[-1])


def bound(text):
    """An upper bound on o200k_base tokens that needs no vocabulary."""
    return sum(_piece_bound(m) for m in _PIECES.findall(text))


def count(text):
    """o200k_base tokens, or a proven upper bound when the vocabulary is absent."""
    if encoder := _state["encoder"]:
        return len(encoder.encode_ordinary(text))
    return bound(text)


def name():
    return "o200k_base" if _state["encoder"] else "upper bound"
