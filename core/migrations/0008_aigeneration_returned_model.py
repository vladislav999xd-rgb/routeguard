import re

from django.db import migrations, models


def copy_safe_returned_model(apps, schema_editor):
    Generation = apps.get_model("core", "AIGeneration")
    safe = re.compile(r"[A-Za-z0-9._:/-]{1,160}\Z")
    for row in Generation.objects.filter(usage_details__isnull=False).iterator():
        details = row.usage_details if isinstance(row.usage_details, dict) else {}
        diagnostic = details.get("provider_diagnostic")
        value = diagnostic.get("returned_model") if isinstance(diagnostic, dict) else None
        if isinstance(value, str) and safe.fullmatch(value):
            Generation.objects.filter(pk=row.pk).update(returned_model=value)


class Migration(migrations.Migration):
    dependencies = [("core", "0007_guidelinedocument_full_section")]

    operations = [
        migrations.AddField(
            model_name="aigeneration",
            name="returned_model",
            field=models.CharField(blank=True, max_length=160),
        ),
        migrations.RunPython(copy_safe_returned_model, migrations.RunPython.noop),
    ]
