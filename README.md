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

## Account emails (no mail password or API key)
When an administrator adds a user, resets a user's password, or changes a user's role or re-activates them
(Admin > Users), QualityCore queues the email that person should get (table `mail_outbox`). Nothing in QualityCore holds
a mail password: Claude, signed in through the connector as an administrator, sends the waiting emails from
ddruer@tkotrss.com with the Outlook connection already signed in to Claude (`list_waiting_emails`, then
`mark_email_sent`). An hourly scheduled task in Claude does this, so an email goes out within the hour.
- New-user and reset emails hold a one-time "set your password" link (`/api/mail/set-password`), never a password.
  A link works once, for 72 hours; a newer email for the same person replaces it; it stops working if the account is
  deactivated. Once an email is sent its link is removed from the outbox.
- Deactivating someone, or saving them without a role or access change, sends nothing. A user without an email address
  gets nothing.
- Code: `api/qc_mail.py`, hooked in `api/index.py`; tools in `api/qc_mcp.py`. Test: `python3 cloud/test_mail.py`.

## One-time clean-up of duplicate parts (Dec 2026)
`api/qc_cleanup.py` removes the 17 empty duplicate part records left by the double import on 5 Dec 2026. It runs
once, on the first request the production site answers after deploy, never at start-up (the backup can take longer
than a server may spend starting) and never on a preview (previews share the live database). It checks each record is
still empty and unchanged, takes a backup (Admin > Backups, "before-duplicate-cleanup") and confirms the backup was
saved before it removes anything, and writes every removed record in full to the audit trail. The result goes to the
runtime log ("duplicate part clean-up: ...") and to setting `cleanup_duplicate_parts_2026_12_v3`. A "running" mark
older than 15 minutes, left by a server that was stopped, is taken over. Test: `python3 cloud/test_cleanup.py`.

## Several companies (cloud copy)
- The company name at the top left opens the list of companies the signed-in person may open; picking one switches to it.
  Administrators also get **Add company**, **All companies** (who may open each company, rename), **Users & sign-ins** and **Company settings**.
- Each company has its own parts, registers, settings, attachment list, Shop CAD drawings and audit trail, in the same Turso database:
  the first company keeps the plain table names, each added company gets a table prefix (`api/qc_company.py`).
- Sign-ins and roles are shared. Administrators can open every company; other people only the companies they are given.
  Someone added under Users is given the company the administrator is working in.
- The Claude connector works in the company the person last opened.

## Part Insp. Standard and Work Instructions sheets
In a part's workbook, the **Part Insp. Standard** and **Work Instructions** tabs show one sheet per drawing, laid out like
the master Part Inspection Standard (`qualitycore-web/shopcad/PIS_template.docx`, a blank template: headings, tables and
wording only): work center, job header, the ballooned 2D drawing, the dimensional inspection log / instruction steps, the
quality check section and the final lot disposition. Everything is edited in place and saved when you leave a box.
The part page's **📄 Inspection sheet (PIS)** button opens it.
- **The PIS is completed from the balloon print**: the first time a ballooned drawing is picked, every balloon becomes a
  line, with the balloon's USL / LSL when it has them (Shop CAD Stamping blank balloons do).
- **⬇ Word PIS (.docx)** fills the master template from the sheet (header, ballooned drawing in the drawing box, every
  line, quality check requirements, sign-off). Shop CAD's own Export PIS uses the same template and filler.
- **📄 PIS layout…**: the master is the only working PIS. When a customer wants its own data block, download the master,
  change only section 1 in Word (a label such as "Job Number:" in one cell, its value in the next), and upload it for
  that customer. That customer's sheets then fill into it (kept in Shop CAD collection `pistpl`, one per customer).
  Boxes are found by their labels, so a re-arranged data block still fills.
- **Part / sub-part drawing** lists the Shop CAD master and operation prints of the part, of its sub-parts (Shop CAD part
  numbers starting with the part number, e.g. 12345-01) and matching library drawings. "Whole part" holds lines not on a
  drawing yet (for example lines from Sync from control plan).
- **Balloon elements** lists the balloons on the chosen drawing (or the part's characteristics); ＋ Add to sheet adds one
  or all, with limits, spec and gauge from the Characteristics tab. A control-plan line for the same balloon moves onto
  the drawing instead of being copied.
- Lines stay in `inspection_standard` / `work_instructions` (new fields: drawing, USL, LSL, Op/Dept, actual, pass/fail,
  verified by; spec for work instructions). Each sheet's header and sign-off is a record in the new part register
  `inspection_sheets`, which existing roles get with the same permission they have for Part Inspection Standard.
- The drawing picture is drawn by Shop CAD (`window.SHOPCAD_RENDER` in `qualitycore-web/shopcad/index.html`), loaded
  hidden in the page. ☰ Table view still lists every line of every drawing.

## Part drawings (Drawings tab)

Each part has a **Drawings** tab listing every drawing connected to it:

- **Your own drawing files, one per process.** These are kept in the `part_drawings` register (one line per drawing, with the file attached). The process can be a customer print, ballooned print for PPAP, characteristics, inspection, PIS, work instructions, operation print, check fixture or other.
- **The Shop CAD drawings of the part.** These are the ballooned master and the operation prints.

Viewing and downloading:

- PDF drawings and pictures show inside QualityCore.
- Shop CAD drawings and DXF files are drawn to a picture and shown and downloaded as a one-page PDF.
- Every drawing can be downloaded or opened in a new tab.

Opening a drawing in Shop CAD (**📐**):

- An uploaded customer print becomes the part's master drawing when the part has none.
- Any other uploaded drawing becomes one of the part's **Own drawings** in Shop CAD, which you can balloon or mark up. The file is the drawing's underlay (PDF or picture) or its geometry (DXF).

Other places drawings appear:

- **Drawing bar.** The Characteristics, PPAP, Dimensional, Part Insp. Standard and Work Instructions tabs each have one at the top. It is for viewing, downloading or uploading the drawing for that job.
- **Import own drawing… in Shop CAD.** This button is on the part, the PPAP part layout, the ballooned master and each operation folder. Files imported here also go on the Drawings tab.
- **Inspection and work-instruction sheets.** Own drawings can be picked on the Part Insp. Standard and Work Instructions sheets.

## Company website (tkotrss.com)
- `site/` - the TKOT & RSS International website: home page built from the flyers with a section per department,
  `recruitment.html`, `software.html` (QualityCore, under the Software menu) and `inbox.html` (website messages,
  QualityCore administrators only). `_header.html`, `_contact.html` and `_footer.html` are put into every page by
  `cloud/build.mjs`, which publishes the site at `/site/`.
- TKOT Training accounts (`api/qc_training.py`, `site/training-account.html`): clients and staff sign up and log in to see
  their training orders, here and on the portal's Quality Training page. Own tables (`train_*`) and cookie; they are not
  QualityCore users. The owner confirms staff in the admin panel. Test: `python3 cloud/test_training.py`.
- On the tkotrss.com and www.tkotrss.com addresses, `/` goes to `/site/` (redirect in `vercel.json`), so the same
  Vercel project serves the website and QualityCore. Add the domain to the Vercel project and point its DNS there.
- Contact form: `POST /api/contact` (`api/qc_contact.py`) keeps each message in table `web_contacts` and puts one short
  notice for ddruer@tkotrss.com in the account-email outbox (no visitor text in it). Spam guards: hidden field,
  5 messages an hour per address, 40 in ten minutes overall, other sites' forms refused.
  Test: `python3 cloud/test_contact.py`.
