from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("portal", "0009_exam_topic_resource")]
    operations = [
        migrations.AddField(
            model_name="question",
            name="chapter_number",
            field=models.CharField(blank=True, db_index=True, max_length=50),
        ),
        migrations.AddField(
            model_name="question",
            name="section_number",
            field=models.CharField(blank=True, max_length=50),
        ),
    ]
