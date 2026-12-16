from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import HumanMessage, SystemMessage

from .claude_chat import ClaudeChat
from .claude_context import ACCURACY_RULES, full_dossier
from .config import AppConfig
from .memory import load_memory
from .profile_data import build_resume_context, load_resume_facts
from .question_groups import classify_question
from .rag_answers import load_application_facts

logger = logging.getLogger("job_apply")

_QUOTE_WRAP = re.compile(r'^["\'](.+)["\']$', re.S)

# Every piece of prose the app writes (cover letters, notes, "why you" answers) uses this.
HUMAN_VOICE = (
    "Write it the way the candidate would type it themselves, not like AI. Plain everyday words, "
    "mixed sentence lengths, contractions where natural (I'm, I've, didn't). Be concrete: name the "
    "actual system, stack, problem or number from the profile instead of adjectives. Never use stock "
    "phrases such as passionate, thrilled, excited to, leverage, delve, robust, seamless, "
    "cutting-edge, dynamic, synergy, 'I am confident', 'I believe I would be a great fit', "
    "'aligns with', 'in today's fast-paced'. No em dashes, no semicolons, no rhetorical questions, "
    "no lists of three adjectives, no summary sentence at the end. Do not repeat the question. "
    "A slightly informal, direct tone is good."
)
_EM_DASH_RE = re.compile(r"\s*—\s*|\s+–\s+")  # an en dash in "2–5 years" stays
_SMART_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


def humanize(text: str) -> str:
    """Remove the punctuation that marks text as machine-written; keeps line breaks and **bold**."""
    text = (text or "").translate(_SMART_QUOTES)
    return _EM_DASH_RE.sub(", ", text)


# Phrases that give text away as machine-written. Small local models use them despite the prompt.
_AI_PHRASE_RE = re.compile(
    r"\b(align(?:s|ed|ing)?(?: well| perfectly| closely)? with|excited|thrilled|passionate|eager to"
    r"|leverag\w*|delve\w*|robust|seamless\w*|cutting[- ]edge|synerg\w*|fast[- ]paced|track record"
    r"|spearhead\w*|testament|furthermore|moreover|i am confident|great fit|perfect fit|invaluable"
    r"|innovati(?:on|ve)|dynamic|unique opportunity|make a meaningful impact|deeply resonates?|resonates?)\b",
    re.I,
)


def ai_phrases(text: str) -> list[str]:
    """The machine-sounding phrases in a text, lower-cased, in order, no repeats."""
    return list(dict.fromkeys(m.group(0).lower() for m in _AI_PHRASE_RE.finditer(text or "")))


# "Here's the rewritten version:" and the like, which small models put before the text.
_PREAMBLE_RE = re.compile(
    r"\A\s*(?:(?:sure|okay|ok)\b[,.!]?\s*)?(?:(?:here(?:'s| is)|below is)\b[^\n:]*|rewritten(?: text| version)?):\s*",
    re.I,
)


def polish(model: Any, config: Any, text: str, *, company: str = "") -> str:
    """One rewrite when ``text`` still sounds machine-written; the original if that fails."""

    def stock(value: str) -> list[str]:
        return [p for p in ai_phrases(value) if p not in company.lower()]  # "Dynamic Yield" is a name

    found = stock(text)
    if not found or model is None:
        return text
    system = SystemMessage(
        content=(
            "Rewrite the text below so it sounds like a person wrote it quickly and honestly. Keep every "
            "fact, name and number, the same length or shorter, and the same formatting (line breaks, "
            f"**bold**). Do not add facts. Remove these phrases entirely: {', '.join(found)}.\n{HUMAN_VOICE}\n"
            "Return only the rewritten text."
        )
    )
    try:
        with _ollama_gate(config):
            reply = model.invoke([system, HumanMessage(content=text)])
    except Exception as exc:
        logger.debug("Rewrite for human voice failed: %s", exc)
        return text
    raw = _PREAMBLE_RE.sub("", str(getattr(reply, "content", "") or "").strip())
    out = humanize(_sanitize_cover_letter(_QUOTE_WRAP.sub(r"\1", raw.strip())))
    if not out or len(stock(out)) >= len(found):
        return text
    logger.info("Rewrote text to drop machine-sounding phrases: %s", ", ".join(found))
    return out


# Strip emoji / pictographic characters that occasionally leak into letters.
_EMOJI_RE = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff\U00002190-\U000021ff\U00002b00-\U00002bff\ufe0f]"
)
# Leading list markers (bullets, dashes, asterisks, numbered) at line start.
_LIST_MARKER_RE = re.compile(r"^\s*(?:[•\-\*\u2022\u25cf\u25aa\u2023\u2043\u2219]|\d+[.)])\s+")


def _verified_degree_phrase(edu: dict[str, Any]) -> str:
    """Short, true degree label for substitution (from application_facts.education)."""
    highest = str(edu.get("highest", "") or "").strip()
    if highest:
        head = re.split(r"\s+in\s+|,", highest, maxsplit=1)[0].strip()
        if head:
            return head
    if edu.get("has_masters"):
        return "Master's degree"
    if edu.get("has_bachelors"):
        return "Bachelor's degree"
    return "degree"


# Credential terms the model sometimes invents. Matches PhD / Ph.D. / Ph D /
# doctorate(s); the adjective "doctoral" is handled separately so "doctoral
# research" collapses to "research" rather than an awkward degree noun. No trailing
# \b so an abbreviation dot in "Ph.D." is consumed rather than left dangling.
_PHD_TERM_RE = re.compile(r"\b(?:ph\.?\s?d\.?s?|doctorates?|doctoral degrees?)", re.I)
_DOCTORAL_ADJ_RE = re.compile(r"\bdoctoral\b\s*", re.I)
_MBA_TERM_RE = re.compile(r"\bM\.?\s?B\.?\s?A\.?s?\b")


def _fix_article_before(text: str, phrase: str) -> str:
    """Repair a/an agreement for an inserted ``phrase`` (preserving capitalization)."""
    art = "an" if phrase[:1].lower() in "aeiou" else "a"
    return re.sub(
        r"\b([Aa]n?)\s+" + re.escape(phrase),
        lambda m: (art.capitalize() if m.group(1)[0].isupper() else art) + " " + phrase,
        text,
    )


def _scrub_unearned_credentials(text: str, config: AppConfig) -> str:
    """Deterministically rewrite degree claims the candidate does NOT hold.

    The LLM occasionally inflates the candidate's real qualification into a PhD/
    doctorate (or MBA) when a JD/company emphasises research — a hallucination that
    never appears in the profile. This guard is profile-grounded and does not depend
    on the model: it is driven by ``application_facts.education`` flags and replaces
    any forbidden credential with the candidate's verified highest degree.
    """
    if not text:
        return text
    try:
        facts = load_application_facts(config)
        edu = facts.get("education")
    except Exception:
        edu = None
    if not isinstance(edu, dict):
        return text

    degree = _verified_degree_phrase(edu)
    out = text
    if not edu.get("has_phd", False):
        out = _DOCTORAL_ADJ_RE.sub("", out)
        out = _PHD_TERM_RE.sub(degree, out)
    if not edu.get("has_mba", False):
        out = _MBA_TERM_RE.sub(degree, out)
    if out != text:
        out = _fix_article_before(out, degree)
        out = re.sub(r"[ \t]{2,}", " ", out)
    return out


# Tools a hiring post names that the model may claim as the candidate's own.
_TECH_VOCAB = (
    "go",
    "golang",
    "rust",
    "c++",
    "c#",
    ".net",
    "ruby",
    "rails",
    "php",
    "laravel",
    "scala",
    "kotlin",
    "swift",
    "elixir",
    "erlang",
    "haskell",
    "clojure",
    "typescript",
    "react",
    "next.js",
    "vue",
    "angular",
    "svelte",
    "graphql",
    "terraform",
    "ansible",
    "snowflake",
    "bigquery",
    "databricks",
    "spark",
    "airflow",
    "dbt",
    "elasticsearch",
    "cassandra",
    "dynamodb",
    "rabbitmq",
    "gcp",
    "azure",
    "flink",
    "pinecone",
    "weaviate",
    "milvus",
    "qdrant",
    "vllm",
    "llama",
    "mistral",
    "cuda",
    "jax",
    "scikit-learn",
    "pandas",
    "numpy",
    "webrtc",
    "unity",
    "flutter",
    "react native",
    "ios",
    "android",
    "solidity",
    "grpc",
    "temporal",
)


def _drop_unearned_tech(text: str, config: AppConfig) -> str:
    """Remove sentences naming a tool that is absent from the candidate profile.

    The post lists its own stack; the model sometimes writes it up as the candidate's
    experience. Profile-grounded and independent of the model.
    """
    if not text:
        return text
    try:
        profile = _build_application_context(config).lower()
    except Exception:
        return text

    def known(term: str) -> bool:
        return re.search(r"(?<![\w+#.])" + re.escape(term) + r"(?![\w+#])", profile) is not None

    unknown = [t for t in _TECH_VOCAB if not known(t)]
    if not unknown:
        return text
    bad = re.compile(r"(?<![\w+#.])(?:" + "|".join(re.escape(t) for t in unknown) + r")(?![\w+#])", re.I)
    kept: list[str] = []
    for para in text.split("\n"):
        sentences = re.split(r"(?<=[.!?])\s+", para)
        kept.append(" ".join(x for x in sentences if not bad.search(x)))
    out = "\n".join(kept)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _sanitize_cover_letter(text: str) -> str:
    """Force LLM cover-letter output into clean prose.

    The reference letter and some models produce emoji headers, bullet lists, and
    resume-style section labels. Strip those so the result reads like a letter.
    """
    text = _EMOJI_RE.sub("", text)
    out_lines: list[str] = []
    for raw_line in text.splitlines():
        line = _LIST_MARKER_RE.sub("", raw_line).strip()
        out_lines.append(line)
    text = "\n".join(out_lines)
    # Collapse 3+ blank lines down to a single blank line between paragraphs.
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Drop stray spaces left by removed emojis.
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


# Short answering rules for the small local model; a hosted model gets ACCURACY_RULES.
LOCAL_RULES = """
=== RULES ===
- Location, relocation, onsite, hybrid or work-from-office in a city: Yes when the city is in
  preferred_locations, or preferred_locations says Anywhere, and willing_to_relocate is Yes.
- "Are you currently located / residing / living in X": Yes only when X is current_location.
- f2f_interview_available covers only in-person, walk-in or office interview rounds. Virtual,
  online, video or phone rounds, coding tests and technical discussions follow interview_available.
- "Immediate joiner" or "join immediately": Yes when notice_period_days is 0.
- Full-time or permanent role: Yes.
- Years for one skill: the "Years per skill" value when listed. A skill not listed there but named
  in Technical skills or a role's highlights: the years of the roles that show it, never 0
  (AI and LLM tools at most the genai value). 0 only when the profile never mentions it.
- Several skills in one years question: the smallest of their values.
- Current or previous employer: the first role under Work experience.
=== END ===
""".strip()


# Floor on how many top vector matches are surfaced to the LLM for answer
# generation. Even when rag_top_k is configured lower, the LLM should see at
# least this many similar prior Q/A pairs so it has enough context to adapt.
_MIN_RAG_FOR_LLM = 5
_FAISS_STORE_NAME = "user_memory_qa"
_FAISS_CACHE: dict[str, tuple[float, Any]] = {}
_OLLAMA_LOCK = threading.Lock()  # legacy single-flight (kept for any direct users)
_OLLAMA_GATES: dict[int, threading.BoundedSemaphore] = {}
_OLLAMA_GATES_LOCK = threading.Lock()
_PROFILE_CTX_CACHE: dict[str, tuple[tuple[float, ...], str]] = {}


def _ollama_gate(config: AppConfig) -> threading.BoundedSemaphore:
    """Bounded concurrency for local Ollama calls.

    Weights are loaded once and shared across concurrent requests, so allowing a
    couple of in-flight calls overlaps inference and noticeably improves
    throughput when several apply-workers hit the LLM at once. Sized from
    ``llm.max_concurrency``; drop it to 1 if a long run shows RAM pressure.
    """
    n = max(1, int(getattr(config.llm, "max_concurrency", 1) or 1))
    with _OLLAMA_GATES_LOCK:
        gate = _OLLAMA_GATES.get(n)
        if gate is None:
            gate = threading.BoundedSemaphore(n)
            _OLLAMA_GATES[n] = gate
        return gate


def unload_ollama_model(config: AppConfig, model_name: str) -> bool:
    """Remove a model from Ollama memory (no-op if not loaded)."""
    name = (model_name or "").strip()
    if not name:
        return False
    base_url = (config.llm.base_url or "http://127.0.0.1:11434").rstrip("/")
    for endpoint, payload in (
        ("/api/stop", {"model": name}),
        ("/api/generate", {"model": name, "keep_alive": 0}),
    ):
        try:
            req = urllib.request.Request(
                f"{base_url}{endpoint}",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
            logger.info("Unloaded Ollama model: %s", name)
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            logger.debug("Ollama unload %s via %s: %s", name, endpoint, exc)
        except Exception as exc:
            logger.debug("Ollama unload %s via %s: %s", name, endpoint, exc)
    return False


def ensure_verifier_unloaded(config: AppConfig) -> None:
    """When verifier is disabled, free VRAM by unloading the verifier model."""
    llm = config.llm
    if llm.verifier_enabled or not llm.verifier_model:
        return
    unload_ollama_model(config, llm.verifier_model)


@dataclass
class SimilarAnswer:
    question: str
    answer: str
    score: float  # higher = more similar


@dataclass
class LLMDecision:
    answer: str
    confidence: float
    canonical: str | None = None
    # True only when the separate verifier model actually inspected this answer
    # (high-risk field + verifier enabled) and approved it — an independent
    # corroboration signal, distinct from the model's self-reported confidence.
    verified: bool = False


def _strip_llm_text(text: str) -> str:
    answer = (text or "").strip()
    m = _QUOTE_WRAP.match(answer)
    if m:
        answer = m.group(1).strip()
    answer = re.sub(r"^(answer|response)\s*:\s*", "", answer, flags=re.I).strip()
    return answer


def _field_instructions(field: dict[str, Any]) -> str:
    from .application_questions import enrich_field_for_llm, is_numeric_ctc_question

    field = enrich_field_for_llm(field)
    kind = str(field.get("kind", "text"))
    input_type = str(field.get("input_type", kind))
    label = str(field.get("label", ""))
    placeholder = str(field.get("placeholder", "")).strip()
    platform = str(field.get("platform", "")).strip()
    options = [str(o).strip() for o in field.get("options", []) if str(o).strip()]

    lines: list[str] = [
        "=== FORM FIELD (match answer format to this) ===",
        f"Control kind: {kind}",
        f"Expected value type: {input_type}",
    ]
    if platform:
        lines.append(f"Platform: {platform}")
    if placeholder:
        lines.append(f"Input placeholder: {placeholder}")
    if field.get("hasVisibleInput"):
        lines.append("UI: free-text input box (not chips/radio)")
    if field.get("hasDobInput"):
        lines.append("UI: date-of-birth triplet (DD/MM/YYYY)")

    if input_type == "pincode":
        lines.append("Reply with postal pincode digits only (e.g. 560001). No Yes/No.")
    elif input_type == "location":
        lines.append(
            "Reply with a city or location name only (e.g. Bengaluru). "
            "Never reply with a number, Yes/No, or years of experience."
        )
    elif input_type == "ctc_numeric" or is_numeric_ctc_question(label):
        if re.search(r"\bexpected\b", label, re.I) and not re.search(r"\bcurrent\b", label, re.I):
            lines.append(
                "Reply with EXPECTED CTC only — a single number in lakhs (e.g. 45). "
                "No currency, breakdown, or current CTC."
            )
        elif re.search(r"\bcurrent\b", label, re.I):
            lines.append(
                "Reply with CURRENT CTC only — a single number in lakhs (e.g. 38). "
                "No currency, breakdown, or expected CTC."
            )
        else:
            lines.append(
                "Reply with CTC as a single number in lakhs only (e.g. 38). No LPA text, breakdown, or sentences."
            )
    elif input_type == "years_numeric":
        platform = str(field.get("platform", "")).lower()
        if platform == "naukri":
            lines.append(
                "Reply with years as a single integer only (e.g. 4 or 0). "
                "No 'years' suffix, units, or sentences. "
                "Use 0 when the candidate has no experience in that exact skill "
                "(see application_facts.skill_years if set)."
            )
        else:
            lines.append(
                "Reply with years of experience as a number (e.g. 5 or 5 years). "
                "Use 0 only if the candidate truly has no experience in that skill. "
                "Do not include salary, CTC, or unrelated details."
            )
    elif input_type == "date":
        lines.append("Reply with date as DD/MM/YYYY (e.g. 15/08/1995).")
    elif input_type == "number":
        lines.append("Reply with a number only — no units or explanation unless the question asks.")
    elif input_type == "single_choice":
        if options:
            lines.append(f"Options (reply with exactly one label): {', '.join(options)}")
            lines.append("Reply with exactly one option label from the list — no extra text.")
            if any(re.search(r"<\s*\d+|\d+\s*[-–]\s*\d+|\d+\s*\+", o) for o in options):
                lines.append(
                    "For year-range chips, canonical should be the candidate's actual years "
                    "(e.g. '5') from profile/resume — not the range label."
                )
        else:
            lines.append("Reply with exactly Yes or No.")
    elif input_type == "multi_choice":
        if options:
            lines.append(f"Options: {', '.join(options)}")
            lines.append("Reply with comma-separated option labels from the list.")
    elif input_type == "yes_no_checkbox" or (kind in ("radio", "checkbox") and not options):
        lines.append("Reply with exactly Yes or No.")
    elif kind in ("input", "textarea", "text", "short_text"):
        lines.append("Reply with a short, direct answer. Use digits only when the field expects a number.")

    if options and input_type not in ("single_choice", "multi_choice"):
        lines.append(f"Available options: {', '.join(options)}")

    if re.search(
        r"\b(associated with|previously employed|employed by|worked (?:at|for)|"
        r"received an offer from|military spouse)\b",
        label,
        re.I,
    ):
        lines.append(
            "Past-employer check: answer Yes ONLY if the company is in the work experience list; "
            "otherwise No. Reply with exactly Yes or No."
        )

    lines.append("=== END FORM FIELD ===")
    return "\n".join(lines)


def _profile_source_mtimes(config: AppConfig) -> tuple[float, ...]:
    base = config.base_dir
    paths = (
        base / "profile" / "resume_facts.yaml",
        base / "profile" / "application_facts.yaml",
    )
    return tuple(p.stat().st_mtime if p.exists() else 0.0 for p in paths)


def clear_profile_context_cache() -> None:
    """Drop cached profile text (call at start of each apply run)."""
    _PROFILE_CTX_CACHE.clear()


def _profile_detail_lines(config: AppConfig, app_facts: dict[str, Any]) -> list[str]:
    """Skill years, education details and career breaks: facts the dict-skipping loop leaves out."""
    lines: list[str] = []
    skill_years = app_facts.get("skill_years")
    if isinstance(skill_years, dict) and skill_years:
        pairs = [
            f"{skill} {years:g}" if isinstance(years, int | float) else f"{skill} {years}"
            for skill, years in skill_years.items()
        ]
        lines += [
            "",
            "Years per skill (exact; 0 = no experience; a skill not listed: judge from the work experience):",
            ", ".join(pairs),
        ]

    education = app_facts.get("education")
    if isinstance(education, dict) and education:
        parts = [f"{key}: {value}" for key, value in education.items() if value not in (None, "")]
        lines += ["", "Education details:", "; ".join(parts)]

    path = config.base_dir / "profile" / "resume_facts.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    breaks = (raw or {}).get("career_break") or []
    if breaks:
        lines += ["", "Career break (NOT work experience; never count it in years):"]
        for item in breaks:
            if isinstance(item, dict):
                note = f" ({item['note']})" if item.get("note") else ""
                lines.append(f"- {item.get('activity', '')}, {item.get('period', '')}{note}")
    return lines


def _build_application_context(config: AppConfig) -> str:
    """Verified candidate profile from resume_facts.yaml + application_facts + compensation."""
    cache_key = f"{config.base_dir.resolve()}|{config.llm.provider}"
    mtimes = _profile_source_mtimes(config)
    cached = _PROFILE_CTX_CACHE.get(cache_key)
    if cached and cached[0] == mtimes:
        return cached[1]

    facts = load_resume_facts(config.base_dir)
    app_facts = load_application_facts(config)
    comp = config.compensation
    total_years = config.profile.years_experience
    if config.llm.provider == "anthropic":
        path = config.base_dir / "profile" / "resume_facts.yaml"
        total_years = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(
            "total_experience_years", total_years
        )

    lines = [
        build_resume_context(facts),
        "",
        "Application facts:",
        f"- Years of experience (profile): {total_years}",
        f"- Current CTC: {comp.current_ctc_lpa:g} LPA "
        f"({comp.current_fixed_lpa:g}L fixed + {comp.current_variable_lpa:g}L variable + "
        f"{comp.current_esops_lpa:g}L ESOPs)",
        f"- Expected CTC: {comp.expected_ctc_lpa:g} LPA",
        f"- LinkedIn: {config.user.linkedin}",
    ]
    if config.user.github:
        lines.append(f"- GitHub: {config.user.github}")

    for key, value in app_facts.items():
        if value in (None, "", []):
            continue
        if isinstance(value, dict):
            # Skip dict-valued facts (e.g. skill_years, education); dumping the
            # raw repr is noise here and they're surfaced via dedicated answers.
            continue
        if isinstance(value, list):
            lines.append(f"- {key}: {', '.join(str(v) for v in value)}")
        else:
            lines.append(f"- {key}: {value}")

    lines.extend(_profile_detail_lines(config, app_facts))
    text = "\n".join(lines)
    if config.llm.provider == "anthropic":
        text = f"{text}\n\n{full_dossier(config)}"
    _PROFILE_CTX_CACHE[cache_key] = (mtimes, text)
    return text


def _memory_entries(config: AppConfig) -> list[tuple[str, str]]:
    data = load_memory(config.base_dir)
    raw_entries = data.get("question_answers", {})
    if not isinstance(raw_entries, dict):
        return []
    out: list[tuple[str, str]] = []
    for raw in raw_entries.values():
        if not isinstance(raw, dict):
            continue
        q = str(raw.get("question", "")).strip()
        a = str(raw.get("answer", "")).strip()
        if q and a:
            out.append((q, a))
    return out


def _faiss_index_path(config: AppConfig) -> Path:
    return config.base_dir / config.llm.faiss_index_dir / _FAISS_STORE_NAME


def _memory_mtime(config: AppConfig) -> float:
    p = config.user_memory_path
    return p.stat().st_mtime if p.exists() else 0.0


def _get_faiss_store(config: AppConfig):
    if not config.llm.use_faiss_memory:
        return None

    try:
        from langchain_community.vectorstores import FAISS
    except Exception as exc:
        logger.debug("FAISS dependencies unavailable, falling back: %s", exc)
        return None

    from .embeddings import get_embeddings

    idx_path = _faiss_index_path(config)
    cache_key = str(idx_path.resolve())
    mtime = _memory_mtime(config)
    cached = _FAISS_CACHE.get(cache_key)
    if cached and cached[0] == mtime:
        return cached[1]

    embeddings = get_embeddings(config.llm.embeddings_model)
    if embeddings is None:
        _FAISS_CACHE[cache_key] = (mtime, None)
        return None

    entries = _memory_entries(config)
    if not entries:
        return None

    texts = [f"Q: {q}\nA: {a}" for q, a in entries]
    metadatas = [{"q": q, "a": a, "gid": classify_question(q)} for q, a in entries]

    store = None
    idx_dir = idx_path.parent
    idx_dir.mkdir(parents=True, exist_ok=True)
    if (idx_path / "index.faiss").exists():
        try:
            loaded = FAISS.load_local(
                str(idx_path),
                embeddings,
                allow_dangerous_deserialization=True,
            )
            if sorted(d.page_content for d in loaded.docstore._dict.values()) == sorted(texts):
                store = loaded
        except Exception as exc:
            logger.debug("Failed loading FAISS index, rebuilding: %s", exc)

    if store is None:
        try:
            store = FAISS.from_texts(texts, embedding=embeddings, metadatas=metadatas)
        except Exception as exc:
            logger.warning("FAISS index build failed, falling back: %s", exc)
            _FAISS_CACHE[cache_key] = (mtime, None)
            return None
        try:
            store.save_local(str(idx_path))
        except Exception as exc:
            logger.debug("Failed saving FAISS index locally: %s", exc)

    _FAISS_CACHE[cache_key] = (mtime, store)
    return store


def _distance_to_similarity(distance: float) -> float:
    return 1.0 / (1.0 + max(float(distance), 0.0))


def rag_example_limit(config: AppConfig) -> int:
    """How many similar past answers to retrieve for one question."""
    return max(config.llm.rag_top_k, _MIN_RAG_FOR_LLM)


def retrieve_similar_answers(
    config: AppConfig,
    question: str,
    *,
    k: int | None = None,
    min_score: float | None = None,
) -> list[SimilarAnswer]:
    """Top-k prior Q/A pairs from user_memory via FAISS similarity_search_with_score.

    Results below ``min_score`` (composite similarity) are dropped. When ``min_score``
    is None, ``config.llm.rag_min_score`` is used; a value of 0.0 disables the cutoff.
    """
    limit = k if k is not None else rag_example_limit(config)
    limit = max(1, limit)
    cutoff = config.llm.rag_min_score if min_score is None else min_score

    store = _get_faiss_store(config)
    if store is not None:
        try:
            results = store.similarity_search_with_score(question, k=limit)
            picked: list[SimilarAnswer] = []
            seen: set[tuple[str, str]] = set()
            for doc, distance in results:
                meta = doc.metadata or {}
                q = str(meta.get("q", "")).strip()
                a = str(meta.get("a", "")).strip()
                if not q or not a:
                    continue
                key = (q.lower(), a.lower())
                if key in seen:
                    continue
                seen.add(key)
                picked.append(
                    SimilarAnswer(
                        question=q,
                        answer=a,
                        score=_composite_similarity_score(question, q, distance),
                    )
                )
            if picked:
                picked.sort(key=lambda x: x.score, reverse=True)
                picked = [item for item in picked if item.score >= cutoff]
                return picked[:limit]
        except Exception as exc:
            logger.debug("FAISS similarity_search failed, fallback to lexical: %s", exc)

    lexical = _lexical_similar_answers(config, question, limit=limit)
    lexical.sort(key=lambda x: x.score, reverse=True)
    lexical = [item for item in lexical if item.score >= cutoff]
    return lexical[:limit]


def _token_set(text: str) -> set[str]:
    q_norm = re.sub(r"\s+", " ", text.strip().lower())
    return {t for t in re.findall(r"[a-z0-9+#./-]+", q_norm) if len(t) > 2}


def _composite_similarity_score(question: str, matched_question: str, distance: float) -> float:
    """Blend embedding distance, question group, and token overlap (group weighted for accuracy)."""
    cosine_sim = _distance_to_similarity(distance)
    current_group = classify_question(question)
    matched_group = classify_question(matched_question)
    group_match = 1.0 if current_group == matched_group else 0.0
    query_tokens = _token_set(question)
    match_tokens = _token_set(matched_question)
    token_overlap = len(query_tokens & match_tokens) / max(len(query_tokens), 1) if query_tokens else 0.0
    return 0.50 * cosine_sim + 0.40 * group_match + 0.10 * token_overlap


def retrieve_best_similar_answer(
    config: AppConfig,
    question: str,
    *,
    require_same_group: bool = True,
) -> SimilarAnswer | None:
    """Best composite-scored prior Q/A for vector top-1 auto-answer."""
    candidates = retrieve_similar_answers(config, question, k=rag_example_limit(config))
    if not candidates:
        return None

    current_group = classify_question(question)
    best: SimilarAnswer | None = None
    for item in candidates:
        if require_same_group and classify_question(item.question) != current_group:
            continue
        if best is None or item.score > best.score:
            best = item
    return best


def _lexical_similar_answers(
    config: AppConfig,
    question: str,
    *,
    limit: int,
) -> list[SimilarAnswer]:
    data = load_memory(config.base_dir)
    entries = data.get("question_answers", {})
    if not isinstance(entries, dict):
        return []

    current_group = classify_question(question)
    q_norm = re.sub(r"\s+", " ", question.strip().lower())
    query_tokens = {t for t in re.findall(r"[a-z0-9+#./-]+", q_norm) if len(t) > 2}

    scored: list[tuple[float, str, str]] = []
    for raw in entries.values():
        if not isinstance(raw, dict):
            continue
        q = str(raw.get("question", "")).strip()
        a = str(raw.get("answer", "")).strip()
        if not q or not a:
            continue

        score = 0.0
        if classify_question(q) == current_group:
            score += 1.0
        q2 = q.lower()
        if q_norm in q2 or q2 in q_norm:
            score += 0.8
        tokens2 = {t for t in re.findall(r"[a-z0-9+#./-]+", q2) if len(t) > 2}
        if query_tokens and tokens2:
            score += 0.4 * (len(query_tokens & tokens2) / len(query_tokens))
        if score <= 0:
            continue
        scored.append((score, q, a))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [SimilarAnswer(question=q, answer=a, score=score) for score, q, a in scored[:limit]]


def _format_free_tier_hints(ctx: Any) -> str:
    """Format deterministic pre-LLM hints so the model can answer in one shot."""
    lines: list[str] = []
    if ctx.config_hint and str(ctx.config_hint).strip():
        lines.append(f"Config/rules answer: {ctx.config_hint.strip()}")
    if ctx.rag_fill and str(ctx.rag_fill).strip():
        lines.append(f"Rule RAG answer: {ctx.rag_fill.strip()}")
    if not lines:
        return ""
    return (
        "\n\n=== PRE-COMPUTED HINTS (from rules/config/memory — use when correct for this field) ===\n"
        + "\n".join(lines)
        + "\nPrefer the highest-confidence hint that matches the field format and profile."
    )


def _format_similar_answers(answers: list[SimilarAnswer]) -> str:
    if not answers:
        return ""
    lines = [f"Top {len(answers)} similar prior answers (RAG similarity search):"]
    for i, item in enumerate(answers, 1):
        lines.append(f"{i}. (similarity={item.score:.3f}) Q: {item.question}")
        lines.append(f"   A: {item.answer}")
    return "\n".join(lines)


def _normalize_llm_answer(answer: str, field: dict[str, Any]) -> str:
    from .answers.chips import _normalize_to_option
    from .answers.compensation import resolve_ctc_numeric_answer
    from .answers.fields import enrich_field_for_llm

    field = enrich_field_for_llm(field)
    text = _strip_llm_text(answer)
    if not text:
        return ""

    kind = str(field.get("kind", "text"))
    input_type = str(field.get("input_type", kind))
    label = str(field.get("label", ""))
    options = [str(o).strip() for o in field.get("options", []) if str(o).strip()]

    if options:
        picked = _normalize_to_option(text, options)
        if picked:
            return picked
        text_l = text.lower()
        for opt in options:
            if opt.lower() in text_l:
                return opt

    if kind == "checkbox":
        if re.search(r"\bno\b", text, re.I):
            return "No"
        if re.search(r"\byes\b", text, re.I):
            return "Yes"

    if kind in ("radio", "checkbox") and not options:
        if re.search(r"\bno\b", text, re.I) and not re.search(r"\byes\b", text, re.I):
            return "No"
        if re.search(r"\byes\b", text, re.I):
            return "Yes"

    if input_type == "ctc_numeric":
        resolved = resolve_ctc_numeric_answer(label, text, None)
        if resolved and re.fullmatch(r"\d+(?:\.\d+)?", resolved):
            return resolved

    if input_type in ("years_numeric", "number"):
        match = re.search(r"(\d+(?:\.\d+)?)", text)
        if match:
            num = match.group(1)
            platform = str(field.get("platform", "")).lower()
            if input_type == "years_numeric" and platform == "naukri":
                return str(int(float(num))) if float(num) == int(float(num)) else num
            if input_type == "years_numeric" and re.search(r"\byears?\b", label, re.I):
                return f"{num} years" if not re.search(r"\byears?\b", text, re.I) else text
            return num

    if input_type == "pincode":
        match = re.search(r"(\d{4,8})", text)
        if match:
            return match.group(1)

    if input_type == "location":
        if re.fullmatch(r"\d+(?:\.\d+)?", text.strip()):
            return ""
        if text.strip().lower() in ("yes", "no"):
            return ""

    if len(text) > 500 and kind in ("input", "text", "textarea"):
        text = text[:497].rsplit(" ", 1)[0] + "..."

    return text


def _parse_llm_json(raw: str) -> tuple[str, float, str | None] | None:
    text = (raw or "").strip()
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    payload = match.group(0) if match else text
    try:
        obj = json.loads(payload)
    except Exception:
        return None
    if not isinstance(obj, dict):
        # A bare 7 or "7" is valid JSON but no reply object: leave it to the plain-text path.
        return None
    answer = _strip_llm_text(str(obj.get("answer", "")))
    canonical = _strip_llm_text(str(obj.get("canonical", ""))) or None
    try:
        confidence = float(obj.get("confidence", 0.0))
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    if not answer:
        return None
    return answer, confidence, canonical


def _chat_model(config: AppConfig, *, num_predict: int | None = None) -> Any | None:
    llm = config.llm
    if not llm.enabled:
        return None
    if llm.provider == "anthropic":
        tokens = num_predict if num_predict is not None else llm.max_tokens
        return ClaudeChat(llm.model, max_tokens=max(tokens, 1024))
    try:
        from langchain_ollama import ChatOllama
    except ImportError:
        logger.warning("langchain-ollama is not installed — pip install langchain-ollama")
        return None
    base_url = (llm.base_url or "http://127.0.0.1:11434").rstrip("/")
    return ChatOllama(
        base_url=base_url,
        model=llm.model or "job-answers",
        temperature=llm.temperature,
        num_predict=num_predict if num_predict is not None else llm.max_tokens,
        keep_alive=llm.keep_alive or "30m",
    )


def _verifier_model(config: AppConfig) -> Any | None:
    llm = config.llm
    if not llm.verifier_enabled or not llm.verifier_model:
        return None
    if llm.provider == "anthropic":
        return ClaudeChat(llm.verifier_model, max_tokens=256)
    try:
        from langchain_ollama import ChatOllama
    except ImportError:
        return None
    base_url = (llm.base_url or "http://127.0.0.1:11434").rstrip("/")
    return ChatOllama(
        base_url=base_url,
        model=llm.verifier_model,
        temperature=0.0,
        num_predict=64,
        keep_alive=llm.keep_alive or "30m",
    )


def verify_llm_answer_detailed(
    config: AppConfig,
    *,
    question: str,
    field: dict[str, Any],
    fill_answer: str,
    profile_excerpt: str = "",
    similar_answers: list[SimilarAnswer] | None = None,
    rag_hint: str | None = None,
) -> tuple[bool, bool]:
    """Independent verifier model. Returns ``(ok, actually_verified)``.

    Runs for EVERY answer (not just high-risk) so it can serve as the required
    second source backing an LLM answer. It checks the proposed answer against the
    candidate profile AND the databank (past answers + rule/RAG hints), so a value
    is approved when it is supported by either.

    ``actually_verified`` is True only when a verifier model genuinely ran and
    approved — that is the corroboration signal. It is False when the verifier is
    disabled/unavailable, which must NOT be treated as backing.
    """
    from .application_questions import enrich_field_for_llm

    field = enrich_field_for_llm(field)

    model = _verifier_model(config)
    if not model:
        return True, False

    # Only past answers from the SAME question group may serve as databank backing.
    # A topically-related answer to a *different* question (e.g. "Are you an ex-TCS
    # employee? -> No previous employment with TCS") must not corroborate a different
    # question (e.g. "Are you interested in working with TCS?"), or the verifier would
    # rubber-stamp a reused-but-wrong answer just because the text exists somewhere.
    current_group = classify_question(question)
    databank_lines: list[str] = []
    if rag_hint and str(rag_hint).strip():
        databank_lines.append(f"Rules/RAG suggestion: {str(rag_hint).strip()}")
    same_group_seen = 0
    for item in similar_answers or []:
        if same_group_seen >= 3:
            break
        ans = str(getattr(item, "answer", "") or "").strip()
        ques = str(getattr(item, "question", "") or "").strip()
        if not ans:
            continue
        if classify_question(ques) != current_group:
            continue
        databank_lines.append(f"Past answer — Q: {ques[:80]} -> A: {ans[:80]}")
        same_group_seen += 1
    databank_block = (
        "\n\n=== CANDIDATE DATABANK (past answers + rules) ===\n" + "\n".join(databank_lines) if databank_lines else ""
    )

    system = SystemMessage(
        content=(
            "You verify job application answers against the candidate profile AND "
            "databank. "
            'Return strict JSON only: {"ok": true} or {"ok": false}. '
            "ok=true only when ALL of these hold: (1) the answer directly and "
            "relevantly responds to THIS question (not merely a related topic), "
            "(2) it is supported by the profile or the databank (past answers / "
            "rules), and (3) it matches the field format. "
            "ok=false if it does not actually answer the question asked, if it "
            "contradicts the profile/databank, or if it is unsupported invention. "
            "A past answer to a DIFFERENT question is NOT support — judge relevance "
            "to the exact question shown."
        )
    )
    human = HumanMessage(
        content=(
            f"Profile:\n{profile_excerpt[: 40000 if config.llm.provider == 'anthropic' else 2000]}\n"
            f"{databank_block}\n\n"
            f"Field: {field.get('kind', 'text')} / {field.get('input_type', '')}\n"
            f"Options: {', '.join(str(o) for o in field.get('options', []) if o)}\n"
            f"Question: {question}\n"
            f"Proposed answer: {fill_answer}"
        )
    )
    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = str(getattr(response, "content", "") or "")
        match = re.search(r"\{.*\}", raw, re.S)
        if match:
            obj = json.loads(match.group(0))
            ok = bool(obj.get("ok"))
            if not ok:
                logger.info("Verifier rejected answer for: %s", question[:60])
            return ok, ok
    except Exception as exc:
        logger.debug("Verifier call failed, allowing answer: %s", exc)
    return True, False


def verify_llm_answer(
    config: AppConfig,
    *,
    question: str,
    field: dict[str, Any],
    fill_answer: str,
    profile_excerpt: str = "",
    similar_answers: list[SimilarAnswer] | None = None,
    rag_hint: str | None = None,
) -> bool:
    """Back-compat wrapper: pass/fail only (see ``verify_llm_answer_detailed``)."""
    ok, _ = verify_llm_answer_detailed(
        config,
        question=question,
        field=field,
        fill_answer=fill_answer,
        profile_excerpt=profile_excerpt,
        similar_answers=similar_answers,
        rag_hint=rag_hint,
    )
    return ok


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _option_numeric_bounds(opt: str) -> tuple[float, float] | None:
    """Parse an option into a numeric [lo, hi] range (inf for open ends).

    Handles "1-3 years", "5 to 10", "more than 8" / "8+", "less than 6" / "<6",
    "up to 3", and bare values like "6 years" / "1 month".
    """
    o = opt.lower()
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", o)]
    if not nums:
        if re.search(r"immediate|immediately|right away|available now|asap|already joined", o):
            return (0.0, 0.0)
        return None
    if len(nums) >= 2 and re.search(r"-|–|—|\bto\b|\bbetween\b", o):
        return (min(nums[0], nums[1]), max(nums[0], nums[1]))
    if re.search(r"more than|greater than|above|over|at least|minimum|\bmin\b", o) or re.search(r"\d+\s*\+", o):
        return (nums[0], float("inf"))
    if re.search(
        r"less than|under|below|up\s*to|upto|at most|maximum|\bmax\b|within|"
        r"or\s*less|or\s*fewer|\bless\b|\bfewer\b|<",
        o,
    ):
        return (0.0, nums[0])
    return (nums[0], nums[0])


def _numeric_answer_value(answer: str) -> float | None:
    """A single numeric magnitude if the answer is essentially just a number."""
    a = answer.strip().lower()
    nums = re.findall(r"\d+(?:\.\d+)?", a)
    if len(nums) != 1:
        return None
    # Reject answers that are clearly words with an incidental number.
    leftover = re.sub(r"\d+(?:\.\d+)?", "", a)
    leftover = re.sub(
        r"\b(years?|yrs?|year|months?|mos?|days?|lpa|lacs?|lakhs?|inr|rs|k|cr|crores?|"
        r"immediate|notice|period|ctc|exp|experience|of|in|the|approx|about|around|"
        r"plus|\+|\.|,|/|-|to)\b",
        "",
        leftover,
    ).strip()
    if leftover:
        return None
    return float(nums[0])


def _deterministic_option_match(answer: str, opts: list[str]) -> str | None:
    """Reliable, non-LLM matches: exact-normalized text or numeric range/value."""
    norm_answer = _normalize_for_match(answer)
    if norm_answer:
        for opt in opts:
            if _normalize_for_match(opt) == norm_answer:
                return opt

    val = _numeric_answer_value(answer)
    if val is not None:
        containing: list[tuple[float, float, str]] = []
        for opt in opts:
            bounds = _option_numeric_bounds(opt)
            if bounds and bounds[0] <= val <= bounds[1]:
                lo, hi = bounds
                containing.append((lo, hi - lo, opt))
        if containing:
            # When the value sits on a shared boundary (in >1 band, e.g. 4 in both
            # "2-4" and "4-6"), prefer the higher band — the one with the larger
            # lower bound — so we report the next-max range. Tightest width breaks
            # any remaining tie.
            containing.sort(key=lambda t: (-t[0], t[1]))
            return containing[0][2]
    return None


_ZERO_OPTION_TEXT = re.compile(
    r"\bfresher\b|no experience|not applicable|\bn/?a\b|\bnil\b|\bzero\b|"
    r"\bnone\b|\bnever\b|no relevant|haven't|have not|do not have|don't have",
    re.I,
)
_IMMEDIATE_NOTICE_OPTION = re.compile(
    r"\bimmediate(?:ly)?\b|join\s*immediately|available\s*now|\b0\s*days?\b",
    re.I,
)


def _option_represents_zero(opt: str) -> bool:
    """True if the option covers 'zero' — 0 inside its numeric range, or zero-ish text.

    Used to decide whether a "no experience" (0) answer has any honest option to map
    onto (e.g. "0-2 years", "Less than 1 year", "Fresher", "None").
    """
    if _IMMEDIATE_NOTICE_OPTION.search(opt):
        return True
    bounds = _option_numeric_bounds(opt)
    if bounds is not None:
        return bounds[0] <= 0 <= bounds[1]
    return bool(_ZERO_OPTION_TEXT.search(opt))


def _numeric_nearest_option(answer: str, opts: list[str]) -> str | None:
    """Closest numeric option when none strictly contains the value."""
    val = _numeric_answer_value(answer)
    if val is None:
        return None
    best: str | None = None
    best_dist = float("inf")
    for opt in opts:
        bounds = _option_numeric_bounds(opt)
        if not bounds:
            continue
        lo, hi = bounds
        if lo <= val <= hi:
            dist = 0.0
        else:
            hi_dist = abs(val - hi) if hi != float("inf") else float("inf")
            dist = min(abs(val - lo), hi_dist)
        if dist < best_dist:
            best_dist = dist
            best = opt
    return best


def _yes_over_skill_options(config: AppConfig, answer: str, options: list[str]) -> tuple[bool, str | None]:
    """A bare "Yes" against skill names (Angular / React) must pick from skill_years, never guess.

    Returns (handled, option); option is None when every rated skill offered is zero.
    """
    if answer.strip().lower() not in ("yes", "y", "true"):
        return False, None
    if any(re.match(r"(?i)\s*(yes|no)\b", o) for o in options):
        return False, None
    from .profile.application_facts import load_application_facts
    from .profile.skills import skill_years_override
    from .question_groups import _canonical_skill_id

    facts = load_application_facts(config)
    rated = [(skill_years_override(facts, _canonical_skill_id(o).replace("_", " ")), o) for o in options]
    rated = [(years, o) for years, o in rated if years is not None]
    if not rated:
        return False, None
    years, option = max(rated, key=lambda pair: pair[0])
    return True, option if years > 0 else None


def _map_answer_to_option(
    config: AppConfig,
    *,
    question: str,
    options: list[str],
    answer: str,
) -> str | None:
    """Map our stored answer onto exactly one of the question's options.

    Used only to satisfy a form whose option wording differs from our answer
    (e.g. answer "1" vs option "1 Month", answer "7" vs option "6-8 years").
    Returns one of ``options`` verbatim, or None. Does NOT change the saved
    answer — this is a fill-time format conversion only.

    Strategy: deterministic exact/numeric match first (LLMs are unreliable at
    "is 7 within 6-8?"), then a strongly-constrained LLM prompt that must pick
    the single nearest option, then a numeric-nearest fallback.
    """
    opts = [str(o).strip() for o in options if str(o).strip()]
    if not opts or not answer.strip():
        return None

    # Never inflate "no experience" into a positive band. If the answer is 0 (a
    # skill we don't have / 0 years) and no option honestly represents zero, refuse
    # to map so the question is left unanswered/queued rather than claiming, say,
    # "2-4 years" of Salesforce. Notice-period style "0 -> Immediate / 15 days or
    # less" still maps because those options DO represent zero.
    if _numeric_answer_value(answer) == 0 and not any(_option_represents_zero(o) for o in opts):
        logger.info(
            "Answer %r is zero experience but no zero option in %r — not mapping (avoid overstating) for: %s",
            answer[:40],
            opts,
            question[:50],
        )
        return None

    handled, skill_option = _yes_over_skill_options(config, answer, opts)
    if handled:
        return skill_option

    deterministic = _deterministic_option_match(answer, opts)
    if deterministic is not None:
        logger.info(
            "Mapped answer %r -> option %r (exact/numeric) for: %s",
            answer[:40],
            deterministic[:40],
            question[:50],
        )
        return deterministic

    from .answers.guard import is_fact_question

    word = answer.strip().lower()
    if is_fact_question(question):
        # The model may reword a text answer, not judge a yes/no, a number or a place.
        if word in ("yes", "no"):
            return next((o for o in opts if re.match(rf"{word}\b", o.lower())), None)
        if _numeric_answer_value(answer) is not None:
            return _numeric_nearest_option(answer, opts)
        if re.search(r"(?i)relocat|resid|located|living|based|location|city|cities", question):
            return None

    model = _chat_model(config)
    if model is None:
        return _numeric_nearest_option(answer, opts)

    numbered = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(opts))
    system = SystemMessage(
        content=(
            "You convert a candidate's existing answer into exactly ONE of a "
            "form's preset options. You never change the meaning of the answer — "
            "you only choose the option that is the closest/nearest match.\n"
            "Rules:\n"
            "- Always pick the SINGLE nearest option, even if the wording differs.\n"
            "- For numbers, pick the option whose numeric range CONTAINS the "
            "answer; if none contains it, pick the closest range.\n"
            '  Examples: answer 7 with ["1-3 years","6-8 years","8+ years"] -> 2; '
            'answer 0 with ["Immediate","15 Days or less","1 Month"] -> 1 (0 days = immediate); '
            'answer 12 (days) with ["15 Days or less","1 Month","2 Months"] -> 1.\n'
            '- For yes/no options, map an affirmative/relevant answer to "Yes" '
            'and a negative/irrelevant one to "No" '
            '(e.g. question "Are you based in Bengaluru?" answer "Bengaluru" -> Yes).\n'
            "- Only return index 0 if NO option is even loosely related to the "
            "answer.\n"
            'Return STRICT JSON only: {"index": N} (1-based option number, or 0).'
        )
    )
    human = HumanMessage(
        content=(
            f"Question: {question}\n"
            f"Candidate's answer: {answer}\n"
            f"Options:\n{numbered}\n"
            "Return the JSON for the single nearest option."
        )
    )
    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = str(getattr(response, "content", "") or "")
        match = re.search(r"\{.*\}", raw, re.S)
        if match:
            idx = int(json.loads(match.group(0)).get("index", 0))
            if 1 <= idx <= len(opts):
                chosen = opts[idx - 1]
                logger.info(
                    "LLM mapped answer %r -> option %r for: %s",
                    answer[:40],
                    chosen[:40],
                    question[:50],
                )
                return chosen
    except Exception as exc:
        logger.debug("LLM option mapping failed: %s", exc)

    fallback = _numeric_nearest_option(answer, opts)
    if fallback is not None:
        logger.info(
            "Mapped answer %r -> option %r (numeric nearest) for: %s",
            answer[:40],
            fallback[:40],
            question[:50],
        )
    return fallback


def map_answer_to_option(config: AppConfig, *, question: str, options: list[str], answer: str) -> str | None:
    """Map a known answer onto one of the options, and log what was picked."""
    from .answers.guard import log_answer

    picked = _map_answer_to_option(config, question=question, options=options, answer=answer)
    if picked:
        log_answer(question, picked, f"option-map:{answer[:60]}")
    return picked


def select_options_for_question(
    config: AppConfig,
    *,
    question: str,
    options: list[str],
    multi: bool = False,
    extra_context: str | None = None,
) -> list[str]:
    """Pick the best option(s) for a choice question using the candidate profile.

    This is the primary answer-determination path for options-based questions:
    the options are fed straight into the decision and the model returns the
    best one(s) from the list — rather than generating free text and converting
    it afterwards. ``extra_context`` may carry RAG/rule hints and prior answers.
    Returns option strings verbatim (a subset of ``options``) — at most one for
    single-select, possibly several for multi-select. Empty if it can't decide.
    """
    opts = [str(o).strip() for o in options if str(o).strip()]
    if not opts:
        return []
    from .answers.guard import is_fact_question

    if is_fact_question(question):
        return []
    model = _chat_model(config)
    if model is None:
        return []
    profile = _build_application_context(config)
    numbered = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(opts))
    count_hint = "Return every option that applies to the candidate" if multi else "Return exactly one option"
    system = SystemMessage(
        content=(
            "You select the option(s) that best fit the candidate for a "
            "job-application form, using ONLY the verified candidate profile "
            "(and any hints) below. Do not invent facts. "
            f"{count_hint}. Always choose the closest option(s) rather than "
            "abstaining unless truly none apply. "
            'Return strict JSON only: {"indices": [N, ...]} with 1-based option '
            'numbers, or {"indices": []} if none fit. Choose only from the '
            "listed options."
        )
    )
    hint_block = f"\n=== HINTS (rules / prior answers) ===\n{extra_context}\n" if extra_context else ""
    human = HumanMessage(
        content=(
            f"=== VERIFIED CANDIDATE PROFILE ===\n{profile}\n"
            f"{hint_block}\n"
            f"Question: {question}\n"
            f"Options:\n{numbered}\n"
            f"{count_hint} that best fits the candidate."
        )
    )
    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = str(getattr(response, "content", "") or "")
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return []
        data = json.loads(match.group(0))
        idxs = data.get("indices")
        if idxs is None:
            idxs = data.get("index")
        if isinstance(idxs, int):
            idxs = [idxs]
        chosen: list[str] = []
        for raw_idx in idxs or []:
            try:
                n = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= len(opts) and opts[n - 1] not in chosen:
                chosen.append(opts[n - 1])
        if not multi:
            chosen = chosen[:1]
        if chosen:
            logger.info(
                "LLM selected option(s) %s for: %s",
                [c[:30] for c in chosen],
                question[:50],
            )
        return chosen
    except Exception as exc:
        logger.debug("LLM option selection failed: %s", exc)
        return []


def generate_join_reason(
    config: AppConfig,
    *,
    job_title: str = "",
    company: str = "",
    jd: str = "",
    company_about: str = "",
    max_words: int = 120,
    question: str = "",
) -> str | None:
    """Tailor a short "why do you want to join us" answer per job (or the pitch ``question`` given:
    "why you are a great fit", "a project you're proud of").

    Uses the verified candidate profile plus this job's JD and the company's
    "about" text so the answer is specific to the role/company. Returns plain
    first-person prose (no greeting/signature). ``None`` if the LLM is unavailable.
    """
    model = _chat_model(config)
    if model is None:
        return None

    profile = _build_application_context(config)
    org = company.strip() or "the company"
    role = job_title.strip() or "this role"

    context_parts: list[str] = []
    about = (company_about or "").strip()
    if about:
        context_parts.append(f"=== ABOUT {org.upper()} ===\n{about[:1500]}")
    jd_text = (jd or "").strip()
    if jd_text:
        context_parts.append(f"=== JOB DESCRIPTION ({role}) ===\n{jd_text[:2500]}")
    context_block = "\n\n".join(context_parts)
    asked = (question or "").strip() or f"Why do you want to join {org} as {role}?"

    system = SystemMessage(
        content=(
            f"You write a short, sincere answer for {config.user.name} to this application "
            f"question for the {role} role at {org}: {asked}\n"
            "Use ONLY the verified candidate profile, the job description, and the company "
            "'about' text below. Never invent employers, projects, credentials, or metrics.\n"
            "Answer exactly what is asked. Tie the candidate's real experience to specifics of "
            "this role and company (product, tech, or domain); do not be generic.\n"
            f"Write in first person, {max_words} words or fewer, 2-4 sentences. "
            "Return only the answer text: no greeting, no signature, no quotes, no preamble.\n"
            f"{HUMAN_VOICE}"
        )
    )
    human = HumanMessage(
        content=(f"=== VERIFIED CANDIDATE PROFILE ===\n{profile}\n\n{context_block}\n\nQuestion: {asked}").strip()
    )

    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = str(getattr(response, "content", "") or "").strip()
        if not raw:
            return None
        text = polish(model, config, humanize(_QUOTE_WRAP.sub(r"\1", raw).strip()), company=org)
        text = _scrub_unearned_credentials(text, config)
        words = text.split()
        if len(words) > max_words:
            text = " ".join(words[:max_words]).rstrip(",;:") + "."
        logger.info("Tailored join-reason answer (%d words) for %s @ %s", len(text.split()), role[:40], org[:40])
        return text or None
    except Exception as exc:
        logger.warning("Join-reason generation failed for %s @ %s: %s", role[:40], org[:40], exc)
        return None


def generate_founder_note_llm(config: AppConfig, *, founder: str, job_title: str, company: str, jd: str) -> str | None:
    """A short pitch to a startup founder. ``None`` if the LLM is unavailable."""
    model = _chat_model(config, num_predict=max(config.llm.max_tokens, 380))
    if model is None:
        return None
    system = SystemMessage(
        content=(
            f"You are {config.user.name}, pitching yourself to {founder or 'the founder'} "
            f"at {company} for the {job_title} role. This is one of only five messages you can send "
            "this week, so it must make the founder want to reply.\n"
            "90 to 120 words, plain text, first person, confident and direct, like a founder-to-founder note.\n"
            f"Start with exactly 'Hi {founder or 'there'},'. Then, in this order:\n"
            "1. One line on the problem the job description says they are solving, in their words.\n"
            "2. Your strongest proof you can solve it: the one thing you built or ran from the profile "
            "that matches it most closely. Name only tools written in the profile, never the job description's own stack.\n"
            "3. What you would take off their plate in the first month, tied to that proof.\n"
            "4. A clear ask: a 15-minute call this week.\n"
            "No generic praise, no 'I am excited', no 'I came across', no list of skills.\n"
            "Use ONLY the profile and job description. Never invent employers, projects or numbers. "
            "Say 'I built' or 'I worked on'; say 'led' only if that profile line says led. Claim no results, "
            "revenue or impact the profile does not state. "
            "No subject line, no bullet points, no bold, no salary, no phone number. "
            f"End with your first name only.\n{HUMAN_VOICE}\n\n=== PROFILE ===\n{_build_application_context(config)}"
        )
    )
    try:
        reply = model.invoke([system, HumanMessage(content=f"Job description:\n{jd[:2500]}")])
    except Exception as exc:
        logger.warning("Founder note LLM failed: %s", exc)
        return None
    text = polish(model, config, humanize(str(reply.content or "").strip()), company=company)
    return _drop_unearned_tech(text, config) or None


def generate_hn_email_llm(
    config: AppConfig, *, company: str, role: str, post: str, draft: str = "", fix: list[str] | None = None
) -> str | None:
    """Body of an application email answering a Hacker News "Who is hiring" post. ``None`` if the LLM is unavailable.

    ``fix`` lists the claims in an earlier ``draft`` that are not true; the note is rewritten without them.
    """
    model = _chat_model(config, num_predict=max(config.llm.max_tokens, 420))
    if model is None:
        return None
    system = SystemMessage(
        content=(
            f"You are {config.user.name}, emailing {company} to apply for {role or 'a role'} after reading "
            "their post in the Hacker News 'Who is hiring' thread. Your resume is attached.\n"
            "If the role is not software, AI or data engineering work the profile fits (for example sales, "
            "marketing, support or design), reply with exactly the word SKIP and nothing else.\n"
            "100 to 150 words, plain text, first person. Start with 'Hi,' or 'Hi <name>,' when the post "
            "names who to write to. Then, in this order:\n"
            "1. Which role you are applying for and that you saw it on HN, in one line.\n"
            "2. The one or two things from the profile that match what the post asks for most closely. "
            "Name only tools, languages and skills written in the profile. The post's own stack is NOT "
            "yours: if the post wants a tool the profile does not list, do not mention it.\n"
            "3. A short line that you can start right away and are happy to talk this week.\n"
            "Answer anything the post explicitly asks applicants to include (location, timezone, a "
            "link) when the profile has it; leave out what it does not.\n"
            "Use ONLY the profile and the post. Never invent employers, projects, skills or numbers. Say 'I built' "
            "or 'I worked on'; never say 'led'. Name an employer only for work the profile lists under it. "
            "No subject line, no bullet points, no bold, no salary, no sign-off or signature (it is added "
            f"after your text).\n{HUMAN_VOICE}\n\n=== PROFILE ===\n{_build_application_context(config)}"
        )
    )
    try:
        request = f"Hacker News post:\n{post[:3000]}"
        if fix:
            request += (
                f"\n\nYour earlier draft:\n{draft}\n\nThese claims in it are not true. Rewrite it without them:\n- "
                + "\n- ".join(fix)
            )
        reply = model.invoke([system, HumanMessage(content=request)])
    except Exception as exc:
        logger.warning("HN email LLM failed: %s", exc)
        return None
    raw_text = str(reply.content or "").strip()
    if raw_text.upper().startswith("SKIP"):
        return "SKIP"
    return polish(model, config, humanize(raw_text), company=company) or None


def generate_cover_letter_llm(
    config: AppConfig,
    *,
    job_title: str = "",
    company: str = "",
    jd: str = "",
    company_about: str = "",
    reference: str = "",
    include_ctc: bool = True,
    max_words: int = 400,
) -> str | None:
    """Write a tailored cover letter per job.

    Uses the verified candidate profile (resume facts), the user's existing
    reference cover letter (for tone/structure), this job's JD, and the company's
    "about" text so the letter is specific to the role and company. Returns the
    full letter (greeting + body + signature). ``None`` if the LLM is unavailable.
    """
    # A 400-word letter needs ~550+ tokens; the global max_tokens (often 256, tuned
    # for short screening answers) truncates the letter mid-sentence. Give the
    # letter its own budget scaled to the word target, with headroom.
    cover_letter_tokens = max(config.llm.max_tokens, int(max_words * 2) + 64)
    model = _chat_model(config, num_predict=cover_letter_tokens)
    if model is None:
        return None

    profile = _build_application_context(config)
    org = company.strip() or "your organisation"
    role = job_title.strip() or "this role"

    context_parts: list[str] = []
    ref = (reference or "").strip()
    if ref:
        context_parts.append(
            f"=== REFERENCE COVER LETTER (adapt tone & structure, do not copy verbatim) ===\n{ref[:3000]}"
        )
    about = (company_about or "").strip()
    if about:
        context_parts.append(f"=== ABOUT {org.upper()} ===\n{about[:1500]}")
    jd_text = (jd or "").strip()
    if jd_text:
        context_parts.append(f"=== JOB DESCRIPTION ({role}) ===\n{jd_text[:2500]}")
    context_block = "\n\n".join(context_parts)

    ctc_rule = (
        "Include one sentence stating the candidate's current and expected CTC from the profile."
        if include_ctc
        else "Do not mention salary or CTC."
    )

    system = SystemMessage(
        content=(
            f"You write a tailored job-application cover letter for {config.user.name} "
            f"applying to the {role} role at {org}.\n"
            "Use ONLY the verified candidate profile, the reference cover letter, the job "
            "description, and the company 'about' text below. Never invent employers, "
            "credentials, or metrics.\n"
            "Adapt the reference cover letter's tone, but tailor the content to "
            "this specific role and company (mission, product, tech, or domain) — do not be "
            "generic and never leave placeholders like {{company}}.\n"
            "ALWAYS mention the candidate's college/university (from the verified profile's "
            "education) by name in the letter — it is a prestigious institution and must never "
            "be omitted.\n"
            "Keep it SHORT and CRISP: flowing prose in exactly 3 tight paragraphs, no filler. "
            "Do NOT use emojis, bullet points, dashes as list markers, numbered lists, headings, "
            "or resume-style section labels (e.g. company names as headers or 'Tech used:' lines). "
            "It must read like a letter, not a resume.\n"
            "Use Markdown bold (wrap with **double asterisks**) for, and ONLY for: every company "
            "name (the target company and the candidate's past employers), the candidate's "
            "college/university name, and each key technical skill. Bold nothing else.\n"
            f"{ctc_rule}\n"
            f"Write in first person, {max_words} words or fewer (aim for far fewer). Open with a "
            "greeting addressed to the company/hiring manager and close with the candidate's name. "
            "Return only the cover letter text — no commentary, no quotes, and no Markdown other "
            "than the **bold** described above.\n"
            f"{HUMAN_VOICE}"
        )
    )
    human = HumanMessage(
        content=(
            f"=== VERIFIED CANDIDATE PROFILE ===\n{profile}\n\n"
            f"{context_block}\n\n"
            f"Write the cover letter for the {role} role at {org}."
        ).strip()
    )

    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = str(getattr(response, "content", "") or "").strip()
        if not raw:
            return None
        text = _QUOTE_WRAP.sub(r"\1", raw).strip()
        text = polish(model, config, humanize(_sanitize_cover_letter(text)), company=org)
        text = _scrub_unearned_credentials(text, config)
        if not text:
            return None
        words = text.split()
        if len(words) > max_words:
            text = " ".join(words[:max_words]).rstrip(",;:") + "."
        logger.info("Tailored LLM cover letter (%d words) for %s @ %s", len(text.split()), role[:40], org[:40])
        return text or None
    except Exception as exc:
        logger.warning("LLM cover letter generation failed for %s @ %s: %s", role[:40], org[:40], exc)
        return None


def _screening_system(config: AppConfig, field: dict[str, Any], *, batch: bool = False) -> SystemMessage:
    reply_fmt = (
        "Return ONE strict JSON array only, one object per numbered question: "
        '[{"id":1,"answer":"...","canonical":"...","confidence":0.0-1.0}, ...]. '
        "Every object MUST carry the question's id.\n"
        if batch
        else 'Return strict JSON only: {"answer":"...","canonical":"...","confidence":0.0-1.0}.\n'
    )
    closing = (
        'The format rules above describe each "answer" value. Reply with the JSON array only.'
        if batch
        else 'The format rules above describe the "answer" value. Still reply with the JSON object only, '
        'e.g. {"answer":"4","canonical":"4","confidence":0.8}.'
    )
    return SystemMessage(
        content=(
            f"You help {config.user.name} answer job application screening questions.\n"
            "Use ONLY the verified candidate profile below (resume_facts.yaml + application_facts). "
            "Never invent employers, credentials, PAN, UAN, or metrics.\n"
            "When similar prior answers are provided, prefer adapting the highest-similarity "
            "answer that fits the current field/options — do not copy unrelated answers.\n"
            "When pre-computed hints or RAG suggestions are provided, prefer them when they "
            "match the profile and field format — rate confidence high only when correct.\n"
            "The FORM FIELD block describes control kind and expected value type — "
            "your answer MUST match that format (e.g. ctc_numeric = digits only, "
            "single_choice = exact option label).\n"
            f"{reply_fmt}"
            "answer = exact option label when options are given (for form fill). "
            "canonical = specific factual value to remember (e.g. '4' not '<6 years').\n"
            "Confidence means probability the answer is correct for this specific field/options.\n"
            "If unsure, lower confidence; never inflate confidence.\n"
            f"For open-ended text answers (not options, numbers or names): {HUMAN_VOICE}\n"
            f"{ACCURACY_RULES if config.llm.provider == 'anthropic' else LOCAL_RULES}\n"
            f"{_field_instructions(field) if config.llm.provider != 'anthropic' else ''}\n"
            f"{closing}"
        )
    )


def _finish_decision(
    config: AppConfig,
    question: str,
    field: dict[str, Any],
    answer: str,
    confidence: float,
    canonical: str | None,
) -> LLMDecision | None:
    """Normalize and format-check one parsed model answer."""
    # Some models write booleans for Yes/No questions.
    answer = {"true": "Yes", "false": "No"}.get(answer.strip().lower(), answer)
    answer = _normalize_llm_answer(answer, field)
    if not answer:
        # The model replied in JSON but its answer does not fit this field.
        logger.info("LLM answer did not fit the field: %s", question[:60])
        return None
    # A fact in "canonical" (e.g. 4.5 on a Yes/No question) would replace the answer.
    if answer.lower() in ("yes", "no"):
        canonical = None
    from .answers.format_finalize import finalize_answer_for_field

    finalized = finalize_answer_for_field(question, field, config, raw_answer=answer, canonical=canonical)
    if not finalized:
        return None
    fill, stored = finalized
    logger.info("LLM answer for: %s (confidence=%.2f)", question[:60], confidence)
    return LLMDecision(answer=fill, confidence=confidence, canonical=stored)


def _parse_json_rows(raw: str) -> list[Any]:
    """Parse a model reply into a list of objects: a JSON array, a lone object, or an array amid prose."""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except Exception:
        data = None
        decoder = json.JSONDecoder()
        for m in re.finditer(r"[\[{]", text):
            try:
                data, _ = decoder.raw_decode(text[m.start() :])
            except Exception:
                continue
            if isinstance(data, list | dict):
                break
            data = None
    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def generate_llm_decisions_batch(
    config: AppConfig,
    items: list[tuple[str, dict[str, Any]]],
) -> list[LLMDecision | None]:
    """Answer several short-form questions in ONE Claude call (anthropic provider only).

    Returns one entry per item; None where the reply lacked or botched that item, so the
    caller can fall back to ``generate_llm_decision`` for just those.
    """
    out: list[LLMDecision | None] = [None] * len(items)
    if not items or config.llm.provider != "anthropic":
        return out
    model = _chat_model(config, num_predict=200 * len(items) + 200)
    if not model:
        return out
    from .application_questions import enrich_field_for_llm

    fields = [enrich_field_for_llm(f) for _, f in items]
    profile = _build_application_context(config)
    blocks = []
    for n, ((question, _), field) in enumerate(zip(items, fields), 1):
        examples = ""
        if config.application.rag_answer_questions:
            try:
                similar = retrieve_similar_answers(config, question)
                examples = _format_similar_answers(similar) if similar else ""
            except Exception as exc:
                logger.debug("RAG examples unavailable for batch item: %s", exc)
        examples_block = f"\n\n{examples}" if examples else ""
        blocks.append(
            f"### Question {n} (id {n}){examples_block}\n\n{_field_instructions(field)}\n\nQuestion: {question}"
        )
    system = _screening_system(config, fields[0], batch=True)
    human = HumanMessage(
        content=[
            {"type": "text", "text": profile, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "\n\n".join(blocks) + "\n\nReply with the JSON array only."},
        ]
    )
    try:
        raw = str(getattr(model.invoke([system, human]), "content", "") or "")
        rows = _parse_json_rows(raw)
    except Exception as exc:
        logger.warning("Batched LLM answer failed (%d questions): %s", len(items), exc)
        return out
    # Rows without ids are positional, but only when the count matches exactly.
    if len(rows) == len(items):
        for n, row in enumerate(rows, 1):
            if isinstance(row, dict) and row.get("id") in (None, ""):
                row["id"] = n
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("id")) - 1
            confidence = max(0.0, min(1.0, float(row.get("confidence", 0.0))))
        except (TypeError, ValueError):
            continue
        answer = _strip_llm_text(str(row.get("answer", "")))
        if not (0 <= idx < len(items)) or not answer or out[idx] is not None:
            continue
        canonical = _strip_llm_text(str(row.get("canonical", ""))) or None
        try:
            out[idx] = _finish_decision(config, items[idx][0], fields[idx], answer, confidence, canonical)
        except Exception as exc:
            logger.warning("Batched answer unusable for %s: %s", items[idx][0][:60], exc)
    return out


def generate_llm_decision(
    config: AppConfig,
    *,
    question: str,
    field: dict[str, Any] | None = None,
    similar_answers: list[SimilarAnswer] | None = None,
    rag_hint: str | None = None,
    free_tier: Any | None = None,
    profile_context: str | None = None,
) -> LLMDecision | None:
    """Answer a screening question with LLM and include confidence [0..1]."""
    model = _chat_model(config)
    if not model:
        return None

    field = field or {"kind": "text", "label": question}
    from .application_questions import enrich_field_for_llm

    field = enrich_field_for_llm(field)
    profile = profile_context or _build_application_context(config)
    if similar_answers is None and free_tier is not None and free_tier.similar_answers:
        similar_answers = free_tier.similar_answers
    if similar_answers is None and config.application.rag_answer_questions:
        similar_answers = retrieve_similar_answers(config, question)
    examples = _format_similar_answers(similar_answers) if similar_answers else ""

    hint_parts: list[str] = []
    if free_tier is not None:
        tier_block = _format_free_tier_hints(free_tier)
        if tier_block:
            hint_parts.append(tier_block)
    elif rag_hint and str(rag_hint).strip():
        hint_parts.append(
            f"\n\n=== RAG SUGGESTION (from application_facts / rules) ===\n"
            f"{str(rag_hint).strip()}\n"
            "Use this when it fits the question and field; lower confidence if you disagree."
        )
    hints_block = "".join(hint_parts)
    examples_block = f"\n\n{examples}" if examples else ""

    system = _screening_system(config, field)
    if config.llm.provider == "anthropic":
        # Stable prefix first (system + profile) so Anthropic prompt caching hits across
        # questions; everything that varies per question follows the cache breakpoint.
        tail = f"{examples_block}{hints_block}\n\n{_field_instructions(field)}\n\nQuestion: {question}"
        human = HumanMessage(
            content=[
                {"type": "text", "text": profile, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": f"{tail.strip()}\n\nReply with the JSON object only."},
            ]
        )
    else:
        human = HumanMessage(content=(f"{profile}{examples_block}{hints_block}\n\nQuestion: {question}").strip())

    try:
        with _ollama_gate(config):
            response = model.invoke([system, human])
        raw = getattr(response, "content", "") or ""
        parsed = _parse_llm_json(str(raw))
        if parsed:
            answer, confidence, canonical = parsed
            return _finish_decision(config, question, field, answer, confidence, canonical)
        # Backward fallback if provider returns plain text (never a JSON reply that failed to parse)
        if str(raw).strip().startswith("{"):
            logger.info("LLM reply was unreadable JSON: %s", question[:60])
            return None
        answer = _normalize_llm_answer(str(raw), field)
        if answer:
            from .answers.format_finalize import finalize_answer_for_field

            finalized = finalize_answer_for_field(question, field, config, raw_answer=answer)
            if not finalized:
                return None
            fill, stored = finalized
            confidence = config.llm.plain_text_confidence
            logger.info(
                "LLM plain-text answer for: %s (confidence=%.2f)",
                question[:60],
                confidence,
            )
            return LLMDecision(answer=fill, confidence=confidence, canonical=stored)
    except Exception as exc:
        logger.warning("LLM answer failed for %s: %s", question[:60], exc)
    return None
