"""Fuller candidate dossier and answering rules for ``llm.provider: anthropic``.

A large hosted model can read everything we know about the candidate; the short
context used for small local models leaves most of it out.
"""

from __future__ import annotations

import logging
from datetime import date

import yaml

from .config import AppConfig

logger = logging.getLogger("job_apply")

ACCURACY_RULES = """
=== HOW TO ANSWER ACCURATELY ===
Sources, strongest first: (1) skill_years and application facts, (2) resume facts,
(3) similar past answers. Past answers can be wrong or stale: never follow one that conflicts with 1-2.
1. Read exactly what is asked: total vs relevant vs one named skill; current vs expected; a minimum
   ("do you have 5+ years") means compare the true number with it.
2. Total experience is total_experience_years from the resume facts. Never add the 2016-2022 UPSC
   preparation to work experience.
3. Years for a skill: use skill_years. For a skill not listed, count only roles whose highlights show it,
   without counting overlapping contracts twice. No evidence means 0 or No. A related tool is not the same
   tool (AWS is not Azure, Node.js is not React).
4. Several items in one yes/no question: Yes only if the profile supports the main ones.
5. Never claim a tool, employer, certificate, clearance, visa or number that the profile does not show.
   An honest No beats an unsupported Yes.
6. Location, relocation, shifts, start date and work mode follow the application facts.
7. If the profile cannot settle it, give your best answer with confidence below 0.5.
8. Confidence 0.95 or higher only when the profile states or directly implies the answer.
9. Never round experience up. When a source says 5 years total but the resume facts say
   total_experience_years, the resume facts win.

Output: exactly one JSON object and nothing else, no reasoning outside it. For a Yes/No question
"canonical" is the same Yes or No as "answer", never a number or a fact.
=== END ===
""".strip()


def full_dossier(config: AppConfig) -> str:
    parts = [f"Today's date: {date.today().isoformat()}"]
    for name in ("application_facts.yaml", "resume_facts.yaml"):
        path = config.base_dir / "profile" / name
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        # Identity numbers are filled by rules; the model never needs them.
        for key in ("pan", "pan_card_no", "uan", "skip_companies"):
            data.pop(key, None)
        parts.append(f"=== {name} ===\n{yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=200)}")
    return "\n\n".join(parts)
