"""Fill and submit Greenhouse, Lever and Ashby application forms.

Each ``apply_*`` returns True (submitted and confirmed), False (failed: counts as a
technical failure) or None (not for us right now: deferred for answers, or moved to the
apply-by-hand list because of a CAPTCHA, an email code or an off-ATS form).

No CAPTCHA is solved or worked around: when one blocks the submit, the job goes to the
apply-by-hand list. Greenhouse's emailed security code is read from the applicant's own mailbox
(see ``email_code``); without mail access that job goes to the list too.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..config import AppConfig
from ..page_load import goto_settled
from ..utils import JobListing
from .answers import defer_for_answers, gender_option, profile_values, resolve_fields
from .boards import greenhouse_questions
from .email_code import wait_for_code
from .manual import add_manual

logger = logging.getLogger("job_apply")

_DONE_RE = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?"
    r"(successfully )?(submitted|received)|we.ve received your application|successfully submitted",
    re.I,
)
_CODE_RE = re.compile(r"security code|verification code|confirm (it.s|that it.s) you|enter the code", re.I)
_SPAM_RE = re.compile(r"flagged as (possible )?spam|couldn.t submit your application|recaptcha", re.I)
_CLOSED_RE = re.compile(
    r"no longer (accepting|available|open)|position (has been )?(filled|closed)|job not found", re.I
)


def _manual(config: AppConfig, job: JobListing, reason: str, url: str | None = None) -> None:
    add_manual(
        config.base_dir,
        key=f"ats:{job.job_id}",
        url=url or job.url,
        title=job.title,
        company=job.company,
        reason=reason,
        source=str(job.meta.get("ats") or "ats"),
        note=str(job.meta.get("location") or ""),
    )


async def _body(page: Page) -> str:
    try:
        return await page.locator("body").inner_text(timeout=5000)
    except PlaywrightError:  # a timeout, or the page navigating away mid-read
        return ""


async def _captcha_challenge_visible(page: Page) -> bool:
    """A CAPTCHA asking for a human: a visible challenge frame (reCAPTCHA bframe or hCaptcha)."""
    frames = page.locator(
        'iframe[src*="recaptcha"][src*="bframe"], iframe[src*="hcaptcha"][src*="frame=challenge"],'
        ' iframe[src*="hcaptcha"][src*="frame=enclave"]'
    )
    for i in range(await frames.count()):
        # hCaptcha keeps its idle enclave frame full-size on the page with visibility: hidden.
        if not await frames.nth(i).is_visible():
            continue
        box = await frames.nth(i).bounding_box()
        # reCAPTCHA parks its idle challenge frame far above the page (top: -10000px).
        if box and box["width"] > 50 and box["height"] > 50 and box["y"] + box["height"] > 0:
            return True
    return False


def _new_match(pattern: re.Pattern[str], before: str, after: str) -> bool:
    """True when ``after`` has a match of ``pattern`` that ``before`` did not.

    A form page also shows the job description and footer, which can already say "thank you
    for your interest" or "protected by reCAPTCHA": only text that appeared after submit counts.
    """
    old = Counter(m.group(0).lower() for m in pattern.finditer(before))
    new = Counter(m.group(0).lower() for m in pattern.finditer(after))
    return bool(new - old)


async def _page_state(page: Page, errors_selector: str) -> tuple[str, list[str]]:
    """Page text and visible error messages, taken just before submit to compare against."""
    return await _body(page), await _visible_errors(page, errors_selector)


async def _await_outcome(
    page: Page,
    *,
    done_url: re.Pattern[str] | None,
    errors_selector: str,
    before: tuple[str, list[str]],
) -> str:
    """After submit: "done", "code", "captcha", "spam", "errors" or "unknown"."""
    before_text, before_errors = before
    for _ in range(30):
        await page.wait_for_timeout(1000)
        try:
            if done_url and done_url.search(page.url):
                return "done"
            text = await _body(page)
            if _new_match(_DONE_RE, before_text, text):
                return "done"
            if _new_match(_CODE_RE, before_text, text):
                return "code"
            if await _captcha_challenge_visible(page):
                return "captcha"
            if _new_match(_SPAM_RE, before_text, text):
                return "spam"
            if [e for e in await _visible_errors(page, errors_selector) if e not in before_errors]:
                return "errors"
        except PlaywrightError as exc:  # the page navigated mid-check: look again next second
            logger.debug("Outcome check interrupted on %s: %s", page.url, exc)
    return "unknown"


async def _visible_errors(page: Page, selector: str) -> list[str]:
    out = []
    loc = page.locator(selector)
    try:
        for i in range(min(await loc.count(), 30)):
            item = loc.nth(i)
            if await item.is_visible():
                out.append((await item.inner_text(timeout=2000)).strip()[:100])
    except PlaywrightError:
        pass
    return [e for e in out if e]


async def _finish(page: Page, config: AppConfig, job: JobListing, outcome: str, *, errors_selector: str) -> bool | None:
    if outcome == "done":
        return True
    if outcome in ("code", "captcha", "spam"):
        reason = {
            "code": "email verification code",
            "captcha": "CAPTCHA challenge",
            "spam": "flagged by anti-bot check",
        }[outcome]
        _manual(config, job, reason)
        return None
    if outcome == "errors":
        logger.warning(
            "%s form errors on %s: %s", job.meta.get("ats"), job.url, await _visible_errors(page, errors_selector)
        )
        return False
    logger.warning("%s: no confirmation after submit on %s", job.meta.get("ats"), page.url)
    _manual(config, job, "submit not confirmed — check by hand")
    return None


async def _pick_combobox(page: Page, box, answer: str, *, first_if_no_match: bool = False, label: str = "") -> bool:
    """Type into a searchable dropdown and pick the option that matches.

    ``first_if_no_match`` is for place searches, whose best hit comes first in other words. Any other
    dropdown is left blank without a match: the first option could be a wrong answer.

    "Baraut, India" finds nothing in a city search: then the part before the comma is tried.
    """
    options = page.locator('[role="option"]:not(.iti__country):visible')
    count = 0
    for text in dict.fromkeys([answer[:60], answer.split(",", 1)[0].strip()]):
        try:
            await box.click()
            await box.fill("")
            await box.press_sequentially(text, delay=30)
        except Exception:
            return False
        for _ in range(8):  # location searches answer from a server
            await page.wait_for_timeout(400)
            count = await options.count()
            if count:
                break
        if count:
            break
    if not count:
        await page.keyboard.press("Escape")
        return False
    texts = [(await options.nth(i).inner_text()).strip().lower() for i in range(count)]
    index = pick_option_index(answer, texts, label)
    if index is None:
        logger.info("Dropdown has no option for %r, options: %s", answer[:40], texts[:8])
        if not first_if_no_match:
            await page.keyboard.press("Escape")
            return False
        index = 0
    await options.nth(index).click()
    return True


_SOURCE_QUESTION = re.compile(r"\b(hear|heard|find out|found|learn(?:ed)?|come across|source|referred)\b", re.I)
# Best first: the company's own channels, then job boards, then the catch-all.
_SOURCE_PREFERENCE = (
    "career",
    "company website",
    "website",
    "job board",
    "linkedin",
    "online",
    "internet",
    "job posting",
    "other",
)


def pick_option_index(answer: str, texts: list[str], label: str = "") -> int | None:
    """Exact text, else the first option starting with the answer ("India+91" for "India",
    not "British Indian Ocean Territory"), else (only for "how did you hear about us" questions)
    the closest channel on the list, else None."""
    want = answer.strip().lower()
    for i, text in enumerate(texts):
        if text == want:
            return i
    for i, text in enumerate(texts):
        if text.startswith(want):
            return i
    if label and _SOURCE_QUESTION.search(label):
        # "Careers Website" vs "Twilio Careers Site": a source question has no wrong channel,
        # so a near match is safe, and a required one left blank blocks the submit.
        words = {w for w in re.findall(r"[a-z]+", want) if len(w) > 3}
        for i, text in enumerate(texts):
            if words and any(w.rstrip("s") in text for w in words):
                return i
        for keyword in _SOURCE_PREFERENCE:
            for i, text in enumerate(texts):
                if keyword in text:
                    return i
    return None


async def _pick_checkbox(page: Page, name: str, answer: str) -> bool:
    """Tick the checkbox option that matches the answer (Greenhouse multi-select, consent boxes).

    Matches by option label. A consent question has one box ("Acknowledge", "Accept"): its answer
    is the question's sentence, so that one box is ticked. With several boxes and no match, nothing
    is ticked: a guess would answer the question wrongly.
    """
    boxes = page.locator(f'input[type="checkbox"][name="{name}"]')
    count = await boxes.count()
    if not count:
        return False
    texts = [
        (await boxes.nth(i).evaluate("c => (c.labels && c.labels[0] ? c.labels[0].innerText : c.value) || ''")).strip()
        for i in range(count)
    ]
    lowered = [t.lower() for t in texts]
    want = answer.strip().lower()
    index = next((i for i, t in enumerate(lowered) if t == want), None)
    if index is None:
        index = next((i for i, t in enumerate(lowered) if t and want.startswith(t)), None)
    if index is None and count == 1:
        index = 0
    if index is None:
        return False
    box = boxes.nth(index)
    if not await box.is_checked():
        await box.check(force=True)
    return await box.is_checked()


async def _done_before(config: AppConfig, job: JobListing) -> bool:
    """Dry run stops here, before anything is submitted."""
    if config.application.dry_run:
        logger.info(
            "[DRY RUN] Filled %s form for %s @ %s — not submitting", job.meta.get("ats"), job.title, job.company
        )
        return True
    return False


# --------------------------------------------------------------------- Greenhouse

_GH_KIND = {
    "input_text": "input",
    "textarea": "textarea",
    "multi_value_single_select": "select",
    "multi_value_multi_select": "checkbox_group",
    "input_hidden": "",
}
_GH_ERRORS = '[id$="-error"], .helper-text--error, [class*="error-message"]'


_GH_DOM_ID = {"location": "candidate-location"}  # API field name -> input id, where they differ


def greenhouse_demographics(schema: dict, gender: str = "") -> tuple[list[tuple[str, str]], list[str]]:
    """Required self-identification questions: ([(input id, option to pick)], labels with no decline option).

    Gender is answered from application_facts.yaml. The rest is declined; nothing is guessed about the person.
    """
    block = schema.get("demographic_questions") or {}
    declines: list[tuple[str, str]] = []
    stuck: list[str] = []
    for question in block.get("questions") or [] if isinstance(block, dict) else []:
        if not question.get("required"):
            continue
        options = [str(o.get("label") or "") for o in question.get("answer_options") or []]
        decline = gender_option(str(question.get("label") or ""), options, gender) or next(
            (o["label"] for o in question.get("answer_options") or [] if o.get("decline_to_answer")), ""
        )
        if decline:
            declines.append((str(question.get("id")), decline))
        else:
            stuck.append(str(question.get("label") or "").strip())
    return declines, stuck


def greenhouse_fields(schema: dict) -> list[dict[str, Any]]:
    """Form fields from the Greenhouse job API, one per question, keyed by the input id."""
    fields = []
    for question in (schema.get("questions") or []) + (schema.get("location_questions") or []):
        parts = question.get("fields") or []
        if not parts:
            continue
        first = parts[0]
        name = str(first.get("name") or "")
        kind = _GH_KIND.get(str(first.get("type")), "")
        if str(first.get("type")) == "input_file":
            kind = "file"
        if not name or not kind:
            continue
        fields.append(
            {
                "label": str(question.get("label") or "").strip(),
                "name": name,
                "kind": kind,
                "required": bool(question.get("required")),
                "options": [str(v.get("label")) for v in first.get("values") or [] if v.get("label")],
                "has_text_alternative": any(str(p.get("type")) == "textarea" for p in parts[1:]),
                "platform": "greenhouse",
            }
        )
    return [f for f in fields if f["label"]]


async def _enter_code(page: Page, code: str) -> bool:
    """Type the emailed code: one box per character (#security-input-0, -1, ...) or a single box."""
    boxes = page.locator('input[id^="security-input"]:visible, input[autocomplete="one-time-code"]:visible')
    count = await boxes.count()
    if count == len(code):
        for i, char in enumerate(code):
            await boxes.nth(i).fill(char)
    elif count == 1:
        await boxes.first.fill(code)
    else:
        logger.warning("Greenhouse: %d code box(es) for a %d-character code", count, len(code))
        return False
    await page.wait_for_timeout(500)
    return True


async def apply_greenhouse(page: Page, job: JobListing, config: AppConfig) -> bool | None:
    slug, job_id = job.meta["ats_slug"], job.meta["ats_job_id"]
    schema = await asyncio.to_thread(greenhouse_questions, slug, job_id)
    if not schema:
        logger.info("Greenhouse job gone: %s @ %s", job.title, job.company)
        return None
    fields = greenhouse_fields(schema)
    files = [f for f in fields if f["kind"] == "file"]
    questions = [f for f in fields if f["kind"] != "file"]

    if any(f["required"] and f["name"] not in ("resume", "cover_letter") for f in files):
        _manual(config, job, "asks for a file upload besides the resume")
        return None
    if any(f["required"] and f["name"] == "cover_letter" and not f["has_text_alternative"] for f in files):
        _manual(config, job, "cover letter file required")
        return None
    declines, stuck = greenhouse_demographics(schema, profile_values(config)["gender"])
    if stuck:
        _manual(config, job, "required self-identification question with no decline option")
        return None

    answers, missing = await resolve_fields(config, job, questions)
    if missing:
        defer_for_answers(config, job, missing)
        return None

    try:
        await goto_settled(page, job.url)
        on_greenhouse = "greenhouse.io" in urlparse(page.url).netloc
    except PlaywrightError:  # a redirect to the company's own site, blocked by the browser guard
        on_greenhouse = False
    if not on_greenhouse:
        await goto_settled(page, f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={job_id}")
    first_name = page.locator("#first_name")
    if not await first_name.count():
        apply = page.get_by_role("button", name=re.compile(r"^\s*apply", re.I))
        if await apply.count():
            await apply.first.click()
            await page.wait_for_timeout(800)
    if not await first_name.count():
        if _CLOSED_RE.search(await _body(page)):
            return None
        _manual(config, job, "Greenhouse form not found", url=page.url)
        return None

    await page.locator("#resume").set_input_files(str(config.resume_path))
    await page.wait_for_timeout(1500)
    cover = next((f for f in files if f["name"] == "cover_letter" and f["required"]), None)
    if cover:
        from ..cover_letter import build_cover_letter, strip_markdown_emphasis

        note = strip_markdown_emphasis(await build_cover_letter(config, job=job, page=page))
        # Two "Enter manually" buttons (resume, cover letter): the cover letter's is the second.
        manual = page.get_by_role("button", name=re.compile("enter manually", re.I))
        if await manual.count() >= 2:
            await manual.nth(1).click()
        text_box = page.locator("#cover_letter_text")
        if not await text_box.count():
            _manual(config, job, "cover letter required")
            return None
        await text_box.fill(note)

    for field in questions:
        answer = answers.get(field["label"])
        if not answer:
            continue
        if field["kind"] == "checkbox_group":
            if not await _pick_checkbox(page, field["name"], answer):
                logger.info("Greenhouse: could not tick %r for %s", answer[:40], field["label"][:60])
            continue
        control = page.locator(f'[id="{_GH_DOM_ID.get(field["name"], field["name"])}"]')
        if not await control.count():
            continue
        if field["kind"] == "select" or await control.first.get_attribute("role") == "combobox":
            place = field["name"] == "location"
            if not await _pick_combobox(page, control.first, answer, first_if_no_match=place, label=field["label"]):
                logger.info("Greenhouse: could not pick %r for %s", answer[:40], field["label"][:60])
        else:
            await control.first.fill(answer)

    # Phone country picker (not in the API questions) and declined self-identification questions.
    country = page.locator("#country")
    if await country.count() and profile_values(config)["country"]:
        await _pick_combobox(page, country.first, profile_values(config)["country"])
    for input_id, decline in declines:
        box = page.locator(f'[id="{input_id}"]')
        if await box.count() and not await _pick_combobox(page, box.first, decline):
            logger.info("Greenhouse: could not decline self-identification question %s", input_id)
    if declines:
        consent = page.locator('input[type="checkbox"][name*="demographic" i][name*="consent" i]')
        for i in range(await consent.count()):
            await consent.nth(i).check(force=True)

    if await _done_before(config, job):
        return None
    before = await _page_state(page, _GH_ERRORS)
    submitted_at = time.time()
    await page.locator('button[type="submit"]').first.click()
    outcome = await _await_outcome(
        page, done_url=re.compile(r"/confirmation"), errors_selector=_GH_ERRORS, before=before
    )
    if outcome == "code":
        code = await wait_for_code(config, job.company, submitted_at)
        before = await _page_state(page, _GH_ERRORS)
        if code and await _enter_code(page, code):
            await page.locator('button[type="submit"]').first.click()
            outcome = await _await_outcome(
                page, done_url=re.compile(r"/confirmation"), errors_selector=_GH_ERRORS, before=before
            )
    return await _finish(page, config, job, outcome, errors_selector=_GH_ERRORS)


# -------------------------------------------------------------------------- Lever

_LV_KIND = {
    "text": "input",
    "textarea": "textarea",
    "dropdown": "select",
    "multiple-choice": "radio",
    "multiple-select": "checkbox_group",
}
_LV_ERRORS = ".error-message:visible, .application-error:visible"
_LV_STANDARD = {
    "name": "Full name",
    "email": "Email",
    "phone": "Phone",
    "org": "Current company",
    "urls[LinkedIn]": "LinkedIn",
    "urls[GitHub]": "GitHub",
    "urls[Portfolio]": "Portfolio",
}


def lever_fields(cards: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Fields of Lever's custom question cards (the JSON in each ``[baseTemplate]`` input)."""
    fields = []
    for name, raw in cards:
        card_id = name.removeprefix("cards[").split("]", 1)[0]
        try:
            template = json.loads(raw)
        except ValueError:
            continue
        for index, item in enumerate(template.get("fields") or []):
            kind = _LV_KIND.get(str(item.get("type")))
            if not kind:
                continue
            fields.append(
                {
                    "label": str(item.get("text") or "").strip(),
                    "name": f"cards[{card_id}][field{index}]",
                    "kind": kind,
                    "required": bool(item.get("required")),
                    "options": [str(o.get("text")) for o in item.get("options") or [] if o.get("text")],
                    "platform": "lever",
                }
            )
    return [f for f in fields if f["label"]]


async def apply_lever(page: Page, job: JobListing, config: AppConfig) -> bool | None:
    await goto_settled(page, job.url)
    if not await page.locator('input[name="email"]').count():
        if _CLOSED_RE.search(await _body(page)) or "/apply" not in page.url:
            return None
        _manual(config, job, "Lever form not found", url=page.url)
        return None

    cards = await page.evaluate(
        "() => [...document.querySelectorAll('input[name$=\"[baseTemplate]\"]')].map(e => [e.name, e.value])"
    )
    questions = lever_fields(cards)
    location_box = page.locator('input[name="location"]')
    location_required = (
        await location_box.count() > 0 and await location_box.first.get_attribute("required") is not None
    )
    standard = [
        {"label": label, "name": name, "kind": "input", "required": False, "platform": "lever"}
        for name, label in _LV_STANDARD.items()
        if await page.locator(f'input[name="{name}"]').count()
    ]
    if location_required:
        standard.append({"label": "Current location", "name": "location", "kind": "input", "required": True})
    answers, missing = await resolve_fields(config, job, standard + questions)
    if missing:
        defer_for_answers(config, job, missing)
        return None

    # Resume first: Lever parses it and pre-fills fields, which the answers below then overwrite.
    await page.locator("#resume-upload-input").set_input_files(str(config.resume_path))
    try:
        # The upload label only: a page's AI-use notice can also mention "analyzing resumes".
        analyzing = page.locator(".resume-upload-label", has_text=re.compile(r"analy[sz]ing resume", re.I))
        await analyzing.wait_for(state="hidden", timeout=30000)
    except PlaywrightTimeout:
        logger.info("Lever: resume analysis still running on %s", job.url)

    for field in standard:
        answer = answers.get(field["label"])
        if not answer:
            continue
        box = page.locator(f'input[name="{field["name"]}"]').first
        if field["name"] == "location":
            # The suggestions only load on typed keys; a pick fills the hidden selectedLocation.
            await box.fill("")
            await box.press_sequentially(answer, delay=50)
            suggestion = page.locator(".dropdown-results .dropdown-location").first
            try:
                await suggestion.wait_for(state="visible", timeout=6000)
                await suggestion.click()
            except PlaywrightTimeout:
                logger.info("Lever: no location suggestion for %r", answer)
        else:
            await box.fill(answer)

    for field in questions:
        answer = answers.get(field["label"])
        if not answer:
            continue
        name = field["name"]
        if field["kind"] == "select":
            try:
                await page.locator(f'select[name="{name}"]').select_option(label=answer, timeout=5000)
            except PlaywrightError:  # no option with exactly that text: left for the form to flag
                logger.info("Lever: no option %r for %s", answer[:40], field["label"][:60])
        elif field["kind"] in ("radio", "checkbox_group"):
            value = answer.replace("\\", "\\\\").replace('"', '\\"')
            choice = page.locator(f'input[name="{name}"][value="{value}"]')
            if await choice.count():
                await choice.first.check(force=True)
        else:
            await page.locator(f'[name="{name}"]').first.fill(answer)

    if await _done_before(config, job):
        return None
    before = await _page_state(page, _LV_ERRORS)
    await page.locator("#btn-submit").click()
    outcome = await _await_outcome(page, done_url=re.compile(r"/thanks"), errors_selector=_LV_ERRORS, before=before)
    return await _finish(page, config, job, outcome, errors_selector=_LV_ERRORS)


# -------------------------------------------------------------------------- Ashby

_AB_ERRORS = '[class*="error" i]:not([class*="errorBoundary" i])'
_AB_DISCOVER = r"""
() => [...document.querySelectorAll('.ashby-application-form-field-entry')].map((entry, index) => {
  const labelEl = entry.querySelector('label');
  const label = (labelEl || {}).innerText || '';
  const q = (sel) => [...entry.querySelectorAll(sel)];
  const required = !!entry.querySelector('[required], [aria-required="true"]') || /\*\s*$/.test(label.trim())
    || /required/i.test((labelEl || {}).className || '');
  let kind = 'input', options = [];
  if (q('input[type=file]').length) kind = 'file';
  else if (q('button[data-option]').length) {  // Yes/No toggle (backed by a hidden checkbox)
    kind = 'yesno'; options = q('button[data-option]').map(b => b.innerText.trim());
  }
  else if (q('textarea').length) kind = 'textarea';
  else if (q('input[role=combobox]').length) kind = 'combobox';
  else if (q('input[type=radio]').length || q('input[type=checkbox]').length) {
    const boxes = q('input[type=radio], input[type=checkbox]');
    kind = boxes[0].type === 'radio' ? 'radio' : 'checkbox_group';
    options = boxes.map(b => (b.closest('label') || b.parentElement).innerText.trim()).filter(Boolean);
  }
  const numeric = q('input[type=number]').length > 0;
  return { index, label: label.replace(/\*\s*$/, '').trim(), kind, options, required, numeric };
})
"""


async def apply_ashby(page: Page, job: JobListing, config: AppConfig) -> bool | None:
    await goto_settled(page, job.url)
    name_box = page.locator("#_systemfield_name")
    try:
        await name_box.wait_for(state="visible", timeout=15000)
    except PlaywrightTimeout:
        if _CLOSED_RE.search(await _body(page)):
            return None
        _manual(config, job, "Ashby form not found", url=page.url)
        return None

    entries = await page.evaluate(_AB_DISCOVER)
    files = [e for e in entries if e["kind"] == "file"]
    if any(e["required"] and not re.search(r"resume|cv", e["label"], re.I) for e in files):
        _manual(config, job, "asks for a file upload besides the resume")
        return None
    as_kind = {"combobox": "select", "yesno": "radio"}
    questions = [
        {**e, "kind": as_kind.get(e["kind"], e["kind"]), "widget": e["kind"], "platform": "ashby"}
        for e in entries
        if e["kind"] != "file" and e["label"]
    ]
    answers, missing = await resolve_fields(config, job, questions)
    if missing:
        defer_for_answers(config, job, missing)
        return None

    await page.locator("#_systemfield_resume").set_input_files(str(config.resume_path))
    await page.wait_for_timeout(2500)

    # Autofill from the resume can add or reorder entries: find each row again by its label.
    index_by_label = {e["label"]: e["index"] for e in await page.evaluate(_AB_DISCOVER)}
    rows = page.locator(".ashby-application-form-field-entry")
    for field in questions:
        answer = answers.get(field["label"])
        if not answer or field["label"] not in index_by_label:
            continue
        row = rows.nth(index_by_label[field["label"]])
        widget = field["widget"]
        if widget == "combobox":
            place = bool(re.search(r"\b(location|city|country|located|based)\b", field["label"], re.I))
            box = row.locator("input[role=combobox]").first
            if not await _pick_combobox(page, box, answer, first_if_no_match=place, label=field["label"]):
                logger.info("Ashby: could not pick %r for %s", answer[:40], field["label"][:60])
        elif widget == "yesno":
            await row.locator(f'button[data-option="{answer.strip().lower()}"]').first.click()
        elif widget in ("radio", "checkbox_group"):
            await row.get_by_text(answer, exact=True).first.click()
        elif widget == "textarea":
            await row.locator("textarea").first.fill(answer)
        else:
            await row.locator("input").first.fill(answer)

    if await _done_before(config, job):
        return None
    before = await _page_state(page, _AB_ERRORS)
    await page.get_by_role("button", name=re.compile(r"submit application", re.I)).first.click()
    outcome = await _await_outcome(page, done_url=None, errors_selector=_AB_ERRORS, before=before)
    return await _finish(page, config, job, outcome, errors_selector=_AB_ERRORS)
