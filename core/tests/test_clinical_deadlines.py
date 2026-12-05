from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.core.management import call_command

from core.ai_extraction import ExtractionValidationError, validate_clinical_context
from core.clinical_deadlines import (approved_deadline_for_assignment, approve_deadline, calendar_date,
    checksum, determine_deadline, search_guidelines, validate_rule)
from core.clinical_models import ClinicalDeadlineProposal, ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import Membership


class ClinicalDeadlineTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("doctor", is_staff=True)
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.user, verified=True, verification_reference="SYNTHETIC TEST credentials")
        self.source = "Синтетический случай. Код Z00.0. взрослый. Событие 2026-01-31. Контрольная консультация. Стадия стабильная. Экстренных состояний нет."
        self.context = {"icd_codes": {"value": ["Z00.0"], "quote": "Код Z00.0."},
            "age_category": {"value": "взрослый", "quote": "взрослый."},
            "event": {"value": "2026-01-31", "quote": "Событие 2026-01-31."},
            "stage": {"value": "стабильная", "quote": "Стадия стабильная."}}
        self.context["emergency"] = {"value": False, "quote": "Экстренных состояний нет."}
        self.assignment = {"id": "a", "title": "Контрольная консультация", "kind": "consultation", "quote": "Контрольная консультация.", "due_date": None}
        text = "СИНТЕТИЧЕСКАЯ ТЕСТОВАЯ ФИКСТУРА, НЕ КЛИНИЧЕСКАЯ РЕКОМЕНДАЦИЯ. Проверяемый интервал 1–2 месяца после события."
        self.doc = GuidelineDocument.objects.create(workspace=self.workspace, identifier="SYNTHETIC-TEST-ONLY", version="test-1", title="Синтетический тестовый документ", approval_year=2026,
            current=True, full_section=True, icd_codes=["Z00.0"], age_category="взрослый", source_url="https://cr.minzdrav.gov.ru/", section="synthetic-test", source_text=text, checksum=checksum(text), expert_verified=True, verified_by=self.user)
        self.rule = ClinicalDeadlineRule.objects.create(workspace=self.workspace, guideline=self.doc, identifier="TEST-ONLY", assignment_kind="consultation", service_name="Контрольная консультация", diagnosis_codes=["Z00.0"], conditions={"stage": "стабильная"}, required_information=["stage"], exclusions={}, reference_event="event", minimum_interval=1, maximum_interval=2, unit="months", evidence_quote="Проверяемый интервал 1–2 месяца после события.", expert_verified=True, verified_by=self.user)

    def result(self, **kw):
        return determine_deadline(self.workspace, kw.get("source", self.source), date(2026, 1, 31), kw.get("assignment", self.assignment), kw.get("context", self.context))[0]

    def proposal(self):
        study = self.workspace.studies.first()
        study.conclusion = self.source
        study.study_date = date(2026, 1, 31)
        study.save()
        return ClinicalDeadlineProposal.objects.create(workspace=self.workspace, study=study, assignment_id="a", source_hash=checksum(self.source), assignment=self.assignment, clinical_context=self.context, rule=self.rule, result=self.result())

    def test_explicit_physician_date_takes_precedence(self):
        assignment = {**self.assignment, "quote": "Контрольная консультация 2026-03-15.", "due_date": "2026-03-15", "date_quote": "2026-03-15"}
        r = self.result(source=self.source + assignment["quote"], assignment=assignment)
        self.assertEqual(r["deadline_source"], "physician")
        self.assertEqual(r["latest_date"], "2026-03-15")

    def test_relative_physician_date(self):
        a = {**self.assignment, "quote": "Контрольная консультация через 3 дня.", "due_date": "2026-02-03", "date_quote": "через 3 дня"}
        self.assertEqual(self.result(source=self.source + a["quote"], assignment=a)["earliest_date"], "2026-02-03")

    def test_physician_relative_event_and_range_are_verified_again_at_rule_engine(self):
        dated = {**self.assignment, "quote": "Контрольная консультация через 3 дня после операции 04.12.2026.",
                 "due_date": "2026-12-07", "date_quote": "через 3 дня"}
        result = self.result(source=self.source + dated["quote"], assignment=dated)
        self.assertEqual(result["reference_date"], "2026-12-04")
        self.assertEqual(result["reference_event"], "documented_event")
        for quote, evidence in (("Контрольная консультация через 2–3 дня.", "через 2–3 дня"),
                                ("Контрольная консультация через 3 дня после операции.", "через 3 дня")):
            with self.subTest(quote=quote), self.assertRaises(DomainError):
                self.result(source=self.source + quote, assignment={**self.assignment, "quote": quote,
                    "due_date": "2026-02-03", "date_quote": evidence})

    def test_route_activation_rechecks_medical_approval(self):
        from core.services import confirm_route
        row = self.proposal()
        route = row.study.routes.first()
        route.status = "draft"
        route.save(update_fields=["status"])
        row.step = route.steps.first()
        row.save(update_fields=["step"])
        approve_deadline(self.workspace, self.user, row.pk, "2026-03-01")
        MedicalReviewer.objects.filter(workspace=self.workspace, user=self.user).update(verified=False)
        with self.assertRaises(DomainError):
            confirm_route(self.workspace, route.pk, self.user)
        route.refresh_from_db()
        self.assertEqual(route.status, "draft")

    def test_verified_rule_preserves_month_range(self):
        r = self.result()
        self.assertEqual((r["earliest_date"], r["latest_date"]), ("2026-02-28", "2026-03-31"))
        self.assertEqual(r["approval_status"], "awaiting_medical_review")

    def test_no_rule_unknown(self):
        self.rule.delete()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_short_excerpt_never_supplies_a_clinical_deadline(self):
        self.doc.full_section = False
        self.doc.save(update_fields=["full_section"])
        with self.assertRaises(DomainError):
            validate_rule(self.rule)
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_missing_condition_never_guessed(self):
        c = dict(self.context)
        del c["stage"]
        self.assertIn("stage", self.result(context=c)["missing_information"])

    def test_multiple_codes_are_supported_but_do_not_override_conditions(self):
        c = {**self.context, "icd_codes": {"value": ["Z00.0", "Z00.1"], "quote": "Z00.0 Z00.1"}}
        self.assertEqual(self.result(source=self.source + " Z00.0 Z00.1", context=c)["deadline_source"], "clinical_guideline")

    def test_text_diagnosis_is_coded_only_by_verified_workspace_mapping(self):
        from core.terminology_models import MedicalTermMapping
        label = "Синтетический термин наблюдения"
        source = self.source + " Диагноз врача: " + label + "."
        context = dict(self.context)
        del context["icd_codes"]
        context["primary_diagnosis"] = {"value":label, "quote":"Диагноз врача: " + label + "."}
        self.assertEqual(self.result(source=source, context=context)["deadline_source"], "unknown")
        MedicalTermMapping.objects.create(workspace=self.workspace, kind="diagnosis", term=label, canonical_term=label,
            icd_code="Z00.0", source_reference="SYNTHETIC EXPERT MAPPING TEST", expert_verified=True, verified_by=self.user)
        self.assertEqual(self.result(source=source, context=context)["deadline_source"], "clinical_guideline")

    def test_verified_rule_is_retrieved_using_diagnosis_metadata(self):
        self.doc.title = "Нейтральный заголовок тестовой фикстуры"
        self.doc.save(update_fields=["title"])
        retrieved = search_guidelines(self.workspace, "неизвестный термин", ["Z00.0"])
        self.assertEqual({doc.pk for doc in retrieved}, {self.doc.pk})

    def test_explicit_code_conflict_with_reviewed_diagnosis_mapping_requires_clarification(self):
        from core.terminology_models import MedicalTermMapping
        label = "Синтетический термин с другим кодом"
        source = self.source + " Диагноз врача: " + label + "."
        context = {**self.context, "primary_diagnosis": {"value":label, "quote":"Диагноз врача: " + label + "."}}
        MedicalTermMapping.objects.create(workspace=self.workspace, kind="diagnosis", term=label, canonical_term=label,
            icd_code="Z00.1", source_reference="SYNTHETIC CONFLICT TEST", expert_verified=True, verified_by=self.user)
        result = self.result(source=source, context=context)
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertEqual(result["applicability_status"], "requires_clarification")
        self.assertIn("diagnosis_icd_conflict", result["missing_information"][0])

    def test_unmapped_diagnosis_does_not_override_explicit_documented_code(self):
        label = "Синтетический термин без справочника"
        source = self.source + " Диагноз врача: " + label + "."
        context = {**self.context, "primary_diagnosis": {"value":label, "quote":"Диагноз врача: " + label + "."}}
        self.assertEqual(self.result(source=source, context=context)["deadline_source"], "clinical_guideline")

    def test_unknown_emergency_blocks_missing_deadline_rule(self):
        context = dict(self.context)
        del context["emergency"]
        result = self.result(context=context)
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertIn("emergency", result["missing_information"][0])

    def test_conflicting_rules_require_clarification(self):
        self.rule.pk = None
        self.rule.identifier = "TEST-CONFLICT"
        self.rule.save()
        self.assertIn("conflicting_rules", self.result()["missing_information"])

    def test_stale_document_not_applied(self):
        self.doc.current = False
        self.doc.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_nonexistent_quote_not_applied(self):
        self.rule.evidence_quote = "Придуманная цитата"
        self.rule.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_checksum_change_blocks_rule(self):
        self.doc.source_text += " изменено"
        self.doc.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_wrong_calendar_date_is_rejected(self):
        a = {**self.assignment, "quote": "Контрольная консультация через 3 дня.", "due_date": "2026-02-04", "date_quote": "через 3 дня"}
        with self.assertRaises(DomainError):
            self.result(source=self.source + a["quote"], assignment=a)

    def test_unknown_reference_event_blocks_rule(self):
        c = dict(self.context)
        del c["event"]
        self.assertIn("event", self.result(context=c)["missing_information"])

    def test_emergency_excluded(self):
        c = {**self.context, "emergency": {"value": True, "quote": "Экстренная ситуация"}}
        self.assertEqual(self.result(source=self.source + " Экстренная ситуация", context=c)["applicability_status"], "medical_review_required")

    def test_operator_cannot_approve_even_if_staff(self):
        row = self.proposal()
        operator = get_user_model().objects.create_user("operator", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=operator, role="admin")
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, operator, row.pk, "2026-03-01")

    def test_model_cannot_autoapprove(self):
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"approval_status": "approved"}, self.source)

    def test_medical_approval_requires_source_unchanged(self):
        row = self.proposal()
        row.study.conclusion += " изменён"
        row.study.save()
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, self.user, row.pk, "2026-03-01")

    def test_medical_approval_preserves_range_and_explicit_choice(self):
        row = self.proposal()
        approved = approve_deadline(self.workspace, self.user, row.pk, "2026-03-01")
        self.assertEqual(approved.result["latest_date"], "2026-03-31")
        self.assertEqual(approved_deadline_for_assignment(self.workspace, row.study, self.assignment), "2026-03-01")

    def test_selected_date_outside_range_rejected(self):
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, self.user, self.proposal().pk, "2026-04-01")

    def test_evidence_search_only_verified_current(self):
        self.assertEqual(len(search_guidelines(self.workspace, "интервал")), 1)
        self.doc.expert_verified = False
        self.doc.save()
        self.assertEqual(len(search_guidelines(self.workspace, "интервал")), 0)

    def test_clinical_context_does_not_infer_values(self):
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"stage": {"value": "тяжёлая", "quote": "Стадия стабильная."}}, self.source)
        self.assertEqual(validate_clinical_context({"icd_codes": self.context["icd_codes"]}, self.source)["icd_codes"]["value"], ["Z00.0"])

    def test_explicit_exclusion_prevents_application(self):
        self.rule.exclusions = {"stage": "стабильная"}
        self.rule.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_unknown_exclusion_fact_requires_clarification(self):
        self.rule.exclusions = {"therapy": "изменена"}
        self.rule.save()
        self.assertIn("therapy", self.result()["missing_information"])

    def test_wrong_age_category_is_not_applied(self):
        self.doc.age_category = "дети"
        self.doc.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_approval_without_selected_date_does_not_choose_range_edge(self):
        row = self.proposal()
        approve_deadline(self.workspace, self.user, row.pk)
        self.assertIsNone(approved_deadline_for_assignment(self.workspace, row.study, self.assignment))

    def test_revoked_reviewer_cannot_supply_a_deadline(self):
        row = self.proposal()
        approve_deadline(self.workspace, self.user, row.pk, "2026-03-01")
        MedicalReviewer.objects.filter(user=self.user).update(verified=False)
        self.assertIsNone(approved_deadline_for_assignment(self.workspace, row.study, self.assignment))

    def test_rule_interval_must_match_document_quote(self):
        self.rule.maximum_interval = 3
        self.rule.save()
        self.assertEqual(self.result()["deadline_source"], "unknown")

    def test_manual_import_remains_unverified_and_accepts_empty_conditions(self):
        document = {key: getattr(self.doc, key) for key in ("identifier", "version", "title", "approval_year", "current", "icd_codes", "age_category", "source_url", "section", "source_text")}
        document["identifier"] = "SYNTHETIC-IMPORT-TEST"
        rule = {key: getattr(self.rule, key) for key in ("identifier", "assignment_kind", "service_name", "diagnosis_codes", "conditions", "required_information", "exclusions", "reference_event", "minimum_interval", "maximum_interval", "unit", "evidence_quote")}
        rule["conditions"], rule["required_information"] = {}, []
        with TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic-test.json"
            path.write_text(json.dumps({"document": document, "rules": [rule]}, ensure_ascii=False), encoding="utf-8")
            call_command("import_clinical_guideline", str(path), workspace=str(self.workspace.pk), verbosity=0)
        imported = GuidelineDocument.objects.get(identifier="SYNTHETIC-IMPORT-TEST")
        self.assertFalse(imported.expert_verified)
        self.assertFalse(imported.rules.first().expert_verified)

    def test_named_event_fact_supported_with_exact_date(self):
        fact = {"event:therapy_changed": {"value": "2026-01-31", "quote": "Событие 2026-01-31."}}
        self.assertEqual(validate_clinical_context(fact, self.source), fact)

    def test_named_event_fact_does_not_infer_date(self):
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"event:therapy_changed": {"value": "2026-02-01", "quote": "Событие 2026-01-31."}}, self.source)
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"event:therapy_changed": {"value": "2026-02-31", "quote": "2026-02-31"}}, "2026-02-31")

    def test_named_condition_fact_requires_documented_scalar(self):
        fact = {"condition:stage": {"value": "стабильная", "quote": "Стадия стабильная."}}
        self.assertEqual(validate_clinical_context(fact, self.source), fact)
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"condition:stage": {"value": False, "quote": "Стадия стабильная."}}, self.source)

    def test_absence_does_not_create_false_emergency_fact(self):
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"emergency": {"value": False, "quote": "Стадия стабильная."}}, self.source)
