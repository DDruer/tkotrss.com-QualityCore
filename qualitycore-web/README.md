# QualityCore

**QualityCore now runs as one shared copy for the whole team at https://qualitycore-delta.vercel.app/ .**
The GitHub Pages address forwards there. See "Shared cloud copy" in the main README.

QualityCore (APQP, PPAP, quality, statistics and EHS), developed by TKOT RSS.

This folder is the whole website. It is one page, `index.html`. It runs the QualityCore engine
(Python via Pyodide) inside the visitor's browser, so GitHub Pages only has to serve static files.

## Publish on GitHub Pages
1. Create a repository and upload the contents of this folder (`index.html`, `.nojekyll`, `README.md`).
2. In the repository: Settings > Pages > Build and deployment > Source: "Deploy from a branch",
   branch `main`, folder `/ (root)`. Save.
3. After a minute the site is at `https://<your-account>.github.io/<repository>/`.

## First sign-in
- The first time the site opens in a browser, sign in with the administrator user name **DDruer** and the
  first-time password you were given. You must choose a new password straight away.
- The page holds only a one-way (PBKDF2) hash of the first-time password, never the password itself.
- Then use "Manage sign-ins" to add other people.

## Logos
- The TKOT logo is on the sign-in pages and at the top left of every screen.
- Each company can load its own logo in Administration > Settings > Company logo. It shows in the centre of
  the home screen and in the header of every printed document, scaled to fit.

## AI assistant
- "AI assistant" (top right) connects to Claude, Gemini, Grok, ChatGPT, Muse Spark (through OpenRouter),
  Mistral, DeepSeek, Ollama on your own PC, or any OpenAI-compatible service.
- It can look up and fill in records for you (parts, PFMEA, control plan, NCRs, documents and so on).
  Every change it makes is recorded in the audit trail under your name. It never deletes anything.
- Each person pastes their own API key. The key stays in that browser only: it is never in this website,
  in a company data file or in a backup.

## How data works
- Nothing is stored on GitHub. Each browser keeps its own QualityCore data (sign-ins, companies,
  records, attachments) in its own storage on that computer.
- To load a company, sign in as administrator and use "Add a company from a data file" with that
  company's data file (.zip). To move data to another computer, export the data file and add it there.
- Two people on two computers do not see each other's changes. Exchange data files to share.
- The first visit downloads about 15 MB of engine files from cdn.jsdelivr.net; later visits use the cache.
