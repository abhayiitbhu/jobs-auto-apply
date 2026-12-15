# Jobs Auto Apply

Automatically search, filter, and apply to jobs across **Wellfound**, **Naukri**, **Hirist**, **Instahyre** and a dozen more sites — including recruiter screening questions, which are answered from your profile facts with an optional local LLM.

Everything is **domain-agnostic**: the role filters, skill mappings, answer engine, and platform queries are all driven by your config/profile, so the same tool can target backend, frontend, data, design, sales, or any other role family — nothing is hard-coded to a particular profession.

| Platform | Apply type |
|----------|------------|
| Wellfound | In-platform Easy Apply |
| Naukri | Quick apply + chatbot screening on naukri.com |
| Hirist | One-click apply + screening form on hirist.tech |
| Instahyre | One-click apply on the opportunities feed |
| Work at a Startup | Message to the founder, one best-match role per company (`login --platform workatastartup` first) |
| Cutshort | Message to the recruiter from the job page (`python main.py login --platform cutshort`, then `run --platform cutshort`) |
| Company ATS (`ats`): Greenhouse, Lever, Ashby | Finds companies through HN "Who is hiring", Himalayas and RemoteOK, reads their boards from the public job APIs, fills the company's own form. CAPTCHA, email-code and email-only jobs go to `data/ats_manual.md` to apply by hand. No login. See `ats:` in config |
| TokyoDev, Japan Dev, NaukriGulf, LHH, Weekday | Generic board engine: collects job links from `search_urls`, applies on-site only; jobs that link out to a company career site are always skipped (`sites:` in config) |
| Lemon.io, TopHire, Arc.dev, Underdog.io, Turing, Toptal | Talent networks: one-time "join" application, submitted once (`sites:` in config) |

## How it works

For every run the tool:

1. **Searches** each enabled platform using your filters.
2. **Filters** out already-applied jobs, skipped companies, and skipped roles.
3. **Applies** — fills the platform's own form, including resume upload and a tailored cover note.
4. **Answers screening questions** using the resolution order below.
5. **Defers** anything it can't answer confidently to `data/pending_questions.json` for you to answer later (instead of guessing).

### Answer resolution order

When a recruiter question appears, the answer engine (`jobs_auto_apply/answers/`) tries, in order:

1. **Saved memory** — a previously confirmed answer in `data/user_memory.json`.
2. **Config / profile facts** — deterministic values from `profile/application_facts.yaml` (notice period, PAN/UAN, education, skill years, location, CTC, …).
3. **RAG** — retrieval over your profile facts / resume to answer factual questions.
4. **LLM** — a local Ollama model drafts an answer, optionally double-checked by a verifier model for high-risk fields (CTC, employer, years of experience).

Answers below the confidence bar are **not** auto-filled — they're queued in `pending_questions.json`. Genuine fill failures are recorded in `data/technical_failures.json` so they can be retried.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

cp config.example.yaml config.yaml
cp -r profile.example profile
# Edit config.yaml + profile/*.yaml, add your resume.pdf
# (config.yaml and profile/ are gitignored — they hold your personal data)

# (optional) set up the local LLM — see "Local LLM" below
bash scripts/setup_ollama_models.sh

# Quit Chrome first (Cmd+Q) if using your Chrome profile, then:
python main.py run --platform all
python main.py run --platform naukri
python main.py run --platform hirist
python main.py run --platform instahyre
```

Requires **Python 3.10+**. By default it reuses your **Chrome profile** — log into the job sites in Chrome first (Google sign-in works).

## Commands

The entry point is `main.py`, which loads `.env` (if present) and invokes the Click CLI.

| Command | Description |
|---------|-------------|
| `run` | Search, filter, and apply automatically (or apply the approved queue if `require_review` is set). |
| `serve` | Always-on HTTP server (uvicorn). With `--platform all`, every enabled platform runs its own loop every N minutes, and the wait doubles (up to 4 hours) while a platform applies to nothing or fails. At most `application.max_parallel_platforms` (default 6) apply at once. Sites that need a login with none saved are skipped. Only one server can run (`data/serve.lock`). Exposes `GET /status` (per platform) and `POST /run-now` (`--host`/`--port`, default `127.0.0.1:8765`). With `telegram.mode: listener`, Telegram Q&A runs in the same process. `scripts/run_all.sh` starts it. |
| `review` | Collect listings per platform, then interactively approve/reject before applying. |
| `apply-reviewed` | Submit applications only for jobs approved in the review queue. |
| `review-status` | Show pending / approved / rejected counts per platform. |
| `answer-questions` | Answer deferred pending questions, or `--review` bad auto-generated saved answers. |
| `telegram-login` | Verify the bot token and capture your chat_id (send /start to your bot). |
| `telegram-answer` | Send pending questions to Telegram now, save replies, then retry those jobs (`--test` to verify). |
| `telegram-listen` | Always-on daemon: asks pending questions on Telegram and applies as replies arrive. |
| `whatsapp-login` | Link WhatsApp Web once (scan the QR). Unofficial — ToS/ban risk; prefer Telegram. |
| `whatsapp-answer` | Send pending questions to WhatsApp now (`--test` to verify the link). |
| `whatsapp-listen` | Always-on WhatsApp daemon (unofficial; prefer Telegram). |
| `memory` | Show saved review decisions, preferences, and question answers. |
| `login` | Sign in once (Google/passkey) and save the session. |
| `verify` | Open each platform to verify the saved session is valid. |
| `chrome-profiles` | List the Chrome profiles available on your machine. |
| `export-cookies-help` | Print cookie-export instructions (legacy `auth.method: cookies`). |

Common options: `--config <path>` (default `config.yaml`), `--platform {wellfound,naukri,hirist,instahyre,<site key>,all}` (default `all`), `--verbose`.

```bash
python main.py chrome-profiles
python main.py login --platform all
python main.py verify --platform naukri
python main.py run --platform all --verbose
python main.py answer-questions          # fill in deferred questions
python main.py answer-questions --review # fix bad saved answers
```

## Answer pending questions over chat (Telegram / WhatsApp)

Instead of answering deferred questions in the terminal, the tool can send them to
your phone and wait for your replies. Each unanswered question is sent as a message;
you reply with the answer, it is saved like a manual answer, and the skipped jobs
are re-applied automatically. Anything you don't answer within `reply_timeout_seconds`
stays pending for next time.

When answering (terminal, Telegram, or WhatsApp), you have three ways to decline:

| Action | Terminal | Chat reply | Effect |
|--------|----------|------------|--------|
| **Skip for now** | `s` | `skip` | Question stays pending; job may come back on the next run |
| **Drop job** | `d` | `drop` | Abandons the job(s) linked to this question — they won't be retried |
| **Drop job + block title** | — | `drop <word>` | Drops the job(s) **and** adds `<word>` to your persisted title blocklist, so every future run skips jobs whose title matches it (e.g. `drop python intern`) |
| **Ignore question** | `i` | `ignore` | Saves a default N/A answer (e.g. "No", "0 years") and never asks again |

The `drop <word>` blocklist is stored in `data/drop_keywords.json` and merged into `profile.skip_role_keywords` at config load — using the same whole-word, case-insensitive matching as config-defined skip keywords.

Both channels share the same flow and the same two modes:

- **`inline`** — questions are asked at the end of each `run`; that run waits for
  your replies (up to `reply_timeout_seconds`).
- **`listener`** — a separate long-running daemon owns the chat session. `run` just
  defers questions; the daemon asks them and re-applies as your replies arrive —
  **even hours later**.

If both channels are enabled, **Telegram wins**.

### Telegram (recommended)

Official, free Bot API via long polling — **no server, no tunnel, and no ToS/ban
risk**.

```bash
# 1) create a bot with @BotFather, copy the token into telegram.bot_token in config.yaml
# 2) capture your chat id (send /start to your bot when prompted)
python main.py telegram-login
# 3a) inline mode (telegram.mode: inline): happens at end of `run`, or:
python main.py telegram-answer            # add --test to verify the round-trip
# 3b) listener mode (telegram.mode: listener): bundled into `serve` — no extra process:
python main.py serve
#    (or standalone: python main.py telegram-listen)
```

### WhatsApp (unofficial — use with caution)

Drives WhatsApp Web with Playwright; link once by scanning a QR. **Automating
WhatsApp Web is against WhatsApp's Terms of Service and can get the number
temporarily restricted or permanently banned.** Prefer Telegram.

```bash
python main.py whatsapp-login              # scan QR (WhatsApp → Linked Devices)
python main.py whatsapp-answer             # --test to verify; or whatsapp-listen
```

If you point `whatsapp.phone` at your **own** number it uses the "Message yourself"
chat; for a cleaner split, link WhatsApp Web with a **secondary number** and set
`whatsapp.phone` to your personal number.

## Configuration

Copy `config.example.yaml` to `config.yaml` and edit. Top-level sections:

| Section | Purpose |
|---------|---------|
| `user` | Name, email, phone, LinkedIn/GitHub — used to fill application forms. `phone_country_code` (e.g. `+91`) formats the phone in cover-letter signatures; `expected_display_name` defaults to your first name. |
| `profile` | Core skills, roles, headline used for matching and cover notes, plus the role-filter keys (`keep_role_keywords`, `skip_role_keywords`, `skip_role_patterns`, `skip_no_experience_skills` — see "Role filtering"). |
| `compensation` | Current/expected CTC (CTC questions, cover letter), plus floors and answers for jobs paid in other currencies: `remote_foreign` (remote for a foreign company), `abroad_floors` (onsite, per country), `fx_to_inr`. Onsite jobs abroad with no posted range are answered with the country's median software engineer pay (`market_pay`) scaled by `expected_ctc_lpa` against India's median, capped at the pay that buys the same lifestyle there (`ppp`). A posted pay range is answered at its midpoint, never below the floor. |
| `cover_letter` | Cover note mode (`dynamic` / `template`), reference letter path, and options. |
| `auth`, `browser` | Login method and Chrome-profile / Playwright browser settings. |
| `paths` | Locations of `application_facts`, `user_memory.json`, `pending_questions.json`, etc. |
| `answers` | Notice/join threshold and default experience chip options. |
| `resume` | Resume PDF path. |
| `wellfound`, `naukri`, `hirist`, `instahyre` | Per-platform `enabled` flag + filters. |
| `application` | Run-wide behaviour: dry run, caps, delays, `parallel_platforms`, review gating. |
| `llm` | Local LLM / RAG settings (models, confidence thresholds, FAISS). |
| `telegram` | Send pending questions to a Telegram bot and read replies (official Bot API; recommended). |
| `whatsapp` | Send pending questions to WhatsApp and read replies (unofficial WhatsApp Web; ToS/ban risk). |
| `address` | Postal address; used to answer pincode/address questions. |
| `state` | Misc persisted run state. |

### Platform filters

- **Naukri** — `keywords`, `locations`, `experience_max` (Naukri uses the max; `experience_min` feeds other platforms), `salary_min_lakhs`, `remote_only`, `quick_apply_only`, `sort`, `max_job_age_days`, `max_pages`
- **Hirist** — `keywords` (list), `cities`, `experience` (`0-2`, `2-5`, `5-10`), `experience_min`/`experience_max`, or fully-formed `search_urls` (paste Hirist search links to drive the exact queries)
- **Instahyre** — `job_functions`, `locations`, `experience_years`, `company_size`, plus a `feeds` list (see below) and optional mapping overrides (`default_skills`, `job_function_aliases`, `skill_chip_values`, `skill_type_queries`)
- **Wellfound** — keywords, skills, locations, roles

#### Instahyre feeds

Instahyre is searched through one or more **feeds**. Each entry is either the personalized matching page or a skill/experience search:

```yaml
instahyre:
  filters:
    job_functions: ["Backend Development", "Full-Stack Development"]
    feeds:
      - matching: true                 # personalized "matching opportunities" page
      - search: true
        skills: "java,node,python"
        years: 3
      - search: true
        skills: "java,node,python"
        years: 5
    # Optional mapping overrides (only needed outside the built-in defaults):
    # default_skills: "java,node,python"     # fallback skills for search feeds
    # job_function_aliases: { "data science": "/api/v1/job_function/12" }
    # skill_chip_values:   { golang: "Go" }  # skill keyword -> selectize chip value
    # skill_type_queries:  { Go: "golang" }  # chip value -> text typed into the box
```

Human-readable `job_functions` names are mapped to Instahyre's internal `/api/v1/job_function/<id>` paths; you can also pass raw paths directly or add your own names via `job_function_aliases`.

### Role filtering

The role filter is **config-driven and domain-neutral** — it ships with no built-in profession bias. Set these under `profile`:

| Key | Effect |
|-----|--------|
| `keep_role_keywords` | Titles matching any of these are **always kept**, even if they also match a skip rule (e.g. `backend`, `java developer`). |
| `skip_role_keywords` | Titles matching any of these whole-word/phrase terms are skipped (case-insensitive). |
| `skip_role_patterns` | Advanced: raw regex patterns matched against the title. |
| `skip_no_experience_skills` | A title is skipped only when it is **about** one of these skills/domains **and** names no skill you have (`core_skills` / `skill_years > 0`). So "Salesforce Developer" is skipped, but "Java Developer (Salesforce integration)" is kept. |

To retarget the tool to another role family, move that family's terms into `keep_role_keywords` and add the families you want to exclude to `skip_role_keywords` / `skip_no_experience_skills`.

### Profile facts (answer the screening questions)

Two YAML files under `profile/` feed the answer engine. Copy the templates in `profile.example/` to `profile/` (`cp -r profile.example profile`), then add real values — never invent PAN/UAN; leave blank to defer to manual.

- **`profile/application_facts.yaml`** — structured facts: `pan`, `uan`, `gender`, `notice_period_days`, `serving_notice`, `education` (bachelors/masters/etc.), `date_of_birth`, `pincode`, `current_location`, `willing_to_relocate`, `preferred_locations`, `past_employers`, and a `skill_years` map (explicit years per skill; `0` = none) plus free-text facts like `reason_for_change`. `serving_notice` also gates "Last Working Day / LWD" questions — when it's `false`/unset there is no valid date, so those questions are skipped (or deferred) rather than filled with a stale value.
- **`profile/resume_facts.yaml`** — your resume as structured data: headline, skills, work `experience`, education, `skip_companies`, and a profile summary. Used for RAG and cover-letter matching.

## Local LLM (Ollama)

The LLM drafts and verifies answers entirely on-device via [Ollama](https://ollama.com).

```bash
brew install ollama && brew services start ollama
bash scripts/setup_ollama_models.sh
```

This pulls `qwen2.5:7b` and creates a **`job-answers`** model (generator). If `llm.verifier_enabled: true`, it also pulls `llama3.2:3b` and creates **`job-verify`**, a lightweight independent verifier for high-risk fields. The verifier deliberately uses a **different model family** (Llama vs Qwen) so its mistakes decorrelate from the generator's, while staying small (~3b) to keep latency and VRAM low. Then in `config.yaml`:

```yaml
llm:
  enabled: true
  base_url: "http://127.0.0.1:11434"
  model: job-answers
  verifier_model: job-verify   # or "job-answers" to reuse one resident model (<=16GB RAM)
  verifier_enabled: true
  min_confidence: 0.92         # fill threshold
  min_confidence_persist: 0.98 # only write LLM/RAG drafts to memory above this
  use_faiss_memory: true       # FAISS RAG over prior Q/A + profile facts
  embeddings_model: sentence-transformers/all-MiniLM-L6-v2
```

On a 16GB Mac, limit Ollama concurrency: `export OLLAMA_NUM_PARALLEL=1` and `export OLLAMA_MAX_LOADED_MODELS=2`. To disable the LLM entirely, set `llm.enabled: false` (factual config/RAG answers still work; unknown questions are deferred).

## Cover letters

Each application scrapes the **job description** and builds a tailored note:

- Matches JD keywords to your `profile.core_skills`
- Picks a role-specific hook (platform engineer, architect, FDE, …)
- Includes CTC when `cover_letter.include_ctc: true`

```yaml
cover_letter:
  mode: dynamic    # dynamic (default) | template
  include_ctc: true
  max_words: 200
  reference_path: "profile/cover_letter_reference.txt"
```

In `dynamic` mode, the letter is generated from the job description and your reference letter at `cover_letter.reference_path` (default `profile/cover_letter_reference.txt`) — drop in a sample cover letter there to anchor the tone and structure. When no JD is available (or `mode: template`), a static template is used instead.

## Logging in

### Option A — Reuse your Chrome profile (recommended)

```yaml
browser:
  use_chrome_profile: true
  chrome_profile_name: "Default"   # run: python main.py chrome-profiles
  chrome_channel: "chrome"
  headless: false
```

```bash
# Quit Chrome completely (Cmd+Q) — Chrome locks its profile — then:
python main.py run --platform all
```

### Option B — One-time login in Playwright Chromium

```bash
python main.py login --platform all
```

Session is saved to `data/sessions/`. Set `browser.use_chrome_profile: false` for this mode. Do **not** store your Gmail password in config — passkeys work in the login window. Legacy cookie mode: `auth.method: cookies` + `python main.py export-cookies-help`.

## Run platforms in parallel

```yaml
naukri: { enabled: true }
hirist: { enabled: true }
instahyre: { enabled: true }

application:
  parallel_platforms: true   # naukri + hirist + instahyre concurrently
```

```bash
python main.py run --platform all
```

Each cookie-based platform gets its own browser session. Wellfound runs sequentially (they share the Chrome profile).

## Data files

Created under `data/` (paths configurable in `config.paths`):

| File | Purpose |
|------|---------|
| `data/user_memory.json` | Confirmed Q&A answers, review decisions, preferences. |
| `data/pending_questions.json` | Questions deferred for you to answer manually. |
| `data/technical_failures.json` | Jobs that failed to fill (for retry/inspection). |
| `data/drop_keywords.json` | User-managed title blocklist (added via `drop <word>` over chat); merged into `profile.skip_role_keywords`. |
| `data/memory_corrections.json` | Domain-agnostic corrections applied by `scripts/cleanup_user_memory.py`: `manual_answers` (force an exact question to a fixed answer), `notice_question_templates` (re-seed notice-period questions from your facts), and `resume_dump_patterns` (regex marking accidental resume/cover-letter dumps). |
| `data/naukri_resume_sync.json` | Timestamp of the last Naukri resume sync (`config.paths.naukri_resume_sync`). |
| `data/hirist_resume_sync.json` | Timestamp of the last Hirist resume sync (`config.paths.hirist_resume_sync`). |
| `data/telegram_chat.json` | Captured Telegram `chat_id` (written by `telegram-login`). |
| `data/telegram_offset.json` | Last processed Telegram `getUpdates` offset (survives `serve --reload`). |
| `data/sessions/` | Saved browser sessions (Option B login). |
| `data/faiss/` | FAISS vector index for RAG over prior answers. |
| `data/ats_companies.json` | Greenhouse/Lever/Ashby boards found so far, and company names already checked. |
| `data/ats_manual.json`, `data/ats_manual.md` | Jobs to apply to by hand: CAPTCHA, email code, salary question, or an HN post with no ATS link. |
| `data/applied_*.json`, `data/run.log` | Applied-job ledger and run log. |

## Scripts

| Script | Purpose |
|--------|---------|
| `scripts/setup_ollama_models.sh` | Pull base models and create `job-answers` / `job-verify`. |
| `scripts/generate_config_schema.py` | Regenerate `config.schema.json` from the config dataclasses. |
| `scripts/cleanup_user_memory.py` | Prune/repair entries in `user_memory.json` and apply `data/memory_corrections.json`. |
| `scripts/migrate_memory_to_groups.py` | Migrate legacy memory to group-keyed answers. |
| `scripts/test_single_naukri.py` | Apply to a single Naukri job for debugging. |
| `scripts/test_single_hirist.py` | Apply to a single Hirist job for debugging. |
| `scripts/debug_jd.py` | Inspect scraped job-description / cover-note output. |

## Safety

- Start with `dry_run: true` — searches without submitting.
- Use a small `max_jobs_per_run` for the first live test.
- Delays default to ~45–90s between applications.
- Naukri has daily apply limits (~50/day on free tier).
- High-volume auto-apply may violate platform ToS — use responsibly.

## Project layout

```
jobs-auto-apply/
├── main.py                     # entry point -> jobs_auto_apply.cli:main
├── config.example.yaml          # copy to config.yaml and edit (gitignored)
├── requirements.txt
├── profile.example/             # copy to profile/ and edit (gitignored)
│   ├── application_facts.yaml   # structured facts for answering questions
│   ├── resume_facts.yaml        # resume as structured data (RAG source)
│   └── cover_letter_reference.txt
├── ollama/
│   ├── Modelfile.job-answers    # generator model
│   └── Modelfile.job-verify     # verifier model
├── scripts/                     # setup + maintenance + debug helpers
└── jobs_auto_apply/
    ├── cli.py                   # Click CLI (run, review, login, …)
    ├── config.py                # config loading + dataclasses
    ├── browser.py               # Playwright / Chrome-profile sessions
    ├── memory.py                # user_memory.json read/write
    ├── pending_questions.py     # deferred-question queue
    ├── technical_failures.py    # fill-failure ledger
    ├── rag_answers.py           # RAG over profile facts
    ├── llm_answers.py           # Ollama LLM generate/verify + FAISS
    ├── question_groups.py       # group questions to share one answer
    ├── application_questions.py # discover/resolve/fill orchestration
    ├── answers/                 # answer resolution engine
    │   ├── resolve.py           #   saved -> config -> RAG -> LLM order
    │   ├── memory_store.py      #   save/lookup saved answers
    │   ├── persist_policy.py    #   when a draft may be persisted
    │   └── …                    #   fields, validation, chips, location, etc.
    ├── wellfound/               # search.py / apply.py / pipeline.py
    ├── naukri/                  # search.py / apply.py / questions.py / resume sync
    ├── hirist/                  # search.py / apply.py / questions.py
    └── instahyre/               # search.py / apply.py / feeds.py
```

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Login fails | Re-run `python main.py login --platform <p>`, or quit Chrome before using the Chrome profile. |
| No jobs found | Broaden keywords/filters; confirm you're logged in (`verify`). |
| Questions keep deferring | Add the fact to `profile/application_facts.yaml`, or run `python main.py answer-questions`. |
| LLM not used | Ensure Ollama is running and `llm.enabled: true`; check `base_url` and model names. |
| Missing email error | Set `user.email` in `config.yaml`. |
```
