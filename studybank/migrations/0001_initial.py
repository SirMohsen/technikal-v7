from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="StudyTopic",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("external_id", models.CharField(db_index=True, max_length=64, unique=True)),
                ("title", models.CharField(max_length=180)),
                ("slug", models.CharField(blank=True, max_length=190)),
                ("is_active", models.BooleanField(default=True)),
            ],
            options={"ordering": ["title"], "verbose_name": "مبحث مطالعه", "verbose_name_plural": "مباحث مطالعه"},
        ),
        migrations.CreateModel(
            name="StudyQuestion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("chapter_number", models.CharField(blank=True, db_index=True, max_length=50)),
                ("section_number", models.CharField(blank=True, max_length=50)),
                ("text", models.TextField()),
                ("explanation", models.TextField(blank=True)),
                ("source_title", models.CharField(blank=True, max_length=220)),
                ("source_year", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("difficulty", models.CharField(choices=[("easy", "آسان"), ("medium", "متوسط"), ("hard", "دشوار")], default="medium", max_length=10)),
                ("tags", models.JSONField(blank=True, default=list)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("topic", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="questions", to="studybank.studytopic")),
            ],
            options={"ordering": ["topic_id", "chapter_number", "pk"], "verbose_name": "سؤال مطالعه", "verbose_name_plural": "سؤالات مطالعه"},
        ),
        migrations.CreateModel(
            name="StudyChoice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("label", models.CharField(choices=[("A", "A"), ("B", "B"), ("C", "C"), ("D", "D")], max_length=1)),
                ("text", models.TextField()),
                ("is_correct", models.BooleanField(default=False)),
                ("question", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="choices", to="studybank.studyquestion")),
            ],
            options={"ordering": ["label"], "verbose_name": "گزینه سؤال مطالعه", "verbose_name_plural": "گزینه‌های سؤال مطالعه"},
        ),
        migrations.AddIndex(
            model_name="studyquestion",
            index=models.Index(fields=["topic", "chapter_number", "is_active"], name="study_q_topic_chap_idx"),
        ),
        migrations.AddConstraint(
            model_name="studychoice",
            constraint=models.UniqueConstraint(fields=("question", "label"), name="study_choice_question_label_uniq"),
        ),
    ]
