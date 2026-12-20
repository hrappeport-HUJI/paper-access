# paper-access

A local CLI and stdio MCP server for reading specific papers and checking many DOIs cheaply — strictly additive alongside your agent's native `web_search`, `web_fetch`, and browser tools. Use it when a claim needs verified article text, a figure/Extended Data caption, or a supplementary PDF.

## Quick start for HUJI scholars (or point your agent here)

> **Using an AI coding agent?** Point Claude Code, Codex, T3 Code, or Cursor at `https://github.com/hrappeport-HUJI/paper-access` and ask it to install `paper-access`, wire up the MCP server + skill, and run `doctor` following the steps below.

**Prerequisites:** Python 3.12+, [`uv`](https://docs.astral.sh/uv/), Poppler's `pdftotext` (`brew install poppler` on macOS, `sudo apt install poppler-utils` on Debian/Ubuntu), and Google Chrome (optional — used directly via system Chrome for off-campus/Wi-Fi HUJI login, so no `playwright install` download is needed).

### 1. Clone and install

```sh
git clone https://github.com/hrappeport-HUJI/paper-access.git
cd paper-access
uv sync --locked
```

### 2. Warm HUJI access and verify

- **Wired HUJI campus Ethernet:** Nature-family HTML works directly with no sign-in.
- **HUJI Wi-Fi or off campus (default — isolated profile):** run `.venv/bin/paper-access login` once (or let your agent call `get_paper(..., route="browser")` once) to sign into HUJI OpenAthens inside an isolated Chrome profile (`~/.cache/paper-access/chrome-profile`, `0o700`, separate from your everyday Chrome). Session cookies are kept alive inside that profile for up to 14 days (refreshing automatically on each fetch), and all subsequent `route="auto"` reads run invisibly in headless Chrome without stealing focus.
- **Optional — borrow your everyday Chrome session (`PAPER_ACCESS_CHROME_CDP=1`):** if you want `paper-access` to share whatever publishers you are already signed into in your running Chrome (Chrome 146+), enable `chrome://inspect/#remote-debugging` in Chrome and set `PAPER_ACCESS_CHROME_CDP=1` (in your shell or MCP `env`). Nature fetches run with zero tabs opened; other publishers open and close a single temporary tab and never modify Chrome's cookies or close your browser. When Chrome is closed or debugging is off, `paper-access` falls back automatically to the isolated profile.

Run one online fetch (this also caches the local `o200k_base` tokenizer vocabulary once) and check readiness:

```sh
.venv/bin/paper-access get 10.1038/s41586-020-2649-2 --part overview
.venv/bin/paper-access doctor
```

`"ok": true` confirms everything is ready (indexing a local PDF folder and setting `ELSEVIER_API_KEY` are both optional).

### 3. Connect MCP and the agent skill

Replace `/ABS/PATH/TO/paper-access` with your clone directory. On Apple Silicon macOS, keep `/opt/homebrew/bin` on `PATH` so the MCP server finds `pdftotext`.

- **Claude Code:**
  ```sh
  claude mcp add --scope user paper-access -- /ABS/PATH/TO/paper-access/.venv/bin/paper-access-mcp
  ln -s /ABS/PATH/TO/paper-access/skills/paper-access ~/.claude/skills/paper-access
  ```
- **Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`):
  ```json
  {
    "mcpServers": {
      "paper-access": {
        "command": "/ABS/PATH/TO/paper-access/.venv/bin/paper-access-mcp",
        "env": { "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" }
      }
    }
  }
  ```
- **Codex** (`~/.codex/config.toml`):
  ```toml
  [mcp_servers.paper-access]
  command = "/ABS/PATH/TO/paper-access/.venv/bin/paper-access-mcp"
  env = { PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" }
  ```
  and symlink the skill: `ln -s /ABS/PATH/TO/paper-access/skills/paper-access ~/.codex/skills/paper-access`
- **Other MCP hosts (T3 Code, Cursor, etc.):** register `/ABS/PATH/TO/paper-access/.venv/bin/paper-access-mcp` as a stdio MCP server with Poppler on `PATH`, and add [skills/paper-access/SKILL.md](skills/paper-access/SKILL.md) to your skills directory.

### Optional extras

- **Elsevier / Cell Press XML on campus:** get a free personal API key at [dev.elsevier.com](https://dev.elsevier.com/) and export `ELSEVIER_API_KEY` (or add it to the MCP server's `env`).
- **Local PDF library:** see [Local PDF library (optional)](#local-pdf-library-optional) below to index your own PDFs and supplements for instant offline lookup.
- **Other institutions:** set `PAPER_ACCESS_REDIRECTOR` to your institution's OpenAthens or EZproxy prefix (defaults to HUJI OpenAthens: `https://go.openathens.net/redirector/huji.ac.il?url=`).

## CLI examples

```sh
.venv/bin/paper-access --help
.venv/bin/paper-access get "$DOI" --part overview
.venv/bin/paper-access get "$DOI" --part Methods --budget 600
.venv/bin/paper-access get "$DOI" --part supplements
.venv/bin/paper-access get "$DOI" --part "supplement 1 page 2"
.venv/bin/paper-access get "$DOI" --part "supplement:41586_2020_1234_MOESM1_ESM.pdf page 1"
.venv/bin/paper-access get "$DOI" --part "find:persister fraction"
.venv/bin/paper-access doctor
```

Supply a bare DOI or `doi.org` URL. No Zotero process or key is required. See [agent guidance](skills/paper-access/SKILL.md).

### Local PDF library (optional)

`paper-access` never scans your disk on its own. If you keep local PDFs and want instant offline lookup before hitting the network, put an `INDEX.md` next to a `Papers/` directory containing one subfolder per paper:

```text
Literature/
├── INDEX.md
└── Papers/
    └── Smith2024_Example/
        ├── paper.pdf
        └── supplement_SI.pdf
```

`INDEX.md` uses a 7-column Markdown table with a Markdown `doi.org` link in column 6 and original filenames in backticks in column 7:

```markdown
| Folder | Title | Authors | Journal | Year | DOI | Files |
|---|---|---|---|---|---|---|
| Smith2024_Example | Example study | Smith et al. | Nature | 2024 | [10.1038/example](https://doi.org/10.1038/example) | `paper.pdf`, `supplement_SI.pdf` |
```

Then index it once:

```sh
.venv/bin/paper-access index /path/to/Literature/INDEX.md
```

This writes the resolved DOI-to-file map into `~/.cache/paper-access/index.json`, which both the CLI and MCP server use automatically. Re-run `paper-access index` after adding or moving files (and run `.venv/bin/paper-access doctor` to confirm no indexed PDFs are missing). Escape a pipe inside a cell as `\|`, and mark rows containing only supplements with `supplement only`. Malformed rows are skipped and reported by line number; duplicate DOIs are merged. If you have an existing folder of PDFs without an `INDEX.md`, you can ask your agent to generate one in this format. If you skip indexing altogether, `paper-access` works normally via OA repositories and HUJI publishers.

### Review many papers

```sh
.venv/bin/paper-access review --library
.venv/bin/paper-access review < dois.txt
.venv/bin/paper-access review --online < short-list.txt
```

- **review_papers(dois, online=False)** deduplicates up to 200 DOIs and returns one compact row per unique work. Offline is the default. Online checks missing DOIs through OpenAlex, NLM PMC, Europe PMC and bioRxiv in batches of up to 10. This mode never crawls journal sites. A failing DOI gets an error row; invalid input is counted. Retracted works are listed separately.
- **get_paper(doi, part, budget, offset, route, cursor)** returns a JSON text block. Use overview, a heading, Figure N, Extended Data Figure N or Supplementary Figure N for captions, Page N, full_text, `find:<words>` for the best ±250-character snippets with their section or page, supplements, `supplement N`, `supplement N page P`, `supplement:<filename>`, or `supplement:<filename> page P` for one exact filename (up to 200 characters) that never shifts when the list changes. When a remote and a local record share that filename the response is `ambiguous_supplement` with numbered `candidates`; request one as supplement N. Parts are case-insensitive except the filename. A numbered figure or table is matched exactly: Figure 1 never returns Figure 10. Continue with next_cursor and the same part. The cursor pins the edition, its revision and the normalized part; a changed edition or a different part (Methods → Results, find:alpha → find:beta) returns revision_changed rather than other text. A `find:` part is bound to its lower-cased words, exactly what the search uses, so a find:ß cursor never continues find:ss. Pass either a cursor or an offset, never both. A supplements list carries `manifest_revision`, which covers the DOI and the article edition, so two DOIs with identical files never share a cursor; a supplement's `supplement_revision` covers the DOI, the article edition, its source, filename and bytes. Responses with extracted text, titles or headings carry `content_trust: "untrusted"`. A retraction reported by OpenAlex or PMC is remembered for the DOI and flagged with `retracted` and `retraction_source` on every edition, on unresolved responses (including a retraction first seen by the OpenAlex lookup behind `open_links`) and on revision_changed. `truncated` (or `supplement_truncated`) marks text cut at the 4 MB extraction cap. A budget of 256–16,000 o200k_base tokens applies to every encoded response, revision_changed and ambiguous_supplement included, excluding the host's tool envelope; optional metadata is dropped and long titles are shortened to fit, and a response that still cannot fit is an `Increase budget` error, never an oversized answer. Offline reads never wait for a tokenizer download in progress. Online routes may download the tokenizer vocabulary once into the cache; a failed download is retried after five minutes. The encoder is built from the verified local file, so tiktoken never fetches anything itself. Until then, and always on the offline route without the file, counts use a proven upper bound on o200k_base, so a budget is never exceeded.

**Breaking changes in this release.** Cursors have a fourth field (the part) and cursors from earlier releases are rejected: restart the part without one. `get --offset` together with `--cursor` is an error. The browser importer takes `--title` beside `--article-pdf`. Revisions now include the title, retraction source and truncation, so cached cursors restart once.

### Routes and limitations

Each DOI keeps up to four editions: browser, campus (publisher HTML or Elsevier API XML), local (indexed PDF) and open (repository copy). Auto prefers them in that order, before trying a supported publisher or open repository. A forced read never replaces another edition. Page N falls back to another cached paginated edition (local PDF, browser PDF, open PDF) when the chosen edition has no pages. A local edition is dropped as soon as its PDF leaves the index. Offline prevents article network calls. Campus forces an on-demand Nature-family HTML request or, when `ELSEVIER_API_KEY` (and optional `ELSEVIER_INSTTOKEN`) is set, an official Elsevier Article Retrieval API (`10.1016/`) XML request through the machine's network. Open forces repository lookup. On a miss the server offers HUJI OpenAthens and a supported browser target, if available. The server neither signs in nor takes browser cookies. Institution credentials stay with the user. A handoff link is not evidence of access.

Open retrieval uses OpenAlex metadata, [NIH NLM NCBI PubMed Central Article Datasets on AWS](https://registry.opendata.aws/ncbi-pmc/), Europe PMC and bioRxiv/medRxiv JATS. OpenAlex's open-access flag never ends the search. As a last resort a single get reads OpenAlex's best open PDF, but only from an allowlist of repositories (arXiv, bioRxiv, Europe PMC, PMC, Zenodo and similar) and only if its opening pages print the DOI or the exact title; online review never downloads PDFs. Repository copies can differ from final published articles. Every request and redirect must be plain https (no port or user info) and redirects stay within one provider's hosts. Proxy variables are ignored; REQUESTS_CA_BUNDLE or SSL_CERT_FILE is honoured. The service sends only requested identifiers on network routes. It uses no LLM.

A body match indicates substantial extractable text; for JATS that means prose in `<body>`, not abstracts, back matter or body sections typed abstract, summary, significance, author-summary, teaser or data-availability. PDF identity is heuristic rather than cryptographic: page 1 must print no complete DOI other than the requested one (including wrapped suffixes like `D:\npart2` or `D.\n2024`), page 2 counts only when page 1 has no DOI and no reference list, text after a References heading is ignored, and common correction, erratum, retraction and letter-to-the-editor notices are rejected unless requested by title. PDF title-only matches are provisional. A PDF section query returns pages mentioning that term, and a figure query returns pages citing that figure. Check the relevant passage, edition and author list before citing. Scans, missing titles, publisher challenges and some layouts can fail. Tables and images need independent visual checks. Supplement counts describe manifest records. Remote and local supplement files are listed separately, each with `supp_source`; two indexed folders of one DOI with files of the same name keep both records; a supplement response reports its own `supplement_source` and `supplement_revision` beside the article's. Offline, an unfetched repository file returns supplement_not_fetched. Text extraction is limited to supplement PDFs up to 16 MB. Video and other media are listed only. Local main PDFs are limited to 60 MB.

Cache and index live in ~/.cache/paper-access by default. Override with PAPER_ACCESS_HOME or CLI --home. The cache contains private text and local paths and is readable to the current OS account. Use a separate cache per user. Keep this server local, and provide it only to trusted agents. A local edition is reused only while its files' size and modification time, the indexed title and the parser version are unchanged. Other cached editions persist until refreshed or cleared. Cache writes are atomic and locked across processes. The tokenizer vocabulary is kept in the cache's tiktoken folder unless TIKTOKEN_CACHE_DIR is set.

## Browser integration

Outside T3 Code, `paper-access` uses the local Google Chrome installation via Playwright against an isolated profile under the cache directory (`chrome-profile`, `0o700`), leaving your everyday Chrome untouched and closing Chrome after each fetch. On `route="auto"`, Chrome runs strictly headlessly (invisible, never popping up windows during a literature search). Off campus or on campus Wi-Fi, run `.venv/bin/paper-access login` (or call `get_paper(..., route="browser")` once) to sign into your institution (configured by `PAPER_ACCESS_REDIRECTOR`, defaulting to HUJI OpenAthens); session cookies stay inside Chrome's own encrypted profile (retained up to 14 days and refreshed on each successful fetch) so subsequent `auto` reads run invisibly without re-prompting. Use `--route browser` when you explicitly want a visible window (for sign-in or Cloudflare-gated sites such as PNAS and Science), or `.venv/bin/paper-access import "$DOI" /path/to/paper.pdf` to import a manually downloaded PDF. Set `PAPER_ACCESS_CHROME_CDP=1` (with Chrome 146+'s `chrome://inspect/#remote-debugging` enabled, or a loopback URL like `http://127.0.0.1:9222`) to opt in to borrowing your running everyday Chrome's live session first, falling back to the isolated profile whenever Chrome is closed. Set `PAPER_ACCESS_NO_BROWSER=1` to disable Chrome completely.

Inside T3 Code, the code-mode helper in [the skill](skills/paper-access/SKILL.md) reads visible publisher pages on www.pnas.org, www.science.org and www.nature.com, including their /doi/full/ and /doi/abs/ redirects. The publisher must expose the matching DOI, title and a substantial article body. The helper collects abstracts, section text, figure and Extended Data captions and supplement links. For other publishers it clicks the first visible link to the page's own `citation_pdf_url` on the same site and accepts a new download whose URL matches that link, or the same host and path with the exact values of every original query key (permitting additional signing keys, while rejecting conflicting values for original keys). It imports the article PDF, which must print the DOI on its opening page (plus the page or indexed title when known; if neither title is available, DOI-only opening-page matching applies), under the identity checks above; a title-only match is not enough. It is labelled `browser PDF` (or `preprint` for bioRxiv and medRxiv DOIs). Query strings and fragments are stripped only from the URL passed on the command line, after the download was matched. It uses a fresh tab in the T3 browser profile. This profile can differ from everyday Chrome. No Chrome extension or password export is required.

The MCP server cannot drive T3 on its own. The host agent runs the helper on demand. The page serializes and hashes its capture once, then the helper passes it as base64 chunks over a local process input stream with terminal echo disabled. The importer checks the article URL, DOI, snapshot digest, body and supplement destinations before publishing a cache entry. The digest checks transfer integrity. It cannot vouch for publisher content. On a sign-in redirect or challenge the helper returns handoff with the tab left open for the user. No unattended sign-in has been tested.

All clients sharing the cache can then use get_paper with route browser, or run

```sh
.venv/bin/paper-access get "$DOI" --route browser --part "Figure 2" --budget 300
.venv/bin/paper-access get "$DOI" --route browser --part supplements
```

For PNAS or Science the optional supplement step clicks the download link for one exact approved filename and checks the browser completion record against its DOI and filename. New bytes always replace an older extraction of the same file; a refreshed file over 16 MB returns too_large and drops the older extraction, as does one that yields no text. The browser manages the original download. Extracted page text lives in the private cache. Other media are only listed. If a publisher changes its HTML, the tool can return incomplete text or a handoff.

## Checks

```sh
.venv/bin/python -m pytest -q
.venv/bin/ruff check paper_access tests
.venv/bin/ruff format --check paper_access tests
node --test tests/bridge.test.mjs
.venv/bin/python -m paper_access.benchmark /path/to/Literature/INDEX.md
```

The benchmark uses a temporary empty extraction cache and reports aggregates. See [the campus pilot](BENCHMARK.md) and [design decisions](DECISIONS.md).
