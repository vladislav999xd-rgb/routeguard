from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from core.ai_extraction import _supported_date, validate_clinical_context, ExtractionValidationError
from core.clinical_deadlines import determine_deadline, validate_context
from core.demo import create_demo_workspace
from core.medical_terms import dates_in_text, parse_documented_date, verified_codes, equivalent_service
from core.clinical_models import MedicalReviewer
from core.terminology_models import MedicalTermMapping


class RussianDateTests(SimpleTestCase):
    def test_complete_russian_date_formats(self):
        for value in ("04.12.2026", "4.12.2026", "04/12/2026", "4 декабря 2026 года", "2026-12-04"):
            self.assertEqual(parse_documented_date(value), date(2026, 12, 4))
            self.assertTrue(_supported_date(date(2026, 12, 4), "Приём " + value, date(2026, 1, 1)))
        for value in ("04.12.26", "4 декабря", "31.02.2026"):
            with self.assertRaises(ValueError):
                parse_documented_date(value)

    def test_event_iso_value_needs_matching_russian_evidence(self):
        source = "Первичный приём состоялся 04.12.2026."
        payload = {"event:visit": {"value": "2026-12-04", "quote": source}}
        self.assertEqual(validate_clinical_context(payload, source), payload)
        self.assertEqual(validate_context(payload, source)["event:visit"], "2026-12-04")
        with self.assertRaises(ExtractionValidationError):
            validate_clinical_context({"event:visit": {"value": "2026-12-05", "quote": source}}, source)


class VerifiedTerminologyTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("term-doctor")
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.user, verified=True, verification_reference="SYNTHETIC QUALIFICATION CHECK")

    def test_text_to_icd_requires_explicit_expert_mapping(self):
        diagnosis = "Синтетический термин наблюдения"
        self.assertFalse(verified_codes(self.workspace, [diagnosis])[0])
        mapping = MedicalTermMapping.objects.create(workspace=self.workspace, kind="diagnosis", term=diagnosis, canonical_term=diagnosis, icd_code="Z00.0", source_reference="SYNTHETIC MAPPING TEST", verified_by=self.user)
        self.assertFalse(verified_codes(self.workspace, [diagnosis])[0])
        mapping.expert_verified = True
        mapping.save()
        self.assertEqual(verified_codes(self.workspace, [diagnosis]), (["Z00.0"], []))
        MedicalReviewer.objects.filter(user=self.user).update(verified=False)
        self.assertFalse(verified_codes(self.workspace, [diagnosis])[0])

    def test_abbreviations_normalize_services_not_diagnoses(self):
        self.assertTrue(equivalent_service(self.workspace, "ОАК", "Общий анализ крови"))
        self.assertFalse(verified_codes(self.workspace, ["АГ"])[0])

    def test_unknown_emergency_never_becomes_routine(self):
        source = "Повторный приём через 3 дня."
        assignment = {"id":"a", "title":"Повторный приём", "kind":"follow_up", "quote":source, "due_date":"2026-12-07", "date_quote":"через 3 дня"}
        result, _ = determine_deadline(self.workspace, source, date(2026,12,4), assignment, {})
        self.assertEqual(result["deadline_source"], "physician")
        self.assertEqual(result["earliest_date"], "2026-12-07")
        self.assertEqual(result["applicability_status"], "requires_clarification")
        self.assertIn("emergency", result["missing_information"][0])
