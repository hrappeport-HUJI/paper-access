# paper-access

A local CLI and stdio MCP server for reading specific papers and checking many DOIs cheaply. Keep your agent’s native discovery tools. Use this when a claim needs the article body, a figure caption or a supplementary PDF.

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
- **get_paper(doi, part, budget, offset, route)** returns a JSON text block. Use overview, a heading, Figure N for captions, Page N, full_text, supplements, or supplement N. Resume at next_offset with the same DOI and part. After a forced online retrieval, use auto for cached pages. Recheck the revision when continuing. A budget of 256–16,000 o200k_base tokens applies to the encoded response, excluding the host's tool envelope. Very small budgets can be insufficient for metadata. The tokenizer may download its vocabulary once.

### Routes and limitations

Auto prefers a validated browser capture, then earlier extractions and local PDFs before trying a supported publisher or open repository. Page requests can still use a local PDF. Offline prevents article network calls. Campus forces an on-demand Nature-family article request through the machine's network. Open forces repository lookup. Forced successful reads update the ordinary cache. A browser capture is stored separately. On a miss the server offers HUJI OpenAthens and a supported browser target, if available. The server neither signs in nor takes browser cookies. Institution credentials stay with the user. A handoff link is not evidence of access.

Open retrieval uses OpenAlex metadata, [NIH NLM NCBI PubMed Central Article Datasets on AWS](https://registry.opendata.aws/ncbi-pmc/) and Europe PMC. Repository copies can differ from final published articles. OpenAlex location links are candidates. This release does not follow arbitrary PDF links. The service sends only requested identifiers on network routes. It uses no LLM.

A body match indicates substantial extractable text. PDF title-only matches are provisional. A PDF section query returns pages mentioning that term. Check the relevant passage, edition and author list before citing. Scans, single-page items, missing titles, publisher challenges and some layouts can fail. Tables and images need independent visual checks. Supplement counts describe manifest records. Text extraction is limited to PDFs up to 16 MB. Video and other media are listed only. Local main PDFs are limited to 60 MB.

Cache and index live in ~/.cache/paper-access by default. Override with PAPER_ACCESS_HOME or CLI --home. The cache contains private text and local paths and is readable to the current OS account. Use a separate cache per user. Keep this server local, and provide it only to trusted agents. Cached copies persist until refreshed or cleared. Reindexing alone does not invalidate an existing text copy.

## Browser integration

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
