from django.db import models


class StudyTopic(models.Model):
    external_id = models.CharField(max_length=64, unique=True, db_index=True)
    title = models.CharField(max_length=180)
    slug = models.CharField(max_length=190, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["title"]
        verbose_name = "مبحث مطالعه"
        verbose_name_plural = "مباحث مطالعه"

    def __str__(self):
        return self.title


class StudyQuestion(models.Model):
    topic = models.ForeignKey(StudyTopic, on_delete=models.PROTECT, related_name="questions")
    chapter_number = models.CharField(max_length=50, blank=True, db_index=True)
    section_number = models.CharField(max_length=50, blank=True)
    text = models.TextField()
    explanation = models.TextField(blank=True)
    source_title = models.CharField(max_length=220, blank=True)
    source_year = models.PositiveSmallIntegerField(null=True, blank=True)
    difficulty = models.CharField(
        max_length=10,
        choices=[("easy", "آسان"), ("medium", "متوسط"), ("hard", "دشوار")],
        default="medium",
    )
    tags = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["topic_id", "chapter_number", "pk"]
        indexes = [
            models.Index(fields=["topic", "chapter_number", "is_active"], name="study_q_topic_chap_idx"),
        ]
        verbose_name = "سؤال مطالعه"
        verbose_name_plural = "سؤالات مطالعه"

    def __str__(self):
        return f"{self.topic.title} / فصل {self.chapter_number} / {self.pk}"


class StudyChoice(models.Model):
    question = models.ForeignKey(StudyQuestion, on_delete=models.CASCADE, related_name="choices")
    label = models.CharField(max_length=1, choices=[(x, x) for x in "ABCD"])
    text = models.TextField()
    is_correct = models.BooleanField(default=False)

    class Meta:
        ordering = ["label"]
        constraints = [
            models.UniqueConstraint(fields=["question", "label"], name="study_choice_question_label_uniq"),
        ]
        verbose_name = "گزینه سؤال مطالعه"
        verbose_name_plural = "گزینه‌های سؤال مطالعه"

    def __str__(self):
        return f"{self.label}: {self.text[:50]}"
