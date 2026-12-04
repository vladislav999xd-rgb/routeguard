from django.conf import settings
from django.db import models


class MedicalTermMapping(models.Model):
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=[("diagnosis", "Диагноз"), ("service", "Услуга")])
    term = models.CharField(max_length=240)
    normalized_term = models.CharField(max_length=240)
    canonical_term = models.CharField(max_length=240)
    icd_code = models.CharField(max_length=12, blank=True)
    source_reference = models.CharField(max_length=500)
    expert_verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "kind", "normalized_term"], name="uq_medical_term_mapping")]

    def save(self, *args, **kwargs):
        from .medical_terms import normalize_term
        self.normalized_term = normalize_term(self.term)
        super().save(*args, **kwargs)
