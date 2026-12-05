"""A session cookie alone cannot mutate front desk records."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import ContactResult, Membership, Route


class AdminCsrfTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-csrf", password="local-test-only-password")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        cls.route = Route.objects.filter(workspace=cls.workspace, status=Route.Status.ACTIVE).first()

    def test_authenticated_post_without_csrf_is_rejected_without_write(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="front-desk-csrf", password="local-test-only-password"))
        before = ContactResult.objects.filter(route=self.route).count()
        response = client.post(f"/api/routes/{self.route.pk}/contact/",
                               {"outcome": ContactResult.Outcome.NO_ANSWER, "note": ""})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ContactResult.objects.filter(route=self.route).count(), before)

    def test_guest_post_cannot_mutate_front_desk_record(self):
        client = APIClient(enforce_csrf_checks=True)
        before = ContactResult.objects.filter(route=self.route).count()
        response = client.post(f"/api/routes/{self.route.pk}/contact/",
                               {"outcome": ContactResult.Outcome.NO_ANSWER})
        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(ContactResult.objects.filter(route=self.route).count(), before)
