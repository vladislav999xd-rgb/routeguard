"""Versioned clinical evidence. No bundled unverified medical rules."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class GuidelineDocument(models.Model):
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    identifier = models.CharField(max_length=100)
    version = models.CharField(max_length=100)
    title = models.CharField(max_length=500)
    approval_year = models.PositiveSmallIntegerField()
    current = models.BooleanField(default=False)
    icd_codes = models.JSONField(default=list)
    age_category = models.CharField(max_length=40)
    source_url = models.URLField(max_length=1000)
    section = models.CharField(max_length=500)
    source_text = models.TextField()
    full_section = models.BooleanField(default=False)
    retrieved_at = models.DateTimeField(default=timezone.now)
    checksum = models.CharField(max_length=64)
    expert_verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "identifier", "version", "section"], name="uq_guideline_version_section")]


class MedicalReviewer(models.Model):
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    verified = models.BooleanField(default=False)
    verification_reference = models.CharField(max_length=240)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "user"], name="uq_medical_reviewer")]


class ClinicalDeadlineRule(models.Model):
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    guideline = models.ForeignKey(GuidelineDocument, on_delete=models.PROTECT, related_name="rules")
    identifier = models.CharField(max_length=100)
    assignment_kind = models.CharField(max_length=30)
    service_name = models.CharField(max_length=240)
    diagnosis_codes = models.JSONField(default=list)
    conditions = models.JSONField(default=dict)
    required_information = models.JSONField(default=list)
    exclusions = models.JSONField(default=dict)
    reference_event = models.CharField(max_length=100)
    minimum_interval = models.PositiveIntegerField()
    maximum_interval = models.PositiveIntegerField()
    unit = models.CharField(max_length=10, choices=[("days", "days"), ("weeks", "weeks"), ("months", "months")])
    evidence_quote = models.TextField()
    expert_verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["workspace", "identifier", "guideline"], name="uq_clinical_rule_version")]


class ClinicalDeadlineProposal(models.Model):
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    study = models.ForeignKey("core.Study", on_delete=models.CASCADE)
    step = models.ForeignKey("core.RouteStep", on_delete=models.SET_NULL, null=True, blank=True)
    assignment_id = models.CharField(max_length=100)
    source_hash = models.CharField(max_length=64)
    assignment = models.JSONField(default=dict)
    clinical_context = models.JSONField(default=dict)
    rule = models.ForeignKey(ClinicalDeadlineRule, on_delete=models.PROTECT, null=True, blank=True)
    result = models.JSONField(default=dict)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
