"""Administrative progress and booking status are structured, scoped facts."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Appointment, Membership, Route, RouteStep


class AdminSummaryContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-summary", password="local-test-only-password")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)

    def test_route_and_patient_progress_match_required_steps_and_actual_booking(self):
        route = Route.objects.filter(workspace=self.workspace, status=Route.Status.ACTIVE).first()
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.get(f"/api/admin/routes/{route.pk}/")
        self.assertEqual(response.status_code, 200)
        required = RouteStep.objects.filter(route=route, required=True)
        self.assertEqual(response.data["progress"], {
            "completed_required": required.filter(status=RouteStep.Status.COMPLETED).count(),
            "total_required": required.count(),
        })
        statuses = set(Appointment.objects.filter(step__route=route).values_list("status", flat=True))
        self.assertIn(response.data["appointment_status"], statuses | {"none"})
        patient = client.get(f"/api/admin/patients/{route.patient_id}/")
        self.assertEqual(patient.status_code, 200)
        self.assertIn(patient.data["operational"]["appointment_status"], Appointment.Status.values + ["none"])
