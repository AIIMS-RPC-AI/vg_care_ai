"""Draft endpoint tests. All provider calls are mocked; no network, synthetic data only.

Run inside the backend container:
    python manage.py test vg_care_ai --keepdb
"""

import os
from io import BytesIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from pypdf import PdfWriter
from pypdf.annotations import FreeText
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

from care.emr.resources.questionnaire.spec import QuestionnaireWriteSpec
from care.security.permissions.questionnaire import QuestionnairePermissions
from care.utils.tests.base import CareAPITestBase
from vg_care_ai.llm import DraftModel, ProviderFailedError


def make_pdf(field_value=None, free_text=False):
    """A synthetic one-page PDF; optionally with a filled form field or reader-added text."""
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    if field_value is not None:
        field = DictionaryObject(
            {
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject("name"),
                NameObject("/V"): TextStringObject(field_value),
            }
        )
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
            {NameObject("/Fields"): ArrayObject([writer._add_object(field)])}  # noqa: SLF001
        )
    if free_text:
        writer.add_annotation(0, FreeText(text="Synthetic", rect=(10, 10, 90, 30)))
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


PDF = make_pdf()

DRAFT = DraftModel.model_validate(
    {
        "title": "Triage Form",
        "description": None,
        "warnings": ["model warning"],
        "items": [
            {
                "group": {
                    "link_id": "vitals",
                    "text": "Vitals",
                    "questions": [
                        {
                            "link_id": "temp",
                            "text": "Temperature",
                            "type": "decimal",
                            "required": True,
                            "repeats": False,
                            "options": [],
                            "unit_hint": "Cel",
                            "enable_when": [],
                            "loinc_code": None,
                            "loinc_display": None,
                        },
                        {
                            "link_id": "chest",
                            "text": "Chest",
                            "type": "choice",
                            "required": False,
                            "repeats": False,
                            "options": [
                                {"value": "Normal", "display": "Normal"},
                                {"value": "Abnormal", "display": "Abnormal"},
                            ],
                            "unit_hint": None,
                            "enable_when": [],
                            "loinc_code": None,
                            "loinc_display": None,
                        },
                        {
                            "link_id": "chest",  # duplicate on purpose
                            "text": "Chest details",
                            "type": "text",
                            "required": False,
                            "repeats": False,
                            "options": [],
                            "unit_hint": None,
                            "enable_when": [
                                {
                                    "question": "chest",
                                    "operator": "equals",
                                    "answer": "Abnormal",
                                }
                            ],
                            "loinc_code": None,
                            "loinc_display": None,
                        },
                    ],
                },
                "question": None,
            }
        ],
    }
)


def ids(questions):
    for q in questions:
        yield q["id"], q["link_id"]
        yield from ids(q["questions"])


class DraftTests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("vg_care_ai-questionnaire-draft")
        self.user = self.create_user()
        self.facility = self.create_facility(user=self.user)
        self.client.force_authenticate(self.user)

    def allow_write(self):
        org = self.create_facility_organization(facility=self.facility, org_type="root")
        role = self.create_role_with_permissions(
            [QuestionnairePermissions.can_write_questionnaire.name]
        )
        self.attach_role_facility_organization_user(org, self.user, role)

    def post(self, content=PDF, **extra):
        data = {
            "file": SimpleUploadedFile("f.pdf", content, "application/pdf"),
            "facility": str(self.facility.external_id),
            "blank_confirmed": "true",
            **extra,
        }
        return self.client.post(self.url, data, format="multipart")

    @mock.patch(
        "vg_care_ai.viewsets.questionnaire.generate_draft",
        side_effect=lambda _p, _pdf, _t, convert, scope: (convert(DRAFT), "test-model"),
    )
    def test_happy_path(self, _):
        self.allow_write()
        res = self.post(title="Triage Form")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        q = body["questionnaire"]
        self.assertEqual(q["status"], "draft")
        self.assertEqual(q["subject_type"], "encounter")
        self.assertEqual(q["slug"], "triage-form")
        self.assertEqual((body["provider"], body["model"]), ("anthropic", "test-model"))
        self.assertEqual(body["warnings"], ["model warning"])
        group = q["questions"][0]
        self.assertEqual(group["type"], "group")
        temp, chest, details = group["questions"]
        self.assertEqual(temp["unit"]["code"], "Cel")
        self.assertEqual(
            [o["value"] for o in chest["answer_option"]], ["Normal", "Abnormal"]
        )
        self.assertNotEqual(details["link_id"], chest["link_id"])
        self.assertEqual(details["enable_when"][0]["question"], chest["link_id"])
        pairs = list(ids(q["questions"]))
        self.assertEqual(len(pairs), 4)
        self.assertEqual(len({i for i, _ in pairs}), 4)
        self.assertEqual(len({link for _, link in pairs}), 4)
        # The builder's import path validates with this spec.
        QuestionnaireWriteSpec.model_validate(q)

    def test_not_pdf(self):
        self.allow_write()
        res = self.post(b"PK\x03\x04 not a pdf")
        self.assertEqual(res.status_code, 400)

    @override_settings(PLUGIN_CONFIGS={"vg_care_ai": {"VG_AI_MAX_PDF_MB": 0}})
    def test_oversize(self):
        self.allow_write()
        self.assertEqual(self.post().status_code, 400)

    @mock.patch("vg_care_ai.viewsets.questionnaire.generate_draft")
    def test_refuses_without_blank_declaration(self, gen):
        self.allow_write()
        self.assertEqual(self.post(blank_confirmed="").status_code, 400)
        gen.assert_not_called()

    @mock.patch("vg_care_ai.viewsets.questionnaire.generate_draft")
    def test_refuses_filled_in_pdfs(self, gen):
        # Review finding 23: nothing with entries in it leaves the server.
        self.allow_write()
        for content in (
            make_pdf(field_value="Synthetic Patient"),
            make_pdf(free_text=True),
            b"%PDF-1.4 damaged",
        ):
            self.assertEqual(self.post(content).status_code, 400)
        gen.assert_not_called()

    def test_missing_fields(self):
        self.allow_write()
        res = self.client.post(self.url, {"facility": str(self.facility.external_id)})
        self.assertEqual(res.status_code, 400)

    def test_no_permission(self):
        with mock.patch("vg_care_ai.viewsets.questionnaire.generate_draft") as gen:
            res = self.post()
        self.assertEqual(res.status_code, 403)
        gen.assert_not_called()

    def test_provider_unconfigured(self):
        self.allow_write()
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(self.post().status_code, 503)
        # Vertex without a GCP project (the dev container may have one set)
        with override_settings(
            PLUGIN_CONFIGS={"vg_care_ai": {"VG_AI_GCP_PROJECT": ""}}
        ):
            self.assertEqual(self.post(provider="vertex").status_code, 503)

    @mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"})
    @mock.patch("vg_care_ai.llm.anthropic.Anthropic")
    def test_refusal(self, client):
        self.allow_write()
        client.return_value.messages.parse.return_value = mock.Mock(
            stop_reason="refusal", stop_details=mock.Mock(category="cyber")
        )
        res = self.post()
        self.assertEqual(res.status_code, 502)
        self.assertIn("cyber", res.json()["detail"])

    @mock.patch(
        "vg_care_ai.viewsets.questionnaire.generate_draft",
        side_effect=ProviderFailedError("bad"),
    )
    def test_invalid_output(self, _):
        self.allow_write()
        self.assertEqual(self.post().status_code, 502)


class DraftCacheTests(CareAPITestBase):
    def test_same_pdf_is_generated_once(self):
        from django.core.cache import cache

        from vg_care_ai import llm

        cache.clear()
        provider = mock.Mock(return_value=(DRAFT, "test-model"))
        with mock.patch.dict(llm.PROVIDERS, {"anthropic": provider}):
            first = llm.generate_draft("anthropic", b"%PDF-1.4 synthetic", "t")
            second = llm.generate_draft("anthropic", b"%PDF-1.4 synthetic", "t")
            llm.generate_draft("anthropic", b"%PDF-1.4 other", "t")
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(first[0], second[0])
        with mock.patch.dict(llm.PROVIDERS, {"anthropic": provider}):
            # Another facility's identical upload is not served from this cache.
            llm.generate_draft("anthropic", b"%PDF-1.4 synthetic", "t", scope="other")
        self.assertEqual(provider.call_count, 3)
        self.assertEqual(second[1], "test-model")

    def test_failed_conversion_is_not_cached(self):
        from django.core.cache import cache

        from vg_care_ai import llm

        cache.clear()
        provider = mock.Mock(return_value=(DRAFT, "test-model"))

        def reject(_draft):
            raise ProviderFailedError("bad draft")

        with mock.patch.dict(llm.PROVIDERS, {"anthropic": provider}):
            for _ in range(2):
                with self.assertRaises(ProviderFailedError):
                    llm.generate_draft("anthropic", b"%PDF-1.4 x", "t", reject)
        self.assertEqual(provider.call_count, 2)
