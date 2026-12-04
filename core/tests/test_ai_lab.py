from django.test import SimpleTestCase
from core.ai_lab import scenarios, normalize_service, script_scenarios, evaluate_script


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
