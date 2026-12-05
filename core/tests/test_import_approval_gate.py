"""Old import entry points may create drafts but cannot assert medical approval."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.knowledge_services import approve_document, import_documents
from core.models import Membership


PACK = Path(__file__).resolve().parents[2] / "data" / "clinical_starter_2026_12_05"


class ImportApprovalGateTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.reviewer = get_user_model().objects.create_user("synthetic-import-reviewer")
        Membership.objects.create(workspace=self.workspace, user=self.reviewer, role=Membership.Role.COORDINATOR)
        MedicalReviewer.objects.create(workspace=self.workspace, user=self.reviewer, verified=True,
                                       verification_reference="SYNTHETIC TEST ONLY")

    def test_retired_verify_by_cannot_impersonate_reviewer(self):
        fixture = PACK / "import_drafts" / "62_3.json"
        with self.assertRaisesMessage(CommandError, "--verify-by is disabled"):
            call_command("import_clinical_guideline", str(fixture), workspace=str(self.workspace.pk),
                         verify_by=self.reviewer.username, verbosity=0)
        self.assertFalse(GuidelineDocument.objects.filter(workspace=self.workspace).exists())
        self.assertFalse(ClinicalDeadlineRule.objects.filter(workspace=self.workspace).exists())

    def test_old_command_downgrades_supplied_current_status_to_unverified_draft(self):
        payload = json.loads((PACK / "import_drafts" / "62_3.json").read_text(encoding="utf-8"))
        payload["document"]["current"] = True
        with TemporaryDirectory() as directory:
            target = Path(directory) / "claim.json"
            target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            call_command("import_clinical_guideline", str(target), workspace=str(self.workspace.pk), verbosity=0)
        document = GuidelineDocument.objects.get(workspace=self.workspace)
        rule = ClinicalDeadlineRule.objects.get(workspace=self.workspace)
        self.assertFalse(document.current)
        self.assertFalse(document.expert_verified)
        self.assertIsNone(document.verified_by_id)
        self.assertFalse(rule.expert_verified)
        self.assertIsNone(rule.verified_by_id)
        approve_document(self.workspace, self.reviewer, document.pk)
        document.refresh_from_db()
        rule.refresh_from_db()
        self.assertTrue(document.expert_verified)
        self.assertFalse(document.current)
        self.assertFalse(rule.expert_verified)

    def test_interface_import_also_downgrades_supplied_current_status(self):
        admin = get_user_model().objects.create_user("synthetic-import-admin", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=admin, role=Membership.Role.ADMIN)
        payload = json.loads((PACK / "import_drafts" / "62_3.json").read_text(encoding="utf-8"))["document"]
        payload["current"] = True
        document = import_documents(self.workspace, admin, payload)[0]
        self.assertFalse(document.current)
        self.assertFalse(document.expert_verified)
        self.assertIsNone(document.verified_by_id)
