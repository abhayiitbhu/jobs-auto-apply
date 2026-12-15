"""Measure how often the answer model gets screening questions right.

The gold set comes from saved answers that you typed or that came from your
profile (user_memory sources manual, config and cleanup), with
memory_corrections.json winning over them. It is written once to
data/eval/answer_gold.jsonl and reused, so runs stay comparable.

Each question goes through the same steps as a real apply (rule and config
hints, similar past answers, one model call), except that the question's own
saved entry is left out of the similar answers: in a real run an exact match
is answered from memory and never reaches the model.
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import AppConfig
from .memory import load_memory
from .question_groups import classify_question

GOLD_SOURCES = frozenset({"manual", "config", "cleanup"})
# Longer answers are free text: there is no single right wording to compare with.
MAX_GOLD_ANSWER_CHARS = 40

_UNITS = re.compile(r"(?:(?<=\d)|\b)(years?|yrs?|lpa|lakhs?|days?|months?)\b")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class GoldItem:
    question: str
    answer: str
    group: str
    # Saved questions (lowercased) that belong to this answer; never shown as examples.
    exclude: list[str] = field(default_factory=list)


@dataclass
class EvalRow:
    question: str
    gold: str
    predicted: str
    confidence: float
    correct: bool
    group: str
    rule_hint: bool
    examples: int
    source: str = "model"


def _norm_question(text: str) -> str:
    return " ".join(str(text).lower().split())


def _family(group: str) -> str:
    return group.split(":", 1)[0]


def eval_dir(config: AppConfig) -> Path:
    return config.base_dir / "data" / "eval"


def gold_path(config: AppConfig) -> Path:
    return eval_dir(config) / "answer_gold.jsonl"


def _load_corrections(config: AppConfig) -> dict[str, str]:
    path = config.memory_corrections_path
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    answers = raw.get("manual_answers") or {}
    return {str(q).strip(): str(a).strip() for q, a in answers.items() if str(q).strip() and str(a).strip()}


def build_gold_set(config: AppConfig, *, limit: int = 150, seed: int = 7) -> list[GoldItem]:
    """Pick up to ``limit`` saved answers, spread evenly over question families."""
    entries = load_memory(config.base_dir, config).get("question_answers", {})
    corrections = {_norm_question(q): a for q, a in _load_corrections(config).items()}

    items: dict[str, GoldItem] = {}
    for entry in entries.values() if isinstance(entries, dict) else []:
        if not isinstance(entry, dict):
            continue
        question = str(entry.get("question", "")).strip()
        answer = str(entry.get("answer", "")).strip()
        if not question or not answer:
            continue
        variants = {_norm_question(question)} | {
            _norm_question(e) for e in entry.get("examples") or [] if str(e).strip()
        }
        corrected = next((corrections[v] for v in variants if v in corrections), None)
        if corrected is None:
            if entry.get("source") not in GOLD_SOURCES or len(answer) > MAX_GOLD_ANSWER_CHARS:
                continue
        else:
            answer = corrected
        items[_norm_question(question)] = GoldItem(
            question=question,
            answer=answer,
            group=classify_question(question),
            exclude=sorted(variants),
        )

    for question, answer in _load_corrections(config).items():
        key = _norm_question(question)
        if key not in items and not any(key in item.exclude for item in items.values()):
            items[key] = GoldItem(question, answer, classify_question(question), [key])

    # Round-robin over families so "years of <skill>" questions don't crowd out the rest.
    rng = random.Random(seed)
    by_family: dict[str, list[GoldItem]] = defaultdict(list)
    for item in items.values():
        by_family[_family(item.group)].append(item)
    for bucket in by_family.values():
        rng.shuffle(bucket)
    picked: list[GoldItem] = []
    families = sorted(by_family)
    while len(picked) < limit and any(by_family[f] for f in families):
        for fam in families:
            if by_family[fam] and len(picked) < limit:
                picked.append(by_family[fam].pop())
    return picked


def save_gold(config: AppConfig, items: list[GoldItem]) -> Path:
    path = gold_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(asdict(i), ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
    return path


def load_gold(config: AppConfig) -> list[GoldItem]:
    path = gold_path(config)
    if not path.exists():
        return []
    return [GoldItem(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _clean(text: str) -> str:
    text = _UNITS.sub(" ", str(text).lower())
    text = re.sub(r"[^\w.+#/ -]", " ", text)
    return " ".join(text.split()).strip(" .-")


def _range_contains(gold: str, predicted: str) -> bool | None:
    """Gold option labels like "0-5yrs", "3 to 5 years" or "less than 3 years" hold a number range."""
    found = _NUMBER.search(predicted)
    if found is None:
        return None
    value = float(found.group())
    span = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*\+?", gold)
    if span:
        return float(span.group(1)) <= value <= float(span.group(2))
    bound = re.fullmatch(r"(less than|under|below|more than|over|above)\s+(\d+(?:\.\d+)?)", gold)
    if bound:
        limit = float(bound.group(2))
        return value < limit if bound.group(1) in ("less than", "under", "below") else value > limit
    return None


def score_answer(predicted: str, gold: str) -> bool:
    """Yes/No must match, numbers may differ by 0.5 (forms round years), text must match or contain."""
    p, g = _clean(predicted), _clean(gold)
    if not p or not g:
        return False
    if g in ("yes", "no"):
        return p.split()[0] == g
    if (g == "0" and "immediate" in p) or ("immediate" in g and p == "0"):  # notice period
        return True
    in_range = _range_contains(g, p)
    if in_range is not None:
        return in_range
    if re.fullmatch(r"-?\d+(?:\.\d+)?", g):
        found = _NUMBER.search(p)
        return bool(found) and abs(float(found.group()) - float(g)) <= 0.5
    if p == g:
        return True
    return min(len(p), len(g)) >= 3 and (g in p or p in g)


def _answer_one(config: AppConfig, item: GoldItem, *, model_only: bool = False) -> EvalRow:
    from .answers.draft import _llm_draft_for_field, _rag_hint_from_context, _try_rule_rag_from_context
    from .answers.free_tier import _best_similar_match, collect_free_tier_context, similar_answers_for_question
    from .answers.vector_answer import try_vector_auto_answer
    from .llm_answers import generate_llm_decision

    field_spec: dict[str, Any] = {"kind": "text", "label": item.question}
    ctx = collect_free_tier_context(config, question=item.question, field=field_spec)
    ctx.similar_answers = similar_answers_for_question(config, item.question, exclude=frozenset(item.exclude))
    ctx.vector_best = _best_similar_match(config, item.question, ctx.similar_answers, require_same_group=True)
    rule_hint = bool(ctx.rag_auto or ctx.config_hint)

    def row(predicted: str, confidence: float, source: str) -> EvalRow:
        return EvalRow(
            question=item.question,
            gold=item.answer,
            predicted=predicted,
            confidence=confidence,
            correct=score_answer(predicted, item.answer),
            group=item.group,
            rule_hint=rule_hint,
            examples=len(ctx.similar_answers or []),
            source=source,
        )

    if model_only:
        decision = generate_llm_decision(
            config,
            question=item.question,
            field=field_spec,
            similar_answers=ctx.similar_answers,
            rag_hint=_rag_hint_from_context(ctx),
            free_tier=ctx,
        )
        return row(decision.answer if decision else "", float(decision.confidence) if decision else 0.0, "model")

    # Same order as a real apply: rules, a near-identical past answer, then the model.
    rule = _try_rule_rag_from_context(config, ctx, question=item.question, field=field_spec)
    if rule and rule.has_answer:
        return row(rule.fill or "", rule.confidence, "rule")
    if ctx.vector_best is not None:
        vector = try_vector_auto_answer(config, item.question, field_spec, vector_best=ctx.vector_best)
        if vector:
            return row(vector[0], vector[3], "past_answer")
    draft = _llm_draft_for_field(config, question=item.question, field=field_spec, free_tier=ctx)
    if draft.has_answer:
        return row(draft.fill or "", draft.confidence, "model")
    # Nothing confident enough: a real apply sends the question to the pending queue.
    return row("", 0.0, "pending")


def run_eval(
    config: AppConfig,
    items: list[GoldItem],
    *,
    model_only: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> list[EvalRow]:
    from .llm_answers import clear_profile_context_cache

    clear_profile_context_cache()
    rows: list[EvalRow] = []
    for i, item in enumerate(items, 1):
        rows.append(_answer_one(config, item, model_only=model_only))
        if progress:
            progress(i, len(items))
    return rows


def summarize(config: AppConfig, rows: list[EvalRow]) -> dict[str, Any]:
    def acc(subset: list[EvalRow]) -> dict[str, Any]:
        n = len(subset)
        right = sum(r.correct for r in subset)
        return {"n": n, "correct": right, "accuracy": round(right / n, 3) if n else None}

    sure = [r for r in rows if r.confidence >= config.llm.min_confidence]
    filled = [r for r in rows if r.predicted]
    families: dict[str, list[EvalRow]] = defaultdict(list)
    sources: dict[str, list[EvalRow]] = defaultdict(list)
    for r in rows:
        families[_family(r.group)].append(r)
        sources[r.source].append(r)
    return {
        "all": acc(rows),
        "no_rule_hint": acc([r for r in rows if not r.rule_hint]),
        "unanswered": sum(1 for r in rows if not r.predicted),
        # Answers that would go into a form; a wrong one here is the costly mistake.
        "filled": {**acc(filled), "wrong": sum(1 for r in filled if not r.correct)},
        # What would be filled without a second check: confidence at or above min_confidence.
        "confident": {**acc(sure), "share": round(len(sure) / len(rows), 3) if rows else None},
        "avg_examples": round(sum(r.examples for r in rows) / len(rows), 1) if rows else 0,
        "sources": {s: acc(rs) for s, rs in sorted(sources.items())},
        "families": {f: acc(rs) for f, rs in sorted(families.items(), key=lambda kv: -len(kv[1]))},
    }


def save_run(config: AppConfig, label: str, rows: list[EvalRow], summary: dict[str, Any]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    name = re.sub(r"[^\w.-]+", "-", label).strip("-") or "run"
    path = eval_dir(config) / "runs" / f"{stamp}-{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "label": label,
        "at": stamp,
        "model": config.llm.model,
        "rag_top_k": config.llm.rag_top_k,
        "rag_min_score": config.llm.rag_min_score,
        "summary": summary,
        "rows": [asdict(r) for r in rows],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def compare_runs(before: Path, rows: list[EvalRow]) -> tuple[list[dict[str, Any]], list[EvalRow]]:
    """Questions a new run got right that ``before`` got wrong, and the reverse."""
    old = {r["question"]: r for r in json.loads(before.read_text(encoding="utf-8"))["rows"]}
    fixed: list[EvalRow] = []
    broken: list[dict[str, Any]] = []
    for row in rows:
        prev = old.get(row.question)
        if prev is None:
            continue
        if row.correct and not prev["correct"]:
            fixed.append(row)
        elif prev["correct"] and not row.correct:
            broken.append({**prev, "now": row.predicted})
    return broken, fixed
