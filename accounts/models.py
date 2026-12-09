"""
accounts/models.py
==================
Custom User model and Department model for LeaveEase.

Models:
- Department: Academic departments (e.g. CSE, ECE, MECH).
- User: Custom user model extending AbstractUser with 4 specific roles:
        STUDENT, MENTOR, CLASS_TEACHER, HOD.
"""

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.cache import cache
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver


class Department(models.Model):
    """
    Academic department (e.g., Computer Science, Mechanical).
    Serves as the organizational unit for students, faculty, and HODs.
    """

    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(
        max_length=10,
        unique=True,
        help_text='Department short code (e.g. CSE, ECE, MECH).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.code})"


class User(AbstractUser):
    """
    Custom user model for LeaveEase.

    Extends Django's AbstractUser to add role-based authorization.
    Passwords are encrypted with Django's cryptographic hashing algorithms
    (never stored in plain text).
    """

    class Role(models.TextChoices):
        STUDENT = 'STUDENT', 'Student'
        MENTOR = 'MENTOR', 'Mentor'
        CLASS_TEACHER = 'CLASS_TEACHER', 'Class Teacher'
        HOD = 'HOD', 'HOD'

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.STUDENT,
        db_index=True,
        help_text='Defines the role and authorization tier for this user.',
    )
    is_password_set = models.BooleanField(
        default=True,
        help_text='Designates whether user has set their permanent password after OTP verification.',
    )
    is_deleted = models.BooleanField(
        default=False,
        db_index=True,
        help_text='Soft-deletion flag for retention-compliant account removal.',
    )
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deactivation_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['username']

    def __str__(self):
        full_name = self.get_full_name()
        display = full_name if full_name else self.username
        return f"{display} ({self.get_role_display()})"

    # ---- Convenience role helper properties ----

    @property
    def is_student(self):
        return self.role == self.Role.STUDENT

    @property
    def is_mentor(self):
        return self.role == self.Role.MENTOR

    @property
    def is_class_teacher(self):
        return self.role == self.Role.CLASS_TEACHER

    @property
    def is_hod(self):
        return self.role == self.Role.HOD


class EmailOTP(models.Model):
    """
    Stores cryptographically hashed One-Time Passwords (OTPs) for email verification.

    Security guarantees:
    - Never stores plaintext OTPs (only PBKDF2/SHA-256 salted hashes).
    - Hard expiry limit (default 5 minutes).
    - Maximum failed attempt threshold (default 5).
    - Single-use only (marked as used immediately upon successful verification).
    - Scoped by purpose: REGISTRATION, FIRST_LOGIN, PASSWORD_RESET.
    """

    class Purpose(models.TextChoices):
        REGISTRATION = 'REGISTRATION', 'Account Registration'
        STAFF_EMAIL_VERIFICATION = 'STAFF_EMAIL_VERIFICATION', 'Staff Email Verification'
        FIRST_LOGIN = 'FIRST_LOGIN', 'First Login'
        PASSWORD_RESET = 'PASSWORD_RESET', 'Password Reset'

    email = models.EmailField(
        db_index=True,
        help_text='Normalized lowercase recipient email address.',
    )
    user = models.ForeignKey(
        'accounts.User',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='otp_records',
        help_text='Associated user account (if user already exists or is provisioned).',
    )
    otp_hash = models.CharField(
        max_length=128,
        help_text='Cryptographic salted hash of the 6-digit OTP.',
    )
    purpose = models.CharField(
        max_length=30,
        choices=Purpose.choices,
        default=Purpose.REGISTRATION,
        db_index=True,
        help_text='The intended operation for this OTP.',
    )
    attempts = models.PositiveSmallIntegerField(
        default=0,
        help_text='Number of failed verification attempts recorded.',
    )
    max_attempts = models.PositiveSmallIntegerField(
        default=5,
        help_text='Maximum allowed failed attempts before OTP invalidation.',
    )
    is_used = models.BooleanField(
        default=False,
        db_index=True,
        help_text='Flag indicating whether this OTP has already been consumed.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(
        db_index=True,
        help_text='Timestamp after which this OTP is considered invalid.',
    )
    used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Timestamp when this OTP was successfully verified.',
    )
    ip_address = models.GenericIPAddressField(
        null=True,
        blank=True,
        help_text='Client IP address that requested this OTP.',
    )

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['email', 'purpose', 'is_used', 'expires_at']),
        ]

    def __str__(self):
        status = 'Used' if self.is_used else ('Expired' if self.is_expired() else 'Active')
        return f"OTP for {self.email} [{self.purpose}] ({status})"

    def is_expired(self):
        """Returns True if the current time exceeds expires_at."""
        from django.utils import timezone
        return timezone.now() > self.expires_at

    def has_exceeded_attempts(self):
        """Returns True if failed verification attempts have reached or exceeded max_attempts."""
        return self.attempts >= self.max_attempts


class StaffRegistrationRequest(models.Model):
    """
    Stores public staff/faculty registration applications requiring both
    Brevo email OTP verification and Administrator/HOD approval before
    any staff User or StaffProfile is activated.
    """

    class Status(models.TextChoices):
        PENDING_EMAIL_VERIFICATION = 'PENDING_EMAIL_VERIFICATION', 'Pending Email Verification'
        PENDING_ADMIN_APPROVAL = 'PENDING_ADMIN_APPROVAL', 'Pending Admin Approval'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    class RequestedRole(models.TextChoices):
        MENTOR = 'MENTOR', 'Mentor'
        CLASS_TEACHER = 'CLASS_TEACHER', 'Class Teacher'
        MENTOR_CLASS_TEACHER = 'MENTOR_CLASS_TEACHER', 'Mentor & Class Teacher'
        HOD = 'HOD', 'HOD'

    full_name = models.CharField(max_length=150)
    official_email = models.EmailField(max_length=254, db_index=True)
    employee_id = models.CharField(max_length=30, db_index=True)
    requested_role = models.CharField(
        max_length=30,
        choices=RequestedRole.choices,
        help_text='Role requested by the applicant on the public form (never auto-granted).',
    )
    department = models.ForeignKey(
        'accounts.Department',
        on_delete=models.PROTECT,
        related_name='staff_registration_requests',
    )
    mobile_number = models.CharField(max_length=15, blank=True)
    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.PENDING_EMAIL_VERIFICATION,
        db_index=True,
    )
    email_verified = models.BooleanField(default=False)
    admin_remarks = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_staff_requests',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='staff_registration_request',
        help_text='Linked User account provisioned upon administrator approval.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['official_email', 'status']),
            models.Index(fields=['employee_id', 'status']),
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.employee_id}) - {self.get_status_display()}"

    @property
    def is_pending_approval(self):
        return self.status == self.Status.PENDING_ADMIN_APPROVAL

    @property
    def is_approved(self):
        return self.status == self.Status.APPROVED

    @property
    def is_rejected(self):
        return self.status == self.Status.REJECTED


def is_unapproved_staff_user(user) -> bool:
    """
    Safely checks whether a staff user is linked to a non-approved StaffRegistrationRequest
    without triggering RelatedObjectDoesNotExist on users created outside public registration.
    Result is cached per user ID and invalidated via signal on StaffRegistrationRequest changes.
    """
    if not user or not getattr(user, 'pk', None) or getattr(user, 'is_superuser', False):
        return False
    if getattr(user, 'role', None) not in (User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD):
        return False

    cache_key = f'staff_unapproved:{user.pk}'
    cached = cache.get(cache_key)
    if cached is not None:
        return bool(cached)

    req_status = (
        StaffRegistrationRequest.objects
        .filter(approved_user_id=user.pk)
        .values_list('status', flat=True)
        .first()
    )
    unapproved = bool(req_status and req_status != StaffRegistrationRequest.Status.APPROVED)
    cache.set(cache_key, 1 if unapproved else 0, timeout=120)
    return unapproved


@receiver([post_save, post_delete], sender=StaffRegistrationRequest, dispatch_uid='invalidate_staff_approval_cache')
def _invalidate_staff_approval_cache(sender, instance, **kwargs):
    if getattr(instance, 'approved_user_id', None):
        cache.delete(f'staff_unapproved:{instance.approved_user_id}')


class AccountLifecycleAudit(models.Model):
    """
    Immutable audit trail recording account deactivation, restoration, and
    retention-compliant permanent deletion/anonymization actions by administrators.
    """

    class Action(models.TextChoices):
        DEACTIVATE = 'DEACTIVATE', 'Deactivate Account'
        RESTORE = 'RESTORE', 'Restore Account'
        PERMANENT_DELETE = 'PERMANENT_DELETE', 'Permanent Delete / Anonymize'

    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lifecycle_events',
    )
    target_username_snapshot = models.CharField(max_length=150)
    target_email_snapshot = models.EmailField(max_length=254, blank=True)
    target_role = models.CharField(max_length=20)
    action = models.CharField(max_length=30, choices=Action.choices, db_index=True)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='performed_lifecycle_actions',
    )
    reason = models.TextField(blank=True)
    dependent_records_snapshot = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_action_display()} - {self.target_username_snapshot} ({self.created_at:%Y-%m-%d})"


# Backward compatibility aliases for existing modules
from students.models import StudentProfile  # noqa: E402, F401
from staff.models import StaffProfile  # noqa: E402, F401
