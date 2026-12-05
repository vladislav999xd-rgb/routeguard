from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from core.ai_services import create_synthetic_study, synthetic_source, generate, review
from core.clinical_deadlines import propose_deadline, approve_deadline, checksum
from core.clinical_models import GuidelineDocument, ClinicalDeadlineRule, MedicalReviewer
from core.demo import create_demo_workspace
from core.exceptions import DomainError
from core.models import Membership, Service
from core.services import confirm_route
from core.synthetic_conclusions import CATALOG


class SyntheticCatalogTests(TestCase):
    def setUp(self):
        self.workspace = create_demo_workspace()
        self.user = get_user_model().objects.create_user('exhibition', is_staff=True)
        Membership.objects.create(workspace=self.workspace, user=self.user, role='admin')
        self.patient = self.workspace.patients.first()

    def test_six_cases_are_fixed_scoped_and_idempotent(self):
        self.assertGreaterEqual(len(CATALOG), 6)
        ids = set()
        for case in CATALOG:
            study = create_synthetic_study(self.workspace, self.patient.pk, case.id)
            ids.add(study.pk)
            self.assertEqual(study.conclusion, case.source)
            self.assertEqual(create_synthetic_study(self.workspace, self.patient.pk, case.id).pk, study.pk)
        self.assertEqual(len(ids), len(CATALOG))
        study.conclusion += ' Изменение'
        study.save()
        with self.assertRaises(DomainError):
            synthetic_source(study)

    def test_api_does_not_accept_free_text(self):
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(len(client.get('/api/ai/catalog/').data['results']), len(CATALOG))
        path = f'/api/ai/patient/{self.patient.pk}/study/'
        self.assertEqual(client.post(path, {'case_id':'unknown'}, format='json').status_code, 400)
        self.assertEqual(client.post(path, {'case_id':'without_dates','conclusion':'Произвольный текст'},format='json').status_code,400)

    @override_settings(AI_ENABLED=True, AI_MODEL='mock', AI_EXTRACTION_MODEL='mock', AI_PROJECT_TOKEN_BUDGET=1000000, AI_DAILY_TOKEN_BUDGET=1000000)
    @patch('core.ai_services.LLMClient.generate_json')
    def test_full_without_deadline_cycle_uses_only_labelled_test_rule(self, transport):
        study = create_synthetic_study(self.workspace, self.patient.pk, 'without_dates')
        item = {'id':'follow-up','title':'Повторный приём','kind':'follow_up',
            'service_id':Service.objects.get(workspace=self.workspace,name='Повторный приём').pk,
            'quote':'Повторный приём.','due_date':None,'date_quote':None,'depends_on':[], 'dependency_quote':None,'condition':None}
        transport.return_value = SimpleNamespace(payload={'assignments':[item],'clarifications':[]},model='mock',prompt_tokens=20,completion_tokens=30,additional_tokens=0,usage_details={},attempts=1)
        generation = generate(self.workspace,self.user,'extraction',study)
        self.assertEqual(generation.status,'validated')
        with self.assertRaises(DomainError):
            review(self.workspace,self.user,generation.pk,[item])
        # Test fixture only. This text is NEVER installed by startup/import or presented as a real guideline.
        fixture_text = 'СИНТЕТИЧЕСКАЯ ТЕСТОВАЯ ФИКСТУРА. Не клиническая рекомендация. Проверяемый интервал 5–7 дней после события.'
        MedicalReviewer.objects.create(workspace=self.workspace,user=self.user,verified=True,verification_reference='TEST ONLY role')
        document = GuidelineDocument.objects.create(workspace=self.workspace,identifier='SYNTHETIC-FIXTURE-ONLY',version='test',title='ТЕСТОВАЯ ФИКСТУРА, НЕ ОФИЦИАЛЬНАЯ КР',approval_year=2026,current=True,full_section=True,icd_codes=['I10'],age_category='взрослый',source_url='https://cr.minzdrav.gov.ru/',section='TEST ONLY',source_text=fixture_text,checksum=checksum(fixture_text),expert_verified=True,verified_by=self.user)
        ClinicalDeadlineRule.objects.create(workspace=self.workspace,guideline=document,identifier='SYNTHETIC-TEST-RULE',assignment_kind='follow_up',service_name=item['title'],diagnosis_codes=['I10'],conditions={},required_information=[],exclusions={},reference_event='event:visit',minimum_interval=5,maximum_interval=7,unit='days',evidence_quote='Проверяемый интервал 5–7 дней после события.',expert_verified=True,verified_by=self.user)
        context = {'icd_codes':{'value':['I10'],'quote':'код I10.'},'age_category':{'value':'взрослый','quote':'Возрастная категория: взрослый.'},'event:visit':{'value':'2026-12-04','quote':'Событие первичного приёма: 04.12.2026.'},'emergency':{'value':False,'quote':'Экстренных состояний нет.'}}
        proposal = propose_deadline(self.workspace,study,item,context)
        self.assertEqual(proposal.result['earliest_date'],'2026-12-09')
        self.assertEqual(proposal.result['latest_date'],'2026-12-11')
        chosen = '2026-12-10'
        approved = approve_deadline(self.workspace,self.user,proposal.pk,chosen,simulation=True)
        self.assertEqual(approved.result['approval_status'],'simulated_medical_approval')
        route = review(self.workspace,self.user,generation.pk,[item])
        self.assertEqual(route.status,'draft')
        self.assertEqual(route.steps.get().due_date.isoformat(),chosen)
        self.assertEqual(confirm_route(self.workspace,route.pk,self.user).status,'active')
        from core.services import add_document, complete_step
        from core.models import Document
        step = route.steps.get()
        add_document(self.workspace, step.pk, 'СИНТЕТИЧЕСКОЕ подтверждение этапа', self.user,
            kind=Document.Kind.CONFIRMATION)
        complete_step(self.workspace, step.pk, self.user)
        route.refresh_from_db()
        self.assertEqual(route.status, 'completed')
        self.assertTrue(route.events.filter(event_type='route_completed').exists())
        self.assertEqual(transport.call_count,1)
