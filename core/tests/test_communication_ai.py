"""Synthetic-only, budgeted organisational AI calls with no patient identifiers."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from core.ai_services import (approve_communication_script, communication_script_payload,
    generate_communication_script)
from core.communication_ai import (build_communication_context, communication_context_hash,
    validate_communication_draft)
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.llm_client import LLMError
from core.models import AIBudget, AIGeneration, AppointmentFeedEvent, Membership, Patient, Route, Workspace


def safe_reply():
    return {"scenario": "Уточнение записи", "goal": "Согласовать следующий шаг",
        "opening": "Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
        "questions": ["Подскажите, удобно ли сейчас обсудить следующий организационный шаг?"],
        "offer": "Я проверю доступные варианты и предложу время для согласования.",
        "closing": "Спасибо за ответ. Я зафиксирую согласованное действие."}


@override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_SCRIPT_MODEL="mock",
    AI_ALLOWED_MODELS=("mock",), AI_PROJECT_TOKEN_BUDGET=1000000, AI_DAILY_TOKEN_BUDGET=1000000,
    AI_USER_REQUEST_LIMIT=100, AI_WORKSPACE_REQUEST_LIMIT=100,
    AI_DAILY_USER_REQUEST_LIMIT=100, AI_DAILY_WORKSPACE_REQUEST_LIMIT=100,
    AI_FALLBACK_ENABLED=True, AI_RETRIES=2)
class CommunicationAITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("organisational-ai-front-desk")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        cls.route = Route.objects.filter(workspace=cls.workspace).select_related("study", "patient").first()

    def result(self, payload=None):
        return SimpleNamespace(payload=payload or safe_reply(), model="mock", returned_model="mock",
            prompt_tokens=30, completion_tokens=20, additional_tokens=3,
            usage_details={"total_tokens": 53}, attempts=1)

    def test_context_is_allowlisted_and_excludes_patient_and_medical_text(self):
        self.route.patient.full_name = "СЕКРЕТНЫЙ ПАЦИЕНТ"
        self.route.patient.save()
        self.route.study.conclusion = "СЕКРЕТНЫЙ ДИАГНОЗ"
        self.route.study.save(update_fields=["conclusion"])
        context = build_communication_context(self.route, "callback")
        raw = json.dumps(context, ensure_ascii=False)
        self.assertNotIn("СЕКРЕТНЫЙ", raw)
        self.assertNotIn("patient_id", raw)
        self.assertNotIn("full_name", raw)
        self.assertNotIn("note", raw)
        self.assertNotIn("doctor_name", raw)
        self.assertEqual(context["response_code"], "callback")

    def test_validator_rejects_unconfirmed_date_medical_claim_and_premature_detail(self):
        context = {"next_step": None, "available_slots": []}
        self.assertEqual(validate_communication_draft(safe_reply(), context)["scenario"], "Уточнение записи")
        for field, text in (("offer", "Вы записаны на 25 декабря."),
                            ("questions", ["Пожалуйста, измеряйте давление ежедневно."]),
                            ("offer", "Я записала вас на 25 декабря."),
                            ("offer", "Мы перенесли ваш приём на 25 декабря."),
                            ("questions", ["Анна, вам удобно сейчас говорить?"]),
                            ("offer", "Вам нужно изменить лечение."),
                            ("opening", "Здравствуйте! Вы были на приёме 25 декабря. Подтвердите личность."),
                            ("offer", "Врач Иванов назначил вам лечение."),
                            ("opening", "Здравствуйте, Анна! Подтвердите вашу личность."),
                            ("offer", "Повторный шаг нужен через две недели.")):
            with self.subTest(field=field, text=text):
                draft = safe_reply()
                draft[field] = text
                with self.assertRaises(ValueError):
                    validate_communication_draft(draft, context)

    def test_documented_date_can_be_mentioned_only_after_identity_check(self):
        context = {"next_step": {"due_date": "2026-12-23"}, "available_slots": []}
        draft = safe_reply()
        draft["questions"] = ["Согласуем организационный шаг до 23 декабря?"]
        self.assertEqual(validate_communication_draft(draft, context)["questions"], draft["questions"])
        draft["opening"] = "Здравствуйте! До 23 декабря нужен следующий шаг. Подтвердите личность."
        with self.assertRaises(ValueError):
            validate_communication_draft(draft, context)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_synthetic_booking_event_invalidates_existing_script(self, transport):
        transport.return_value = self.result()
        route = Route.objects.filter(workspace=self.workspace, status=Route.Status.ACTIVE,
                                     steps__status="pending").distinct().first()
        self.assertIsNotNone(route)
        row = generate_communication_script(self.workspace, self.user, route.pk)
        old_hash = row.source_hash
        step = route.steps.filter(status="pending").first()
        AppointmentFeedEvent.objects.create(
            workspace=self.workspace, event_uid="synthetic-script-stale", appointment_uid="synthetic-booking",
            patient=route.patient, step=step, service=step.service,
            starts_at=self.workspace.reference_now() + timedelta(days=1),
            state=AppointmentFeedEvent.State.SCHEDULED,
            booking_actor=AppointmentFeedEvent.BookingActor.DOCTOR,
            observed_at=timezone.now(),
        )
        self.assertNotEqual(communication_context_hash(route), old_hash)
        context = build_communication_context(route)
        self.assertTrue(any(item["source"] == "synthetic" or item["state"] == "ambiguous"
                            for item in context["appointment_reconciliation"]))
        with self.assertRaises(DomainError) as error:
            approve_communication_script(self.workspace, self.user, row.pk,
                                         expected_hash=old_hash, confirmed=True)
        self.assertEqual(error.exception.status_code, 409)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_explicit_generation_uses_budget_one_attempt_and_safe_payload(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.result["source"], "provider_draft")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 53)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        system, context = transport.call_args.args[:2]
        self.assertIn("подтвердить личность", system)
        self.assertNotIn(self.route.patient.full_name, json.dumps(context, ensure_ascii=False))
        self.assertNotIn(self.route.study.conclusion, json.dumps(context, ensure_ascii=False))
        self.assertEqual(transport.call_args.kwargs["max_attempts"], 1)
        payload = communication_script_payload(row, self.route)
        self.assertFalse(payload["stale"])
        self.assertTrue(payload["review_required"])
        self.assertNotIn("patient", payload)
        approved = approve_communication_script(self.workspace, self.user, row.pk,
            expected_hash=payload["context_hash"], confirmed=True)
        self.assertIsNotNone(approved.reviewed_at)
        self.assertFalse(communication_script_payload(approved, self.route)["review_required"])
        self.assertEqual(generate_communication_script(self.workspace, self.user, self.route.pk).pk, row.pk)
        self.assertEqual(transport.call_count, 1)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_changed_route_blocks_approval_and_marks_draft_stale(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        old_hash = row.source_hash
        self.route.attention_reason = Route.Attention.MISSED
        self.route.save(update_fields=["attention_reason"])
        self.assertNotEqual(communication_context_hash(self.route), old_hash)
        self.assertTrue(communication_script_payload(row, self.route)["stale"])
        with self.assertRaises(DomainError) as error:
            approve_communication_script(self.workspace, self.user, row.pk,
                expected_hash=old_hash, confirmed=True)
        self.assertEqual(error.exception.status_code, 409)
        row.refresh_from_db()
        self.assertIsNone(row.reviewed_at)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_invalid_provider_draft_is_labeled_template_with_known_usage(self, transport):
        invalid = safe_reply()
        invalid["offer"] = "Вы записаны на завтра."
        transport.return_value = self.result(invalid)
        row = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="no_suitable_time")
        self.assertEqual(row.status, "rejected")
        self.assertEqual(row.error_code, "invalid_communication_script")
        self.assertEqual(row.result["source"], "template")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 53)
        self.assertNotIn("завтра", str(row.result))

    @patch("core.ai_services.LLMClient.generate_json")
    def test_wrong_role_and_changed_synthetic_source_never_call_provider(self, transport):
        other_user = get_user_model().objects.create_user("organisational-ai-other")
        Membership.objects.create(workspace=self.workspace, user=other_user, role=Membership.Role.ADMIN)
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, other_user, self.route.pk)
        self.route.study.conclusion += " изменено"
        self.route.study.save(update_fields=["conclusion"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_contact_consent_and_no_calls_restriction_block_generation(self, transport):
        patient = self.route.patient
        patient.contact_allowed = False
        patient.save(update_fields=["contact_allowed"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        patient.contact_allowed = True
        patient.communication_restriction = Patient.CommunicationRestriction.NO_CALLS
        patient.save(update_fields=["contact_allowed", "communication_restriction"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_persistent_space_is_blocked_even_for_copied_synthetic_conclusion(self, transport):
        self.workspace.kind = Workspace.Kind.PERSISTENT
        self.workspace.save(update_fields=["kind"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @override_settings(AI_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_disabled_ai_never_calls_provider_or_reserves_budget(self, transport):
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @override_settings(AI_DAILY_TOKEN_BUDGET=1)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_daily_budget_blocks_before_transport(self, transport):
        with self.assertRaises(DomainError) as error:
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertEqual(error.exception.status_code, 429)
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_transport_failure_holds_reserve_and_explicit_retry_never_falls_back(self, transport):
        transport.side_effect = LLMError("connection_failed")
        failed = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="callback")
        self.assertEqual(failed.status, "rejected")
        self.assertEqual(failed.result["source"], "template")
        self.assertEqual(failed.reservation_status, "held")
        held = AIBudget.objects.get(pk="project").reserved_tokens
        self.assertGreater(held, 0)
        transport.side_effect = None
        transport.return_value = self.result()
        retried = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="callback", request_key="manual_retry_1")
        self.assertEqual(retried.status, "validated")
        self.assertNotEqual(retried.pk, failed.pk)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, held)
        self.assertEqual(transport.call_count, 2)
