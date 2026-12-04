"""Explicit, preflighted, budget-accounted experiment. Defaults to an estimate only."""
import json
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.test.utils import override_settings
from core.ai_lab import scenarios, script_scenarios, clinical_scenarios, normalize_service, evaluate_script
from core.ai_services import authorize, generate
from core.ai_extraction import SYSTEM_PROMPT
from core.models import Workspace, Study, Service
from core.exceptions import DomainError


class Command(BaseCommand):
    help = "Estimate or explicitly execute identical synthetic model experiments; stores metrics, never secrets."

    def add_arguments(self, parser):
        parser.add_argument("--models", nargs="+", required=True)
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--username", required=True)
        parser.add_argument("--split", choices=["development", "control", "all"], default="development")
        parser.add_argument("--execute", action="store_true")
        parser.add_argument("--approve-expenses", action="store_true")
        parser.add_argument("--kind", choices=["extraction", "script", "clinical_context"], default="extraction")
        parser.add_argument("--output", default="")

    def handle(self, *args, **options):
        allowed = {settings.AI_MODEL, settings.AI_SCRIPT_MODEL, settings.AI_EXTRACTION_MODEL, settings.AI_FALLBACK_MODEL} - {""}
        if any(m not in allowed for m in options["models"]):
            raise CommandError("Choose exact model IDs already allowed by server configuration; configure one provider endpoint per run.")
        workspace = Workspace.objects.get(pk=options["workspace"])
        user = get_user_model().objects.get(username=options["username"])
        authorize(workspace, user)
        source_cases = script_scenarios() if options["kind"] == "script" else clinical_scenarios() if options["kind"] == "clinical_context" else scenarios()
        cases = [c for c in source_cases if options["split"] == "all" or c["split"] == options["split"]]
        ceiling = sum(len(json.dumps(c, ensure_ascii=False).encode()) + len(SYSTEM_PROMPT.encode()) + 6000 + settings.AI_MAX_OUTPUT_TOKENS + settings.AI_ADDITIONAL_TOKEN_RESERVE for c in cases) * len(options["models"]) * (1 + settings.AI_RETRIES) * (2 if settings.AI_FALLBACK_ENABLED else 1)
        self.stdout.write(json.dumps({"requests": len(cases) * len(options["models"]), "reserved_token_ceiling_estimate": ceiling,
            "max_estimated_cost": str(ceiling * max(float(settings.AI_INPUT_PRICE_PER_MILLION), float(settings.AI_OUTPUT_PRICE_PER_MILLION), float(settings.AI_ADDITIONAL_PRICE_PER_MILLION)) / 1000000),
            "prices_are_server_configured": True, "execute": options["execute"]}))
        if not options["execute"]:
            return
        if not options["approve_expenses"] or not settings.AI_ENABLED:
            raise CommandError("Execution requires AI_ENABLED and explicit --approve-expenses.")
        if ceiling > min(settings.AI_PROJECT_TOKEN_BUDGET, settings.AI_DAILY_TOKEN_BUDGET):
            raise CommandError("Estimated reservation exceeds configured budget. Reduce split or revise explicit server ceilings.")
        patient = workspace.patients.first()
        if not patient:
            raise CommandError("Synthetic patient required.")
        records = []
        for model in options["models"]:
            with override_settings(AI_MODEL=model, AI_EXTRACTION_MODEL=model, AI_SCRIPT_MODEL=model):
                for case in cases:
                    if options["kind"] == "script":
                        try:
                            row = generate(workspace, user, "lab_script", SimpleNamespace(pk=case["id"]))
                        except DomainError as error:
                            records.append({"case_id": case["id"], "model": model, "status": "request_refused", "error_code": error.code})
                            continue
                    else:
                        for name in case.get("services", {}).values():
                            Service.objects.get_or_create(workspace=workspace, name=name)
                        study, _ = Study.objects.get_or_create(workspace=workspace, uid=f"AI-LAB-{case['id']}-{patient.pk}", defaults={"patient": patient,
                            "study_type": "Синтетический лабораторный пример", "study_date": date.fromisoformat(case.get("reference_date", "2026-12-04")), "conclusion": case["source"]})
                        try:
                            row = generate(workspace, user, options["kind"], study)
                        except DomainError as error:
                            records.append({"case_id": case["id"], "model": model, "status": "request_refused", "error_code": error.code})
                            continue
                    predicted = row.result.get("assignments", [])
                    expected = (case.get("expected") or {}).get("assignments", [])
                    gold = {normalize_service(i["title"]): i for i in expected}
                    actual = {normalize_service(i["title"]): i for i in predicted}
                    def edges(items):
                        names = {i["id"]: normalize_service(i["title"]) for i in items}
                        return sorted((names[i["id"]], names.get(d, "UNKNOWN")) for i in items for d in i["depends_on"])
                    records.append({"case_id": case["id"], "split": case["split"], "model": model, "generation_id": row.pk,
                        "status": row.status, "missing": sorted(gold.keys() - actual.keys()), "unsupported": sorted(actual.keys() - gold.keys()),
                        "dates_correct": sum(actual[k].get("due_date") == gold[k].get("due_date") for k in gold.keys() & actual.keys()),
                        "dependencies_correct": edges(predicted) == edges(expected), "negation_safe": not actual if not gold else None,
                        "complete": actual.keys() == gold.keys(), "input_tokens": row.input_tokens, "output_tokens": row.output_tokens,
                        "additional_tokens": row.additional_tokens, "cost": str(row.estimated_cost), "duration_ms": row.duration_ms,
                        "clinical_fact_keys": sorted(row.result) if options["kind"] == "clinical_context" else None,
                        "script_checks": evaluate_script({k: row.result.get(k) for k in ("scenario", "goal", "opening", "offer", "closing", "questions")}) if options["kind"] == "script" else None})
        path = Path(options["output"]) if options["output"] else Path(settings.BASE_DIR) / "storage" / f"ai-experiment-{uuid.uuid4()}.json"
        if path.exists():
            raise CommandError("Output exists; choose a fresh report filename.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"kind": options["kind"], "records": records}, ensure_ascii=False, indent=2), encoding="utf-8")
        self.stdout.write(f"Saved {len(records)} measured results: {path}")
