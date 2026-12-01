from django.contrib import admin
from .models import StudyChoice, StudyQuestion, StudyTopic


class StudyChoiceInline(admin.TabularInline):
    model = StudyChoice
    extra = 4
    min_num = 4
    max_num = 4


@admin.register(StudyTopic)
class StudyTopicAdmin(admin.ModelAdmin):
    list_display = ("title", "external_id", "is_active")
    list_filter = ("is_active",)
    search_fields = ("title", "external_id")


@admin.register(StudyQuestion)
class StudyQuestionAdmin(admin.ModelAdmin):
    list_display = ("id", "topic", "chapter_number", "section_number", "is_active")
    list_filter = ("topic", "chapter_number", "is_active")
    search_fields = ("text", "topic__title", "topic__external_id", "chapter_number", "section_number")
    inlines = [StudyChoiceInline]
