from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dataclasses_jsonschema import JsonSchemaMixin


@dataclass
class UserConfig(JsonSchemaMixin):
    name: str
    email: str
    phone: str
    linkedin: str
    expected_display_name: str
    github: str = ""
    # Dialing code for the candidate's phone (e.g. "+91", "+1"). Used only to format
    # the phone number in cover-letter signatures. Leave blank to print the number
    # exactly as entered (no country code assumed).
    phone_country_code: str = ""


@dataclass
class RemoteForeignPayConfig(JsonSchemaMixin):
    """Pay for remote work for a company outside India (usually as a contractor)."""

    currency: str = "USD"
    floor: float = 40_000  # skip jobs whose yearly range tops out below this
    expected_min: float = 45_000  # answered when the job posts no range
    expected_max: float = 55_000
    hourly_expected: float = 25  # answered to hourly-rate questions when no range is posted


def _default_fx_to_inr() -> dict[str, float]:
    from .salary import DEFAULT_FX_TO_INR

    return dict(DEFAULT_FX_TO_INR)


def _default_ppp() -> dict[str, float]:
    from .salary import DEFAULT_PPP

    return dict(DEFAULT_PPP)


def _default_market_pay() -> dict[str, float]:
    from .salary import DEFAULT_MARKET_PAY

    return dict(DEFAULT_MARKET_PAY)


def _default_abroad_floors() -> dict[str, float]:
    from .salary import DEFAULT_ABROAD_FLOORS

    return dict(DEFAULT_ABROAD_FLOORS)


@dataclass
class CompensationConfig(JsonSchemaMixin):
    current_ctc_lpa: float = 0.0
    current_fixed_lpa: float = 0.0
    current_variable_lpa: float = 0.0
    current_esops_lpa: float = 0.0
    # Answer to expected-CTC questions on Indian jobs that post no range. A posted range is
    # answered at its midpoint instead (never below application.min_inr_salary_lpa). Onsite jobs
    # abroad that post no range are answered from market_pay, capped by ppp.
    expected_ctc_lpa: float = 0.0
    fx_to_inr: dict[str, float] = field(default_factory=_default_fx_to_inr)
    # Median yearly software engineer pay per country (ISO code), in its own currency.
    market_pay: dict[str, float] = field(default_factory=_default_market_pay)
    # Local currency per country (ISO code) that buys what 1 US dollar buys in the US.
    ppp: dict[str, float] = field(default_factory=_default_ppp)
    remote_foreign: RemoteForeignPayConfig = field(default_factory=RemoteForeignPayConfig)
    # Yearly floor per country (ISO code) in its own currency, for onsite jobs abroad.
    abroad_floors: dict[str, float] = field(default_factory=_default_abroad_floors)


@dataclass
class ProfileConfig(JsonSchemaMixin):
    headline: str = ""
    years_experience: float = 0
    core_skills: list[str] = field(default_factory=list)
    # How much each core skill says about fit in the JD score (default 2). Give your specialty
    # more and skills that nearly every job ad names less, e.g. {RAG: 3, Docker: 0.5}.
    skill_weights: dict[str, float] = field(default_factory=dict)
    target_roles: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    skip_companies: list[str] = field(default_factory=list)
    # Role filters are fully config-driven and domain-neutral so the tool works for
    # any field (law, finance, design, engineering, …). Define what to skip via
    # skip_role_keywords / skip_role_patterns and what to keep via keep_role_keywords.
    skip_role_keywords: list[str] = field(default_factory=list)
    # "Keep" anchors — a title matching any of these is kept even if it also matches a
    # skip rule. Empty by default; set to the terms that define your target roles
    # (e.g. "attorney", "counsel" for law; "backend", "platform" for engineering).
    keep_role_keywords: list[str] = field(default_factory=list)
    # Extra raw regex patterns to skip (full power, matched against the title,
    # case-insensitive). Use for anything the keyword/built-in groups can't express.
    skip_role_patterns: list[str] = field(default_factory=list)
    # Positive title gate: when non-empty, a job title must contain at least one of these
    # (whole-word, case-insensitive) or it is skipped - protects against loosely matched
    # search results ("Sales Manager"). Empty = no positive requirement. keep_role_keywords
    # titles always pass.
    require_role_keywords: list[str] = field(default_factory=list)
    # Skills/domains you have NO experience in. A job is skipped when its TITLE is
    # about one of these AND does not also name a skill you do have (core_skills /
    # skill_years > 0). Empty by default; populate it for your own field.
    skip_no_experience_skills: list[str] = field(default_factory=list)
    # Titles naming one of these are skipped even when a keep_role_keywords anchor matches.
    block_role_keywords: list[str] = field(default_factory=list)
    # Raw regexes (case-insensitive) with the same power: skipped even when a keep anchor matches.
    block_role_patterns: list[str] = field(default_factory=list)


@dataclass
class CoverLetterConfig(JsonSchemaMixin):
    mode: str = "dynamic"  # dynamic | template
    include_ctc: bool = True
    max_words: int = 200
    reference_path: str = "profile/cover_letter_reference.txt"


@dataclass
class ResumeConfig(JsonSchemaMixin):
    path: str
    sync_to_wellfound: bool = False
    sync_to_naukri: bool = True
    naukri_sync_interval_minutes: int = 30
    sync_to_hirist: bool = True
    hirist_sync_interval_minutes: int = 30


@dataclass
class WellfoundFiltersConfig(JsonSchemaMixin):
    use_profile_filters: bool = True
    roles: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    remote_policy: str = "some"
    experience_levels: list[str] = field(default_factory=list)
    job_types: list[str] = field(default_factory=list)
    keywords: str = ""
    skills: list[str] = field(default_factory=list)
    salary_min: int | None = None
    salary_currency: str = "INR"
    include_no_salary: bool = True
    recently_active: str | None = "week"
    sort: str = "newest"
    # Role/location listing pages to work through instead of the profile's saved search, e.g.
    # "https://wellfound.com/role/l/backend-engineer/india". Each is walked page by page
    # (?page=N, ~20 jobs a page) up to max_pages. Empty = use the saved profile search.
    search_urls: list[str] = field(default_factory=list)
    max_pages: int = 3


@dataclass
class NaukriFiltersConfig(JsonSchemaMixin):
    keywords: str = ""  # search keywords; set to your role/skills in config.yaml
    locations: list[str] = field(default_factory=list)  # empty = India-wide (no city in URL)
    experience_min: int | None = 3
    experience_max: int | None = 8
    salary_min_lakhs: float | None = None
    remote_only: bool = False
    quick_apply_only: bool = True
    sort: str = "freshness"  # freshness | date | newest | relevance
    max_job_age_days: int | None = None  # e.g. 7 → "Last 7 days" in Freshness filter
    max_pages: int = 1  # scroll batches on single Aurus SRP (scroll → collect → apply)
    # Explicit SRP URLs, searched in order (each one scrolled + applied). When empty,
    # a single search is built from keywords/locations/experience.
    search_urls: list[str] = field(default_factory=list)


@dataclass
class HiristFiltersConfig(JsonSchemaMixin):
    search_urls: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)  # set your role/skill keywords in config.yaml
    cities: list[str] = field(default_factory=list)  # empty = all India
    experience: str = "2-5"  # 0-2, 2-5, 5-10, 10+ when using keyword search UI
    experience_min: int | None = None  # minexp query param when building URLs
    experience_max: int | None = None  # maxexp query param when building URLs
    max_pages: int = 1  # SRP pages per search feed (apply page 1, then page 2, …)


@dataclass
class InstahyreFiltersConfig(JsonSchemaMixin):
    search_urls: list[str] = field(default_factory=list)
    feeds: list[dict[str, Any]] = field(default_factory=list)
    # Job functions to target (human names like "Backend Development", or raw
    # Instahyre "/api/v1/job_function/<id>" paths). Empty = use the built-in
    # fallback in instahyre/feeds.py.
    job_functions: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    experience_years: int | None = None
    # Acceptable window for a job's *required* experience (years). A job asking for
    # less than experience_min at most, or more than experience_max at least, is skipped
    # before applying. None = no limit on that side.
    experience_min: int | None = None
    experience_max: int | None = None
    max_pages: int = 10  # result pages (30 jobs each) walked per feed per run
    company_size: str = "All"  # Small, Medium, Large, All
    # --- Instahyre platform mappings (override/extend the built-in defaults so the
    # tool works for any role family, not just backend/software) ---
    # Fallback skills string used when a search feed doesn't specify its own skills.
    default_skills: str = ""
    # Map a human job-function name (case-insensitive) to its Instahyre API path,
    # e.g. {"data science": "/api/v1/job_function/12"}. Merged over the built-ins.
    job_function_aliases: dict[str, str] = field(default_factory=dict)
    # Map a skill keyword (lowercase) to the Instahyre selectize chip data-value,
    # e.g. {"node": "Nodejs", "golang": "Go"}. Merged over the built-ins.
    skill_chip_values: dict[str, str] = field(default_factory=dict)
    # Map a chip data-value to the text to type to surface it in the dropdown,
    # e.g. {"Nodejs": "nodejs"}. Merged over the built-ins.
    skill_type_queries: dict[str, str] = field(default_factory=dict)


@dataclass
class SiteFiltersConfig(JsonSchemaMixin):
    """Filters for the generic config-driven sites (see sites/registry.py)."""

    search_urls: list[str] = field(default_factory=list)  # board sites; empty = built-in default
    apply_url: str = ""  # talent sites: override the join/apply page
    job_href_pattern: str = ""  # regex for job-detail links; empty = built-in default
    max_pages: int = 3  # scroll rounds (x3) per search URL


@dataclass
class AtsConfig(JsonSchemaMixin):
    """Company ATS boards (Greenhouse, Lever, Ashby) found through HN, Himalayas and RemoteOK."""

    # Where to find jobs: hn (Who is hiring), himalayas, remoteok, mygreenhouse (keyword search, needs a login).
    sources: list[str] = field(default_factory=lambda: ["hn", "himalayas", "remoteok"])
    # Seed companies: "greenhouse:gitlab", "lever:palantir", "ashby:ramp", or a job/board URL.
    companies: list[str] = field(default_factory=list)
    remote_only: bool = False  # keep only postings marked remote
    keep_locations: list[str] = field(default_factory=list)  # regexes; empty = every location
    skip_locations: list[str] = field(default_factory=list)  # regexes matched against the location
    max_age_days: int = 30  # skip postings older than this; 0 = any age
    max_new_probes: int = 60  # company names checked for an ATS board per run
    max_candidates: int = 300  # newest matching postings passed on to scoring per run
    himalayas_pages: int = 10  # pages of 20 jobs read from the Himalayas feed per run
    # my.greenhouse.io search (source "mygreenhouse"): each query runs in greenhouse_countries with
    # every work type (remote, hybrid, in person), and worldwide for remote jobs.
    greenhouse_queries: list[str] = field(default_factory=lambda: ["ai engineer", "backend engineer"])
    greenhouse_countries: list[str] = field(default_factory=lambda: ["India:IN"])  # "Name:ISO code"
    greenhouse_pages: int = 5  # pages of 12 jobs read per search
    # Answer to salary questions on these forms (they are usually in USD/EUR, not lakhs),
    # e.g. "USD 70,000 per year, flexible". Empty = never auto-answer them.
    expected_salary: str = ""
    # Countries you may already work in without a visa; empty = address.country.
    # Work-authorization and sponsorship questions are answered truthfully from this.
    work_authorized_countries: list[str] = field(default_factory=list)
    # Email-only HN "Who is hiring" posts: send each a short note with your resume from
    # user.email (Gmail). Needs a Gmail app password here or in GMAIL_APP_PASSWORD.
    hn_email: bool = True
    hn_email_daily_limit: int = 10
    # Claude checks must-have skills, years and location before a form is filled, through the
    # `claude` command line tool and its login (not ANTHROPIC_* from .env). When it cannot be
    # reached the jobs wait for the next run.
    claude_fit_check: bool = True
    fit_check_model: str = "opus"  # model name or alias the installed `claude` supports
    fit_check_batch_size: int = 20  # postings per call
    gmail_app_password: str = ""


@dataclass
class PlatformConfig(JsonSchemaMixin):
    enabled: bool
    cookies_file: str
    filters: (
        WellfoundFiltersConfig | NaukriFiltersConfig | HiristFiltersConfig | InstahyreFiltersConfig | SiteFiltersConfig
    )


@dataclass
class LLMConfig(JsonSchemaMixin):
    enabled: bool = False
    provider: str = "ollama"  # "ollama" or "anthropic" (key and URL from .env)
    base_url: str = "http://127.0.0.1:11434"
    model: str = "job-answers"
    verifier_model: str = "job-verify"
    verifier_enabled: bool = True
    # Claude model for questions still pending after rules, memory and Ollama ("" = off).
    pending_model: str = ""
    # Last step (Claude, pending questions): accept a format-valid answer at or above this
    # confidence. Lower than min_confidence so fewer questions reach Telegram; 0 = accept any.
    pending_min_confidence: float = 0.8
    # Pending questions sent to Claude per call (short-form fields only). 1 = no batching.
    pending_batch_size: int = 20
    temperature: float = 0.05
    max_tokens: int = 256
    keep_alive: str = "30m"  # keep the model resident between calls (avoids reloads)
    max_concurrency: int = 2  # in-flight local Ollama calls (1 if RAM-constrained)
    auto_save: bool = True
    auto_answer_pending: bool = True
    retry_pending_jobs: bool = True
    prompt_pending_questions: bool = False
    min_confidence: float = 0.92
    min_confidence_rag_agree: float = 0.88
    vector_agree_score: float = 0.80  # similarity floor for vector+LLM agreement
    min_confidence_new_experience: float = 0.96
    min_confidence_persist: float = 0.98
    plain_text_confidence: float = 0.35
    # Cap applied to an LLM answer's effective confidence when NO independent source
    # (RAG rule, similar past answer, or verifier) corroborates it. The raw number a
    # small model self-reports is unreliable, so an uncorroborated answer is still
    # used for the current fill but capped below the persist threshold so it is not
    # written to memory on the model's word alone.
    uncorroborated_confidence_cap: float = 0.6
    rag_agree_input_types: list[str] = field(
        default_factory=lambda: [
            "single_choice",
            "yes_no_checkbox",
            "ctc_numeric",
            "years_numeric",
            "number",
            "pincode",
            "date",
        ]
    )
    use_faiss_memory: bool = True
    rag_top_k: int = 3
    # Minimum composite similarity score a retrieved prior answer must reach to be
    # returned by retrieve_similar_answers. 0.0 disables the cutoff (return all top-k).
    rag_min_score: float = 0.5
    vector_auto_answer_score: float = 0.92
    embeddings_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    faiss_index_dir: str = "data/faiss"


@dataclass
class PlatformDelaysConfig(JsonSchemaMixin):
    """Fixed UI waits per platform (ms). Lower = faster; raise if clicks miss."""

    instahyre_ms: int = 200
    instahyre_advance_ms: int = 200
    hirist_step_ms: int = 300
    naukri_chatbot_step_ms: int = 400
    naukri_chip_poll_ms: int = 120


@dataclass
class ApplicationConfig(JsonSchemaMixin):
    jobs_per_platform: int = 0
    max_jobs_per_run: int = 0
    require_review: bool = False
    review_dir: str = "data/review"
    delay_seconds_min: int = 2
    delay_seconds_max: int = 6
    daily_cap_per_platform: int = 300
    daily_caps: dict[str, int] = field(
        default_factory=dict
    )  # per-platform override, e.g. {naukri: 150}  # successful applies per platform per day; 0 = unlimited
    break_every_n_jobs: int = 40  # longer human-like pause every N jobs per platform; 0 = off
    break_seconds_min: int = 30
    break_seconds_max: int = 90
    apply_workers: int = 10
    naukri_apply_workers: int = 10
    hirist_apply_workers: int = 10
    instahyre_apply_workers: int = 5  # parallel Instahyre tabs (collect+apply path)
    parallel_platforms: bool = False  # run naukri + hirist + instahyre concurrently (separate browsers)
    max_parallel_platforms: int = 6  # serve: most platform cycles (browsers) running at once
    dry_run: bool = False
    min_jd_score: float = 0.0  # skip jobs whose JD-vs-resume similarity is below this; 0 = off
    skip_location_blocked: bool = True
    skip_ineligible_salary: bool = True
    min_inr_salary_lpa: float = 25.0
    apply_retries: int = 1
    retry_backoff_ms: int = 1500
    interactive_questions: bool = True
    confirm_new_answers: bool = True
    rag_answer_questions: bool = True
    one_job_per_company: bool = True
    company_max_per_platform: int = 1  # applies to one company on one platform, when one_job_per_company is on
    # Per-company budget shared by all platforms (see company_budget.py): one apply per role,
    # ceil(sqrt(openings seen)) applies per company in the window, spread over days.
    company_window_days: int = 30
    company_max_per_window: int = 10  # 0 = no per-company window budget (per-day cap still applies)
    company_max_per_day: int = 2
    enrich_workers: int = 4
    pipeline_apply: bool = True
    platform_delays: PlatformDelaysConfig = field(default_factory=PlatformDelaysConfig)


@dataclass
class BrowserConfig(JsonSchemaMixin):
    headless: bool = False
    slow_mo_ms: int = 100
    # Reuse your installed Chrome profile (already signed into Google / Wellfound)
    use_chrome_profile: bool = True
    chrome_user_data_dir: str = ""  # empty = auto-detect OS default Chrome folder
    chrome_profile_name: str = "Default"  # Default, Profile 1, Profile 2, ...
    chrome_channel: str = "chrome"  # use system Google Chrome (not bundled Chromium)
    start_minimized: bool = False  # keep automation windows in the Dock (ignored when headless)


@dataclass
class AuthConfig(JsonSchemaMixin):
    # browser = sign in with Google once in a real browser (passkey/2FA works); session is saved
    # cookies = legacy manual cookie export
    method: str = "browser"
    sessions_dir: str = "data/sessions"
    login_timeout_seconds: int = 300


@dataclass
class WhatsAppConfig(JsonSchemaMixin):
    """Send pending questions to WhatsApp Web and read your replies.

    Uses an unofficial Playwright-driven WhatsApp Web session (no server/tunnel).
    Link once via QR (python main.py whatsapp-login); the session persists in
    profile_dir. Note: automating WhatsApp Web is against WhatsApp's ToS — use
    at your own risk with a number you're willing to expose to that risk.
    """

    enabled: bool = False
    # inline   = ask questions over WhatsApp at the end of each run (run holds the session)
    # listener = a separate `whatsapp-listen` daemon owns the session; runs just defer
    #            questions and the always-on listener asks + retries as replies arrive.
    mode: str = "inline"
    phone: str = ""  # destination number incl. country code, e.g. 919876543210 (your own = message yourself)
    profile_dir: str = "data/whatsapp_profile"
    headless: bool = False
    reply_timeout_seconds: int = 900  # how long to wait for a reply per question
    poll_interval_seconds: int = 5
    login_timeout_seconds: int = 180  # time to scan the QR on first link
    listen_idle_seconds: int = 20  # how often the listener re-checks for new pending questions
    skip_keyword: str = "skip"  # reply this to skip a question
    drop_keyword: str = "drop"  # reply this to abandon the job(s)
    ignore_keyword: str = "ignore"  # reply this to mark question N/A forever


@dataclass
class TelegramConfig(JsonSchemaMixin):
    """Send pending questions to a Telegram bot and read your replies.

    Official, free Bot API via long polling — no server, webhook, or tunnel, and
    no ToS/ban risk. Create a bot with @BotFather, paste the token here, then run
    `python main.py telegram-login` and send /start to your bot once.
    """

    enabled: bool = False
    # inline   = ask questions at the end of each run
    # listener = `serve` runs Telegram in-process; or run `telegram-listen` standalone
    mode: str = "inline"
    bot_token: str = ""
    chat_id: str = ""  # auto-captured by telegram-login if left blank
    reply_timeout_seconds: int = 900
    listen_idle_seconds: int = 20
    skip_keyword: str = "skip"
    drop_keyword: str = "drop"
    ignore_keyword: str = "ignore"
    # Message this word any time (not as a reply to a question) to have the bot
    # re-send all currently open pending questions so you can answer them now.
    pending_keyword: str = "pending"


@dataclass
class PathsConfig(JsonSchemaMixin):
    application_facts: str = "profile/application_facts.yaml"
    user_memory: str = "data/user_memory.json"
    pending_questions: str = "data/pending_questions.json"
    naukri_resume_sync: str = "data/naukri_resume_sync.json"
    hirist_resume_sync: str = "data/hirist_resume_sync.json"
    # User-specific Q&A corrections used by scripts/cleanup_user_memory.py.
    memory_corrections: str = "data/memory_corrections.json"


@dataclass
class AnswersPolicyConfig(JsonSchemaMixin):
    notice_join_threshold_days: int = 15
    default_year_chip_options: list[str] = field(
        default_factory=lambda: [
            "No experience",
            "<6 years",
            "6-8 years",
            "8+ years",
        ]
    )


@dataclass
class StateConfig(JsonSchemaMixin):
    applied_jobs_file: str = "data/applied_jobs.json"
    log_file: str = "data/run.log"
    # Periodically wipe accumulated run state (logs, applied-jobs history,
    # technical failures, pending questions) so the bot starts fresh and will
    # re-apply to jobs again. User-curated state (login sessions, learned
    # answers/user_memory, drop-keyword blocklist) is never purged.
    purge_enabled: bool = True
    purge_interval_days: int = 7


@dataclass
class AddressConfig(JsonSchemaMixin):
    line1: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""
    country: str = ""


@dataclass
class AppConfig(JsonSchemaMixin):
    user: UserConfig
    resume: ResumeConfig
    profile: ProfileConfig
    compensation: CompensationConfig
    cover_letter: CoverLetterConfig
    cover_note: str
    wellfound: PlatformConfig
    naukri: PlatformConfig
    hirist: PlatformConfig
    instahyre: PlatformConfig
    address: AddressConfig
    llm: LLMConfig
    whatsapp: WhatsAppConfig
    telegram: TelegramConfig
    application: ApplicationConfig
    browser: BrowserConfig
    auth: AuthConfig
    state: StateConfig
    paths: PathsConfig
    answers: AnswersPolicyConfig
    sites: dict[str, PlatformConfig] = field(default_factory=dict)
    ats: AtsConfig = field(default_factory=AtsConfig)

    def __post_init__(self) -> None:
        # base_dir is not part of the YAML config, it's derived from the config file path
        self.base_dir: Path = Path.cwd()

    @property
    def resume_path(self) -> Path:
        return self.base_dir / self.resume.path

    @property
    def cover_letter_reference_path(self) -> Path:
        return self.base_dir / self.cover_letter.reference_path

    @property
    def applied_jobs_path(self) -> Path:
        return self.base_dir / self.state.applied_jobs_file

    @property
    def log_path(self) -> Path:
        return self.base_dir / self.state.log_file

    @property
    def purge_state_path(self) -> Path:
        # Tracks when run state was last purged so the 7-day cycle survives restarts.
        return self.base_dir / "data" / "purge_state.json"

    @property
    def user_memory_path(self) -> Path:
        return self.base_dir / self.paths.user_memory

    @property
    def pending_questions_path(self) -> Path:
        return self.base_dir / self.paths.pending_questions

    @property
    def naukri_resume_sync_path(self) -> Path:
        return self.base_dir / self.paths.naukri_resume_sync

    @property
    def hirist_resume_sync_path(self) -> Path:
        return self.base_dir / self.paths.hirist_resume_sync

    @property
    def memory_corrections_path(self) -> Path:
        return self.base_dir / self.paths.memory_corrections

    @property
    def whatsapp_profile_path(self) -> Path:
        p = self.base_dir / self.whatsapp.profile_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def drop_keywords_path(self) -> Path:
        # User-managed title blocklist (e.g. added by replying "drop <keyword>"
        # over Telegram). Merged into profile.skip_role_keywords at load time.
        return self.base_dir / "data" / "drop_keywords.json"

    @property
    def telegram_chat_path(self) -> Path:
        return self.base_dir / "data" / "telegram_chat.json"

    @property
    def telegram_offset_path(self) -> Path:
        # Persist the getUpdates offset so a `serve --reload` restart resumes
        # from the last processed update instead of skipping past replies that
        # arrived while the worker was reloading.
        return self.base_dir / "data" / "telegram_offset.json"

    @property
    def auth_sessions_dir(self) -> Path:
        p = self.base_dir / self.auth.sessions_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def sessions_dir(self) -> Path:
        """Alias used by browser session manager."""
        return self.auth_sessions_dir

    def cookies_path(self, platform: str) -> Path:
        mapping = {
            "wellfound": self.wellfound.cookies_file,
            "naukri": self.naukri.cookies_file,
            "hirist": self.hirist.cookies_file,
            "instahyre": self.instahyre.cookies_file,
            **{key: site.cookies_file for key, site in self.sites.items()},
        }
        if platform not in mapping:
            raise ValueError(f"Unknown platform: {platform}")
        return self.base_dir / mapping[platform]


def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    return value if isinstance(value, dict) else {}


def _user_config(data: dict[str, Any]) -> UserConfig:
    name = str(data.get("name", "")).strip()
    # Default the Wellfound nav display name to the first name when not provided.
    display = str(data.get("expected_display_name", "")).strip()
    if not display and name:
        display = name.split()[0]
    return UserConfig(
        name=name,
        email=str(data.get("email", "")),
        phone=str(data.get("phone", "")),
        linkedin=str(data.get("linkedin", "")),
        expected_display_name=display,
        github=str(data.get("github", "")),
        phone_country_code=str(data.get("phone_country_code", "")).strip(),
    )


def _wellfound_filters(data: dict[str, Any]) -> WellfoundFiltersConfig:
    return WellfoundFiltersConfig(
        use_profile_filters=bool(data.get("use_profile_filters", True)),
        roles=list(data.get("roles", [])),
        locations=list(data.get("locations", [])),
        remote_policy=str(data.get("remote_policy", "some")),
        experience_levels=list(data.get("experience_levels", [])),
        job_types=list(data.get("job_types", [])),
        keywords=str(data.get("keywords", "")),
        skills=list(data.get("skills", [])),
        salary_min=data.get("salary_min"),
        salary_currency=str(data.get("salary_currency", "INR")),
        include_no_salary=bool(data.get("include_no_salary", True)),
        recently_active=data.get("recently_active"),
        sort=str(data.get("sort", "newest")),
        search_urls=[str(u) for u in data.get("search_urls", []) or []],
        max_pages=int(data.get("max_pages", 3)),
    )


def _naukri_filters(data: dict[str, Any]) -> NaukriFiltersConfig:
    loc = data.get("locations")
    return NaukriFiltersConfig(
        keywords=str(data.get("keywords", "")),
        locations=list(loc) if isinstance(loc, list) else [],
        experience_min=data.get("experience_min", 3),
        experience_max=data.get("experience_max"),
        salary_min_lakhs=data.get("salary_min_lakhs"),
        remote_only=bool(data.get("remote_only", False)),
        quick_apply_only=bool(data.get("quick_apply_only", True)),
        sort=str(data.get("sort", "freshness")),
        max_job_age_days=data.get("max_job_age_days"),
        max_pages=int(data.get("max_pages", 1)),
        search_urls=[str(u) for u in data.get("search_urls") or []],
    )


def _hirist_filters(data: dict[str, Any]) -> HiristFiltersConfig:
    kw = data.get("keywords", [])
    urls = data.get("search_urls", [])
    cities = data.get("cities")
    return HiristFiltersConfig(
        search_urls=list(urls) if isinstance(urls, list) else [str(urls)] if urls else [],
        keywords=list(kw) if isinstance(kw, list) else [str(kw)] if kw else [],
        cities=list(cities) if isinstance(cities, list) else [],
        experience=str(data.get("experience", "2-5")),
        experience_min=data.get("experience_min"),
        experience_max=data.get("experience_max"),
        max_pages=int(data.get("max_pages", 1)),
    )


def _platform_delays(data: dict[str, Any]) -> PlatformDelaysConfig:
    raw = data if isinstance(data, dict) else {}
    return PlatformDelaysConfig(
        instahyre_ms=int(raw.get("instahyre_ms", 200)),
        instahyre_advance_ms=int(raw.get("instahyre_advance_ms", 200)),
        hirist_step_ms=int(raw.get("hirist_step_ms", 300)),
        naukri_chatbot_step_ms=int(raw.get("naukri_chatbot_step_ms", 400)),
        naukri_chip_poll_ms=int(raw.get("naukri_chip_poll_ms", 120)),
    )


def _str_str_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _opt_int(value: Any) -> int | None:
    """int(value), or None for an unset/blank config value."""
    if value is None or str(value).strip() == "":
        return None
    return int(value)


def _instahyre_filters(data: dict[str, Any]) -> InstahyreFiltersConfig:
    urls = data.get("search_urls", [])
    raw_feeds = data.get("feeds", [])
    feeds = [f for f in raw_feeds if isinstance(f, dict)] if isinstance(raw_feeds, list) else []
    return InstahyreFiltersConfig(
        search_urls=list(urls) if isinstance(urls, list) else [str(urls)] if urls else [],
        feeds=feeds,
        job_functions=list(data.get("job_functions", [])),
        locations=list(data.get("locations", [])),
        experience_years=data.get("experience_years"),
        experience_min=_opt_int(data.get("experience_min")),
        experience_max=_opt_int(data.get("experience_max")),
        max_pages=int(data.get("max_pages", 10)),
        company_size=str(data.get("company_size", "All")),
        default_skills=str(data.get("default_skills", "")),
        job_function_aliases=_str_str_map(data.get("job_function_aliases")),
        skill_chip_values=_str_str_map(data.get("skill_chip_values")),
        skill_type_queries=_str_str_map(data.get("skill_type_queries")),
    )


def _site_filters(data: dict[str, Any]) -> SiteFiltersConfig:
    return SiteFiltersConfig(
        search_urls=[str(u) for u in data.get("search_urls", [])],
        apply_url=str(data.get("apply_url", "")),
        job_href_pattern=str(data.get("job_href_pattern", "")),
        max_pages=int(data.get("max_pages", 3)),
    )


def _ats_config(data: dict[str, Any]) -> AtsConfig:
    default = AtsConfig()

    def strings(key: str, fallback: list[str]) -> list[str]:
        value = data.get(key)
        return [str(v) for v in value] if isinstance(value, list) else list(fallback)

    return AtsConfig(
        sources=[s.lower() for s in strings("sources", default.sources)],
        companies=strings("companies", []),
        remote_only=bool(data.get("remote_only", default.remote_only)),
        keep_locations=strings("keep_locations", []),
        skip_locations=strings("skip_locations", []),
        max_age_days=int(data.get("max_age_days", default.max_age_days)),
        max_new_probes=int(data.get("max_new_probes", default.max_new_probes)),
        max_candidates=int(data.get("max_candidates", default.max_candidates)),
        himalayas_pages=int(data.get("himalayas_pages", default.himalayas_pages)),
        greenhouse_queries=strings("greenhouse_queries", default.greenhouse_queries),
        greenhouse_countries=strings("greenhouse_countries", default.greenhouse_countries),
        greenhouse_pages=max(1, int(data.get("greenhouse_pages", default.greenhouse_pages))),
        expected_salary=str(data.get("expected_salary") or ""),
        work_authorized_countries=strings("work_authorized_countries", []),
        hn_email=bool(data.get("hn_email", default.hn_email)),
        hn_email_daily_limit=int(data.get("hn_email_daily_limit", default.hn_email_daily_limit)),
        claude_fit_check=bool(data.get("claude_fit_check", default.claude_fit_check)),
        fit_check_model=str(data.get("fit_check_model") or default.fit_check_model),
        fit_check_batch_size=max(1, int(data.get("fit_check_batch_size", default.fit_check_batch_size))),
        gmail_app_password=str(data.get("gmail_app_password") or "").replace(" ", "").strip(),
    )


def _sites_config(raw: dict[str, Any]) -> dict[str, PlatformConfig]:
    from .sites.registry import SITE_KEYS

    sites_raw = _section(raw, "sites")
    out: dict[str, PlatformConfig] = {}
    for key in SITE_KEYS:
        section = _section(sites_raw, key)
        out[key] = PlatformConfig(
            enabled=bool(section.get("enabled", False)),
            cookies_file=str(section.get("cookies_file", f"cookies.{key}.json")),
            filters=_site_filters(_section(section, "filters") or section),
        )
    return out


def _platform_config(
    raw: dict[str, Any],
    key: str,
    *,
    default_cookies: str,
    filter_fn,
    enabled_default: bool = True,
) -> PlatformConfig:
    section = _section(raw, key)
    if not section:
        return PlatformConfig(enabled=False, cookies_file=default_cookies, filters=filter_fn({}))
    return PlatformConfig(
        enabled=bool(section.get("enabled", enabled_default)),
        cookies_file=str(section.get("cookies_file", default_cookies)),
        filters=filter_fn(_section(section, "filters") or section),
    )


def _profile_config(data: dict[str, Any]) -> ProfileConfig:
    return ProfileConfig(
        headline=str(data.get("headline", "")),
        years_experience=_years(data.get("years_experience", 0)),
        core_skills=list(data.get("core_skills", [])),
        skill_weights={str(k): float(v) for k, v in (data.get("skill_weights") or {}).items()},
        target_roles=list(data.get("target_roles", [])),
        locations=list(data.get("locations", [])),
        skip_companies=list(data.get("skip_companies", [])),
        skip_role_keywords=list(data.get("skip_role_keywords", [])),
        keep_role_keywords=list(data.get("keep_role_keywords", [])),
        skip_role_patterns=list(data.get("skip_role_patterns", [])),
        require_role_keywords=list(data.get("require_role_keywords", [])),
        skip_no_experience_skills=list(data.get("skip_no_experience_skills", [])),
        block_role_keywords=list(data.get("block_role_keywords", [])),
        block_role_patterns=list(data.get("block_role_patterns", [])),
    )


def _compensation_config(data: dict[str, Any]) -> CompensationConfig:
    return CompensationConfig(
        current_ctc_lpa=float(data.get("current_ctc_lpa", 0)),
        current_fixed_lpa=float(data.get("current_fixed_lpa", 0)),
        current_variable_lpa=float(data.get("current_variable_lpa", 0)),
        current_esops_lpa=float(data.get("current_esops_lpa", 0)),
        expected_ctc_lpa=float(data.get("expected_ctc_lpa", 0)),
        fx_to_inr={
            **_default_fx_to_inr(),
            **{str(k).upper(): float(v) for k, v in (data.get("fx_to_inr") or {}).items()},
        },
        market_pay={
            **_default_market_pay(),
            **{str(k).upper(): float(v) for k, v in (data.get("market_pay") or {}).items()},
        },
        ppp={**_default_ppp(), **{str(k).upper(): float(v) for k, v in (data.get("ppp") or {}).items()}},
        remote_foreign=_remote_foreign_config(data.get("remote_foreign") or {}),
        abroad_floors=(
            {str(k).upper(): float(v) for k, v in data["abroad_floors"].items()}
            if isinstance(data.get("abroad_floors"), dict)
            else _default_abroad_floors()
        ),
    )


def _remote_foreign_config(data: dict[str, Any]) -> RemoteForeignPayConfig:
    d = RemoteForeignPayConfig()
    return RemoteForeignPayConfig(
        currency=str(data.get("currency", d.currency)).upper(),
        floor=float(data.get("floor", d.floor)),
        expected_min=float(data.get("expected_min", d.expected_min)),
        expected_max=float(data.get("expected_max", d.expected_max)),
        hourly_expected=float(data.get("hourly_expected", d.hourly_expected)),
    )


def _cover_letter_config(data: dict[str, Any]) -> CoverLetterConfig:
    return CoverLetterConfig(
        mode=str(data.get("mode", "dynamic")),
        include_ctc=bool(data.get("include_ctc", True)),
        max_words=int(data.get("max_words", 200)),
        reference_path=str(data.get("reference_path", "profile/cover_letter_reference.txt")),
    )


def _address_config(data: dict[str, Any]) -> AddressConfig:
    return AddressConfig(
        line1=str(data.get("line1", "")),
        city=str(data.get("city", "")),
        state=str(data.get("state", "")),
        postal_code=str(data.get("postal_code", "")),
        country=str(data.get("country", "")),
    )


def _years(value: Any) -> float:
    """4.5 stays 4.5; 4.0 becomes 4 so it prints without a decimal."""
    years = float(value)
    return int(years) if years.is_integer() else years


def _llm_config(data: dict[str, Any]) -> LLMConfig:
    return LLMConfig(
        provider=str(data.get("provider", "ollama")).strip().lower(),
        enabled=bool(data.get("enabled", False)),
        base_url=str(data.get("base_url", "http://127.0.0.1:11434")).strip(),
        model=str(data.get("model", "job-answers")),
        verifier_model=str(data.get("verifier_model", "job-verify")),
        verifier_enabled=bool(data.get("verifier_enabled", True)),
        pending_model=str(data.get("pending_model", "")),
        pending_min_confidence=float(data.get("pending_min_confidence", 0.8)),
        pending_batch_size=max(1, int(data.get("pending_batch_size", 20))),
        temperature=float(data.get("temperature", 0.05)),
        max_tokens=int(data.get("max_tokens", 256)),
        keep_alive=str(data.get("keep_alive", "30m")),
        max_concurrency=int(data.get("max_concurrency", 2)),
        auto_save=bool(data.get("auto_save", True)),
        auto_answer_pending=bool(data.get("auto_answer_pending", True)),
        retry_pending_jobs=bool(data.get("retry_pending_jobs", True)),
        prompt_pending_questions=bool(data.get("prompt_pending_questions", False)),
        min_confidence=float(data.get("min_confidence", 0.92)),
        min_confidence_rag_agree=float(data.get("min_confidence_rag_agree", 0.88)),
        vector_agree_score=float(data.get("vector_agree_score", 0.80)),
        min_confidence_new_experience=float(data.get("min_confidence_new_experience", 0.96)),
        min_confidence_persist=float(data.get("min_confidence_persist", 0.98)),
        plain_text_confidence=float(data.get("plain_text_confidence", 0.35)),
        uncorroborated_confidence_cap=float(data.get("uncorroborated_confidence_cap", 0.6)),
        rag_agree_input_types=list(
            data.get(
                "rag_agree_input_types",
                [
                    "single_choice",
                    "yes_no_checkbox",
                    "ctc_numeric",
                    "years_numeric",
                    "number",
                    "pincode",
                    "date",
                ],
            )
        ),
        use_faiss_memory=bool(data.get("use_faiss_memory", True)),
        rag_top_k=int(data.get("rag_top_k", 3)),
        rag_min_score=float(data.get("rag_min_score", 0.5)),
        vector_auto_answer_score=float(data.get("vector_auto_answer_score", 0.92)),
        embeddings_model=str(data.get("embeddings_model", "sentence-transformers/all-MiniLM-L6-v2")),
        faiss_index_dir=str(data.get("faiss_index_dir", "data/faiss")),
    )


def _whatsapp_config(data: dict[str, Any]) -> WhatsAppConfig:
    return WhatsAppConfig(
        enabled=bool(data.get("enabled", False)),
        mode=str(data.get("mode", "inline")).strip().lower(),
        phone=re.sub(r"\D", "", str(data.get("phone", ""))),
        profile_dir=str(data.get("profile_dir", "data/whatsapp_profile")),
        headless=bool(data.get("headless", False)),
        reply_timeout_seconds=int(data.get("reply_timeout_seconds", 900)),
        poll_interval_seconds=int(data.get("poll_interval_seconds", 5)),
        login_timeout_seconds=int(data.get("login_timeout_seconds", 180)),
        listen_idle_seconds=int(data.get("listen_idle_seconds", 20)),
        skip_keyword=str(data.get("skip_keyword", "skip")),
        drop_keyword=str(data.get("drop_keyword", "drop")),
        ignore_keyword=str(data.get("ignore_keyword", "ignore")),
    )


def _telegram_config(data: dict[str, Any]) -> TelegramConfig:
    return TelegramConfig(
        enabled=bool(data.get("enabled", False)),
        mode=str(data.get("mode", "inline")).strip().lower(),
        bot_token=str(data.get("bot_token", "")).strip(),
        chat_id=str(data.get("chat_id", "")).strip(),
        reply_timeout_seconds=int(data.get("reply_timeout_seconds", 900)),
        listen_idle_seconds=int(data.get("listen_idle_seconds", 20)),
        skip_keyword=str(data.get("skip_keyword", "skip")),
        drop_keyword=str(data.get("drop_keyword", "drop")),
        ignore_keyword=str(data.get("ignore_keyword", "ignore")),
        pending_keyword=str(data.get("pending_keyword", "pending")),
    )


def load_config(path: Path) -> AppConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid config file: {path}")

    base_dir = path.parent.resolve()
    user = _section(raw, "user")
    resume = _section(raw, "resume")
    application = _section(raw, "application")
    browser = _section(raw, "browser")
    auth = _section(raw, "auth")
    state = _section(raw, "state")
    address = _address_config(_section(raw, "address"))
    profile = _profile_config(_section(raw, "profile"))
    compensation = _compensation_config(_section(raw, "compensation"))
    cover_letter = _cover_letter_config(_section(raw, "cover_letter"))
    llm = _llm_config(_section(raw, "llm"))
    whatsapp = _whatsapp_config(_section(raw, "whatsapp"))
    telegram = _telegram_config(_section(raw, "telegram"))
    paths_raw = _section(raw, "paths")
    answers_raw = _section(raw, "answers")
    paths = PathsConfig(
        application_facts=str(paths_raw.get("application_facts", "profile/application_facts.yaml")),
        user_memory=str(paths_raw.get("user_memory", "data/user_memory.json")),
        pending_questions=str(paths_raw.get("pending_questions", "data/pending_questions.json")),
        naukri_resume_sync=str(paths_raw.get("naukri_resume_sync", "data/naukri_resume_sync.json")),
        hirist_resume_sync=str(paths_raw.get("hirist_resume_sync", "data/hirist_resume_sync.json")),
        memory_corrections=str(paths_raw.get("memory_corrections", "data/memory_corrections.json")),
    )
    answers_policy = AnswersPolicyConfig(
        notice_join_threshold_days=int(answers_raw.get("notice_join_threshold_days", 15)),
        default_year_chip_options=list(
            answers_raw.get(
                "default_year_chip_options",
                ["No experience", "<6 years", "6-8 years", "8+ years"],
            )
        ),
    )

    # Legacy flat config (wellfound-only)
    if "wellfound" not in raw and "cookies" in raw:
        legacy_cookies = str(_section(raw, "cookies").get("file", "cookies.json"))
        wellfound = PlatformConfig(
            enabled=True,
            cookies_file=legacy_cookies,
            filters=_wellfound_filters(_section(raw, "filters")),
        )
        naukri = _platform_config(
            raw, "naukri", default_cookies="cookies.naukri.json", filter_fn=_naukri_filters, enabled_default=False
        )
        hirist = _platform_config(
            raw, "hirist", default_cookies="cookies.hirist.json", filter_fn=_hirist_filters, enabled_default=False
        )
        instahyre = _platform_config(
            raw,
            "instahyre",
            default_cookies="cookies.instahyre.json",
            filter_fn=_instahyre_filters,
            enabled_default=False,
        )
    else:
        wellfound = _platform_config(
            raw, "wellfound", default_cookies="cookies.wellfound.json", filter_fn=_wellfound_filters
        )
        naukri = _platform_config(raw, "naukri", default_cookies="cookies.naukri.json", filter_fn=_naukri_filters)
        hirist = _platform_config(raw, "hirist", default_cookies="cookies.hirist.json", filter_fn=_hirist_filters)
        instahyre = _platform_config(
            raw, "instahyre", default_cookies="cookies.instahyre.json", filter_fn=_instahyre_filters
        )

    config = AppConfig(
        user=_user_config(user),
        resume=ResumeConfig(
            path=str(resume.get("path", "resume.pdf")),
            sync_to_wellfound=bool(resume.get("sync_to_wellfound", False)),
            sync_to_naukri=bool(resume.get("sync_to_naukri", True)),
            naukri_sync_interval_minutes=int(resume.get("naukri_sync_interval_minutes", 30)),
            sync_to_hirist=bool(resume.get("sync_to_hirist", True)),
            hirist_sync_interval_minutes=int(resume.get("hirist_sync_interval_minutes", 30)),
        ),
        profile=profile,
        compensation=compensation,
        cover_letter=cover_letter,
        cover_note=str(raw.get("cover_note", "")).strip(),
        wellfound=wellfound,
        naukri=naukri,
        hirist=hirist,
        instahyre=instahyre,
        address=address,
        llm=llm,
        whatsapp=whatsapp,
        telegram=telegram,
        application=ApplicationConfig(
            jobs_per_platform=int(application.get("jobs_per_platform", 0)),
            max_jobs_per_run=int(application.get("max_jobs_per_run", application.get("jobs_per_platform", 0))),
            require_review=bool(application.get("require_review", False)),
            min_jd_score=float(application.get("min_jd_score", 0.0)),
            review_dir=str(application.get("review_dir", "data/review")),
            delay_seconds_min=int(application.get("delay_seconds_min", 2)),
            delay_seconds_max=int(application.get("delay_seconds_max", 6)),
            daily_cap_per_platform=int(application.get("daily_cap_per_platform", 300)),
            daily_caps={str(k): int(v) for k, v in (application.get("daily_caps") or {}).items()},
            break_every_n_jobs=int(application.get("break_every_n_jobs", 40)),
            break_seconds_min=int(application.get("break_seconds_min", 30)),
            break_seconds_max=int(application.get("break_seconds_max", 90)),
            apply_workers=int(application.get("apply_workers", 10)),
            naukri_apply_workers=int(application.get("naukri_apply_workers", 10)),
            hirist_apply_workers=int(application.get("hirist_apply_workers", 10)),
            instahyre_apply_workers=int(application.get("instahyre_apply_workers", 5)),
            parallel_platforms=bool(application.get("parallel_platforms", False)),
            max_parallel_platforms=max(1, int(application.get("max_parallel_platforms", 6))),
            dry_run=bool(application.get("dry_run", False)),
            skip_location_blocked=bool(application.get("skip_location_blocked", True)),
            skip_ineligible_salary=bool(application.get("skip_ineligible_salary", True)),
            min_inr_salary_lpa=float(application.get("min_inr_salary_lpa", 25)),
            apply_retries=int(application.get("apply_retries", 1)),
            retry_backoff_ms=int(application.get("retry_backoff_ms", 1500)),
            interactive_questions=bool(application.get("interactive_questions", True)),
            confirm_new_answers=bool(application.get("confirm_new_answers", True)),
            rag_answer_questions=bool(application.get("rag_answer_questions", True)),
            one_job_per_company=bool(application.get("one_job_per_company", True)),
            company_max_per_platform=max(1, int(application.get("company_max_per_platform", 1))),
            company_window_days=max(1, int(application.get("company_window_days", 30))),
            company_max_per_window=int(application.get("company_max_per_window", 10)),
            company_max_per_day=max(1, int(application.get("company_max_per_day", 2))),
            enrich_workers=int(application.get("enrich_workers", 4)),
            pipeline_apply=bool(application.get("pipeline_apply", True)),
            platform_delays=_platform_delays(application.get("platform_delays", {})),
        ),
        browser=BrowserConfig(
            headless=bool(browser.get("headless", False)),
            slow_mo_ms=int(browser.get("slow_mo_ms", 100)),
            use_chrome_profile=bool(browser.get("use_chrome_profile", True)),
            chrome_user_data_dir=str(browser.get("chrome_user_data_dir", "")),
            chrome_profile_name=str(browser.get("chrome_profile_name", "Default")),
            chrome_channel=str(browser.get("chrome_channel", "chrome")),
            start_minimized=bool(browser.get("start_minimized", False)),
        ),
        auth=AuthConfig(
            method=str(auth.get("method", "browser")),
            sessions_dir=str(auth.get("sessions_dir", "data/sessions")),
            login_timeout_seconds=int(auth.get("login_timeout_seconds", 300)),
        ),
        state=StateConfig(
            applied_jobs_file=str(state.get("applied_jobs_file", "data/applied_jobs.json")),
            log_file=str(state.get("log_file", "data/run.log")),
            purge_enabled=bool(state.get("purge_enabled", True)),
            purge_interval_days=int(state.get("purge_interval_days", 7)),
        ),
        paths=paths,
        answers=answers_policy,
        sites=_sites_config(raw),
        ats=_ats_config(_section(raw, "ats")),
    )
    # Set base_dir explicitly
    config.base_dir = base_dir

    # Merge the user's persisted drop-keyword blocklist (e.g. added by replying
    # "drop <keyword>" over Telegram) into the role-skip keywords so every future
    # run filters those titles out, exactly like config-defined skip_role_keywords.
    from .drop_keywords import load_drop_keywords

    extra_skip = load_drop_keywords(config)
    if extra_skip:
        existing = {k.strip().lower() for k in config.profile.skip_role_keywords}
        config.profile.skip_role_keywords.extend(k for k in extra_skip if k.lower() not in existing)
    return config
