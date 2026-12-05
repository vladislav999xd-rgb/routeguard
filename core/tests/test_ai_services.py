import hashlib
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase, override_settings

from core.ai_services import authorize, create_synthetic_study, generate, review, extraction_source_hash
from core.demo import create_qa_demo_workspace
from core.exceptions import DomainError
from core.llm_client import LLMError
from core.llm_client import CLOUDRU_MODEL, CLOUDRU_OBSERVED_MODEL
from core.models import AIBudget, AIGeneration, AIWorkspaceSettings, Membership, Route, Service, Workspace


@override_settings(AI_ENABLED=True, AI_MODEL="mock-model", AI_EXTRACTION_MODEL="mock-model",
                   AI_SCRIPT_MODEL="mock-model", AI_PROJECT_TOKEN_BUDGET=1000000,
                   AI_WORKSPACE_REQUEST_LIMIT=50, AI_USER_REQUEST_LIMIT=20,
                   AI_TOKEN_PRICE_PER_MILLION="1", AI_FALLBACK_ENABLED=False, AI_RETRIES=0)
class AIServicesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_qa_demo_workspace()
        cls.user = get_user_model().objects.create_user("ai-demonstrator", is_staff=True)
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.ADMIN)
        cls.patient = cls.workspace.patients.first()

    def study(self):
        return create_synthetic_study(self.workspace, self.patient.pk)

    def result(self, payload=None):
        return SimpleNamespace(payload=payload or {"assignments": [], "clarifications": []},
                               model="mock-model", prompt_tokens=30, completion_tokens=20, attempts=1)

    def test_guest_and_persistent_workspace_rejected(self):
        with self.assertRaises(DomainError):
            authorize(self.workspace, AnonymousUser())
        persistent = Workspace.objects.create(name="Production", kind=Workspace.Kind.PERSISTENT)
        Membership.objects.create(workspace=persistent, user=self.user, role=Membership.Role.ADMIN)
        with self.assertRaises(DomainError):
            authorize(persistent, self.user)

    def test_staff_requires_workspace_admin_membership(self):
        outsider = get_user_model().objects.create_user("outsider", is_staff=True)
        with self.assertRaises(DomainError):
            authorize(self.workspace, outsider)

    @override_settings(AI_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_disabled_never_calls_model(self, provider):
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", self.study())
        provider.assert_not_called()
        self.assertFalse(AIGeneration.objects.exists())

    @patch("core.ai_services.LLMClient.generate_json")
    def test_cache_prevents_repeat_and_settles_usage(self, provider):
        provider.return_value = self.result()
        study = self.study()
        first = generate(self.workspace, self.user, "extraction", study)
        second = generate(self.workspace, self.user, "extraction", study)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(first.status, "validated")
        budget = AIBudget.objects.get(pk="project")
        self.assertEqual(budget.used_tokens, 50)
        self.assertEqual(budget.reserved_tokens, 0)
        self.assertFalse(Route.objects.filter(study=study).exists())

    @patch("core.ai_services.LLMClient.generate_json")
    def test_invalid_assignment_structure_records_safe_reason_and_actual_usage(self, provider):
        provider.return_value = self.result({"unexpected": []})
        row = generate(self.workspace, self.user, "extraction", self.study())
        self.assertEqual(row.status, "rejected")
        self.assertEqual(row.error_code, "invalid_extraction")
        self.assertEqual(row.usage_details["validation_issue"], "Unexpected response fields.")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 50)
        from core.ai_views import generation_payload
        self.assertEqual(generation_payload(row)["validation_issue"], "Unexpected response fields.")

    @patch("core.ai_services.LLMClient.generate_json")
    def test_unverified_assignment_is_visible_but_cannot_be_confirmed(self, provider):
        provider.return_value = self.result({"assignments": [{
            "id": "a1", "title": "Неизвестная услуга", "kind": "examination",
            "service_id": None, "quote": "Несуществующее назначение.",
            "due_date": None, "date_quote": None, "depends_on": [],
            "dependency_quote": None, "condition": None,
        }], "clarifications": []})
        row = generate(self.workspace, self.user, "extraction", self.study())
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.result["assignments"], [])
        self.assertEqual(row.result["rejected_assignments"][0]["id"], "a1")
        with self.assertRaises(DomainError):
            review(self.workspace, self.user, row.pk, [])
        self.assertFalse(Route.objects.filter(study=row.study).exists())

    @override_settings(AI_PROJECT_TOKEN_BUDGET=1000)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_budget_rejects_before_network(self, provider):
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", self.study())
        provider.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_failure_retains_reservation_and_is_cached(self, provider):
        provider.side_effect = LLMError("connection_failed")
        study = self.study()
        first = generate(self.workspace, self.user, "extraction", study)
        self.assertEqual(first.status, "rejected")
        self.assertEqual(first.error_code, "connection_failed")
        self.assertGreater(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        self.assertEqual(generate(self.workspace, self.user, "extraction", study).pk, first.pk)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_probe_persists_safe_mismatch_metadata_without_releasing_reserve(self, provider):
        provider.side_effect = LLMError("unexpected_model", {
            "requested_model": "mock-model", "returned_model": None, "http_status": 200,
            "finish_reason": "stop", "usage": {"total_tokens": 224},
            "request_id": "chatcmpl-test", "duration_ms": 1234, "json_valid": True})
        row = generate(self.workspace, self.user, "probe", expenses_approved=True,
                       request_key="synthetic-test-request-key")
        self.assertEqual(row.status, "rejected")
        self.assertEqual(row.error_code, "unexpected_model")
        self.assertEqual(row.usage_details["provider_diagnostic"]["usage"], {"total_tokens": 224})
        self.assertEqual(row.reservation_status, "held")
        self.assertGreater(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        provider.assert_called_once()

    @override_settings(AI_PROVIDER="cloudru", AI_MODEL=CLOUDRU_MODEL, AI_SCRIPT_MODEL=CLOUDRU_MODEL,
                       AI_RETRIES=0, AI_FALLBACK_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_normal_synthetic_lab_records_both_models_and_settles_valid_usage(self, provider):
        from core.ai_lab import script_scenarios
        from types import SimpleNamespace
        case = script_scenarios()[0]
        provider.return_value = SimpleNamespace(payload={"scenario":"Связь", "goal":"Помочь с записью",
            "opening":"Здравствуйте.", "questions":["Удобно говорить?"], "offer":"Поможем выбрать время.",
            "closing":"Спасибо."}, prompt_tokens=30, completion_tokens=20, additional_tokens=0,
            usage_details={"total_tokens":50}, model=CLOUDRU_MODEL, returned_model=CLOUDRU_OBSERVED_MODEL,
            diagnostic={"requested_model":CLOUDRU_MODEL,"returned_model":CLOUDRU_OBSERVED_MODEL}, attempts=1)
        row = generate(self.workspace, self.user, "lab_script", SimpleNamespace(pk=case["id"]))
        self.assertEqual(row.status, "validated")
        self.assertEqual((row.model, row.returned_model), (CLOUDRU_MODEL, CLOUDRU_OBSERVED_MODEL))
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 50)
        from core.ai_views import generation_payload
        payload = generation_payload(row)
        self.assertEqual(payload["model"], CLOUDRU_MODEL)
        self.assertEqual(payload["returned_model"], CLOUDRU_OBSERVED_MODEL)
        self.assertIn("не подтверждено провайдером", payload["model_identity_warning"])

    @override_settings(AI_PROVIDER="cloudru", AI_MODEL=CLOUDRU_MODEL,
                       AI_RETRIES=0, AI_FALLBACK_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_normal_probe_accepts_valid_mismatched_response_model(self, provider):
        from types import SimpleNamespace
        provider.return_value = SimpleNamespace(payload={"status": "ok"}, prompt_tokens=49,
            completion_tokens=172, additional_tokens=0, usage_details={"total_tokens":221},
            model=CLOUDRU_MODEL, returned_model=CLOUDRU_OBSERVED_MODEL,
            diagnostic={"requested_model":CLOUDRU_MODEL,"returned_model":CLOUDRU_OBSERVED_MODEL}, attempts=1)
        row = generate(self.workspace, self.user, "probe", expenses_approved=True,
            request_key="synthetic-test-key")
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 221)

    @override_settings(AI_ALLOWED_MODELS=("mock-model", "Qwen/server-approved"))
    @patch("core.ai_services.LLMClient.generate_json")
    def test_workspace_model_selection_applies_to_analysis_and_probe(self, provider):
        AIWorkspaceSettings.objects.create(workspace=self.workspace, extraction_model="Qwen/server-approved")
        provider.return_value = SimpleNamespace(payload={"status": "ok"}, prompt_tokens=4,
            completion_tokens=2, additional_tokens=0, usage_details={}, model="Qwen/server-approved",
            returned_model="provider/internal-qwen", attempts=1)
        row = generate(self.workspace, self.user, "probe", expenses_approved=True,
            request_key="model-choice-probe")
        self.assertEqual(row.model, "Qwen/server-approved")
        self.assertEqual(provider.call_args.kwargs["model"], "Qwen/server-approved")

    @override_settings(AI_ALLOWED_MODELS=("mock-model",))
    @patch("core.ai_services.LLMClient.generate_json")
    def test_removed_workspace_model_is_rejected_before_budget_reservation(self, provider):
        AIWorkspaceSettings.objects.create(workspace=self.workspace, extraction_model="Qwen/removed")
        with self.assertRaisesRegex(DomainError, "больше не разрешена"):
            generate(self.workspace, self.user, "extraction", self.study())
        self.assertFalse(AIGeneration.objects.exists())
        provider.assert_not_called()

    def test_experimental_extraction_cannot_be_confirmed_as_route(self):
        study = self.study()
        row = AIGeneration.objects.create(workspace=self.workspace, user=self.user, kind="extraction",
            study=study, fingerprint="lab-only-test", status="validated", prompt_version="v2-lab-alias",
            model=CLOUDRU_MODEL, returned_model=CLOUDRU_OBSERVED_MODEL)
        with self.assertRaisesRegex(DomainError, "только в лаборатории"):
            review(self.workspace, self.user, row.pk, [])
        self.assertFalse(Route.objects.filter(study=study).exists())

    @patch("core.ai_services.LLMClient.generate_json")
    def test_pending_generation_prevents_reentrant_request(self, provider):
        study = self.study()
        seen = []
        def reenter(*args, **kwargs):
            pending = generate(self.workspace, self.user, "extraction", study)
            seen.append(pending.status)
            self.assertGreater(AIBudget.objects.get(pk="project").reserved_tokens, 0)
            return self.result()
        provider.side_effect = reenter
        generate(self.workspace, self.user, "extraction", study)
        self.assertEqual(seen, ["pending"])
        self.assertEqual(provider.call_count, 1)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_changed_builtin_source_rejected_before_network(self, provider):
        study = self.study()
        study.conclusion += " altered text"
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", study)
        provider.assert_not_called()

    def test_cross_workspace_study_not_accessible(self):
        other = Workspace.objects.create(name="Other", kind=Workspace.Kind.DEMO)
        with self.assertRaises(DomainError):
            create_synthetic_study(other, self.patient.pk)

    @override_settings(AI_USER_REQUEST_LIMIT=1)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_user_limit_counts_failed_requests(self, provider):
        provider.side_effect = LLMError("connection_failed")
        study = self.study()
        generate(self.workspace, self.user, "extraction", study)
        # A distinct source needs its own request and cannot bypass the quota.
        other_patient = self.workspace.patients.exclude(pk=self.patient.pk).first()
        other_study = create_synthetic_study(self.workspace, other_patient.pk)
        with self.assertRaises(DomainError):
            generate(self.workspace, self.user, "extraction", other_study)
        self.assertEqual(provider.call_count, 1)

    def test_review_creates_only_draft_and_preserves_parallel_steps(self):
        study = create_synthetic_study(self.workspace, self.patient.pk, "with_dates")
        names = ["Консультация по результатам", "Контрольное исследование"]
        items = []
        for i, (name, quote, due_date, date_quote) in enumerate(zip(names,
                ("Консультация по результатам через 3 дня.", "Контрольное исследование 15.12.2026."),
                ("2026-12-07", "2026-12-15"), ("через 3 дня", "15.12.2026")), 1):
            items.append({"id": str(i), "title": name, "kind": "follow_up" if i == 1 else "examination",
                          "service_id": Service.objects.get(workspace=self.workspace, name=name).pk,
                          "quote": quote, "due_date": due_date, "date_quote": date_quote,
                          "depends_on": [], "dependency_quote": None, "condition": None})
        AIGeneration.objects.create(workspace=self.workspace, user=self.user, study=study,
            kind="clinical_context", fingerprint="c" * 64, status="validated",
            source_hash=hashlib.sha256(study.conclusion.encode()).hexdigest(),
            result={"emergency": {"value": False, "quote": "Экстренных состояний нет."}})
        generation = AIGeneration.objects.create(workspace=self.workspace, user=self.user,
            study=study, kind="extraction", fingerprint="a" * 64, status="validated",
            result={"assignments": items, "clarifications": []}, source_hash=extraction_source_hash(study))
        route = review(self.workspace, self.user, generation.pk, items)
        self.assertEqual(route.status, Route.Status.DRAFT)
        self.assertEqual([s.predecessor_sequences for s in route.steps.all()], [[], []])
        self.assertEqual(review(self.workspace, self.user, generation.pk, items).pk, route.pk)
        other = Workspace.objects.create(name="Other", kind=Workspace.Kind.DEMO)
        Membership.objects.create(workspace=other, user=self.user, role=Membership.Role.ADMIN)
        with self.assertRaises(DomainError):
            review(other, self.user, generation.pk, items)
