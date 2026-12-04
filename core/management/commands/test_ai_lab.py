import json
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from core.ai_extraction import ExtractionValidationError, validate_extraction
from core.ai_lab import scenarios


class Command(BaseCommand):
    help = "Run offline synthetic extraction validation; never calls an external model."

    def add_arguments(self, parser):
        parser.add_argument("--split", choices=["development", "control", "all"], default="development")
        parser.add_argument("--export", action="store_true", help="Print synthetic cases as JSON.")

    def handle(self, *args, **options):
        cases = [c for c in scenarios() if options["split"] == "all" or c["split"] == options["split"]]
        if options["export"]:
            self.stdout.write(json.dumps(cases, ensure_ascii=False))
            return
        accepted = rejected = 0
        for case in cases:
            try:
                validate_extraction(case["expected"] or {"assignments": [], "clarifications": []},
                                    case["source"], case["services"], date.fromisoformat(case["reference_date"]))
                if case["expected"] is None:
                    raise CommandError("Injection was not rejected.")
                accepted += 1
            except ExtractionValidationError:
                if case["expected"] is not None:
                    raise CommandError(f"Fixture validation failed: {case['id']}")
                rejected += 1
        self.stdout.write(f"OFFLINE FIXTURE VALIDATION ONLY: cases={len(cases)} accepted={accepted} rejected={rejected}; real model calls=0")
