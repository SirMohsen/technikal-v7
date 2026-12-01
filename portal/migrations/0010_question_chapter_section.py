from django.db import migrations, models


def copy_legacy_topic_metadata(apps, schema_editor):
    Question = apps.get_model("portal", "Question")
    alias = schema_editor.connection.alias
    for question in Question.objects.using(alias).select_related("topic").iterator():
        updates = {}
        if not question.chapter_number and question.topic.chapter_number:
            updates["chapter_number"] = question.topic.chapter_number
        if not question.section_number and question.topic.section_number:
            updates["section_number"] = question.topic.section_number
        if updates:
            Question.objects.using(alias).filter(pk=question.pk).update(**updates)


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
        migrations.RunPython(copy_legacy_topic_metadata, migrations.RunPython.noop),
    ]
