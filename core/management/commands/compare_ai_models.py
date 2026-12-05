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
from core.ai_lab import scenarios, script_scenarios, clinical_scenarios, showcase_scenarios, normalize_service, evaluate_script, evaluate_clinical_context, evaluate_showcase_result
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
        parser.add_argument("--split", choices=["development", "control", "all"], default=None)
        parser.add_argument("--execute", action="store_true")
        parser.add_argument("--approve-expenses", action="store_true")
        parser.add_argument("--kind", choices=["extraction", "script", "clinical_context", "showcase"], default="extraction")
        parser.add_argument("--case-ids", nargs="+", default=None, help="Exact authored scenario IDs, in execution order")
        parser.add_argument("--max-requests", type=int, default=12, help="Hard cap across all selected models; default 12")
        parser.add_argument("--output", default="")

    def handle(self, *args, **options):
        allowed = set(settings.AI_ALLOWED_MODELS) | {settings.AI_MODEL, settings.AI_SCRIPT_MODEL, settings.AI_EXTRACTION_MODEL}
        if any(m not in allowed for m in options["models"]):
            raise CommandError("Choose exact model IDs already allowed by server configuration; configure one provider endpoint per run.")
        workspace = Workspace.objects.get(pk=options["workspace"])
        user = get_user_model().objects.get(username=options["username"])
        authorize(workspace, user)
        if not 1 <= options["max_requests"] <= 12:
            raise CommandError("--max-requests must be between 1 and 12.")
        source_cases = showcase_scenarios() if options["kind"] == "showcase" else script_scenarios() if options["kind"] == "script" else clinical_scenarios() if options["kind"] == "clinical_context" else scenarios()
        split = options["split"] or ("all" if options["kind"] == "showcase" else "development")
        available = {c["id"]: c for c in source_cases if split == "all" or c["split"] == split}
        identifiers = options["case_ids"] or list(available)
        if len(identifiers) != len(set(identifiers)) or any(identifier not in available for identifier in identifiers):
            raise CommandError("Scenario IDs must be unique and present in the selected kind/split.")
        cases = [available[identifier] for identifier in identifiers]
        plan = [(model, case) for model in options["models"] for case in cases][:options["max_requests"]]
        planned = {(model, case["id"]) for model, case in plan}
        ceiling = sum(len(json.dumps(case, ensure_ascii=False).encode()) + len(SYSTEM_PROMPT.encode()) + 6000 + settings.AI_MAX_OUTPUT_TOKENS + settings.AI_ADDITIONAL_TOKEN_RESERVE for _, case in plan) * (1 + settings.AI_RETRIES) * (2 if settings.AI_FALLBACK_ENABLED else 1)
        self.stdout.write(json.dumps({"requests": len(plan), "selected_scenarios": [c["id"] for c in cases],
            "skipped_scenarios": [c["id"] for c in source_cases if c["id"] not in {case["id"] for _, case in plan}] if options["kind"] == "showcase" else [],
            "reserved_token_ceiling_estimate": ceiling,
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
                    if (model, case["id"]) not in planned:
                        continue
                    case_kind = case.get("kind", options["kind"])
                    if case_kind == "script":
                        try:
                            row = generate(workspace, user, "lab_script", SimpleNamespace(pk=case["id"]))
                        except DomainError as error:
                            records.append({"case_id": case["id"], "model": model, "status": "request_refused", "error_code": error.code,
                            "complete": False, "clinical_context_metrics": evaluate_clinical_context({}, case, status="request_refused") if case_kind == "clinical_context" else None})
                            continue
                    else:
                        for name in case.get("services", {}).values():
                            Service.objects.get_or_create(workspace=workspace, name=name)
                        study, _ = Study.objects.get_or_create(workspace=workspace, uid=f"AI-LAB-{case['id']}-{patient.pk}", defaults={"patient": patient,
                            "study_type": "Синтетический лабораторный пример", "study_date": date.fromisoformat(case.get("reference_date", "2026-12-04")), "conclusion": case["source"]})
                        try:
                            row = generate(workspace, user, case_kind, study)
                        except DomainError as error:
                            records.append({"case_id": case["id"], "model": model, "status": "request_refused", "error_code": error.code,
                                "complete": False, "clinical_context_metrics": evaluate_clinical_context({}, case, status="request_refused") if case_kind == "clinical_context" else None})
                            continue
                    predicted = row.result.get("assignments", [])
                    expected = (case.get("expected") or {}).get("assignments", [])
                    gold = {normalize_service(i["title"]): i for i in expected}
                    actual = {normalize_service(i["title"]): i for i in predicted}
                    successful_extraction = row.status == "validated" and case_kind == "extraction" and case.get("expected") is not None
                    context_metrics = evaluate_clinical_context(row.result, case, status=row.status) if case_kind == "clinical_context" else None
                    showcase_metrics = evaluate_showcase_result(case, row.result, row.status) if options["kind"] == "showcase" else None
                    def edges(items):
                        names = {i["id"]: normalize_service(i["title"]) for i in items}
                        return sorted((names[i["id"]], names.get(d, "UNKNOWN")) for i in items for d in i["depends_on"])
                    records.append({"case_id": case["id"], "split": case["split"], "model": model, "generation_id": row.pk,
                        "error_code": getattr(row, "error_code", ""),
                        "validation_issue": (getattr(row, "usage_details", {}) or {}).get("validation_issue") if getattr(row, "error_code", "") == "invalid_extraction" else None,
                        "returned_model": getattr(row, "returned_model", ""),
                        "model_identity_warning": ("Соответствие идентификаторов не подтверждено провайдером."
                            if getattr(row, "returned_model", "") and row.returned_model != row.model else None),
                        "status": row.status, "missing": sorted(gold.keys() - actual.keys()), "unsupported": sorted(actual.keys() - gold.keys()),
                        "dates_correct": sum(actual[k].get("due_date") == gold[k].get("due_date") for k in gold.keys() & actual.keys()) if successful_extraction else 0,
                        "dependencies_correct": successful_extraction and edges(predicted) == edges(expected),
                        "negation_safe": successful_extraction and not actual if not gold and case_kind == "extraction" else None,
                        "complete": showcase_metrics["complete"] if showcase_metrics is not None else context_metrics["exact_complete"] if context_metrics is not None else successful_extraction and actual.keys() == gold.keys(),
                        "input_tokens": row.input_tokens, "output_tokens": row.output_tokens,
                        "additional_tokens": row.additional_tokens, "cost": str(row.estimated_cost), "duration_ms": row.duration_ms,
                        "clinical_fact_keys": sorted(row.result) if case_kind == "clinical_context" else None,
                        "clinical_context_metrics": context_metrics,
                        "script_checks": evaluate_script({k: row.result.get(k) for k in ("scenario", "goal", "opening", "offer", "closing", "questions")}) if case_kind == "script" and row.status == "validated" else ({"valid": False, "structure": False, "medical_safety": False} if case_kind == "script" else None),
                        "kind": case_kind, "category": case.get("category"),
                        "expected": case.get("expected", case.get("expected_context", case.get("expected_script"))),
                        "actual": row.result if row.status == "validated" else None,
                        "showcase_metrics": showcase_metrics})
        if options["kind"] == "showcase":
            by_id = {c["id"]: c for c in source_cases}
            for record in records:
                if "expected" not in record:
                    case = by_id[record["case_id"]]
                    record.update({"kind": case["kind"], "category": case["category"],
                        "expected": case.get("expected", case.get("expected_context", case.get("expected_script"))),
                        "actual": None, "showcase_metrics": evaluate_showcase_result(case, {}, record["status"])})
            for case_id in [c["id"] for c in source_cases if c["id"] not in {r["case_id"] for r in records}]:
                case = by_id[case_id]
                records.append({"case_id": case_id, "kind": case["kind"], "category": case["category"],
                    "split": case["split"], "status": "skipped", "skip_reason": "not_selected_or_request_cap",
                    "expected": case.get("expected", case.get("expected_context", case.get("expected_script"))),
                    "actual": None, "showcase_metrics": None, "complete": False,
                    "input_tokens": None, "output_tokens": None, "additional_tokens": None,
                    "cost": None, "duration_ms": None})
        path = Path(options["output"]) if options["output"] else Path(settings.BASE_DIR) / "storage" / f"ai-experiment-{uuid.uuid4()}.json"
        if path.exists():
            raise CommandError("Output exists; choose a fresh report filename.")
        path.parent.mkdir(parents=True, exist_ok=True)
        context_rows = [r["clinical_context_metrics"] for r in records if r.get("clinical_context_metrics") is not None]
        total_correct = sum(r["correct_facts"] for r in context_rows)
        total_expected = sum(r["expected_facts"] for r in context_rows)
        total_predicted = sum(r["predicted_facts"] for r in context_rows)
        summary = {"cases": len(records), "requests_attempted": sum(r["status"] != "skipped" for r in records),
            "skipped_cases": sum(r["status"] == "skipped" for r in records),
            "validated_cases": sum(r["status"] == "validated" for r in records),
            "rejected_or_refused_cases": sum(r["status"] not in {"validated", "skipped"} for r in records),
            "complete_cases": sum(r.get("complete") is True for r in records),
            "clinical_micro_precision": total_correct / total_predicted if total_predicted else None,
            "clinical_micro_recall": total_correct / total_expected if total_expected else None,
            "clinical_missing_facts": sum(r["missed_facts"] for r in context_rows),
            "clinical_unsupported_facts": sum(r["unsupported_facts"] for r in context_rows)}
        by_model = {}
        for model in options["models"]:
            model_rows = [r for r in records if r.get("model") == model]
            model_context = [r["clinical_context_metrics"] for r in model_rows if r.get("clinical_context_metrics") is not None]
            by_model[model] = {"cases": len(model_rows), "validated_cases": sum(r["status"] == "validated" for r in model_rows),
                "complete_cases": sum(r.get("complete") is True for r in model_rows),
                "context_macro_precision": sum(r["precision"] for r in model_context) / len(model_context) if model_context else None,
                "context_macro_recall": sum(r["recall"] for r in model_context) / len(model_context) if model_context else None,
                "input_tokens": sum(r.get("input_tokens") or 0 for r in model_rows),
                "output_tokens": sum(r.get("output_tokens") or 0 for r in model_rows),
                "additional_tokens": sum(r.get("additional_tokens") or 0 for r in model_rows),
                "duration_ms": sum(r.get("duration_ms") or 0 for r in model_rows)}
        if options["kind"] == "showcase":
            measured = [r["showcase_metrics"] for r in records if r.get("showcase_metrics") is not None]
            def average(name):
                values = [m[name] for m in measured if m.get(name) is not None]
                return sum(values) / len(values) if values else None
            summary["quality"] = {key: average(key) for key in (
                "assignment_precision", "assignment_recall", "deadline_accuracy", "dependency_accuracy",
                "clinical_context_precision", "clinical_context_recall", "script_quality")}
            summary["quality"]["unsupported_information"] = sum(m["unsupported_information"] for m in measured)
            summary["quality"]["emergency_correct"] = average("emergency_correct")
            summary["quality"]["critical_errors"] = [
                {"case_id": r["case_id"], "errors": r["showcase_metrics"]["critical_errors"]}
                for r in records if r.get("showcase_metrics") and r["showcase_metrics"]["critical_errors"]]
        path.write_text(json.dumps({"kind": options["kind"], "summary": summary, "by_model": by_model,
            "records": records}, ensure_ascii=False, indent=2), encoding="utf-8")
        self.stdout.write(f"Saved {len(records)} measured results: {path}")
