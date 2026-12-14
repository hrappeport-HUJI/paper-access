# Decisions · 14 December 2026

- Keep search in the user's existing tools. Add only targeted evidence retrieval and inexpensive availability checks. Use a shared Python implementation for CLI and stdio MCP.
- Keep the primary library and all extracted text out of Git. Use an optional local index instead of a synchronous Zotero call. No extra inference or vector database.
- A direct campus request can supply content that hosted search misses. The reverse was also observed. Preserve both paths. Suppress automatic publisher traffic during batch reviews.
- Use explicit source and identity labels. Separate article and supplement results. Fetch supplementary PDFs only on request. The local design archive under council/2026-12-14 is excluded from version control because it contains personal context.
- FetchPDF and InstSci are candidates for additional publisher coverage. Their institutional flows need evaluation before adoption. Do not import cookies into the model. The current release uses existing API clients and Poppler directly.
- Test off-campus login and document transfer before adding any custom browser component. Defer routing changes, remote services and additional institution profiles.

## Browser pilot

The normal campus browser accessed both PNAS and Science. Use that browser on demand before investing in custom extensions or more HTTP downloaders. Store the rendered article separately to preserve the local PDF and its pagination. Require explicit requests for supplement downloads. Keep discovery native and use the same cached evidence across agents.

Both native retrieval and a signed-in browser are meaningful controls. Compare fresh acquisition and repeat reading separately. Keep exact output compliance distinct from finding the right evidence.
