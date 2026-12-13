"""Communication AI requires an explicit, budgeted action and a front desk role."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import AIGeneration, ContactResult, Membership, Route


class AdminCommunicationApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.route = Route.objects.filter(workspace=cls.workspace, status=Route.Status.ACTIVE).first()
        cls.user = get_user_model().objects.create_user("communication-front-desk")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)

    def test_get_returns_only_template_without_generation(self):
        client = APIClient()
        client.force_authenticate(self.user)
        before = AIGeneration.objects.count()
        response = client.get(f"/api/admin/routes/{self.route.pk}/communication-script/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["source"], "template")
        self.assertEqual(AIGeneration.objects.count(), before)
        self.assertNotIn(self.route.patient.full_name, str(response.data))

    def test_preview_and_contact_summary_do_not_send_notes_or_change_state(self):
        client = APIClient()
        client.force_authenticate(self.user)
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="already_booked",
                                     note="PRIVATE CONTACT NOTE")
        url = f"/api/admin/routes/{self.route.pk}/"
        detail = client.get(url).data
        self.assertIn("Со слов пациента", detail["contacts"][0]["summary"])
        self.assertNotIn("PRIVATE CONTACT NOTE", str(detail))
        guidance = detail["call_assistant"]["guidance"]
        self.assertIn("специалисту", guidance["needs_doctor"]["action"])
        self.assertIn("перезвонить", guidance["callback"]["summary"])
        self.assertEqual(client.get(url + "communication-script/?response_code=free_text").status_code, 400)
        self.assertEqual(self.route.contacts.count(), 1)
        self.assertFalse(AIGeneration.objects.exists())

    def test_contact_restriction_blocks_script_read_but_not_route_view(self):
        patient = self.route.patient
        patient.contact_allowed = False
        patient.contact_phone = ""
        patient.preferred_contact_method = "none"
        patient.save(update_fields=["contact_allowed", "contact_phone", "preferred_contact_method"])
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.get(f"/api/admin/routes/{self.route.pk}/communication-script/").status_code, 403)
        self.assertEqual(client.get(f"/api/admin/routes/{self.route.pk}/").status_code, 200)

    @override_settings(AI_ENABLED=False)
    def test_post_disabled_and_free_text_rejected_without_provider_call(self):
        client = APIClient()
        client.force_authenticate(self.user)
        url = f"/api/admin/routes/{self.route.pk}/communication-script/"
        self.assertEqual(client.post(url, {"raw_note": "private"}, format="json").status_code, 400)
        self.assertIn(client.post(url, {"response_code": ""}, format="json").status_code, (400, 403))
        self.assertEqual(AIGeneration.objects.count(), 0)
        self.assertIn(APIClient().get(url).status_code, (401, 403))
