from django.test import SimpleTestCase
from core.ai_lab import scenarios, normalize_service, script_scenarios, evaluate_script
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from core.demo import create_demo_workspace
from core.models import Membership, AIBudget
from core.ai_services import generate
from types import SimpleNamespace
from unittest.mock import patch
from django.core.management import call_command
from io import StringIO


class LabTests(SimpleTestCase):
    def test_control_has_no_source_duplicates(self):
        cases = scenarios()
        self.assertGreaterEqual(len(cases), 100)
        development = {" ".join(c["source"].casefold().split()) for c in cases if c["split"] == "development"}
        control = {" ".join(c["source"].casefold().split()) for c in cases if c["split"] == "control"}
        self.assertTrue(control)
        self.assertFalse(development & control)
        self.assertEqual(len(cases), len(development | control))

    def test_normalization_and_script_fixture_dimensions(self):
        self.assertEqual(normalize_service("ОАК"), normalize_service("Общий анализ крови"))
        self.assertGreater(len(script_scenarios()), 30)
        self.assertFalse(evaluate_script({"opening": "Назначьте препарат"})["valid"])


class ScriptExperimentTests(TestCase):
    @override_settings(AI_ENABLED=False, AI_MODEL="mock")
    @patch("core.ai_services.LLMClient.generate_json")
    def test_comparison_estimates_all_domains_without_network(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("estimate", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        for kind in ("extraction", "script", "clinical_context"):
            output = StringIO()
            call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username, models=["mock"], kind=kind, split="control", stdout=output)
            self.assertIn('"execute": false', output.getvalue())
        transport.assert_not_called()
        self.assertFalse(workspace.ai_generations.exists())

    @override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_SCRIPT_MODEL="mock", AI_DAILY_TOKEN_BUDGET=1000000, AI_PROJECT_TOKEN_BUDGET=1000000)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_server_owned_script_contexts_use_shared_budget_and_cache(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("lab", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        transport.return_value = SimpleNamespace(payload={"scenario":"Связь", "goal":"Помочь с записью", "opening":"Здравствуйте.", "questions":["Удобно говорить?"], "offer":"Поможем выбрать время.", "closing":"Спасибо."}, prompt_tokens=30, completion_tokens=20, additional_tokens=0, usage_details={}, model="mock", attempts=1)
        obj = SimpleNamespace(pk=script_scenarios()[0]["id"])
        row = generate(workspace, user, "lab_script", obj)
        self.assertEqual(row.status, "validated")
        self.assertIsNone(row.route_id)
        self.assertEqual(generate(workspace, user, "lab_script", obj).pk, row.pk)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 50)
