"""
leave_management/models.py
==========================
Data models for Leave Applications, Supporting Proof Documents, and Approvals.

Implements the mandatory 3-tier sequential workflow:
Student -> Mentor -> Class Teacher -> HOD (Final Authority).

Models:
- LeaveApplication: Core application with dates, session, reason, and status.
- LeaveDocument: Multiple proof attachments per application.
- Approval: Sequential decision log (authority, level, decision, remark, decision date)
            with unique constraint per application & level to prevent duplicates.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
import os


class LeaveApplication(models.Model):
    """
    Leave application submitted by a student.

    Statuses advance strictly in order:
    PENDING_MENTOR -> PENDING_TEACHER -> PENDING_HOD -> APPROVED
    (or REJECTED at any stage).
    """

    class LeaveType(models.TextChoices):
        FULL_DAY = 'FULL_DAY', 'Full Day'
        HALF_DAY = 'HALF_DAY', 'Half Day'

    class HalfDaySession(models.TextChoices):
        FORENOON = 'FORENOON', 'Forenoon (FN)'
        AFTERNOON = 'AFTERNOON', 'Afternoon (AN)'
        NOT_APPLICABLE = 'NOT_APPLICABLE', 'Not Applicable'

    class Status(models.TextChoices):
        PENDING_MENTOR = 'PENDING_MENTOR', 'Pending Mentor Approval'
        PENDING_TEACHER = 'PENDING_TEACHER', 'Pending Class Teacher Approval'
        PENDING_HOD = 'PENDING_HOD', 'Pending HOD Approval'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    student = models.ForeignKey(
        'students.StudentProfile',
        on_delete=models.CASCADE,
        related_name='leave_applications',
        help_text='Student submitting the leave request.',
    )
    leave_type = models.CharField(
        max_length=20,
        choices=LeaveType.choices,
        default=LeaveType.FULL_DAY,
    )
    half_day_session = models.CharField(
        max_length=20,
        choices=HalfDaySession.choices,
        default=HalfDaySession.NOT_APPLICABLE,
        blank=True,
    )
    from_date = models.DateField(help_text='Leave commencement date.')
    to_date = models.DateField(help_text='Leave conclusion date.')
    reason = models.TextField(help_text='Detailed reason for leave request.')
    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.PENDING_MENTOR,
        db_index=True,
    )
    rejection_stage = models.CharField(
        max_length=20,
        blank=True,
        null=True,
        choices=[
            ('MENTOR', 'Mentor'),
            ('CLASS_TEACHER', 'Class Teacher'),
            ('HOD', 'HOD'),
        ],
        help_text='Stage at which the application was rejected, if applicable.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Leave #{self.id} - {self.student.roll_number} ({self.get_status_display()})"

    def clean(self):
        super().clean()
        if self.from_date and self.to_date:
            if self.to_date < self.from_date:
                raise ValidationError({'to_date': 'To Date cannot be earlier than From Date.'})

            if self.leave_type == self.LeaveType.HALF_DAY:
                if self.from_date != self.to_date:
                    raise ValidationError({'to_date': 'Half-day leave must be on a single date (From Date = To Date).'})
                if self.half_day_session == self.HalfDaySession.NOT_APPLICABLE:
                    raise ValidationError({'half_day_session': 'Please select Forenoon or Afternoon for half-day leave.'})

    @property
    def total_days(self):
        """Calculates total duration in days (0.5 for half-day)."""
        if not self.from_date or not self.to_date:
            return 0
        if self.leave_type == self.LeaveType.HALF_DAY:
            return 0.5
        return (self.to_date - self.from_date).days + 1


class LeaveDocument(models.Model):
    """
    Supporting proof document attached to a leave application.
    Stored separately to enable secure access control and multi-file attachments.
    """

    application = models.ForeignKey(
        LeaveApplication,
        on_delete=models.CASCADE,
        related_name='documents',
        help_text='Associated leave application.',
    )
    file = models.FileField(
        upload_to='leave_documents/%Y/%m/',
        help_text='Uploaded proof document (.pdf, .jpg, .jpeg, .png).',
    )
    file_name = models.CharField(max_length=255, blank=True)
    file_size = models.PositiveIntegerField(default=0, help_text='File size in bytes.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.file_name or f"Document #{self.id} (App #{self.application_id})"


class Approval(models.Model):
    """
    Sequential approval record representing a decision made by an authority
    (Mentor, Class Teacher, or HOD).

    Enforces unique constraint to prevent duplicate approvals for the same stage.
    """

    class Level(models.TextChoices):
        MENTOR = 'MENTOR', 'Mentor'
        CLASS_TEACHER = 'CLASS_TEACHER', 'Class Teacher'
        HOD = 'HOD', 'Head of Department'

    class Decision(models.TextChoices):
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    application = models.ForeignKey(
        LeaveApplication,
        on_delete=models.CASCADE,
        related_name='approvals',
        help_text='Leave application being reviewed.',
    )
    level = models.CharField(
        max_length=20,
        choices=Level.choices,
        help_text='Review stage level in the sequential hierarchy.',
    )
    authority = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='recorded_approvals',
        help_text='User holding authority who made the decision.',
    )
    decision = models.CharField(
        max_length=20,
        choices=Decision.choices,
        help_text='Decision outcome (Approved or Rejected).',
    )
    remark = models.TextField(help_text='Official remarks or justification for the decision.')
    decision_date = models.DateTimeField(auto_now_add=True, help_text='Timestamp when the decision was finalized.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['decision_date']
        constraints = [
            models.UniqueConstraint(
                fields=['application', 'level'],
                name='unique_application_approval_level',
            ),
        ]

    def __str__(self):
        return f"{self.get_level_display()} {self.get_decision_display()} by {self.authority.get_full_name()} (App #{self.application_id})"

    def clean(self):
        super().clean()
        if self.decision == self.Decision.REJECTED and not (self.remark and self.remark.strip()):
            raise ValidationError({'remark': 'Remarks are mandatory when rejecting a leave application.'})


# ---------------------------------------------------------------------------
# Storage Lifecycle Signals
# ---------------------------------------------------------------------------

@receiver(post_delete, sender=LeaveDocument)
def auto_delete_file_on_document_delete(sender, instance, **kwargs):
    """
    Deletes physical file from active media storage when corresponding LeaveDocument
    is deleted. Works seamlessly for both local FileSystemStorage and SupabaseStorage.
    """
    if instance.file and instance.file.name:
        try:
            instance.file.storage.delete(instance.file.name)
        except Exception:
            pass


class MonthlyLeaveReportSubmission(models.Model):
    """
    Stores generated Word (.docx) monthly/three-month leave reports prepared by
    Mentors or Class Teachers and submitted to the Head of Department (HOD),
    preserving full version history and HOD review decisions without touching
    underlying LeaveApplication or Approval records.
    """

    class StaffRole(models.TextChoices):
        MENTOR = 'MENTOR', 'Mentor'
        CLASS_TEACHER = 'CLASS_TEACHER', 'Class Teacher'

    class ReportScope(models.TextChoices):
        MONTHLY = 'MONTHLY', 'Monthly Report'
        THREE_MONTH = 'THREE_MONTH', 'Three-Month Report'

    class SubmissionStatus(models.TextChoices):
        NOT_GENERATED = 'NOT_GENERATED', 'Not Generated'
        DRAFT = 'DRAFT', 'Draft'
        GENERATED = 'GENERATED', 'Generated'
        SUBMITTED = 'SUBMITTED', 'Submitted to HOD'
        RECEIVED = 'RECEIVED', 'Received by HOD'
        REVIEWED = 'REVIEWED', 'Reviewed by HOD'
        REVISION_REQUESTED = 'REVISION_REQUESTED', 'Revision Requested'
        RESUBMITTED = 'RESUBMITTED', 'Resubmitted'

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='monthly_report_submissions',
        help_text='Mentor or Class Teacher who generated/submitted this report.',
    )
    staff_role = models.CharField(
        max_length=20,
        choices=StaffRole.choices,
        db_index=True,
    )
    department = models.ForeignKey(
        'accounts.Department',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='monthly_report_submissions',
    )
    reporting_month = models.PositiveSmallIntegerField(db_index=True)
    reporting_year = models.PositiveSmallIntegerField(db_index=True)
    report_scope = models.CharField(
        max_length=20,
        choices=ReportScope.choices,
        default=ReportScope.MONTHLY,
        db_index=True,
    )
    version = models.PositiveIntegerField(default=1)
    is_latest = models.BooleanField(default=True, db_index=True)
    status = models.CharField(
        max_length=25,
        choices=SubmissionStatus.choices,
        default=SubmissionStatus.DRAFT,
        db_index=True,
    )
    report_file = models.FileField(
        upload_to='monthly_leave_reports/%Y/%m/',
        null=True,
        blank=True,
        help_text='Generated institutional .docx monthly leave report file.',
    )
    report_filename = models.CharField(max_length=255, blank=True)

    # Metrics captured cleanly from actual DB records at report generation/submission
    total_applications = models.PositiveIntegerField(default=0)
    approved_count = models.PositiveIntegerField(default=0)
    rejected_count = models.PositiveIntegerField(default=0)
    pending_count = models.PositiveIntegerField(default=0)
    final_approved_count = models.PositiveIntegerField(default=0)
    final_rejected_count = models.PositiveIntegerField(default=0)
    approved_leave_days = models.DecimalField(max_digits=7, decimal_places=1, default=0)
    summary_snapshot = models.JSONField(default=dict, blank=True)

    staff_remarks = models.TextField(blank=True)
    generated_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_monthly_reports',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    hod_remarks = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-reporting_year', '-reporting_month', '-version', '-updated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['submitted_by', 'staff_role', 'reporting_month', 'reporting_year', 'report_scope', 'version'],
                name='unique_monthly_report_version',
            )
        ]

    def __str__(self):
        return (
            f"{self.submitted_by.get_full_name() or self.submitted_by.username} "
            f"({self.get_staff_role_display()}) - {self.reporting_month:02d}/{self.reporting_year} "
            f"v{self.version} [{self.get_status_display()}]"
        )

    @property
    def reporting_period_label(self):
        import calendar as _cal
        if 1 <= self.reporting_month <= 12:
            return f"{_cal.month_name[self.reporting_month]} {self.reporting_year}"
        return f"{self.reporting_month}/{self.reporting_year}"


@receiver(post_delete, sender=MonthlyLeaveReportSubmission)
def auto_delete_report_file_on_delete(sender, instance, **kwargs):
    if instance.report_file and instance.report_file.name:
        try:
            instance.report_file.storage.delete(instance.report_file.name)
        except Exception:
            pass
