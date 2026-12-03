"""POST /api/vg_care_ai/questionnaire/draft/ — PDF in, DRAFT questionnaire JSON out.

Never saves anything. The caller reviews the JSON and imports it through the normal
questionnaire builder, which applies CARE's own validation and permissions again.
"""

import logging
from uuid import UUID

from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from care.facility.models.facility import Facility
from care.security.authorization import AuthorizationController
from care.utils.shortcuts import get_object_or_404
from vg_care_ai.convert import to_questionnaire
from vg_care_ai.llm import PROVIDERS, DraftError, generate_draft
from vg_care_ai.settings import plugin_settings

logger = logging.getLogger(__name__)


class QuestionnaireDraftView(APIView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        facility_id = request.data.get("facility")
        upload = request.data.get("file")
        if not facility_id or not upload or not hasattr(upload, "read"):
            raise ParseError("'file' and 'facility' are required")
        try:
            facility_id = UUID(str(facility_id))
        except ValueError as e:
            msg = "'facility' must be a facility external id"
            raise ParseError(msg) from e
        provider = request.data.get("provider") or plugin_settings.VG_AI_PROVIDER
        if provider not in PROVIDERS:
            msg = f"'provider' must be one of: {', '.join(PROVIDERS)}"
            raise ParseError(msg)

        facility = get_object_or_404(Facility, external_id=facility_id)
        # Same check the questionnaire create path uses for a facility questionnaire.
        if not AuthorizationController.call(
            "can_access_facility_questionnaire",
            request.user,
            facility,
            None,
            read_only=False,
        ):
            raise PermissionDenied("Permission Denied to create facility questionnaire")

        if upload.size > plugin_settings.VG_AI_MAX_PDF_MB * 1024 * 1024:
            msg = f"PDF is larger than {plugin_settings.VG_AI_MAX_PDF_MB} MB"
            raise ParseError(msg)
        pdf = upload.read()
        # Magic bytes, not the client-supplied content type.
        if not pdf.startswith(b"%PDF-"):
            raise ParseError("File is not a PDF")

        try:
            title = request.data.get("title", "")
            (questionnaire, warnings), model = generate_draft(
                provider, pdf, title, lambda draft: to_questionnaire(draft, title)
            )
        except DraftError as e:
            return Response({"detail": e.message}, status=e.status)
        except Exception:
            logger.exception("Unexpected failure drafting a questionnaire")
            return Response(
                {"detail": "Unexpected error drafting the form"}, status=502
            )
        return Response(
            {
                "questionnaire": questionnaire,
                "provider": provider,
                "model": model,
                "warnings": warnings,
            }
        )
