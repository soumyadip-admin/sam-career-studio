# Fixing the failing `discover_jobs` run (job-automation)

Written after reading run `51868730868` (and the nine failed runs before it) plus the full source of
`soumyadip-admin/job-automation`.

The fix is in `handoff/job-automation-fix.patch`. It applies cleanly to `main` at `86d4df0` and takes the
suite from 13 to 27 passing tests. This sandbox has **read-only** access to `job-automation`, so the patch
could not be pushed there — apply it with either route below.

---

## What was actually wrong

| # | Evidence in your log | Cause | Fixed by |
|---|---|---|---|
| 1 | `ERROR - Naukri email discovery failed: RuntimeError: Gmail connection failed: error: b'[AUTHENTICATIONFAILED] Invalid credentials (Failure)'` then `Process completed with exit code 1` | `run_email_search` counted a credential problem as a discovery failure, so `run()` returned 1 and the hourly job went red — even though discovery itself had worked | The parser raises `EmailAuthError`, `main` prints a `::warning::` annotation with the fix, keeps the other sources, still sends the Telegram summary, and exits 0 |
| 2 | 87 lines of `Skipped …: Title is outside the target analyst/BI/MIS/reporting roles` — including **Analyst - Business Intelligence**, **Management Information System Executive**, **Analyst, Client Reporting**, **IND_Analyst Cost Insights & Reporting** | The title gate only matched literal phrases in `target_roles`, so word order and spelled-out abbreviations hid real target roles | Titles are normalised (punctuation dropped, `Management Information System(s)` → MIS, `Business Intelligence`/`Power BI` → BI) and read as *head noun + topic*, with an off-role blocklist checked first. Measured on your own skipped titles: **9 valid roles recovered**, 12 still correctly skipped |
| 3 | `LinkedIn/WFM Analyst/Kolkata: rate limited` ×5 | A single 429 abandoned the query | Exponential backoff with jitter, `Retry-After` respected, 2 retries, then the query waits for the next hour |
| 4 | Not visible in the log, found in the code | `mail.fetch(..., "(RFC822)")` **marks mail as read** | `BODY.PEEK[]` — the mailbox is never modified |
| 5 | Node 20 deprecation annotation | `checkout@v4`, `setup-python@v5` | Bumped to `checkout@v5`, `setup-python@v6` |
| 6 | No single place to see counts/warnings | — | Every run writes a markdown report to the Actions **step summary**: counts, new candidates, warnings, failures |

---

## Route A — one clicked workflow (no local git needed)

1. Open <https://github.com/soumyadip-admin/job-automation>.
2. **Add file → Create new file**, name it exactly
   `.github/workflows/apply-discovery-fix.yml`.
3. Paste the contents of `handoff/apply-job-automation-fix.yml` from this repository
   (<https://raw.githubusercontent.com/soumyadip-admin/sam-career-studio/main/handoff/apply-job-automation-fix.yml>).
4. **Commit changes** (directly to `main`).
5. Go to **Actions → Apply discovery fix → Run workflow → Run workflow**.
   It downloads the patch, verifies it, applies it, runs the suite and pushes to `main`.
6. When it finishes green, delete `.github/workflows/apply-discovery-fix.yml` (it has done its job).

## Route B — your own laptop (if you have `git`)

```bash
git clone https://github.com/soumyadip-admin/job-automation.git
cd job-automation
curl -fsSL -o fix.patch https://raw.githubusercontent.com/soumyadip-admin/sam-career-studio/main/handoff/job-automation-fix.patch
git apply --check fix.patch && git apply fix.patch
python -m unittest discover -s tests -v     # expect: Ran 27 tests … OK
git commit -am "Fix the red hourly run: Gmail auth is a warning, real target titles stop being skipped"
git push origin main
```

---

## The one thing code cannot fix: the Gmail App Password

`[AUTHENTICATIONFAILED]` means Google rejected the password in the `GMAIL_APP_PASSWORD` secret. Google
invalidates **every** App Password when the account password changes or 2-Step Verification is toggled, and
the secret must be the 16-character App Password — not the account password, and without the spaces Google
shows in groups of four.

1. Open <https://myaccount.google.com/apppasswords> (2-Step Verification must be on).
2. Create a new App Password, e.g. named `career-discovery`.
3. Copy the 16 characters and remove any spaces.
4. GitHub → `job-automation` → **Settings → Secrets and variables → Actions → GMAIL_APP_PASSWORD → Update**.
5. Also confirm `GMAIL_ADDRESS` is the same Google account.
6. Re-run the workflow. `scripts/gmail_diagnostic.py` now checks this before discovery and prints the exact
   verdict (it also catches the two most common mistakes: spaces in the password, or a 19-character value
   that is the account password).

Until that secret is replaced, the run stays **green** and reports `Naukri email discovery skipped` — the
other three sources keep working.

---

## After the fix, a healthy run looks like

```
✅ Connected to Google Sheet: Job Application Tracker
✅ Telegram bot identity verified: @SoumyadipSAMCareerBot
✅ Read-only login OK for sou***@gmail.com
✅ Inbox opened read-only; 4 Naukri alert email(s) in the last 24 h
✅ Telegram channels reached: 6; recent posts scanned: 48; candidates: 0
✅ Collected 25 canonical public jobs for Data Analyst
...
Scanned            125
Saved              7
Skipped            62        ← was 87: the nine valid roles are now found
Duplicates         31
Errors             0
ℹ️ No external applications were submitted.
```

…and the Actions run is green, with the same numbers in its step summary.
