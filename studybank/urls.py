from django.urls import path
from . import views

app_name = "studybank"
urlpatterns = [
    path("", views.topic_list, name="topics"),
    path("<int:topic_id>/", views.chapter_list, name="chapters"),
    path("<int:topic_id>/<str:chapter>/", views.practice_chapter, name="practice"),
]
