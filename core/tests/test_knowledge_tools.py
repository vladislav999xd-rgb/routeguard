from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.clinical_models import GuidelineDocument, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.knowledge_services import (approve_document, approve_rule, approve_term, create_rule_draft,
    create_term_draft, deactivate_document, import_documents, search_documents)
from core.models import Membership


class KnowledgeTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.admin = get_user_model().objects.create_user("knowledge-admin", is_staff=True)
        self.doctor = get_user_model().objects.create_user("knowledge-doctor")
        Membership.objects.create(workspace=self.workspace,user=self.admin,role="admin")
        Membership.objects.create(workspace=self.workspace,user=self.doctor,role="coordinator")
        MedicalReviewer.objects.create(workspace=self.workspace,user=self.doctor,verified=True,verification_reference="SYNTHETIC TEST credentials")
        self.payload = {"identifier":"SYNTHETIC-TEST", "version":"test-1", "title":"СИНТЕТИЧЕСКАЯ ФИКСТУРА, НЕ КР", "approval_year":2026,
            "current":True,"icd_codes":["Z00.0"],"age_category":"взрослый", "source_url":"https://cr.minzdrav.gov.ru/", "section":"Раздел теста",
            "source_text":"СИНТЕТИЧЕСКАЯ ФИКСТУРА.\n1. Наблюдение\nПроверяемый интервал 1–2 месяца после события.\n2. Исключения\nИсключения требуют проверки."}

    def test_import_splits_sections_without_expert_approval(self):
        rows = import_documents(self.workspace,self.admin,self.payload,extract_sections=True)
        self.assertEqual(len(rows),3)
        self.assertTrue(all(not row.expert_verified and row.verified_by_id is None for row in rows))
        self.assertEqual(len(search_documents(self.workspace,"Z00.0")),3)
        self.assertEqual(len(search_documents(self.workspace,"Наблюдение")),1)

    def test_import_never_overwrites_version(self):
        row = import_documents(self.workspace,self.admin,self.payload)[0]
        with self.assertRaises(DomainError):
            import_documents(self.workspace,self.admin,{**self.payload,"source_text":"Подмена"})
        row.refresh_from_db()
        self.assertEqual(row.source_text,self.payload["source_text"])

    def test_only_medical_role_can_approve_source_and_rule(self):
        row = import_documents(self.workspace,self.admin,self.payload)[0]
        with self.assertRaises(DomainError):approve_document(self.workspace,self.admin,row.pk)
        approve_document(self.workspace,self.doctor,row.pk)
        # Synthetic fixture: simulate a separate medical check of current status.
        GuidelineDocument.objects.filter(pk=row.pk).update(current=True, full_section=True)
        rule = create_rule_draft(self.workspace,self.admin,row.pk,{"identifier":"TEST-RULE","assignment_kind":"consultation",
            "service_name":"Контрольная консультация","diagnosis_codes":["Z00.0"],"conditions":{},"required_information":[],"exclusions":{},
            "reference_event":"event:start","minimum_interval":1,"maximum_interval":2,"unit":"months", "evidence_quote":"Проверяемый интервал 1–2 месяца после события."})
        self.assertFalse(rule.expert_verified)
        with self.assertRaises(DomainError):approve_rule(self.workspace,self.admin,rule.pk)
        self.assertTrue(approve_rule(self.workspace,self.doctor,rule.pk).expert_verified)

    def test_deactivation_disables_whole_version_and_is_scoped(self):
        rows = import_documents(self.workspace,self.admin,self.payload,extract_sections=True)
        other = create_demo_workspace()
        with self.assertRaises(DomainError):deactivate_document(other,self.doctor,rows[0].pk)
        deactivate_document(self.workspace,self.doctor,rows[0].pk)
        self.assertFalse(GuidelineDocument.objects.filter(workspace=self.workspace,current=True).exists())

    def test_invalid_source_quote_and_injected_approval_rejected(self):
        with self.assertRaises(DomainError):import_documents(self.workspace,self.admin,{**self.payload,"source_url":"https://example.com/fake"})
        with self.assertRaises(DomainError):import_documents(self.workspace,self.admin,{**self.payload,"expert_verified":True})

    def test_terms_are_draft_until_independent_medical_approval(self):
        row = create_term_draft(self.workspace,self.admin,{"kind":"diagnosis","term":"Учебное состояние","canonical_term":"Учебное состояние",
            "icd_code":"Z00.0","source_reference":"SYNTHETIC TEST reference, not production dictionary"})
        self.assertFalse(row.expert_verified)
        with self.assertRaises(DomainError):approve_term(self.workspace,self.admin,row.pk)
        self.assertTrue(approve_term(self.workspace,self.doctor,row.pk).expert_verified)

    def test_guest_and_foreign_documents_are_invisible(self):
        row = import_documents(self.workspace,self.admin,self.payload)[0]
        self.assertEqual(APIClient().get("/api/ai/knowledge/").status_code,401)
        other = create_demo_workspace()
        Membership.objects.filter(user=self.admin).update(workspace=other)
        client=APIClient();client.force_authenticate(self.admin)
        self.assertEqual(client.get(f"/api/ai/knowledge/documents/{row.pk}/").status_code,404)

    def test_read_only_get_and_explicit_confirmation(self):
        row=import_documents(self.workspace,self.admin,self.payload)[0]
        client=APIClient();client.force_authenticate(self.doctor)
        self.assertEqual(client.get(f"/api/ai/knowledge/documents/{row.pk}/").status_code,200)
        self.assertEqual(client.post(f"/api/ai/knowledge/documents/{row.pk}/approve/",{},format="json").status_code,400)
        row.refresh_from_db();self.assertFalse(row.expert_verified)
        self.assertEqual(client.post(f"/api/ai/knowledge/documents/{row.pk}/approve/",{"confirmed":True},format="json").status_code,200)
