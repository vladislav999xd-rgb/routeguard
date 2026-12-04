"""Versioned immutable authored examples. These are not medical documents or advice."""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class SyntheticConclusion:
    id: str
    title: str
    source: str
    reference_date: date = date(2026, 12, 4)
    version: str = "1"


PREFIX = "СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ ПРИМЕР. Не является медицинским документом. "
BASE = "Диагноз, указанный врачом: артериальная гипертензия, код I10. Возрастная категория: взрослый. Экстренных состояний нет. Событие первичного приёма: 04.12.2026. "
CATALOG = (
    SyntheticConclusion("with_dates", "Диагноз и назначения со сроками", PREFIX + BASE + "Консультация по результатам через 3 дня. Контрольное исследование 15.12.2026."),
    SyntheticConclusion("without_dates", "Назначение без срока", PREFIX + BASE + "Повторный приём. Срок врачом не указан."),
    SyntheticConclusion("insufficient", "Недостаточный клинический контекст", PREFIX + "Диагноз, указанный врачом: артериальная гипертензия. Повторный приём. Возрастная категория, дата исходного события и признак экстренности не указаны."),
    SyntheticConclusion("comorbidities", "Несколько сопутствующих заболеваний", PREFIX + BASE + "Сопутствующие диагнозы по заключению врача: сахарный диабет 2 типа, код E11.9; гипотиреоз, код E03.9. Повторный приём. Требуется уточнить применимые условия и срок."),
    SyntheticConclusion("contradictory", "Противоречивые назначения", PREFIX + BASE + "Повторный приём через 3 дня. Далее в том же заключении: повторный приём отменён. Актуальность назначения требует уточнения врачом."),
    SyntheticConclusion("excluded", "Исключение из плановой маршрутизации", PREFIX + "Диагноз, указанный врачом: артериальная гипертензия, код I10. Врач отметил экстренную ситуацию. Плановое наблюдение не подтверждено; требуется медицинский специалист."),
)


def catalog_case(case_id):
    return next((case for case in CATALOG if case.id == case_id), None)


def public_catalog():
    return [{"id": c.id, "title": c.title, "source": c.source, "reference_date": c.reference_date.isoformat(), "version": c.version} for c in CATALOG]
