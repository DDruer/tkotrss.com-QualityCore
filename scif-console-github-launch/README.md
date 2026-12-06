# SCIF Console — Launch Package

Ready-to-run release bundle containing:
1. **Public Shared HTML Site (`web/`)**: `index.html`, `scif_console.html`, `styles.css`, and `app.js` with the print-only PFMEA header (Company, Operator, Printed timestamp).
2. **Desktop App (`desktop/`)**: Electron wrapper (`main.js`, `package.json`, `app/`) ready to run locally or build installers.
3. **GitHub Actions (`.github/workflows/deploy.yml`)**: Automatically deploys `web/` to **GitHub Pages** and packages the **Desktop** build on push to `main`.

## Quick Start

### 1. Run on GitHub
1. Push this repository to GitHub (`main` branch).
2. In your repository on GitHub, go to **Settings → Pages** and set **Source** to **GitHub Actions**.
3. Every push to `main` runs `.github/workflows/deploy.yml` to publish the shared HTML site and create a desktop build artifact.

### 2. Run Locally (Web)
Open `web/index.html` or `web/scif_console.html` directly in any browser, or serve `web/` with any static server.

### 3. Run Locally (Desktop)
```bash
cd desktop
npm install
npm start
```
To build desktop binaries:
```bash
npm run dist
```