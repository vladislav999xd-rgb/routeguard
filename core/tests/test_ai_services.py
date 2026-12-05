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
from core.models import AIBudget, AIGeneration, Membership, Route, Service, Workspace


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
        self.assertEqual(provider.call_count, 1)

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
