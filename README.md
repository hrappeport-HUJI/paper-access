# paper-access

A local CLI and stdio MCP server for reading specific papers and checking many DOIs cheaply. Keep your agent’s native discovery tools. Use this when a claim needs the article body, a figure caption or a supplementary PDF.

See the [Mac desktop preview](desktop/README.md) for the automatic Chrome reader and local Claude and ChatGPT packages, and the [expanded native benchmark](BENCHMARK.md#expanded-native-screen--14-december-2026) for the hard-paper screen.

## Start

Use Python 3.12+, uv and Poppler's pdftotext on PATH. On macOS, Homebrew supplies Poppler. From this directory run

```sh
uv sync --locked
.venv/bin/paper-access --help
.venv/bin/paper-access get "$DOI" --part overview
.venv/bin/paper-access get "$DOI" --part Methods --budget 600
.venv/bin/paper-access get "$DOI" --part supplements
.venv/bin/paper-access get "$DOI" --part "supplement 1"
```

Supply a bare DOI or doi.org URL. For MCP use the absolute path of `.venv/bin/paper-access-mcp` as the local command and include the Poppler directory on its PATH. The same two tools work without a Zotero process or key. See [agent guidance](skills/paper-access/SKILL.md).

### Review many papers

```sh
.venv/bin/paper-access index /path/to/Literature/INDEX.md
.venv/bin/paper-access review --library
.venv/bin/paper-access review < dois.txt
.venv/bin/paper-access review --online < short-list.txt
```

Indexing is optional. It reads a Markdown table with Folder, Title, Authors, Journal, Year, DOI link and Files, beside a Papers directory with a subfolder per entry. Files are listed by original name in backticks. Mark rows containing only supplements with "supplement only". Reindex after adding files. An unmatched DOI can still use online routes.

- **review_papers(dois, online=False)** deduplicates up to 200 DOIs and returns one compact row per unique work. Offline is the default. Online checks missing DOIs through OpenAlex, NLM PMC and Europe PMC in batches of up to 10. This mode never crawls journal sites.
- **get_paper(doi, part, budget, offset, route, check_caption="")** returns a JSON text block. Use overview, a heading, Figure N for captions, Page N, full_text, supplements, supplement N, or supplement N page M for a specific physical PDF page. Resume at next_offset with the same DOI and part. After a forced online retrieval, use auto for cached pages. Recheck the revision when continuing. A budget of 256–16,000 o200k_base tokens applies to the encoded response, excluding the host's tool envelope. Very small budgets can be insufficient for metadata. The tokenizer may download its vocabulary once.

### Routes and limitations

Auto prefers a validated browser capture, then earlier extractions and local PDFs before trying an open repository, a supported direct publisher request and then Chrome. Page requests can still use a local PDF. Offline prevents article network calls. Campus forces an on-demand Nature or Springer article request through the machine's network. Open forces repository lookup. Forced successful reads update the ordinary cache. A browser capture is stored separately. With HUJI enabled, Chrome can try OpenAthens automatically after a publisher access prompt. See [off-campus setup](desktop/README.md#off-campus) for the shared sign-in window and automatic retries. The server neither signs in nor takes browser cookies. Institution credentials stay with the user. A handoff link is not evidence of access.

Open retrieval uses OpenAlex metadata, [NIH NLM NCBI PubMed Central Article Datasets on AWS](https://registry.opendata.aws/ncbi-pmc/) and Europe PMC. Repository copies can differ from final published articles. When the public XML collection has no copy, the reader can check the DOI on PMC HTML and look for its associated files. Figure extraction includes separately stored figures and appendices. It uses no LLM.

Use `part=sources` with auto or open to request additional leads from OpenAlex and Semantic Scholar, including repository links, preprints and author-hosted PDFs when indexed. These services receive the DOI. URLs are unverified leads and are never downloaded automatically from search results. Ask the agent to check author or lab publication pages using its search tools if the indexes have no copy. To enable the optional [Unpaywall API](https://unpaywall.org/api/v2), set `PAPER_ACCESS_UNPAYWALL_EMAIL` in the local server environment. This sends that contact email and the requested DOI to Unpaywall on alternative-source lookups. Leave it unset to skip Unpaywall.

For a preprint caption, call the published DOI with `part="Figure 2"` and pass its provisional text in `check_caption` (CLI `--check-caption`). If the returned edition is provisional, request a published copy with the browser route. PA compares 28–48 normalized opening characters with numbered captions. It can identify a matching prefix under a different figure number. A prefix cannot establish identity of the image, all panels or the entire caption. No comparison text is sent to publishers.

A body match indicates substantial extractable text. PDF title-only matches are provisional. A PDF section query returns pages mentioning that term. Numbered figure requests also look for printed caption starts in single-PDF folders. Check the page before quoting, especially for multi-column layouts. Check the relevant passage, edition and author list before citing. Scans, single-page items, missing titles, publisher challenges and some layouts can fail. Tables and images need independent visual checks. Supplement counts describe manifest records. Supplement extraction accepts PDFs up to 16 MB, including one PDF in a bounded ZIP from PMC or a local file. Ambiguous archives are skipped. Some PMC files still require manual download when the site asks for verification. Video and other media are listed only. Local main PDFs are limited to 60 MB.

Cache and index live in ~/.cache/paper-access by default. Override with PAPER_ACCESS_HOME or CLI --home. The cache contains private text and local paths and is readable to the current OS account. Use a separate cache per user. Keep this server local, and provide it only to trusted agents. Cache cleanup is described below. Reindexing alone does not invalidate an existing text copy.

## Cache and Zotero suggestions

Use a dedicated private cache directory. Once a day on use, housekeeping removes expired article and figure text after 90 days, supplement text after 14 days and failed local extraction markers after one day. It then prunes least recently accessed extractions toward a 1,000 MB target, configurable with PAPER_ACCESS_CACHE_MB. This is a cleanup target, so a large review can exceed it until the next sweep. Only generated filenames in the cache root are eligible. No original PDFs, browser downloads, Zotero items, library index or unrelated folders are traversed for cleanup.

```sh
.venv/bin/paper-access cache
.venv/bin/paper-access cache --apply
.venv/bin/paper-access cache --clear
.venv/bin/paper-access suggest --exclude /path/to/zotero-csl.json
```

Cache commands preview by default. Add --apply to perform the indicated removal. --clear selects all disposable extractions. Reading history is stored separately in usage.sqlite as DOI, title, last read and count. Stale entries expire after 365 days of inactivity. Removing that file with clients closed resets history. Only successful excerpt reads count, with 30 minutes of inactivity per DOI defining a new consultation. Batch triage and metadata checks do not count. The local suggest command lists papers consulted twice or more. Optionally exclude a Zotero CSL JSON export or one DOI per line. Review the list before adding identifiers to Zotero. There are no Zotero requests or automatic imports.

## Browser integration

The optional [Chrome companion](desktop/README.md) can satisfy browser requests and automatic misses outside T3. It reuses one minimized reader window in the chosen profile with explicit publisher permissions. Offline reads and review batches never open tabs. The existing T3 helper remains available separately.

The T3 code-mode helper in [the skill](skills/paper-access/SKILL.md) reads visible publisher pages on www.pnas.org, www.science.org and www.nature.com. The publisher must expose the matching DOI, title and a substantial article body. The helper collects captions, section text and supplement links. It uses a fresh tab in the T3 browser profile. This profile can differ from everyday Chrome. No Chrome extension or password export is required.

The MCP server cannot drive T3 on its own. The host agent runs the helper on demand. It passes chunks over a local process input stream with terminal echo disabled. The importer checks the article URL, DOI, snapshot digest, body and supplement destinations before publishing a cache entry. The digest checks transfer integrity. It cannot vouch for publisher content. A sign-in redirect or challenge may need human help. No unattended sign-in has been tested.

All clients sharing the cache can then use get_paper with route browser, or run

```sh
.venv/bin/paper-access get "$DOI" --route browser --part "Figure 2" --budget 300
.venv/bin/paper-access get "$DOI" --route browser --part supplements
```

For PNAS or Science the optional numbered PDF step clicks an exact download link and checks the browser completion record against its DOI and filename. The browser manages the original download. Extracted page text lives in the private cache. Other media are only listed. If a publisher changes its HTML, the tool can return incomplete text or a handoff.

## Checks

```sh
.venv/bin/python -m pytest -q
.venv/bin/ruff check paper_access tests
node --test tests/bridge.test.mjs
.venv/bin/python -m paper_access.benchmark /path/to/Literature/INDEX.md
```

The benchmark uses a temporary empty extraction cache and reports aggregates. See [the campus pilot](BENCHMARK.md) and [design decisions](DECISIONS.md).
