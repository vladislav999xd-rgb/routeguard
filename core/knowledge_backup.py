"""Portable, patient-free backup of a workspace's clinical knowledge.

This is a deliberately narrow export. It is not a PostgreSQL disaster recovery dump.
"""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_datetime

from .clinical_deadlines import checksum, official_url, validate_rule
from .clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from .exceptions import DomainError
from .knowledge_services import DOCUMENT_FIELDS, RULE_FIELDS
from .medical_terms import normalize_term
from .models import AuditEvent, Membership
from .terminology_models import MedicalTermMapping

KB_EVENTS = {"guideline_imported", "guideline_verified", "guideline_deactivated",
             "guideline_full_section_attached", "guideline_activated",
             "clinical_rule_draft", "clinical_rule_verified", "medical_term_draft", "medical_term_verified"}
TERM_FIELDS = {"kind", "term", "canonical_term", "icd_code", "source_reference"}
MAX_BACKUP_BYTES = 25_000_000


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _identity(user, workspace):
    if user is None:
        return None
    reviewer = MedicalReviewer.objects.filter(workspace=workspace, user=user).first()
    return {"user_id": str(user.pk), "username": user.username,
            "verification_reference": reviewer.verification_reference if reviewer else ""}


def export_payload(workspace):
    documents = []
    for row in GuidelineDocument.objects.filter(workspace=workspace).select_related("verified_by").order_by("identifier", "version", "section"):
        if checksum(row.source_text) != row.checksum or not official_url(row.source_url):
            raise DomainError("Источник базы КР не прошёл проверку целостности. Экспорт остановлен.")
        record = {key: getattr(row, key) for key in DOCUMENT_FIELDS}
        record.update(checksum=row.checksum, retrieved_at=row.retrieved_at.isoformat(), full_section=row.full_section,
                      expert_verified=row.expert_verified, verified_by=_identity(row.verified_by, workspace))
        documents.append(record)
    rules = []
    for row in ClinicalDeadlineRule.objects.filter(workspace=workspace).select_related("guideline", "verified_by").order_by("guideline__identifier", "guideline__version", "identifier"):
        if row.guideline.workspace_id != workspace.pk or not row.evidence_quote or row.evidence_quote not in row.guideline.source_text:
            raise DomainError("Цитата правила отсутствует в источнике. Экспорт остановлен.")
        record = {key: getattr(row, key) for key in RULE_FIELDS}
        record.update(document=[row.guideline.identifier, row.guideline.version, row.guideline.section],
                      expert_verified=row.expert_verified, verified_by=_identity(row.verified_by, workspace))
        rules.append(record)
    terms = []
    for row in MedicalTermMapping.objects.filter(workspace=workspace).select_related("verified_by").order_by("kind", "normalized_term"):
        record = {key: getattr(row, key) for key in TERM_FIELDS}
        record.update(normalized_term=row.normalized_term, expert_verified=row.expert_verified,
                      verified_by=_identity(row.verified_by, workspace))
        terms.append(record)
    history = [{"event_type": row.event_type, "message": row.message, "author": row.author,
                "occurred_at": row.occurred_at.isoformat(), "demo_date": row.demo_date.isoformat()}
               for row in AuditEvent.objects.filter(workspace=workspace, route__isnull=True, event_type__in=KB_EVENTS).order_by("occurred_at", "pk")]
    content = {"format": "routeguard-clinical-knowledge-v1", "source_workspace": str(workspace.pk),
               "documents": documents, "rules": rules, "terms": terms, "expert_history": history}
    return {"content": content, "sha256": hashlib.sha256(_canonical(content)).hexdigest()}


def _safe_path(path):
    target = Path(path).expanduser().resolve()
    forbidden = {"public_html", "static", "staticfiles", "backend_static", ".git"}
    if not target.is_absolute() or target.is_relative_to(Path(settings.BASE_DIR).resolve()) or any(part.lower() in forbidden for part in target.parts):
        raise DomainError("Резервная копия должна находиться вне проекта и публичных каталогов.")
    return target


def write_backup(workspace, path):
    target = _safe_path(path)
    if target.exists() or not target.parent.is_dir():
        raise DomainError("Путь копии уже занят или каталог не существует.")
    raw = _canonical(export_payload(workspace))
    if len(raw) > MAX_BACKUP_BYTES:
        raise DomainError("База КР превышает лимит одного файла экспорта.")
    descriptor, temporary = tempfile.mkstemp(prefix=".clinical-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # A hard link publishes the fully flushed file atomically and fails if
        # another process created the destination after our initial check.
        os.link(temporary, target)
        os.unlink(temporary)
        # A readable, verified file must exist before a cleanup may proceed.
        load_backup(target)
        return target
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def load_backup(path):
    target = _safe_path(path)
    if not target.is_file() or target.stat().st_size > MAX_BACKUP_BYTES:
        raise DomainError("Файл резервной копии отсутствует или слишком велик.")
    try:
        archive = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, ValueError, OSError) as exc:
        raise DomainError("Файл резервной копии повреждён.") from exc
    if not isinstance(archive, dict) or set(archive) != {"content", "sha256"} or not isinstance(archive["content"], dict):
        raise DomainError("Неверный формат резервной копии.")
    if hashlib.sha256(_canonical(archive["content"])).hexdigest() != archive["sha256"]:
        raise DomainError("Контрольная сумма резервной копии не совпадает.")
    return archive["content"]


def _reviewer(workspace, identity, preserve):
    if not preserve or not isinstance(identity, dict) or set(identity) != {"user_id", "username", "verification_reference"}:
        return None
    user = get_user_model().objects.filter(pk=identity["user_id"], username=identity["username"], is_active=True).first()
    if (user and Membership.objects.filter(workspace=workspace, user=user).exists()
            and MedicalReviewer.objects.filter(workspace=workspace, user=user, verified=True,
                                               verification_reference=identity["verification_reference"]).exclude(verification_reference="").exists()):
        return user
    return None


@transaction.atomic
def restore_payload(workspace, content, *, preserve_approvals=False):
    """Restore into an empty KB; approvals only with exact current reviewer identity."""
    if not isinstance(content, dict) or set(content) != {"format", "source_workspace", "documents", "rules", "terms", "expert_history"} or content["format"] != "routeguard-clinical-knowledge-v1":
        raise DomainError("Неверная версия резервной копии.")
    if any(not isinstance(content[k], list) for k in ("documents", "rules", "terms", "expert_history")):
        raise DomainError("Неверная структура базы КР.")
    if GuidelineDocument.objects.filter(workspace=workspace).exists() or ClinicalDeadlineRule.objects.filter(workspace=workspace).exists() or MedicalTermMapping.objects.filter(workspace=workspace).exists():
        raise DomainError("Восстановление возможно только в пространство с пустой базой КР.")
    if len(content["documents"]) > 2000 or len(content["rules"]) > 10000 or len(content["terms"]) > 10000 or len(content["expert_history"]) > 50000:
        raise DomainError("Слишком много записей в копии.")
    docs = {}
    for raw in content["documents"]:
        required_fields = DOCUMENT_FIELDS | {"checksum", "retrieved_at", "expert_verified", "verified_by"}
        if (not isinstance(raw, dict) or set(raw) not in (required_fields, required_fields | {"full_section"})
                or type(raw.get("full_section", False)) is not bool):
            raise DomainError("Неверные поля документа.")
        key = (raw["identifier"], raw["version"], raw["section"])
        if key in docs or not official_url(raw["source_url"]) or checksum(raw["source_text"]) != raw["checksum"]:
            raise DomainError("Повтор версии или нарушена целостность документа.")
        reviewer = _reviewer(workspace, raw["verified_by"], preserve_approvals) if raw["expert_verified"] is True else None
        retrieved = parse_datetime(raw["retrieved_at"])
        if retrieved is None or retrieved.tzinfo is None:
            raise DomainError("Неверная дата получения документа.")
        row = GuidelineDocument(workspace=workspace, **{k: raw[k] for k in DOCUMENT_FIELDS},
                                full_section=raw.get("full_section", False), checksum=raw["checksum"],
                                retrieved_at=retrieved, expert_verified=bool(reviewer), verified_by=reviewer)
        row.full_clean()
        row.save()
        docs[key] = row
    seen_rules = set()
    for raw in content["rules"]:
        if not isinstance(raw, dict) or set(raw) != RULE_FIELDS | {"document", "expert_verified", "verified_by"}:
            raise DomainError("Неверные поля правила.")
        key = tuple(raw["document"]) if isinstance(raw["document"], list) and len(raw["document"]) == 3 else None
        doc = docs.get(key)
        identity = (key, raw["identifier"])
        if doc is None or identity in seen_rules or raw["evidence_quote"] not in doc.source_text:
            raise DomainError("Повтор правила или цитата отсутствует в источнике.")
        seen_rules.add(identity)
        reviewer = _reviewer(workspace, raw["verified_by"], preserve_approvals) if raw["expert_verified"] is True and doc.expert_verified else None
        row = ClinicalDeadlineRule(workspace=workspace, guideline=doc, **{k: raw[k] for k in RULE_FIELDS},
                                   expert_verified=bool(reviewer), verified_by=reviewer)
        row.full_clean(exclude=["conditions", "exclusions", "required_information"])
        if reviewer:
            validate_rule(row)
        row.save()
    seen_terms = set()
    for raw in content["terms"]:
        if not isinstance(raw, dict) or set(raw) != TERM_FIELDS | {"normalized_term", "expert_verified", "verified_by"}:
            raise DomainError("Неверные поля медицинского термина.")
        key = (raw["kind"], raw["normalized_term"])
        if key in seen_terms or normalize_term(raw["term"]) != raw["normalized_term"]:
            raise DomainError("Повтор или повреждение термина.")
        seen_terms.add(key)
        reviewer = _reviewer(workspace, raw["verified_by"], preserve_approvals) if raw["expert_verified"] is True else None
        row = MedicalTermMapping(workspace=workspace, **{k: raw[k] for k in TERM_FIELDS},
                                 expert_verified=bool(reviewer), verified_by=reviewer)
        row.full_clean(exclude=["normalized_term"])
        row.save()
    for raw in content["expert_history"]:
        if not isinstance(raw, dict) or set(raw) != {"event_type", "message", "author", "occurred_at", "demo_date"} or raw["event_type"] not in KB_EVENTS:
            raise DomainError("Неверная запись истории экспертных проверок.")
        occurred = parse_datetime(raw["occurred_at"])
        if occurred is None or occurred.tzinfo is None:
            raise DomainError("Неверная дата истории проверок.")
        row = AuditEvent.objects.create(workspace=workspace, route=None, event_type=raw["event_type"],
                                        message=raw["message"], author=raw["author"], demo_date=raw["demo_date"])
        AuditEvent.objects.filter(pk=row.pk).update(occurred_at=occurred)
    return {"documents": len(docs), "rules": len(seen_rules), "terms": len(seen_terms),
            "history": len(content["expert_history"]), "approvals_preserved": preserve_approvals}
