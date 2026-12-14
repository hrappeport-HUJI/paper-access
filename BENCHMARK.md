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
