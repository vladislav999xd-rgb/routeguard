"""Front desk booking changes remain explicit, scoped, and source-aware."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_qa_demo_workspace
from core.models import Appointment, Membership


class AdminRescheduleApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_qa_demo_workspace()
        cls.other = create_qa_demo_workspace()
        cls.user = get_user_model().objects.create_user("reschedule-api-front-desk")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        cls.appointment = Appointment.objects.filter(workspace=cls.workspace,
            status=Appointment.Status.SCHEDULED).first()

    def test_guest_and_foreign_appointment_are_denied(self):
        url = f"/api/admin/appointments/{self.appointment.pk}/reschedule/"
        self.assertIn(APIClient().post(url, {"slot_id": 1}, format="json").status_code, (401, 403))
        foreign = Appointment.objects.filter(workspace=self.other).first()
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.post(f"/api/admin/appointments/{foreign.pk}/reschedule/",
                                     {"slot_id": 1}, format="json").status_code, 404)

    def test_bad_slot_and_fabricated_missed_status_are_rejected(self):
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.post(f"/api/admin/appointments/{self.appointment.pk}/reschedule/",
                                     {"slot_id": "1"}, format="json").status_code, 400)
        response = client.post(f"/api/appointments/{self.appointment.pk}/status/",
                               {"status": Appointment.Status.MISSED, "reason": ""}, format="json")
        self.assertEqual(response.status_code, 403)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, Appointment.Status.SCHEDULED)
