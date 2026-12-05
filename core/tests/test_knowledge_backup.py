import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.knowledge_backup import export_payload, load_backup, restore_payload, write_backup
from core.knowledge_services import (approve_document, approve_rule, approve_term,
                                     create_rule_draft, create_term_draft, import_documents)
from core.models import Membership, Workspace
from core.terminology_models import MedicalTermMapping
from core.workspace import cleanup_expired_demo_workspaces


class KnowledgeBackupTests(TestCase):
    def setUp(self):
        self.source = create_demo_workspace()
        self.admin = get_user_model().objects.create_user("kb-admin", is_staff=True)
        self.doctor = get_user_model().objects.create_user("kb-doctor")
        Membership.objects.create(workspace=self.source, user=self.admin, role="admin")
        Membership.objects.create(workspace=self.source, user=self.doctor, role="coordinator")
        MedicalReviewer.objects.create(workspace=self.source, user=self.doctor, verified=True,
                                       verification_reference="SYNTHETIC QUALIFICATION CHECK")
        self.document = import_documents(self.source, self.admin, {
            "identifier": "SYNTHETIC-BACKUP-TEST", "version": "test-1", "title": "СИНТЕТИЧЕСКАЯ ФИКСТУРА, НЕ КР",
            "approval_year": 2026, "current": True, "icd_codes": ["Z00.0"], "age_category": "взрослый",
            "source_url": "https://cr.minzdrav.gov.ru/", "section": "Раздел теста",
            "source_text": "СИНТЕТИЧЕСКАЯ ФИКСТУРА. Проверяемый интервал 1–2 месяца после события."})[0]
        approve_document(self.source, self.doctor, self.document.pk)
        # Synthetic medical reviewer simulation for backup tests only. Imports
        # themselves never confirm that a guideline version is current.
        GuidelineDocument.objects.filter(pk=self.document.pk).update(current=True, full_section=True)
        self.rule = create_rule_draft(self.source, self.admin, self.document.pk, {
            "identifier": "BACKUP-TEST-RULE", "assignment_kind": "consultation", "service_name": "Контрольная консультация",
            "diagnosis_codes": ["Z00.0"], "conditions": {"stage": "стабильная"}, "required_information": ["stage"],
            "exclusions": {"therapy": "изменена"}, "reference_event": "event:visit",
            "minimum_interval": 1, "maximum_interval": 2, "unit": "months",
            "evidence_quote": "Проверяемый интервал 1–2 месяца после события."})
        approve_rule(self.source, self.doctor, self.rule.pk)
        self.term = create_term_draft(self.source, self.admin, {
            "kind": "diagnosis", "term": "Синтетический термин", "canonical_term": "Синтетический термин",
            "icd_code": "Z00.0", "source_reference": "SYNTHETIC REVIEWED MAPPING"})
        approve_term(self.source, self.doctor, self.term.pk)

    def destination(self, *, verified=True):
        workspace = create_demo_workspace()
        Membership.objects.create(workspace=workspace, user=self.doctor, role="coordinator")
        MedicalReviewer.objects.create(workspace=workspace, user=self.doctor, verified=verified,
                                       verification_reference="SYNTHETIC QUALIFICATION CHECK")
        return workspace

    def test_command_round_trip_preserves_evidence_as_inactive_drafts(self):
        target = self.destination()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "knowledge.json"
            call_command("export_clinical_knowledge", workspace=str(self.source.pk), output=str(path), verbosity=0)
            raw = path.read_text(encoding="utf-8")
            patient_name = self.source.patients.first().full_name
            self.assertNotIn(patient_name, raw)
            self.assertNotIn("conclusion", raw)
            self.assertNotIn("api_key", raw)
            self.assertEqual(len(load_backup(path)["expert_history"]), 6)
            call_command("restore_clinical_knowledge", str(path), workspace=str(target.pk), verbosity=0)
        doc = GuidelineDocument.objects.get(workspace=target)
        rule = ClinicalDeadlineRule.objects.get(workspace=target)
        term = MedicalTermMapping.objects.get(workspace=target)
        self.assertEqual((doc.identifier, doc.version, doc.section), (self.document.identifier, self.document.version, self.document.section))
        self.assertEqual((doc.source_text, doc.checksum, doc.source_url), (self.document.source_text, self.document.checksum, self.document.source_url))
        self.assertEqual((rule.conditions, rule.exclusions, rule.evidence_quote), (self.rule.conditions, self.rule.exclusions, self.rule.evidence_quote))
        self.assertEqual((term.icd_code, term.source_reference), (self.term.icd_code, self.term.source_reference))
        self.assertFalse(doc.expert_verified or rule.expert_verified or term.expert_verified)
        self.assertFalse(doc.current)
        self.assertEqual(target.events.filter(event_type__in=["restored_guideline_verified", "restored_clinical_rule_verified", "restored_medical_term_verified"]).count(), 3)

    def test_default_and_unverified_reviewer_downgrade_all_approvals(self):
        for verified in (True, False):
            target = self.destination(verified=verified)
            result = restore_payload(target, export_payload(self.source)["content"])
            self.assertEqual(result["documents"], 1)
            self.assertFalse(GuidelineDocument.objects.get(workspace=target).expert_verified)
            self.assertFalse(GuidelineDocument.objects.get(workspace=target).current)
            self.assertFalse(ClinicalDeadlineRule.objects.get(workspace=target).expert_verified)
            self.assertFalse(MedicalTermMapping.objects.get(workspace=target).expert_verified)

    def test_unsigned_backup_cannot_preserve_approvals_even_with_matching_reviewer(self):
        target = self.destination()
        with self.assertRaises(DomainError):
            restore_payload(target, export_payload(self.source)["content"], preserve_approvals=True)
        self.assertFalse(GuidelineDocument.objects.filter(workspace=target).exists())

    def test_multiple_versions_sections_and_service_terms_survive_round_trip(self):
        base = {"identifier": self.document.identifier, "version": "test-1", "title": self.document.title,
                "approval_year": 2026, "current": True, "icd_codes": ["Z00.0"], "age_category": "взрослый",
                "source_url": "https://cr.minzdrav.gov.ru/", "section": "Другой раздел",
                "source_text": "СИНТЕТИЧЕСКАЯ ФИКСТУРА: второй раздел."}
        second = import_documents(self.source, self.admin, base)[0]
        # Keep a second synthetic section marked current to exercise downgrade.
        GuidelineDocument.objects.filter(pk=second.pk).update(current=True)
        import_documents(self.source, self.admin, {**base, "version": "test-0", "current": False, "section": "Исторический раздел"})
        create_term_draft(self.source, self.admin, {"kind": "service", "term": "УЗИ (учебное)",
            "canonical_term": "Синтетическое исследование", "icd_code": "", "source_reference": "SYNTHETIC TERM"})
        target = self.destination()
        restore_payload(target, export_payload(self.source)["content"])
        keys = set(GuidelineDocument.objects.filter(workspace=target).values_list("version", "section", "current"))
        self.assertEqual(keys, {("test-1", "Раздел теста", False), ("test-1", "Другой раздел", False),
                                ("test-0", "Исторический раздел", False)})
        self.assertEqual(MedicalTermMapping.objects.filter(workspace=target).count(), 2)

    def test_tampering_duplicate_versions_and_public_path_are_rejected(self):
        target = self.destination()
        content = export_payload(self.source)["content"]
        content["documents"].append(dict(content["documents"][0]))
        with self.assertRaises(DomainError):
            restore_payload(target, content)
        self.assertFalse(GuidelineDocument.objects.filter(workspace=target).exists())
        content = export_payload(self.source)["content"]
        content["documents"][0]["current"] = "false"
        with self.assertRaises(DomainError):
            restore_payload(target, content)
        self.assertFalse(GuidelineDocument.objects.filter(workspace=target).exists())
        with TemporaryDirectory() as folder:
            path = Path(folder) / "knowledge.json"
            write_backup(self.source, path)
            archive = json.loads(path.read_text(encoding="utf-8"))
            archive["content"]["documents"][0]["source_text"] = "Подмена"
            path.write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(DomainError):
                load_backup(path)
            archive["sha256"] = hashlib.sha256(json.dumps(archive["content"], ensure_ascii=False,
                sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
            path.write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(DomainError):
                restore_payload(target, load_backup(path))
            self.assertFalse(GuidelineDocument.objects.filter(workspace=target).exists())
            (Path(folder) / "public_html").mkdir()
            with self.assertRaises(DomainError):
                write_backup(self.source, Path(folder) / "public_html" / "knowledge.json")
            with self.assertRaises(DomainError):
                write_backup(self.source, Path(settings.BASE_DIR) / "knowledge.json")
            existing = Path(folder) / "existing.json"
            existing.write_text("KEEP", encoding="utf-8")
            with self.assertRaises(DomainError):
                write_backup(self.source, existing)
            self.assertEqual(existing.read_text(encoding="utf-8"), "KEEP")

    def test_expired_demo_with_knowledge_is_not_deleted_without_verified_backup(self):
        self.source.expires_at = timezone.now() - timezone.timedelta(days=1)
        self.source.save(update_fields=["expires_at"])
        with override_settings(CLINICAL_KNOWLEDGE_BACKUP_DIR=""):
            self.assertEqual(cleanup_expired_demo_workspaces(), 0)
        self.assertTrue(Workspace.objects.filter(pk=self.source.pk).exists())
        with TemporaryDirectory() as folder, override_settings(CLINICAL_KNOWLEDGE_BACKUP_DIR=str(Path(folder) / "missing")):
            self.assertEqual(cleanup_expired_demo_workspaces(), 0)
        self.assertTrue(Workspace.objects.filter(pk=self.source.pk).exists())
        with TemporaryDirectory() as folder, override_settings(CLINICAL_KNOWLEDGE_BACKUP_DIR=folder):
            self.assertEqual(cleanup_expired_demo_workspaces(), 1)
            files = list(Path(folder).glob("clinical-*.json"))
            self.assertEqual(len(files), 1)
            self.assertEqual(load_backup(files[0])["documents"][0]["identifier"], self.document.identifier)
        self.assertFalse(Workspace.objects.filter(pk=self.source.pk).exists())

    def test_restore_command_rejects_nonempty_target(self):
        target = self.destination()
        # A pre-existing term is sufficient to block replacement of the target KB.
        MedicalTermMapping.objects.create(workspace=target, kind="service", term="Учебная услуга",
                                          canonical_term="Учебная услуга", source_reference="SYNTHETIC", icd_code="")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "knowledge.json"
            write_backup(self.source, path)
            with self.assertRaises(CommandError):
                call_command("restore_clinical_knowledge", str(path), workspace=str(target.pk), verbosity=0)

    def test_demo_reset_api_cannot_bypass_knowledge_backup(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        with override_settings(CLINICAL_KNOWLEDGE_BACKUP_DIR=""):
            self.assertEqual(client.post("/api/demo/reset/", {}, format="json").status_code, 409)
        self.assertTrue(Workspace.objects.filter(pk=self.source.pk).exists())
        self.assertEqual(GuidelineDocument.objects.filter(workspace=self.source).count(), 1)
