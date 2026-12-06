"""Synthetic exchange is evidence for coordination, never medical completion."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from core.ai_monitor import monitor_route
from core.appointment_sync import reconcile_route_appointments, record_synthetic_appointment_event
from core.clinical_models import ClinicalDeadlineProposal
from core.clinical_deadlines import checksum
from core.exceptions import DomainError
from core.models import (
    Appointment, AppointmentFeedEvent, Facility, Membership, Patient, Route, RouteStep, ScheduleSlot,
    Service, Specialist, Study, Task, Workspace,
)
from core.services import book_slot, reschedule_appointment, save_contact, update_patient_contact


class AppointmentSyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = Workspace.objects.create(name="Synthetic exchange", kind=Workspace.Kind.DEMO,
                                                 demo_date=date(2026, 12, 6))
        cls.patient = Patient.objects.create(workspace=cls.workspace, code="SYN-001",
                                             full_name="Синтетический Пациент", birth_date=date(1990, 1, 1))
        cls.service = Service.objects.create(workspace=cls.workspace, name="Синтетическая услуга")
        cls.study = Study.objects.create(workspace=cls.workspace, patient=cls.patient, uid="SYN-001",
                                         study_type="Учебное исследование", study_date=cls.workspace.demo_date,
                                         conclusion="Синтетический учебный контекст")
        cls.route = Route.objects.create(workspace=cls.workspace, patient=cls.patient, study=cls.study,
                                         status=Route.Status.ACTIVE, due_date=date(2026, 12, 20))
        cls.step = RouteStep.objects.create(workspace=cls.workspace, route=cls.route, sequence=1,
                                            predecessor_sequences=[], service=cls.service,
                                            title="Синтетический этап", due_date=date(2026, 12, 20))
        cls.admin = get_user_model().objects.create_user("exchange-admin", password="local-test-only")
        cls.front_desk = get_user_model().objects.create_user("exchange-front-desk", password="local-test-only")
        Membership.objects.create(workspace=cls.workspace, user=cls.admin, role=Membership.Role.ADMIN)
        Membership.objects.create(workspace=cls.workspace, user=cls.front_desk, role=Membership.Role.FRONT_DESK)

    @staticmethod
    def when(day=15, hour=10):
        return timezone.make_aware(datetime(2026, 12, day, hour))

    def send(self, event_uid="event-1", appointment_uid="appointment-1", state="scheduled", *,
             starts_at=None, observed_at=None, step=True, booking_actor="doctor", assignment_uid=""):
        return record_synthetic_appointment_event(self.workspace, self.admin, {
            "event_uid": event_uid, "appointment_uid": appointment_uid,
            "patient_id": self.patient.pk, "service_id": self.service.pk,
            "step_id": self.step.pk if step else None, "assignment_uid": assignment_uid,
            "state": state, "booking_actor": booking_actor,
            "starts_at": starts_at if starts_at is not None else (self.when() if state in {"scheduled", "rescheduled"} else None),
            "observed_at": observed_at or self.when(6, 8),
        })

    def state(self):
        return reconcile_route_appointments(self.workspace, self.route.pk)["steps"][0]["state"]

    def test_existing_bookings_from_any_actor_suppress_duplicate_booking_task(self):
        for actor in ("doctor", "patient", "front_desk"):
            with self.subTest(actor=actor):
                AppointmentFeedEvent.objects.all().delete()
                self.send(event_uid=f"event-{actor}", booking_actor=actor)
                self.assertEqual(self.state(), "scheduled")
                monitor_route(self.workspace, self.route.pk)
                self.assertFalse(Task.objects.filter(route=self.route, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).exists())

    def test_cancellation_reschedule_and_repeat_problem_have_one_open_follow_up(self):
        self.send(state="cancelled")
        self.assertEqual(self.state(), "cancelled")
        self.assertEqual(Task.objects.filter(route=self.route, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)
        self.send(event_uid="event-2", state="rescheduled", observed_at=self.when(6, 9))
        self.assertEqual(self.state(), "scheduled")
        self.assertEqual(Task.objects.filter(route=self.route, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 0)
        self.send(event_uid="event-3", state="cancelled", observed_at=self.when(6, 10))
        self.assertEqual(self.state(), "cancelled")
        self.assertEqual(Task.objects.filter(route=self.route, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)
        monitor_route(self.workspace, self.route.pk)
        self.assertEqual(Task.objects.filter(route=self.route, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)

    def test_attendance_never_completes_medical_step(self):
        self.send(state="attended")
        self.assertEqual(self.state(), "attendance_unconfirmed")
        self.step.refresh_from_db()
        self.assertEqual(self.step.status, RouteStep.Status.PENDING)
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).count(), 1)

    def test_outside_window_unknown_and_no_show_are_distinct(self):
        self.send(starts_at=self.when(21))
        self.assertEqual(self.state(), "out_of_window")
        self.assertTrue(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).exists())
        self.send(event_uid="event-2", state="unknown", observed_at=self.when(6, 9))
        self.assertEqual(self.state(), "unknown")
        self.send(event_uid="event-3", state="missed", observed_at=self.when(6, 10))
        self.assertEqual(self.state(), "missed")
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)

    def test_past_booking_without_attendance_status_is_unknown_not_missed(self):
        self.send(starts_at=self.when(5))
        self.assertEqual(self.state(), "unknown")
        self.assertFalse(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).exists())
        self.assertTrue(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).exists())

    def test_unlinked_or_multiple_bookings_require_review(self):
        self.send(step=False)
        self.assertEqual(self.state(), "ambiguous")
        self.assertFalse(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).exists())
        AppointmentFeedEvent.objects.all().delete()
        self.send()
        self.send(event_uid="event-2", appointment_uid="appointment-2")
        self.assertEqual(self.state(), "ambiguous")
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).count(), 1)

    def test_assignment_identifier_matches_known_step_without_step_id(self):
        ClinicalDeadlineProposal.objects.create(workspace=self.workspace, study=self.study,
            step=self.step, assignment_id="ASSIGN-001", source_hash=checksum(self.study.conclusion),
            assignment={"id": "ASSIGN-001"})
        self.send(step=False, assignment_uid="ASSIGN-001")
        # A known identifier is insufficient without medical approval.
        self.assertEqual(self.state(), "ambiguous")
        self.assertTrue(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).exists())

    def test_changed_step_service_invalidates_old_event_mapping(self):
        self.send()
        self.assertEqual(self.state(), "scheduled")
        new_service = Service.objects.create(workspace=self.workspace, name="Новая синтетическая услуга")
        self.step.service = new_service
        self.step.save(update_fields=["service"])
        self.assertEqual(self.state(), "ambiguous")
        monitor_route(self.workspace, self.route.pk)
        self.assertTrue(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).exists())

    def test_changed_assignment_identifier_invalidates_old_event_mapping(self):
        proposal = ClinicalDeadlineProposal.objects.create(workspace=self.workspace, study=self.study,
            step=self.step, assignment_id="ASSIGN-001", source_hash=checksum(self.study.conclusion),
            assignment={"id": "ASSIGN-001"})
        with patch("core.clinical_deadlines.approved_deadline_for_assignment", return_value="2026-12-20"):
            self.send(assignment_uid="ASSIGN-001")
            # The mapping is known, but the clinical window remains unapproved.
            self.assertEqual(self.state(), "medical_review")
        proposal.assignment_id = "ASSIGN-002"
        proposal.save(update_fields=["assignment_id"])
        with patch("core.clinical_deadlines.approved_deadline_for_assignment", return_value="2026-12-20"):
            self.assertEqual(self.state(), "ambiguous")

    def test_changed_conclusion_invalidates_old_approved_assignment_mapping(self):
        ClinicalDeadlineProposal.objects.create(workspace=self.workspace, study=self.study,
            step=self.step, assignment_id="ASSIGN-001", source_hash=checksum(self.study.conclusion),
            assignment={"id": "ASSIGN-001"})
        with patch("core.clinical_deadlines.approved_deadline_for_assignment", return_value="2026-12-20"):
            self.send(assignment_uid="ASSIGN-001")
            self.assertEqual(self.state(), "medical_review")
            self.study.conclusion = "Изменённый синтетический источник"
            self.study.save(update_fields=["conclusion"])
            self.assertEqual(self.state(), "ambiguous")

    def test_parallel_cancelled_steps_keep_distinct_follow_up_tasks(self):
        second = RouteStep.objects.create(workspace=self.workspace, route=self.route, sequence=2,
                                          predecessor_sequences=[], service=self.service,
                                          title="Параллельный синтетический этап", due_date=date(2026, 12, 20))
        self.send(state="cancelled")
        record_synthetic_appointment_event(self.workspace, self.admin, {
            "event_uid": "event-parallel", "appointment_uid": "appointment-parallel",
            "patient_id": self.patient.pk, "service_id": self.service.pk, "step_id": second.pk,
            "state": "cancelled", "observed_at": self.when(6, 9),
        })
        titles = list(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN)
                      .values_list("title", flat=True))
        self.assertEqual(len(titles), 2)
        self.assertTrue(any(f"этап {self.step.pk}" in title for title in titles))
        self.assertTrue(any(f"этап {second.pk}" in title for title in titles))
        monitor_route(self.workspace, self.route.pk)
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 2)

    def test_dependency_conflict_never_completes_or_rebooks(self):
        second = RouteStep.objects.create(workspace=self.workspace, route=self.route, sequence=2,
                                          predecessor_sequences=[1], service=self.service,
                                          title="Второй синтетический этап", due_date=date(2026, 12, 20))
        record_synthetic_appointment_event(self.workspace, self.admin, {
            "event_uid": "event-dependency", "appointment_uid": "appointment-dependency",
            "patient_id": self.patient.pk, "service_id": self.service.pk, "step_id": second.pk,
            "state": "scheduled", "starts_at": self.when(), "observed_at": self.when(6, 8),
        })
        states = {row["step_id"]: row["state"] for row in reconcile_route_appointments(self.workspace, self.route.pk)["steps"]}
        self.assertEqual(states[second.pk], "dependency_conflict")
        second.refresh_from_db()
        self.assertEqual(second.status, RouteStep.Status.PENDING)

    def test_physician_books_sequential_visits_then_patient_misses_first(self):
        """Advance booking is not a false alarm; a real missed visit is."""
        second = RouteStep.objects.create(
            workspace=self.workspace, route=self.route, sequence=2,
            predecessor_sequences=[1], service=self.service,
            title="Следующий синтетический этап", due_date=date(2026, 12, 20),
        )
        self.send(starts_at=self.when(15))
        record_synthetic_appointment_event(self.workspace, self.admin, {
            "event_uid": "doctor-booked-second", "appointment_uid": "doctor-second",
            "patient_id": self.patient.pk, "service_id": self.service.pk,
            "step_id": second.pk, "state": "scheduled", "booking_actor": "doctor",
            "starts_at": self.when(17), "observed_at": self.when(6, 9),
        })
        states = {row["step_id"]: row["state"] for row in
                  reconcile_route_appointments(self.workspace, self.route.pk)["steps"]}
        self.assertEqual(states, {self.step.pk: "scheduled", second.pk: "scheduled"})
        monitor_route(self.workspace, self.route.pk)
        self.assertFalse(self.route.tasks.filter(status=Task.Status.OPEN).exists())

        self.send(event_uid="doctor-missed-first", state="missed", observed_at=self.when(16))
        states = {row["step_id"]: row["state"] for row in
                  reconcile_route_appointments(self.workspace, self.route.pk)["steps"]}
        self.assertEqual(states[self.step.pk], "missed")
        self.assertEqual(states[second.pk], "dependency_conflict")
        monitor_route(self.workspace, self.route.pk)
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).count(), 1)
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).count(), 1)
        self.step.refresh_from_db()
        self.assertEqual(self.step.status, RouteStep.Status.PENDING)
        self.assertEqual(second.status, RouteStep.Status.PENDING)

    def test_future_dependent_booking_still_requires_earlier_predecessor_slot(self):
        second = RouteStep.objects.create(
            workspace=self.workspace, route=self.route, sequence=2,
            predecessor_sequences=[1], service=self.service,
            title="Следующий синтетический этап", due_date=date(2026, 12, 20),
        )
        self.send(starts_at=self.when(17))
        record_synthetic_appointment_event(self.workspace, self.admin, {
            "event_uid": "doctor-booked-second", "appointment_uid": "doctor-second",
            "patient_id": self.patient.pk, "service_id": self.service.pk,
            "step_id": second.pk, "state": "scheduled", "booking_actor": "doctor",
            "starts_at": self.when(15), "observed_at": self.when(6, 9),
        })
        states = {row["step_id"]: row["state"] for row in
                  reconcile_route_appointments(self.workspace, self.route.pk)["steps"]}
        self.assertEqual(states[self.step.pk], "scheduled")
        self.assertEqual(states[second.pk], "dependency_conflict")
        self.assertEqual(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN).count(), 1)

        self.send(event_uid="doctor-moved-first", state="rescheduled",
                  starts_at=self.when(14), observed_at=self.when(6, 10))
        states = {row["step_id"]: row["state"] for row in
                  reconcile_route_appointments(self.workspace, self.route.pk)["steps"]}
        self.assertEqual(states, {self.step.pk: "scheduled", second.pk: "scheduled"})
        self.assertFalse(self.route.tasks.filter(status=Task.Status.OPEN).exists())

    def test_event_idempotency_scope_and_authorization(self):
        event = self.send()
        self.assertEqual(self.send().pk, event.pk)
        self.assertEqual(AppointmentFeedEvent.objects.count(), 1)
        with self.assertRaises(DomainError):
            self.send(state="cancelled")
        with self.assertRaises(DomainError):
            record_synthetic_appointment_event(self.workspace, self.front_desk, {
                "event_uid": "denied", "appointment_uid": "denied",
            })
        other = Workspace.objects.create(name="Other synthetic", kind=Workspace.Kind.DEMO)
        Membership.objects.create(workspace=other, user=self.admin, role=Membership.Role.ADMIN)
        with self.assertRaises(DomainError):
            record_synthetic_appointment_event(other, self.admin, {
                "event_uid": "foreign", "appointment_uid": "foreign", "patient_id": self.patient.pk,
                "service_id": self.service.pk, "state": "cancelled", "observed_at": self.when(6, 8),
            })
        for invalid_id in ("1", -1, True):
            with self.assertRaises(DomainError):
                record_synthetic_appointment_event(self.workspace, self.admin, {
                    "event_uid": "invalid-id", "appointment_uid": "invalid-id", "patient_id": invalid_id,
                    "service_id": self.service.pk, "state": "cancelled", "observed_at": self.when(6, 8),
                })

    def test_patient_contact_requires_consent_and_demo_number(self):
        patient = update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
            contact_phone="DEMO-0001", contact_allowed=True, preferred_contact_method="phone",
            preferred_contact_time="morning", communication_restriction="preferred_time_only")
        self.assertEqual(patient.contact_phone, "DEMO-0001")
        for phone in ("+79000000000", "DEMO-1"):
            with self.assertRaises(DomainError):
                update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
                    contact_phone=phone, contact_allowed=True, preferred_contact_method="phone",
                    preferred_contact_time="morning", communication_restriction="none")
        with self.assertRaises(DomainError):
            update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
                contact_phone="DEMO-0001", contact_allowed=False, preferred_contact_method="none",
                preferred_contact_time="any", communication_restriction="none")
        self.assertEqual(update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
            contact_phone="", contact_allowed=False, preferred_contact_method="none",
            preferred_contact_time="any", communication_restriction="do_not_contact").contact_phone, "")

    def test_front_desk_cannot_record_call_without_permission(self):
        with self.assertRaises(DomainError):
            save_contact(self.workspace, self.route.pk, "reached", "", None, self.front_desk)
        update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
            contact_phone="DEMO-0001", contact_allowed=True, preferred_contact_method="phone",
            preferred_contact_time="any", communication_restriction="none")
        saved = save_contact(self.workspace, self.route.pk, "reached", "", None, self.front_desk)
        self.assertEqual(saved.outcome, "reached")
        update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
            contact_phone="", contact_allowed=False, preferred_contact_method="none",
            preferred_contact_time="any", communication_restriction="do_not_contact")
        with self.assertRaises(DomainError):
            save_contact(self.workspace, self.route.pk, "reached", "", None, self.front_desk)

    def test_patient_claims_create_one_review_task_without_completing_step(self):
        update_patient_contact(self.workspace, self.patient.pk, self.front_desk,
            contact_phone="DEMO-0001", contact_allowed=True, preferred_contact_method="phone",
            preferred_contact_time="any", communication_restriction="none")
        for outcome in ("no_suitable_time", "already_booked", "examined_elsewhere", "reschedule_requested"):
            with self.subTest(outcome=outcome):
                save_contact(self.workspace, self.route.pk, outcome, "", None, self.front_desk)
                save_contact(self.workspace, self.route.pk, outcome, "", None, self.front_desk)
                self.assertEqual(self.route.tasks.filter(kind=Task.Kind.REVIEW, status=Task.Status.OPEN,
                    title__in={
                        "no_suitable_time": ["Проверить варианты времени записи"],
                        "already_booked": ["Сверить сообщение пациента о существующей записи"],
                        "examined_elsewhere": ["Проверить подтверждение посещения в другой организации"],
                        "reschedule_requested": ["Проверить запрос на перенос посещения"],
                    }[outcome]).count(), 1)
                self.step.refresh_from_db()
                self.assertEqual(self.step.status, RouteStep.Status.PENDING)

    def test_local_reschedule_is_atomic_and_keeps_history(self):
        facility = Facility.objects.create(workspace=self.workspace, name="Синтетическое учреждение")
        specialist = Specialist.objects.create(workspace=self.workspace, full_name="Синтетический специалист",
                                               service=self.service)
        old_slot = ScheduleSlot.objects.create(workspace=self.workspace, service=self.service,
            specialist=specialist, facility=facility, starts_at=self.when(15))
        new_slot = ScheduleSlot.objects.create(workspace=self.workspace, service=self.service,
            specialist=specialist, facility=facility, starts_at=self.when(16))
        late_slot = ScheduleSlot.objects.create(workspace=self.workspace, service=self.service,
            specialist=specialist, facility=facility, starts_at=self.when(21))
        old_id = book_slot(self.workspace, self.step.pk, old_slot.pk, self.admin)["appointment_id"]
        outsider = get_user_model().objects.create_user("exchange-outsider", password="local-test-only")
        with self.assertRaises(DomainError):
            reschedule_appointment(self.workspace, old_id, new_slot.pk, outsider)
        with self.assertRaises(DomainError):
            reschedule_appointment(self.workspace, old_id, late_slot.pk, self.admin)
        self.assertEqual(Appointment.objects.get(pk=old_id).status, Appointment.Status.SCHEDULED)
        response = reschedule_appointment(self.workspace, old_id, new_slot.pk, self.admin, "reschedule-1")
        self.assertEqual(reschedule_appointment(self.workspace, old_id, new_slot.pk, self.admin, "reschedule-1"), response)
        self.assertEqual(Appointment.objects.get(pk=old_id).status, Appointment.Status.CANCELLED)
        self.assertEqual(Appointment.objects.get(pk=response["appointment_id"]).status, Appointment.Status.SCHEDULED)
        old_slot.refresh_from_db(); new_slot.refresh_from_db(); self.step.refresh_from_db()
        self.assertEqual(old_slot.status, ScheduleSlot.Status.FREE)
        self.assertEqual(new_slot.status, ScheduleSlot.Status.BUSY)
        self.assertEqual(self.step.status, RouteStep.Status.SCHEDULED)
        self.assertEqual(self.state(), "scheduled")
