from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("portal", "0010_question_chapter_section")]
    operations = [
        migrations.AddField(
            model_name="exam",
            name="duration_seconds",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
