from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Appointment, ContactResult, Membership, ScheduleSlot


class CallBookingTests(TestCase):
    def setUp(self):
        self.ws = create_demo_workspace()
        self.user = get_user_model().objects.create_user("call-desk")
        Membership.objects.create(workspace=self.ws, user=self.user, role=Membership.Role.FRONT_DESK)
        self.client = APIClient()
        self.client.force_login(self.user)
        self.route = self.ws.routes.get(patient__code="P003")
        info = self.client.get(f"/api/admin/routes/{self.route.pk}/").json()
        step = info["call_booking_step_id"]
        self.assertIsNotNone(step)
        slots = self.client.get(f"/api/admin/schedule/?step={step}&available=1").json()
        self.url = f"/api/routes/{self.route.pk}/contact/"
        self.body = dict(outcome="slot_agreed", confirmed=True, slot_id=slots[-1]["id"],
                         step_id=step, slot_revision=slots[-1]["revision"], context_hash=info["communication_context_hash"])
        self.contacts = ContactResult.objects.filter(route=self.route)
        self.bookings = Appointment.objects.filter(step_id=step)
        self.before = (self.contacts.count(), self.bookings.count())

    def send(self, **params):
        return self.client.post(self.url, {**self.body, **params}, format="json", HTTP_IDEMPOTENCY_KEY="test-call")

    def test_booking_and_contact_retry(self):
        response = self.send()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.send().json(), response.json())
        self.assertEqual(self.contacts.count(), self.before[0] + 1)
        self.assertEqual(self.contacts.get(pk=response.json()["id"]).outcome, "slot_agreed")
        self.assertEqual(self.bookings.count(), self.before[1] + 1)
        self.assertEqual(self.send(slot_id=self.body['slot_id'] + 1).status_code, 409)

    def test_lost_slot_rolls_back_contact(self):
        ScheduleSlot.objects.filter(pk=self.body["slot_id"]).update(status=ScheduleSlot.Status.BUSY)
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual((self.contacts.count(), self.bookings.count()), self.before)

    def test_stale_forbidden_or_unconfirmed(self):
        for changed in (dict(confirmed=False), dict(outcome="no_answer"), dict(slot_revision="stale"), dict(context_hash="stale"),
                        dict(step_id=self.body["step_id"] + 1), dict(note="text")):
            self.assertIn(self.send(**changed).status_code, (400, 409))
        self.route.patient.contact_allowed = False
        self.route.patient.save(update_fields=["contact_allowed"])
        self.assertIn(self.send().status_code, (403, 409))
        self.assertEqual((self.contacts.count(), self.bookings.count()), self.before)

    def test_priorities_after_other_filters(self):
        result = self.client.get("/api/admin/patients/?booking=cancelled").json()
        self.assertGreater(result["count"], 0)
        self.assertEqual(sum(result["facets"]["priorities"].values()), result["count"])
        result = self.client.get("/api/admin/patients/?priority=none").json()
        self.assertEqual(result["count"], result["facets"]["priorities"]["none"])
        self.assertGreater(sum(result["facets"]["priorities"].values()), result["count"])
