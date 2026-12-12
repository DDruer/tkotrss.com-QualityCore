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

## One-time clean-up of duplicate parts (Dec 2026)
`api/qc_cleanup.py` removes the 17 empty duplicate part records left by the double import on 5 Dec 2026, the first
time the production server starts after deploy (never on a preview, which shares the live database). It checks each record is still empty and unchanged first, takes a backup
(Admin > Backups, "before-duplicate-cleanup"), and writes every removed record in full to the audit trail.
Result: setting `cleanup_duplicate_parts_2026_12_v2`. Test: `python3 cloud/test_cleanup.py`.
