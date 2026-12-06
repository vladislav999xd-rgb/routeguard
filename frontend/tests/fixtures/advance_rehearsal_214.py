"""Advance only the isolated, synthetic 2.1.4 rehearsal clock after rebooking."""

import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
database = Path(os.environ["REHEARSAL214_DB"]).resolve()
storage = (ROOT / "storage").resolve()
if database.parent != storage or not database.name.startswith("rehearsal214") or database.suffix != ".sqlite3":
    raise SystemExit("Isolated rehearsal database required")
os.environ["ROUTEGUARD_SQLITE_PATH"] = str(database)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "routeguard.settings")

import django  # noqa: E402

django.setup()
from core.models import Patient, Workspace  # noqa: E402

patient = Patient.objects.get(code="P021")
if patient.workspace.kind != Workspace.Kind.DEMO:
    raise SystemExit("Synthetic demo workspace required")
patient.workspace.demo_date = date(2026, 12, 8)
patient.workspace.save(update_fields=["demo_date"])
