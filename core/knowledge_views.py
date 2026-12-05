from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from django.shortcuts import get_object_or_404
from .clinical_models import GuidelineDocument
from .exceptions import DomainError
from .workspace import get_workspace
from . import knowledge_services as services


def rule_payload(row):
    return {"id":row.pk, **{key:getattr(row,key) for key in services.RULE_FIELDS}, "expert_verified":row.expert_verified, "verified_by":row.verified_by.username if row.verified_by_id else None}


def document_payload(row, detail=False):
    result = {"id":row.pk, **{key:getattr(row,key) for key in services.DOCUMENT_FIELDS if key != "source_text"},
        "checksum":row.checksum,"retrieved_at":row.retrieved_at,"full_section":row.full_section,
        "expert_verified":row.expert_verified,"verified_by":row.verified_by.username if row.verified_by_id else None}
    if detail:
        result.update(source_text=row.source_text,rules=[rule_payload(r) for r in row.rules.filter(workspace=row.workspace)])
    return result


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def index(request):
    workspace = get_workspace(request)
    services.authorize_knowledge(workspace, request.user)
    if request.method == "POST":
        rows = services.import_documents(workspace,request.user,request.data.get("document"),extract_sections=request.data.get("extract_sections") is True)
        return Response({"results":[document_payload(r) for r in rows]},status=201)
    return Response({"results":[document_payload(r) for r in services.search_documents(workspace,request.query_params.get("search",""))]})


@api_view(["GET"])
@permission_classes([AllowAny])
def detail(request, document_id):
    workspace = get_workspace(request)
    services.authorize_knowledge(workspace, request.user)
    row = get_object_or_404(GuidelineDocument,workspace=workspace,pk=document_id)
    return Response(document_payload(row,True))


@api_view(["POST"])
@permission_classes([AllowAny])
def draft_rule(request, document_id):
    workspace = get_workspace(request)
    return Response(rule_payload(services.create_rule_draft(workspace,request.user,document_id,request.data)),status=201)


def _confirmed(request):
    if request.data.get("confirmed") is not True:
        raise DomainError("Подтвердите проверку источника или действие с версией.")


@api_view(["POST"])
@permission_classes([AllowAny])
def approve_document(request, document_id):
    _confirmed(request)
    return Response(document_payload(services.approve_document(get_workspace(request),request.user,document_id),True))


@api_view(["POST"])
@permission_classes([AllowAny])
def full_section(request, document_id):
    row = services.attach_full_section(get_workspace(request), request.user, document_id,
        request.data.get("section"), request.data.get("source_text"))
    return Response(document_payload(row, True), status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def activate_document(request, document_id):
    _confirmed(request)
    row = services.activate_full_section(get_workspace(request), request.user, document_id,
        request.data.get("status_reference"))
    return Response(document_payload(row, True))


@api_view(["POST"])
@permission_classes([AllowAny])
def approve_rule(request, rule_id):
    _confirmed(request)
    return Response(rule_payload(services.approve_rule(get_workspace(request),request.user,rule_id)))


@api_view(["POST"])
@permission_classes([AllowAny])
def deactivate(request, document_id):
    _confirmed(request)
    return Response(document_payload(services.deactivate_document(get_workspace(request),request.user,document_id),True))


@api_view(["GET","POST"])
@permission_classes([AllowAny])
def terms(request):
    from .terminology_models import MedicalTermMapping
    workspace = get_workspace(request)
    services.authorize_knowledge(workspace,request.user)
    if request.method == "POST":
        return Response(services.term_payload(services.create_term_draft(workspace,request.user,request.data)),status=201)
    return Response({"results":[services.term_payload(row) for row in MedicalTermMapping.objects.filter(workspace=workspace).order_by("kind","term")[:200]]})


@api_view(["POST"])
@permission_classes([AllowAny])
def approve_term(request, term_id):
    _confirmed(request)
    return Response(services.term_payload(services.approve_term(get_workspace(request),request.user,term_id)))
