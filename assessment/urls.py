from django.urls import path

from . import views

urlpatterns = [
    path("", views.assessment_landing, name="assessment"),
    path("<slug:track_code>/", views.assessment_landing, name="assessment_track"),
    path("<slug:track_code>/<slug:exam_slug>/start/", views.assessment_start, name="assessment_start"),
    path("attempt/<int:attempt_id>/", views.assessment_take_exam, name="assessment_take_exam"),
    path("attempt/<int:attempt_id>/submit/", views.assessment_submit, name="assessment_submit"),
    path("attempt/<int:attempt_id>/result/", views.assessment_result, name="assessment_result"),
]
