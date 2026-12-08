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
