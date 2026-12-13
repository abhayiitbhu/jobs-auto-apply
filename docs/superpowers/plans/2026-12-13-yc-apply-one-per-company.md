# YC apply and one-per-company Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (native). No commits unless the user asks.

**Goal:** YC auto-apply; one best-match application per company on YC, Cutshort, Wellfound.

**Architecture:** `yc.py` sits beside `cutshort.py` behind the same branches in `sites/generic.py`. One shared helper does the per-company choice.

**Spec:** `docs/superpowers/specs/2026-12-13-yc-apply-one-per-company-design.md`

## Global Constraints
- Respect `dry_run`, daily cap, pacing, JD-match and salary gates.
- Record an application only once the site confirms it.

## Review Focus
- Company already in history: nothing sent (Task 1).
- Cutshort agency post: grouped by hiring client (Task 1).
- YC `appliedToCompany` / `locationEligible` false / custom questions: nothing sent (Task 2).
- Message under 50 characters: nothing sent (Task 2).
- Send not confirmed: not recorded (Task 2).

### Task 1: Shared per-company choice
- [ ] `job_selection.best_new_per_company(config, jobs) -> list[JobListing]`: drop companies from `load_applied_companies`, then `pick_best_per_company`; no-op when `one_job_per_company` is false. Company is `meta["client_name"]` when set, else `company`.
- [ ] Call it for Cutshort and YC in `sites/generic.py`. Tests in `tests/test_one_per_company.py`.

### Task 2: YC module
- [ ] `yc.py`: `listings_from_companies(payload: dict, config) -> list[JobListing]`, `collect_job_listings(page, search_urls, max_pages, config)`, `skip_reason(props: dict) -> str | None`, `apply_to_job(page, context, job, config) -> bool | None`. Fixtures in `tests/test_yc.py` taken from the live JSON.
- [ ] Login: `verify` must not navigate while the user is away on another host.
- [ ] `config.yaml` URL, `scripts/run_all.sh` port 8768.

### Task 3: Wellfound
- [ ] In `run_wellfound_pipeline`, collect the search page, apply the shared choice, then feed the queue. Test the producer's selection.

### Task 4: Live check
- [ ] Dry run YC, Cutshort, Wellfound; then one live application each.
