"""Convert a provider-neutral DraftModel into CARE questionnaire write-shape dicts.

Every question is validated through CARE's pydantic `Question`. Code and unit are checked
separately: their valueset lookup may reach the terminology server, so a failure there
drops the code/unit into `warnings` instead of failing the draft.
"""

import re
import uuid

from pydantic import ValidationError

from care.emr.resources.questionnaire.spec import Question
from vg_care_ai.llm import DraftError, DraftModel, DraftQuestion, ProviderFailedError

SLUG_MAX = 50  # SlugType max_length
SLUG_MIN = 5  # SlugType min_length
UCUM = "http://unitsofmeasure.org"
LOINC = "http://loinc.org"


def snake(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def make_slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:SLUG_MAX].strip("-")
    return slug if len(slug) >= SLUG_MIN else "draft-form"


class _Builder:
    def __init__(self):
        self.warnings: list[str] = []
        self.link_ids: dict[str, str] = {}  # model's link_id -> final unique link_id
        self.types: dict[str, str] = {}  # final link_id -> type
        self.used: set[str] = set()

    def link_id(self, hint: str, text: str) -> str:
        base = snake(hint) or snake(text)[:40] or "question"
        final, n = base, 2
        while final in self.used:
            final, n = f"{base}_{n}", n + 1
        self.used.add(final)
        self.link_ids.setdefault(hint, final)
        return final

    def enable_when(self, q: DraftQuestion) -> list[dict]:
        out = []
        for ew in q.enable_when:
            target = self.link_ids.get(ew.question)
            if not target:
                self.warnings.append(
                    f"Dropped a condition on '{q.text}': unknown question '{ew.question}'"
                )
                continue
            answer = ew.answer
            if ew.operator != "exists" and self.types.get(target) == "boolean":
                answer = ew.answer.strip().lower() == "true"
            elif ew.operator == "exists":
                answer = True
            out.append({"question": target, "operator": ew.operator, "answer": answer})
        return out

    def leaf(self, q: DraftQuestion) -> dict:
        type_ = q.type
        options = [
            {"value": o.value.strip(), "display": o.display.strip()}
            for o in q.options
            if o.value.strip()
        ]
        if type_ == "quantity":
            type_ = "decimal"
        if type_ == "choice" and not options:
            self.warnings.append(f"'{q.text}' had no options and was made a text field")
            type_ = "string"
        link_id = self.link_id(q.link_id, q.text)
        self.types[link_id] = type_
        d: dict = {
            "id": str(uuid.uuid4()),
            "link_id": link_id,
            "text": q.text.strip(),
            "type": type_,
            "required": q.required,
            "repeats": q.repeats,
            "is_observation": type_ != "display",
            "questions": [],
            "styling_metadata": {},
        }
        if type_ == "choice":
            d["answer_option"] = options
        ew = self.enable_when(q)
        if ew:
            d["enable_when"] = ew
            d["enable_behavior"] = "all"
        if q.unit_hint and type_ in ("decimal", "integer"):
            d["unit"] = {"system": UCUM, "code": q.unit_hint, "display": q.unit_hint}
        if q.loinc_code and type_ != "display":
            d["code"] = {
                "system": LOINC,
                "code": q.loinc_code,
                "display": q.loinc_display or q.text.strip(),
            }
        return self.validate(d)

    def validate(self, d: dict) -> dict:
        """Validate `d` as a CARE Question; drop code/unit on a valueset failure."""
        try:
            Question.model_validate(d)
            return d
        except ValidationError as e:
            if not (d.get("code") or d.get("unit")):
                msg = f"Draft question '{d['text']}' is invalid: {e.errors()[0]['msg']}"
                raise ProviderFailedError(msg) from e
        for key in ("code", "unit"):
            if d.pop(key, None):
                self.warnings.append(f"Dropped {key} on '{d['text']}': not validated")
        return self.validate(d)

    def group(self, link_id: str, text: str, children: list[dict]) -> dict:
        d = {
            "id": str(uuid.uuid4()),
            "link_id": link_id,
            "text": text.strip(),
            "type": "group",
            "required": False,
            "repeats": False,
            "questions": children,
            "styling_metadata": {"containerClasses": "col-span-2"},
        }
        # Children are already validated; strip code/unit so the group check never
        # re-runs their (possibly networked) lookups.
        shell = {
            **d,
            "questions": [
                {k: v for k, v in c.items() if k not in ("code", "unit")}
                for c in children
            ],
        }
        try:
            Question.model_validate(shell)
        except ValidationError as e:
            msg = f"Draft group '{text}' is invalid: {e.errors()[0]['msg']}"
            raise ProviderFailedError(msg) from e
        return d


def to_questionnaire(draft: DraftModel, title_hint: str = "") -> tuple[dict, list[str]]:
    """Return (questionnaire dict in CARE write shape, warnings). Raises DraftError."""
    b = _Builder()
    b.warnings.extend(draft.warnings)
    questions: list[dict] = []
    for item in draft.items:
        if bool(item.question) == bool(item.group):
            b.warnings.append("Skipped an item that was neither a question nor a group")
        elif item.question:
            questions.append(b.leaf(item.question))
        else:
            g = item.group
            link_id = b.link_id(g.link_id, g.text)
            children = [b.leaf(q) for q in g.questions]
            if children:
                questions.append(b.group(link_id, g.text, children))
    if not questions:
        raise DraftError("The model found no fields in this document")
    title = (title_hint or draft.title).strip() or "Untitled form"
    return {
        "title": title,
        "slug": make_slug(title),
        "description": draft.description,
        "status": "draft",
        "subject_type": "encounter",
        "questions": questions,
    }, b.warnings
