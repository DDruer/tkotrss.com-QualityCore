# tkotrss.com-QualityCore
TKOT RSS Quality Core APQP PPAP and QMS Software

- `qualitycore-web/` - the QualityCore web portal (published at the root of the GitHub Pages site). See its README.
- `scif-console-github-launch/` - SCIF console (published under `/scif-console/`).

Pages: Settings > Pages > Source: GitHub Actions. The workflow in `.github/workflows` builds and publishes on every push to `main`.

## Shared cloud copy (Vercel)
- **Address for everybody: https://qualitycore-delta.vercel.app/** (the GitHub Pages address forwards there).
- Desktop icon for Windows: https://qualitycore-delta.vercel.app/QualityCore-Desktop-Icon.zip (also linked on the sign-in page).
- `api/` - the QualityCore server as a Vercel Function (`api/index.py`, `api/qc_cloud.py`). It runs the engine
  embedded in `qualitycore-web/index.html`, so changes to that page reach the cloud copy on the next deploy.
- `cloud/build.mjs` - builds the shared website (the same screens without the in-browser engine) into `cloud-dist/`.
- One shared database for everybody: Turso (connected to the Vercel project; `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`).
  Attachments and backups are stored in that database too.
- Every push to `main` redeploys it.

## Claude connector
QualityCore can be added to a Claude account as a custom connector, so Claude can read and work in it without API keys.
- **Connector address: https://qualitycore-delta.vercel.app/mcp**
- In Claude: Settings > Connectors > Add custom connector, paste the address, then Connect. QualityCore's own sign-in
  page opens; sign in with your normal QualityCore user name (or email) and password. Claude never sees the password.
- Claude acts as that user, with that user's role: it can read what the role can see and create or edit what the role
  can edit. It cannot delete records, approve anything, or change users and settings. Every change is in the audit
  trail under the user's name, with "Claude connector" as the source.
- Deactivating the user or changing their password disconnects Claude. Disconnect any time in Claude's settings.
- Code: `api/qc_mcp.py` (MCP endpoint + OAuth sign-in), routed through `api/index.py` by `vercel.json`.
  Test: `python3 cloud/test_mcp.py` (uses a throw-away local database).
- Optional environment variables: `QC_PUBLIC_URL` (fixed public address, if the site is reached through another
  domain), `QC_MCP_REFRESH_DAYS` (how long a connection lasts without use, default 30),
  `QC_MCP_REDIRECT_HOSTS` (extra https hosts allowed to receive sign-ins; Claude's are built in).

## Claude features without an API key
On the shared copy, QualityCore's Claude features run in each person's own Claude account (their Claude plan), with no
API key. This is the default AI service; an API key is only needed if someone picks another AI service in the
AI assistant's settings (⚙).
- How it works: the page saves the work as a **Claude job** and opens Claude (claude.ai) in a new tab with a short
  message naming the job (also copied to the clipboard). The person presses Send. Claude, signed in through the
  connector, reads the job (`get_claude_job`), does the work with the connector tools, and hands the answer back
  (`finish_claude_job`). The page checks the job every few seconds and shows the answer.
- Covered: ✨ AI assistant panel, ✨ Ask Claude in every prompt dialog (PFMEA, control plan, process flow, 8D,
  studies' Explain with AI, ...), Shop CAD's AI tab (Claude edits the open drawing with `get_drawing` / `edit_drawing`;
  the change shows within seconds and Undo takes it back) and Shop CAD's Read print with Claude (the print goes to the
  job as up to 12 picture sections, `get_claude_job_image`; the callouts come back to the review list).
- A job is visible only to the person who made it. Jobs and their pictures are removed after 7 days; pictures as soon
  as the job is done.
- Needs the connector added once in the person's Claude account (see above).
- Code: `api/qc_handoff.py` (jobs, `/api/claude/jobs`), tools in `api/qc_mcp.py`, page side `QC.claudeJob` in
  `qualitycore-web/index.html` and the `handoff` service in `qualitycore-web/shopcad/index.html`.
  Test: `python3 cloud/test_handoff.py`.

## One-time clean-up of duplicate parts (Dec 2026)
`api/qc_cleanup.py` removes the 17 empty duplicate part records left by the double import on 5 Dec 2026. It runs
once, on the first request the production site answers after deploy, never at start-up (the backup can take longer
than a server may spend starting) and never on a preview (previews share the live database). It checks each record is
still empty and unchanged, takes a backup (Admin > Backups, "before-duplicate-cleanup") and confirms the backup was
saved before it removes anything, and writes every removed record in full to the audit trail. The result goes to the
runtime log ("duplicate part clean-up: ...") and to setting `cleanup_duplicate_parts_2026_12_v3`. A "running" mark
older than 15 minutes, left by a server that was stopped, is taken over. Test: `python3 cloud/test_cleanup.py`.
