"""User-supplied public guideline evidence; no downloads or AI approval."""
import re
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from .clinical_deadlines import checksum, official_url, validate_rule
from .clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from .exceptions import DomainError
from .models import Membership, Workspace
from .services import audit

DOCUMENT_FIELDS = {"identifier", "version", "title", "approval_year", "current", "icd_codes", "age_category", "source_url", "section", "source_text"}
RULE_FIELDS = {"identifier", "assignment_kind", "service_name", "diagnosis_codes", "conditions", "required_information", "exclusions", "reference_event", "minimum_interval", "maximum_interval", "unit", "evidence_quote"}


def authorize_knowledge(workspace, user, *, medical=False):
    if not user.is_authenticated or not user.is_active:
        raise DomainError("Требуется авторизация.", status_code=403)
    membership = Membership.objects.filter(workspace=workspace, user=user).first()
    if membership and membership.role == Membership.Role.FRONT_DESK:
        raise DomainError("Медицинские материалы недоступны этой роли.", status_code=403)
    reviewer = MedicalReviewer.objects.filter(workspace=workspace, user=user, verified=True).exclude(verification_reference="").exists()
    demo_admin = workspace.kind == Workspace.Kind.DEMO and user.is_staff and membership and membership.role == Membership.Role.ADMIN
    if membership is None or (not reviewer and not demo_admin):
        raise DomainError("База рекомендаций доступна ответственному администратору и медицинскому эксперту.", status_code=403)
    if medical and not reviewer:
        raise DomainError("Утверждение требует отдельной проверенной медицинской роли.", status_code=403)


def _text(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise DomainError(f"Проверьте поле «{label}».")
    return value.strip()


def _codes(value):
    if not isinstance(value, list) or not value or len(value) > 100 or any(not isinstance(code, str) or not re.fullmatch(r"[A-Z][0-9]{2}(?:\.[0-9A-Za-z]{1,4})?", code) for code in value):
        raise DomainError("Укажите список кодов МКБ-10 в явном виде.")
    return list(dict.fromkeys(value))


def split_sections(text, fallback):
    """Split supplied text by explicit headings only; never infer missing content."""
    lines = text.splitlines(keepends=True)
    result, heading, content = [], fallback, []
    for line in lines:
        stripped = line.strip()
        if re.match(r"^(?:#{1,4}\s+|\d+(?:\.\d+)*[.)]?\s+\S)", stripped):
            if content and "".join(content).strip():
                result.append((heading, "".join(content).strip()))
            heading, content = stripped.lstrip("# ")[:500], [line]
        else:
            content.append(line)
    if content and "".join(content).strip():
        result.append((heading, "".join(content).strip()))
    if len(result) > 100 or len({name for name, _ in result}) != len(result):
        raise DomainError("Разделов слишком много или заголовки повторяются. Импортируйте разделы отдельно.")
    return result


@transaction.atomic
def import_documents(workspace, user, payload, *, extract_sections=False):
    authorize_knowledge(workspace, user)
    if not isinstance(payload, dict) or set(payload) != DOCUMENT_FIELDS:
        raise DomainError("Требуется полный набор метаданных официального документа.")
    data = dict(payload)
    limits = {"identifier":100, "version":100, "title":500, "age_category":40, "source_url":1000, "section":500, "source_text":1_000_000}
    for field, maximum in limits.items():
        data[field] = _text(data[field], field, maximum)
    if not official_url(data["source_url"]):
        raise DomainError("Требуется HTTPS-ссылка на официальный рубрикатор Минздрава.")
    if type(data["current"]) is not bool or type(data["approval_year"]) is not int or not 1900 <= data["approval_year"] <= 2100:
        raise DomainError("Проверьте год и статус версии.")
    # The supplied status describes a claim in the import file, not a medical
    # confirmation that this exact version may be used for deadline rules.
    data["current"] = False
    data["icd_codes"] = _codes(data["icd_codes"])
    sections = split_sections(data["source_text"], data["section"]) if extract_sections else [(data["section"], data["source_text"])]
    rows = []
    try:
        for section, text in sections:
            row = GuidelineDocument(workspace=workspace, **{**data, "section": section, "source_text": text}, checksum=checksum(text), expert_verified=False)
            row.full_clean()
            row.save()
            rows.append(row)
    except (ValidationError, IntegrityError):
        raise DomainError("Документ не импортирован: проверьте данные и уникальность версии/раздела.") from None
    audit(workspace, None, "guideline_imported", f"Импортировано разделов: {len(rows)}; требуется экспертная проверка", user.username)
    return rows


def search_documents(workspace, query=""):
    rows = GuidelineDocument.objects.filter(workspace=workspace).order_by("identifier", "-approval_year", "version", "section")
    query = query.strip()[:160]
    if query:
        matching = [r.pk for r in rows if any(query.casefold() in str(c).casefold() for c in r.icd_codes)]
        rows = rows.filter(Q(pk__in=matching) | Q(title__icontains=query) | Q(source_text__icontains=query))
    return rows[:100]


@transaction.atomic
def create_rule_draft(workspace, user, document_id, payload):
    authorize_knowledge(workspace, user)
    doc = GuidelineDocument.objects.select_for_update().filter(workspace=workspace, pk=document_id).first()
    if doc is None:
        raise DomainError("Документ не найден.", status_code=404)
    if checksum(doc.source_text) != doc.checksum:
        raise DomainError("Контрольная сумма источника изменилась.")
    if not isinstance(payload, dict) or set(payload) != RULE_FIELDS:
        raise DomainError("Проверьте структуру черновика правила.")
    data = dict(payload)
    for key, maximum in {"identifier":100,"assignment_kind":30,"service_name":240,"reference_event":100,"evidence_quote":10000}.items():
        data[key] = _text(data[key], key, maximum)
    if data["assignment_kind"] not in {"examination", "laboratory", "consultation", "follow_up", "procedure"} or data["unit"] not in {"days", "weeks", "months"}:
        raise DomainError("Неизвестный вид назначения или единица интервала.")
    if any(type(data[k]) is not int for k in ("minimum_interval", "maximum_interval")) or not 0 <= data["minimum_interval"] <= data["maximum_interval"] <= 36500:
        raise DomainError("Проверьте диапазон интервала.")
    data["diagnosis_codes"] = _codes(data["diagnosis_codes"])
    if not isinstance(data["conditions"], dict) or not isinstance(data["exclusions"], dict) or not isinstance(data["required_information"], list) or any(not isinstance(k, str) or not k for k in data["required_information"]):
        raise DomainError("Проверьте условия применимости.")
    if data["evidence_quote"] not in doc.source_text:
        raise DomainError("Цитата отсутствует в сохранённом разделе.")
    row = ClinicalDeadlineRule(workspace=workspace, guideline=doc, **data, expert_verified=False)
    try:
        row.full_clean(exclude=["conditions", "exclusions", "required_information"])
        row.save()
    except (ValidationError, IntegrityError):
        raise DomainError("Правило не сохранено: проверьте данные и уникальный ID.") from None
    audit(workspace, None, "clinical_rule_draft", "Создан непроверенный черновик клинического правила", user.username)
    return row


@transaction.atomic
def approve_document(workspace, user, document_id):
    authorize_knowledge(workspace, user, medical=True)
    row = GuidelineDocument.objects.select_for_update().filter(workspace=workspace, pk=document_id).first()
    if row is None:
        raise DomainError("Документ не найден.", status_code=404)
    if not official_url(row.source_url) or checksum(row.source_text) != row.checksum:
        raise DomainError("Источник не прошёл проверку целостности.")
    row.expert_verified, row.verified_by = True, user
    row.save(update_fields=["expert_verified", "verified_by"])
    audit(workspace, None, "guideline_verified", "Источник клинической рекомендации проверен медицинским экспертом", user.username)
    return row


@transaction.atomic
def attach_full_section(workspace, user, excerpt_id, section, source_text):
    """Append a full section under the same official version; preserve the excerpt."""
    authorize_knowledge(workspace, user)
    excerpt = GuidelineDocument.objects.select_for_update().filter(workspace=workspace, pk=excerpt_id).first()
    if excerpt is None:
        raise DomainError("Исходная выдержка не найдена.", status_code=404)
    if excerpt.full_section or checksum(excerpt.source_text) != excerpt.checksum or not official_url(excerpt.source_url):
        raise DomainError("Исходная выдержка не прошла проверку целостности.")
    section = _text(section, "раздел", 500)
    source_text = _text(source_text, "полный текст раздела", 1_000_000)
    if section == excerpt.section or source_text == excerpt.source_text:
        raise DomainError("Полный раздел должен быть отдельной записью с новым текстом и названием.")
    row = GuidelineDocument(workspace=workspace, identifier=excerpt.identifier, version=excerpt.version,
        title=excerpt.title, approval_year=excerpt.approval_year, current=False,
        icd_codes=excerpt.icd_codes, age_category=excerpt.age_category, source_url=excerpt.source_url,
        section=section, source_text=source_text, checksum=checksum(source_text), full_section=True,
        expert_verified=False)
    try:
        row.full_clean()
        row.save()
    except (ValidationError, IntegrityError):
        raise DomainError("Раздел не добавлен: проверьте название и уникальность версии/раздела.") from None
    audit(workspace, None, "guideline_full_section_attached",
          f"Полный раздел #{row.pk} добавлен к выдержке #{excerpt.pk}; исходная версия {excerpt.identifier}_{excerpt.version} сохранена", user.username)
    return row


@transaction.atomic
def activate_full_section(workspace, user, document_id, status_reference):
    """Current status is a separate, auditable medical assertion, never an import flag."""
    authorize_knowledge(workspace, user, medical=True)
    row = GuidelineDocument.objects.filter(workspace=workspace, pk=document_id).first()
    if row is None:
        raise DomainError("Раздел не найден.", status_code=404)
    # Lock the entire version family in a stable order before inspecting status.
    family = list(GuidelineDocument.objects.select_for_update().filter(
        workspace=workspace, identifier=row.identifier).order_by("pk"))
    row = next((item for item in family if item.pk == document_id), None)
    if row is None:
        raise DomainError("Раздел не найден.", status_code=404)
    if not row.full_section or not row.expert_verified or not row.verified_by_id:
        raise DomainError("Сначала добавьте полный раздел и получите отдельное медицинское утверждение.")
    if not MedicalReviewer.objects.filter(workspace=workspace, user_id=row.verified_by_id,
            verified=True).exclude(verification_reference="").exists():
        raise DomainError("Полномочия ранее проверившего специалиста больше не подтверждены.")
    if checksum(row.source_text) != row.checksum or not official_url(row.source_url):
        raise DomainError("Источник не прошёл проверку целостности.")
    status_reference = _text(status_reference, "ссылка на проверку актуальности", 1000)
    if not official_url(status_reference) or urlparse(status_reference).path.rstrip("/").split("/")[-1] != f"{row.identifier}_{row.version}":
        raise DomainError("Укажите официальную карточку этой редакции в рубрикаторе.")
    if any(other.current and other.version != row.version for other in family):
        raise DomainError("Сначала деактивируйте прежнюю действующую редакцию.", status_code=409)
    if row.current:
        return row
    row.current = True
    row.save(update_fields=["current"])
    audit(workspace, None, "guideline_activated",
          f"Раздел #{row.pk} редакции {row.identifier}_{row.version} признан актуальным после проверки {status_reference}; SHA-256 {row.checksum}",
          user.username)
    return row


@transaction.atomic
def approve_rule(workspace, user, rule_id):
    authorize_knowledge(workspace, user, medical=True)
    row = ClinicalDeadlineRule.objects.select_for_update(of=("self",)).filter(workspace=workspace, pk=rule_id).select_related("guideline").first()
    if row is None:
        raise DomainError("Правило не найдено.", status_code=404)
    row.expert_verified, row.verified_by = True, user
    validate_rule(row)
    row.save(update_fields=["expert_verified", "verified_by"])
    audit(workspace, None, "clinical_rule_verified", "Клиническое правило утверждено медицинским экспертом", user.username)
    return row


@transaction.atomic
def deactivate_document(workspace, user, document_id):
    authorize_knowledge(workspace, user, medical=True)
    row = GuidelineDocument.objects.select_for_update().filter(workspace=workspace, pk=document_id).first()
    if row is None:
        raise DomainError("Документ не найден.", status_code=404)
    GuidelineDocument.objects.filter(workspace=workspace, identifier=row.identifier, version=row.version).update(current=False)
    row.current = False
    audit(workspace, None, "guideline_deactivated", "Версия клинической рекомендации исключена из подбора правил", user.username)
    return row


def term_payload(row):
    return {"id":row.pk,"kind":row.kind,"term":row.term,"canonical_term":row.canonical_term,
        "icd_code":row.icd_code,"source_reference":row.source_reference,"expert_verified":row.expert_verified,
        "verified_by":row.verified_by.username if row.verified_by_id else None}


@transaction.atomic
def create_term_draft(workspace, user, payload):
    from .terminology_models import MedicalTermMapping
    authorize_knowledge(workspace,user)
    fields = {"kind","term","canonical_term","icd_code","source_reference"}
    if not isinstance(payload,dict) or set(payload) != fields or payload["kind"] not in {"diagnosis","service"}:
        raise DomainError("Проверьте структуру сопоставления термина.")
    data = dict(payload)
    if not isinstance(data["icd_code"], str):
        raise DomainError("Код МКБ-10 должен быть строкой.")
    for field in ("term","canonical_term","source_reference"):
        data[field] = _text(data[field],field,240)
    if data["kind"] == "diagnosis" and not re.fullmatch(r"[A-Z]\d{2}(?:\.\d{1,2})?",str(data["icd_code"])):
        raise DomainError("Для диагноза требуется явно подтверждённый код МКБ-10.")
    if data["kind"] == "service" and data["icd_code"]:
        raise DomainError("Синоним услуги не должен назначать код диагноза.")
    row = MedicalTermMapping(workspace=workspace,**data)
    try:
        row.save()
    except IntegrityError:
        raise DomainError("Такой термин уже существует. Сопоставления не перезаписываются автоматически.",status_code=409) from None
    audit(workspace,None,"medical_term_draft","Создан черновик сопоставления медицинского термина",user.username)
    return row


@transaction.atomic
def approve_term(workspace, user, term_id):
    from .terminology_models import MedicalTermMapping
    authorize_knowledge(workspace,user,medical=True)
    row = MedicalTermMapping.objects.select_for_update().filter(workspace=workspace,pk=term_id).first()
    if row is None:
        raise DomainError("Сопоставление не найдено.",status_code=404)
    if not row.source_reference.strip():
        raise DomainError("Укажите проверяемое основание сопоставления.")
    row.expert_verified,row.verified_by = True,user
    row.save(update_fields=["expert_verified","verified_by"])
    audit(workspace,None,"medical_term_verified","Сопоставление термина проверено медицинским экспертом",user.username)
    return row
