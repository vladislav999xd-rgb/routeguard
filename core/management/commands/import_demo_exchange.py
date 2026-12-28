"""Local CSV/XLSX adapter. No network, medical fields or automatic deployment."""
import csv
import json
from datetime import datetime
from itertools import islice
from pathlib import Path
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from core.appointment_sync import require_demo_import
from core.demo_exchange import COLUMNS, MAX_ROWS, import_demo_rows
from core.exceptions import DomainError
from core.models import Workspace


def _xlsx(path):
    from openpyxl import load_workbook
    from openpyxl.xml import DEFUSEDXML

    with ZipFile(path) as archive:
        files = archive.infolist()
        if (not DEFUSEDXML or len(files) > 100 or sum(f.file_size for f in files) > 8_000_000
                or any(f.filename.lower().endswith(".bin") for f in files)):
            raise CommandError("Недопустимый размер или состав XLSX.")
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.sheetnames) != 1 or book.active.sheet_state != "visible":
            raise CommandError("В XLSX должен быть один лист.")
        sheet = book.active
        sheet.reset_dimensions()
        for number, cells in enumerate(sheet.iter_rows(), 1):
            values = []
            for cell in cells:
                if cell.data_type in {"f", "e"}:
                    raise CommandError(f"Строка {number}. Формулы и ошибки Excel запрещены.")
                value = cell.value
                if isinstance(value, datetime) and value.time() == datetime.min.time():
                    value = value.date()
                values.append("" if value is None else str(value).strip())
            yield values
    finally:
        book.close()


def _mapping(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise CommandError("Повтор параметра в таблице соответствий.")
    return result


def read_rows(path, kind, mapping=None):
    if path.stat().st_size > 2_000_000:
        raise CommandError("Размер файла превышает 2 МБ.")
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            delimiter = ";" if ";" in stream.readline() else ","
            stream.seek(0)
            rows = list(islice(csv.reader(stream, delimiter=delimiter, strict=True), MAX_ROWS + 2))
    elif path.suffix.lower() == ".xlsx":
        rows = list(islice(_xlsx(path), MAX_ROWS + 2))
    elif kind == "courses" and path.suffix.lower() == ".html":
        from core.course_documents import read_course_document
        rows = read_course_document(path)
    else:
        raise CommandError("Допустимы CSV и XLSX.")
    if not rows or tuple(rows[0]) != COLUMNS[kind]:
        raise CommandError("Заголовок не соответствует шаблону обмена.")
    aliases = {}
    if mapping:
        if mapping.stat().st_size > 500_000:
            raise CommandError("Слишком большая таблица соответствий.")
        aliases = json.loads(mapping.read_text(encoding="utf-8-sig"), object_pairs_hook=_mapping)
        allowed = {"patient_code", "study_uid", "assignment_uid", "service_name",
                   "appointment_uid", "event_uid", "state", "booking_actor"}
        if (not isinstance(aliases, dict) or set(aliases) - allowed
                or any(not isinstance(group, dict) or not all(isinstance(v, str) and v for v in group.values())
                       for group in aliases.values())):
            raise CommandError("Некорректная таблица соответствий.")
    result = []
    for values in rows[1:]:
        if len(values) != len(rows[0]):
            result.append({})
            continue
        row = {}
        for field, value in zip(rows[0], values):
            value = value.strip()
            row[field] = aliases.get(field, {}).get(value, value)
        result.append(row)
    return result


class Command(BaseCommand):
    help = "Проверка синтетического обмена. Запись только с --apply."

    def add_arguments(self, parser):
        parser.add_argument("kind", choices=COLUMNS)
        parser.add_argument("file", type=Path)
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--mapping", type=Path)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            workspace = Workspace.objects.get(pk=options["workspace"])
            user = get_user_model().objects.get(username=options["user"], is_active=True)
        except (ValidationError, Workspace.DoesNotExist, get_user_model().DoesNotExist):
            raise CommandError("Проверьте демопространство и пользователя.") from None
        try:
            require_demo_import(workspace, user)
        except DomainError as exc:
            raise CommandError(exc.message) from None
        try:
            rows = read_rows(options["file"], options["kind"], options["mapping"])
        except CommandError:
            raise
        except Exception:
            raise CommandError("Не удалось прочитать файл обмена или сопоставления.") from None
        try:
            report = import_demo_rows(workspace, user, options["kind"], rows, apply=options["apply"])
        except DomainError as exc:
            raise CommandError(exc.message) from None
        except IntegrityError:
            raise CommandError("Конфликт данных. Пакет отменён, повторите проверку.") from None
        errors = report.pop("errors")
        for error in errors:
            self.stderr.write(json.dumps(error, ensure_ascii=False))
        report["error_count"] = len(errors)
        self.stdout.write(json.dumps(report))
        if errors:
            raise CommandError("Есть ошибки. Пакет не записан.")
