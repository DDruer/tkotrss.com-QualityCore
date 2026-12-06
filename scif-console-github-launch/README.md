# SCIF Console

The public web app is deployed to [GitHub Pages](https://ddruer.github.io/tkotrss.com-QualityCore/). The workflow at `.github/workflows/deploy-scif-console.yml` publishes `web/` on pushes to `main` and builds the desktop app.

## Run locally (web)

Open `web/index.html` in a browser, or serve the `web/` directory with a static server.

## Run locally (desktop)

From this directory:

```bash
cd desktop
npm install
npm start
```

To build desktop binaries:

```bash
npm run dist
```