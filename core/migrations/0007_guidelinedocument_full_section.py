from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0006_medicaltermmapping")]

    operations = [
        migrations.AddField(
            model_name="guidelinedocument",
            name="full_section",
            field=models.BooleanField(default=False),
        ),
    ]
