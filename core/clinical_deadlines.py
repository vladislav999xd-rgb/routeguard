"""Evidence-backed interval calculation; always subject to medical approval."""
import calendar
import hashlib
import re
from datetime import date, timedelta
from urllib.parse import urlparse

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from .clinical_models import ClinicalDeadlineProposal, ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from .exceptions import DomainError
from .medical_terms import dates_in_text, parse_documented_date, verified_codes, equivalent_service


def checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def official_url(value):
    parsed = urlparse(value)
    return parsed.scheme == "https" and parsed.hostname == "cr.minzdrav.gov.ru" and not parsed.username and not parsed.password


def calendar_date(start, amount, unit):
    if type(amount) is not int or amount < 0 or amount > 36500:
        raise DomainError("Некорректный интервал правила.")
    if unit == "days":
        return start + timedelta(days=amount)
    if unit == "weeks":
        return start + timedelta(weeks=amount)
    if unit == "months":
        n = start.year * 12 + start.month - 1 + amount
        year, month = divmod(n, 12)
        month += 1
        return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
    raise DomainError("Неизвестная единица интервала.")


def validate_context(context, source):
    """Every fact is {value,quote}; absence never becomes a negative fact."""
    if not isinstance(context, dict) or len(context) > 40:
        raise DomainError("Неверный клинический контекст.")
    values = {}
    for key, fact in context.items():
        if not isinstance(key, str) or not isinstance(fact, dict) or set(fact) != {"value", "quote"}:
            raise DomainError("Для каждого клинического факта нужна исходная цитата.")
        if not isinstance(fact["quote"], str) or not fact["quote"].strip() or fact["quote"] not in source:
            raise DomainError("Клинический факт не подтверждён источником.")
        if not isinstance(fact["value"], (str, bool, list)):
            raise DomainError("Неверный тип клинического факта.")
        value, quote = fact["value"], fact["quote"]
        is_event = key.startswith("event:")
        if is_event:
            try:
                normalized = parse_documented_date(value)
                if normalized not in dates_in_text(quote):
                    raise ValueError
                value = normalized.isoformat()
            except (TypeError, ValueError):
                raise DomainError("Дата события не подтверждена источником.") from None
        if isinstance(value, str) and not is_event and (not value or value.casefold() not in quote.casefold()):
            raise DomainError("Клиническое значение отсутствует в цитате.")
        if isinstance(value, list) and (not value or any(not isinstance(v, str) or not v or v.casefold() not in quote.casefold() for v in value)):
            raise DomainError("Клинические значения отсутствуют в цитате.")
        if key == "emergency":
            from .ai_extraction import emergency_evidence
            if type(value) is not bool or emergency_evidence(quote) is not value:
                raise DomainError("Экстренность требует однозначного подтверждения в источнике.")
        values[key] = value
    return values


def search_guidelines(workspace, query, diagnosis_codes=None, *, limit=20):
    """Lexical RAG retrieval. Only expert-verified current local sources are retrievable."""
    qs = GuidelineDocument.objects.filter(workspace=workspace, full_section=True, current=True, expert_verified=True)
    terms = [t for t in query.split() if len(t) > 2][:12]
    if not terms and not diagnosis_codes:
        return qs.none()
    condition = Q()
    for term in terms:
        condition |= Q(source_text__icontains=term) | Q(title__icontains=term) | Q(rules__service_name__icontains=term)
    for code in diagnosis_codes or []:
        condition |= Q(icd_codes__icontains=code) | Q(rules__diagnosis_codes__icontains=code)
    if connection.vendor == "postgresql":
        from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
        vector = SearchVector("title", "source_text", config="russian")
        matches = qs.annotate(rank=SearchRank(vector, SearchQuery(query, config="russian"))).filter(condition | Q(rank__gt=0)).distinct().order_by("-rank")
    else:
        matches = qs.filter(condition).distinct()
    # Display searches may be capped. A safety decision must inspect every matching
    # document, otherwise the twenty-first rule could silently contradict the first.
    return matches[:limit] if limit is not None else matches


def validate_rule(rule):
    doc = rule.guideline
    if rule.workspace_id != doc.workspace_id or not doc.full_section or not doc.current or not doc.expert_verified or not rule.expert_verified:
        raise DomainError("Правило или версия документа не подтверждены экспертом.")
    if not doc.verified_by_id or not rule.verified_by_id:
        raise DomainError("Не указан проверивший медицинский специалист.")
    reviewers = {doc.verified_by_id, rule.verified_by_id}
    if MedicalReviewer.objects.filter(workspace_id=rule.workspace_id, user_id__in=reviewers, verified=True).exclude(verification_reference="").count() != len(reviewers):
        raise DomainError("Квалификация проверившего специалиста не подтверждена.")
    if not official_url(doc.source_url) or checksum(doc.source_text) != doc.checksum:
        raise DomainError("Источник или контрольная сумма документа не подтверждены.")
    if not rule.evidence_quote.strip() or rule.evidence_quote not in doc.source_text:
        raise DomainError("Цитата правила отсутствует в документе.")
    if rule.minimum_interval > rule.maximum_interval or rule.unit not in {"days", "weeks", "months"}:
        raise DomainError("Неверный диапазон правила.")
    unit_pattern = {"days": r"(?:дн\w*|день|дня)", "weeks": r"недел\w*", "months": r"месяц\w*"}[rule.unit]
    low, high = rule.minimum_interval, rule.maximum_interval
    pattern = (rf"(?<!\d){low}\s*{unit_pattern}" if low == high else
        rf"(?<!\d){low}\s*(?:[-–—]|до)\s*{high}\s*{unit_pattern}")
    if not re.search(pattern, rule.evidence_quote, re.I):
        raise DomainError("Числовой интервал не подтверждён цитатой правила; требуется экспертное уточнение формата.")


def determine_deadline(workspace, source, reference_date, assignment, context):
    if not isinstance(assignment, dict) or not assignment.get("id") or not isinstance(assignment.get("quote"), str) or assignment["quote"] not in source:
        raise DomainError("Назначение не подтверждено цитатой.")
    result = {"assignment_id": assignment["id"], "deadline_source": "unknown", "reference_event": None,
        "reference_date": None, "earliest_date": None, "latest_date": None, "guideline_id": None,
        "guideline_version": None, "guideline_section": None, "evidence_quote": None,
        "source_url": None, "applicability_status": "requires_clarification", "missing_information": [],
        "review_required": True, "approval_status": "unapproved"}
    facts = validate_context(context, source)
    if facts.get("emergency") is True:
        result["applicability_status"] = "medical_review_required"
        result["missing_information"] = ["Экстренная ситуация исключена из плановой маршрутизации: требуется медицинский специалист."]
        return result, None
    # Existing extraction validator verifies physician dates using their source span.
    if assignment.get("due_date"):
        from .ai_extraction import _supported_date, relative_deadline_details
        try:
            deadline = date.fromisoformat(assignment["due_date"])
        except (ValueError, TypeError):
            raise DomainError("Неверный срок врача.") from None
        evidence = assignment.get("date_quote")
        if not isinstance(evidence, str) or evidence not in assignment["quote"]:
            raise DomainError("Срок врача не подтверждён исходным текстом.")
        details = relative_deadline_details(source, assignment["quote"], evidence, reference_date)
        if re.search(r"\bчерез\s+\d", evidence, re.I):
            valid = bool(details and details["date"] == deadline)
        else:
            valid = _supported_date(deadline, evidence, reference_date)
        if not valid:
            raise DomainError("Срок врача не подтверждён исходным текстом.")
        routine_confirmed = facts.get("emergency") is False
        return {**result, "deadline_source": "physician", "reference_event": details["reference_event"] if details else "conclusion",
            "reference_date": (details["reference_date"] if details else reference_date).isoformat(),
            "earliest_date": deadline.isoformat(), "latest_date": deadline.isoformat(), "evidence_quote": evidence,
            "applicability_status": "physician_specified" if routine_confirmed else "requires_clarification",
            "missing_information": [] if routine_confirmed else ["emergency: подтвердите плановый характер помощи у медицинского специалиста"],
            "approval_status": "physician_specified"}, None
    if facts.get("emergency") is not False:
        result["missing_information"] = ["emergency: подтвердите плановый характер помощи у медицинского специалиста"]
        return result, None
    codes = facts.get("icd_codes")
    documented_diagnoses = []
    if isinstance(facts.get("primary_diagnosis"), str):
        documented_diagnoses.append(facts["primary_diagnosis"])
    if isinstance(facts.get("comorbid_diagnoses"), list):
        documented_diagnoses.extend(facts["comorbid_diagnoses"])
    if isinstance(codes, list) and codes:
        conflicts = []
        for diagnosis in documented_diagnoses:
            mapped, _ = verified_codes(workspace, [diagnosis])
            if mapped and not set(mapped).issubset({code.upper() for code in codes}):
                conflicts.append("diagnosis_icd_conflict:" + diagnosis)
        if conflicts:
            result["missing_information"] = conflicts
            return result, None
    if not isinstance(codes, list) or not codes:
        codes, issues = verified_codes(workspace, documented_diagnoses)
        if not codes or issues:
            result["missing_information"] = issues or ["icd_codes_or_verified_diagnosis_mapping"]
            return result, None
    candidates, missing = [], set()
    evidence_ids = list(search_guidelines(workspace, str(assignment.get("title", "")), codes, limit=None).values_list("id", flat=True))
    rules = ClinicalDeadlineRule.objects.filter(workspace=workspace, guideline_id__in=evidence_ids, expert_verified=True, guideline__full_section=True, guideline__current=True, guideline__expert_verified=True).select_related("guideline")
    for rule in rules:
        if rule.assignment_kind != assignment.get("kind") or not equivalent_service(workspace, rule.service_name, str(assignment.get("title", ""))):
            continue
        if not set(codes).intersection(rule.diagnosis_codes):
            continue
        try:
            validate_rule(rule)
        except DomainError:
            continue
        # A known mismatch eliminates a rule. Missing facts on a rule that could
        # still apply are a medical clarification, even when another rule matches.
        if "age_category" in facts and facts["age_category"] != rule.guideline.age_category:
            continue
        if any(key in facts and facts[key] != value for key, value in rule.conditions.items()):
            continue
        if any(key in facts and facts[key] == value for key, value in rule.exclusions.items()):
            continue
        required = set(rule.required_information) | set(rule.conditions) | set(rule.exclusions) | {"age_category", rule.reference_event}
        absent = required - facts.keys()
        missing.update(absent)
        if absent:
            continue
        try:
            start = parse_documented_date(facts[rule.reference_event])
            earliest = calendar_date(start, rule.minimum_interval, rule.unit)
            latest = calendar_date(start, rule.maximum_interval, rule.unit)
        except (TypeError, ValueError, OverflowError, DomainError):
            missing.add(rule.reference_event)
            continue
        candidates.append((rule, start, earliest, latest))
    if len(candidates) != 1 or missing:
        result["missing_information"] = sorted(missing)
        if len(candidates) > 1:
            result["missing_information"].append("conflicting_rules")
        if not result["missing_information"]:
            result["missing_information"] = ["verified_applicable_rule"]
        return result, None
    rule, start, earliest, latest = candidates[0]
    return {**result, "deadline_source": "clinical_guideline", "reference_event": rule.reference_event,
        "reference_date": start.isoformat(), "earliest_date": earliest.isoformat(), "latest_date": latest.isoformat(),
        "guideline_id": rule.guideline.identifier, "guideline_version": rule.guideline.version,
        "guideline_section": rule.guideline.section, "evidence_quote": rule.evidence_quote, "source_url": rule.guideline.source_url,
        "applicability_status": "applicable", "approval_status": "awaiting_medical_review"}, rule


@transaction.atomic
def propose_deadline(workspace, study, assignment, clinical_context):
    from .ai_services import synthetic_source
    if study.workspace_id != workspace.pk:
        raise DomainError("Заключение не найдено.", status_code=404)
    synthetic_source(study)
    result, rule = determine_deadline(workspace, study.conclusion, study.study_date, assignment, clinical_context)
    return ClinicalDeadlineProposal.objects.create(workspace=workspace, study=study, assignment_id=assignment["id"],
        source_hash=checksum(study.conclusion), assignment=assignment, clinical_context=clinical_context, rule=rule, result=result)


@transaction.atomic
def approve_deadline(workspace, user, proposal_id, selected_date=None, simulation=False):
    from .models import Membership, Route, Workspace
    proposal = ClinicalDeadlineProposal.objects.select_for_update(of=("self",)).filter(pk=proposal_id, workspace=workspace).select_related("study", "step__route").first()
    if proposal is None:
        raise DomainError("Предложение не найдено.", status_code=404)
    if proposal.reviewed_at is not None or ClinicalDeadlineProposal.objects.filter(
        workspace=workspace, study=proposal.study, assignment_id=proposal.assignment_id,
        reviewed_at__isnull=False, pk__gt=proposal.pk,
    ).exists():
        raise DomainError("Предложение уже утверждено или пересмотрено; создайте новое основание.", status_code=409)
    if not user.is_authenticated or not user.is_active:
        raise DomainError("Требуется медицинский специалист.", status_code=403)
    if Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.FRONT_DESK).exists():
        raise DomainError("Администратор-координатор не может утверждать клинический срок.", status_code=403)
    simulated = simulation is True and workspace.kind == Workspace.Kind.DEMO and user.is_staff and Membership.objects.filter(workspace=workspace, user=user, role="admin").exists()
    if not simulated and not MedicalReviewer.objects.filter(workspace=workspace, user=user, verified=True).exclude(verification_reference="").exists():
        raise DomainError("Утверждать клинический срок может только проверенный медицинский специалист.", status_code=403)
    if checksum(proposal.study.conclusion) != proposal.source_hash:
        raise DomainError("Исходное заключение изменилось; требуется повторная проверка.")
    fresh, rule = determine_deadline(workspace, proposal.study.conclusion, proposal.study.study_date, proposal.assignment, proposal.clinical_context)
    stored = {k: v for k, v in proposal.result.items() if k != "selected_date"}
    if (fresh != {**stored, "approval_status": fresh["approval_status"]}
            or fresh["deadline_source"] == "unknown"
            or fresh["applicability_status"] not in {"applicable", "physician_specified"}):
        raise DomainError("Основание или применимость изменились; требуется повторный расчёт.")
    if selected_date is not None:
        try:
            chosen = date.fromisoformat(selected_date)
            if not date.fromisoformat(fresh["earliest_date"]) <= chosen <= date.fromisoformat(fresh["latest_date"]):
                raise ValueError
        except (ValueError, TypeError):
            raise DomainError("Врач должен выбрать дату внутри подтверждённого интервала.") from None
        if proposal.step_id:
            if proposal.step.workspace_id != workspace.pk or proposal.step.route.status != Route.Status.DRAFT:
                raise DomainError("Срок можно перенести только в черновик маршрута.")
            proposal.step.due_date = chosen
            proposal.step.save(update_fields=["due_date"])
    proposal.result = {**fresh, "approval_status": "simulated_medical_approval" if simulated else "medical_approved",
        "selected_date": selected_date}
    proposal.reviewed_by, proposal.reviewed_at = user, timezone.now()
    proposal.save(update_fields=["result", "reviewed_by", "reviewed_at"])
    return proposal


def approved_deadline_for_assignment(workspace, study, assignment):
    """Resolve only an explicitly chosen, medically approved date; never pick a range edge."""
    rows = ClinicalDeadlineProposal.objects.filter(workspace=workspace, study=study,
        assignment_id=assignment["id"], reviewed_at__isnull=False).order_by("-id")
    # A later reviewed decision supersedes the earlier one. Falling back after
    # revocation or a changed source would silently restore a stale deadline.
    row = rows.first()
    if row is None or row.source_hash != checksum(study.conclusion) or row.assignment != assignment:
        return None
    status = row.result.get("approval_status")
    if status not in {"medical_approved", "simulated_medical_approval"}:
        return None
    if status == "simulated_medical_approval" and workspace.kind != "demo":
        return None
    if not row.reviewed_by_id or not row.reviewed_by.is_active:
        return None
    if status == "medical_approved" and not MedicalReviewer.objects.filter(workspace=workspace, user=row.reviewed_by, verified=True).exclude(verification_reference="").exists():
        return None
    if status == "simulated_medical_approval":
        from .models import Membership
        if not row.reviewed_by.is_staff or not Membership.objects.filter(workspace=workspace, user=row.reviewed_by, role="admin").exists():
            return None
    selected = row.result.get("selected_date")
    if not selected:
        return None
    fresh, _ = determine_deadline(workspace, study.conclusion, study.study_date, assignment, row.clinical_context)
    history_fields = {"selected_date", "revision_reason", "supersedes", "previous_selected_date"}
    stored = {k: v for k, v in row.result.items() if k not in history_fields}
    if fresh != {**stored, "approval_status": fresh["approval_status"]}:
        return None
    try:
        chosen = date.fromisoformat(selected)
        if date.fromisoformat(fresh["earliest_date"]) <= chosen <= date.fromisoformat(fresh["latest_date"]):
            return selected
    except (TypeError, ValueError):
        pass
    return None


@transaction.atomic
def revise_clinical_deadline(workspace, user, proposal_id, selected_date, reason, *, simulation=False):
    """Append a medically reviewed revision; leave the previous decision intact."""
    from .models import Appointment, Membership, Route, RouteStep, Workspace
    from .services import audit

    if not user.is_authenticated or not user.is_active:
        raise DomainError("Требуется медицинский специалист.", status_code=403)
    if Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.FRONT_DESK).exists():
        raise DomainError("Администратор-координатор не может изменять клинический срок.", status_code=403)
    simulated = (simulation is True and workspace.kind == Workspace.Kind.DEMO and user.is_staff
                 and Membership.objects.filter(workspace=workspace, user=user, role="admin").exists())
    if not simulated and not MedicalReviewer.objects.filter(workspace=workspace, user=user, verified=True).exclude(verification_reference="").exists():
        raise DomainError("Изменить клинический срок может только проверенный медицинский специалист.", status_code=403)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise DomainError("Укажите основание изменения клинического срока.")
    proposal = ClinicalDeadlineProposal.objects.filter(workspace=workspace, pk=proposal_id).select_related("step__route", "study").first()
    if proposal is None or proposal.step_id is None or proposal.step.workspace_id != workspace.pk:
        raise DomainError("Связанное предложение не найдено.", status_code=404)
    route = Route.objects.select_for_update().get(pk=proposal.step.route_id, workspace=workspace)
    step = RouteStep.objects.select_for_update().get(pk=proposal.step_id, workspace=workspace, route=route)
    proposal = ClinicalDeadlineProposal.objects.select_for_update(of=("self",)).get(pk=proposal_id, workspace=workspace)
    if route.status != Route.Status.ACTIVE or step.status != RouteStep.Status.PENDING:
        raise DomainError("Изменять можно только ожидающий шаг активного маршрута.")
    if Appointment.objects.filter(workspace=workspace, step=step, status=Appointment.Status.SCHEDULED).exists():
        raise DomainError("Сначала отмените существующую запись, затем согласуйте новый срок.")
    latest = ClinicalDeadlineProposal.objects.filter(workspace=workspace, step=step, reviewed_at__isnull=False).order_by("-id").first()
    if latest is None or latest.pk != proposal.pk or not proposal.reviewed_at:
        raise DomainError("Предложение уже пересмотрено или не было утверждено.", status_code=409)
    if approved_deadline_for_assignment(workspace, proposal.study, proposal.assignment) != step.due_date.isoformat():
        raise DomainError("Срок утратил подтверждение; требуется новое предложение.", status_code=409)
    fresh, rule = determine_deadline(workspace, proposal.study.conclusion, proposal.study.study_date,
                                     proposal.assignment, proposal.clinical_context)
    if fresh["deadline_source"] != "clinical_guideline" or fresh["applicability_status"] != "applicable":
        raise DomainError("Для пересмотра требуется действующее проверенное клиническое правило.")
    try:
        chosen = date.fromisoformat(selected_date)
        if not date.fromisoformat(fresh["earliest_date"]) <= chosen <= date.fromisoformat(fresh["latest_date"]):
            raise ValueError
    except (TypeError, ValueError):
        raise DomainError("Выберите дату внутри подтверждённого клинического интервала.") from None
    if chosen == step.due_date:
        raise DomainError("Новая дата совпадает с текущей.")
    revised = ClinicalDeadlineProposal.objects.create(
        workspace=workspace, study=proposal.study, step=step,
        assignment_id=proposal.assignment_id, source_hash=checksum(proposal.study.conclusion),
        assignment=proposal.assignment, clinical_context=proposal.clinical_context, rule=rule,
        result={**fresh, "approval_status": "simulated_medical_approval" if simulated else "medical_approved",
                "selected_date": selected_date, "revision_reason": reason.strip(),
                "supersedes": proposal.pk,
                "previous_selected_date": step.due_date.isoformat()},
        reviewed_by=user, reviewed_at=timezone.now(),
    )
    step.due_date = chosen
    step.save(update_fields=["due_date"])
    route.due_date = max(route.steps.values_list("due_date", flat=True))
    route.save(update_fields=["due_date"])
    audit(workspace, route, "clinical_deadline_revised",
          f"Клинический срок изменён по медицинскому согласованию: {reason.strip()}", user.username)
    return revised
