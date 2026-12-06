"""Regression checks for the 2.1.1 communication release boundary."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.ai_services import communication_script_payload
from core.communication_ai import communication_context_hash
from core.demo import create_qa_demo_workspace
from core.models import AIGeneration, Membership, Route, Workspace


class SavedCommunicationBoundaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_qa_demo_workspace()
        cls.user = get_user_model().objects.create_user("release-security-211")
        cls.route = Route.objects.filter(workspace=cls.workspace).select_related("patient", "study").first()

    def save_script(self, *, result, source_hash=None, fingerprint="a" * 64):
        return AIGeneration.objects.create(
            workspace=self.workspace,
            user=self.user,
            route=self.route,
            kind="communication_script",
            fingerprint=fingerprint,
            status="validated",
            source_hash=source_hash or communication_context_hash(self.route),
            result=result,
        )

    def test_malformed_provider_draft_is_labeled_as_rejected_template(self):
        row = self.save_script(result={
            "source": "provider_draft", "response_code": "",
            "opening": "Здравствуйте!",  # Required sections are missing.
        })

        payload = communication_script_payload(row, self.route)

        self.assertEqual(payload["source"], "template")
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["error_code"], "invalid_saved_script")
        self.assertTrue(payload["review_required"])
        self.assertEqual(payload["approval_status"], "pending")

    def test_stale_draft_does_not_gain_current_patient_identity(self):
        row = self.save_script(
            fingerprint="b" * 64,
            source_hash="0" * 64,
            result={
                "source": "provider_draft", "response_code": "",
                "scenario": "Уточнение записи", "goal": "Согласовать следующий шаг",
                "opening": "Здравствуйте! Помогите подтвердить личность.",
                "questions": ["{{PATIENT_NAME}}, удобно ли говорить?"],
                "offer": "Проверю доступное время.",
                "closing": "Спасибо за разговор.",
            },
        )

        payload = communication_script_payload(row, self.route)

        self.assertTrue(payload["stale"])
        self.assertNotIn(self.route.patient.full_name, payload["full_text"])

    def test_persistent_user_cannot_create_orphan_guest_demo(self):
        persistent = Workspace.objects.create(name="Synthetic persistent team")
        Membership.objects.create(workspace=persistent, user=self.user, role=Membership.Role.ADMIN)
        client = APIClient()
        client.force_authenticate(user=self.user)
        before = Workspace.objects.count()

        response = client.post("/api/demo/open/")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Workspace.objects.count(), before)

