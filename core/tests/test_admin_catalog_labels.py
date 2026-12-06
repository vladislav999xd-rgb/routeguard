"""The schedule names only fixed synthetic catalogue entries to front desk staff."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.demo import create_demo_workspace
from core.models import Membership, ScheduleSlot


class AdminCatalogueLabelsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("front-desk-catalogue")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)

    def test_seeded_slot_uses_actual_synthetic_catalogue_labels(self):
        client = APIClient()
        client.force_authenticate(self.user)
        slot = ScheduleSlot.objects.filter(workspace=self.workspace).select_related("service", "facility", "specialist").first()
        result = client.get(f"/api/admin/schedule/?date={slot.starts_at.date().isoformat()}")
        self.assertEqual(result.status_code, 200)
        row = next(item for item in result.data if item["id"] == slot.pk)
        self.assertEqual(row["service_name"], slot.service.name)
        self.assertEqual(row["facility_name"], slot.facility.name)
        self.assertEqual(row["specialist_name"], slot.specialist.full_name)
        catalogue = client.get("/api/admin/services/")
        self.assertEqual(catalogue.status_code, 200)
        self.assertIn({"id": slot.service_id, "name": slot.service.name}, catalogue.data)
        filtered = client.get(f"/api/admin/schedule/?date={slot.starts_at.date().isoformat()}&service_id={slot.service_id}")
        self.assertEqual(filtered.status_code, 200)
        self.assertTrue(all(item["service"] == slot.service_id for item in filtered.data))

    def test_unapproved_free_text_stays_hidden(self):
        slot = ScheduleSlot.objects.filter(workspace=self.workspace).select_related("service", "facility", "specialist").first()
        slot.service.name = "SYNTHETIC_CLINICAL_SECRET_2_1"
        slot.service.save(update_fields=["name"])
        client = APIClient()
        client.force_authenticate(self.user)
        result = client.get(f"/api/admin/schedule/?date={slot.starts_at.date().isoformat()}")
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("SYNTHETIC_CLINICAL_SECRET_2_1", str(result.data))
