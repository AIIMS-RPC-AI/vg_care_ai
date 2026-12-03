# vg_care_ai

CARE backend plug that turns a PDF of a **blank** paper clinical form into a **draft** CARE
questionnaire (JSON) using an LLM. It returns JSON only and never saves a questionnaire:
review the result, then import it through the questionnaire builder's JSON import.

## Endpoint

`POST /api/vg_care_ai/questionnaire/draft/` (multipart, authenticated)

| Field      | Required | Notes                                                              |
| ---------- | -------- | ------------------------------------------------------------------ |
| `file`     | yes      | PDF (checked by `%PDF-` magic bytes), at most `VG_AI_MAX_PDF_MB`   |
| `facility` | yes      | Facility external id                                               |
| `title`    | no       | Title hint, passed to the model and used as the draft title        |
| `provider` | no       | `anthropic` or `vertex`; defaults to `VG_AI_PROVIDER`              |

200: `{"questionnaire": {...}, "provider": "...", "model": "...", "warnings": [...]}`.
The questionnaire has `status: "draft"`, `subject_type: "encounter"`, fresh uuid4 question
ids and unique snake_case link ids.

Errors: 400 (not a PDF, too large, missing or invalid fields), 403 (no questionnaire write
permission in the facility, same check as creating a facility questionnaire), 503 (provider
not configured), 502 (model refusal, truncated or invalid output, upstream failure).

LOINC codes and UCUM units are kept only if CARE's valueset validation accepts them;
otherwise they are dropped and a warning is returned.

## PHI caution

**Upload blank forms only.** The PDF is sent to a third-party model provider. The prompt tells
the model to ignore filled-in values and to warn if patient identifiers appear, but do not
rely on that: never upload a form containing patient data.

## Settings

Resolved from `PLUGIN_CONFIGS["vg_care_ai"]`, then the environment, then the default.

| Setting                 | Default             | Purpose                                         |
| ----------------------- | ------------------- | ----------------------------------------------- |
| `VG_AI_PROVIDER`        | `anthropic`         | Default provider                                |
| `VG_AI_ANTHROPIC_MODEL` | `claude-opus-5-5`   | Anthropic model                                 |
| `VG_AI_GEMINI_MODEL`    | `gemini-2.5-pro`    | Gemini model on Vertex AI (configurable)        |
| `VG_AI_GCP_PROJECT`     | `""`                | GCP project for Vertex; empty = not configured  |
| `VG_AI_GCP_LOCATION`    | `global`            | Vertex location                                 |
| `VG_AI_MAX_PDF_MB`      | `20`                | Upload size limit                               |

## Provider setup

**Anthropic**: set `ANTHROPIC_API_KEY` in the backend and celery environment (read by the
official SDK; never put it in a plug config or in git). Uses structured outputs
(`messages.parse`) with the PDF as a base64 document block.

**Vertex (Gemini)**: set `VG_AI_GCP_PROJECT` (and optionally `VG_AI_GCP_LOCATION`,
`VG_AI_GEMINI_MODEL`) and provide GCP Application Default Credentials, e.g.
`GOOGLE_APPLICATION_CREDENTIALS` pointing at a service-account key with the
`Vertex AI User` role, or workload identity.

## Development

Register in `ADDITIONAL_PLUGS` (see `ohc_plans/dev/care.plugins.yml`), then:

```
docker exec -w /app care-backend-1 python manage.py test vg_care_ai --keepdb
ruff check vg_care_ai && ruff format --check vg_care_ai
```

Tests mock the provider call; no network or keys are needed.
