"""
calendar_management/models.py
=============================
Academic calendar model and audit log for LeaveEase (ASM Institution).

Reuses the existing `calendar_management_academiccalendar` table without
duplicating calendar tables:
- Every normal working date is automatically a Teaching Day.
- Every Sunday is dynamically treated as an official Weekly Holiday (no bulk
  Sunday rows stored in DB), unless explicitly authorized as a Sunday Working Day
  by the HOD.
- Festival suggestions and HOD-declared exceptions track category, approval
  status, verification source, applicable year, and HOD audit history.
"""

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
import uuid


class AcademicCalendar(models.Model):
    """
    Academic Calendar entry representing institutional holidays, proposed
    festival dates awaiting HOD approval, or exceptional Sunday working days.
    """

    class DayType(models.TextChoices):
        TEACHING_DAY = 'TEACHING_DAY', 'Teaching Day'
        HOLIDAY = 'HOLIDAY', 'Holiday'
        EXAM = 'EXAM', 'Examination'
        COLLEGE_EVENT = 'COLLEGE_EVENT', 'College / Department Event'
        SEMESTER_START = 'SEMESTER_START', 'Semester Commencement'
        SEMESTER_END = 'SEMESTER_END', 'Semester Conclusion'
        VACATION = 'VACATION', 'Vacation / Recess'
        NON_TEACHING = 'NON_TEACHING', 'Non-Teaching Day'
        OTHER = 'OTHER', 'Other'

    # Alias EventType for backward compatibility with existing tests
    EventType = DayType

    class HolidayCategory(models.TextChoices):
        NATIONAL = 'NATIONAL', 'National Holiday'
        FESTIVAL = 'FESTIVAL', 'Festival Holiday'
        INSTITUTIONAL = 'INSTITUTIONAL', 'Institutional Holiday'
        DEPARTMENT = 'DEPARTMENT', 'Department Holiday'
        SUNDAY_OVERRIDE = 'SUNDAY_OVERRIDE', 'Authorized Sunday Working Day'

    class ApprovalStatus(models.TextChoices):
        APPROVED = 'APPROVED', 'Approved (Official)'
        PROPOSED = 'PROPOSED', 'Proposed (Pending HOD Approval)'
        REJECTED = 'REJECTED', 'Rejected / Not Observed'

    title = models.CharField(max_length=200, blank=True, help_text='Event or schedule title.')
    calendar_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Calendar date for specific day tracking.',
    )
    day_type = models.CharField(
        max_length=30,
        choices=DayType.choices,
        default=DayType.TEACHING_DAY,
        db_index=True,
        help_text='Classification of the day (Teaching Day, Holiday, Exam, etc.).',
    )
    event_type = models.CharField(
        max_length=30,
        choices=DayType.choices,
        default=DayType.COLLEGE_EVENT,
        help_text='Classification of the academic milestone (legacy alias).',
    )
    holiday_category = models.CharField(
        max_length=30,
        choices=HolidayCategory.choices,
        default=HolidayCategory.INSTITUTIONAL,
        db_index=True,
        help_text='Holiday classification (National, Festival, Institutional, Department, or Sunday Working Override).',
    )
    approval_status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.APPROVED,
        db_index=True,
        help_text='Only HOD-approved entries become official ASM institutional holidays.',
    )
    applicable_year = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Calendar year for which the holiday date is verified.',
    )
    verification_source = models.CharField(
        max_length=200,
        blank=True,
        default='',
        help_text='Source or verification basis for this holiday date.',
    )
    is_verified = models.BooleanField(
        default=True,
        help_text='Indicates whether the calendar date is verified for the applicable year.',
    )
    department = models.ForeignKey(
        'accounts.Department',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='calendar_events',
        help_text='Associated department, or leave blank for college-wide events.',
    )
    start_date = models.DateField(null=True, blank=True, help_text='Event or milestone starting date.')
    end_date = models.DateField(null=True, blank=True, help_text='Event or milestone ending date.')
    description = models.TextField(blank=True, help_text='Details, description, syllabus scope or notes.')

    # Dedicated holiday and teaching day tracking
    is_holiday = models.BooleanField(
        default=False,
        db_index=True,
        help_text='Flag indicating whether the date is an official holiday.',
    )
    holiday_info = models.CharField(
        max_length=200,
        blank=True,
        help_text='Holiday name or holiday details.',
    )
    is_teaching_day = models.BooleanField(
        default=True,
        db_index=True,
        help_text='Flag indicating whether the date counts as an active teaching day.',
    )
    teaching_day_info = models.CharField(
        max_length=200,
        blank=True,
        help_text='Teaching day schedule or instructions.',
    )

    maintained_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='maintained_calendars',
        limit_choices_to={'role': 'HOD'},
        help_text='HOD authority responsible for maintaining this schedule.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['start_date', 'calendar_date']

    def __str__(self):
        display_date = self.calendar_date or self.start_date
        return f"{self.title or self.get_day_type_display()} ({self.get_day_type_display()}) : {display_date}"

    def clean(self):
        super().clean()
        # Synchronize calendar_date, start_date, and end_date
        if self.calendar_date:
            if not self.start_date:
                self.start_date = self.calendar_date
            if not self.end_date:
                self.end_date = self.calendar_date
        elif self.start_date:
            self.calendar_date = self.start_date
            if not self.end_date:
                self.end_date = self.start_date

        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'End Date cannot be earlier than Start Date.'})

        if self.calendar_date and not self.applicable_year:
            self.applicable_year = self.calendar_date.year

        # Synchronize day_type and event_type
        if self.day_type and self.day_type != self.DayType.TEACHING_DAY:
            self.event_type = self.day_type
        elif self.event_type and self.event_type != self.DayType.COLLEGE_EVENT:
            self.day_type = self.event_type

        # Configure holiday / teaching day flags based on day_type
        if self.day_type == self.DayType.HOLIDAY:
            self.is_holiday = True
            self.is_teaching_day = False
            if not self.holiday_info:
                self.holiday_info = self.title or self.description or 'Official Holiday'
            if self.department_id and self.holiday_category == self.HolidayCategory.INSTITUTIONAL:
                self.holiday_category = self.HolidayCategory.DEPARTMENT
        elif self.day_type == self.DayType.TEACHING_DAY:
            self.is_teaching_day = True
            self.is_holiday = False
            if not self.teaching_day_info:
                self.teaching_day_info = self.description or 'Scheduled Instructional Day'
        elif self.day_type in [self.DayType.EXAM, self.DayType.VACATION, self.DayType.NON_TEACHING]:
            self.is_teaching_day = False

        if not self.title:
            self.title = self.holiday_info or self.teaching_day_info or self.description or self.get_day_type_display()

        from django.core.exceptions import ObjectDoesNotExist
        try:
            maintained_by = self.maintained_by
        except (ObjectDoesNotExist, AttributeError):
            maintained_by = None
        if maintained_by and getattr(maintained_by, 'role', None) != 'HOD':
            raise ValidationError({'maintained_by': 'Academic calendar schedules must be maintained by an HOD authority.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class AcademicCalendarAuditLog(models.Model):
    """
    Immutable audit history recording every HOD action on institutional
    holidays and authorized Sunday working-day exceptions.
    """

    class Action(models.TextChoices):
        CREATE = 'CREATE', 'Created Holiday'
        EDIT = 'EDIT', 'Edited Holiday'
        APPROVE = 'APPROVE', 'Approved Holiday'
        REJECT = 'REJECT', 'Rejected Proposal'
        DELETE = 'DELETE', 'Deleted Holiday'
        SUNDAY_WORKING_DAY = 'SUNDAY_WORKING_DAY', 'Declared Sunday Working Day'
        REVERT_SUNDAY = 'REVERT_SUNDAY', 'Reverted Sunday to Weekly Holiday'
        IMPORT_PROPOSALS = 'IMPORT_PROPOSALS', 'Loaded Verified Festival Proposals'

    calendar_entry = models.ForeignKey(
        AcademicCalendar,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    entry_title_snapshot = models.CharField(max_length=200, blank=True)
    entry_date_snapshot = models.DateField(null=True, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='calendar_audit_logs',
    )
    action = models.CharField(max_length=30, choices=Action.choices, db_index=True)
    previous_value = models.JSONField(default=dict, blank=True)
    new_value = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Academic Calendar Audit Log'
        verbose_name_plural = 'Academic Calendar Audit Logs'

    def __str__(self):
        return f"{self.get_action_display()} - {self.entry_title_snapshot} by {self.actor.username}"


CALENDAR_CACHE_VERSION_KEY = 'asm_academic_calendar_cache_version'


def get_calendar_cache_version() -> str:
    """Returns active version token for calendar read caches."""
    try:
        ver = cache.get(CALENDAR_CACHE_VERSION_KEY)
        if not ver:
            ver = uuid.uuid4().hex[:12]
            cache.set(CALENDAR_CACHE_VERSION_KEY, ver, timeout=None)
        return str(ver)
    except Exception:
        return 'live'


def invalidate_calendar_cache() -> str:
    """Immediately invalidates cached academic calendar views when HOD modifies holidays."""
    new_ver = uuid.uuid4().hex[:12]
    try:
        cache.set(CALENDAR_CACHE_VERSION_KEY, new_ver, timeout=None)
    except Exception:
        pass
    return new_ver


@receiver([post_save, post_delete], sender=AcademicCalendar, dispatch_uid='asm_calendar_cache_invalidation')
def _invalidate_calendar_on_change(sender, **kwargs):
    invalidate_calendar_cache()
