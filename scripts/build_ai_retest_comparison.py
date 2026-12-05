"""Offline comparison of frozen synthetic AI lab reports; never calls a provider."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "routeguard.settings")
import django
django.setup()

from core.ai_lab import evaluate_showcase_result, showcase_scenarios
from core.ai_extraction import clinical_clarification_questions


def build(previous_path: Path, retest_path: Path, output_path: Path) -> None:
    previous = json.loads(previous_path.read_text(encoding="utf-8"))
    retest = json.loads(retest_path.read_text(encoding="utf-8"))
    old = {row["case_id"]: row for row in previous["records"]}
    new = {row["case_id"]: row for row in retest["records"]}
    cases = {case["id"]: case for case in showcase_scenarios()}
    selected = ("SHOW-03", "SHOW-07", "SHOW-08", "SHOW-10", "SHOW-11", "SHOW-12")
    rows = []
    for identifier in selected:
        case, before, after = cases[identifier], old[identifier], new[identifier]
        if after["status"] == "skipped":
            raise ValueError(f"Expected a measured retest: {identifier}")
        current_metrics = evaluate_showcase_result(case, after.get("actual") or {}, after["status"])
        result = after.get("actual") or {}
        warnings = result.get("warnings", []) if isinstance(result, dict) else []
        rows.append({
            "case_id": identifier, "kind": case["kind"], "category": case["category"],
            "synthetic_source": case.get("source", case.get("context")),
            "frozen_expected": case.get("expected", case.get("expected_context", case.get("expected_script"))),
            "before": {"status": before["status"], "error_code": before.get("error_code"),
                       "metrics": before.get("metrics"), "server_result": before.get("actual")},
            "after": {"status_at_request": after["status"], "error_code": after.get("error_code"),
                      "model_raw_available": False, "server_result_at_request": after.get("actual"),
                      "server_actions_observable": warnings,
                      "clinical_clarification_questions": clinical_clarification_questions(result) if case["kind"] == "clinical_context" else [],
                      "metrics_at_request": after.get("showcase_metrics"),
                      "metrics_under_final_validator": current_metrics,
                      "input_tokens": after.get("input_tokens"), "output_tokens": after.get("output_tokens"),
                      "additional_tokens": after.get("additional_tokens"), "duration_ms": after.get("duration_ms"),
                      "estimated_cost": after.get("cost")},
        })
    data = {"gold_commit": previous["gold_commit"], "retest_requests": 6,
            "raw_model_response_retained": False,
            "note": "Only server-validated results and processing markers were retained; raw provider JSON cannot be reconstructed.",
            "total_tokens": sum(sum(row["after"].get(key) or 0 for key in ("input_tokens", "output_tokens", "additional_tokens")) for row in rows),
            "complete_under_final_validator": sum(row["after"]["metrics_under_final_validator"]["complete"] is True for row in rows),
            "records": rows}
    output_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: build_ai_retest_comparison.py PREVIOUS_JSON RETEST_JSON OUTPUT_JSON")
    build(*(Path(arg) for arg in sys.argv[1:]))
