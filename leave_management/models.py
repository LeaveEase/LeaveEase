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
