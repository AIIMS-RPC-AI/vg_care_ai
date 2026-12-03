"""URL routes.

Core mounts this module at /api/vg_care_ai/ via the PLUGIN_APPS loop in
config/urls.py. Do not repeat that prefix here.
"""

from django.urls import path

from vg_care_ai.viewsets.questionnaire import QuestionnaireDraftView

urlpatterns = [
    path(
        "questionnaire/draft/",
        QuestionnaireDraftView.as_view(),
        name="vg_care_ai-questionnaire-draft",
    ),
]
