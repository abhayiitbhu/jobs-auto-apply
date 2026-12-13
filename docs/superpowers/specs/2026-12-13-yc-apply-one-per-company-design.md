# Work at a Startup auto-apply, and one best match per company

## Intent
Apply hands-off on Work at a Startup (YC), and on YC, Cutshort and Wellfound send one
application per company, to the role that fits best.

## Goals / non-goals
- Goals: the points above, using the existing caps, pacing, `dry_run`, JD-match and salary gates.
- Non-goals: other platforms; answering founders' replies; new scoring logic.
- Anti-goals: two applications to one company; marking a job applied without confirmation.

## Approaches
- YC, generic board engine (already registered): no new module, but it skips the Apply
  link as off-site when signed out and does not know the message box. Rejected.
- YC, own module like `cutshort.py`: more code, fits the real flow. **Chosen.**
- Wellfound, collect a search page then pick the best: true best match, later first apply.
  **Chosen by user.**
- Wellfound, keep streaming and compare titles only: faster, can miss a better role. Rejected.

## Shared rule
When `application.one_job_per_company` is true: drop companies already in the applied
history, then keep the top scorer per company (`job_selection.pick_best_per_company`).
"Already applied" lasts until the weekly state purge. If the winner is skipped by a later
gate (JD match, salary), the next best role at that company is not tried (builder's limit
to remove if cheap).

## YC
- Collect from the configured list URL (full-time, engineering, newest first), using the
  JSON the page loads (`POST /companies/fetch`), scrolling up to `max_pages`.
- Job page `data-page` props give the description, `appliedToCompany`, `appliedJobIds`,
  `locationEligible`, `customQuestions`.
- Skip: already applied to the company, `locationEligible` false, custom questions present
  (log it), companies with no listed job.
- Apply: click **Apply**, fill `textarea#apply-message` with the cover letter (at least 50
  characters), click **Send**, and record it only once the site confirms.
- Login fix: the login check must not navigate the tab while the user is typing.
- `config.yaml`: point `sites.workatastartup` at the user's list URL; add a loop to
  `scripts/run_all.sh` (port 8768).

## Cutshort
Apply the shared rule after collection. Agency posts are grouped by hiring client.

## Wellfound
In pipeline mode, collect one search page, apply the shared rule (open full descriptions
only for companies with several roles), then apply in parallel.

## Verification
Unit tests for parsing and per-company picking. A YC dry run, then one live application
that the user approves, to learn what a successful Send looks like.
