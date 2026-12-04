"""LLM layer: turn a PDF of a blank clinical form into a provider-neutral DraftModel.

Both providers fill the same NON-recursive schema (items are a question or a group of
leaf questions). convert.py turns it into CARE question dicts. Nothing here saves data.

Failures raise DraftError subclasses carrying the HTTP status the view returns.
"""

import base64
import hashlib
import os
from typing import Literal

import anthropic
from django.core.cache import cache
from google import genai
from google.auth.exceptions import DefaultCredentialsError
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from vg_care_ai.settings import plugin_settings


class DraftError(Exception):
    status = 502

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ProviderNotConfiguredError(DraftError):
    status = 503


class ProviderFailedError(DraftError):
    status = 502


# Structured-type questions are excluded on purpose; "quantity" is downgraded to decimal
# by convert.py because CARE requires answer options for it.
DraftType = Literal[
    "boolean",
    "decimal",
    "integer",
    "string",
    "text",
    "display",
    "date",
    "dateTime",
    "time",
    "choice",
    "quantity",
]


class DraftOption(BaseModel):
    value: str
    display: str


class DraftEnableWhen(BaseModel):
    question: str = Field(description="link_id of another question")
    operator: Literal["exists", "equals", "not_equals"]
    answer: str = Field(description="Option value, or 'true'/'false', or text")


class DraftQuestion(BaseModel):
    link_id: str = Field(description="Short unique snake_case id")
    text: str
    type: DraftType
    required: bool
    repeats: bool
    options: list[DraftOption]
    unit_hint: str | None = Field(description="UCUM unit for numeric fields")
    enable_when: list[DraftEnableWhen]
    loinc_code: str | None = Field(description="Only when certain")
    loinc_display: str | None


class DraftGroup(BaseModel):
    link_id: str
    text: str
    questions: list[DraftQuestion]


class DraftItem(BaseModel):
    """Exactly one of `question` / `group` is set."""

    question: DraftQuestion | None
    group: DraftGroup | None


class DraftModel(BaseModel):
    title: str
    description: str | None
    items: list[DraftItem]
    warnings: list[str]


SYSTEM_PROMPT = """\
You convert a PDF of a BLANK paper clinical form into a questionnaire draft.

- Transcribe the form's fields into questions faithfully, keeping the original section order and labels. Sections become groups; a group holds leaf questions only (no nested groups).
- Use type "choice" with options for checkbox and radio rows. Each option has a value and a display label.
- A "Normal / Abnormal" style item becomes a choice question, followed by a text question "details" whose enable_when is {question: <that link_id>, operator: "equals", answer: "Abnormal"}.
- Use type "display" for headings and instructions.
- Never invent fields. Only include what is printed on the form.
- Never copy filled-in patient data. The form should be blank. If handwriting or patient identifiers (names, ids, dates of birth, phone numbers) appear, ignore the values and add a warning.
- Numeric vitals and measurements are type "decimal" with unit_hint as a UCUM code (e.g. "mm[Hg]", "Cel", "/min", "kg").
- Set loinc_code (and loinc_display) only when you are certain; otherwise leave them null.
- link_id values are short, unique, lowercase snake_case. enable_when must refer to a link_id defined earlier.
- Set required true only if the form marks the field as mandatory. repeats is true only for fields that accept several entries.
- Put anything you could not represent faithfully into warnings.
"""


def _instruction(title: str) -> str:
    hint = f" The user suggests the title: {title[:200]!r}." if title else ""
    return f"Draft a questionnaire from the attached blank form.{hint}"


def _call_anthropic(pdf: bytes, title: str) -> tuple[DraftModel, str]:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ProviderNotConfiguredError("Anthropic provider is not configured")
    model = plugin_settings.VG_AI_ANTHROPIC_MODEL
    client = anthropic.Anthropic()
    try:
        response = client.messages.parse(
            model=model,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "document",
                            "source": {
                                "type": "base64",
                                "media_type": "application/pdf",
                                "data": base64.standard_b64encode(pdf).decode(),
                            },
                        },
                        {"type": "text", "text": _instruction(title)},
                    ],
                }
            ],
            output_format=DraftModel,
        )
    except anthropic.RateLimitError as e:
        raise ProviderFailedError("The AI provider is rate limiting requests") from e
    except anthropic.APIStatusError as e:
        msg = f"The AI provider returned an error ({e.status_code})"
        raise ProviderFailedError(msg) from e
    except anthropic.APIConnectionError as e:
        raise ProviderFailedError("Could not reach the AI provider") from e

    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) or "unspecified"
        msg = f"The model refused this document (category: {category})"
        raise ProviderFailedError(msg)
    if response.stop_reason == "max_tokens":
        raise ProviderFailedError(
            "The form is too long for the model to draft in one pass"
        )
    if response.parsed_output is None:
        raise ProviderFailedError("The model returned no usable output")
    return response.parsed_output, model


def _call_vertex(pdf: bytes, title: str) -> tuple[DraftModel, str]:
    project = plugin_settings.VG_AI_GCP_PROJECT
    if not project:
        raise ProviderNotConfiguredError("Vertex provider is not configured")
    model = plugin_settings.VG_AI_GEMINI_MODEL
    try:
        client = genai.Client(
            vertexai=True, project=project, location=plugin_settings.VG_AI_GCP_LOCATION
        )
        resp = client.models.generate_content(
            model=model,
            contents=[
                types.Part.from_bytes(data=pdf, mime_type="application/pdf"),
                _instruction(title),
            ],
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=DraftModel,
            ),
        )
    except DefaultCredentialsError as e:
        raise ProviderNotConfiguredError(
            "Vertex provider has no GCP credentials"
        ) from e
    except genai_errors.APIError as e:
        msg = f"The AI provider returned an error ({e.code})"
        raise ProviderFailedError(msg) from e

    finish = resp.candidates[0].finish_reason if resp.candidates else None
    if finish == types.FinishReason.MAX_TOKENS:
        raise ProviderFailedError(
            "The form is too long for the model to draft in one pass"
        )
    if not resp.text:
        raise ProviderFailedError("The model returned no output (possibly blocked)")
    try:
        return DraftModel.model_validate_json(resp.text), model
    except ValidationError as e:
        raise ProviderFailedError(
            "The model returned output that does not match the schema"
        ) from e


PROVIDERS = {"anthropic": _call_anthropic, "vertex": _call_vertex}


DRAFT_CACHE_SECONDS = 24 * 60 * 60
# Bump to drop every cached draft (e.g. after a prompt or schema change).
DRAFT_CACHE_VERSION = "2"


def generate_draft(provider: str, pdf: bytes, title: str, convert=None, scope=""):
    """Return (draft, model name), or (convert(draft), model name) when given.

    Re-uploading the same PDF (same provider, model and title hint) within a day
    reuses the earlier model output instead of paying for a second call. Output is
    cached only after `convert` succeeds, so a draft that fails conversion is
    re-asked on retry. Prompt caching doesn't help here: the system prompt is below
    the minimum cacheable prefix and every PDF differs. `scope` (the facility) keeps
    one facility's drafts out of another's cache.
    """
    model_setting = (
        plugin_settings.VG_AI_ANTHROPIC_MODEL
        if provider == "anthropic"
        else plugin_settings.VG_AI_GEMINI_MODEL
    )
    digest = hashlib.sha256(
        pdf + f"\0{provider}\0{model_setting}\0{title}\0{scope}".encode()
    ).hexdigest()
    key = f"vg_care_ai:draft:v{DRAFT_CACHE_VERSION}:{digest}"
    convert = convert or (lambda draft: draft)
    if hit := cache.get(key):
        return convert(DraftModel.model_validate_json(hit["draft"])), hit["model"]
    draft, model = PROVIDERS[provider](pdf, title)
    result = convert(draft)
    cache.set(
        key, {"draft": draft.model_dump_json(), "model": model}, DRAFT_CACHE_SECONDS
    )
    return result, model
