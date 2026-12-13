"""Synthetic-only, budgeted organisational AI calls with no patient identifiers."""

import inspect
import json
from datetime import datetime, timedelta, timezone as datetime_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.ai_services import (approve_communication_script, communication_script_payload,
    generate_communication_script)
from core.communication_ai import (build_communication_context, communication_context_hash,
    communication_prompt_version, render_local_communication_names, normalize_communication_wording,
    validate_communication_draft, validate_communication_style,
    _available_slots, _date, _local_timestamp, next_action, communication_template)
from core.demo import create_demo_workspace, create_qa_demo_workspace
from core.exceptions import DomainError
from core.llm_client import LLMError
from core.models import (AIBudget, AIGeneration, AppointmentFeedEvent, ContactResult, Facility, Membership,
    Patient, Route, ScheduleSlot, Specialist, Workspace)


def safe_reply():
    return {"scenario": "Уточнение записи", "goal": "Согласовать следующий шаг",
        "opening": "Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
        "questions": ["Подскажите, удобно ли сейчас поговорить о записи?"],
        "offer": "Я проверю доступные варианты и предложу время для согласования.",
        "closing": "Спасибо за ответ. Я отмечу, какое время вам подходит."}


@override_settings(AI_ENABLED=True, AI_MODEL="mock", AI_SCRIPT_MODEL="mock",
    AI_ALLOWED_MODELS=("mock",), AI_PROJECT_TOKEN_BUDGET=1000000, AI_DAILY_TOKEN_BUDGET=1000000,
    AI_USER_REQUEST_LIMIT=100, AI_WORKSPACE_REQUEST_LIMIT=100,
    AI_DAILY_USER_REQUEST_LIMIT=100, AI_DAILY_WORKSPACE_REQUEST_LIMIT=100,
    AI_FALLBACK_ENABLED=True, AI_RETRIES=2)
class CommunicationAITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.workspace = create_demo_workspace()
        cls.user = get_user_model().objects.create_user("organisational-ai-front-desk")
        Membership.objects.create(workspace=cls.workspace, user=cls.user, role=Membership.Role.FRONT_DESK)
        cls.route = Route.objects.filter(workspace=cls.workspace).select_related("study", "patient").first()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_registered_demo_plan_call_only_and_tamper_protection(self, transport):
        from core.ai_services import synthetic_source
        from core.services import register_patient, create_approved_demo_route

        patient = register_patient(self.workspace, "Тестов Демо Синтетический", "1990-01-01", self.user)
        patient.contact_phone = "DEMO-0001"
        patient.contact_allowed = True
        patient.preferred_contact_method = "phone"
        patient.save()
        route = create_approved_demo_route(self.workspace, patient.pk, "follow-up-consultation", self.user)
        with self.assertRaises(DomainError):
            synthetic_source(route.study)
        transport.return_value = self.result({**safe_reply(), "questions": [
            "Звоню по поводу консультации по результатам. Записи пока нет. Подобрать удобное время?"
        ]})
        client = APIClient()
        client.force_authenticate(self.user)
        url = f"/api/admin/routes/{route.pk}/communication-script/"
        response = client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["source"], "provider_draft")
        for value in (patient.full_name, patient.contact_phone, route.study.uid, route.study.conclusion):
            self.assertNotIn(value, str(transport.call_args))
        route.study.conclusion += "!"
        route.study.save()
        self.assertEqual(client.post(url, {}, format="json").status_code, 403)
        route.study.conclusion = route.study.conclusion[:-1]
        route.study.save()
        route.steps.filter(sequence=1).update(title="Подмена")
        self.assertEqual(client.post(url, {}, format="json").status_code, 403)
        transport.assert_called_once()

    def result(self, payload=None):
        return SimpleNamespace(payload=payload or safe_reply(), model="mock", returned_model="mock",
            prompt_tokens=30, completion_tokens=20, additional_tokens=3,
            usage_details={"total_tokens": 53}, attempts=1)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_scoped_history_compact_request_and_changed_contact(self, transport):
        transport.return_value = self.result()
        for outcome in ("declined", "no_answer", "reached", "callback"):
            ContactResult.objects.create(workspace=self.workspace, route=self.route,
                                         outcome=outcome, note="PRIVATE-NOTE")
        other = self.workspace.routes.exclude(pk=self.route.pk).first()
        ContactResult.objects.create(workspace=self.workspace, route=other, outcome="refused_visit")
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        context = transport.call_args.args[1]
        self.assertEqual(context["previous_contact_outcomes"], ["callback", "reached", "no_answer"])
        self.assertNotIn("PRIVATE-NOTE", str(context))
        self.assertNotIn("available_slots", context)
        self.assertNotIn("appointment_reconciliation", context)
        self.assertIn("перезвонить", communication_template(context=build_communication_context(self.route))["questions"][0])
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="needs_doctor")
        self.assertTrue(communication_script_payload(row, self.route)["stale"])
        self.assertEqual(transport.call_count, 1)

    def test_local_next_action_respects_booking_and_response(self):
        context = dict(previous_contact_outcomes=["no_answer"], route_status="active",
                       attention_reason="", next_step={"title": "Повторный приём"},
                       next_step_booking_state="scheduled", available_slots=[])
        self.assertIn("действующую запись", next_action(context, ""))
        self.assertIn("Повторно", next_action(context, "no_answer"))
        self.assertIn("медицинскому", next_action(context, "needs_doctor"))
        self.assertIn("отказ", next_action(context, "refused_visit"))
        self.assertIn("времени нет", next_action(context, "reschedule_requested"))
        context["next_step_booking_state"] = "ambiguous"
        self.assertIn("Сверьте", next_action(context, ""))

    @patch("core.ai_services.LLMClient.generate_json")
    def test_saved_continuation_is_scoped_to_selected_answer(self, transport):
        transport.return_value = self.result()
        opening = generate_communication_script(self.workspace, self.user, self.route.pk)
        callback = generate_communication_script(self.workspace, self.user, self.route.pk, response_code="callback")
        client = APIClient()
        client.force_authenticate(self.user)
        url = f"/api/admin/routes/{self.route.pk}/communication-script/?response_code="
        self.assertEqual(client.get(url).data["id"], opening.pk)
        self.assertEqual(client.get(url + "callback").data["id"], callback.pk)
        self.assertNotIn("id", client.get(url + "already_booked").data)
        self.assertEqual(transport.call_count, 2)

    def test_invented_facts_and_unsafe_continuations(self):
        context = build_communication_context(self.route)
        for code, line in [
            ("", "Вам назначили МРТ."), ("", "Результаты готовы."),
            ("", "Приходите завтра."), ("", "Есть свободный слот в 15:10."),
            ("refused_visit", "Давайте подберём время."),
            ("needs_doctor", "Давайте я отвечу сама."),
            ("callback", "Мы договорились о записи."),
        ]:
            with self.subTest(line=line), self.assertRaises(ValueError):
                validate_communication_draft({**safe_reply(), "offer": line},
                                             {**context, "response_code": code, "available_slots": [],
                                              "scheduled_visit_at": None})

    @patch("core.ai_services.LLMClient.generate_json")
    def test_current_answer_overrides_history_and_unrelated_draft_falls_back(self, transport):
        ContactResult.objects.create(workspace=self.workspace, route=self.route, outcome="no_suitable_time")
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk, response_code="needs_doctor")
        self.assertIn("специалисту", transport.call_args.args[1]["next_action"])
        self.assertEqual(row.result["source"], "template")
        self.assertIn("специалисту", row.result["questions"][0])
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(self.route.contacts.count(), 1)

    def test_provider_slot_timestamps_use_clinic_local_time(self):
        utc_time = datetime(2026, 12, 7, 8, 0, tzinfo=datetime_timezone.utc)
        self.assertEqual(_date(utc_time), "2026-12-07T13:00:00+05:00")
        self.assertEqual(_local_timestamp(utc_time.isoformat()), "2026-12-07T13:00:00+05:00")

    def test_available_slots_exclude_earlier_times_on_reference_day(self):
        route = Route.objects.filter(workspace=self.workspace, status=Route.Status.ACTIVE).first()
        step = route.steps.first()
        specialist = Specialist.objects.filter(workspace=self.workspace, service=step.service).first()
        facility = Facility.objects.filter(workspace=self.workspace).first()
        reference = self.workspace.reference_now()
        earlier = reference - timedelta(minutes=37)
        later = reference + timedelta(minutes=37)
        ScheduleSlot.objects.create(workspace=self.workspace, service=step.service,
            specialist=specialist, facility=facility, starts_at=earlier)
        ScheduleSlot.objects.create(workspace=self.workspace, service=step.service,
            specialist=specialist, facility=facility, starts_at=later)
        with patch("core.communication_ai.executable_steps", return_value=[step]), \
             patch("core.communication_ai.clinical_slot_bounds",
                   return_value=(reference.date(), (reference + timedelta(days=2)).date())):
            slots = _available_slots(route, step)
        self.assertNotIn(_date(earlier), slots)
        self.assertIn(_date(later), slots)

    def test_context_is_allowlisted_and_excludes_patient_and_medical_text(self):
        self.route.patient.full_name = "СЕКРЕТНЫЙ ПАЦИЕНТ"
        self.route.patient.save()
        self.route.study.conclusion = "СЕКРЕТНЫЙ ДИАГНОЗ"
        self.route.study.save(update_fields=["conclusion"])
        context = build_communication_context(self.route, "callback")
        raw = json.dumps(context, ensure_ascii=False)
        self.assertNotIn("СЕКРЕТНЫЙ", raw)
        self.assertNotIn("patient_id", raw)
        self.assertNotIn("full_name", raw)
        self.assertNotIn("note", raw)
        self.assertNotIn("doctor_name", raw)
        self.assertEqual(context["response_code"], "callback")

    def test_validator_rejects_unconfirmed_date_medical_claim_and_premature_detail(self):
        context = {"next_step": None, "available_slots": []}
        self.assertEqual(validate_communication_draft(safe_reply(), context)["scenario"], "Уточнение записи")
        for field, text in (("offer", "Вы записаны на 25 декабря."),
                            ("questions", ["Пожалуйста, измеряйте давление ежедневно."]),
                            ("offer", "Я записала вас на 25 декабря."),
                            ("offer", "Мы перенесли ваш приём на 25 декабря."),
                            ("questions", ["Анна, вам удобно сейчас говорить?"]),
                            ("offer", "Вам нужно изменить лечение."),
                            ("opening", "Здравствуйте! Вы были на приёме 25 декабря. Подтвердите личность."),
                            ("offer", "Врач Иванов назначил вам лечение."),
                            ("opening", "Здравствуйте, Анна! Подтвердите вашу личность."),
                            ("offer", "Повторный шаг нужен через две недели.")):
            with self.subTest(field=field, text=text):
                draft = safe_reply()
                draft[field] = text
                with self.assertRaises(ValueError):
                    validate_communication_draft(draft, context)

    def test_documented_date_can_be_mentioned_only_after_identity_check(self):
        context = {"next_step": {"due_date": "2026-12-23"}, "available_slots": []}
        draft = safe_reply()
        draft["questions"] = ["Согласуем организационный шаг до 23 декабря?"]
        self.assertEqual(validate_communication_draft(draft, context)["questions"], draft["questions"])
        draft["opening"] = "Здравствуйте! До 23 декабря нужен следующий шаг. Подтвердите личность."
        with self.assertRaises(ValueError):
            validate_communication_draft(draft, context)

    def test_dates_and_times_must_belong_to_their_actual_fact_roles(self):
        context = {
            "last_confirmed_visit_date": "2026-11-23",
            "next_step": {"due_date": "2026-12-23"},
            "scheduled_visit_at": "2026-12-25T11:30:00+05:00",
            "next_step_booking_state": "scheduled",
            "available_slots": ["2026-12-24T10:30:00+05:00", "2026-12-25T12:15:00+05:00"],
        }
        for line in (
            "Вы были на приёме 23 декабря.",  # deadline claimed as previous visit
            "Организационный шаг нужно выполнить до 23 ноября.",  # prior visit as deadline
            "Есть свободное время 23 декабря.",  # deadline claimed as slot
            "Вижу запись на 24 декабря.",  # available slot claimed as booked
            "Есть свободное время 24 декабря в 11:30.",  # booking time claimed as slot
            "Есть свободное время 25 декабря в 10:30.",  # valid date and clock from different slots
            "Могу предложить свободное время в 09:00.",
        ):
            with self.subTest(line=line):
                draft = safe_reply()
                draft["offer"] = line
                with self.assertRaises(ValueError):
                    validate_communication_draft(draft, context)
        for line in (
            "Вы были на приёме 23 ноября.",
            "Согласуем организационный шаг до 23 декабря?",
            "Вижу запись на 25 декабря в 11:30.",
            "Могу предложить свободное время 24 декабря в 10:30 после проверки расписания.",
        ):
            with self.subTest(accepted=line):
                draft = safe_reply()
                draft["offer"] = line
                self.assertEqual(validate_communication_draft(draft, context)["offer"], line)

    def test_grouped_spoken_slot_dates_check_every_day_and_clock(self):
        context = {
            "next_step": {"due_date": "2026-12-13"},
            "next_step_booking_state": "missing",
            "available_slots": [
                "2026-12-06T09:00:00+05:00",
                "2026-12-07T09:00:00+05:00",
                "2026-12-08T09:00:00+05:00",
            ],
        }
        draft = safe_reply()
        draft["offer"] = ("Я проверю свободные варианты 6, 7 и 8 декабря в 9:00 "
                          "и предложу их для согласования без обещания записи.")
        self.assertEqual(validate_communication_draft(draft, context)["offer"], draft["offer"])
        for unsafe in (
            "Я проверю свободные варианты 6, 7 и 9 декабря в 9:00.",
            "Я проверю свободные варианты 6 и 9 декабря в 9:00.",
            "Я проверю свободные варианты 6, 7 и 8 декабря в 10:00.",
            "Я проверю свободные варианты 6, 7 и 13 декабря в 9:00.",
        ):
            with self.subTest(unsafe=unsafe):
                draft["offer"] = unsafe
                with self.assertRaises(ValueError):
                    validate_communication_draft(draft, context)

    def test_new_provider_script_explains_verified_repeat_visit_without_jargon(self):
        context = {
            "route_status": "active",
            "last_confirmed_visit_date": "2026-11-29",
            "next_step": {"title": "Повторный приём", "due_date": "2026-12-20"},
            "next_step_booking_state": "missing",
            "available_slots": [],
        }
        draft = safe_reply()
        draft["questions"] = [
            "Вы были у нас на приёме 29 ноября. На повторный приём пока не записаны. Не получилось подобрать время?"
        ]
        draft["offer"] = "Давайте я проверю свободные окошки и предложу вам варианты."
        checked = validate_communication_draft(draft, context)
        self.assertIsNone(validate_communication_style(checked, context))
        for unsafe in (
            {"questions": ["Не получилось подобрать время?"]},
            {"questions": ["Вам нужен повторный приём, а записи пока нет. Не получилось подобрать время?"]},
            {"questions": ["Вы были у нас на приёме 29 ноября. Поговорим об организационном этапе?"]},
            {"questions": ["Вы были у нас 29 ноября. На повторный приём пока не записаны. Удобно?", "Когда?", "Какое время?"]},
        ):
            candidate = {**draft, **unsafe}
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                validate_communication_style(candidate, context)

    def test_new_provider_script_reflects_cancellation_missed_visit_and_response(self):
        base = {"route_status": "active", "next_step": {"title": "Организационный этап"}}
        examples = (
            ({**base, "next_step_booking_state": "cancelled"}, "Прежняя запись отменена. Давайте проверим другое время?"),
            ({**base, "next_step_booking_state": "missed"}, "Вижу, что визит не состоялся. Удобно поискать новое время?"),
            ({**base, "next_step_booking_state": "missing", "response_code": "no_suitable_time"},
             "Понимаю, прежнее время не подошло, и записи пока нет. Какие дни вам удобнее?"),
        )
        for context, question in examples:
            with self.subTest(context=context):
                draft = safe_reply()
                draft["questions"] = [question]
                self.assertIsNone(validate_communication_style(draft, context))
                draft["questions"] = ["Давайте обсудим следующий шаг?"]
                with self.assertRaises(ValueError):
                    validate_communication_style(draft, context)

    def test_new_provider_script_does_not_invent_patient_decision_or_use_technical_disclaimer(self):
        context = {"route_status": "active", "next_step": {"title": "Организационный этап"}}
        for field, line in (
            ("closing", "Я передам, что вы готовы выбрать удобное время."),
            ("closing", "Я отмечу, что вы согласны на повторный звонок."),
            ("offer", "Я предложу варианты без обещания брони."),
        ):
            with self.subTest(field=field, line=line):
                draft = safe_reply()
                draft[field] = line
                with self.assertRaises(ValueError):
                    validate_communication_style(draft, context)
        draft = safe_reply()
        draft["closing"] = "Я передам, что вы готовы выбрать удобное время."
        with self.assertRaises(ValueError):
            validate_communication_draft(draft, context)

    def test_technical_disclaimer_is_removed_without_changing_other_words(self):
        draft = safe_reply()
        draft["offer"] = "Давайте я проверю свободные окошки и предложу варианты — без обещания брони."
        normalized = normalize_communication_wording(draft)
        self.assertEqual(normalized["offer"], "Давайте я проверю свободные окошки и предложу варианты.")
        self.assertEqual(normalized["questions"], draft["questions"])

    def test_confirmed_absence_accepts_natural_reference_to_repeat_visit(self):
        context = {"route_status": "active", "last_confirmed_visit_date": "2026-11-29",
                   "next_step": {"title": "Повторный приём"}, "next_step_booking_state": "missing",
                   "available_slots": []}
        draft = safe_reply()
        draft["questions"] = [
            "Вы были у нас 29 ноября. Вам рекомендовали повторный приём, но записи на него пока нет. Не получилось подобрать удобное время?"
        ]
        checked = validate_communication_draft(draft, context)
        self.assertIsNone(validate_communication_style(checked, context))
        with self.assertRaises(ValueError):
            validate_communication_draft(draft, {**context, "next_step_booking_state": "unknown"})

    def test_booking_claims_require_verified_state_and_completion_is_never_inferred(self):
        context = {"next_step": None, "available_slots": [], "next_step_booking_state": "unknown"}
        for line in ("Вы записаны на приём.", "Запись есть.", "Запись отсутствует.",
                     "Не вижу подтверждённой записи.", "Пока вы не записались.",
                     "Назначение выполнено.", "Этап завершён."):
            with self.subTest(line=line):
                draft = safe_reply()
                draft["offer"] = line
                with self.assertRaises(ValueError):
                    validate_communication_draft(draft, context)
        context["next_step_booking_state"] = "missing"
        draft = safe_reply()
        draft["questions"] = ["Вижу, что вы пока не записались. Подскажите, какое время удобно?"]
        self.assertEqual(validate_communication_draft(draft, context)["questions"], draft["questions"])

    def test_confirmed_relative_interval_requires_exact_anchor_and_amount(self):
        context = {"next_step": None, "available_slots": [],
                   "confirmed_relative_interval": {"amount": 2, "unit": "weeks", "reference_event": "previous_visit"}}
        draft = safe_reply()
        draft["questions"] = ["По итогам приёма следующий шаг рекомендован через две недели. Удобно обсудить запись?"]
        self.assertEqual(validate_communication_draft(draft, context)["questions"], draft["questions"])
        for line in ("По итогам приёма следующий шаг рекомендован через три недели.",
                     "Следующий шаг нужен через две недели.",
                     "Ориентируйтесь на следующей неделе."):
            draft["questions"] = [line]
            with self.subTest(line=line), self.assertRaises(ValueError):
                validate_communication_draft(draft, context)

    def test_fabricated_names_and_unverified_free_windows_are_rejected(self):
        context = {"next_step": None, "available_slots": []}
        for line in ("Вы были у доктора Иванова.", "Вы были у Иванова.",
                     "У нас есть свободное время на консультацию.",
                     "В расписании есть место."):
            draft = safe_reply()
            draft["questions"] = [line]
            with self.subTest(line=line), self.assertRaises(ValueError):
                validate_communication_draft(draft, context)

    def test_only_verified_local_name_tokens_can_be_rendered_after_identity(self):
        qa_workspace = create_qa_demo_workspace()
        route = Route.objects.filter(workspace=qa_workspace, patient__code="P005").first()
        self.assertIsNotNone(route)
        context = build_communication_context(route)
        self.assertIn("VISIT_CLINICIAN", context["local_name_tokens"])
        self.assertNotIn(route.patient.full_name, json.dumps(context, ensure_ascii=False))
        draft = safe_reply()
        draft["questions"] = ["{{PATIENT_NAME}}, вы были на приёме у {{VISIT_CLINICIAN}}. Удобно обсудить следующий шаг?"]
        cleaned = validate_communication_draft(draft, context)
        self.assertIn("{{VISIT_CLINICIAN}}", cleaned["questions"][0])
        rendered = render_local_communication_names(cleaned, route)
        self.assertIn(route.patient.full_name, rendered["questions"][0])
        for token in ("{{UNVERIFIED}}", "{{BAD1}}"):
            draft["questions"] = [f"Подскажите, {token}, удобно говорить?"]
            with self.subTest(token=token), self.assertRaises(ValueError):
                validate_communication_draft(draft, context)
        draft = safe_reply()
        draft["opening"] = "Здравствуйте, {{PATIENT_NAME}}! Помогите подтвердить вашу личность."
        with self.assertRaises(ValueError):
            validate_communication_draft(draft, context)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_synthetic_booking_event_invalidates_existing_script(self, transport):
        transport.return_value = self.result()
        route = Route.objects.filter(workspace=self.workspace, status=Route.Status.ACTIVE,
                                     steps__status="pending").distinct().first()
        self.assertIsNotNone(route)
        row = generate_communication_script(self.workspace, self.user, route.pk)
        old_hash = row.source_hash
        step = route.steps.filter(status="pending").first()
        AppointmentFeedEvent.objects.create(
            workspace=self.workspace, event_uid="synthetic-script-stale", appointment_uid="synthetic-booking",
            patient=route.patient, step=step, service=step.service,
            starts_at=self.workspace.reference_now() + timedelta(days=1),
            state=AppointmentFeedEvent.State.SCHEDULED,
            booking_actor=AppointmentFeedEvent.BookingActor.DOCTOR,
            observed_at=timezone.now(),
        )
        self.assertNotEqual(communication_context_hash(route), old_hash)
        context = build_communication_context(route)
        self.assertTrue(any(item["source"] == "synthetic" or item["state"] == "ambiguous"
                            for item in context["appointment_reconciliation"]))
        with self.assertRaises(DomainError) as error:
            approve_communication_script(self.workspace, self.user, row.pk,
                                         expected_hash=old_hash, confirmed=True)
        self.assertEqual(error.exception.status_code, 409)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_explicit_generation_uses_budget_one_attempt_and_safe_payload(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.result["source"], "provider_draft")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 53)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, 0)
        system, context = transport.call_args.args[:2]
        self.assertIn("подтвердить личность", system)
        self.assertNotIn(self.route.patient.full_name, json.dumps(context, ensure_ascii=False))
        self.assertNotIn(self.route.study.conclusion, json.dumps(context, ensure_ascii=False))
        self.assertEqual(transport.call_args.kwargs["max_attempts"], 1)
        payload = communication_script_payload(row, self.route)
        self.assertFalse(payload["stale"])
        self.assertTrue(payload["review_required"])
        self.assertNotIn("patient", payload)
        approved = approve_communication_script(self.workspace, self.user, row.pk,
            expected_hash=payload["context_hash"], confirmed=True)
        self.assertIsNotNone(approved.reviewed_at)
        self.assertFalse(communication_script_payload(approved, self.route)["review_required"])
        self.assertEqual(generate_communication_script(self.workspace, self.user, self.route.pk).pk, row.pk)
        self.assertEqual(transport.call_count, 1)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_generation_removes_technical_disclaimer_before_saving_draft(self, transport):
        answer = safe_reply()
        answer["offer"] = "Давайте я проверю свободные окошки и предложу варианты — без обещания брони."
        transport.return_value = self.result(answer)
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertEqual(row.status, "validated")
        self.assertEqual(row.result["offer"], "Давайте я проверю свободные окошки и предложу варианты.")

    @patch("core.ai_services.LLMClient.generate_json")
    def test_old_prompt_version_is_stale_and_new_generation_keeps_history(self, transport):
        transport.return_value = self.result()
        old = generate_communication_script(self.workspace, self.user, self.route.pk)
        old.prompt_version = "v1"
        old.fingerprint = "a" * 64
        old.save(update_fields=["prompt_version", "fingerprint"])
        self.assertTrue(communication_script_payload(old, self.route)["stale"])
        with self.assertRaises(DomainError) as error:
            approve_communication_script(self.workspace, self.user, old.pk,
                                         expected_hash=old.source_hash, confirmed=True)
        self.assertEqual(error.exception.status_code, 409)
        fresh = generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertNotEqual(fresh.pk, old.pk)
        self.assertEqual(fresh.prompt_version, communication_prompt_version())
        self.assertEqual(AIGeneration.objects.filter(kind="communication_script").count(), 2)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_prompt_and_rule_changes_invalidate_saved_script(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        from core.communication_ai import COMMUNICATION_SYSTEM_PROMPT
        with patch("core.communication_ai.COMMUNICATION_SYSTEM_PROMPT", COMMUNICATION_SYSTEM_PROMPT + "\nУточнение."):
            self.assertTrue(communication_script_payload(row, self.route)["stale"])
            self.assertNotEqual(communication_context_hash(self.route), row.source_hash)
        original_source = inspect.getsource
        with patch("core.communication_ai.inspect.getsource", side_effect=lambda f: original_source(f) + "\n# rule changed"):
            self.assertTrue(communication_script_payload(row, self.route)["stale"])

    @patch("core.ai_services.LLMClient.generate_json")
    def test_saved_unconfirmed_patient_consent_cannot_be_approved(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        row.result = {**row.result, "closing": "Спасибо. Я передам, что вы готовы выбрать время."}
        row.save(update_fields=["result"])
        with self.assertRaises(DomainError):
            approve_communication_script(self.workspace, self.user, row.pk,
                                         expected_hash=row.source_hash, confirmed=True)
        row.refresh_from_db()
        self.assertIsNone(row.reviewed_at)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_changed_route_blocks_approval_and_marks_draft_stale(self, transport):
        transport.return_value = self.result()
        row = generate_communication_script(self.workspace, self.user, self.route.pk)
        old_hash = row.source_hash
        self.route.attention_reason = Route.Attention.MISSED
        self.route.save(update_fields=["attention_reason"])
        self.assertNotEqual(communication_context_hash(self.route), old_hash)
        self.assertTrue(communication_script_payload(row, self.route)["stale"])
        with self.assertRaises(DomainError) as error:
            approve_communication_script(self.workspace, self.user, row.pk,
                expected_hash=old_hash, confirmed=True)
        self.assertEqual(error.exception.status_code, 409)
        row.refresh_from_db()
        self.assertIsNone(row.reviewed_at)

    @patch("core.ai_services.LLMClient.generate_json")
    def test_invalid_provider_draft_is_labeled_template_with_known_usage(self, transport):
        invalid = safe_reply()
        invalid["offer"] = "Вы записаны на завтра."
        transport.return_value = self.result(invalid)
        row = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="no_suitable_time")
        self.assertEqual(row.status, "rejected")
        self.assertEqual(row.error_code, "invalid_communication_script")
        self.assertEqual(row.result["source"], "template")
        self.assertEqual(row.reservation_status, "settled")
        self.assertEqual(AIBudget.objects.get(pk="project").used_tokens, 53)
        self.assertNotIn("завтра", str(row.result))

    @patch("core.ai_services.LLMClient.generate_json")
    def test_wrong_role_and_changed_synthetic_source_never_call_provider(self, transport):
        other_user = get_user_model().objects.create_user("organisational-ai-other")
        Membership.objects.create(workspace=self.workspace, user=other_user, role=Membership.Role.ADMIN)
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, other_user, self.route.pk)
        self.route.study.conclusion += " изменено"
        self.route.study.save(update_fields=["conclusion"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_contact_consent_and_no_calls_restriction_block_generation(self, transport):
        patient = self.route.patient
        patient.contact_allowed = False
        patient.save(update_fields=["contact_allowed"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        patient.contact_allowed = True
        patient.communication_restriction = Patient.CommunicationRestriction.NO_CALLS
        patient.save(update_fields=["contact_allowed", "communication_restriction"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_persistent_space_is_blocked_even_for_copied_synthetic_conclusion(self, transport):
        self.workspace.kind = Workspace.Kind.PERSISTENT
        self.workspace.save(update_fields=["kind"])
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @override_settings(AI_ENABLED=False)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_disabled_ai_never_calls_provider_or_reserves_budget(self, transport):
        with self.assertRaises(DomainError):
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertFalse(AIGeneration.objects.filter(kind="communication_script").exists())
        transport.assert_not_called()

    @override_settings(AI_DAILY_TOKEN_BUDGET=1)
    @patch("core.ai_services.LLMClient.generate_json")
    def test_daily_budget_blocks_before_transport(self, transport):
        with self.assertRaises(DomainError) as error:
            generate_communication_script(self.workspace, self.user, self.route.pk)
        self.assertEqual(error.exception.status_code, 429)
        transport.assert_not_called()

    @patch("core.ai_services.LLMClient.generate_json")
    def test_transport_failure_holds_reserve_and_explicit_retry_never_falls_back(self, transport):
        transport.side_effect = LLMError("connection_failed")
        failed = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="callback")
        self.assertEqual(failed.status, "rejected")
        self.assertEqual(failed.result["source"], "template")
        self.assertEqual(failed.reservation_status, "held")
        held = AIBudget.objects.get(pk="project").reserved_tokens
        self.assertGreater(held, 0)
        transport.side_effect = None
        transport.return_value = self.result()
        retried = generate_communication_script(self.workspace, self.user, self.route.pk,
            response_code="callback", request_key="manual_retry_1")
        self.assertEqual(retried.status, "validated")
        self.assertNotEqual(retried.pk, failed.pk)
        self.assertEqual(AIBudget.objects.get(pk="project").reserved_tokens, held)
        self.assertEqual(transport.call_count, 2)
