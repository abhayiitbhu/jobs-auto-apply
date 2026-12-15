from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import click

from ..config import AppConfig
from ..pay_policy import indian_ctc_answer
from .chips import is_chip_range_label
from .config_answers import authoritative_config_answer, location_answer, notice_period_config_answer
from .draft import DraftResult, draft_answers_for_fields
from .experience import is_new_experience_question
from .fields import enrich_field_for_llm, is_free_text_field
from .guard import (
    RULE_SOURCES,
    is_fact_question,
    log_answer,
    question_is_unlisted,
    set_log_job,
    usable_saved_answer,
)
from .interactive import prompt_confirm_new_answer
from .interview_dates import nearest_interview_date_answer
from .labels import interactive_prompt_lock, is_why_company_question
from .memory_store import (
    build_answer_group_index,
    canonicalize_stored_answer,
    flag_rejected_saved_answer,
    get_saved_answer,
    persist_answer,
    resolve_fill_answer,
    save_answer,
)
from .persist_policy import (
    draft_should_persist_to_memory,
    effective_persist_threshold,
    rag_rule_persist_confidence,
)
from .validation import answer_acceptable_for_field, is_placeholder_answer, option_misfit

logger = logging.getLogger("job_apply")

_CURRENT_PLACE = re.compile(
    r"^(?!.*(willing|relocat|prefer|native|hometown)).*\b(current (location|city)|currently (located|living|residing|based))\b",
    re.I | re.S,
)
_YES_NO_START = re.compile(r"\s*(are|is|do|does|did|have|has|can|could|will|would)\b", re.I)


def _fill_from_draft(
    label: str,
    field: dict[str, Any],
    draft: DraftResult,
    config: AppConfig,
) -> str:
    stored = draft.canonical or canonicalize_stored_answer(label, draft.fill or "", field, config)
    return resolve_fill_answer(stored, field, config)


def _try_persist_draft(
    config: AppConfig,
    *,
    label: str,
    field: dict[str, Any],
    draft: DraftResult,
    company: str,
    job_title: str,
) -> bool:
    stored = draft.canonical or canonicalize_stored_answer(label, draft.fill or "", field, config)
    if not draft_should_persist_to_memory(
        config,
        question=label,
        field=field,
        source=draft.source or "LLM",
        confidence=draft.confidence,
        answer=stored,
    ):
        logger.info(
            "Ephemeral %s answer (confidence=%.2f, not saved): %s",
            draft.source or "auto",
            draft.confidence,
            label[:60],
        )
        return False
    _, _, saved = persist_answer(
        config.base_dir,
        label,
        draft.fill or "",
        field,
        config,
        company=company,
        job_title=job_title,
        canonical=draft.canonical,
        reviewed=True,
        source=draft.source or "LLM",
    )
    if saved:
        logger.info(
            "Saved %s answer (confidence=%.2f): %s",
            draft.source or "LLM",
            draft.confidence,
            label[:60],
        )
    return saved


def _draft_is_fillable(
    config: AppConfig,
    *,
    label: str,
    field: dict[str, Any],
    draft: DraftResult,
) -> bool:
    """Only auto-fill an answer that clears the persist confidence bar.

    A corroborated answer that isn't confident enough to *save* is also not
    confident enough to *auto-fill* — queue it for manual input instead.
    Exceptions: option picks and config/facts answers are trustworthy but
    intentionally ephemeral (re-derived/re-selected per job), so they always fill.
    This bar is independent of the ``auto_save`` toggle (which only governs
    whether we write to memory, not whether we fill).
    """
    from .validation import requires_personal_artifact

    # Prompts that demand a personal artifact (paste a GitHub/demo link, give an
    # example of something you built) can never be truthfully auto-filled — always
    # queue them for manual answer, even if a draft cleared the confidence bar.
    if requires_personal_artifact(label):
        return False
    src = (draft.source or "").strip()
    if src in ("LLM-option", "config"):
        return True
    threshold = effective_persist_threshold(config, label)
    if src == "RAG":
        # Fill bar is separate from the persist bar: rule answers from facts/config
        # are fine to fill for this job even though they are not saved to memory.
        # Only skill-based heuristic guesses (resume keyword matching) stay gated.
        import re as _re

        from ..question_groups import classify_question

        if not classify_question(label).startswith("skill") and not _re.search(
            r"\b(worked with|hands[\s-]?on|experience|exp)\b", label, _re.I
        ):
            return True
        stored = draft.canonical or canonicalize_stored_answer(label, draft.fill or "", field, config)
        return rag_rule_persist_confidence(config, question=label, field=field, answer=stored) >= threshold
    return draft.confidence >= threshold


def _tailored_join_answer(
    config: AppConfig,
    *,
    job: Any,
    jd: str,
    company: str,
    job_title: str,
    question: str = "",
) -> str | None:
    """Generate a per-job 'why join us' / 'why you fit' answer to ``question`` (not persisted)."""
    from ..llm_answers import generate_join_reason

    company_about = ""
    meta = getattr(job, "meta", None)
    if isinstance(meta, dict):
        company_about = str(meta.get("company_about", "") or "")
    return generate_join_reason(
        config,
        job_title=job_title,
        company=company,
        jd=jd,
        company_about=company_about,
        question=question,
    )


async def resolve_question_answers(
    config: AppConfig,
    job: Any,
    jd: str,
    questions: list[dict[str, Any]],
    *,
    interactive: bool | None = None,
    confirm_new: bool | None = None,
    defer_new: bool = False,
    verify_free_text: bool = False,
) -> dict[str, str]:
    """Saved answers → RAG rules → LLM → confirm / defer / interactive prompt.

    When ``verify_free_text`` is set, open-ended text questions with no saved/config
    answer are left unanswered (so the caller queues them for manual verification),
    except 'why do you want to join us' prompts, which are tailored per job from the
    JD + company 'about' and auto-filled.
    """
    answers: dict[str, str] = {}
    use_interactive = config.application.interactive_questions if interactive is None else interactive
    use_confirm_new = config.application.confirm_new_answers if confirm_new is None else confirm_new
    job_title = getattr(job, "title", "") or ""
    company = getattr(job, "company", "") or ""

    needs_draft: list[tuple[str, dict[str, Any]]] = []
    sources: dict[str, str] = {}
    set_log_job(config.base_dir, job)

    from ..memory import load_memory

    memory = load_memory(config.base_dir)
    answers_store = memory.get("question_answers", {})
    group_index = build_answer_group_index(answers_store)

    for raw_field in questions:
        field = enrich_field_for_llm(raw_field)
        label = field["label"]
        interview_date = nearest_interview_date_answer(label, field)
        if interview_date:
            answers[label] = interview_date
            sources[label] = "rule:interview_date"
            logger.info("Nearest interview date %r for: %s", interview_date, label[:60])
            continue
        # Before saved answers: those hold one fixed figure, this one follows the job's posted range.
        job_ctc = indian_ctc_answer(config, job, label)
        if job_ctc:
            fill_value = resolve_fill_answer(job_ctc, field, config) or job_ctc
            if answer_acceptable_for_field(label, fill_value, field):
                answers[label] = fill_value
                sources[label] = "rule:job_pay"
                logger.info("Pay answer %s from the job's posted range for: %s", fill_value, label[:60])
                continue
        # Before saved answers: "within December 15th", saved once, is wrong a week later.
        # "Residing or willing to relocate to: Bengaluru" is likewise no answer to "Current location".
        fact = None if _YES_NO_START.match(label) else notice_period_config_answer(config, label)
        if not fact and _CURRENT_PLACE.search(label) and not _YES_NO_START.match(label):
            fact = location_answer(config, label)
        if fact:
            fill_value = resolve_fill_answer(fact, field, config) or fact
            if answer_acceptable_for_field(label, fill_value, field) and not option_misfit(fill_value, field):
                answers[label] = fill_value
                sources[label] = "config"
                logger.info("Using application facts for: %s", label[:60])
                continue
        saved = get_saved_answer(
            config.base_dir,
            label,
            field,
            config=config,
            answers=answers_store,
            group_index=group_index,
        )
        trusted, origin = usable_saved_answer(config, answers_store, label, saved)
        if saved and not trusted:
            logger.info("Saved answer from %s not trusted for a factual question: %s", origin or "?", label[:60])
        saved = trusted
        if saved and is_chip_range_label(saved):
            saved = canonicalize_stored_answer(label, saved, field, config)
            save_answer(
                config.base_dir,
                label,
                saved,
                company=company,
                job_title=job_title,
            )
        if saved and option_misfit(resolve_fill_answer(saved, field, config) or saved, field):
            # e.g. "No" saved when the form showed Yes/No, now the same question lists office cities.
            logger.info("Saved answer %r fits none of the options for: %s", saved, label[:60])
            saved = None
        if saved and not is_placeholder_answer(saved):
            # get_saved_answer already validates fit (group matches) and honors
            # user-reviewed answers (exact matches), so trust its output here
            # rather than re-running heuristics that would re-reject a valid
            # human answer and re-queue the same question every run.
            fill_value = resolve_fill_answer(saved, field, config)
            answers[label] = fill_value or saved
            sources[label] = f"saved:{origin or '?'}"
            logger.info("Using saved answer for: %s", label[:60])
            continue
        unlisted = question_is_unlisted(config, label)
        config_answer = None if unlisted else authoritative_config_answer(config, label, field)
        if (
            config_answer
            and not is_placeholder_answer(config_answer)
            and answer_acceptable_for_field(label, config_answer, field)
        ):
            answers[label] = resolve_fill_answer(config_answer, field, config)
            sources[label] = "config"
            logger.info("Using config answer for: %s", label[:60])
            continue
        if unlisted:
            logger.info("Skill not in skill_years, asking: %s", label[:60])
            continue
        if saved and not is_placeholder_answer(saved):
            flag_rejected_saved_answer(config.base_dir, label, saved)
            logger.info(
                "Saved answer not valid for %s field; regenerating: %s",
                field.get("kind", "text"),
                label[:60],
            )
        needs_draft.append((label, field))

    draft_map = await asyncio.to_thread(
        draft_answers_for_fields,
        config,
        needs_draft,
        company=company,
    )

    for label, field in needs_draft:
        draft = draft_map.get(label, DraftResult())
        sources[label] = draft.source or "typed"
        if is_fact_question(label) and draft.has_answer and draft.source not in RULE_SOURCES:
            # Without a human in the loop, a model's guess about a fact is never filled.
            if defer_new or not (use_confirm_new or use_interactive):
                logger.info("%s may not decide a fact, asking: %s", draft.source or "LLM", label[:60])
                continue

        if verify_free_text and is_free_text_field(field):
            # Open-ended text the user wants to verify: tailor "why join us" per job,
            # otherwise leave unanswered so the caller queues it for manual review.
            if is_why_company_question(label):
                tailored = await asyncio.to_thread(
                    _tailored_join_answer,
                    config,
                    job=job,
                    jd=jd,
                    company=company,
                    job_title=job_title,
                    question=label,
                )
                if tailored and answer_acceptable_for_field(label, tailored, field):
                    answers[label] = tailored
                    logger.info("Tailored join-reason answer for: %s", label[:60])
                else:
                    logger.info("Join-reason unusable; queuing for review: %s", label[:60])
            else:
                logger.info("Free-text question queued for manual verification: %s", label[:60])
            continue

        if defer_new:
            if draft.has_answer and is_new_experience_question(config, label):
                logger.info(
                    "New experience draft (%s, confidence=%.2f): %s",
                    draft.source or "LLM",
                    draft.confidence,
                    label[:60],
                )
            if draft.has_answer:
                fill_value = _fill_from_draft(label, field, draft, config)
                if (
                    fill_value
                    and answer_acceptable_for_field(label, fill_value, field)
                    and _draft_is_fillable(config, label=label, field=field, draft=draft)
                ):
                    answers[label] = fill_value
                    _try_persist_draft(
                        config,
                        label=label,
                        field=field,
                        draft=draft,
                        company=company,
                        job_title=job_title,
                    )
                else:
                    logger.warning(
                        "%s draft not usable / below persist bar for field: %s",
                        draft.source or "Auto",
                        label[:60],
                    )
            else:
                config_answer = authoritative_config_answer(config, label, field)
                if config_answer and answer_acceptable_for_field(label, config_answer, field):
                    stored, fill_value, saved = persist_answer(
                        config.base_dir,
                        label,
                        config_answer,
                        field,
                        config,
                        company=company,
                        job_title=job_title,
                        reviewed=True,
                        source="config",
                    )
                    if fill_value:
                        answers[label] = fill_value
                    if saved:
                        logger.info("Using config answer for: %s", label[:60])
                elif is_new_experience_question(config, label):
                    logger.info(
                        "Deferred new experience question (will queue): %s",
                        label[:60],
                    )
                else:
                    logger.info("Deferred question (will queue): %s", label[:60])
            continue

        if use_confirm_new:
            async with interactive_prompt_lock():
                confirmed = prompt_confirm_new_answer(
                    label,
                    field,
                    draft.fill,
                    job_title=job_title,
                    company=company,
                )
            if not confirmed:
                logger.info("Skipped new question: %s", label[:60])
                continue
            stored, fill_value, saved = persist_answer(
                config.base_dir,
                label,
                confirmed,
                field,
                config,
                company=company,
                job_title=job_title,
                reviewed=True,
                source="confirmed",
            )
            if not saved:
                logger.warning("Could not save confirmed answer for: %s", label[:60])
                continue
            answers[label] = fill_value
            logger.info("Confirmed answer for: %s", label[:60])
            continue

        if draft.has_answer:
            fill_value = _fill_from_draft(label, field, draft, config)
            if not fill_value or not answer_acceptable_for_field(label, fill_value, field):
                logger.warning(
                    "%s answer not usable for field: %s",
                    draft.source or "Auto",
                    label[:60],
                )
                continue
            if not _draft_is_fillable(config, label=label, field=field, draft=draft):
                logger.info(
                    "%s answer below persist bar (confidence=%.2f) — queuing: %s",
                    draft.source or "Auto",
                    draft.confidence,
                    label[:60],
                )
                continue
            answers[label] = fill_value
            if _try_persist_draft(
                config,
                label=label,
                field=field,
                draft=draft,
                company=company,
                job_title=job_title,
            ):
                logger.info("%s answer for: %s", draft.source or "Auto", label[:60])
            continue

        if not use_interactive:
            logger.info("No answer for: %s", label[:60])
            continue

        async with interactive_prompt_lock():
            click.echo(f"\nApplication question: {label}")
            entered = click.prompt("Your answer", default="").strip()
        if not entered:
            continue

        _stored, fill_value, saved = persist_answer(
            config.base_dir,
            label,
            entered,
            field,
            config,
            company=company,
            job_title=job_title,
            reviewed=True,
            source="interactive",
        )
        if not saved:
            logger.warning("Could not save interactive answer for: %s", label[:60])
            continue
        answers[label] = fill_value
    for raw_field in questions:
        label = enrich_field_for_llm(raw_field)["label"]
        value = answers.get(label, "")
        log_answer(label, value, sources.get(label, "draft") if value else "asked")
    return answers
