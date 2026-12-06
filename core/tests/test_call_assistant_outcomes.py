from django.test import TestCase

from core.call_assistant import build_call_assistant
from core.demo import create_qa_demo_workspace
from core.models import ContactResult, Route


class CallAssistantOutcomeTests(TestCase):
    def test_every_saved_organisational_outcome_keeps_route_detail_readable(self):
        workspace = create_qa_demo_workspace()
        route = Route.objects.get(workspace=workspace, patient__code="P016")
        for outcome in ContactResult.Outcome.values:
            with self.subTest(outcome=outcome):
                ContactResult.objects.filter(workspace=workspace, route=route).delete()
                ContactResult.objects.create(workspace=workspace, route=route, outcome=outcome)
                assistant = build_call_assistant(route)
                self.assertEqual(assistant["last_contact"]["outcome"], outcome)
                self.assertTrue(assistant["questions"])
                self.assertNotIn(route.patient.full_name, assistant["opening"])
