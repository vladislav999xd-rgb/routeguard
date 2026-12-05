"""Only authored synthetic examples; these tests do not install clinical rules."""
from dataclasses import FrozenInstanceError
from datetime import date

from django.test import SimpleTestCase, TestCase

from core.ai_extraction import ExtractionValidationError, validate_clinical_context
from core.clinical_deadlines import determine_deadline, validate_context
from core.demo import create_demo_workspace
from core.synthetic_conclusions import CATALOG, TSH_SERVICE, catalog_case, public_catalog


def fact(value, quote):
    return {"value": value, "quote": quote}


class StarterScenarioContractTests(SimpleTestCase):
    def test_new_examples_are_fixed_synthetic_sources(self):
        ids = {case.id for case in CATALOG}
        self.assertEqual(len(ids), len(CATALOG))
        self.assertTrue({"kr_62_window", "kr_62_missing", "kr_531_window",
                         "kr_531_missing", "kr_531_physician_date"}.issubset(ids))
        self.assertTrue(all(case.source.startswith("СИНТЕТИЧЕСКИЙ УЧЕБНЫЙ ПРИМЕР.") for case in CATALOG))
        self.assertTrue(all("Не является медицинским документом." in case.source for case in CATALOG))
        self.assertEqual(catalog_case("kr_531_window").reference_date, date(2026, 12, 4))
        self.assertEqual(len(public_catalog()), len(CATALOG))
        with self.assertRaises(FrozenInstanceError):
            catalog_case("kr_531_window").source = "изменённый документ"

    def test_ag_event_and_conditions_require_exact_documented_evidence(self):
        case = catalog_case("kr_62_window")
        context = {
            "icd_codes": fact(["I10"], "код I10."),
            "age_category": fact("взрослый", "Возрастная категория: взрослый."),
            "emergency": fact(False, "Экстренных состояний нет."),
            "event:previous_visit": fact("2026-12-04", "Предыдущий плановый визит состоялся 04.12.2026."),
            "condition:agt": fact("АГТ назначена", "АГТ назначена."),
            "condition:bp_target": fact("целевое АД не достигнуто", "Целевое АД не достигнуто."),
            "condition:earlier_visit": fact("других причин более частых визитов нет", "Других причин более частых визитов нет."),
        }
        self.assertEqual(validate_clinical_context(context, case.source), context)
        self.assertEqual(validate_context(context, case.source)["event:previous_visit"], "2026-12-04")
        missing = catalog_case("kr_62_missing")
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"condition:bp_target": context["condition:bp_target"]}, missing.source)
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"event:previous_visit": fact("2026-12-05", "Предыдущий плановый визит состоялся 04.12.2026.")}, case.source)

    def test_hypothyroid_context_uses_only_source_conditions(self):
        case = catalog_case("kr_531_window")
        context = {
            "icd_codes": fact(["E03.9"], "код E03.9."),
            "age_category": fact("взрослый", "Возрастная категория: взрослый."),
            "emergency": fact(False, "Экстренных состояний нет."),
            "event:levothyroxine_dose_change": fact("2026-12-04", "Доза левотироксина изменена 04.12.2026."),
            "condition:hypothyroidism_type": fact("первичный гипотиреоз", "Указан первичный гипотиреоз."),
            "condition:pregnancy_context": fact("вне беременности", "Пациент вне беременности."),
            "condition:therapy_change": fact("доза левотироксина изменена", "Доза левотироксина изменена."),
        }
        self.assertEqual(validate_clinical_context(context, case.source), context)
        self.assertEqual(validate_context(context, case.source)["event:levothyroxine_dose_change"], "2026-12-04")
        missing = catalog_case("kr_531_missing")
        for key in ("condition:hypothyroidism_type", "condition:pregnancy_context"):
            with self.assertRaises(ExtractionValidationError):
                validate_clinical_context({key: context[key]}, missing.source)
        self.assertIn(TSH_SERVICE + " назначено", case.source)


class StarterScenarioEngineTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()

    def test_no_imported_expert_rule_means_no_clinical_deadline(self):
        source = catalog_case("kr_531_window").source
        assignment = {"id": "tsh", "title": TSH_SERVICE, "kind": "laboratory",
                      "quote": TSH_SERVICE + " назначено.", "due_date": None}
        context = {
            "icd_codes": fact(["E03.9"], "код E03.9."),
            "age_category": fact("взрослый", "Возрастная категория: взрослый."),
            "emergency": fact(False, "Экстренных состояний нет."),
            "event:levothyroxine_dose_change": fact("2026-12-04", "Доза левотироксина изменена 04.12.2026."),
            "condition:hypothyroidism_type": fact("первичный гипотиреоз", "Указан первичный гипотиреоз."),
            "condition:pregnancy_context": fact("вне беременности", "Пациент вне беременности."),
            "condition:therapy_change": fact("доза левотироксина изменена", "Доза левотироксина изменена."),
        }
        result, rule = determine_deadline(self.workspace, source, date(2026, 12, 4), assignment, context)
        self.assertEqual(result["deadline_source"], "unknown")
        self.assertIsNone(rule)
        self.assertIsNone(result["earliest_date"])

    def test_physician_date_is_preserved_without_auto_guideline_rule(self):
        source = catalog_case("kr_531_physician_date").source
        assignment = {"id": "tsh", "title": TSH_SERVICE, "kind": "laboratory",
                      "quote": TSH_SERVICE + " назначено на 20.01.2027.",
                      "due_date": "2027-01-20", "date_quote": "20.01.2027"}
        context = {"emergency": fact(False, "Экстренных состояний нет.")}
        result, rule = determine_deadline(self.workspace, source, date(2026, 12, 4), assignment, context)
        self.assertEqual(result["deadline_source"], "physician")
        self.assertEqual((result["earliest_date"], result["latest_date"]), ("2027-01-20", "2027-01-20"))
        self.assertIsNone(rule)
