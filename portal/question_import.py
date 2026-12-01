"""Validated bulk import of exam questions from XLSX or CSV files.

Primary Excel structure (Persian headers — basis of the question bank):
  ای دی مبحث | نام مبحث | شماره فصل | شماره بند | سوال | جواب1 | جواب2 | جواب3 | جواب4 | جواب صحیح | پاسخ تشریحی

- ای دی مبحث: unique identifier (stored as Topic.external_id)
- شماره فصل / شماره بند: text fields
- The question bank is independent of any exam; admin assigns questions to exams
  later via the assign view (by unique topic external_id / topic).

Legacy English headers are still accepted for backward compatibility.
"""

import csv
import io
import re
import json
import zipfile
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook, load_workbook
from studybank.models import StudyChoice, StudyQuestion, StudyTopic
from .models import (
    Choice,
    Exam,
    ExamQuestion,
    ExamStage,
    ExamTrack,
    ExamTopicResource,
    Question,
    Topic,
)


# Primary (new) Persian headers
PERSIAN_HEADERS = [
    "ای دی مبحث",
    "نام مبحث",
    "شماره فصل",
    "شماره بند",
    "سوال",
    "جواب1",
    "جواب2",
    "جواب3",
    "جواب4",
    "جواب صحیح",
    "پاسخ تشریحی",
]

# Aliases / normalized keys for Persian format
PERSIAN_ALIASES = {
    "ای دی مبحث": "topic_id",
    "ایدی مبحث": "topic_id",
    "id مبحث": "topic_id",
    "topic_id": "topic_id",
    "نام مبحث": "topic_name",
    "topic name": "topic_name",
    "نام_مبحث": "topic_name",
    "شماره فصل": "chapter",
    "chapter": "chapter",
    "chapter_number": "chapter",
    "شماره_فصل": "chapter",
    "شماره بند": "section",
    "section": "section",
    "section_number": "section",
    "شماره_بند": "section",
    "سوال": "question",
    "question": "question",
    "سؤال": "question",
    "جواب1": "option_a",
    "option_a": "option_a",
    "جواب ۲": "option_b",
    "جواب2": "option_b",
    "option_b": "option_b",
    "جواب3": "option_c",
    "option_c": "option_c",
    "جواب4": "option_d",
    "option_d": "option_d",
    "جواب صحیح": "correct",
    "correct": "correct",
    "correct_option": "correct",
    "جواب_صحیح": "correct",
    "پاسخ تشریحی": "explanation",
    "explanation": "explanation",
    "پاسخ_تشریحی": "explanation",
}

# Legacy English headers
LEGACY_HEADERS = [
    "track_code", "topic_slug", "question", "option_a", "option_b",
    "option_c", "option_d", "correct_option", "explanation",
    "source_title", "source_year", "difficulty", "tags",
]

MAX_UPLOAD_SIZE = 10 * 1024 * 1024
MAX_ROWS = 10000
MAX_XLSX_ENTRIES = 2000
MAX_XLSX_UNCOMPRESSED = 100 * 1024 * 1024
MAX_XLSX_RATIO = 200
QUESTION_BANK_TRACK_CODE = "question-bank"
QUESTIONS_PER_AUTO_EXAM = 3


def sample_file(request):
    """Download a sample Excel file with the new Persian column structure."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Questions"
    ws.append(PERSIAN_HEADERS)
    ws.append([
        "1001",
        "مبحث نمونه",
        "۱",
        "۱-۱",
        "متن نمونه سؤال را اینجا وارد کنید",
        "متن گزینه اول",
        "متن گزینه دوم",
        "متن گزینه سوم",
        "متن گزینه چهارم",
        "1",  # جواب صحیح: 1 / 2 / 3 / 4 یا A/B/C/D
        "توضیح تشریحی پاسخ را اینجا وارد کنید",
    ])

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = "A1:K2"

    for col, width in {
        "A": 14, "B": 22, "C": 12, "D": 12, "E": 48,
        "F": 28, "G": 28, "H": 28, "I": 28, "J": 14, "K": 40,
    }.items():
        ws.column_dimensions[col].width = width

    output = io.BytesIO()
    wb.save(output)

    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = (
        'attachment; filename="question_bank_template.xlsx"'
    )
    return response


def _normalize_header(h):
    text = str(h or "").strip().lower()
    # remove zero-width and extra spaces
    text = re.sub(r"[\u200c\u200f\u202a-\u202e]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _map_headers(raw_headers):
    """Return (format, index_map) where format is 'persian' or 'legacy'."""
    normalized = [_normalize_header(h) for h in raw_headers]

    # Try Persian first
    persian_map = {}
    for i, h in enumerate(normalized):
        key = PERSIAN_ALIASES.get(h) or PERSIAN_ALIASES.get(h.replace(" ", ""))
        if key:
            persian_map[key] = i

    required_persian = {"topic_id", "topic_name", "question", "option_a", "option_b", "option_c", "option_d", "correct"}
    if required_persian.issubset(persian_map.keys()):
        return "persian", persian_map

    # Legacy English
    legacy_norm = [h.replace(" ", "_") for h in normalized]
    legacy_map = {}
    for i, h in enumerate(legacy_norm):
        if h in LEGACY_HEADERS:
            legacy_map[h] = i
    if all(k in legacy_map for k in ("track_code", "topic_slug", "question", "option_a", "option_b", "option_c", "option_d", "correct_option")):
        return "legacy", legacy_map

    raise ValueError(
        "ستون‌های فایل با ساختار مورد انتظار مطابقت ندارد. "
        "ساختار اصلی: ای دی مبحث | نام مبحث | شماره فصل | شماره بند | سوال | جواب1 | جواب2 | جواب3 | جواب4 | جواب صحیح | پاسخ تشریحی"
    )


def _read_rows(upload):
    """Read a strictly validated XLSX workbook without executing formulas."""
    name = (upload.name or "").lower()
    if not name.endswith(".xlsx"):
        raise ValueError("فقط فایل Excel با پسوند xlsx پشتیبانی می‌شود.")

    # XLSX is a ZIP container. Check its signature and resource limits before
    # passing it to openpyxl to reduce malformed-file and ZIP-bomb risk.
    upload.seek(0)
    signature = upload.read(4)
    upload.seek(0)
    if signature != b"PK\x03\x04":
        raise ValueError("ساختار فایل معتبر نیست؛ فایل باید یک Excel واقعی با فرمت xlsx باشد.")

    try:
        with zipfile.ZipFile(upload) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_XLSX_ENTRIES:
                raise ValueError("ساختار داخلی فایل Excel معتبر نیست یا بیش از حد پیچیده است.")
            total_size = sum(info.file_size for info in infos)
            if total_size > MAX_XLSX_UNCOMPRESSED:
                raise ValueError("حجم بازشده فایل Excel بیش از حد مجاز است.")
            for info in infos:
                if info.flag_bits & 0x1:
                    raise ValueError("فایل Excel رمزگذاری‌شده پشتیبانی نمی‌شود.")
                if info.filename.startswith(("/", "\\")) or ".." in info.filename.split("/"):
                    raise ValueError("ساختار داخلی فایل Excel نامعتبر است.")
                if info.file_size and info.compress_size == 0:
                    raise ValueError("فایل Excel ساختار فشرده‌سازی نامعتبر دارد.")
                if info.compress_size and info.file_size / info.compress_size > MAX_XLSX_RATIO:
                    raise ValueError("فایل Excel نسبت فشرده‌سازی غیرمجاز دارد.")
                if "externallinks/" in info.filename.lower() or info.filename.lower().endswith("vbaproject.bin"):
                    raise ValueError("فایل‌های دارای پیوند خارجی یا محتوای اجرایی مجاز نیستند.")
            if "[Content_Types].xml" not in archive.namelist() or "xl/workbook.xml" not in archive.namelist():
                raise ValueError("فایل انتخاب‌شده یک workbook معتبر Excel نیست.")
    except zipfile.BadZipFile:
        raise ValueError("فایل Excel خراب است یا ساختار معتبر xlsx ندارد.")
    finally:
        upload.seek(0)

    try:
        wb = load_workbook(upload, read_only=True, data_only=False, keep_links=False)
        ws = wb.active
        if (ws.max_row or 0) > MAX_ROWS + 1 or (ws.max_column or 0) > 20:
            wb.close()
            raise ValueError("ابعاد فایل Excel از حد مجاز بیشتر است.")
        values = ws.iter_rows(values_only=False)
        header_cells = next(values, None)
        if not header_cells:
            wb.close()
            raise ValueError("فایل اکسل خالی است یا ردیف عنوان ستون‌ها را ندارد.")
        if any(cell.data_type == "f" for cell in header_cells):
            wb.close()
            raise ValueError("در ردیف عنوان ستون‌ها فرمول مجاز نیست.")
        headers = [cell.value for cell in header_cells]
        fmt, indexes = _map_headers(headers)
        rows = []
        for number, cells in enumerate(values, start=2):
            if not cells or not any(cell.value not in (None, "") for cell in cells):
                continue
            if any(cell.data_type == "f" for cell in cells):
                raise ValueError(f"ردیف {number}: وجود فرمول در فایل مجاز نیست؛ مقدار نهایی را وارد کنید.")
            values_row = [cell.value for cell in cells]
            row_dict = {
                key: (values_row[index] if index < len(values_row) else None)
                for key, index in indexes.items()
            }
            rows.append((number, row_dict, fmt))
            if len(rows) > MAX_ROWS:
                raise ValueError(f"حداکثر تعداد مجاز در هر فایل {MAX_ROWS} سؤال است.")
        wb.close()
        return rows
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("خواندن فایل Excel ممکن نشد؛ لطفاً فایل را در Excel باز و دوباره با فرمت xlsx ذخیره کنید.") from exc
    finally:
        upload.seek(0)


def get_question_bank_track():
    """Return the reserved, inactive track used only as neutral question storage."""
    track, created = ExamTrack.objects.get_or_create(
        code=QUESTION_BANK_TRACK_CODE,
        defaults={
            "title": "بانک عمومی سؤالات (داخلی)",
            "subtitle": "محل نگهداری سؤالات واردشده پیش از تخصیص به مسیر آزمون",
            "is_active": False,
        },
    )
    if track.is_active:
        track.is_active = False
        track.save(update_fields=["is_active"])
    return track


def _clean(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _normalize_correct(value):
    """Accept 1/2/3/4 or A/B/C/D (Persian/Arabic digits too)."""
    text = _clean(value).upper()
    text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    mapping = {
        "1": "A", "A": "A", "الف": "A",
        "2": "B", "B": "B", "ب": "B",
        "3": "C", "C": "C", "ج": "C",
        "4": "D", "D": "D", "د": "D",
    }
    return mapping.get(text, text)


def _validate_year(value):
    if value is None or str(value).strip() == "":
        return None
    text = _clean(value)
    translation = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    text = text.translate(translation)
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".")[0]
    if not re.fullmatch(r"\d+", text):
        raise ValueError
    year = int(text)
    if year <= 1380:
        raise ValueError
    return year


def _parse_tags(value):
    if value is None or value == "":
        return []
    if isinstance(value, bool):
        return [value]
    if isinstance(value, (int, float)):
        return [value]
    text = _clean(value)
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError("مقدار tags در قالب JSON باید آرایه باشد.")
            return parsed
        except json.JSONDecodeError as exc:
            raise ValueError("ساختار JSON ستون tags معتبر نیست.") from exc
    parts = [part.strip() for part in re.split(r"[,;|\n]", text) if part.strip()]
    result = []
    for part in parts:
        normalized = part.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        if re.fullmatch(r"-?\d+", normalized):
            result.append(int(normalized))
        elif re.fullmatch(r"-?\d+\.\d+", normalized):
            result.append(float(normalized))
        else:
            result.append(part)
    return result


def _validate(rows, default_track_code=None):
    """Validate all rows against the neutral question-bank track; never select an exam."""
    errors = []
    prepared = []
    topic_cache = {}
    existing_text_cache = {}
    seen = set()
    bank_track = get_question_bank_track()

    for row_number, row, fmt in rows:
        problems = []
        existing_question_id = None
        if fmt == "persian":
            topic_id = _clean(row.get("topic_id"))
            topic_name = _clean(row.get("topic_name"))
            chapter = _clean(row.get("chapter"))
            section = _clean(row.get("section"))
            question_text = _clean(row.get("question"))
            options = {letter: _clean(row.get(f"option_{letter.lower()}")) for letter in "ABCD"}
            correct = _normalize_correct(row.get("correct"))
            explanation = _clean(row.get("explanation"))
            difficulty, year, tags, source_title = "medium", None, [], ""
            topic_slug = f"ext-{topic_id}" if topic_id else ""
            if not topic_id:
                problems.append("ای دی مبحث الزامی است.")
            if len(topic_id) > 64:
                problems.append("ای دی مبحث نباید بیشتر از ۶۴ نویسه باشد.")
            if not topic_name:
                problems.append("نام مبحث الزامی است.")
            if len(topic_name) > 180:
                problems.append("نام مبحث نباید بیشتر از ۱۸۰ نویسه باشد.")
            if not question_text:
                problems.append("متن سؤال خالی است.")
            if any(not value for value in options.values()):
                problems.append("متن هر چهار گزینه باید تکمیل شود.")
            if correct not in {"A", "B", "C", "D"}:
                problems.append("جواب صحیح باید یکی از ۱، ۲، ۳، ۴ یا A، B، C، D باشد.")
            cache_key = (bank_track.pk, topic_id)
            if cache_key not in topic_cache and topic_id:
                topic_cache[cache_key] = Topic.objects.filter(track=bank_track, external_id=topic_id).first()
            topic = topic_cache.get(cache_key)
            normalized_text = re.sub(r"\s+", " ", question_text).casefold()
            duplicate_key = (topic_id, normalized_text) if topic_id and question_text else None
            if duplicate_key and duplicate_key in seen:
                problems.append("این سؤال در همین فایل تکراری است.")
            elif duplicate_key:
                seen.add(duplicate_key)
                if topic:
                    if topic.pk not in existing_text_cache:
                        existing_text_cache[topic.pk] = {
                            re.sub(r"\s+", " ", value["text"]).casefold(): value["id"]
                            for value in Question.objects.filter(topic=topic).values("id", "text")
                        }
                    existing_question_id = existing_text_cache[topic.pk].get(normalized_text)
            if problems:
                errors.append(f"ردیف {row_number}: " + "؛ ".join(problems))
            else:
                prepared.append({
                    "fmt": "persian", "topic": topic, "track": bank_track,
                    "topic_id": topic_id, "topic_name": topic_name, "topic_slug": topic_slug,
                    "chapter": chapter, "section": section, "text": question_text,
                    "explanation": explanation, "source_title": source_title,
                    "source_year": year, "difficulty": difficulty, "tags": tags,
                    "options": options, "correct": correct,
                    "existing_question_id": existing_question_id if topic else None,
                })
        else:
            # Legacy workbook support is retained, but its track_code is ignored:
            # imported questions still go only to the neutral bank.
            topic_slug = _clean(row.get("topic_slug"))
            question_text = _clean(row.get("question"))
            options = {letter: _clean(row.get(f"option_{letter.lower()}")) for letter in "ABCD"}
            correct = _normalize_correct(row.get("correct_option"))
            difficulty = _clean(row.get("difficulty") or "medium").lower()
            difficulty = {"آسان": "easy", "ساده": "easy", "متوسط": "medium", "سخت": "hard", "دشوار": "hard"}.get(difficulty, difficulty)
            topic = Topic.objects.filter(track=bank_track, slug=topic_slug).first() if topic_slug else None
            if not topic_slug:
                problems.append("شناسه مبحث (topic_slug) در فایل قدیمی الزامی است.")
            if not question_text:
                problems.append("متن سؤال خالی است.")
            if any(not value for value in options.values()):
                problems.append("متن هر چهار گزینه باید تکمیل شود.")
            if correct not in {"A", "B", "C", "D"}:
                problems.append("correct_option باید یکی از A، B، C یا D باشد.")
            if difficulty not in {"easy", "medium", "hard"}:
                problems.append("difficulty باید easy، medium یا hard باشد.")
            try:
                year = _validate_year(row.get("source_year"))
            except (TypeError, ValueError, OverflowError):
                year = None
                problems.append("سال منبع باید یک عدد معتبر بعد از ۱۳۸۰ باشد.")
            normalized_text = re.sub(r"\s+", " ", question_text).casefold()
            duplicate_key = (topic_slug, normalized_text) if topic_slug and question_text else None
            if duplicate_key and duplicate_key in seen:
                problems.append("این سؤال در همین فایل تکراری است.")
            elif duplicate_key:
                seen.add(duplicate_key)
                if topic:
                    if topic.pk not in existing_text_cache:
                        existing_text_cache[topic.pk] = {
                            re.sub(r"\s+", " ", value["text"]).casefold(): value["id"]
                            for value in Question.objects.filter(topic=topic).values("id", "text")
                        }
                    existing_question_id = existing_text_cache[topic.pk].get(normalized_text)
            try:
                parsed_tags = _parse_tags(row.get("tags"))
            except (TypeError, ValueError) as exc:
                parsed_tags = []
                problems.append(f"مقدار tags معتبر نیست: {exc}")
            if problems:
                errors.append(f"ردیف {row_number}: " + "؛ ".join(problems))
            else:
                prepared.append({
                    "fmt": "legacy", "topic": topic, "track": bank_track,
                    "topic_slug": topic_slug, "topic_id": None, "topic_name": None,
                    "chapter": "", "section": "", "text": question_text,
                    "explanation": _clean(row.get("explanation")),
                    "source_title": _clean(row.get("source_title"))[:220],
                    "source_year": year, "difficulty": difficulty, "tags": parsed_tags,
                    "options": options, "correct": correct,
                    "existing_question_id": existing_question_id if topic else None,
                })
    return prepared, errors


def _ensure_stage_zero(track):
    """Get or create the stage-0 (assessment) stage for a track."""
    stage, _ = ExamStage.objects.get_or_create(
        track=track,
        number=0,
        defaults={
            "title": "مرحله صفرم (سنجش اولیه)",
            "description": "آزمون‌های کوتاه سه‌سؤالی برای سنجش اولیه",
            "order": 0,
            "required_completion_percent": 0,
            "is_active": True,
        },
    )
    if not stage.is_active:
        stage.is_active = True
        stage.save(update_fields=["is_active"])
    return stage


def _unique_exam_slug(base):
    """Return a unique Exam.slug derived from base."""
    base = (slugify(base, allow_unicode=True) or "auto-exam")[:180]
    candidate = base
    n = 1
    while Exam.objects.filter(slug=candidate).exists():
        n += 1
        candidate = f"{base}-{n}"[:230]
    return candidate


def _create_auto_exams(track, question_ids, questions_per_exam=QUESTIONS_PER_AUTO_EXAM):
    """
    Split question_ids into consecutive groups of `questions_per_exam`.
    Each full group becomes one published free exam on stage 0.
    Any leftover (1..N-1) also becomes an exam so questions are never discarded.
    Returns (created_exams_count, leftover_count).
    """
    if not question_ids:
        return 0, 0

    stage = _ensure_stage_zero(track)
    last_order = (
        Exam.objects.filter(track=track, stage=stage)
        .order_by("-display_order")
        .values_list("display_order", flat=True)
        .first()
        or 0
    )
    stamp = timezone.now().strftime("%Y%m%d%H%M%S")
    created = 0
    idx = 0
    total = len(question_ids)

    while idx < total:
        chunk = question_ids[idx : idx + questions_per_exam]
        idx += len(chunk)
        n = len(chunk)
        last_order += 1
        title = f"آزمون سنجش {last_order} ({n} سؤال)"
        slug = _unique_exam_slug(f"assess-{track.code}-{stamp}-{last_order}")
        exam = Exam.objects.create(
            track=track,
            stage=stage,
            display_order=last_order,
            access_type="free",
            title=title,
            slug=slug,
            description=f"آزمون خودکار سنجش اولیه — {n} سؤال",
            mode="practice",
            duration_minutes=2,
            duration_seconds=90,
            question_limit=max(n, questions_per_exam),
            is_free=True,
            guest_allowed=True,
            is_published=True,
            published_at=timezone.now(),
        )
        ExamQuestion.objects.bulk_create(
            [
                ExamQuestion(exam=exam, question_id=qid, order=pos, points=1)
                for pos, qid in enumerate(chunk, start=1)
            ]
        )
        created += 1

    leftover = total % questions_per_exam
    return created, leftover



def _sync_questions_to_study_bank(prepared):
    """Mirror imported Persian question rows into the physically separate Stage 1 database."""
    created_questions = 0
    created_topics = 0
    with transaction.atomic(using="studybank"):
        for item in prepared:
            external_id = item.get("topic_id") or ("legacy:" + item.get("topic_slug", "unknown"))[:64]
            title = item.get("topic_name") or item.get("topic_slug") or external_id
            topic, was_created = StudyTopic.objects.using("studybank").get_or_create(
                external_id=external_id,
                defaults={"title": title, "slug": item.get("topic_slug", ""), "is_active": True},
            )
            if was_created:
                created_topics += 1
            elif topic.title != title and title:
                topic.title = title
                topic.save(using="studybank", update_fields=["title"])

            question = StudyQuestion.objects.using("studybank").filter(
                topic=topic, text=item["text"]
            ).first()
            was_created = question is None
            if was_created:
                question = StudyQuestion.objects.using("studybank").create(
                    topic=topic,
                    chapter_number=item.get("chapter", ""),
                    section_number=item.get("section", ""),
                    text=item["text"],
                    explanation=item.get("explanation", ""),
                    source_title=item.get("source_title", ""),
                    source_year=item.get("source_year"),
                    difficulty=item.get("difficulty", "medium"),
                    tags=item.get("tags", []),
                    is_active=True,
                )
            else:
                changed_fields = []
                for field, value in (
                    ("chapter_number", item.get("chapter", "")),
                    ("section_number", item.get("section", "")),
                    ("explanation", item.get("explanation", "")),
                ):
                    if value and getattr(question, field) != value:
                        setattr(question, field, value)
                        changed_fields.append(field)
                if changed_fields:
                    question.save(using="studybank", update_fields=changed_fields)
            if was_created:
                created_questions += 1
                StudyChoice.objects.using("studybank").bulk_create([
                    StudyChoice(
                        question=question,
                        label=letter,
                        text=choice_text,
                        is_correct=(letter == item["correct"]),
                    )
                    for letter, choice_text in item["options"].items()
                ])
    return {"created_questions": created_questions, "created_topics": created_topics}



def get_import_view(model_admin):
    @require_http_methods(["GET", "POST"])
    def view(request):
        if not model_admin.has_add_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        active_tracks = list(
            ExamTrack.objects.filter(is_active=True)
            .exclude(code=QUESTION_BANK_TRACK_CODE)
            .order_by("title")
        )

        if request.method == "POST":
            upload = request.FILES.get("file")

            if not upload:
                messages.error(request, "ابتدا فایل Excel را انتخاب کنید.")
            elif upload.size > MAX_UPLOAD_SIZE:
                messages.error(request, "حجم فایل نباید بیشتر از ۱۰ مگابایت باشد.")
            else:
                try:
                    rows = _read_rows(upload)
                    if not rows:
                        raise ValueError("هیچ ردیف سؤالی در فایل پیدا نشد.")
                    prepared, errors = _validate(rows)
                    if errors:
                        return render(request, "admin/portal/question/import.html", {
                            **model_admin.admin_site.each_context(request),
                            "title": "ورود سؤالات از Excel",
                            "opts": model_admin.model._meta,
                            "errors": errors[:100], "error_count": len(errors),
                            "valid_count": len(prepared),
                        })

                    created_questions = 0
                    updated_questions = 0
                    created_topics = 0
                    new_question_ids = []
                    # Questions always go to the neutral question-bank track.
                    # Assignment to execution / supervision / stage-0 is done
                    # automatically via ExamTopicResource (topic_name match).
                    dest_track = get_question_bank_track()

                    with transaction.atomic():
                        for item in prepared:
                            topic = None
                            if item["fmt"] == "persian":
                                topic = Topic.objects.filter(
                                    track=dest_track, external_id=item["topic_id"]
                                ).first()
                                if topic is None:
                                    topic, was_created = Topic.objects.get_or_create(
                                        track=dest_track,
                                        external_id=item["topic_id"],
                                        defaults={
                                            "title": item["topic_name"],
                                            "slug": item["topic_slug"],
                                            "chapter_number": item["chapter"],
                                            "section_number": item["section"],
                                            "is_active": True,
                                        },
                                    )
                                    if was_created:
                                        created_topics += 1
                                else:
                                    changed = False
                                    for field, value in (
                                        ("title", item["topic_name"]),
                                        ("chapter_number", item["chapter"]),
                                        ("section_number", item["section"]),
                                    ):
                                        if value and getattr(topic, field) != value:
                                            setattr(topic, field, value)
                                            changed = True
                                    if changed:
                                        topic.save()
                            else:
                                topic = Topic.objects.filter(
                                    track=dest_track, slug=item["topic_slug"]
                                ).first()
                                if topic is None:
                                    topic, was_created = Topic.objects.get_or_create(
                                        track=dest_track,
                                        slug=item["topic_slug"],
                                        defaults={
                                            "title": item["topic_slug"],
                                            "is_active": True,
                                        },
                                    )
                                    if was_created:
                                        created_topics += 1

                            if item.get("existing_question_id"):
                                question = Question.objects.get(pk=item["existing_question_id"])
                                changed_fields = []
                                for field, value in (
                                    ("chapter_number", item.get("chapter", "")),
                                    ("section_number", item.get("section", "")),
                                    ("explanation", item.get("explanation", "")),
                                ):
                                    if value and getattr(question, field) != value:
                                        setattr(question, field, value)
                                        changed_fields.append(field)
                                if changed_fields:
                                    question.save(update_fields=changed_fields)
                                updated_questions += 1
                            else:
                                question = Question.objects.create(
                                    topic=topic,
                                    chapter_number=item.get("chapter", ""),
                                    section_number=item.get("section", ""),
                                    text=item["text"],
                                    explanation=item["explanation"],
                                    source_title=item["source_title"],
                                    source_year=item["source_year"],
                                    difficulty=item["difficulty"],
                                    tags=item["tags"],
                                    is_active=True,
                                )
                                created_questions += 1
                                Choice.objects.bulk_create(
                                    [
                                        Choice(
                                            question=question,
                                            label=letter,
                                            text=choice_text,
                                            is_correct=(letter == item["correct"]),
                                        )
                                        for letter, choice_text in item["options"].items()
                                    ]
                                )
                            new_question_ids.append(question.pk)

                        # Auto-assign to execution / supervision / stage-0
                        # based on ExamTopicResource (topic_name match).
                        sync_stats = {"created_links": 0, "created_exams": 0, "matched_questions": 0}
                        if new_question_ids:
                            # Partial sync for new questions only (additive)
                            sync_stats = sync_stage0_exams_from_resources(new_question_ids)

                    try:
                        study_sync = _sync_questions_to_study_bank(prepared)
                        study_sync_message = f" {study_sync['created_questions']} سؤال نیز در بانک مستقل مطالعه ذخیره شد."
                    except Exception:
                        # The default exam bank has already committed. Report the
                        # separate database failure clearly without implying rollback.
                        study_sync_message = " هشدار: ذخیره در بانک مستقل مطالعه انجام نشد؛ اتصال دیتابیس دوم و اجرای migrate --database=studybank را بررسی کنید."
                    msg = f"{created_questions} سؤال جدید ثبت شد و {updated_questions} سؤال موجود به‌روزرسانی شد." + study_sync_message
                    if created_topics:
                        msg += f" {created_topics} مبحث جدید ایجاد شد."
                    if sync_stats.get("created_links"):
                        msg += (
                            f" {sync_stats['created_links']} اتصال به سنجش اولیه ایجاد شد"
                        )
                        if sync_stats.get("created_exams"):
                            msg += f" و {sync_stats['created_exams']} آزمون جدید ساخته شد"
                        msg += "."
                    else:
                        msg += (
                            " سؤالات در بانک ذخیره شدند. "
                            "در صورت وجود منابع آزمون با نام مبحث مطابق، به سنجش اولیه وصل می‌شوند؛ "
                            "در غیر این صورت بعد از ورود/به‌روزرسانی منابع همگام‌سازی انجام می‌شود."
                        )
                    messages.success(request, msg)
                    return redirect("admin:portal_question_changelist")
                except ValueError as exc:
                    messages.error(request, str(exc))
                except Exception:
                    # Avoid exposing internal paths, SQL, or implementation details in admin UI.
                    messages.error(request, "خطای غیرمنتظره در ثبت فایل رخ داد؛ فایل و ساختار داده‌ها را بررسی کنید.")

        return render(request, "admin/portal/question/import.html", {
            **model_admin.admin_site.each_context(request),
            "title": "ورود سؤالات از Excel",
            "opts": model_admin.model._meta,
        })
    return view


def get_assign_view(model_admin):
    """Assign questions from the bank (by topic / external_id) to an exam."""

    @require_http_methods(["GET", "POST"])
    def view(request):
        if not model_admin.has_change_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        exams = Exam.objects.select_related("track", "stage").order_by("track__title", "title")
        topics = Topic.objects.filter(is_active=True).select_related("track").order_by("track__title", "order", "title")

        if request.method == "POST":
            exam_id = request.POST.get("exam_id")
            topic_id = request.POST.get("topic_id")
            exam = Exam.objects.filter(pk=exam_id).select_related("track").first()
            topic = Topic.objects.filter(pk=topic_id).select_related("track").first()

            if not exam or not topic:
                messages.error(request, "آزمون یا مبحث انتخاب‌شده معتبر نیست.")
            elif topic.track_id != exam.track_id:
                messages.error(request, "مبحث و آزمون باید متعلق به یک مسیر باشند.")
            else:
                existing = set(exam.exam_questions.values_list("question_id", flat=True))
                questions = list(
                    Question.objects.filter(
                        topic=topic, is_active=True, topic__is_active=True
                    ).exclude(pk__in=existing).order_by("pk")
                )
                start_order = (
                    ExamQuestion.objects.filter(exam=exam)
                    .order_by("-order")
                    .values_list("order", flat=True)
                    .first()
                    or 0
                ) + 1

                with transaction.atomic():
                    ExamQuestion.objects.bulk_create(
                        [
                            ExamQuestion(exam=exam, question=q, order=start_order + index)
                            for index, q in enumerate(questions)
                        ],
                        batch_size=1000,
                    )

                if questions:
                    messages.success(
                        request,
                        f"{len(questions)} سؤال از مبحث «{topic.title}» "
                        f"(ای‌دی: {topic.external_id or topic.slug}) به آزمون «{exam.title}» اضافه شد.",
                    )
                else:
                    messages.info(
                        request,
                        "سؤال جدیدی برای افزودن وجود نداشت؛ "
                        "یا همه سؤالات این مبحث قبلاً به آزمون متصل شده‌اند.",
                    )
                return redirect("admin:portal_question_changelist")

        return render(
            request,
            "admin/portal/question/assign.html",
            {
                **model_admin.admin_site.each_context(request),
                "title": "اختصاص گروهی سؤالات به آزمون (بر اساس ای‌دی مبحث)",
                "opts": model_admin.model._meta,
                "exams": exams,
                "topics": topics,
                "selected_exam_id": request.POST.get("exam_id", ""),
                "selected_topic_id": request.POST.get("topic_id", ""),
            },
        )

    return view


# ---------------------------------------------------------------------------
# منابع آزمون (Excel: نام مبحث | آزمون اجرا | آزمون نظارت)
# ---------------------------------------------------------------------------

RESOURCE_HEADERS = ["نام مبحث", "آزمون اجرا", "آزمون نظارت", "درصد سوالات"]

RESOURCE_ALIASES = {
    "نام مبحث": "topic_name",
    "نام_مبحث": "topic_name",
    "مبحث": "topic_name",
    "topic_name": "topic_name",
    "topic name": "topic_name",
    "آزمون اجرا": "execution",
    "execution": "execution",
    "آزمون_اجرا": "execution",
    "اجرا": "execution",
    "آزمون نظارت": "supervision",
    "supervision": "supervision",
    "آزمون_نظارت": "supervision",
    "نظارت": "supervision",
    "درصد سوالات": "percentage",
    "درصد سؤالات": "percentage",
    "درصد": "percentage",
    "question_percentage": "percentage",
    "question percentage": "percentage",
    "percentage": "percentage",
}

YES_VALUES = {"بله", "بلی", "yes", "y", "1", "true", "آره", "هست", "دارد"}


def _parse_yes(value):
    text = str(value or "").strip().lower()
    text = re.sub(r"[\u200c\u200f\u202a-\u202e]", "", text)
    return text in YES_VALUES


def _parse_percentage(value):
    if value in (None, ""):
        return None
    text = str(value).strip().replace("%", "").replace(",", ".")
    text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    try:
        result = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError("درصد سهم مبحث باید عددی باشد.")
    if result < 0 or result > 100:
        raise ValueError("درصد سهم مبحث باید بین صفر تا ۱۰۰ باشد.")
    return result


def sample_resource_file(request):
    """Download sample Excel for exam resources."""
    wb = Workbook()
    ws = wb.active
    ws.title = "منابع آزمون"
    ws.append(RESOURCE_HEADERS)
    ws.append(["مبحث 21", "بله", "خیر", 5])
    ws.append(["مبحث 3", "بله", "بله", 10])
    ws.append(["مبحث 4", "بله", "بله", 10])
    ws.append(["مبحث 5", "بله", "بله", 10])
    ws.append(["مبحث 7", "بله", "بله", 10])
    ws.append(["مبحث 9", "بله", "خیر", 5])
    ws.freeze_panes = "A2"
    for col, width in {"A": 24, "B": 14, "C": 14, "D": 16}.items():
        ws.column_dimensions[col].width = width
    output = io.BytesIO()
    wb.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="exam_resources_template.xlsx"'
    return response


def _map_resource_headers(raw_headers):
    normalized = [_normalize_header(h) for h in raw_headers]
    idx = {}
    for i, h in enumerate(normalized):
        key = RESOURCE_ALIASES.get(h) or RESOURCE_ALIASES.get(h.replace(" ", ""))
        if key:
            idx[key] = i
    if "topic_name" not in idx or ("execution" not in idx and "supervision" not in idx):
        raise ValueError(
            "ستون‌های فایل منابع آزمون باید شامل «نام مبحث» و حداقل یکی از "
            "«آزمون اجرا» / «آزمون نظارت» باشد."
        )
    return idx


def import_exam_resources(upload):
    """Parse resources Excel and upsert ExamTopicResource rows.
    Returns (created, updated, errors).
    """
    name = (getattr(upload, "name", "") or "").lower()
    if not name.endswith(".xlsx"):
        raise ValueError("فقط فایل Excel با پسوند xlsx پشتیبانی می‌شود.")

    upload.seek(0)
    try:
        wb = load_workbook(upload, read_only=True, data_only=True, keep_links=False)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        raw_headers = next(rows_iter, None)
        if not raw_headers:
            wb.close()
            raise ValueError("فایل منابع خالی است.")
        idx = _map_resource_headers(raw_headers)
        created = updated = 0
        errors = []
        for row_num, row in enumerate(rows_iter, start=2):
            if not row or not any(c not in (None, "") for c in row):
                continue
            try:
                topic_name = str(row[idx["topic_name"]] if idx["topic_name"] < len(row) else "").strip()
                if not topic_name:
                    continue
                for_exec = (
                    _parse_yes(row[idx["execution"]])
                    if "execution" in idx and idx["execution"] < len(row)
                    else False
                )
                for_sup = (
                    _parse_yes(row[idx["supervision"]])
                    if "supervision" in idx and idx["supervision"] < len(row)
                    else False
                )
                if not for_exec and not for_sup:
                    errors.append(
                        f"ردیف {row_num}: مبحث «{topic_name}» نه برای اجرا و نه نظارت مشخص شده."
                    )
                    continue
                defaults = {
                    "for_execution": for_exec,
                    "for_supervision": for_sup,
                    "is_active": True,
                }
                if "percentage" in idx:
                    raw_percentage = row[idx["percentage"]] if idx["percentage"] < len(row) else None
                    defaults["question_percentage"] = _parse_percentage(raw_percentage)
                _, was_created = ExamTopicResource.objects.update_or_create(
                    topic_name=topic_name,
                    defaults=defaults,
                )
                if was_created:
                    created += 1
                else:
                    updated += 1
            except Exception as exc:
                errors.append(f"ردیف {row_num}: {exc}")
        wb.close()
    finally:
        upload.seek(0)

    return created, updated, errors


def get_resource_import_view(model_admin):
    """Admin view: upload منابع آزمون Excel."""

    @require_http_methods(["GET", "POST"])
    def view(request):
        if not model_admin.has_add_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        if request.method == "POST":
            upload = request.FILES.get("file")
            if not upload:
                messages.error(request, "ابتدا فایل Excel منابع آزمون را انتخاب کنید.")
            elif upload.size > MAX_UPLOAD_SIZE:
                messages.error(request, "حجم فایل نباید بیشتر از ۱۰ مگابایت باشد.")
            else:
                try:
                    created, updated, errors = import_exam_resources(upload)
                    if errors:
                        for e in errors[:20]:
                            messages.warning(request, e)
                    messages.success(
                        request,
                        f"منابع آزمون ذخیره شد: {created} مبحث جدید، {updated} مبحث به‌روزرسانی شد.",
                    )
                    # Full reconciliation: resources may have changed — re-sync all
                    stats = sync_stage0_exams_from_resources()
                    parts = []
                    if stats.get("created_links"):
                        parts.append(f"{stats['created_links']} اتصال جدید")
                    if stats.get("removed_links"):
                        parts.append(f"{stats['removed_links']} اتصال حذف‌شده (دیگر در منابع نیست)")
                    if stats.get("created_exams"):
                        parts.append(f"{stats['created_exams']} آزمون سنجش اولیه جدید")
                    if stats.get("matched_questions"):
                        parts.append(f"{stats['matched_questions']} سؤال منطبق با منابع")
                    if parts:
                        messages.info(
                            request,
                            "همگام‌سازی سنجش اولیه انجام شد: " + "؛ ".join(parts) + ".",
                        )
                    else:
                        messages.warning(
                            request,
                            "همگام‌سازی انجام شد اما اتصال جدیدی ایجاد نشد. "
                            "نام مبحث منابع را با نام مبحث سؤالات مقایسه کنید و مطمئن شوید سؤالات وارد شده‌اند.",
                        )
                    return redirect("admin:portal_examtopicresource_changelist")
                except ValueError as exc:
                    messages.error(request, str(exc))
                except Exception:
                    messages.error(request, "خطا در پردازش فایل منابع آزمون.")

        return render(
            request,
            "admin/portal/resource_import.html",
            {
                **model_admin.admin_site.each_context(request),
                "title": "ورود فایل منابع آزمون",
                "opts": model_admin.model._meta,
            },
        )

    return view


def _get_track_by_code(code):
    return ExamTrack.objects.filter(code=code, is_active=True).first()


def _norm_topic_name(name):
    """Normalize topic names for matching resources <-> questions."""
    text = str(name or "").strip()
    text = re.sub(r"[\u200c\u200f\u202a-\u202e]", "", text)
    # Arabic Yeh / Kaf -> Persian
    text = text.replace("ي", "ی").replace("ك", "ک")
    # Arabic-Indic digits -> Persian digits, then to Latin for stable compare
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    text = text.translate(trans)
    text = re.sub(r"\s+", "", text)  # remove all spaces for robust match
    return text.strip().casefold()


def auto_assign_questions_by_resources(question_ids=None):
    """
    Backward-compatible wrapper around full stage-0 sync.
    Returns number of ExamQuestion links created.
    """
    stats = sync_stage0_exams_from_resources(question_ids=question_ids)
    return stats.get("created_links", 0)


def sync_stage0_exams_from_resources(question_ids=None):
    """
    Full bidirectional reconciliation of stage-0 (سنجش اولیه) exams
    based on ExamTopicResource and the question bank.

    Order-independent: works whether resources or questions changed last.
    - Adds questions to execution / supervision stage-0 when resource says so.
    - On full sync (question_ids is None): removes stage-0 links that no longer match.
    - Creates new stage-0 exams as needed.
    - Does not touch non-stage-0 exams.

    Returns dict with keys:
      created_links, removed_links, created_exams, matched_questions, unmatched_questions
    """
    stats = {
        "created_links": 0,
        "removed_links": 0,
        "created_exams": 0,
        "matched_questions": 0,
        "unmatched_questions": 0,
    }

    resources = {
        _norm_topic_name(r.topic_name): r
        for r in ExamTopicResource.objects.filter(is_active=True)
    }
    if not resources:
        return stats

    exec_track = _get_track_by_code("execution")
    sup_track = _get_track_by_code("supervision")
    if not exec_track and not sup_track:
        return stats

    qs = (
        Question.objects.filter(is_active=True, topic__is_active=True)
        .select_related("topic")
    )
    if question_ids is not None:
        qs = qs.filter(pk__in=question_ids)

    want_exec = []
    want_sup = []
    matched = 0
    for q in qs:
        name = _norm_topic_name(q.topic.title)
        res = resources.get(name)
        if not res:
            stats["unmatched_questions"] += 1
            continue
        matched += 1
        if res.for_execution and exec_track:
            want_exec.append(q.pk)
        if res.for_supervision and sup_track:
            want_sup.append(q.pk)
    stats["matched_questions"] = matched

    # Full sync only: drop stage-0 links that resources no longer justify
    if question_ids is None:
        if exec_track:
            stats["removed_links"] += _prune_stage0_links(exec_track, set(want_exec))
        if sup_track:
            stats["removed_links"] += _prune_stage0_links(sup_track, set(want_sup))

    if want_exec and exec_track:
        created, new_exams = _attach_to_stage0_exams(exec_track, want_exec)
        stats["created_links"] += created
        stats["created_exams"] += new_exams
    if want_sup and sup_track:
        created, new_exams = _attach_to_stage0_exams(sup_track, want_sup)
        stats["created_links"] += created
        stats["created_exams"] += new_exams

    return stats


def _prune_stage0_links(track, allowed_question_ids):
    """Remove stage-0 ExamQuestion rows not in allowed_question_ids."""
    stage = ExamStage.objects.filter(track=track, number=0).first()
    if not stage:
        return 0
    qs = ExamQuestion.objects.filter(exam__track=track, exam__stage=stage)
    if allowed_question_ids:
        qs = qs.exclude(question_id__in=allowed_question_ids)
    deleted, _ = qs.delete()
    return deleted


def _attach_to_stage0_exams(track, question_ids):
    """
    Attach questions to stage-0 exams of the track.
    Fill existing exams first, then create new ones.
    Returns (created_links_count, created_exams_count).
    """
    if not question_ids:
        return 0, 0

    stage = _ensure_stage_zero(track)
    # Already on any stage-0 exam of this track
    already = set(
        ExamQuestion.objects.filter(
            exam__track=track, exam__stage=stage, question_id__in=question_ids
        ).values_list("question_id", flat=True)
    )
    pending = [qid for qid in question_ids if qid not in already]
    if not pending:
        return 0, 0

    created_links = 0
    created_exams = 0

    existing_exams = list(
        Exam.objects.filter(track=track, stage=stage, is_published=True)
        .order_by("display_order", "pk")
    )
    for exam in existing_exams:
        if exam.duration_seconds != 90 or exam.duration_minutes != 2:
            exam.duration_seconds = 90
            exam.duration_minutes = 2
            exam.save(update_fields=["duration_seconds", "duration_minutes"])
    for exam in existing_exams:
        if not pending:
            break
        current_count = exam.exam_questions.count()
        room = max(0, (exam.question_limit or QUESTIONS_PER_AUTO_EXAM) - current_count)
        if room <= 0:
            continue
        chunk = pending[:room]
        pending = pending[room:]
        start_order = (
            exam.exam_questions.order_by("-order").values_list("order", flat=True).first() or 0
        ) + 1
        ExamQuestion.objects.bulk_create(
            [
                ExamQuestion(exam=exam, question_id=qid, order=start_order + i, points=1)
                for i, qid in enumerate(chunk)
            ]
        )
        created_links += len(chunk)

    if pending:
        n_exams, _ = _create_auto_exams(track, pending, QUESTIONS_PER_AUTO_EXAM)
        created_exams += n_exams
        created_links += len(pending)

    return created_links, created_exams
