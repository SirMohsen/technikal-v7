import random
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from .models import Exam, ExamQuestion, ExamStage, ExamTopicResource, ExamTrack, Question, Topic

QUESTION_BANK_TRACK_CODE = "question-bank"


def _normalize_name(value):
    value = str(value or "").strip().replace("ي", "ی").replace("ك", "ک")
    value = value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    return "".join(value.split()).casefold()


def eligible_bank_topics(track):
    resources = ExamTopicResource.objects.filter(is_active=True)
    if track.code == "execution":
        resources = resources.filter(for_execution=True)
    elif track.code == "supervision":
        resources = resources.filter(for_supervision=True)
    else:
        return Topic.objects.none()
    allowed_names = {_normalize_name(name) for name in resources.values_list("topic_name", flat=True)}
    return [topic for topic in Topic.objects.filter(
        track__code=QUESTION_BANK_TRACK_CODE, is_active=True
    ).order_by("title") if _normalize_name(topic.title) in allowed_names]


def _valid_questions(queryset):
    result = []
    for question in queryset.prefetch_related("choices"):
        choices = list(question.choices.all())
        if len(choices) == 4 and sum(choice.is_correct for choice in choices) == 1:
            result.append(question)
    return result


def build_auto_exam(track, kind, topic=None, chapter=""):
    """Create a fresh, immutable exam from the neutral question bank."""
    stage_number_by_kind = {"chapter": 2, "topic": 3, "comprehensive": 4}
    if kind not in stage_number_by_kind:
        raise ValueError("نوع آزمون معتبر نیست.")
    stage_number = stage_number_by_kind[kind]
    allowed_topics = eligible_bank_topics(track)
    allowed_ids = [item.pk for item in allowed_topics]
    if not allowed_ids:
        raise ValueError("هیچ مبحث فعالی در فایل منابع برای این رشته پیدا نشد.")

    if kind == "chapter":
        if topic is None or topic.pk not in allowed_ids or not str(chapter).strip():
            raise ValueError("مبحث یا شماره فصل انتخاب‌شده معتبر نیست.")
        normalized_chapter = _normalize_name(chapter)
        chapter_questions = Question.objects.filter(
            topic=topic, topic__is_active=True, is_active=True,
        ).order_by("pk")
        matching_ids = [
            question.pk for question in chapter_questions
            if _normalize_name(question.chapter_number) == normalized_chapter
        ]
        queryset = Question.objects.filter(pk__in=matching_ids).order_by("pk")
        title_base = f"آزمون سرفصل {topic.title} - فصل {chapter}"
    elif kind == "topic":
        if topic is None or topic.pk not in allowed_ids:
            raise ValueError("مبحث انتخاب‌شده در منابع این رشته وجود ندارد.")
        queryset = Question.objects.filter(
            topic=topic, topic__is_active=True, is_active=True,
        ).order_by("pk")
        title_base = f"آزمون مبحث {topic.title}"
    else:
        queryset = Question.objects.filter(
            topic_id__in=allowed_ids, topic__is_active=True, is_active=True,
        )
        title_base = "آزمون جامع ۶۰ سؤالی"

    questions = _valid_questions(queryset)
    if kind == "comprehensive":
        if len(questions) < 60:
            raise ValueError(f"برای آزمون جامع ۶۰ سؤالی، حداقل ۶۰ سؤال معتبر لازم است؛ اکنون {len(questions)} سؤال موجود است.")
        grouped = {}
        for question in questions:
            grouped.setdefault(question.topic_id, []).append(question)
        resource_weights = {
            _normalize_name(row["topic_name"]): float(row["question_percentage"] or 0)
            for row in ExamTopicResource.objects.filter(is_active=True).values("topic_name", "question_percentage")
        }
        weights = {}
        for topic_id, pool in grouped.items():
            name = pool[0].topic.title
            weight = resource_weights.get(_normalize_name(name), 0)
            weights[topic_id] = weight if weight > 0 else 1.0
        # Weighted draw without replacement; exhausted topics are removed from
        # the draw, so a small topic cannot prevent reaching 60 questions.
        selected = []
        while len(selected) < 60:
            available_topic_ids = [topic_id for topic_id, pool in grouped.items() if pool]
            chosen_topic_id = random.choices(
                available_topic_ids,
                weights=[weights[topic_id] for topic_id in available_topic_ids],
                k=1,
            )[0]
            pool = grouped[chosen_topic_id]
            selected.append(pool.pop(random.randrange(len(pool))))
        questions = selected
    if not questions:
        raise ValueError("برای انتخاب انجام‌شده سؤال فعال و دارای چهار گزینه معتبر پیدا نشد.")

    stage, _ = ExamStage.objects.get_or_create(
        track=track, number=stage_number,
        defaults={
            "title": {2: "آزمون بر اساس سرفصل", 3: "آزمون بر اساس مباحث", 4: "آزمون جامع"}[stage_number],
            "description": "آزمون‌ها به‌صورت خودکار از بانک سؤالات و منابع آزمون ساخته می‌شوند.",
            "order": stage_number, "required_completion_percent": 0, "is_active": True,
        },
    )
    if not stage.is_active:
        raise ValueError("این مرحله در حال حاضر غیرفعال است.")

    stamp = timezone.now().strftime("%Y%m%d%H%M%S%f")
    slug_base = slugify(f"auto-{track.code}-{kind}-{stamp}", allow_unicode=True)[:200]
    slug = slug_base
    suffix = 1
    while Exam.objects.filter(slug=slug).exists():
        suffix += 1
        slug = f"{slug_base}-{suffix}"[:230]

    duration = 150 if kind == "comprehensive" else 60
    with transaction.atomic():
        last_order = Exam.objects.filter(track=track, stage=stage).order_by("-display_order").values_list("display_order", flat=True).first() or 0
        exam = Exam.objects.create(
            track=track, stage=stage, display_order=last_order + 1,
            access_type="free", title=title_base, slug=slug,
            description=("تولید خودکار از بانک سؤالات بر اساس منابع آزمون."),
            mode="comprehensive" if kind == "comprehensive" else "topic",
            duration_minutes=duration, duration_seconds=(9000 if kind == "comprehensive" else 0), question_limit=len(questions),
            is_free=True, guest_allowed=False, is_published=True,
            published_at=timezone.now(),
        )
        ExamQuestion.objects.bulk_create([
            ExamQuestion(exam=exam, question=question, order=index, points=1)
            for index, question in enumerate(questions, start=1)
        ], batch_size=500)
    return exam
