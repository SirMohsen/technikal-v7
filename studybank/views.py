from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render
from .models import StudyQuestion, StudyTopic


@login_required
def topic_list(request):
    topics = StudyTopic.objects.filter(is_active=True).order_by("title")
    return render(request, "studybank/topic_list.html", {"topics": topics})


@login_required
def chapter_list(request, topic_id):
    topic = get_object_or_404(StudyTopic, pk=topic_id, is_active=True)
    chapters = (
        StudyQuestion.objects.filter(topic=topic, is_active=True)
        .values_list("chapter_number", flat=True).distinct().order_by("chapter_number")
    )
    chapters = [value for value in chapters if value]
    return render(request, "studybank/chapter_list.html", {"topic": topic, "chapters": chapters})


@login_required
def practice_chapter(request, topic_id, chapter):
    topic = get_object_or_404(StudyTopic, pk=topic_id, is_active=True)
    questions = (
        StudyQuestion.objects.filter(topic=topic, chapter_number=chapter, is_active=True)
        .prefetch_related("choices").order_by("pk")
    )
    return render(request, "studybank/practice.html", {"topic": topic, "chapter": chapter, "questions": questions})
