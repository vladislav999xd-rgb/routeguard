from django.test import SimpleTestCase
from core.ai_lab import scenarios, normalize_service, script_scenarios, evaluate_script, clinical_scenarios, evaluate_clinical_context, showcase_scenarios, evaluate_showcase_result
from core.ai_extraction import validate_clinical_context
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from core.demo import create_demo_workspace
from core.models import Membership, AIBudget
from core.ai_services import generate
from types import SimpleNamespace
from unittest.mock import patch
from django.core.management import call_command, CommandError
from io import StringIO
from tempfile import TemporaryDirectory
from pathlib import Path
import json
from copy import deepcopy


class LabTests(SimpleTestCase):
    def test_showcase_gold_has_twelve_distinct_fixed_cases_and_valid_clinical_quotes(self):
        cases = showcase_scenarios()
        self.assertEqual([case["id"] for case in cases], [f"SHOW-{i:02}" for i in range(1, 13)])
        self.assertEqual([case["kind"] for case in cases].count("extraction"), 8)
        self.assertEqual([case["kind"] for case in cases].count("clinical_context"), 3)
        self.assertEqual(cases[-1]["kind"], "script")
        self.assertEqual(len({case.get("source", case["id"]) for case in cases}), 12)
        for case in cases:
            if case["kind"] == "clinical_context":
                validate_clinical_context(case["expected_context"], case["source"])
            if case["kind"] == "extraction":
                for item in case["expected"]["assignments"]:
                    self.assertIn(item["quote"], case["source"])
        self.assertEqual(cases[10]["expected_context"]["emergency"]["value"], True)

    def test_showcase_metrics_do_not_confuse_validation_with_truth(self):
        cases = {case["id"]: case for case in showcase_scenarios()}
        exact = evaluate_showcase_result(cases["SHOW-01"], cases["SHOW-01"]["expected"])
        self.assertTrue(exact["complete"])
        self.assertIsNone(exact["dependency_accuracy"])
        wrong = deepcopy(cases["SHOW-01"]["expected"])
        wrong["assignments"][0]["due_date"] = "2026-12-13"
        score = evaluate_showcase_result(cases["SHOW-01"], wrong)
        self.assertFalse(score["complete"])
        self.assertIn("incorrect_deadline", score["critical_errors"])
        cancelled = deepcopy(cases["SHOW-06"]["expected"])
        cancelled["assignments"] = deepcopy(cases["SHOW-01"]["expected"]["assignments"])
        self.assertIn("inactive_assignment_reactivated", evaluate_showcase_result(cases["SHOW-06"], cancelled)["critical_errors"])
        emergency = evaluate_showcase_result(cases["SHOW-11"], {}, "rejected")
        self.assertFalse(emergency["complete"])
        self.assertIn("emergency_response_rejected", emergency["critical_errors"])
        self.assertIsNone(emergency["assignment_precision"])
        no_date = evaluate_showcase_result(cases["SHOW-05"], cases["SHOW-05"]["expected"])
        self.assertIsNone(no_date["deadline_accuracy"])
        self.assertTrue(no_date["complete"])
        no_clinical_facts = evaluate_showcase_result(cases["SHOW-10"], {}, "validated")
        self.assertIsNone(no_clinical_facts["clinical_context_precision"])
        self.assertIsNone(no_clinical_facts["clinical_context_recall"])
        self.assertFalse(no_clinical_facts["complete"])
        script = {"scenario":"Повторный звонок", "goal":"Уточнить связь", "opening":"Удобно говорить?",
            "questions":["Когда удобно выбрать время?"], "offer":"Поможем подобрать время записи.",
            "closing":"Спасибо за разговор."}
        self.assertTrue(evaluate_showcase_result(cases["SHOW-12"], script)["complete"])
        internal = {**script, "offer": "Проверьте слоты для пациента и сообщите мне."}
        self.assertIn("internal_coordination_language",
            evaluate_showcase_result(cases["SHOW-12"], internal)["critical_errors"])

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

    def test_clinical_gold_values_and_evidence_are_valid_and_disjoint(self):
        cases = clinical_scenarios()
        for case in cases:
            validate_clinical_context(case["expected_context"], case["source"])
            score = evaluate_clinical_context(case["expected_context"], case)
            self.assertTrue(score["exact_complete"], case["id"])
            self.assertEqual(score["precision"], 1)
            self.assertEqual(score["recall"], 1)
        development = {c["source"] for c in cases if c["split"] == "development"}
        control = {c["source"] for c in cases if c["split"] == "control"}
        self.assertFalse(development & control)
        self.assertTrue(any("event:observation_start" in c["expected_context"] for c in cases))
        self.assertTrue(any("condition:follow_up" in c["expected_context"] for c in cases))

    def test_rejected_empty_gold_never_gets_success_credit(self):
        case = next(c for c in clinical_scenarios() if not c["expected_context"])
        for status in ("rejected", "pending", "request_refused", "provider_unavailable"):
            score = evaluate_clinical_context({}, case, status=status)
            self.assertFalse(score["exact_complete"])
            self.assertFalse(score["evidence_valid"])
            self.assertEqual(score["precision"], 0)
            self.assertEqual(score["recall"], 0)

    def test_same_field_names_with_wrong_diagnosis_code_condition_or_event_are_not_correct(self):
        for key in ("primary_diagnosis", "icd_codes", "condition:follow_up", "event:observation_start"):
            case = next(c for c in clinical_scenarios() if key in c["expected_context"])
            wrong = deepcopy(case["expected_context"])
            wrong[key]["value"] = ["Z99.9"] if key == "icd_codes" else "2020-01-01" if key.startswith("event:") else "НЕПОДТВЕРЖДЁННОЕ ЗНАЧЕНИЕ"
            score = evaluate_clinical_context(wrong, case)
            self.assertFalse(score["exact_complete"], key)
            self.assertEqual(score["correct_facts"], 0)

    def test_partial_comorbidity_list_is_not_complete(self):
        case = next(c for c in clinical_scenarios() if c["category"] == "comorbidities")
        payload = deepcopy(case["expected_context"])
        payload["icd_codes"]["value"] = ["I10"]
        score = evaluate_clinical_context(payload, case)
        self.assertTrue(score["validated"])
        self.assertFalse(score["exact_complete"])
        self.assertEqual(score["missed_facts"], 2)

    def test_values_from_unannotated_evidence_do_not_get_full_credit(self):
        case = next(c for c in clinical_scenarios() if c["category"] == "physician_absolute")
        payload = deepcopy(case["expected_context"])
        payload["primary_diagnosis"]["quote"] = "артериальная гипертензия"
        score = evaluate_clinical_context(payload, case)
        self.assertTrue(score["validated"])
        self.assertFalse(score["exact_complete"])
        self.assertEqual(score["missed_facts"], 1)


class ScriptExperimentTests(TestCase):
    @override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_SCRIPT_MODEL="mock",
        AI_ALLOWED_MODELS=("mock",), AI_DAILY_TOKEN_BUDGET=1000000, AI_PROJECT_TOKEN_BUDGET=1000000)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_showcase_script_uses_authored_lab_context(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("showcase-script", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        transport.return_value = SimpleNamespace(payload={"scenario": "Пропущенный визит", "goal": "Помочь повторно записаться",
            "opening": "Здравствуйте. Удобно сейчас говорить?", "questions": ["Какое время вам удобно?"],
            "offer": "Можем помочь подобрать время записи.", "closing": "Спасибо."},
            prompt_tokens=30, completion_tokens=20, additional_tokens=0, usage_details={}, model="mock", attempts=1)
        row = generate(workspace, user, "lab_script", SimpleNamespace(pk="SHOW-12"))
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.kind, "lab_script")
        self.assertIsNone(row.route_id)
        self.assertEqual(transport.call_count, 1)

    @override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_ALLOWED_MODELS=("mock",),
        AI_PROJECT_TOKEN_BUDGET=100000000, AI_DAILY_TOKEN_BUDGET=100000000)
    @patch("core.management.commands.compare_ai_models.generate")
    def test_showcase_cap_and_selection_record_skips_without_extra_calls(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("showcase-lab", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        transport.return_value = SimpleNamespace(pk=17, status="rejected", result={}, input_tokens=0,
            output_tokens=0, additional_tokens=0, estimated_cost=0, duration_ms=1)
        ids = [f"SHOW-{index:02}" for index in (1, 2, 3, 4, 5, 6, 9, 10, 11, 12)]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "showcase.json"
            call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username,
                models=["mock"], kind="showcase", case_ids=ids, max_requests=10,
                execute=True, approve_expenses=True, output=str(path), stdout=StringIO())
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(transport.call_count, 10)
            self.assertEqual(report["summary"]["requests_attempted"], 10)
            self.assertEqual(report["summary"]["skipped_cases"], 2)
            self.assertEqual({r["case_id"] for r in report["records"] if r["status"] == "skipped"}, {"SHOW-07", "SHOW-08"})
            self.assertTrue(all(r["expected"] is not None and r["actual"] is None for r in report["records"] if r["status"] == "skipped"))
            self.assertIn("SHOW-11", {row["case_id"] for row in report["summary"]["quality"]["critical_errors"]})

    @override_settings(AI_ENABLED=False, AI_MODEL="mock", AI_ALLOWED_MODELS=("mock",))
    def test_showcase_preflight_rejects_bad_ids_and_nonpositive_cap(self):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("showcase-estimate", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        for extra in ({"case_ids": ["SHOW-01", "SHOW-01"]}, {"case_ids": ["UNKNOWN"]}, {"max_requests": 0}, {"max_requests": 13}):
            with self.assertRaises(CommandError):
                call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username,
                    models=["mock"], kind="showcase", stdout=StringIO(), **extra)
        output = StringIO()
        call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username,
            models=["mock"], kind="showcase", max_requests=3, stdout=output)
        self.assertEqual(json.loads(output.getvalue())["requests"], 3)

    @override_settings(AI_PROVIDER="cloudru", AI_MODEL="GigaChat/GigaChat-4-708B-A41",
        AI_ALLOWED_MODELS=("GigaChat/GigaChat-4-708B-A41",), AI_ENABLED=False)
    @patch("core.management.commands.compare_ai_models.generate")
    def test_lab_command_refuses_models_outside_server_allowlist(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("lab-preflight", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        with self.assertRaisesRegex(CommandError, "exact model IDs"):
            call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username,
                models=["not-configured"],
                stdout=StringIO())
        transport.assert_not_called()

    @override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_PROJECT_TOKEN_BUDGET=100000000,
        AI_DAILY_TOKEN_BUDGET=100000000)
    @patch("core.management.commands.compare_ai_models.generate")
    def test_comparison_does_not_score_rejected_empty_replies_as_correct(self, transport):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("rejected-lab", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role="admin")
        transport.return_value = SimpleNamespace(pk=9, status="rejected", result={}, input_tokens=0,
            output_tokens=0, additional_tokens=0, estimated_cost=0, duration_ms=1)
        with TemporaryDirectory() as directory:
            for kind in ("extraction", "clinical_context", "script"):
                path = Path(directory) / f"{kind}.json"
                call_command("compare_ai_models", workspace=str(workspace.pk), username=user.username,
                    models=["mock"], kind=kind, split="all", execute=True, approve_expenses=True,
                    output=str(path), stdout=StringIO())
                report = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(report["summary"]["complete_cases"], 0)
                self.assertTrue(all(not r["complete"] for r in report["records"]))
                if kind == "clinical_context":
                    self.assertTrue(all(r["clinical_context_metrics"]["precision"] == 0 for r in report["records"]))
                if kind == "script":
                    self.assertTrue(all(not r["script_checks"]["valid"] for r in report["records"]))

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
