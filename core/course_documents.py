"""Read a synthetic HTML plan and procedure log. No scripting or network access."""
from datetime import date

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError

from django.core.management.base import CommandError

from .courses import FIELDS


def _table(table, headings):
    if table.tag != "table" or not len(table):
        raise CommandError("Отсутствует таблица учебного документа.")
    rows = []
    for index, row in enumerate(table):
        tag = "th" if index == 0 else "td"
        if row.tag != "tr" or len(row) != len(headings) or any(c.tag != tag or len(c) for c in row):
            raise CommandError("Проверьте структуру учебной таблицы.")
        rows.append(tuple((c.text or "").strip() for c in row))
    if rows[0] != headings:
        raise CommandError("Заголовок учебной таблицы не совпадает с форматом обмена.")
    return rows[1:]


def read_course_document(path):
    try:
        root = fromstring(path.read_bytes(), forbid_dtd=True)
        if (root.tag != "html" or root.get("data-source") != "synthetic-course-v1"
                or len(root) != 1 or root[0].tag != "body" or len(root[0]) != 2):
            raise CommandError("Нужен учебный план с процедурным листом.")
        base = date.fromisoformat(root.attrib["data-as-of"])
        plans = _table(root[0][0], ("Курс", "Гость", "Назначение", "Назначено", "Сроки", "Контроль"))
        log = _table(root[0][1], ("Курс", "Гость", "Назначение", "№", "Дата", "Статус"))
        sessions = {}
        for uid, guest, service, number, day, status in log:
            group = sessions.setdefault((uid, guest, service), {})
            if status != "Выполнено" or not number.isdecimal() or int(number) in group:
                raise CommandError("Неоднозначная отметка сеанса. Требуется сверка.")
            group[int(number)] = day

        def offsets(values):
            return "|".join("?" if v == "?" else str((date.fromisoformat(v) - base).days) for v in values)

        rows, seen = [FIELDS], set()
        for uid, guest, service, count, due, check in plans:
            if uid in seen or count != str(len(due.split("|"))):
                raise CommandError("Повтор курса или несоответствие числа сеансов.")
            seen.add(uid)
            group = sessions.pop((uid, guest, service), {})
            if sorted(group) != list(range(1, len(group)+1)):
                raise CommandError("Пропуск в журнале выполнения. Нужна ручная сверка.")
            rows.append((uid, guest, service, offsets(due.split("|")), offsets(check.split("|")),
                         offsets([group[i] for i in sorted(group)])))
        if sessions:
            raise CommandError("Есть отметки без однозначной связи с планом.")
        return rows
    except (ParseError, DefusedXmlException, ValueError, KeyError, LookupError) as exc:
        raise CommandError("Неверный формат учебного HTML или даты.") from exc
