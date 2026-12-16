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

## Expanded native screen · 14 December 2026

Twelve additional papers from the indexed collection, disjoint from the six-paper pilot. Six Nature-family, four PNAS and two Science. This selection requires local published PDFs with verifiable figure captions. Four have a known main supplementary PDF. It is deliberately enriched for testable evidence, so these scores are not population estimates.

Three fresh agents in T3 received the same DOIs and instructions without access to the library, solutions or MCP. Each had at most three hosted calls per article, up to two related URLs or queries per call. Astra used web.run, Opus used WebFetch helpers with one local read of downloaded output, and Neon had search_web only. This measures the available tools in T3. The vendors’ standalone apps and their Deep Research modes were not tested.

The primary test requires six normalized words after each main Figure 2 and Figure 3 label, including panel letters. For four papers it also requires the main SI PDF filename and six opening words on physical page two, skipping a standalone page number. References were manually transcribed from published PDFs before scoring. A short heading or a matching filename alone earns no credit for missing words. Normalization lowercases and removes punctuation. Null, wrong and incomplete answers count as misses. The score checks text agreement, with no automatic proof of source provenance.

| Native tools | Fig. 2 | Fig. 3 | Both | SI file | SI page | All requested fields | Calls | Agent-reported time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Astra 6.3 | 8/12 | 7/12 | 6/12 | 0/4 | 0/4 | 3/12 | 36 | 146 s |
| Opus 5.5 | 7/12 | 4/12 | 4/12 | 2/4 | 1/4 | 3/12 | 23 | 483 s |
| Neon | 10/12 | 6/12 | 6/12 | 3/4 | 0/4 | 3/12 | 35 | 522 s |

**Challenge cohort.** Eleven papers had a miss by one or more agents. Seven had a specific field missed by all three. Four shared misses involved Figure 3. Three of these had short or differing heading continuations and one was wholly unanswered. Three shared misses involved the inside of a supplementary PDF. Two of Neon's supplied page-two answers disagreed with the PDF. Keep the one fully solved control and partial successes when checking regressions. Do not infer seven inaccessible articles. Provider errors and site challenges were included. Error-count conventions and time boundaries differ. Comparable billed token totals were unavailable.

**New retrieval from this Mac.** With empty caches and no local library or Chrome extension, the service recovered four of the seven shared fields. Three Nature-family article requests returned both correct caption prefixes, two with HUJI confirmation. Each request plus a cached second figure took 1.13–1.54 s. PMC yielded one correct SI page in 4.16 s including its manifest. Another repository returned a different supplement format, and two articles remained unresolved. These targeted probes used the known failure list. They are separate from the offline control.

**Offline engineering control.** With existing PDFs, a fresh temporary cache and deterministic extraction, the service recovered 24/24 caption starts, 4/4 SI filenames and 4/4 SI page openings. The 32 service calls took 9.933 s cold and 0.081 s warm and returned 8,555 and 8,550 o200k_base tokens respectively. This includes the response metadata and excludes model, tool envelope, startup, library acquisition and tokenizer initialization. A 320-token budget applies per call. The lookup and parsing rules were developed on these papers, including a fix for merged words and a new targeted supplement-page request. Treat this as a regression test, not an independent test of generalization or a model speedup.

### Reproduce privately

Under the ignored .local directory, keep a reference JSON array of objects with doi, fig2, fig3, supp and page2. Use null for both SI fields on unstarred tasks. Each provider file contains those keys, calls and errors as integers and optionally urls. Use distinct provider filenames. The following command prints aggregates, creates a private list of misses by field without answer text, and optionally runs the local PDF control against the existing index. Use a fresh output path each time.

```sh
.venv/bin/python -m paper_access.challenge .local/expanded/reference.json \
  .local/expanded/astra.json .local/expanded/opus.json .local/expanded/neon.json \
  --misses .local/expanded/next.json --local-control
```

For a prospective comparison, freeze the task list before new runs. Compare native alone, native plus cold retrieval without the library, and native plus warm retrieval. Record edition, successful and broken prior answers, time to first evidence, total time, tool payload and provider usage separately. Use another held-out sample for generalization.

### Seven shared misses revisited on campus

We recaptured the seven papers through T3 in a fresh cache with no local library index. This evaluated precisely the field missed by all three native agents on each paper. All four Figure 3 caption starts and all three physical page-two excerpts matched the six-word PDF references. All three filenames also matched. The supplementary PDFs had 13, 21 and 53 pages with extractable text. Summed browser helper durations were 62.718 seconds, including the PDF steps. The two subscription Nature-family pages displayed the HUJI access banner.

The registered Claude Desktop server command and the locally installed ChatGPT desktop plugin command each returned all seven matches from this isolated cache over stdio MCP. Seven responses used 1,914 o200k_base tokens per client, with 320 tokens allowed per call. Timings for those calls were 174 and 152 ms respectively, including first-use tokenizer initialization within each server, excluding MCP startup, model inference and browser acquisition.

This is a targeted recovery test. T3 performed the live browser work. The replay launched each configured server directly, with neither a desktop chat nor a model in the loop. It does not measure how reliably the desktop apps select the tool, or establish that the independent Chrome extension can complete the same live requests.

### Live Chrome follow-up · 14 December 2026

The user-enabled extension in the campus Chrome profile captured all seven article bodies, with one Science timeout resolved on retry. Version 0.2.1 recovered all four Figure 3 targets and located the three requested PDF filenames. The download links redirected, so none of the page-two excerpts were available from Chrome. Testing with the indexed library present would have hidden the problem because it held all three files.

After reloading version 0.2.2, we requested the three missing supplements by number from the existing Chrome article manifests. No browser PDF text cache entries existed for these files. The two PNAS requests took 7.679 and 7.621 s and the Science request took 12.801 s including extraction. Each returned the correct six words from physical page two. The files yielded 13, 21 and 53 pages of text respectively. The 28.101 s sum covers these three requests only. We tested the longer article timeout separately with simulated slow loading.

To isolate this result, a temporary cache contained only the seven Chrome article captures and their browser-sourced supplement text, with no library index, local PDFs or T3 captures. Both installed MCP server commands returned all seven matches and all three filenames. The seven reads took 163.0 ms for Claude’s configuration and 155.3 ms for ChatGPT’s, with 1,914 o200k_base response tokens each. This measures server replay, excluding startup and model inference. It combines the original article captures with the fixed downloads. It does not measure desktop chat tool selection or a fresh end-to-end run of all seven articles after the update.

## Mac retrieval versus Paper Access 0.3.0 · 16 December 2026

**Use general Mac retrieval for fresh evidence and preserve it as a fallback.** In this campus test a general-purpose agent completed 24 of 30 papers. A second agent restricted to Paper Access completed 13. Both succeeded on the same 13, only the general agent succeeded on 11, and both missed six. No additional paper was completed by the MCP. This evaluates the tool on its own. The union is a retrospective calculation, not a run of a hybrid agent.

### Scope and scoring

Two separate, same-model Codex agents received the same 30 title and DOI pairs, evidence requests and approximate time allowance. Each worked independently on the same Mac while HUJI access was confirmed by a publisher. This was one run per workflow, without replication across model providers. The sample was selected for publisher diversity and available PDF references. It includes open and subscription content. The 19 groups below reflect journal platforms and imprints, some under shared ownership. No population coverage estimate is implied.

The general agent could use local network requests, scripts, PDFs, repositories and a clean browser. It wrote retrieval and extraction scripts, with overlapping network requests. The other used the installed stdio MCP with a fresh data directory and a bridge limited to new captures through the enabled Chrome companion. It made sequential calls and could retry missing sections or supplements. Both were asked to limit strategies per DOI, with discretion over individual requests. Neither had the answer files, local library, prior extractions or hosted search. Browser session state differed by design. The extension had the normal Chrome session, while the general agent used an isolated browser.

The task requested up to 75 characters from the start of Figure 2’s caption, physical page two of a specified supplementary PDF, or both. Each reference came from an independently held PDF. Scoring compared the first 28 alphanumeric characters after Unicode normalization, case folding, removal of figure labels or leading page numbers, and ignoring punctuation and spacing. This accommodates a short caption and PDF layout differences. Each paper needed every requested text match. A filename or URL alone earned no credit.

| Evidence | Mac agent | Paper Access |
|---|---:|---:|
| Complete papers | 24/30 | 13/30 |
| Figure 2 captions | 23/27 | 13/27 |
| Supplement page 2 | 3/6 | 2/6 |
| All evidence requests | 26/33 | 15/33 |
| Three Chrome-supported groups | 4/6 | 4/6 |
| Other groups | 20/24 | 9/24 |

All nonempty excerpt answers matched the prefix criterion. Requiring the entire returned normalized excerpt to match the PDF start gives 23 versus 12 complete papers. One Mac result from an author manuscript phrased a panel label differently and one MCP extraction omitted a panel letter. The primary score accepts matching evidence across editions. One Mac caption came from an arXiv preprint and matched the PDF reference. Excluding this answer alone gives 23 versus 13. Other repository and author copies were allowed. These scores do not establish version-of-record access or comprehension. The three supplements recovered by the Mac agent matched the reference PDFs byte for byte, including one saved under a different local name.

### Elapsed time and tokens

| Measurement | Mac agent | Paper Access |
|---|---:|---:|
| Approximate agent wall time, including scripting | 4 min 10 s | 3 min 30 s |
| Sum of logged retrieval times | 131.7 s | 135.0 s |
| Median cumulative retrieval time per paper | 2.32 s | 2.50 s |
| Recorded operations | 93 requests or navigations | 44 MCP calls |
| Warm repeat of 15 common excerpts | 391 ms | 26 ms |

The two operation counts measure different layers. A single MCP call can make several network requests. The general agent spent 94.1 seconds in overlapping retrieval activity. The elapsed totals include different amounts of scripting, inspection and waiting. A 40-second difference between two individual runs is weak evidence of a speed advantage.

The MCP returned 12,112 o200k_base tokens. The Mac agent measured 8,227 tokens in a subset of printed input and shell output. These are different measurements and neither includes full provider usage. There is no reliable token-cost winner. Serializing just DOI, caption, supplement filename and excerpt in the same JSON schema across all rows costs 1,279 versus 1,083 tokens, affected by the number of missing answers.

The warm test used only the 13 papers both completed. Five repeats after one warm-up re-extracted their 15 answers from already downloaded HTML and PDFs in the Mac agent's script, or read the existing extracted text offline through an initialized MCP server. Times are medians. The MCP used 4,000 response tokens in the final repeat at a 320-token per-call budget. This measures the benefit of pre-extraction. Reusing saved final answers directly would be cheaper for either system.

### Where the additional 11 papers came from

- Four publisher PDFs came from Springer, APS and IOP. A CVF paper, a repository PDF and an arXiv copy account for another three.
- Three captions were present in the PMC XML outside the article body. The parser only searched for figures inside the body. A fourth paper had a valid supplementary PDF link in the XML outside the tags the manifest parser checks. These were confirmed in a separate inspection after the agents answered. They do not change the score.
- The local agent used PMC HTML for 13 complete answers. Its advantage reflects the variety of routes and extraction methods available on the Mac. Campus subscriptions alone cannot explain the difference.
- The two Chrome attempts in the MCP run encountered publisher verification challenges. Some upstream requests also timed out or failed. The test gives no off-campus result.

The most direct improvements are to extract out-of-body figures and linked supplements, add publisher and repository PDF handling with edition tracking, and keep ordinary local tools available for remaining misses. Recheck on unseen papers before treating an improved implementation as a replacement for general retrieval.

### Results by journal group

| Group | Mac agent | Paper Access |
|---|---:|---:|
| Annual Reviews | 1/1 | 0/1 |
| APS | 2/2 | 0/2 |
| ASM | 1/2 | 1/2 |
| BMC | 2/2 | 1/2 |
| eLife | 1/1 | 1/1 |
| Elsevier | 2/2 | 0/2 |
| EMBO | 1/1 | 1/1 |
| Frontiers | 1/1 | 1/1 |
| IEEE | 1/2 | 0/2 |
| IOP | 1/1 | 0/1 |
| MDPI | 1/1 | 0/1 |
| Nature family | 2/2 | 2/2 |
| Oxford University Press | 1/2 | 1/2 |
| PLOS | 1/1 | 1/1 |
| PNAS | 1/2 | 1/2 |
| Royal Society | 1/1 | 1/1 |
| Science / AAAS | 1/2 | 1/2 |
| Springer journals | 2/2 | 0/2 |
| Wiley | 1/2 | 1/2 |

## Paper Access as a fallback · 16 December 2026

The same 30 papers, 27 Figure 2 captions and six supplementary PDF page-two tasks as the earlier campus comparison were given to GPT 6.3 Astra and Claude Opus 5.5. Both used general Mac tools, froze their answers and could then use the installed Paper Access 0.3.0 MCP on missing evidence. Neither agent saw the other’s work, local references or prior extractions. The MCP ran with an isolated store per model and could request fresh captures through the same extension-enabled Chrome profile. Browser session state was shared. No model had credentials.

The network had changed since the earlier run. A fresh check outside Chrome no longer retrieved the body of either of two Nature subscription papers. These results measure additional evidence under the conditions of this run. Do not compare raw totals with the earlier campus run as an estimate of the effect of changing networks.

| Agent | Complete papers / 30 | Captions / 27 | SI page two / 6 | Added papers | Lost papers |
|---|---:|---:|---:|---:|---:|
| GPT 6.3 Astra | 22 → 22 | 21 → 21 | 3 → 3 | 0 | 0 |
| Claude Opus 5.5 | 1 → 11 | 1 → 12 | 0 → 1 | 10 | 0 |

| Complete paper overlap | GPT only | Both | Claude only | Neither |
|---|---:|---:|---:|---:|
| Mac tools | 21 | 1 | 0 | 8 |
| Mac tools plus PA | 11 | 11 | 0 | 8 |

The reference criterion remained the first 28 normalized alphanumeric characters of each requested passage. Matching across editions counts only if the requested passage agrees with the published reference. A paper is complete only if all requested passages match. Missing answers and version differences are kept in the denominator.

The design preserves answers already supplied. New evidence has to match the reference and be traceable to the additional tool. This controls replacement of existing answers. It does not establish how a model will allocate its time when all tools are available at the outset. Each run had extra time for fallback. There was no equally long control retry with ordinary Mac tools alone.

| Extra tool use | Papers queried | MCP calls | Sum of client call seconds | Response tokens |
|---|---:|---:|---:|---:|
| GPT 6.3 Astra | 7 | 8 | 42.8 | 819 |
| Claude Opus 5.5 | 29 | 33 | 466.4 | 6,119 |

MCP tokens use o200k_base on the returned payloads. They exclude prompts, agent reasoning and tool overhead. Total billed tokens were unavailable. One run per model on selected papers cannot establish a population success rate.

### What changed

- GPT used several sources directly. Its 24 correct passages out of 33 stayed at 24. It tried PA on seven papers. An eighth miss was a real preprint caption whose figure was renumbered in the journal. The agent believed the task was complete and never requested a check.
- Claude went from one to 13 correct passages. Ten new captions came from NLM PubMed Central, completing nine papers. One further paper required both a caption from a fresh Nature capture marked HUJI and page two from the associated supplement. One BMC paper gained its caption but still lacked the supplement. Every new passage was checked against the MCP response. The saved rows contained 12 final captions, one fewer than the agent reported.
- Every passage Claude recovered was already present in the GPT baseline. Together the agents covered 22 complete papers before and after. Neither agent overwrote any supplied answer. The shared gaps included two Springer papers, one each from Science, PNAS, ASM, Wiley, Oxford and IEEE. Science and PNAS returned browser challenges.
- Claude tried only Europe PMC before adding PA. Its 28 requests reached 25 distinct papers, with 15 request errors reported as timeouts and four HTTP 503 responses. Eight of the ten added papers had been attempted and two had never been reached. That makes this good evidence that a second route can help during a service failure. It is a weak estimate of the benefit over a reliable multi-source baseline.

| Agent wall time | Mac stage | PA stage | End to end including transition |
|---|---:|---:|---:|
| GPT | ~212 s | 61 s | ~277 s |
| Claude | 226 s | 184 s | 429 s |

Agent timing includes scripting and inspection. GPT's start time was estimated. The approximate allowances were four minutes plus three minutes. Claude ran up to three overlapping MCP calls and opened a separate session for a follow-up. Its summed client duration includes overlapping waits. The server reported 159.4 s of work across those calls, compared with 42.5 s for GPT. Both agents queued two different tasks for one Science paper before reviewing the first challenge. GPT also queued two PMC downloads before inspecting the responses. Neither retried those challenges after review.

For the next paired test, give both models a shared reliable Mac retrieval option, keep the rest of their tools available, and compare equal elapsed budgets with and without PA. Track when a request adds a new passage, avoids work through reuse, or consumes time without a gain. Keep the preserved-answer analysis as a separate check.

## Expanded publisher access · 16 December 2026

GPT 6.3 and Claude Opus 5.5 independently used general Mac retrieval tools on the original 30 papers plus six held-out Figure 2 tasks. The eight shared misses from the previous paired trial are a subset of the 30. The six additional DOIs were absent from the previous 30, 12 and six-paper screens. These are selected, checkable papers. They do not represent journal-wide access rates.

Both agents froze their Mac answers, then used the 0.4.0 MCP to fill gaps or verify editions. We verified both baseline checksums. Each agent had about four minutes per stage. The MCP had separate empty stores and no access to the library or prior extractions. The agents shared a Chrome profile, session and publisher queue. The companion confirmed nine granted sites and an independent Nature request identified HUJI access. The preceding paired run did not have the same direct access. No hosted discovery tools were used in either stage.

| Papers with every requested passage | GPT Mac → with PA | Claude Mac → with PA | Either model Mac → with PA |
|---|---:|---:|---:|
| Eight previous misses | 0 → 1 | 0 → 2 | 0 → 2 |
| Original 30 | 22 → 23 | 19 → 22 | 22 → 24 |
| Six held out | 4 → 5 | 3 → 4 | 4 → 5 |
| All 36 | 26 → 28 | 22 → 26 | 26 → 29 |

| Evidence | GPT Mac → with PA | Claude Mac → with PA |
|---|---:|---:|
| Figure 2 / 33 | 25 → 27 | 22 → 25 |
| Supplement physical page two / 6 | 3 → 3 | 2 → 3 |
| All excerpts / 39 | 28 → 30 | 24 → 28 |

The primary check uses the first 28 normalized alphanumeric characters of the requested published passage, as before. Each incremental match was confirmed in the actual recorded tool response. A correct excerpt from another edition counts when it matches. A matching prefix establishes neither full access nor scientific understanding. No correct answer was lost. The overlap after PA was 25 complete papers for both, three only for GPT, one only for Claude and seven for neither.

Both agents added a previously missed Springer paper and a held-out Springer paper through the new Chrome PDF reader. Claude also corrected a preprint numbering mismatch from a third Springer PDF and recovered a BMC supplementary page through the NLM PMC manifest. The BMC paper was already complete for GPT. Claude supplied only a keyword for the comparison, so the structured comparison returned unverified. The published caption itself settled it. GPT retained the wrong draft caption when its published request handed off. The corrected answer counts for Claude alone.

Of the eight earlier misses, Science, Wiley and ASM reported pending human verification. PNAS returned a challenge. IEEE timed out. Oxford's two-part DOI suffix was outside the initial parser. A held-out Elsevier paper also handed off. No assisted retry has been included. A pending state may refer to an existing shared verification queue. Neither challenges nor missing article text establish subscription status.

| Cost | GPT | Claude |
|---|---:|---:|
| Baseline wall seconds | 212.3 | 92 |
| Additional wall seconds | 135.0 | 235 |
| Total seconds | 347.3 | 327 |
| Baseline requests reported | 60 | 34 |
| Valid MCP calls | 13 | 15 |
| Valid response tokens | 2,292 | 3,166 |
| All response tokens | 2,292 | 3,387 |

Tokens count the serialized MCP response payloads with o200k_base. Full billed tokens were unavailable. Claude initially submitted 17 invalid token budgets. Local validation rejected these before network use. Its time and total response count include those errors. GPT's script received three HTTP 203 responses before recognizing the challenge and stopping. Agents chose their own routes and stopped at challenges, sometimes leaving later tasks unattempted. These are end-to-end outcomes for one trial, with more time available for PA. They do not isolate the effect versus an equal-duration Mac retry. The union is descriptive and requires both agents' evidence.

### Subsequent checks kept out of the scores

Version 0.4.1 accepts the Oxford journal/identifier DOI format, handles tagged landing URLs on selected publishers, permits the bounded Springer identity redirect and keeps publisher verification separate from the university sign-in cooldown. It also offers optional extended source discovery. A fresh direct campus read of the renumbered paper returned the published PDF. Replaying both frozen preprint excerpts against it matched published Figure 3. These were targeted checks, not another model run. An isolated Chromium test exercised all six new destinations with synthetic content, explicit verification, sign-in and queue recovery. A passing fixture does not guarantee that a live publisher renders a supported layout.
