"""Organisational contact data stays workspace scoped and consent controlled."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Membership, Patient


class AdminContactApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.other = create_demo_workspace()
        cls.patient = Patient.objects.filter(workspace=cls.workspace).first()
        cls.user = get_user_model().objects.create_user("contact-api-admin")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)

    def test_reads_synthetic_contact_and_can_revoke_permission(self):
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.get(f"/api/admin/patients/{self.patient.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["contact"]["allowed"])
        self.assertRegex(response.data["contact"]["phone"], r"^DEMO-[0-9]{4}$")
        response = client.post(f"/api/admin/patients/{self.patient.pk}/contact/", {
            "phone": "", "allowed": False, "preferred_method": "none",
            "preferred_time": "any", "restriction": "do_not_contact",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["contact"]["phone"])
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.contact_phone, "")
        self.assertFalse(self.patient.contact_allowed)

    def test_rejects_dialable_demo_number_and_foreign_patient(self):
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.post(f"/api/admin/patients/{self.patient.pk}/contact/", {
            "phone": "+79991234567", "allowed": True, "preferred_method": "phone",
            "preferred_time": "any", "restriction": "none",
        }, format="json")
        self.assertEqual(response.status_code, 400)
        foreign = Patient.objects.filter(workspace=self.other).first()
        response = client.post(f"/api/admin/patients/{foreign.pk}/contact/", {
            "phone": "", "allowed": False, "preferred_method": "none",
            "preferred_time": "any", "restriction": "none",
        }, format="json")
        self.assertEqual(response.status_code, 404)

    def test_no_calls_hides_even_consented_phone(self):
        self.patient.communication_restriction = Patient.CommunicationRestriction.NO_CALLS
        self.patient.save(update_fields=["communication_restriction"])
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.get(f"/api/admin/patients/{self.patient.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["contact"]["phone"])
