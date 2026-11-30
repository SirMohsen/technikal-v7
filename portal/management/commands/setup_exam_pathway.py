from django.core.management.base import BaseCommand
from portal.models import ExamTrack, ExamStage

STAGES = [
    (
        0,
        "آشنایی و سنجش اولیه",
        "انجام این آزمون ها نیاز به ثبت نام ندارد. اما برای بررسی پیشرفت خودتان بهتر است ثبت نام انجام دهید "
        "آزمون ها سه سواله است و تعیین سطح پس از 5 آزمون توسط هوش مصنوعی انجام می شود"
    ),
    (
        1,
        "مطالعه و تمرین مباحث",
        "مباحث به صورت شخصی سازی شده بررسی می شود و کلید واژه ها متناسب با سطح تسلط شما بر مباحث تنظیم می شود",
    ),
    (
        2,
        "آزمون بر اساس سرفصل",
        "کلیه سرفصل های مباحث مختلف به ترتیب در آزمون ها بررسی می شود و با توجه به بررسی پیشرفت شما، چارت مباحث تنظیم و در اختیار شما قرار می گیرد",
    ),
    (
        3,
        "آزمون تشخیص مباحث",
        "در این آزمون ا تمرکز بر ایجاد توانایی تشخیص مباحث مختلف در آزمون ترکیبی می باشد",
    ),
    (
        4,
        "آزمون جامع",
        "شبیه‌سازی شرایط آزمون اصلی با زمان‌بندی واقعی و ارزیابی جامع.",
    ),
]


class Command(BaseCommand):
    help = "Create the default preparation stages (0–4) for every active exam track."

    def handle(self, *args, **options):
        created = updated = 0
        for track in ExamTrack.objects.filter(is_active=True):
            for number, title, description in STAGES:
                _, was_created = ExamStage.objects.update_or_create(
                    track=track,
                    number=number,
                    defaults={
                        "title": title,
                        "description": description,
                        "order": number,
                        "is_active": True,
                        "required_completion_percent": 0 if number <= 1 else 100,
                    },
                )
                created += int(was_created)
                updated += int(not was_created)
        self.stdout.write(
            self.style.SUCCESS(
                f"Pathway stages ready. Created: {created}; updated: {updated}."
            )
        )
        self.stdout.write(
            "Next: open Admin > Exams and assign each published exam to a stage, topic, order and access rule."
        )
