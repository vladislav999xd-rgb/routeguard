"""Conservative selection when several verified synthetic rules might apply."""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from core.clinical_deadlines import (
    approved_deadline_for_assignment, approve_deadline, checksum, determine_deadline,
    revise_clinical_deadline, search_guidelines,
)
from core.clinical_models import ClinicalDeadlineProposal, ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import Appointment, AuditEvent, Membership, Route, RouteStep


class CompetingRuleTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        reviewer = get_user_model().objects.create_user("rule-conflict-reviewer")
        MedicalReviewer.objects.create(
            workspace=self.workspace, user=reviewer, verified=True,
            verification_reference="SYNTHETIC QUALIFICATION TEST",
        )
        self.reviewer = reviewer
        self.source = (
            "СИНТЕТИЧЕСКИЙ СЛУЧАЙ. Коды Z00.0 и Z00.1. Взрослый. "
            "Событие 2026-01-31. Контрольная консультация. Стадия стабильная. "
            "Экстренных состояний нет."
        )
        self.context = {
            "icd_codes": {"value": ["Z00.0", "Z00.1"], "quote": "Коды Z00.0 и Z00.1."},
            "age_category": {"value": "Взрослый", "quote": "Взрослый."},
            "event": {"value": "2026-01-31", "quote": "Событие 2026-01-31."},
            "stage": {"value": "стабильная", "quote": "Стадия стабильная."},
            "emergency": {"value": False, "quote": "Экстренных состояний нет."},
        }
        self.assignment = {
            "id": "follow-up", "title": "Контрольная консультация", "kind": "consultation",
            "quote": "Контрольная консультация.", "due_date": None,
        }
        self.first = self._rule("FIRST", "Z00.0", 1, 2)

    def _rule(self, name, code, lower, upper, *, conditions=None, exclusions=None):
        quote = f"Учебный интервал {lower}–{upper} месяца после события."
        text = f"ТЕСТОВАЯ ФИКСТУРА, НЕ ОФИЦИАЛЬНАЯ КР. {quote}"
        doc = GuidelineDocument.objects.create(
            workspace=self.workspace, identifier=f"SYNTHETIC-{name}", version="test-1",
            title="Синтетическое контрольное правило", approval_year=2026,
            current=True, full_section=True, icd_codes=[code], age_category="Взрослый",
            source_url="https://cr.minzdrav.gov.ru/", section="synthetic-test",
            source_text=text, checksum=checksum(text), expert_verified=True,
            verified_by=self.reviewer,
        )
        return ClinicalDeadlineRule.objects.create(
            workspace=self.workspace, guideline=doc, identifier=f"TEST-{name}",
            assignment_kind="consultation", service_name="Контрольная консультация",
            diagnosis_codes=[code], conditions=conditions or {}, exclusions=exclusions or {},
            required_information=[], reference_event="event", minimum_interval=lower,
            maximum_interval=upper, unit="months", evidence_quote=quote,
            expert_verified=True, verified_by=self.reviewer,
        )

    def _result(self, context=None):
        return determine_deadline(
            self.workspace, self.source, date(2026, 1, 31), self.assignment,
            self.context if context is None else context,
        )[0]

    def test_complete_rule_does_not_override_potential_rule_missing_condition(self):
        self._rule("SECOND", "Z00.0", 2, 3, conditions={"therapy": "изменена"})
        result = self._result()
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertIn("therapy", result["missing_information"])

    def test_comorbid_code_with_unknown_exclusion_requires_clarification(self):
        self._rule("COMORBID", "Z00.1", 3, 4, exclusions={"condition:therapy": "противопоказана"})
        result = self._result()
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertIn("condition:therapy", result["missing_information"])

    def test_known_mismatch_eliminates_competing_rule(self):
        self._rule("MISMATCH", "Z00.1", 3, 4, conditions={"stage": "острая", "therapy": "изменена"})
        result = self._result()
        self.assertEqual(result["deadline_source"], "clinical_guideline")
        self.assertEqual(result["guideline_id"], self.first.guideline.identifier)

    def test_two_applicable_rules_require_review_without_compromise(self):
        self._rule("SECOND", "Z00.1", 3, 4)
        result = self._result()
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertIsNone(result["earliest_date"])
        self.assertIn("conflicting_rules", result["missing_information"])

    def test_deactivated_version_cannot_create_conflict(self):
        old = self._rule("OLD", "Z00.1", 3, 4)
        old.guideline.current = False
        old.guideline.save(update_fields=["current"])
        result = self._result()
        self.assertEqual(result["guideline_id"], self.first.guideline.identifier)

    def test_uncapped_retrieval_for_safety_decisions(self):
        for number in range(21):
            self._rule(f"ADDITIONAL-{number}", "Z00.0", 1, 2)
        self.assertEqual(len(search_guidelines(self.workspace, "Контрольная", ["Z00.0"])), 20)
        self.assertEqual(len(search_guidelines(self.workspace, "Контрольная", ["Z00.0"], limit=None)), 22)
        self.assertIn("conflicting_rules", self._result()["missing_information"])

    def _active_proposal(self):
        study = self.workspace.studies.first()
        study.conclusion = self.source
        study.study_date = date(2026, 1, 31)
        study.save(update_fields=["conclusion", "study_date"])
        route = study.routes.first()
        route.status = Route.Status.DRAFT
        route.save(update_fields=["status"])
        step = route.steps.first()
        Appointment.objects.filter(workspace=self.workspace, step=step).update(status=Appointment.Status.CANCELLED)
        step.status = RouteStep.Status.PENDING
        step.save(update_fields=["status"])
        row = ClinicalDeadlineProposal.objects.create(
            workspace=self.workspace, study=study, step=step,
            assignment_id=self.assignment["id"], source_hash=checksum(self.source),
            assignment=self.assignment, clinical_context=self.context, rule=self.first,
            result=self._result(),
        )
        approve_deadline(self.workspace, self.reviewer, row.pk, "2026-03-01")
        route.status = Route.Status.ACTIVE
        route.save(update_fields=["status"])
        step.refresh_from_db()
        return row, route, step

    def test_medical_revision_preserves_history_and_updates_active_step(self):
        original, route, step = self._active_proposal()
        self.assertEqual(step.due_date.isoformat(), "2026-03-01")
        self.assertEqual(approved_deadline_for_assignment(self.workspace, original.study, self.assignment), "2026-03-01")
        revised = revise_clinical_deadline(
            self.workspace, self.reviewer, original.pk, "2026-03-10",
            "Синтетическое медицинское согласование даты",
        )
        original.refresh_from_db()
        step.refresh_from_db()
        route.refresh_from_db()
        self.assertEqual(original.result["selected_date"], "2026-03-01")
        self.assertEqual(revised.result["supersedes"], original.pk)
        self.assertEqual(revised.result["previous_selected_date"], "2026-03-01")
        self.assertEqual(step.due_date.isoformat(), "2026-03-10")
        self.assertEqual(route.due_date, max(route.steps.values_list("due_date", flat=True)))
        self.assertEqual(approved_deadline_for_assignment(self.workspace, original.study, self.assignment), "2026-03-10")
        self.assertTrue(AuditEvent.objects.filter(route=route, event_type="clinical_deadline_revised").exists())
        with self.assertRaises(DomainError):
            revise_clinical_deadline(self.workspace, self.reviewer, original.pk, "2026-03-11", "Повторная попытка")

    def test_operator_cannot_revise_active_clinical_deadline(self):
        original, _, _ = self._active_proposal()
        operator = get_user_model().objects.create_user("rule-operator", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=operator, role="admin")
        with self.assertRaises(DomainError):
            revise_clinical_deadline(self.workspace, operator, original.pk, "2026-03-10", "Нет полномочий")

    def test_revision_requires_reason_and_date_inside_interval(self):
        original, _, step = self._active_proposal()
        for selected, reason in (("2026-04-01", "Слишком поздно"), ("2026-02-20", "Слишком рано"),
                                 ("2026-03-10", "")):
            with self.assertRaises(DomainError):
                revise_clinical_deadline(self.workspace, self.reviewer, original.pk, selected, reason)
        step.refresh_from_db()
        self.assertEqual(step.due_date.isoformat(), "2026-03-01")

    def test_revision_rejects_scheduled_appointment(self):
        original, _, step = self._active_proposal()
        slot = self.workspace.slots.filter(service=step.service).first()
        Appointment.objects.create(workspace=self.workspace, step=step, slot=slot)
        with self.assertRaises(DomainError):
            revise_clinical_deadline(self.workspace, self.reviewer, original.pk, "2026-03-10", "Сначала отменить запись")

    def test_revision_rejects_deactivated_guideline(self):
        original, _, _ = self._active_proposal()
        self.first.guideline.current = False
        self.first.guideline.save(update_fields=["current"])
        with self.assertRaises(DomainError):
            revise_clinical_deadline(self.workspace, self.reviewer, original.pk, "2026-03-10", "Источник недействителен")

    def test_existing_medical_decision_cannot_be_overwritten(self):
        original, _, _ = self._active_proposal()
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, self.reviewer, original.pk, "2026-03-10")
        original.refresh_from_db()
        self.assertEqual(original.result["selected_date"], "2026-03-01")

    def test_unknown_emergency_with_physician_date_cannot_be_medically_approved_as_routine(self):
        source = self.source.replace("Экстренных состояний нет.", "") + " Контрольная консультация через 3 дня."
        assignment = {**self.assignment, "quote": "Контрольная консультация через 3 дня.",
                      "due_date": "2026-02-03", "date_quote": "через 3 дня"}
        context = {key: value for key, value in self.context.items() if key != "emergency"}
        study = self.workspace.studies.first()
        study.conclusion = source
        study.study_date = date(2026, 1, 31)
        study.save(update_fields=["conclusion", "study_date"])
        result = determine_deadline(self.workspace, source, study.study_date, assignment, context)[0]
        self.assertEqual(result["applicability_status"], "requires_clarification")
        proposal = ClinicalDeadlineProposal.objects.create(
            workspace=self.workspace, study=study, assignment_id=assignment["id"],
            source_hash=checksum(source), assignment=assignment, clinical_context=context, result=result,
        )
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, self.reviewer, proposal.pk, "2026-02-03")
