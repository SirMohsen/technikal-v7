import json
from collections import defaultdict
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.db import transaction
from django.http import JsonResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST
from .models import *
from .auto_exam_builder import build_auto_exam, eligible_bank_topics


def home(request):
    return render(request, "portal/home.html", {"tracks": ExamTrack.objects.filter(is_active=True)})


# آیا یک مرحله باز است؟
def stage_is_unlocked(user, stage):
    """All four roadmap stages require an authenticated account."""
    if not stage.is_active or stage.number == 0:
        return False
    return bool(getattr(user, "is_authenticated", False))

# آیا کاربر می‌تواند این آزمون را بدهد؟
def exam_access(user, exam):
    """Return (allowed, reason). Always enforce access on the server."""
    authenticated = bool(getattr(user, "is_authenticated", False))
    ## اول چک می‌کند مرحله‌اش باز است یا نه
    if exam.stage_id and not stage_is_unlocked(user, exam.stage):
        if not authenticated and exam.stage.number == 1:
            return False, "برای شروع مطالعه و تمرین مباحث، ابتدا در سایت ثبت‌نام کن."
        if not authenticated:
            return False, "برای دسترسی به این مرحله، ابتدا ثبت‌نام کن و وارد حساب کاربری شو."
        return False, "برای باز شدن این مرحله، ابتدا مرحله قبل را تکمیل کن."
    # اگر پیش‌نیاز دارد
    # چک می‌کند آزمون پیش‌نیاز را کامل کرده و نمره کافی گرفته
    if exam.prerequisite_exam_id:
        if not authenticated:
            return False, "برای بررسی پیش‌نیاز، ابتدا وارد حساب کاربری شو."
        prerequisite = UserExamProgress.objects.filter(user=user, exam=exam.prerequisite_exam).first()
        if not prerequisite or prerequisite.status != "completed":
            return False, f"ابتدا آزمون «{exam.prerequisite_exam.title}» را با حداقل امتیاز لازم تکمیل کن."
        if prerequisite.best_score < exam.prerequisite_exam.minimum_score:
            return False, "حداقل امتیاز آزمون پیش‌نیاز کسب نشده است."
    if exam.access_type == "prerequisite" and not exam.prerequisite_exam_id:
        return False, "پیش‌نیاز این آزمون هنوز در پنل مدیریت تعیین نشده است."
    # اگر آزمون پرمیوم است
    # باید خرید کرده باشد یا ادمین باشد
    if exam.access_type == "premium":
        if not authenticated:
            return False, "این آزمون ویژه است؛ ابتدا وارد حساب کاربری شو."
        if not ExamPurchase.objects.filter(user=user, exam=exam, status="paid").exists() and not user.is_superuser:
            return False, "برای دسترسی به این آزمون باید خرید آن ثبت شود."
    return True, "آزمون آماده شروع است."


# صفحه اصلی یک مسیر امتحانی
# کارهایی که می‌کند:
# مسیر را پیدا می‌کند.
# همه مراحل فعال را می‌گیرد.
# پیشرفت کاربر را (اگر لاگین باشد) می‌خواند.
# برای هر آزمون:
# آیا باز است؟
# اگر باز است و هنوز progress ندارد، یکی می‌سازد.
# وضعیت را مشخص می‌کند: completed / unlocked / locked
# آزمون‌های قدیمی بدون مرحله را هم اضافه می‌کند.
# تحلیل موضوعی می‌سازد (نقاط قوت و ضعف کاربر بر اساس پاسخ‌های قبلی).
# درصد پیشرفت کل مسیر را حساب می‌کند.
# همه این اطلاعات را به قالب track.html می‌فرستد.
def track(request, track_code):
    item = get_object_or_404(ExamTrack, code=track_code, is_active=True)
    # مراحل فعال این مسیر رو با آزمون‌هاشون بگیر
    stages = list(item.stages.filter(is_active=True, number__gt=0).prefetch_related("exams__topic").order_by("order", "number"))
    # همه پیشرفت‌های کاربر در این مسیر رو یک‌جا بگیر
    progress_map = {}
    if request.user.is_authenticated:
        progress_map = {p.exam_id: p for p in UserExamProgress.objects.filter(user=request.user, exam__track=item)}
    stage_cards = []
    for stage in stages:
        exams = []
        stage_unlocked = stage_is_unlocked(request.user, stage) # آیا این مرحله باز است؟
        stage_exam_queryset = stage.exams.filter(is_published=True).select_related("topic", "prerequisite_exam").order_by(
            "display_order", "id"
        )
        # Stage 1 is served only from the isolated studybank database.
        if stage.number == 1:
            stage_exam_queryset = stage_exam_queryset.none()
        for exam in stage_exam_queryset:
            allowed, reason = exam_access(request.user, exam) # آیا این آزمون رو می‌تونه بده؟
            progress = progress_map.get(exam.pk)
            # اگر مجاز است و هنوز رکورد پیشرفت ندارد → بساز
            if request.user.is_authenticated and allowed and progress is None:
                progress, _ = UserExamProgress.objects.get_or_create(
                    user=request.user, exam=exam,
                    defaults={"status": "unlocked", "unlocked_at": timezone.now()},
                )
                progress_map[exam.pk] = progress
            # اگر قبلاً locked بوده و حالا مجاز شده → آنلاک کن
            elif request.user.is_authenticated and allowed and progress and progress.status == "locked":
                progress.status = "unlocked"
                progress.unlocked_at = progress.unlocked_at or timezone.now()
                progress.save(update_fields=["status", "unlocked_at", "updated_at"])
            # وضعیت نهایی این آزمون برای نمایش
            status = "completed" if progress and progress.status == "completed" else (
                "unlocked" if allowed else "locked")
            exams.append({"exam": exam, "allowed": allowed, "reason": reason, "progress": progress, "status": status})
        completed = sum(1 for row in exams if row["status"] == "completed")
        stage_cards.append(
            {"stage": stage, "exams": exams, "count": len(exams), "completed": completed, "unlocked": stage_unlocked})
    # آزمون‌های قدیمی که مرحله ندارند (legacy)
    legacy = []
    for exam in item.exams.filter(is_published=True, stage__isnull=True).select_related("topic",
                                                                                        "prerequisite_exam").order_by(
            "id"):
        allowed, reason = exam_access(request.user, exam)
        progress = progress_map.get(exam.pk)
        if request.user.is_authenticated and allowed and progress is None:
            progress, _ = UserExamProgress.objects.get_or_create(
                user=request.user, exam=exam,
                defaults={"status": "unlocked", "unlocked_at": timezone.now()},
            )
            progress_map[exam.pk] = progress
        legacy.append({"exam": exam, "allowed": allowed, "reason": reason, "progress": progress,
                       "status": "completed" if progress and progress.status == "completed" else (
                           "unlocked" if allowed else "locked")})
    # محاسبه نقاط قوت و ضعف موضوعی کاربر
    topic_insights = []
    if request.user.is_authenticated:
        totals = defaultdict(lambda: {"total": 0, "correct": 0})
        completed_attempts = Attempt.objects.filter(user=request.user, exam__track=item,
                                                    status__in=["submitted", "expired"])
        answer_map = {(a.attempt_id, a.question_id): a for a in
                      AttemptAnswer.objects.filter(attempt__in=completed_attempts).select_related("selected_choice")}
        for link in AttemptQuestion.objects.filter(attempt__in=completed_attempts).select_related("question__topic"):
            bucket = totals[link.question.topic_id]
            bucket["total"] += 1
            answer = answer_map.get((link.attempt_id, link.question_id))
            if answer and answer.selected_choice_id and answer.selected_choice.is_correct:
                bucket["correct"] += 1
        for topic in eligible_bank_topics(item):
            data = totals.get(topic.pk)
            if not data or not data["total"]:
                continue
            score = round(data["correct"] * 100 / data["total"])
            if score >= 80:
                label, advice = "نقطه قوت", "این مبحث را با مرورهای کوتاه در برنامه نگه دار."
            elif score >= 60:
                label, advice = "نیازمند تثبیت", "چند تمرین هدفمند دیگر انجام بده و سپس آزمون ترکیبی بده."
            else:
                label, advice = "نیازمند تمرین بیشتر", "به پاسخ‌های تشریحی برگرد و تمرین این مبحث را در اولویت بگذار."
            topic_insights.append(
                {"topic": topic, "total": data["total"], "correct": data["correct"], "score": score, "label": label,
                 "advice": advice})
    # آمار کلی مسیر
    total = sum(x["count"] for x in stage_cards) + len(legacy)
    completed = sum(x["completed"] for x in stage_cards) + sum(1 for row in legacy if row["status"] == "completed")
    percent = round(completed * 100 / total) if total else 0

    # User-facing stats for track-hero (dynamic values for the <strong> placeholders)
    # موضوعات قوی و ضعیف برای نمایش در هیرو
    strength_topics = []
    weakness_topics = []
    if topic_insights:
        ranked = sorted(topic_insights, key=lambda x: x["score"], reverse=True)
        strength_topics = [x["topic"].title for x in ranked[:3] if x["score"] >= 60]
        weakness_topics = [x["topic"].title for x in sorted(topic_insights, key=lambda x: x["score"])[:3] if
                           x["score"] < 80]

    builder_topics = eligible_bank_topics(item)
    return render(request, "portal/track.html", {
        "track": item,
        "builder_topics": builder_topics,
        "stage_cards": stage_cards,
        "legacy_exams": legacy,
        "total_exams": total,
        "completed_exams": completed,
        "path_percent": percent,
        "topic_insights": topic_insights,
        "strength_topics": strength_topics,
        "weakness_topics": weakness_topics,
    })


@login_required
@require_POST
def build_auto_exam_view(request, track_code, kind):
    track = get_object_or_404(ExamTrack, code=track_code, is_active=True)
    topic = None
    topic_id = request.POST.get("topic_id")
    chapter = request.POST.get("chapter_number", "").strip()
    if topic_id:
        topic = Topic.objects.filter(
            pk=topic_id, track__code="question-bank", is_active=True
        ).first()
    try:
        exam = build_auto_exam(track, kind, topic=topic, chapter=chapter)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"«{exam.title}» با {exam.question_limit} سؤال به‌صورت خودکار ساخته شد. برای شروع، کارت آزمون را در همین صفحه انتخاب کن.",
        )
    return redirect("track", track_code=track.code)


#چسباندن آزمون‌های مهمان به حساب کاربر
#وقتی کسی بدون حساب آزمون می‌دهد، بعد از ثبت‌نام یا ورود، این تابع تلاش‌های قبلی‌اش را به حسابش وصل می‌کند.
def claim_guest_attempts(request, user):
    """Attach guest attempts from this browser session after sign-up/login."""
    for key, token in list(request.session.items()):
        if not key.startswith("guest_"): # فقط کلیدهای مهمان
            continue
        try:
            attempt_id = int(key.split("_", 1)[1])
            attempt = Attempt.objects.filter(pk=attempt_id, user__isnull=True, guest_key=token).select_related(
                "exam").first()
        except (TypeError, ValueError):
            attempt = None
        if not attempt:
            continue
        attempt.user = user   # کاربر رو به این تلاش وصل کن
        attempt.save(update_fields=["user"])
        if attempt.status in ["submitted", "expired"]: # پیشرفت کاربر رو آپدیت کن
            progress, _ = UserExamProgress.objects.get_or_create(user=user, exam=attempt.exam)
            progress.attempts_count = Attempt.objects.filter(user=user, exam=attempt.exam,
                                                             status__in=["submitted", "expired"]).count()
            progress.last_score = attempt.score_percent
            progress.best_score = max(progress.best_score, attempt.score_percent)
            progress.status = "completed" if progress.best_score >= attempt.exam.minimum_score else "unlocked"
            progress.unlocked_at = progress.unlocked_at or attempt.started_at
            if progress.status == "completed": progress.completed_at = progress.completed_at or attempt.submitted_at
            progress.save()


def register(request):
    # فرم ساخت حساب
    # اگر معتبر بود → کاربر ساخته می‌شود → پروفایل ساخته می‌شود → لاگین می‌شود → آزمون‌های مهمان چسبانده می‌شود
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(); # کاربر جدید بسازض
        StudyProfile.objects.get_or_create(user=user); # پروفایل مطالعاتی بساز
        login(request, user);  # لاگین کن
        claim_guest_attempts(request, user);  # آزمون‌های مهمان رو وصل کن
        next_url = request.POST.get("next") or request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect("dashboard")
    return render(request, "portal/auth.html", {"form": form, "heading": "ساخت حساب کاربری", "register_mode": True})


def login_view(request):
    # فرم ورود
    # اگر درست بود → لاگین + چسباندن آزمون‌های مهمان
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user());  # کاربر رو لاگین کن
        claim_guest_attempts(request, form.get_user()); # آزمون‌های مهمان رو وصل کن
        next_url = request.POST.get("next") or request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(next_url)
        return redirect("dashboard")
    return render(request, "portal/auth.html", {"form": form, "heading": "ورود به حساب", "register_mode": False})


@require_POST
def logout_view(request):  ##  کاربر رو خارج کن
    logout(request);
    return redirect("home")

#آخرین آزمون‌ها، میانگین نمره، تعداد آزمون‌های فعال + کارنامه تفصیلی بر اساس مبحث/فصل/بند.
@login_required
def dashboard(request):
    attempts = (
        Attempt.objects.filter(user=request.user, status__in=["submitted", "expired"])
        .select_related("exam", "exam__track")
        .order_by("-submitted_at", "-started_at")
    )
    total = attempts.count()
    avg = sum((x.score_percent for x in attempts), Decimal("0")) / total if total else Decimal("0")
    profile, _ = StudyProfile.objects.get_or_create(user=request.user)

    # کارنامه: جمع‌بندی عملکرد بر اساس مبحث (نام مبحث، فصل، بند)
    topic_stats = {}
    answer_qs = (
        AttemptAnswer.objects.filter(
            attempt__user=request.user,
            attempt__status__in=["submitted", "expired"],
        )
        .select_related(
            "question",
            "question__topic",
            "selected_choice",
            "attempt",
            "attempt__exam",
        )
        .order_by("question__topic__title", "question_id")
    )
    for ans in answer_qs:
        topic = ans.question.topic
        chapter = ans.question.chapter_number or "—"
        section = ans.question.section_number or "—"
        key = (topic.pk, chapter, section)
        if key not in topic_stats:
            topic_stats[key] = {
                "title": topic.title,
                "chapter": chapter,
                "section": section,
                "external_id": topic.external_id or "—",
                "correct": 0,
                "wrong": 0,
                "blank": 0,
                "total": 0,
            }
        topic_stats[key]["total"] += 1
        if not ans.selected_choice_id:
            topic_stats[key]["blank"] += 1
        elif ans.selected_choice.is_correct:
            topic_stats[key]["correct"] += 1
        else:
            topic_stats[key]["wrong"] += 1

    transcript = []
    for row in topic_stats.values():
        answered = row["correct"] + row["wrong"]
        row["percent"] = (
            (Decimal(row["correct"]) * 100 / answered).quantize(Decimal("0.01"))
            if answered
            else Decimal("0")
        )
        transcript.append(row)
    transcript.sort(key=lambda r: r["title"])

    return render(
        request,
        "portal/dashboard.html",
        {
            "recent": attempts[:10],
            "total": total,
            "average": avg,
            "profile": profile,
            "active_count": Attempt.objects.filter(user=request.user, status="active").count(),
            "transcript": transcript,
        },
    )

#تنظیمات مطالعه کاربر (دقیقه روزانه، سطح تجربه، تاریخ آزمون و ...) را ذخیره می‌کند.
@login_required
def profile(request):
    obj, _ = StudyProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        try:
            obj.daily_minutes = max(15, min(720, int(request.POST.get("daily_minutes", 60))))
        except ValueError:
            obj.daily_minutes = 60
        obj.work_schedule = request.POST.get("work_schedule", "")[:30]
        obj.experience_level = request.POST.get("experience_level", "")[:30]
        obj.preferred_study_time = request.POST.get("preferred_study_time", "")[:20]
        obj.exam_date = request.POST.get("exam_date") or None
        obj.save();
        messages.success(request, "پروفایل مطالعاتی ذخیره شد.");
        return redirect("dashboard")
    return render(request, "portal/profile.html", {"profile": obj})

#مالکیت آزمون
def owned_attempt(request, pk):
    # چک می‌کند این تلاش مال همین کاربر (یا مهمان همین مرورگر) است
    # (حتی برای مهمان‌ها با کلید session)
    a = get_object_or_404(Attempt.objects.select_related("exam"), pk=pk)
    if a.user_id: # اگر متعلق به کاربر لاگین‌شده است
        if not request.user.is_authenticated or a.user_id != request.user.id: raise PermissionError
    elif str(a.guest_key) != request.session.get(f"guest_{a.pk}"): # اگر مهمان است
        raise PermissionError
    return a

#شروع آزمون
# دسترسی را چک می‌کند.
# اگر مهمان باشد و آزمون رایگان نباشد → می‌فرستد لاگین کند.
# سؤالات فعال را می‌گیرد (با محدودیت تعداد اگر تنظیم شده باشد).
# چک می‌کند هر سؤال دقیقاً ۴ گزینه داشته باشد و فقط یکی درست باشد.
# یک Attempt جدید می‌سازد.
# همه سؤالات را در جدول AttemptQuestion ذخیره می‌کند (عکس فوری از سؤالات، تا بعداً اگر ادمین سؤالی را عوض کرد، آزمون خراب نشود).
# اگر مهمان بود، کلید مهمان را در session ذخیره می‌کند.
# کاربر را به صفحه آزمون می‌فرستد.
@require_POST
def start_exam(request, track_code, exam_slug):
    t = get_object_or_404(ExamTrack, code=track_code, is_active=True)
    e = get_object_or_404(Exam, track=t, slug=exam_slug, is_published=True)
    allowed, reason = exam_access(request.user, e)
    # مهمان فقط آزمون‌های رایگان مجاز را می‌تواند بدهد
    guest_allowed = (e.access_type == "free" or e.is_free) and e.guest_allowed
    if not request.user.is_authenticated and not guest_allowed:
        messages.info(request, reason if not allowed else "برای ذخیره پیشرفت، ابتدا وارد حساب کاربری شو.")
        return redirect(f"/accounts/login/?next={reverse('track', kwargs={'track_code': t.code})}")
    if not allowed:
        messages.warning(request, reason)
        return redirect("track", track_code=t.code)
    # اگر لاگین است، رکورد پیشرفت را آماده کن
    if request.user.is_authenticated:
        progress, _ = UserExamProgress.objects.get_or_create(user=request.user, exam=e)
        if progress.unlocked_at is None:
            progress.unlocked_at = timezone.now()
            if progress.status == "locked": progress.status = "unlocked"
            progress.save(update_fields=["unlocked_at", "status", "updated_at"])
    # A new attempt receives only active questions from active topics.
    # Do not filter in-progress attempts later: their question set must remain stable.
    # فقط سؤال‌های فعال از موضوع‌های فعال را بگیر
    links = list(
        e.exam_questions.filter(
            question__is_active=True,
            question__topic__is_active=True,
        ).select_related("question", "question__topic").prefetch_related("question__choices").order_by("order", "pk")
    )
    if e.question_limit: # اگر محدودیت تعداد سؤال دارد
        links = links[:e.question_limit]
    if not links:
        messages.error(request,
                       "برای این آزمون سؤال فعالی اختصاص داده نشده است. منابع آزمون و ورود سؤالات را در پنل مدیریت بررسی کنید.")
        return redirect("track", track_code=t.code)
    invalid = []
    # چک کن هر سؤال دقیقاً ۴ گزینه داشته باشد و فقط یکی درست باشد
    for link in links:
        choices = list(link.question.choices.all())
        if len(choices) != 4 or sum(1 for choice in choices if choice.is_correct) != 1:
            invalid.append(link.question_id)
    if invalid:
        messages.error(request, "ساختار گزینه‌های سؤال(های) زیر ناقص است: " + ", ".join(map(str, invalid[:20])))
        return redirect("track", track_code=t.code)
    now = timezone.now()
    with transaction.atomic():
        a = Attempt.objects.create(exam=e, user=request.user if request.user.is_authenticated else None, started_at=now,
                                   ends_at=now + timezone.timedelta(seconds=(e.duration_seconds or e.duration_minutes * 60)))
        # سؤال‌ها را به صورت snapshot ذخیره کن تا وسط آزمون تغییر نکنند
        AttemptQuestion.objects.bulk_create([
            AttemptQuestion(
                attempt=a,
                question=link.question,
                order=position,
                points=link.points,
            )
            for position, link in enumerate(links, start=1)
        ])
    if not request.user.is_authenticated: request.session[f"guest_{a.pk}"] = str(a.guest_key) # اگر مهمان است، کلید مهمان را در سشن ذخیره کن
    return redirect("take_exam", attempt_id=a.pk)
#همه سؤالات را در جدول AttemptQuestion ذخیره می‌کند (عکس فوری از سؤالات، تا بعداً اگر ادمین سؤالی را عوض کرد، آزمون خراب نشود).

#گرفتن لیست سؤالات یک Attempt
# اول سعی می‌کند از عکس فوری (AttemptQuestion) بخواند.
# اگر نبود (آزمون‌های قدیمی)، از خود آزمون می‌خواند.
def attempt_question_links(a):
    # New attempts use their saved question snapshot. Older attempts created
    # before this feature have no snapshot, so retain their original behavior.

    snapshots = list(
        a.attempt_questions.select_related("question", "question__topic")
        .prefetch_related("question__choices")
        .order_by("order", "pk")
    )
    if snapshots:
        return snapshots
    return list(
        a.exam.exam_questions.select_related("question", "question__topic")
        .prefetch_related("question__choices")
        .order_by("order", "pk")
    )

#صفحه آزمون دادن
def take_exam(request, attempt_id):
    try:
        a = owned_attempt(request, attempt_id) #چک مالکیت
    except PermissionError:
        return HttpResponseForbidden("دسترسی مجاز نیست.")
    # اگر تموم شده
    if a.status != "active": return redirect("result", attempt_id=a.pk)
    # اگر زمان تموم شده
    if timezone.now() >= a.ends_at: finalize(a, True); return redirect("result", attempt_id=a.pk)
    # Keep the exact question set for an already-started attempt, even if an
    # administrator archives a question while the candidate is answering.
    # سؤال‌های همین تلاش را بگیر (حتی اگر ادمین وسط کار سؤال را آرشیو کرده باشد)
    links = attempt_question_links(a)
    saved = {x.question_id: x for x in a.answers.select_related("selected_choice")}
    items = []
    for n, link in enumerate(links, 1):
        ans = saved.get(link.question_id)
        items.append({"number": n, "question": link.question, "choices": link.question.choices.all(),
                      "selected_id": ans.selected_choice_id if ans else None,
                      "marked": ans.marked_for_review if ans else False})
    return render(request, "portal/take_exam.html", {"attempt": a, "items": items, "remaining": max(0, int((
                                                                                                                       a.ends_at - timezone.now()).total_seconds()))})

#ذخیره جواب
@require_POST
def save_answer(request, attempt_id): #این تابع با Ajax صدا زده می‌شود (وقتی کاربر گزینه‌ای را انتخاب می‌کند)
    try:
        a = owned_attempt(request, attempt_id) #چک می‌کند هنوز فعال باشد
    except PermissionError:
        return JsonResponse({"ok": False}, status=403)
    if a.status != "active" or timezone.now() >= a.ends_at:
        if a.status == "active": finalize(a, True)
        return JsonResponse({"ok": False, "expired": True}, status=409)
    try:
        data = json.loads(request.body); #داده JSON را می‌خواند
        qid = int(data["question_id"]);
        cid = data.get("choice_id");
        marked = bool(data.get("marked", False))
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return JsonResponse({"ok": False}, status=400)
    allowed_ids = [link.question_id for link in attempt_question_links(a)]
    #چک می‌کند سؤال متعلق به این آزمون باشد
    # فقط سؤال‌هایی که متعلق به این تلاش هستند قبول کن
    if qid not in allowed_ids: return JsonResponse({"ok": False}, status=400)
    choice = get_object_or_404(Choice, pk=cid, question_id=qid) if cid is not None else None
    answer, _ = AttemptAnswer.objects.get_or_create(attempt=a, question_id=qid)
    answer.selected_choice = choice;
    answer.marked_for_review = marked;
    answer.save()
    return JsonResponse({"ok": True})

#وقتی کاربر تحویل می‌دهد یا زمان تمام می‌شود
def finalize(a, expired=False):
    if a.status != "active": return
    links = attempt_question_links(a)
    answers = {x.question_id: x for x in a.answers.select_related("selected_choice")}
    right = wrong = blank = 0
    for link in links:
        ans = answers.get(link.question_id)
        if not ans or not ans.selected_choice_id:
            blank += 1
        elif ans.selected_choice.is_correct:
            right += 1
        else:
            wrong += 1
    total = len(links);
    #تعداد درست / غلط / نزده را می‌شمارد
    a.correct_count = right;
    a.wrong_count = wrong;
    a.unanswered_count = blank
    #درصد را با دقت Decimal حساب می‌کند
    a.score_percent = (Decimal(right) * 100 / total).quantize(Decimal("0.01")) if total else 0
    #وضعیت را submitted یا expired می‌کند
    a.status = "expired" if expired else "submitted";
    a.submitted_at = timezone.now();
    a.save()
    #گر کاربر لاگین باشد، پیشرفت او را به‌روز می‌کند (بهترین نمره، تعداد تلاش‌ها، وضعیت completed یا unlocked)
    if a.user_id:
        progress, _ = UserExamProgress.objects.get_or_create(user_id=a.user_id, exam=a.exam)
        progress.attempts_count = Attempt.objects.filter(user_id=a.user_id, exam=a.exam,
                                                         status__in=["submitted", "expired"]).count()
        progress.last_score = a.score_percent
        progress.best_score = max(progress.best_score, a.score_percent)
        progress.status = "completed" if progress.best_score >= a.exam.minimum_score else "unlocked"
        if progress.unlocked_at is None:
            progress.unlocked_at = a.started_at
        if progress.status == "completed" and progress.completed_at is None:
            progress.completed_at = a.submitted_at
        progress.save()

#تحویل آزمون و نتیجه
@require_POST
def submit_exam(request, attempt_id):
    try:
        a = owned_attempt(request, attempt_id)
    except PermissionError:
        return HttpResponseForbidden("دسترسی مجاز نیست.") # با قفل دیتابیس (select_for_update) نهایی می‌کند تا دو بار اجرا نشود
    with transaction.atomic():
        a = Attempt.objects.select_for_update().get(pk=a.pk)
        if a.status == "active": finalize(a, timezone.now() >= a.ends_at)
    return redirect("result", attempt_id=a.pk)

# اگر هنوز فعال باشد و زمان تمام شده باشد، نهایی می‌کند
# لیست کامل سؤالات + جواب انتخاب‌شده + درست یا غلط بودن را آماده می‌کند
# صفحه نتیجه را نشان می‌دهد
def result(request, attempt_id):
    try:
        a = owned_attempt(request, attempt_id)
    except PermissionError:
        return HttpResponseForbidden("دسترسی مجاز نیست.")
    if a.status == "active":
        if timezone.now() >= a.ends_at:
            finalize(a, True)
        else:
            return redirect("take_exam", attempt_id=a.pk)
    links = attempt_question_links(a)
    answers = {x.question_id: x for x in a.answers.select_related("selected_choice")}
    review = []
    for link in links:
        q = link.question
        ans = answers.get(q.pk)
        selected = ans.selected_choice if ans else None
        topic = q.topic
        review.append({
            "question": q,
            "choices": q.choices.all(),
            "selected": selected,
            "is_correct": bool(selected and selected.is_correct),
            "topic_title": topic.title if topic else "—",
            "chapter": q.chapter_number or "—",
            "section": q.section_number or "—",
            "external_id": (topic.external_id if topic else "") or "—",
        })
    return render(request, "portal/result.html", {"attempt": a, "review": review})
# این سیستم مثل یک بازی مرحله‌ای آموزشی است:
#
# مسیرها (Track) → مراحل (Stage) → آزمون‌ها (Exam)
# بعضی مراحل و آزمون‌ها قفل هستند و باید قبلی‌ها را کامل کنی
# می‌توانی مهمان آزمون بدهی، بعداً با ثبت‌نام پیشرفتت حفظ می‌شود
# هر آزمون یک عکس فوری از سؤالاتش می‌گیرد تا عادلانه باشد
# پیشرفت کاربر دقیق ذخیره می‌شود و نقاط قوت/ضعفش هم تحلیل می‌شود