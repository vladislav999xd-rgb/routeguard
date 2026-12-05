from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import Membership, Workspace


class TeamDemoProvisionTests(TestCase):
    def test_account_is_permanent_and_rerun_preserves_password_and_rows(self):
        call_command("provision_team_demo", stdout=StringIO())
        user = get_user_model().objects.get(username="comanda")
        membership = Membership.objects.get(user=user)
        workspace = membership.workspace
        self.assertEqual(workspace.kind, Workspace.Kind.DEMO)
        self.assertIsNone(workspace.expires_at)
        self.assertEqual(membership.role, Membership.Role.ADMIN)
        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(workspace.patients.count(), 5)
        user.set_password("private-test-only-password")
        user.save(update_fields=["password"])
        original_hash = user.password
        original_patient_ids = set(workspace.patients.values_list("id", flat=True))
        call_command("provision_team_demo", stdout=StringIO())
        user.refresh_from_db()
        self.assertEqual(user.password, original_hash)
        self.assertEqual(set(workspace.patients.values_list("id", flat=True)), original_patient_ids)
        self.assertEqual(Workspace.objects.count(), 1)

        client = APIClient()
        client.force_authenticate(user)
        self.assertEqual(client.post("/api/demo/reset/", {}, format="json").status_code, 403)
        self.assertTrue(Workspace.objects.filter(pk=workspace.pk).exists())

    def test_existing_unrelated_account_is_not_taken_over(self):
        get_user_model().objects.create_user("comanda", password="private-test-only-password")
        with self.assertRaisesMessage(Exception, "unexpected workspace"):
            call_command("provision_team_demo", stdout=StringIO())
        self.assertFalse(Workspace.objects.exists())

    def test_two_devices_share_team_data_and_logout(self):
        call_command("provision_team_demo", stdout=StringIO())
        user = get_user_model().objects.get(username="comanda")
        user.set_password("private-test-only-password")
        user.save(update_fields=["password"])
        clients = [APIClient(), APIClient()]
        for client in clients:
            response = client.post("/api/auth/login/", {"username": "comanda", "password": "private-test-only-password"}, format="json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["role"], Membership.Role.ADMIN)
        self.assertEqual(clients[0].get("/api/session/").data["workspace"]["id"],
                         clients[1].get("/api/session/").data["workspace"]["id"])
        self.assertEqual(clients[0].post("/api/auth/logout/").status_code, 200)
        self.assertFalse(clients[0].get("/api/session/").data["authenticated"])
        self.assertTrue(clients[1].get("/api/session/").data["authenticated"])
