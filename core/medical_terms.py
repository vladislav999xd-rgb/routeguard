"""Conservative evidence normalization; no probabilistic diagnosis coding."""
import re
import unicodedata
from datetime import date


MONTHS = {name: index for index, name in enumerate(("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"), 1)}
# Linguistic service abbreviations only. These never assign an ICD code or deadline.
SERVICE_ABBREVIATIONS = {"оак": "общий анализ крови", "оам": "общий анализ мочи",
    "экг": "электрокардиография", "узи": "ультразвуковое исследование",
    "ттг": "тиреотропный гормон", "кт": "компьютерная томография",
    "мрт": "магнитно резонансная томография"}


def normalize_term(value):
    return " ".join(re.sub(r"[^\w\s]", " ", unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")).split())


def parse_documented_date(value):
    """Only complete dates with four digit years; never guess century/year."""
    if not isinstance(value, str):
        raise ValueError("Date must be text")
    text = value.strip().casefold()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    match = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})(?:\s*г\.?)?", text)
    if match:
        return date(int(match[3]), int(match[2]), int(match[1]))
    match = re.fullmatch(r"(\d{1,2})\s+([а-я]+)\s+(\d{4})(?:\s*г(?:ода)?\.?)?", text)
    if match and match[2] in MONTHS:
        return date(int(match[3]), MONTHS[match[2]], int(match[1]))
    raise ValueError("A complete documented date is required")


def dates_in_text(text):
    pattern = r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}\s+(?:" + "|".join(MONTHS) + r")\s+\d{4})(?!\d)"
    result = set()
    for match in re.finditer(pattern, text, re.I):
        try:
            result.add(parse_documented_date(match[0]))
        except ValueError:
            continue
    return result


def verified_mappings(workspace, kind):
    from .terminology_models import MedicalTermMapping
    from .clinical_models import MedicalReviewer
    ids = MedicalReviewer.objects.filter(workspace=workspace, verified=True, user__is_active=True).exclude(verification_reference="").values_list("user_id", flat=True)
    return MedicalTermMapping.objects.filter(workspace=workspace, kind=kind, expert_verified=True, verified_by_id__in=ids).exclude(source_reference="")


def verified_codes(workspace, diagnoses):
    """Exact expert mapping only; unknown/ambiguous/invalid terms require clarification."""
    codes, missing = set(), []
    for diagnosis in diagnoses:
        rows = list(verified_mappings(workspace, "diagnosis").filter(normalized_term=normalize_term(diagnosis)))
        available = {r.icd_code.upper() for r in rows if re.fullmatch(r"[A-Z]\d{2}(?:\.\d{1,2})?", r.icd_code.upper())}
        if len(available) != 1:
            missing.append("diagnosis_mapping:" + diagnosis)
        else:
            codes.update(available)
    return sorted(codes), missing


def canonical_service(workspace, name):
    normalized = normalize_term(name)
    row = verified_mappings(workspace, "service").filter(normalized_term=normalized).first()
    if row:
        return normalize_term(row.canonical_term)
    return SERVICE_ABBREVIATIONS.get(normalized, normalized)


def equivalent_service(workspace, left, right):
    return canonical_service(workspace, left) == canonical_service(workspace, right)
