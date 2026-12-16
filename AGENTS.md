# Paper Access benchmarks

- Include **both GPT and Claude** in every benchmark. Record the model versions, network conditions and tools available to each. If a provider is unavailable, mark the comparison incomplete.
- Measure the value of **adding** Paper Access to the agent's normal tools. Give each model the same tasks, reference standard and retrieval budget. Freeze each model’s original answers, keep successes and attempt the missing evidence with Paper Access. Label any results from another fallback separately. A Paper Access-only test is a diagnostic.
- Score by evidence item and by complete paper. Report the overlap, additions, any lost or changed answers, remaining misses, elapsed time, supplement coverage and available token counts. Separate cold retrieval from cache reuse, tool output from provider usage, and identical inputs from changes in network or edition.
- Keep papers, reading lists and answer keys local. Publish aggregate results only.
