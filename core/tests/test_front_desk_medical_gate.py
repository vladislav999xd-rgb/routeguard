"""A medical reviewer record must not silently elevate a front desk membership."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.clinical_deadlines import approve_deadline, revise_clinical_deadline
from core.clinical_models import ClinicalDeadlineProposal, GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import Membership, Study, Workspace


class FrontDeskMedicalGateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-medical-gate", password="local-test-only-password")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        MedicalReviewer.objects.create(
            workspace=cls.workspace, user=cls.user, verified=True,
            verification_reference="synthetic-test-record",
        )
        study = Study.objects.filter(workspace=cls.workspace).first()
        cls.proposal = ClinicalDeadlineProposal.objects.create(
            workspace=cls.workspace, study=study, assignment_id="synthetic-test-assignment",
            source_hash="synthetic-hash",
        )
        cls.guideline = GuidelineDocument.objects.create(
            workspace=cls.workspace, identifier="synthetic-gate", version="1", title="Учебный документ",
            approval_year=2026, age_category="adult", source_url="https://example.invalid/synthetic",
            section="Учебный раздел", source_text="Учебный текст", checksum="0" * 64,
        )

    def test_knowledge_and_medical_api_remain_closed(self):
        client = APIClient()
        client.force_authenticate(self.user)
        for path in ("/api/ai/knowledge/", "/api/ai/knowledge/terms/",
                     f"/api/ai/deadlines/{self.proposal.pk}/approve/"):
            with self.subTest(path=path):
                response = client.get(path) if path.endswith("knowledge/") or path.endswith("terms/") else client.post(path)
                self.assertEqual(response.status_code, 403)

    def test_session_does_not_advertise_medical_capability_to_front_desk(self):
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.get("/api/session/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["capabilities"]["medical_review"])
        self.assertFalse(response.data["capabilities"]["knowledge"])

    def test_direct_service_calls_cannot_approve_or_revise(self):
        with self.assertRaises(DomainError):
            approve_deadline(self.workspace, self.user, self.proposal.pk)
        with self.assertRaises(DomainError):
            revise_clinical_deadline(self.workspace, self.user, self.proposal.pk, "2026-12-10", "test")
        self.proposal.refresh_from_db()
        self.assertIsNone(self.proposal.reviewed_at)

    def test_known_guideline_id_cannot_be_read_or_activated(self):
        client = APIClient()
        client.force_authenticate(self.user)
        document_id = self.guideline.pk
        self.assertEqual(client.get(f"/api/ai/knowledge/documents/{document_id}/").status_code, 403)
        self.assertEqual(client.post(f"/api/ai/knowledge/documents/{document_id}/activate/",
                                     {"confirmed": True}, format="json").status_code, 403)
        self.assertEqual(client.post(f"/api/ai/knowledge/documents/{document_id}/approve/",
                                     {"confirmed": True}, format="json").status_code, 403)
        self.guideline.refresh_from_db()
        self.assertFalse(self.guideline.current)
        self.assertFalse(self.guideline.expert_verified)

    def test_persistent_technical_admin_is_not_a_medical_reviewer(self):
        workspace = Workspace.objects.create(name="Изолированный технический контур", kind=Workspace.Kind.PERSISTENT)
        user = get_user_model().objects.create_user("technical-admin", password="local-test-only-password", is_staff=True)
        Membership.objects.create(workspace=workspace, user=user, role=Membership.Role.ADMIN)
        client = APIClient()
        client.force_authenticate(user)
        self.assertEqual(client.get("/api/ai/knowledge/").status_code, 403)
