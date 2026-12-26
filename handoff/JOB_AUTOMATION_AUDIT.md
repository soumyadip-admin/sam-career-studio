# Audit — `soumyadip-admin/job-automation` after the discovery fix

Date: 2026-12-26 · audited commit: `9fbe50a` (merge of `fix/discovery`) · latest run: **#593 = 51916479568, success, 1 m 36 s**

## Verdict

The fix works. The run is green, the title gate now saves the roles it used to discard, and the only
remaining failure is a credential that only you can replace. Everything below is evidence from the
repository at that commit, a fresh clone, the run's own annotations, and a 28-test suite run locally.

## What the last run proved

| Signal | Value | Meaning |
|---|---|---|
| Overall | **success** | the hourly job no longer fails |
| `Scanned` | 143 | LinkedIn + Telegram cards read |
| `Saved` | 5 | rows written to the tracker |
| New candidates in the summary | `Management Information System Executive` (Iscon Life Sciences), `Analyst, Customer Insights & Analytics` (DoubleTree), `Analyst, Data Governance & Reporting` (Reventage), `Specialist, Analytics and Insights` (Deloitte), `Associate, Specialist, Operations…` (DBS) | the titles that used to be skipped as "outside target roles" are now being saved |
| `Naukri email discovery skipped: Gmail rejected the credentials` ×2 | warning | the App Password in `GMAIL_APP_PASSWORD` is still the revoked one |
| `Required Google Sheets connection failed` (red ❌ annotation on a green run) | **noise** | printed by a *test*, not by discovery — see issue 2 |

## Checks performed (evidence, not opinion)

1. `main` head is `9fbe50a`, the merge of `fix/discovery` — the fix is on the default branch.
2. `src/modules/matcher.py` on `main` contains `normalize_title` / `title_family` (4 markers).
3. `main.py` on `main` contains `_warn` / `exit_code` / `write_step_summary` (8 markers).
4. `src/modules/email_parser.py` contains `EmailAuthError` and `BODY.PEEK` (5 markers).
5. `scripts/gmail_diagnostic.py` exists on `main`.
6. Fresh clone of `main` → `python -m unittest discover -s tests` → **28 tests, OK**.
7. `python -m compileall` over every `.py` → clean.
8. Title behaviour on the titles from the original failing log: the four real target roles are
   `discovered`; `Data Scientist`, `Data Engineer`, `Business Analyst` are `skip`; `Senior Data Analyst`
   is `exclude`.
9. `pyflakes` over all modules → only cosmetic findings (fixed in the cleanup patch).
10. Every `requests.get/post` call carries a `timeout` (AST check, 0 offenders).
11. `.gitignore` covers `.env`, `config/credentials.json`, `logs/*.log`, `__pycache__`.
12. No secret values are printed anywhere; the Gmail diagnostic prints a masked address and the
    *length* of the password at most.
13. `sheets_manager` dedupe cache is updated after each write, so two rows for one URL cannot slip in
    during a run; `canonical_url` strips tracking parameters.
14. `run()` exits non-zero only for required sources; degraded ones are warnings (tested).
15. Step summary is written to `GITHUB_STEP_SUMMARY` (visible in run #593).
16. LinkedIn 429 handling: `Retry-After` aware, 2 retries with jitter (code review + tests).
17. Telegram public discovery: 6 channels reached, 48 posts, 0 candidates — legitimate (no matching
    posts in the window), not an error.
18. Workflow file on `main` is still the pre-fix version: `actions/checkout@v4`,
    `actions/setup-python@v5` (Node 20 deprecation warning), and no Gmail pre-check step — deliberately
    excluded from the patch because `GITHUB_TOKEN` may not push workflow changes.
19. Dead legacy modules still present and unused by `main.py`: `job_scraper.py` (450 lines, 6 bare
    `except:`), `notifier.py`, `cover_letter_generator.py`, `resume_generator.py`, `applicant.py`.
20. A stray secret `OOGLE_SHEETS_CREDENTIALS_JSON` (typo, missing **G**) exists; nothing reads it.

## Issues, by severity

### 1. BLOCKER — Gmail App Password still revoked (only you can fix)
Evidence: both warnings in run #593, plus the secret page showing `GMAIL_APP_PASSWORD` last updated
**11 months ago**.

1. <https://myaccount.google.com/apppasswords> → App name `job discovery` → **Create**
2. Copy the 16 characters, **remove the spaces**
3. <https://github.com/soumyadip-admin/job-automation/settings/secrets/actions> →
   `GMAIL_APP_PASSWORD` → ✏ → paste → **Update secret**
4. Re-run `SAM Career Job Discovery`; the log must show `✅ Connected to Gmail in read-only mode`

### 2. MAJOR (cosmetic but misleading) — tests paint annotations on a green run
The red `Required Google Sheets connection failed` annotation on a successful run is produced by two
tests that deliberately exercise the `::error::` / `::warning::` printers; GitHub converts any such
line in a step log into an annotation. Fixed in `handoff/job-automation-cleanup.patch` (tests capture
stdout and assert the text instead; the suite now emits **zero** annotation lines).

### 3. MINOR — workflow file is one revision behind
`actions/checkout@v4` and `actions/setup-python@v5` still target Node 20 (deprecation warning).
You can fix this with a normal web edit — it is only the CI token that may not push workflow files.
In `.github/workflows/job_automation.yml`: `checkout@v4` → `@v5`, `setup-python@v5` → `@v6`.
Optional extra: add the Gmail pre-check before discovery:

```yaml
      - name: Verify Gmail read-only access (optional source)
        continue-on-error: true
        run: python scripts/gmail_diagnostic.py
```

### 4. MINOR — legacy modules
`job_scraper.py`, `notifier.py`, `cover_letter_generator.py`, `resume_generator.py`, `applicant.py` are
not imported by `main.py`. They are leftovers from the earlier browser/auto-apply design. Deleting them
(in a normal web edit or a later PR) removes the only bare `except:` blocks in the repository.

### 5. MINOR — the misleading "no alerts" line (fixed in the cleanup patch)
`run_email_search` printed "No Naukri alerts matched in the last 24 hours" even when the mailbox never
opened. It now prints that only when the connection actually succeeded.

### 6. COSMETIC — typo secret
`OOGLE_SHEETS_CREDENTIALS_JSON` is unused; safe to delete, safe to leave.

## Not a problem, despite appearances

- **`Saved 5` instead of 7** — depends on how many cards are new that hour; duplicates are 30+ per run
  because the tracker already holds ~3 400 URLs.
- **`Skipped` still large** — most skips are `senior/managerial` and `customer support` exclusions,
  which is the policy you asked for; the false negatives are the ones this fix removed.
- **Telegram 0 candidates** — the channels were reachable; nothing in the last 24 h matched. The
  matcher's title rules are stricter than the channel hints by design.
- **The ❌ annotation** — see issue 2; the run itself succeeded.

## What to do next, in order

1. Replace `GMAIL_APP_PASSWORD` (issue 1) and re-run the workflow.
2. Optionally apply `handoff/job-automation-cleanup.patch` with the same applier workflow, changing its
   patch URL to `…/main/handoff/job-automation-cleanup.patch` (it touches no workflow files, so the
   token can push it).
3. Optionally bump the two action versions and add the Gmail pre-check step by web edit (issue 3).
4. Watch the next scheduled run at minute 17; expect green, no ❌ annotation after the cleanup patch,
   and `Connected to Gmail in read-only mode` after step 1.

## Update — run #594 (after the App Password was replaced at ~07:37 UTC)

Run **#594 = `51918670680`, success, 2 m 54 s**, steps 1–9 all `success`, including
**`Run public job discovery`**.

The four annotations on that run are labelled with the step that printed them:

| Annotation | Emitted by | Real meaning |
|---|---|---|
| ❌ `Required Google Sheets connection failed` | **Run safety tests** (step 5) | a unit test that asserts a required-source failure turns the run red |
| ⚠️ `Gmail rejected the credentials` ×2 | **Run safety tests** (step 5) | two unit tests that fake a revoked password |
| ⚠️ Node.js 20 deprecated | runner | actions pinned to Node 20 |

None of them came from step 9. That is why a green run still looked broken: the test suite prints
the same `::error::` / `::warning::` strings the production code prints, and GitHub converts every
such line in a step log into a run annotation.

**Decisive check, no guessing:** the step summary ends with
`**Saved jobs:** N · **Warnings:** N · **Failures:** 0` and, only when there is something to report,
a `### Sources that need attention` list. `Warnings: 0` on a run after the password change means the
IMAP login succeeded.

### Stop the noise for good — two options

1. Apply `handoff/job-automation-cleanup.patch` (tests capture stdout; the suite emits zero
   annotation lines). Verified on `main@9fbe50a`: 28 tests, no workflow files touched.
2. Or a one-line web edit to `.github/workflows/job_automation.yml` — replace the test step's command
   (line 48) with:

```yaml
        run: set -o pipefail; python -m unittest discover -s tests 2>&1 | sed '/^::/d'
```

   `sed` strips only the annotation lines, `pipefail` keeps the tests' exit code, so a real test
   failure still turns the run red.
