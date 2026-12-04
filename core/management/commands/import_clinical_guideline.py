import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.clinical_deadlines import checksum, official_url, validate_rule
from core.clinical_models import ClinicalDeadlineRule, GuidelineDocument, MedicalReviewer
from core.models import Workspace


class Command(BaseCommand):
    help = "Import an operator-supplied official guideline JSON; never downloads or invents clinical rules."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--verify-by", help="Existing verified medical reviewer username; otherwise import remains unverified.")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            workspace = Workspace.objects.get(pk=options["workspace"])
            path = Path(options["file"])
            if path.stat().st_size > 5_000_000:
                raise ValueError("Import exceeds 5 MB")
            payload = json.loads(path.read_text(encoding="utf-8"))
            document = payload["document"]
            rules = payload.get("rules", [])
            if not isinstance(document, dict) or not isinstance(rules, list) or len(rules) > 500:
                raise ValueError("Invalid import schema")
            fields = {"identifier", "version", "title", "approval_year", "current", "icd_codes", "age_category", "source_url", "section", "source_text"}
            if set(document) != fields or not official_url(document["source_url"]) or not document["source_text"].strip():
                raise ValueError("Complete official metadata and source text required")
            expert = None
            if options["verify_by"]:
                expert = get_user_model().objects.get(username=options["verify_by"], is_active=True)
                if not MedicalReviewer.objects.filter(workspace=workspace, user=expert, verified=True).exclude(verification_reference="").exists():
                    raise ValueError("Reviewer must have independently verified medical credentials")
            doc = GuidelineDocument(workspace=workspace, **document, checksum=checksum(document["source_text"]), expert_verified=bool(expert), verified_by=expert)
            doc.full_clean()
            doc.save()
            rule_fields = {"identifier", "assignment_kind", "service_name", "diagnosis_codes", "conditions", "required_information", "exclusions", "reference_event", "minimum_interval", "maximum_interval", "unit", "evidence_quote"}
            for entry in rules:
                if not isinstance(entry, dict) or set(entry) != rule_fields:
                    raise ValueError("Invalid rule schema")
                if not entry["evidence_quote"].strip() or entry["evidence_quote"] not in doc.source_text:
                    raise ValueError("Rule quote is absent from imported document")
                if type(entry["minimum_interval"]) is not int or type(entry["maximum_interval"]) is not int or not 0 <= entry["minimum_interval"] <= entry["maximum_interval"] <= 36500:
                    raise ValueError("Invalid interval")
                if not isinstance(entry["conditions"], dict) or not isinstance(entry["exclusions"], dict) or not isinstance(entry["required_information"], list) or not isinstance(entry["diagnosis_codes"], list):
                    raise ValueError("Invalid applicability structure")
                rule = ClinicalDeadlineRule(workspace=workspace, guideline=doc, **entry, expert_verified=bool(expert), verified_by=expert)
                rule.full_clean(exclude=["conditions", "exclusions", "required_information"])
                if expert:
                    validate_rule(rule)
                rule.save()
            self.stdout.write(f"Imported guideline={doc.pk}, rules={len(rules)}, expert_verified={bool(expert)}")
        except Exception as exc:
            raise CommandError("Import rejected. Check JSON metadata, evidence, unique version and reviewer credentials.") from exc
