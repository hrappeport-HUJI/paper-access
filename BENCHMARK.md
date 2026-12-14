# Campus pilot · 14 December 2026

## Offline review of an indexed collection

Apple Silicon, 16 GB RAM, Python 3.12, two concurrent extraction workers. One isolated cold pass and five repeats using the populated text cache. Timing covers review processing inside the service. Building the input index, interpreter and MCP startup, vocabulary initialization, model inference and the separate supplement test are excluded.

| Measurement | Result |
|---|---:|
| Unique DOIs | 123 |
| Entries with candidate main PDFs | 112 |
| DOI and title matched on first page | 65 |
| Additional exact long title matches in indexed folders | 27 |
| Unresolved | 31 |
| Cold review | 12.395 s |
| Warm review, five runs in ms | 22, 18, 17, 18, 17 |
| Median warm review | 18 ms |
| Compact cold response, o200k_base | 2,405 tokens |
| Extracted headings and text for all 92 candidates, o200k_base | 1,499,041 tokens |
| Entries with indexed supplements | 20 |
| Indexed supplementary files | 25 |
| Supplement PDFs with extractable text | 18 of 19 |
| Entries with readable supplement PDFs | 17 |
| Supplement extraction time, separately | 2.123 s |

The compact response carries availability information. Answering substantive questions takes additional reads. Token counts measure serialized tool payload or extracted text size. They exclude tool definitions, prompts, reasoning and provider-specific billing. There is no measured model cost reduction here. The 27 title matches need further verification. Extractable text alone does not establish completeness.

## Live checks

- Two separate subscription articles on Nature-family sites returned the institutional access banner and section bodies from on campus. One direct CLI Methods request returned a 377-token result within a 400-token budget. In a separate MCP call the second article's overview returned in 1.439 s and used 144 tokens. A cached figure caption cost 248 tokens.
- An open article resolved through OpenAlex and the NLM PMC cloud dataset. The MCP returned two supplementary PDF records in 2.516 s and 241 tokens. The first PDF took 13.736 s to download and extract. Its excerpt used 577 of 600 tokens. A local repeat in an initialized process took about 2 ms.
- Direct HTTP checks on PNAS and Science earlier encountered challenges. Hosted web search had the PNAS body. No direct HTTP support is claimed for those publishers. Europe PMC timed out on a test article that the NLM dataset supplied.

These are individual observations. The tests establish that the local route can add evidence. They do not measure relative coverage against GPT, Claude or Gemini. The next evaluation should use held-out articles, matched prompts and budgets, signed-in browser baselines, verified body-only facts, supplement references, elapsed time and actual per-provider usage. Record each provider separately. Require retained successes, additional verified successes, no silent version substitutions and no extra requests for already-solved cases.

## Paired browser pilot · 14 December 2026

Six further articles, two per publisher across Nature-family journals, PNAS and Science, were tested on the HUJI network. Each task asked for the first six words of the main text and of Figure 2's caption, plus one supplementary filename when present. References came from direct inspection of the published browser pages, independently of the cache reader. The body and figure test checks retrieval and section selection. It does not establish scientific comprehension, complete extraction, image interpretation or performance on arbitrary paywalls.

### Results by agent

| Agent | Native body | Native Fig. 2 | Native both | Cached both | Native → cached filename |
|---|---:|---:|---:|---:|---:|
| Astra 6.3 | 5/6 | 5/6 | 5/6 | 6/6 | 1/5 → 5/5 |
| Opus 5.5 | 3/6 | 3/6 | 3/6 | 6/6 | 0/5 → 5/5 |
| Gemini Neon | 2/6 | 6/6 | 2/6 | 6/6 | 0/5 → 5/5 |

The primary score checks the first six normalized words of both answers, including panel labels. With exact answer length required, Opus scored 3/6 on cached reads because three correct starts contained a seventh word. Its native score includes a matching preprint, so only two passes used the published version. One additional Opus discovery-only pass was excluded after it did not attempt article fetches. Its replacement used the provider's WebFetch helpers and a local read of a fetched PDF. Neon had three search tool errors. The Astra runs used the native inherited model and did not expose an independent model identifier. The other two provider models were verified from their run records.

Native agents used up to three hosted research calls per article without an interactive browser, local library or paper-access. Fresh agents read the shared captures using three 300-token requests per article. Opus and Neon used MCP. Astra used the same service via CLI because its tool list omitted MCP. No answers were fed to the reading agents. All successful native passage pairs were retained. Every agent found additional pairs. This is a small paired pilot with preloaded browser data, not an equal-cost comparison of cold pipelines.

**Strong browser control.** Direct T3 browser inspection also recovered both targets for all six and filenames for the same five. The bridge adds reusable, bounded reads across agents. No coverage gain over an already successful browser was demonstrated. Two supplementary PDFs were actually downloaded and text-extracted, with nine and six readable pages respectively. The other entries were tested for discovery only. A separately tested seventh paper was excluded from all scores.

### Costs and timing

| Measurement | Observation |
|---|---|
| Native calls, Astra / Opus / Neon | 17 / 16 / 18 |
| Agent-reported task time, native → cached | Astra 149 → 16 s, Opus about 84 → 32 s, Neon 246 → 52.9 s |
| T3 run durations including overhead where available | Opus 104.1 → 46.6 s, Neon 269.8 → 70.1 s |
| Transfer from six already-open tabs | 0.83–0.98 s per paper, about 5.4 s total |
| Separate full helper calls including opening a tab | Science 3.58 s, PNAS 8.76 s |
| Live PNAS article transfer plus first supplementary PDF from an open tab | 6.35 s |
| Timed MCP replay of 18 requests, excluding server setup | 177 ms in total, 1.7 ms median per call |
| Replay response text | 4,174 o200k_base tokens |
| Corresponding extracted section text, including captions | 42,146 o200k_base tokens |

Timing boundaries differ by agent. Acquisition was paid once before the three cached runs. Do not interpret the differences as end-to-end speedups. Provider-wide model tokens were unavailable. The replay count measures serialized response strings only, excluding browser work, tool schemas, reasoning and agent overhead. The longer text is a size reference, not an observed native token bill. A single Opus helper estimate was incomplete and is excluded.

For a rerun, keep references and answers private under .local. Each file is a JSON array with one object per DOI. A reference has doi, base (body and caption prefixes in that order), and supp (list of publisher filenames). Each answer has doi, body, fig and supp (one filename or null). Use null for misses. The scorer checks DOI sets, word prefixes, exact length and membership in the filename list. Check edition and provenance separately.

```sh
.venv/bin/python -m paper_access.score .local/truth.json .local/*-augmented.json
```
