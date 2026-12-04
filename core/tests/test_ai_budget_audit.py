from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from core.ai_assistant import ScriptValidationError, validate_provider_draft
from core.ai_services import authorize, approve_script, create_synthetic_study, generate, reconcile_generation, usage_cost
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.llm_client import LLMError
from core.models import AIBudget, AIGeneration, Membership


@override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_SCRIPT_MODEL="mock", AI_EXTRACTION_MODEL="mock",
    AI_PROJECT_TOKEN_BUDGET=1000000, AI_DAILY_TOKEN_BUDGET=1000000,
    AI_USER_REQUEST_LIMIT=100, AI_WORKSPACE_REQUEST_LIMIT=100,
    AI_DAILY_USER_REQUEST_LIMIT=100, AI_DAILY_WORKSPACE_REQUEST_LIMIT=100,
    AI_FALLBACK_ENABLED=False, AI_RETRIES=0)
class BudgetAuditTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("audit-demo", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role="admin")
        self.study = create_synthetic_study(self.workspace, self.workspace.patients.first().pk)

    def reply(self, payload=None):
        return SimpleNamespace(payload=payload if payload is not None else {"assignments": [], "clarifications": []}, model="mock",
            prompt_tokens=30, completion_tokens=20, additional_tokens=7, usage_details={"total_tokens":57}, attempts=1)

    @override_settings(AI_FALLBACK_ENABLED=True, AI_FALLBACK_MODEL="mock")
    @patch("core.ai_services.LLMClient.generate_json")
    def test_same_model_fallback_keeps_uncertain_primary_reservation(self, transport):
        transport.side_effect = [LLMError("connection_failed"), self.reply()]
        row = generate(self.workspace, self.user, "extraction", self.study)
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.reservation_status, "held")
        self.assertGreater(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 57)

    @override_settings(AI_DAILY_TOKEN_BUDGET=1)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_daily_budget_blocks_before_transport(self, transport):
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", self.study)
        transport.assert_not_called()

    @override_settings(AI_DAILY_USER_REQUEST_LIMIT=1)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_daily_quota_counts_failed_calls_and_retry(self, transport):
        transport.side_effect = LLMError("connection_failed")
        generate(self.workspace, self.user, "extraction", self.study)
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", self.study, retry=True, request_key="retry-key-1")
        self.assertEqual(transport.call_count, 1)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_explicit_retry_reserves_again_and_deduplicates_key(self, transport):
        transport.side_effect = LLMError("connection_failed")
        first = generate(self.workspace, self.user, "extraction", self.study)
        held = AIBudget.objects.get(pk="project").reserved_tokens
        transport.side_effect = None
        transport.return_value = self.reply()
        second = generate(self.workspace, self.user, "extraction", self.study, retry=True, request_key="retry-key-2")
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(second.additional_tokens, 7)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, held)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 57)
        self.assertEqual(generate(self.workspace, self.user, "extraction", self.study, retry=True, request_key="retry-key-2").pk, second.pk)
        self.assertEqual(transport.call_count, 2)

    @override_settings(AI_INPUT_PRICE_PER_MILLION="1", AI_OUTPUT_PRICE_PER_MILLION="4", AI_ADDITIONAL_PRICE_PER_MILLION="2")
    def test_separate_pricing(self):
        self.assertEqual(usage_cost(1000000, 1000000, 1000000), Decimal("7"))

    @patch("core.ai_services.LLMClient.generate_json")
    def test_probe_needs_expense_approval_and_budget(self, transport):
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "probe", request_key="probe-key-1")
        transport.assert_not_called()
        transport.return_value = self.reply({"status":"ok"})
        row = generate(self.workspace, self.user, "probe", expenses_approved=True, request_key="probe-key-1")
        self.assertEqual(row.result["status"], "available")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 57)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_reconciliation_requires_billing_evidence_and_cannot_repeat(self, transport):
        transport.side_effect = LLMError("connection_failed")
        row = generate(self.workspace, self.user, "extraction", self.study)
        with self.assertRaises(DomainError):
            reconcile_generation(self.workspace, self.user, row.pk, input_tokens=0, output_tokens=0)
        row = reconcile_generation(self.workspace, self.user, row.pk, input_tokens=10, output_tokens=2,
            additional_tokens=3, evidence="Provider invoice TEST-1", confirmed=True)
        self.assertEqual(row.reservation_status, "reconciled")
        self.assertEqual(row.reconciled_by_id, self.user.pk)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 15)
        with self.assertRaises(DomainError):
            reconcile_generation(self.workspace, self.user, row.pk, input_tokens=10, output_tokens=2,
                additional_tokens=3, evidence="Provider invoice TEST-1", confirmed=True)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_still_running_request_cannot_be_reconciled(self, transport):
        def while_pending(*args, **kwargs):
            row = AIGeneration.objects.get(status="pending")
            with self.assertRaises(DomainError):
                reconcile_generation(self.workspace, self.user, row.pk, input_tokens=0, output_tokens=0,
                    evidence="Provider invoice TEST-2", confirmed=True)
            return self.reply()
        transport.side_effect = while_pending
        generate(self.workspace, self.user, "extraction", self.study)

    def test_expired_authorized_workspace_rejected(self):
        self.workspace.expires_at = timezone.now() - timedelta(seconds=1)
        with self.assertRaises(DomainError):
            authorize(self.workspace, self.user)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_expired_workspace_allows_billing_reconciliation_only(self, transport):
        transport.side_effect = LLMError("connection_failed")
        row = generate(self.workspace, self.user, "extraction", self.study)
        self.workspace.expires_at = timezone.now() - timedelta(seconds=1)
        self.workspace.save()
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", self.study)
        reconciled = reconcile_generation(self.workspace, self.user, row.pk, input_tokens=0, output_tokens=0,
            evidence="Verified provider billing EXP-1", confirmed=True)
        self.assertEqual(reconciled.reservation_status, "reconciled")

    def test_legacy_generation_without_source_snapshot_cannot_be_approved(self):
        from core.ai_services import review
        row = AIGeneration.objects.create(workspace=self.workspace, user=self.user, study=self.study,
            kind="extraction", fingerprint="legacy", status="validated", result={"assignments":[], "clarifications":[]})
        with self.assertRaises(DomainError):
            review(self.workspace, self.user, row.pk, [])

    @patch("core.ai_services.LLMClient.generate_json")
    def test_clinical_context_is_explicit_budgeted_and_source_bound(self, transport):
        transport.return_value = self.reply({})
        row = generate(self.workspace, self.user, "clinical_context", self.study)
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.study_id, self.study.pk)
        self.assertEqual(len(row.source_hash), 64)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 57)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_script_approval_tracks_reviewer_and_rejects_changed_context(self, transport):
        payload = {"scenario":"Повторная запись", "goal":"Согласовать время", "opening":"Здравствуйте.",
            "questions":["Удобно говорить?"], "offer":"Поможем выбрать время.", "closing":"Спасибо."}
        transport.return_value = self.reply(payload)
        route = self.workspace.routes.select_related("study", "workspace").first()
        row = generate(self.workspace, self.user, "script", route)
        self.assertEqual(row.status, "validated")
        approved = approve_script(self.workspace, self.user, row.pk)
        self.assertEqual(approved.reviewed_by_id, self.user.pk)
        self.assertFalse(approved.result["review_required"])
        route.attention_reason = "overdue"
        route.save()
        with self.assertRaises(DomainError):
            approve_script(self.workspace, self.user, row.pk)

    def test_unsupported_medical_assertion_rejected(self):
        payload = {"scenario":"Звонок", "goal":"Согласовать время", "opening":"У вас обнаружен диабет.",
            "questions":["Удобно говорить?"], "offer":"Поможем выбрать время.", "closing":"Спасибо."}
        with self.assertRaises(ScriptValidationError):
            validate_provider_draft(payload)
