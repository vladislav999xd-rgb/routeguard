from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from core.demo import create_demo_workspace
from core.models import AIGeneration, AIWorkspaceSettings, Membership
from django.utils import timezone
from datetime import timedelta


class AIAPITests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user("exhibit", password="test-only-long-password", is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role="admin")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_guest_cannot_generate_or_read_settings(self):
        guest = APIClient()
        session = guest.session
        session["routeguard_workspace_id"] = str(self.workspace.pk)
        session.save()
        self.assertEqual(guest.get("/api/ai/").status_code, 403)
        self.assertEqual(guest.post(f"/api/ai/route/{self.workspace.routes.first().pk}/script/").status_code, 403)
        self.assertFalse(AIGeneration.objects.exists())

    @override_settings(AI_API_KEY="never-expose-this-test-key", AI_ENABLED=False)
    def test_get_is_read_only_and_key_is_not_exposed(self):
        response = self.client.get("/api/ai/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("never-expose", str(response.data))
        self.assertFalse(AIWorkspaceSettings.objects.exists())
        self.assertFalse(AIGeneration.objects.exists())

    def test_untrusted_models_and_urls_cannot_be_set(self):
        self.assertEqual(self.client.post("/api/ai/", {"base_url": "https://attacker.example"}, format="json").status_code, 400)
        self.assertEqual(self.client.post("/api/ai/", {"enabled": True, "request_limit": 1, "script_model": "untrusted"}, format="json").status_code, 400)

    @override_settings(AI_MODEL="GigaChat/GigaChat-4-708B-A41",
        AI_ALLOWED_MODELS=("GigaChat/GigaChat-4-708B-A41", "Qwen/server-approved"))
    def test_authorized_demo_can_select_only_server_allowed_models(self):
        data = {"enabled": True, "request_limit": 10,
            "script_model": "Qwen/server-approved", "extraction_model": "Qwen/server-approved"}
        response = self.client.post("/api/ai/", data, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["controls"]["extraction_model"], "Qwen/server-approved")
        self.assertIn("Qwen/server-approved", response.data["allowed_models"])
        data["script_model"] = "paid/not-approved"
        self.assertEqual(self.client.post("/api/ai/", data, format="json").status_code, 400)
        self.assertEqual(AIWorkspaceSettings.objects.get(workspace=self.workspace).script_model, "Qwen/server-approved")

    def test_authenticated_session_requires_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post("/api/ai/", {"enabled": False, "request_limit": 1}, format="json").status_code, 403)

    def test_expired_authenticated_demo_cannot_read_or_generate(self):
        self.workspace.expires_at = timezone.now() - timedelta(seconds=1)
        self.workspace.save(update_fields=["expires_at"])
        self.assertEqual(self.client.get("/api/ai/").status_code, 401)
        self.assertEqual(self.client.post(f"/api/ai/study/{self.workspace.studies.first().id}/extract/").status_code, 401)
        self.assertTrue(type(self.workspace).objects.filter(pk=self.workspace.pk).exists())

    def test_expired_guest_get_does_not_delete_workspace(self):
        self.workspace.expires_at = timezone.now() - timedelta(seconds=1)
        self.workspace.save(update_fields=["expires_at"])
        guest = APIClient()
        session = guest.session
        session["routeguard_workspace_id"] = str(self.workspace.pk)
        session.save()
        self.assertEqual(guest.get("/api/session/").status_code, 200)
        self.assertTrue(type(self.workspace).objects.filter(pk=self.workspace.pk).exists())

    def test_foreign_study_and_route_are_invisible(self):
        foreign = create_demo_workspace()
        self.assertEqual(self.client.post(f"/api/ai/study/{foreign.studies.first().id}/extract/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/ai/route/{foreign.routes.first().id}/script/").status_code, 404)
