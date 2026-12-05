"""A blocked later step cannot create a misleading no-slot escalation."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Membership, Route, RouteStep, Task


class AdminDependencyNoSlotTests(TestCase):
    def test_unfinished_predecessor_blocks_no_slot_task(self):
        workspace = create_demo_workspace()
        user = get_user_model().objects.create_user("front-desk-no-slot", password="local-test-only-password")
        Membership.objects.create(workspace=workspace, user=user, role=Membership.Role.FRONT_DESK)
        route = Route.objects.filter(workspace=workspace, status=Route.Status.ACTIVE,
                                     steps__status=RouteStep.Status.PENDING).first()
        first = route.steps.first()
        later = RouteStep.objects.create(
            workspace=workspace, route=route, sequence=2,
            predecessor_sequences=[first.sequence], title="Учебный следующий этап",
            service=first.service, due_date=first.due_date,
        )
        before = Task.objects.filter(workspace=workspace, route=route).count()
        client = APIClient()
        client.force_authenticate(user)
        response = client.post(f"/api/steps/{later.pk}/no-slot/")
        self.assertIn(response.status_code, (400, 409))
        self.assertEqual(Task.objects.filter(workspace=workspace, route=route).count(), before)
