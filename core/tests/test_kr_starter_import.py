"""Import the user-supplied excerpt pack into an isolated test database only."""
import hashlib
import json
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from core.clinical_deadlines import calendar_date, search_guidelines
from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument
from core.demo import create_demo_workspace
from core.knowledge_backup import export_payload, restore_payload
from core.models import AIGeneration


PACK = Path(__file__).resolve().parents[2] / "data" / "clinical_starter_2026_12_05"


class StarterImportTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()

    def test_all_excerpts_import_as_inactive_unverified_drafts_and_export(self):
        manifest = json.loads((PACK / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest), 5)
        before_calls = AIGeneration.objects.count()
        for item in manifest:
            draft = PACK / item["import_file"]
            payload = json.loads(draft.read_text(encoding="utf-8"))
            self.assertEqual(hashlib.sha256(payload["document"]["source_text"].encode()).hexdigest(),
                             item["source_excerpt_sha256"])
            self.assertFalse(payload["document"]["current"])
            call_command("import_clinical_guideline", str(draft), workspace=str(self.workspace.pk), verbosity=0)
        documents = GuidelineDocument.objects.filter(workspace=self.workspace)
        rules = ClinicalDeadlineRule.objects.filter(workspace=self.workspace)
        self.assertEqual(documents.count(), 5)
        self.assertEqual(rules.count(), 2)
        self.assertFalse(documents.filter(current=True).exists())
        self.assertFalse(documents.filter(expert_verified=True).exists())
        self.assertFalse(rules.filter(expert_verified=True).exists())
        self.assertEqual(AIGeneration.objects.count(), before_calls)
        self.assertFalse(search_guidelines(self.workspace, "I10", ["I10"]).exists())
        snapshot = export_payload(self.workspace)["content"]
        self.assertEqual((len(snapshot["documents"]), len(snapshot["rules"])), (5, 2))
        restored = create_demo_workspace()
        restore_payload(restored, snapshot)
        self.assertEqual(GuidelineDocument.objects.filter(workspace=restored, current=False,
            expert_verified=False).count(), 5)
        self.assertEqual(ClinicalDeadlineRule.objects.filter(workspace=restored,
            expert_verified=False).count(), 2)

    def test_numeric_draft_windows_are_compatible_without_activation(self):
        from datetime import date

        for key in ("62_3", "531_4"):
            call_command("import_clinical_guideline", str(PACK / "import_drafts" / f"{key}.json"),
                         workspace=str(self.workspace.pk), verbosity=0)
        hypertension = ClinicalDeadlineRule.objects.get(workspace=self.workspace, identifier="62_3-draft-01")
        hypothyroidism = ClinicalDeadlineRule.objects.get(workspace=self.workspace, identifier="531_4-draft-01")
        self.assertEqual((hypertension.minimum_interval, hypertension.maximum_interval, hypertension.unit),
                         (3, 4, "weeks"))
        self.assertEqual((hypothyroidism.minimum_interval, hypothyroidism.maximum_interval, hypothyroidism.unit),
                         (6, 8, "weeks"))
        self.assertEqual((calendar_date(date(2026, 12, 4), 3, "weeks"),
                          calendar_date(date(2026, 12, 4), 4, "weeks")),
                         (date(2026, 12, 25), date(2027, 1, 1)))
        self.assertEqual((calendar_date(date(2026, 12, 4), 6, "weeks"),
                          calendar_date(date(2026, 12, 4), 8, "weeks")),
                         (date(2027, 1, 15), date(2027, 1, 29)))
        self.assertFalse(search_guidelines(self.workspace, "Повторный приём", ["I10"]).exists())

    def test_recurrence_and_plus_minus_remain_source_only(self):
        for key in ("290_2", "669_2", "752_1"):
            call_command("import_clinical_guideline", str(PACK / "import_drafts" / f"{key}.json"),
                         workspace=str(self.workspace.pk), verbosity=0)
        self.assertEqual(ClinicalDeadlineRule.objects.filter(workspace=self.workspace).count(), 0)
        self.assertIn("8 (±4) нед", GuidelineDocument.objects.get(workspace=self.workspace,
            identifier="752").source_text)
        self.assertIn("ежемесячно в течение года", GuidelineDocument.objects.get(workspace=self.workspace,
            identifier="669").source_text)
