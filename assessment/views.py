from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from portal.models import Attempt, AttemptQuestion, Exam, ExamTrack
from portal.views import attempt_question_links, finalize, owned_attempt

ASSESSMENT_SIZE = 25
QUESTIONS_PER_EXAM = 3


def _eligible_exams(track):
    """Return published, guest-accessible free exams from the initial stage."""
    candidates = list(
        Exam.objects.filter(
            track=track,
            stage__number=0,
            stage__is_active=True,
            is_published=True,
            guest_allowed=True,
        )
        .filter(Q(access_type="free") | Q(is_free=True))
        .select_related("track", "stage")
        .prefetch_related("exam_questions__question__choices")
        .order_by("display_order", "id")
    )
    eligible = []
    for exam in candidates:
        active_questions = [
            link for link in exam.exam_questions.all()
            if link.question.is_active and link.question.topic.is_active
        ][:QUESTIONS_PER_EXAM]
        valid_structure = len(active_questions) == QUESTIONS_PER_EXAM and all(
            len(list(link.question.choices.all())) == 4
            and sum(choice.is_correct for choice in link.question.choices.all()) == 1
            for link in active_questions
        )
        if valid_structure:
            eligible.append(exam)
    return eligible[:ASSESSMENT_SIZE]


def assessment_landing(request, track_code=None):
    tracks = list(ExamTrack.objects.filter(is_active=True).order_by("id"))
    if track_code is None:
        return render(request, "assessment/assessment.html", {"tracks": tracks})

    track = get_object_or_404(ExamTrack, code=track_code, is_active=True)
    exams = _eligible_exams(track)
    request.session["assessment_exam_ids"] = [exam.pk for exam in exams]
    request.session["assessment_track_code"] = track.code
    completed_ids = set(request.session.get("assessment_completed_exam_ids", []))
    cards = []
    for index in range(ASSESSMENT_SIZE):
        exam = exams[index] if index < len(exams) else None
        unlocked = index == 0 or (
            index < len(exams) and index > 0 and exams[index - 1].pk in completed_ids
        )
        cards.append({
            "number": index + 1,
            "exam": exam,
            "available": bool(exam) and unlocked,
        })

    return render(
        request,
        "assessment/assessment.html",
        {
            "tracks": tracks,
            "track": track,
            "cards": cards,
            "available_count": sum(card["available"] for card in cards),
        },
    )


@require_POST
def assessment_start(request, track_code, exam_slug):
    track = get_object_or_404(ExamTrack, code=track_code, is_active=True)
    exam = get_object_or_404(
        Exam.objects.select_related("stage", "track"),
        track=track,
        slug=exam_slug,
        stage__number=0,
        stage__is_active=True,
        is_published=True,
        guest_allowed=True,
    )
    if exam.access_type != "free" and not exam.is_free:
        messages.error(request, "این آزمون برای سنجش اولیه رایگان در دسترس نیست.")
        return redirect("assessment_track", track_code=track.code)

    # Allow the stage-zero button on the exam pathway page to start this
    # assessment directly. Eligibility is checked on the server, so the
    # user does not need to visit assessment_track first.
    eligible_exam_ids = [item.pk for item in _eligible_exams(track)]
    if exam.pk not in eligible_exam_ids:
        messages.error(request, "این آزمون در فهرست آزمون‌های مجاز سنجش اولیه نیست.")
        return redirect("assessment_track", track_code=track.code)
    current_index = eligible_exam_ids.index(exam.pk)
    completed_ids = set(request.session.get("assessment_completed_exam_ids", []))
    if current_index > 0 and eligible_exam_ids[current_index - 1] not in completed_ids:
        messages.warning(request, "برای باز شدن این ایستگاه، ابتدا آزمون قبلی را تکمیل کن.")
        return redirect("assessment_track", track_code=track.code)

    request.session["assessment_exam_ids"] = eligible_exam_ids
    request.session["assessment_track_code"] = track.code

    links = [
        link
        for link in exam.exam_questions.select_related("question", "question__topic")
        .prefetch_related("question__choices")
        .order_by("order", "pk")
        if link.question.is_active and link.question.topic.is_active
    ][:QUESTIONS_PER_EXAM]
    if len(links) != QUESTIONS_PER_EXAM:
        messages.error(request, "این آزمون هنوز سه سؤال فعال ندارد.")
        return redirect("assessment_track", track_code=track.code)
    for link in links:
        choices = list(link.question.choices.all())
        if len(choices) != 4 or sum(choice.is_correct for choice in choices) != 1:
            messages.error(request, "ساختار گزینه‌های این آزمون کامل نیست؛ لطفاً آزمون دیگری انتخاب کن.")
            return redirect("assessment_track", track_code=track.code)

    now = timezone.now()
    with transaction.atomic():
        attempt = Attempt.objects.create(
            exam=exam,
            user=request.user if request.user.is_authenticated else None,
            started_at=now,
            ends_at=now + timezone.timedelta(seconds=(exam.duration_seconds or exam.duration_minutes * 60)),
        )
        AttemptQuestion.objects.bulk_create(
            [
                AttemptQuestion(attempt=attempt, question=link.question, order=position, points=link.points)
                for position, link in enumerate(links, start=1)
            ]
        )

    if not request.user.is_authenticated:
        request.session[f"guest_{attempt.pk}"] = str(attempt.guest_key)
    assessment_attempts = request.session.get("assessment_attempts", {})
    assessment_attempts[str(attempt.pk)] = exam.pk
    request.session["assessment_attempts"] = assessment_attempts
    return redirect("assessment_take_exam", attempt_id=attempt.pk)


def _owned_assessment_attempt(request, attempt_id):
    try:
        attempt = owned_attempt(request, attempt_id)
    except PermissionError:
        return None
    assessment_attempts = request.session.get("assessment_attempts", {})
    try:
        belongs_to_assessment = int(assessment_attempts[str(attempt.pk)]) == attempt.exam_id
    except (KeyError, TypeError, ValueError):
        belongs_to_assessment = False
    return attempt if belongs_to_assessment else None


def assessment_take_exam(request, attempt_id):
    attempt = _owned_assessment_attempt(request, attempt_id)
    if attempt is None:
        return HttpResponseForbidden("این آزمون بخشی از سنجش اولیه نیست یا دسترسی مجاز نیست.")
    if attempt.status != "active":
        return redirect("assessment_result", attempt_id=attempt.pk)
    if timezone.now() >= attempt.ends_at:
        finalize(attempt, expired=True)
        return redirect("assessment_result", attempt_id=attempt.pk)

    links = attempt_question_links(attempt)
    saved = {answer.question_id: answer for answer in attempt.answers.select_related("selected_choice")}
    items = []
    for number, link in enumerate(links, start=1):
        answer = saved.get(link.question_id)
        items.append(
            {
                "number": number,
                "question": link.question,
                "choices": link.question.choices.all(),
                "selected_id": answer.selected_choice_id if answer else None,
                "marked": answer.marked_for_review if answer else False,
            }
        )
    return render(
        request,
        "assessment/take_exam.html",
        {
            "attempt": attempt,
            "items": items,
            "remaining": max(0, int((attempt.ends_at - timezone.now()).total_seconds())),
        },
    )


@require_POST
def assessment_submit(request, attempt_id):
    attempt = _owned_assessment_attempt(request, attempt_id)
    if attempt is None:
        return HttpResponseForbidden("این آزمون بخشی از سنجش اولیه نیست یا دسترسی مجاز نیست.")
    if attempt.status == "active":
        with transaction.atomic():
            attempt = Attempt.objects.select_for_update().get(pk=attempt.pk)
            if attempt.status == "active":
                finalize(attempt, timezone.now() >= attempt.ends_at)
    return redirect("assessment_result", attempt_id=attempt.pk)


def assessment_result(request, attempt_id):
    attempt = _owned_assessment_attempt(request, attempt_id)
    if attempt is None:
        return HttpResponseForbidden("این آزمون بخشی از سنجش اولیه نیست یا دسترسی مجاز نیست.")
    if attempt.status == "active":
        if timezone.now() >= attempt.ends_at:
            finalize(attempt, expired=True)
        else:
            return redirect("assessment_take_exam", attempt_id=attempt.pk)

    exam_ids = request.session.get("assessment_exam_ids", [])
    completed_ids = set(request.session.get("assessment_completed_exam_ids", []))
    completed_ids.add(attempt.exam_id)
    request.session["assessment_completed_exam_ids"] = list(completed_ids)
    next_exam = None
    try:
        current_index = exam_ids.index(attempt.exam_id)
        if current_index + 1 < len(exam_ids):
            next_exam = Exam.objects.filter(pk=exam_ids[current_index + 1], is_published=True).first()
    except (ValueError, TypeError):
        pass

    return render(
        request,
        "assessment/assessment_result.html",
        {"attempt": attempt, "next_exam": next_exam, "track": attempt.exam.track},
    )
