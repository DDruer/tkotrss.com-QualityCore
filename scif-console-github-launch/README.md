# SCIF Console

The workflow at `.github/workflows/deploy-scif-console.yml` builds the desktop app on pushes to `main`. It deploys the public web app to [GitHub Pages](https://ddruer.github.io/tkotrss.com-QualityCore/) only after Pages is enabled and the repository variable `PAGES_ENABLED` is set to `true`.

To enable deployment, open the repository's **Settings → Pages**, set the source to **GitHub Actions**, then add `PAGES_ENABLED` with the value `true` under **Settings → Secrets and variables → Actions → Variables**. Until then, the web deployment job is skipped; the desktop build continues to run.

## Run locally (web)

From the repository root, open `scif-console-github-launch/web/index.html` in a browser, or serve `scif-console-github-launch/web/` with a static server.

## Run locally (desktop)

From the repository root:

```bash
cd scif-console-github-launch/desktop
npm install
npm start
```

To build desktop binaries:

```bash
npm run dist
```

Run the app tests with:

```bash
npm test
```