from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("portal", "0011_exam_duration_seconds")]
    operations = [
        migrations.AddField(
            model_name="examtopicresource",
            name="question_percentage",
            field=models.DecimalField(
                blank=True, decimal_places=2, help_text="درصد سهم مبحث در آزمون جامع، مطابق فایل منابع آزمون",
                max_digits=5, null=True,
            ),
        ),
    ]
