"""Synthetic integration gates; no real recommendations or provider calls."""
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from core.ai_services import clinical_rule_vocabulary, create_synthetic_study, generate
from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_qa_demo_workspace
from core.exceptions import DomainError
from core.knowledge_backup import export_payload, restore_payload
from core.knowledge_services import (activate_full_section, approve_document,
    attach_full_section, import_documents)
from core.models import Membership


class ClinicalIntegrationGateTests(TestCase):
    def setUp(self):
        self.workspace = create_qa_demo_workspace()
        self.admin = get_user_model().objects.create_user("gate-admin", is_staff=True)
        self.doctor = get_user_model().objects.create_user("gate-doctor")
        Membership.objects.create(workspace=self.workspace, user=self.admin, role=Membership.Role.ADMIN)
        Membership.objects.create(workspace=self.workspace, user=self.doctor, role=Membership.Role.COORDINATOR)
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.doctor, verified=True,
            verification_reference="SYNTHETIC TEST qualification")
        self.source = ("SYNTHETIC TEST ONLY. Проверяемый интервал 5–7 дней после события. "
                       "Условия и исключения проверяются врачом.")
        self.payload = {"identifier": "SYNTHETIC", "version": "1", "title": "SYNTHETIC TEST, NOT A GUIDELINE",
            "approval_year": 2026, "current": False, "icd_codes": ["I10"], "age_category": "взрослый",
            "source_url": "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_1", "section": "Короткая учебная выдержка",
            "source_text": self.source}

    def _reviewed_rule(self, code="I10", current=True, verified=True):
        doc = GuidelineDocument.objects.create(workspace=self.workspace, identifier=f"TEST-{code}-{current}-{verified}",
            version="1", title="SYNTHETIC TEST, NOT A GUIDELINE", approval_year=2026,
            current=current, full_section=True, icd_codes=[code], age_category="взрослый",
            source_url="https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_1", section="Учебный раздел",
            source_text=self.source, checksum=__import__("hashlib").sha256(self.source.encode()).hexdigest(),
            expert_verified=verified, verified_by=self.doctor if verified else None)
        return ClinicalDeadlineRule.objects.create(workspace=self.workspace, guideline=doc,
            identifier=f"RULE-{code}-{current}-{verified}", assignment_kind="follow_up",
            service_name="Повторный приём", diagnosis_codes=[code],
            conditions={"condition:target_bp": "не достигнуто"},
            required_information=["condition:target_bp", "age_category"],
            exclusions={"condition:frequent_visits": "есть"}, reference_event="event:visit",
            minimum_interval=5, maximum_interval=7, unit="days",
            evidence_quote="Проверяемый интервал 5–7 дней после события.",
            expert_verified=verified, verified_by=self.doctor if verified else None)

    def test_model_receives_relevant_reviewed_fields_only_as_questions(self):
        rule = self._reviewed_rule()
        self._reviewed_rule("E03.9")
        self._reviewed_rule("I10", current=False)
        self._reviewed_rule("I10", verified=False)
        patient = self.workspace.patients.first()
        study = create_synthetic_study(self.workspace, patient.pk, "kr_62_missing")
        vocabulary = clinical_rule_vocabulary(self.workspace, study.conclusion)
        self.assertEqual({item["rule_id"] for item in vocabulary}, {rule.identifier})
        self.assertEqual({(item["field_id"], item["role"]) for item in vocabulary}, {
            ("event:visit", "reference_event"), ("condition:target_bp", "condition"),
            ("condition:target_bp", "required_information"), ("age_category", "required_information"),
            ("condition:frequent_visits", "exclusion")})
        with override_settings(AI_ENABLED=True, AI_EXTRACTION_MODEL="mock-model", AI_PROJECT_TOKEN_BUDGET=1000000,
                AI_WORKSPACE_REQUEST_LIMIT=50, AI_USER_REQUEST_LIMIT=20, AI_FALLBACK_ENABLED=False, AI_RETRIES=0):
            with patch("core.ai_services.LLMClient.generate_json", return_value=SimpleNamespace(
                    payload={}, model="mock-model", prompt_tokens=30, completion_tokens=5, attempts=1)) as provider:
                result = generate(self.workspace, self.admin, "clinical_context", study)
        self.assertEqual(result.status, "validated")
        sent = provider.call_args.args[1]
        self.assertEqual(sent["rule_fact_requirements"], vocabulary)
        self.assertEqual(sent["documented_event_keys"], ["event:visit"])
        self.assertEqual(result.result, {})

    def test_rule_expected_value_cannot_be_submitted_without_source_quote(self):
        from core.ai_extraction import ExtractionValidationError, validate_clinical_context
        source = "СИНТЕТИЧЕСКИЙ ПРИМЕР. Диагноз I10. Целевое АД не указано."
        self._reviewed_rule()
        self.assertTrue(clinical_rule_vocabulary(self.workspace, source))
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"condition:target_bp": {"value": "не достигнуто",
                "quote": "Целевое АД не указано."}}, source)

    def test_full_section_requires_separate_medical_review_and_current_check(self):
        excerpt = import_documents(self.workspace, self.admin, self.payload)[0]
        checksum = excerpt.checksum
        full = attach_full_section(self.workspace, self.admin, excerpt.pk, "Полный официальный раздел",
            self.source + " Полный дополнительный текст учебного раздела.")
        self.assertEqual((full.identifier, full.version), (excerpt.identifier, excerpt.version))
        self.assertTrue(full.full_section)
        self.assertFalse(full.current or full.expert_verified)
        excerpt.refresh_from_db()
        self.assertEqual((excerpt.source_text, excerpt.checksum, excerpt.current), (self.source, checksum, False))
        reference = "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_1"
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, full.pk, reference)
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.admin, full.pk, reference)
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, excerpt.pk, reference)
        approve_document(self.workspace, self.doctor, full.pk)
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, full.pk,
                "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_2")
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, full.pk,
                "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_1_fake")
        client = APIClient(); client.force_authenticate(self.doctor)
        url = f"/api/ai/knowledge/documents/{full.pk}/activate/"
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url, {"status_reference": reference}, format="json").status_code, 400)
        self.assertFalse(GuidelineDocument.objects.get(pk=full.pk).current)
        self.assertEqual(client.post(url, {"confirmed": True, "status_reference": reference}, format="json").status_code, 200)
        excerpt.refresh_from_db()
        self.assertFalse(excerpt.current)
        self.assertTrue(GuidelineDocument.objects.get(pk=full.pk).current)
        self.assertFalse(ClinicalDeadlineRule.objects.filter(guideline=full).exists())
        history = export_payload(self.workspace)["content"]
        self.assertTrue(any(event["event_type"] == "guideline_activated" for event in history["expert_history"]))
        self.assertEqual([d["full_section"] for d in history["documents"]], [False, True])
        restored = create_qa_demo_workspace()
        restore_payload(restored, history)
        self.assertEqual(GuidelineDocument.objects.filter(workspace=restored, full_section=True).count(), 1)

    def test_full_section_does_not_replace_existing_version_or_its_text(self):
        old = import_documents(self.workspace, self.admin, self.payload)[0]
        full = attach_full_section(self.workspace, self.admin, old.pk, "Полный раздел", self.source + " Ещё текст.")
        with self.assertRaises(DomainError):
            attach_full_section(self.workspace, self.admin, old.pk, "Полный раздел", "Подмена")
        old.refresh_from_db(); full.refresh_from_db()
        self.assertEqual(old.source_text, self.source)
        self.assertEqual(full.source_text, self.source + " Ещё текст.")
        self.assertEqual(GuidelineDocument.objects.filter(workspace=self.workspace, identifier="SYNTHETIC", version="1").count(), 2)

    def test_revoked_reviewer_and_other_active_revision_block_activation(self):
        old = import_documents(self.workspace, self.admin, self.payload)[0]
        full = attach_full_section(self.workspace, self.admin, old.pk, "Полный раздел", self.source + " Ещё текст.")
        approve_document(self.workspace, self.doctor, full.pk)
        reference = "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_1"
        MedicalReviewer.objects.filter(workspace=self.workspace, user=self.doctor).update(verified=False)
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, full.pk, reference)
        MedicalReviewer.objects.filter(workspace=self.workspace, user=self.doctor).update(verified=True)
        version_two = import_documents(self.workspace, self.admin, {**self.payload, "version": "2", "current": True,
            "section": "Другой действующий раздел", "source_url": "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_2"})[0]
        # A separate synthetic medical review must activate the competing version.
        full_two = attach_full_section(self.workspace, self.admin, version_two.pk,
            "Полный учебный раздел версии 2", self.source + " Дополнение версии 2.")
        approve_document(self.workspace, self.doctor, full_two.pk)
        activate_full_section(self.workspace, self.doctor, full_two.pk,
            "https://cr.minzdrav.gov.ru/recomend/SYNTHETIC_2")
        with self.assertRaises(DomainError):
            activate_full_section(self.workspace, self.doctor, full.pk, reference)
        self.assertFalse(GuidelineDocument.objects.get(pk=full.pk).current)
