"""
leave_management/services.py
============================
Shared, role-scoped Leave Records & Reporting service for Mentor, Class Teacher,
and HOD dashboards.

Reuses existing LeaveApplication, Approval, LeaveDocument, StudentProfile,
StaffProfile, Department, and User models without duplicating tables.

Key guarantees:
- Strict server-side authorization scoping per role (MENTOR / CLASS_TEACHER / HOD).
- Single counting of each LeaveApplication regardless of multiple Approval rows.
- Clear distinction between:
  1) Applications submitted during a reporting period (created_at bounds).
  2) Final decisions finalized during a reporting period (Approval.decision_date).
  3) Approved leave days falling within a reporting period (from_date..to_date overlap).
- Accurate duration handling including half-day (0.5d) and multi-month spans.
- Fast execution via single-pass aggregation, select_related/prefetch_related,
  pagination, and signal-invalidated summary caching.
"""

from __future__ import annotations

import calendar
import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Iterable, Optional
from xml.sax.saxutils import escape as xml_escape

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.http import HttpResponse
from django.utils import timezone

from accounts.models import Department, User
from attendance.models import DailyAttendance
from leave_management.models import Approval, LeaveApplication, MonthlyLeaveReportSubmission
from staff.models import StaffProfile
from students.models import StudentProfile


MONTH_CHOICES = [(m, calendar.month_name[m]) for m in range(1, 13)]
REPORT_CACHE_VERSION_KEY = 'leave_reporting_cache_version'

PENDING_STATUSES = (
    LeaveApplication.Status.PENDING_MENTOR,
    LeaveApplication.Status.PENDING_TEACHER,
    LeaveApplication.Status.PENDING_HOD,
)


def get_report_cache_version() -> int:
    ver = cache.get(REPORT_CACHE_VERSION_KEY)
    if ver is None:
        ver = 1
        cache.set(REPORT_CACHE_VERSION_KEY, ver, timeout=None)
    return ver


def invalidate_leave_report_cache(**kwargs) -> None:
    try:
        cache.incr(REPORT_CACHE_VERSION_KEY)
    except ValueError:
        cache.set(REPORT_CACHE_VERSION_KEY, 2, timeout=None)


@receiver(post_save, sender=LeaveApplication)
@receiver(post_delete, sender=LeaveApplication)
@receiver(post_save, sender=Approval)
@receiver(post_delete, sender=Approval)
@receiver(post_save, sender=MonthlyLeaveReportSubmission)
@receiver(post_delete, sender=MonthlyLeaveReportSubmission)
def _on_leave_data_changed(sender, **kwargs):
    invalidate_leave_report_cache()


# ---------------------------------------------------------------------------
# Date, Period & Duration Utilities
# ---------------------------------------------------------------------------

def parse_month_year(raw_month, raw_year, *, default_date: Optional[date] = None) -> tuple[int, int]:
    """Parses and validates (month, year) query parameters with safe defaults."""
    ref = default_date or timezone.localdate()
    try:
        month = int(raw_month)
        if not 1 <= month <= 12:
            month = ref.month
    except (TypeError, ValueError):
        month = ref.month

    try:
        year = int(raw_year)
        if not 2000 <= year <= 2100:
            year = ref.year
    except (TypeError, ValueError):
        year = ref.year

    return month, year


def get_month_bounds(year: int, month: int) -> tuple[date, date]:
    """Returns inclusive (first_day, last_day) dates for the given calendar month."""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def get_three_month_sequence(start_year: int, start_month: int) -> list[dict]:
    """
    Dynamically computes 3 consecutive calendar months starting from (start_year, start_month),
    seamlessly handling cross-year rollovers (e.g., Nov 2026 -> Dec 2026 -> Jan 2027).
    """
    months = []
    for offset in range(3):
        zero_indexed = (start_month - 1) + offset
        y = start_year + (zero_indexed // 12)
        m = (zero_indexed % 12) + 1
        start_d, end_d = get_month_bounds(y, m)
        months.append({
            'year': y,
            'month': m,
            'label': start_d.strftime('%B %Y'),
            'short_label': start_d.strftime('%b %Y'),
            'start_date': start_d,
            'end_date': end_d,
        })
    return months


def get_year_choices(base_qs=None, *, cache_scope_key: str = '') -> list[int]:
    """Builds a sorted list of selectable years covering existing records and current/next year."""
    current_year = timezone.localdate().year
    cache_ver = get_report_cache_version()
    if cache_scope_key:
        ck = f"leave_yr_choices:{cache_ver}:{cache_scope_key}"
        cached = cache.get(ck)
        if cached is not None:
            return list(cached)

    years = {current_year - 1, current_year, current_year + 1}
    if base_qs is not None:
        for dt in base_qs.dates('created_at', 'year'):
            years.add(dt.year)
        for dt in base_qs.dates('from_date', 'year'):
            years.add(dt.year)
    result = sorted(years, reverse=True)
    if cache_scope_key:
        cache.set(ck, result, timeout=120)
    return result


def _aware_datetime_range(start_d: date, end_d: date) -> tuple[datetime, datetime]:
    tz = timezone.get_current_timezone()
    dt_start = datetime.combine(start_d, time.min)
    dt_end = datetime.combine(end_d, time.max)
    if timezone.is_naive(dt_start):
        dt_start = timezone.make_aware(dt_start, tz)
    if timezone.is_naive(dt_end):
        dt_end = timezone.make_aware(dt_end, tz)
    return dt_start, dt_end


def _local_date(dt: Optional[datetime]) -> Optional[date]:
    if dt is None:
        return None
    if timezone.is_aware(dt):
        return timezone.localtime(dt).date()
    return dt.date()


def calculate_leave_total_days(leave_type: str, from_date: Optional[date], to_date: Optional[date]) -> Decimal:
    """Calculates leave duration preserving half-day (0.5) and inclusive full-day counts."""
    if not from_date or not to_date:
        return Decimal('0')
    if leave_type == LeaveApplication.LeaveType.HALF_DAY:
        return Decimal('0.5')
    if to_date < from_date:
        return Decimal('0')
    return Decimal((to_date - from_date).days + 1)


def calculate_leave_days_in_period(
    leave_type: str,
    from_date: Optional[date],
    to_date: Optional[date],
    period_start: date,
    period_end: date,
) -> Decimal:
    """Calculates how many leave days of an application fall within [period_start, period_end]."""
    if not from_date or not to_date:
        return Decimal('0')
    if from_date > period_end or to_date < period_start:
        return Decimal('0')
    if leave_type == LeaveApplication.LeaveType.HALF_DAY:
        return Decimal('0.5')
    overlap_start = max(from_date, period_start)
    overlap_end = min(to_date, period_end)
    if overlap_end < overlap_start:
        return Decimal('0')
    return Decimal((overlap_end - overlap_start).days + 1)


def format_days_value(val: Decimal | float | int) -> str:
    """Formats Decimal day counts cleanly (e.g. 3 instead of 3.0, 0.5 stays 0.5)."""
    d = Decimal(str(val or 0))
    if d == d.to_integral():
        return str(int(d))
    return str(d.normalize())


# ---------------------------------------------------------------------------
# Authorization & Role Scoping
# ---------------------------------------------------------------------------

def resolve_hod_department(user: User):
    """Returns the Department attached to an HOD user's StaffProfile, memoized per request user."""
    if not user or not getattr(user, 'pk', None):
        return None
    if hasattr(user, '_cached_hod_dept'):
        return user._cached_hod_dept
    from staff.models import StaffProfile
    profile = StaffProfile.objects.select_related('department').filter(user=user).first()
    dept = profile.department if profile and profile.department else None
    user._cached_hod_dept = dept
    return dept


def get_role_scoped_applications(user: User, scope: str, *, department_id: Optional[str] = None):
    """
    Returns a base LeaveApplication queryset strictly scoped to the authorized role:
    - MENTOR: assigned mentored students only (student.mentor == user)
    - CLASS_TEACHER: assigned class students only (student.class_teacher == user)
    - HOD: assigned department students (or all if superuser/institutional HOD),
           with optional department filter enforced safely.
    """
    qs = LeaveApplication.objects.all()

    if scope == 'MENTOR':
        return qs.filter(student__mentor=user)

    if scope == 'CLASS_TEACHER':
        return qs.filter(student__class_teacher=user)

    if scope == 'HOD':
        hod_dept = resolve_hod_department(user)
        if hod_dept and not user.is_superuser:
            qs = qs.filter(student__department=hod_dept)
        elif department_id:
            try:
                dept_pk = int(department_id)
                qs = qs.filter(student__department_id=dept_pk)
            except (TypeError, ValueError):
                pass
        return qs

    return qs.none()


def apply_common_filters(
    qs,
    *,
    student_query: str = '',
    status_filter: str = '',
    stage_filter: str = '',
    section_filter: str = '',
):
    """Applies search and status/stage/section filters uniformly across leave lists & reports."""
    q_text = (student_query or '').strip()
    if q_text:
        name_filter = (
            Q(student__roll_number__icontains=q_text)
            | Q(student__user__first_name__icontains=q_text)
            | Q(student__user__last_name__icontains=q_text)
            | Q(student__user__email__icontains=q_text)
        )
        tokens = [tok for tok in q_text.split() if tok]
        if len(tokens) >= 2:
            name_filter |= (
                Q(student__user__first_name__icontains=tokens[0])
                & Q(student__user__last_name__icontains=' '.join(tokens[1:]))
            )
        qs = qs.filter(name_filter)

    status_val = (status_filter or '').strip().upper()
    if status_val == 'PENDING':
        qs = qs.filter(status__in=PENDING_STATUSES)
    elif status_val in {
        LeaveApplication.Status.PENDING_MENTOR,
        LeaveApplication.Status.PENDING_TEACHER,
        LeaveApplication.Status.PENDING_HOD,
        LeaveApplication.Status.APPROVED,
        LeaveApplication.Status.REJECTED,
    }:
        qs = qs.filter(status=status_val)

    stage_val = (stage_filter or '').strip().upper()
    if stage_val in {'MENTOR', 'CLASS_TEACHER', 'HOD'}:
        qs = qs.filter(
            Q(rejection_stage=stage_val)
            | Q(rejection_stage__isnull=True, approvals__level=stage_val, approvals__decision=Approval.Decision.REJECTED)
            | Q(rejection_stage='', approvals__level=stage_val, approvals__decision=Approval.Decision.REJECTED)
        ).distinct()

    sec_val = (section_filter or '').strip()
    if sec_val:
        qs = qs.filter(student__section__iexact=sec_val)

    return qs


def get_role_scoped_students(user: User, scope: str, *, department_id: Optional[str] = None, section_filter: str = ''):
    """Returns StudentProfile queryset strictly matching the caller's authorized scope."""
    qs = StudentProfile.objects.select_related('user', 'department', 'mentor', 'class_teacher')
    if scope == 'MENTOR':
        qs = qs.filter(mentor=user)
    elif scope == 'CLASS_TEACHER':
        qs = qs.filter(class_teacher=user)
    elif scope == 'HOD':
        hod_dept = resolve_hod_department(user)
        if hod_dept and not user.is_superuser:
            qs = qs.filter(department=hod_dept)
        elif department_id:
            try:
                qs = qs.filter(department_id=int(department_id))
            except (TypeError, ValueError):
                pass
    else:
        return qs.none()

    sec_val = (section_filter or '').strip()
    if sec_val:
        qs = qs.filter(section__iexact=sec_val)
    return qs


REPORT_CATEGORY_FILTERS = [
    ('ALL', 'All Applications'),
    ('MENTOR_APPROVED', 'Mentor Approved'),
    ('MENTOR_REJECTED', 'Mentor Rejected'),
    ('PENDING_MENTOR', 'Pending at Mentor Stage'),
    ('FORWARDED_TO_TEACHER', 'Forwarded to Class Teacher'),
    ('TEACHER_RECEIVED', 'Received from Mentors'),
    ('TEACHER_APPROVED', 'Class Teacher Approved'),
    ('TEACHER_REJECTED', 'Class Teacher Rejected'),
    ('PENDING_TEACHER', 'Pending at Class Teacher Stage'),
    ('FORWARDED_TO_HOD', 'Forwarded to HOD'),
    ('PENDING_HOD', 'Pending at HOD Stage'),
    ('FINAL_APPROVED', 'Final Approved'),
    ('FINAL_REJECTED', 'Final Rejected'),
]


def apply_report_category_filter(qs, category_filter: str):
    """Filters LeaveApplication queryset by Mentor/CT/HOD decision stage or final outcome."""
    cat = (category_filter or 'ALL').strip().upper()
    if cat == 'ALL' or not cat:
        return qs
    if cat == 'FINAL_APPROVED':
        return qs.filter(status=LeaveApplication.Status.APPROVED)
    if cat == 'FINAL_REJECTED':
        return qs.filter(status=LeaveApplication.Status.REJECTED)
    if cat == 'PENDING_MENTOR':
        return qs.filter(status=LeaveApplication.Status.PENDING_MENTOR)
    if cat == 'PENDING_TEACHER':
        return qs.filter(status=LeaveApplication.Status.PENDING_TEACHER)
    if cat == 'PENDING_HOD':
        return qs.filter(status=LeaveApplication.Status.PENDING_HOD)
    if cat in ('MENTOR_APPROVED', 'FORWARDED_TO_TEACHER'):
        return qs.filter(
            approvals__level=Approval.Level.MENTOR,
            approvals__decision=Approval.Decision.APPROVED,
        ).distinct()
    if cat == 'MENTOR_REJECTED':
        return qs.filter(
            Q(rejection_stage='MENTOR')
            | Q(approvals__level=Approval.Level.MENTOR, approvals__decision=Approval.Decision.REJECTED)
        ).distinct()
    if cat == 'TEACHER_RECEIVED':
        return qs.filter(
            Q(status__in=[LeaveApplication.Status.PENDING_TEACHER, LeaveApplication.Status.PENDING_HOD, LeaveApplication.Status.APPROVED])
            | Q(approvals__level__in=[Approval.Level.CLASS_TEACHER, Approval.Level.HOD])
            | Q(rejection_stage__in=['CLASS_TEACHER', 'HOD'])
        ).distinct()
    if cat in ('TEACHER_APPROVED', 'FORWARDED_TO_HOD'):
        return qs.filter(
            approvals__level=Approval.Level.CLASS_TEACHER,
            approvals__decision=Approval.Decision.APPROVED,
        ).distinct()
    if cat == 'TEACHER_REJECTED':
        return qs.filter(
            Q(rejection_stage='CLASS_TEACHER')
            | Q(approvals__level=Approval.Level.CLASS_TEACHER, approvals__decision=Approval.Decision.REJECTED)
        ).distinct()
    return qs


def apply_report_sorting(qs, sort_by: str):
    """Applies deterministic ordering options on detailed student leave tables."""
    sort_key = (sort_by or 'newest').strip().lower()
    if sort_key == 'oldest':
        return qs.order_by('created_at', 'id')
    if sort_key == 'student_asc':
        return qs.order_by('student__user__first_name', 'student__user__last_name', '-created_at')
    if sort_key == 'roll_asc':
        return qs.order_by('student__roll_number', '-created_at')
    if sort_key == 'days_desc':
        return qs.order_by('-to_date', 'from_date', '-created_at')
    return qs.order_by('-created_at', '-id')


# ---------------------------------------------------------------------------
# Record Enrichment (Zero Duplicate Counting)
# ---------------------------------------------------------------------------

@dataclass
class EnrichedLeaveRecord:
    """Presentation wrapper attaching single-pass approval & period metrics to LeaveApplication."""
    application: LeaveApplication
    student: object
    mentor_approval: Optional[Approval]
    teacher_approval: Optional[Approval]
    hod_approval: Optional[Approval]
    rejection_approval: Optional[Approval]
    final_approved_by: str
    final_approval_date: Optional[datetime]
    rejected_by: str
    rejection_stage_label: str
    rejection_date: Optional[datetime]
    rejection_remark: str
    decision_authority: str
    final_decision_date: Optional[datetime]
    total_days_display: str
    days_in_period_display: str
    is_multi_month: bool
    documents_count: int


def enrich_leave_records(
    applications: Iterable[LeaveApplication],
    *,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
) -> list[EnrichedLeaveRecord]:
    """
    Enriches prefetched LeaveApplication instances using in-memory prefetched
    approvals & documents so zero extra queries are emitted and no row duplicates occur.
    """
    rows: list[EnrichedLeaveRecord] = []
    stage_labels = {
        'MENTOR': 'Mentor',
        'CLASS_TEACHER': 'Class Teacher',
        'HOD': 'HOD',
    }

    for app in applications:
        approvals_list = list(app.approvals.all())
        by_level = {a.level: a for a in approvals_list}
        mentor_app = by_level.get(Approval.Level.MENTOR)
        teacher_app = by_level.get(Approval.Level.CLASS_TEACHER)
        hod_app = by_level.get(Approval.Level.HOD)

        rej_app = None
        if app.status == LeaveApplication.Status.REJECTED:
            if app.rejection_stage and app.rejection_stage in by_level:
                candidate = by_level[app.rejection_stage]
                if candidate.decision == Approval.Decision.REJECTED:
                    rej_app = candidate
            if rej_app is None:
                for step in reversed(approvals_list):
                    if step.decision == Approval.Decision.REJECTED:
                        rej_app = step
                        break

        final_approved_by = ''
        final_approval_date = None
        if app.status == LeaveApplication.Status.APPROVED:
            if hod_app and hod_app.decision == Approval.Decision.APPROVED:
                final_approved_by = hod_app.authority.get_full_name() or hod_app.authority.username
                final_approval_date = hod_app.decision_date
            else:
                final_approved_by = 'Head of Department (HOD)'
                final_approval_date = app.updated_at

        rejected_by = ''
        rejection_stage_label = ''
        rejection_date = None
        rejection_remark = ''
        if app.status == LeaveApplication.Status.REJECTED:
            stage_code = app.rejection_stage or (rej_app.level if rej_app else '')
            rejection_stage_label = stage_labels.get(stage_code, 'Staff')
            if rej_app:
                rejected_by = rej_app.authority.get_full_name() or rej_app.authority.username
                rejection_date = rej_app.decision_date
                rejection_remark = rej_app.remark or ''
            else:
                rejected_by = rejection_stage_label
                rejection_date = app.updated_at

        if app.status == LeaveApplication.Status.APPROVED:
            decision_authority = f"{final_approved_by} (HOD)"
            final_decision_date = final_approval_date
        elif app.status == LeaveApplication.Status.REJECTED:
            decision_authority = f"{rejected_by} ({rejection_stage_label})"
            final_decision_date = rejection_date
        else:
            decision_authority = 'Pending Review'
            final_decision_date = None

        total_days = calculate_leave_total_days(app.leave_type, app.from_date, app.to_date)
        if period_start and period_end:
            days_in_period = calculate_leave_days_in_period(
                app.leave_type, app.from_date, app.to_date, period_start, period_end
            )
            days_in_period_display = format_days_value(days_in_period)
        else:
            days_in_period_display = format_days_value(total_days)

        is_multi_month = bool(
            app.from_date and app.to_date
            and (app.from_date.year, app.from_date.month) != (app.to_date.year, app.to_date.month)
        )
        docs_count = len(list(app.documents.all()))

        rows.append(
            EnrichedLeaveRecord(
                application=app,
                student=app.student,
                mentor_approval=mentor_app,
                teacher_approval=teacher_app,
                hod_approval=hod_app,
                rejection_approval=rej_app,
                final_approved_by=final_approved_by,
                final_approval_date=final_approval_date,
                rejected_by=rejected_by,
                rejection_stage_label=rejection_stage_label,
                rejection_date=rejection_date,
                rejection_remark=rejection_remark,
                decision_authority=decision_authority,
                final_decision_date=final_decision_date,
                total_days_display=format_days_value(total_days),
                days_in_period_display=days_in_period_display,
                is_multi_month=is_multi_month,
                documents_count=docs_count,
            )
        )
    return rows


# ---------------------------------------------------------------------------
# Paginated Records Query (Approved / Rejected / Pending)
# ---------------------------------------------------------------------------

def get_filtered_leave_records(
    user: User,
    scope: str,
    record_status: str,
    *,
    student_query: str = '',
    stage_filter: str = '',
    section_filter: str = '',
    department_id: Optional[str] = None,
    page_number=1,
    per_page: int = 20,
) -> dict:
    """
    Fetches paginated, role-scoped leave applications with final status APPROVED or REJECTED
    (or pending stage) plus enriched approval/rejection metadata.
    """
    base_qs = get_role_scoped_applications(user, scope, department_id=department_id)
    if record_status == 'APPROVED':
        qs = base_qs.filter(status=LeaveApplication.Status.APPROVED)
    elif record_status == 'REJECTED':
        qs = base_qs.filter(status=LeaveApplication.Status.REJECTED)
    elif record_status == 'PENDING_MENTOR':
        qs = base_qs.filter(status=LeaveApplication.Status.PENDING_MENTOR)
    elif record_status == 'PENDING_TEACHER':
        qs = base_qs.filter(status=LeaveApplication.Status.PENDING_TEACHER)
    elif record_status == 'PENDING_HOD':
        qs = base_qs.filter(status=LeaveApplication.Status.PENDING_HOD)
    else:
        qs = base_qs

    qs = apply_common_filters(
        qs,
        student_query=student_query,
        stage_filter=stage_filter if record_status == 'REJECTED' else '',
        section_filter=section_filter,
    )

    order_field = '-created_at' if record_status.startswith('PENDING') else '-updated_at'
    qs = (
        qs.select_related(
            'student__user',
            'student__department',
            'student__mentor',
            'student__class_teacher',
        )
        .prefetch_related('documents', 'approvals__authority')
        .order_by(order_field, '-id')
    )

    paginator = Paginator(qs, per_page)
    page_obj = paginator.get_page(page_number)
    enriched_rows = enrich_leave_records(page_obj.object_list)

    return {
        'page_obj': page_obj,
        'records': enriched_rows,
        'total_count': paginator.count,
    }


# ---------------------------------------------------------------------------
# Monthly & Three-Month Reporting Engine
# ---------------------------------------------------------------------------

def _compute_genuine_absence_metrics(
    scoped_students_qs,
    period_start: date,
    period_end: date,
    department=None,
) -> dict:
    """
    Computes genuine student Absence Rate ONLY if real DailyAttendance records exist
    for the authorized students inside [period_start, period_end].
    - Excludes Sundays and official ASM holidays from scheduled working days.
    - Never treats ON_LEAVE (approved leave) as an unexcused absence.
    - Never uses static/default AttendanceRecord rows or invented percentages.
    """
    period_label = f"{period_start.strftime('%d %b %Y')} to {period_end.strftime('%d %b %Y')}"
    att_rows = list(
        DailyAttendance.objects.filter(
            student__in=scoped_students_qs,
            date__range=(period_start, period_end),
        ).values_list('student_id', 'date', 'status')
    )
    if not att_rows:
        return {
            'available': False,
            'absence_rate': None,
            'absence_rate_display': 'N/A',
            'absent_days': 0,
            'present_days': 0,
            'on_leave_days': 0,
            'half_days': 0,
            'scheduled_student_days': 0,
            'source': 'No recorded attendance logs in reporting period',
            'period_label': period_label,
            'status_message': 'Attendance data unavailable – Absence rate cannot be calculated.',
        }

    from calendar_management.services import inspect_date_range_calendar
    cal_summary = inspect_date_range_calendar(period_start, period_end, department=department)
    holiday_dates = set()
    for d_info in cal_summary.get('days', []):
        if d_info.get('is_holiday'):
            raw_d = d_info.get('date')
            holiday_dates.add(date.fromisoformat(raw_d) if isinstance(raw_d, str) else raw_d)

    absent_days = 0
    present_days = 0
    on_leave_days = 0
    half_days = 0
    scheduled_student_days = 0

    for _, att_d, att_status in att_rows:
        if att_d in holiday_dates:
            continue
        scheduled_student_days += 1
        if att_status == DailyAttendance.Status.ABSENT:
            absent_days += 1
        elif att_status == DailyAttendance.Status.PRESENT:
            present_days += 1
        elif att_status == DailyAttendance.Status.ON_LEAVE:
            on_leave_days += 1
        elif att_status == DailyAttendance.Status.HALF_DAY:
            half_days += 1

    if scheduled_student_days <= 0:
        return {
            'available': False,
            'absence_rate': None,
            'absence_rate_display': 'N/A',
            'absent_days': 0,
            'present_days': 0,
            'on_leave_days': 0,
            'half_days': 0,
            'scheduled_student_days': 0,
            'source': 'DailyAttendance Log (non-holiday filter left 0 teaching days)',
            'period_label': period_label,
            'status_message': 'Attendance data unavailable – Absence rate cannot be calculated.',
        }

    absence_rate = round((absent_days / scheduled_student_days) * 100.0, 1)
    return {
        'available': True,
        'absence_rate': absence_rate,
        'absence_rate_display': f'{absence_rate:.1f}%',
        'absent_days': absent_days,
        'present_days': present_days,
        'on_leave_days': on_leave_days,
        'half_days': half_days,
        'scheduled_student_days': scheduled_student_days,
        'source': 'DailyAttendance Log (excluding Sundays & ASM Holidays; On-Leave excluded from absences)',
        'period_label': period_label,
        'status_message': (
            f"{absent_days} absent day(s) out of {scheduled_student_days} scheduled teaching student-day(s) "
            f"(ON_LEAVE: {on_leave_days} day(s) excluded from unexcused absences)."
        ),
    }


def _compute_period_summary(
    *,
    scoped_base,
    scoped_students_qs,
    period_start: date,
    period_end: date,
    months_meta: list[dict],
    student_query: str = '',
    section_filter: str = '',
    department=None,
) -> dict:
    """
    Computes accurate, duplicate-free summary metrics from actual database rows.
    Counts each LeaveApplication strictly once while recording Mentor, Class Teacher,
    and HOD stage-level decisions separately from Final Outcomes.
    """
    dt_start, dt_end = _aware_datetime_range(period_start, period_end)

    # Apply student/department/division filter without status filter so period totals stay complete
    filtered_base = apply_common_filters(
        scoped_base,
        student_query=student_query,
        section_filter=section_filter,
    )

    submitted_rows = list(
        filtered_base.filter(created_at__gte=dt_start, created_at__lte=dt_end).values_list(
            'id',
            'status',
            'rejection_stage',
            'leave_type',
            'from_date',
            'to_date',
            'created_at',
            'student_id',
            'student__roll_number',
            'student__user__first_name',
            'student__user__last_name',
            'student__user__username',
            'student__department__code',
            'student__section',
        )
    )

    submitted_app_ids = [r[0] for r in submitted_rows]
    approvals_by_app: dict[int, dict[str, str]] = {}
    if submitted_app_ids:
        for app_id, lvl, dec in Approval.objects.filter(
            application_id__in=submitted_app_ids
        ).values_list('application_id', 'level', 'decision'):
            approvals_by_app.setdefault(app_id, {})[lvl] = dec

    submitted_total = len(submitted_rows)
    submitted_approved = 0
    submitted_rejected = 0
    submitted_pending = 0
    submitted_pending_mentor = 0
    submitted_pending_teacher = 0
    submitted_pending_hod = 0
    submitted_approved_days = Decimal('0')

    # Distinct stage-level counts (intermediate approvals NEVER equal final approval)
    mentor_approved = 0
    mentor_rejected = 0
    teacher_received = 0
    teacher_approved = 0
    teacher_rejected = 0
    hod_approved = 0
    hod_rejected = 0

    rejected_by_stage = {'MENTOR': 0, 'CLASS_TEACHER': 0, 'HOD': 0}
    missing_stage_rejected_ids = []

    month_buckets = {
        (m['year'], m['month']): {
            'year': m['year'],
            'month': m['month'],
            'label': m['label'],
            'short_label': m['short_label'],
            'start_date': m['start_date'],
            'end_date': m['end_date'],
            'total': 0,
            'approved': 0,
            'rejected': 0,
            'pending': 0,
            'mentor_approved': 0,
            'mentor_rejected': 0,
            'teacher_approved': 0,
            'teacher_rejected': 0,
            'hod_approved': 0,
            'hod_rejected': 0,
            'approved_days_submitted': Decimal('0'),
            'approved_days_in_month': Decimal('0'),
        }
        for m in months_meta
    }

    daily_counts: dict[date, int] = {}
    dept_class_map: dict[tuple[str, str], dict] = {}
    student_stats_map: dict[int, dict] = {}

    for (
        app_id, st, rej_stage, l_type, f_date, t_date, created_at,
        st_id, roll_no, f_name, l_name, u_name, dept_code, st_sec,
    ) in submitted_rows:
        c_date = _local_date(created_at)
        if c_date:
            daily_counts[c_date] = daily_counts.get(c_date, 0) + 1
        bucket = month_buckets.get((c_date.year, c_date.month)) if c_date else None
        if bucket is not None:
            bucket['total'] += 1

        dc_key = (dept_code or 'N/A', st_sec or '-')
        dc_entry = dept_class_map.setdefault(dc_key, {
            'department_code': dept_code or 'N/A',
            'section': st_sec or '-',
            'total': 0,
            'approved': 0,
            'rejected': 0,
            'pending': 0,
            'approved_days': Decimal('0'),
        })
        dc_entry['total'] += 1

        full_student_name = f"{f_name} {l_name}".strip() or u_name
        st_entry = student_stats_map.setdefault(st_id, {
            'student_id': st_id,
            'student_name': full_student_name,
            'roll_number': roll_no,
            'department_code': dept_code or 'N/A',
            'section': st_sec or '-',
            'total_apps': 0,
            'approved_apps': 0,
            'rejected_apps': 0,
            'pending_apps': 0,
            'requested_days': Decimal('0'),
            'approved_days': Decimal('0'),
        })
        dur = calculate_leave_total_days(l_type, f_date, t_date)
        st_entry['total_apps'] += 1
        st_entry['requested_days'] += dur

        app_levels = approvals_by_app.get(app_id, {})
        m_dec = app_levels.get(Approval.Level.MENTOR)
        t_dec = app_levels.get(Approval.Level.CLASS_TEACHER)
        h_dec = app_levels.get(Approval.Level.HOD)

        if m_dec == Approval.Decision.APPROVED:
            mentor_approved += 1
            if bucket is not None:
                bucket['mentor_approved'] += 1
        elif m_dec == Approval.Decision.REJECTED or (st == LeaveApplication.Status.REJECTED and rej_stage == 'MENTOR'):
            mentor_rejected += 1
            if bucket is not None:
                bucket['mentor_rejected'] += 1

        if (
            st in (LeaveApplication.Status.PENDING_TEACHER, LeaveApplication.Status.PENDING_HOD, LeaveApplication.Status.APPROVED)
            or t_dec is not None
            or h_dec is not None
            or rej_stage in ('CLASS_TEACHER', 'HOD')
        ):
            teacher_received += 1

        if t_dec == Approval.Decision.APPROVED:
            teacher_approved += 1
            if bucket is not None:
                bucket['teacher_approved'] += 1
        elif t_dec == Approval.Decision.REJECTED or (st == LeaveApplication.Status.REJECTED and rej_stage == 'CLASS_TEACHER'):
            teacher_rejected += 1
            if bucket is not None:
                bucket['teacher_rejected'] += 1

        if h_dec == Approval.Decision.APPROVED or st == LeaveApplication.Status.APPROVED:
            hod_approved += 1
            if bucket is not None:
                bucket['hod_approved'] += 1
        elif h_dec == Approval.Decision.REJECTED or (st == LeaveApplication.Status.REJECTED and rej_stage == 'HOD'):
            hod_rejected += 1
            if bucket is not None:
                bucket['hod_rejected'] += 1

        if st == LeaveApplication.Status.APPROVED:
            submitted_approved += 1
            submitted_approved_days += dur
            dc_entry['approved'] += 1
            dc_entry['approved_days'] += dur
            st_entry['approved_apps'] += 1
            st_entry['approved_days'] += dur
            if bucket is not None:
                bucket['approved'] += 1
                bucket['approved_days_submitted'] += dur
        elif st == LeaveApplication.Status.REJECTED:
            submitted_rejected += 1
            dc_entry['rejected'] += 1
            st_entry['rejected_apps'] += 1
            if bucket is not None:
                bucket['rejected'] += 1
            if rej_stage in rejected_by_stage:
                rejected_by_stage[rej_stage] += 1
            else:
                missing_stage_rejected_ids.append(app_id)
        else:
            submitted_pending += 1
            dc_entry['pending'] += 1
            st_entry['pending_apps'] += 1
            if bucket is not None:
                bucket['pending'] += 1
            if st == LeaveApplication.Status.PENDING_MENTOR:
                submitted_pending_mentor += 1
            elif st == LeaveApplication.Status.PENDING_TEACHER:
                submitted_pending_teacher += 1
            elif st == LeaveApplication.Status.PENDING_HOD:
                submitted_pending_hod += 1

    # Backfill rejection stage from Approval table if any legacy rejected record lacked rejection_stage
    if missing_stage_rejected_ids:
        seen_ids = set()
        for app_id, lvl in Approval.objects.filter(
            application_id__in=missing_stage_rejected_ids,
            decision=Approval.Decision.REJECTED,
        ).values_list('application_id', 'level'):
            if app_id not in seen_ids and lvl in rejected_by_stage:
                seen_ids.add(app_id)
                rejected_by_stage[lvl] += 1

    # Leave days falling strictly within [period_start, period_end] for APPROVED applications
    approved_overlapping = list(
        filtered_base.filter(
            status=LeaveApplication.Status.APPROVED,
            from_date__lte=period_end,
            to_date__gte=period_start,
        ).values_list('id', 'leave_type', 'from_date', 'to_date')
    )

    leave_days_in_period = Decimal('0')
    cross_period_approved_count = 0
    for _, l_type, f_date, t_date in approved_overlapping:
        leave_days_in_period += calculate_leave_days_in_period(
            l_type, f_date, t_date, period_start, period_end
        )
        if f_date < period_start or t_date > period_end:
            cross_period_approved_count += 1
        for m in months_meta:
            b = month_buckets[(m['year'], m['month'])]
            b['approved_days_in_month'] += calculate_leave_days_in_period(
                l_type, f_date, t_date, m['start_date'], m['end_date']
            )

    # Final decisions recorded in [dt_start, dt_end] (Rule 4: decision_date based)
    decided_rows = list(
        Approval.objects.filter(
            application__in=filtered_base,
            decision_date__gte=dt_start,
            decision_date__lte=dt_end,
        )
        .filter(
            Q(level=Approval.Level.HOD, decision=Approval.Decision.APPROVED, application__status=LeaveApplication.Status.APPROVED)
            | Q(decision=Approval.Decision.REJECTED, application__status=LeaveApplication.Status.REJECTED)
        )
        .values_list('application_id', 'decision', 'level')
    )
    decided_approved_ids = set()
    decided_rejected_ids = set()
    decided_rejected_by_stage = {'MENTOR': 0, 'CLASS_TEACHER': 0, 'HOD': 0}
    for app_id, dec, lvl in decided_rows:
        if dec == Approval.Decision.APPROVED:
            decided_approved_ids.add(app_id)
        elif dec == Approval.Decision.REJECTED and app_id not in decided_rejected_ids:
            decided_rejected_ids.add(app_id)
            if lvl in decided_rejected_by_stage:
                decided_rejected_by_stage[lvl] += 1

    monthly_breakdown = []
    for m in months_meta:
        b = month_buckets[(m['year'], m['month'])]
        b['approved_days_submitted_display'] = format_days_value(b['approved_days_submitted'])
        b['approved_days_in_month_display'] = format_days_value(b['approved_days_in_month'])
        monthly_breakdown.append(b)

    # Module 7 explicit rate formulas (safe N/A when denominator is 0)
    decided_total = submitted_approved + submitted_rejected
    approval_rate = round((submitted_approved / decided_total) * 100.0, 1) if decided_total > 0 else None
    rejection_rate = round((submitted_rejected / decided_total) * 100.0, 1) if decided_total > 0 else None
    pending_rate = round((submitted_pending / submitted_total) * 100.0, 1) if submitted_total > 0 else None

    students_covered_count = scoped_students_qs.count()
    leave_application_rate = (
        round((submitted_total / students_covered_count) * 100.0, 1)
        if students_covered_count > 0
        else None
    )

    absence_metrics = _compute_genuine_absence_metrics(
        scoped_students_qs,
        period_start,
        period_end,
        department=department,
    )

    # Build trend points (weekly buckets for single month, or month buckets for 3-month report)
    if len(months_meta) > 1:
        trend_points = [(b['short_label'], b['total']) for b in monthly_breakdown]
    else:
        trend_points = [
            ('Wk 1 (1-7)', 0),
            ('Wk 2 (8-14)', 0),
            ('Wk 3 (15-21)', 0),
            ('Wk 4 (22+)', 0),
        ]
        wk_totals = [0, 0, 0, 0]
        for d_val, cnt in daily_counts.items():
            idx = 0 if d_val.day <= 7 else (1 if d_val.day <= 14 else (2 if d_val.day <= 21 else 3))
            wk_totals[idx] += cnt
        trend_points = [(trend_points[i][0], wk_totals[i]) for i in range(4)]

    department_class_breakdown = sorted(
        [
            {
                **item,
                'approved_days_display': format_days_value(item['approved_days']),
            }
            for item in dept_class_map.values()
        ],
        key=lambda x: (x['department_code'], x['section']),
    )

    student_leave_breakdown = sorted(
        [
            {
                **item,
                'requested_days_display': format_days_value(item['requested_days']),
                'approved_days_display': format_days_value(item['approved_days']),
                'approved_days_float': float(item['approved_days']),
                'requested_days_float': float(item['requested_days']),
            }
            for item in student_stats_map.values()
        ],
        key=lambda x: (-x['approved_days_float'], -x['total_apps'], x['roll_number']),
    )

    return {
        'submitted_total': submitted_total,
        'submitted_approved': submitted_approved,
        'submitted_rejected': submitted_rejected,
        'submitted_pending': submitted_pending,
        'submitted_pending_mentor': submitted_pending_mentor,
        'submitted_pending_teacher': submitted_pending_teacher,
        'submitted_pending_hod': submitted_pending_hod,
        'mentor_approved': mentor_approved,
        'mentor_rejected': mentor_rejected,
        'forwarded_to_teacher': mentor_approved,
        'teacher_received': teacher_received,
        'teacher_approved': teacher_approved,
        'teacher_rejected': teacher_rejected,
        'forwarded_to_hod': teacher_approved,
        'hod_approved': hod_approved,
        'hod_rejected': hod_rejected,
        'decided_total': decided_total,
        'approval_rate': approval_rate,
        'rejection_rate': rejection_rate,
        'pending_rate': pending_rate,
        'approval_rate_display': f'{approval_rate:.1f}%' if approval_rate is not None else 'N/A',
        'rejection_rate_display': f'{rejection_rate:.1f}%' if rejection_rate is not None else 'N/A',
        'pending_rate_display': f'{pending_rate:.1f}%' if pending_rate is not None else 'N/A',
        'students_covered_count': students_covered_count,
        'leave_application_rate_display': f'{leave_application_rate:.1f}%' if leave_application_rate is not None else 'N/A',
        'absence': absence_metrics,
        'submitted_approved_days': submitted_approved_days,
        'submitted_approved_days_display': format_days_value(submitted_approved_days),
        'leave_days_in_period': leave_days_in_period,
        'leave_days_in_period_display': format_days_value(leave_days_in_period),
        'cross_period_approved_count': cross_period_approved_count,
        'rejected_by_stage': rejected_by_stage,
        'decided_approved_count': len(decided_approved_ids),
        'decided_rejected_count': len(decided_rejected_ids),
        'decided_rejected_by_stage': decided_rejected_by_stage,
        'monthly_breakdown': monthly_breakdown,
        'trend_points': trend_points,
        'department_class_breakdown': department_class_breakdown,
        'student_leave_breakdown': student_leave_breakdown,
    }


def get_staff_submission_statuses(
    user: User,
    *,
    reporting_year: int,
    reporting_month: int,
    department_id: Optional[str] = None,
    report_scope: str = 'MONTHLY',
) -> list[dict]:
    """
    Returns reporting submission statuses across all Mentors & Class Teachers
    within HOD's authorized department(s) for Module 5 & 6 tables.
    """
    hod_dept = resolve_hod_department(user)
    staff_qs = StaffProfile.objects.select_related('user', 'department').filter(
        user__role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER],
        user__is_active=True,
    )
    if hod_dept and not user.is_superuser:
        staff_qs = staff_qs.filter(department=hod_dept)
    elif department_id:
        try:
            staff_qs = staff_qs.filter(department_id=int(department_id))
        except (TypeError, ValueError):
            pass

    staff_list = list(staff_qs.order_by('user__role', 'user__first_name', 'user__last_name'))
    user_ids = [s.user_id for s in staff_list]
    subs_by_key = {}
    if user_ids:
        for sub in MonthlyLeaveReportSubmission.objects.filter(
            submitted_by_id__in=user_ids,
            reporting_year=reporting_year,
            reporting_month=reporting_month,
            report_scope=report_scope,
            is_latest=True,
        ):
            subs_by_key[(sub.submitted_by_id, sub.staff_role)] = sub

    rows = []
    for sp in staff_list:
        role_code = sp.user.role
        sub = subs_by_key.get((sp.user_id, role_code))
        rows.append({
            'staff_profile': sp,
            'staff_name': sp.user.get_full_name() or sp.user.username,
            'staff_id': sp.staff_id or '-',
            'role_code': role_code,
            'role_label': sp.user.get_role_display(),
            'department_code': sp.department.code if sp.department else '-',
            'assigned_division': sp.assigned_division or sp.assigned_batch or '-',
            'submission': sub,
            'status_code': sub.status if sub else MonthlyLeaveReportSubmission.SubmissionStatus.NOT_GENERATED,
            'status_label': sub.get_status_display() if sub else 'Not Generated',
            'version': sub.version if sub else 0,
            'submitted_at': sub.submitted_at if sub else None,
        })
    return rows


def build_period_leave_report(
    user: User,
    scope: str,
    *,
    months_meta: list[dict],
    student_query: str = '',
    status_filter: str = '',
    category_filter: str = 'ALL',
    section_filter: str = '',
    sort_by: str = 'newest',
    department_id: Optional[str] = None,
    page_number=1,
    per_page: int = 20,
    paginate: bool = True,
) -> dict:
    """
    Generates complete Monthly (1-month) or Three-Month report data and paginated/full rows.
    """
    period_start = months_meta[0]['start_date']
    period_end = months_meta[-1]['end_date']
    dt_start, dt_end = _aware_datetime_range(period_start, period_end)

    scoped_base = get_role_scoped_applications(user, scope, department_id=department_id)
    scoped_students_qs = get_role_scoped_students(
        user, scope, department_id=department_id, section_filter=section_filter
    )

    hod_dept = resolve_hod_department(user) if scope == 'HOD' else None
    filter_dept = hod_dept
    if not filter_dept and department_id:
        try:
            filter_dept = Department.objects.filter(pk=int(department_id)).first()
        except (TypeError, ValueError):
            filter_dept = None

    cache_ver = get_report_cache_version()
    cache_key = (
        f"leave_rpt_v2:{cache_ver}:{scope}:{user.pk}:{department_id or 'all'}:"
        f"{(section_filter or '').strip().lower()}:{period_start.isoformat()}:{period_end.isoformat()}:"
        f"{(student_query or '').strip().lower()}"
    )
    summary = cache.get(cache_key)
    if summary is None:
        summary = _compute_period_summary(
            scoped_base=scoped_base,
            scoped_students_qs=scoped_students_qs,
            period_start=period_start,
            period_end=period_end,
            months_meta=months_meta,
            student_query=student_query,
            section_filter=section_filter,
            department=filter_dept,
        )
        cache.set(cache_key, summary, timeout=60)

    table_qs = apply_common_filters(
        scoped_base.filter(created_at__gte=dt_start, created_at__lte=dt_end),
        student_query=student_query,
        status_filter=status_filter,
        section_filter=section_filter,
    )
    table_qs = apply_report_category_filter(table_qs, category_filter)
    table_qs = (
        table_qs.select_related(
            'student__user',
            'student__department',
            'student__mentor',
            'student__class_teacher',
        )
        .prefetch_related('documents', 'approvals__authority')
    )
    table_qs = apply_report_sorting(table_qs, sort_by)

    if paginate:
        paginator = Paginator(table_qs, per_page)
        page_obj = paginator.get_page(page_number)
        rows = enrich_leave_records(
            page_obj.object_list,
            period_start=period_start,
            period_end=period_end,
        )
        filtered_count = paginator.count
    else:
        page_obj = None
        all_apps = list(table_qs)
        rows = enrich_leave_records(
            all_apps,
            period_start=period_start,
            period_end=period_end,
        )
        filtered_count = len(rows)

    departments = (
        Department.objects.all().order_by('name')
        if scope == 'HOD' and (user.is_superuser or hod_dept is None)
        else ([hod_dept] if hod_dept else [])
    )

    div_cache_key = f"leave_div_choices:{cache_ver}:{scope}:{user.pk}:{department_id or 'all'}"
    division_choices = cache.get(div_cache_key)
    if division_choices is None:
        division_choices = list(
            get_role_scoped_students(user, scope, department_id=department_id)
            .exclude(section='')
            .values_list('section', flat=True)
            .distinct()
            .order_by('section')
        )
        cache.set(div_cache_key, division_choices, timeout=120)

    report_scope_code = (
        MonthlyLeaveReportSubmission.ReportScope.THREE_MONTH
        if len(months_meta) > 1
        else MonthlyLeaveReportSubmission.ReportScope.MONTHLY
    )
    staff_submissions = (
        get_staff_submission_statuses(
            user,
            reporting_year=period_start.year,
            reporting_month=period_start.month,
            department_id=department_id,
            report_scope=report_scope_code,
        )
        if scope == 'HOD'
        else []
    )

    return {
        'period_start': period_start,
        'period_end': period_end,
        'months_meta': months_meta,
        'summary': summary,
        'records': rows,
        'page_obj': page_obj,
        'filtered_count': filtered_count,
        'year_choices': get_year_choices(scoped_base, cache_scope_key=f"{scope}:{user.pk}:{department_id or 'all'}"),
        'month_choices': MONTH_CHOICES,
        'departments': departments,
        'can_filter_department': scope == 'HOD' and (user.is_superuser or hod_dept is None),
        'division_choices': division_choices,
        'category_choices': REPORT_CATEGORY_FILTERS,
        'staff_submissions': staff_submissions,
    }


def get_staff_report_submission_history(
    user: User,
    staff_role: str,
    year: int,
    month: int,
    report_scope: str = MonthlyLeaveReportSubmission.ReportScope.MONTHLY,
) -> tuple[Optional[MonthlyLeaveReportSubmission], list[MonthlyLeaveReportSubmission]]:
    """Returns (latest_submission, all_versions_desc) for the staff member & period."""
    qs = MonthlyLeaveReportSubmission.objects.filter(
        submitted_by=user,
        staff_role=staff_role,
        reporting_year=year,
        reporting_month=month,
        report_scope=report_scope,
    ).select_related('department', 'reviewed_by').order_by('-version')
    versions = list(qs)
    latest = versions[0] if versions else None
    return latest, versions


@transaction.atomic
def save_staff_monthly_report_submission(
    *,
    user: User,
    staff_role: str,
    year: int,
    month: int,
    report_scope: str = MonthlyLeaveReportSubmission.ReportScope.MONTHLY,
    action: str = 'generate',
    staff_remarks: str = '',
    docx_bytes: bytes = b'',
    filename: str = '',
    report_data: Optional[dict] = None,
) -> MonthlyLeaveReportSubmission:
    """
    Executes the Versioned Monthly Report Generation & Submission workflow:
    - action='generate': creates/updates an unsubmitted GENERATED draft (or starts new
      version if prior version was already submitted/reviewed/revision-requested).
    - action='submit': generates & submits the report to HOD as SUBMITTED (or RESUBMITTED
      when prior submitted versions exist), preserving all previous versions intact.
    """
    summary = (report_data or {}).get('summary', {})
    staff_profile = StaffProfile.objects.select_related('department').filter(user=user).first()
    dept = staff_profile.department if staff_profile else None

    if staff_role == MonthlyLeaveReportSubmission.StaffRole.MENTOR:
        role_approved = int(summary.get('mentor_approved', 0))
        role_rejected = int(summary.get('mentor_rejected', 0))
        role_pending = int(summary.get('submitted_pending_mentor', 0))
    else:
        role_approved = int(summary.get('teacher_approved', 0))
        role_rejected = int(summary.get('teacher_rejected', 0))
        role_pending = int(summary.get('submitted_pending_teacher', 0))

    snapshot_json = {
        'submitted_total': int(summary.get('submitted_total', 0)),
        'final_approved': int(summary.get('submitted_approved', 0)),
        'final_rejected': int(summary.get('submitted_rejected', 0)),
        'submitted_pending': int(summary.get('submitted_pending', 0)),
        'mentor_approved': int(summary.get('mentor_approved', 0)),
        'mentor_rejected': int(summary.get('mentor_rejected', 0)),
        'teacher_approved': int(summary.get('teacher_approved', 0)),
        'teacher_rejected': int(summary.get('teacher_rejected', 0)),
        'approval_rate': summary.get('approval_rate_display', 'N/A'),
        'rejection_rate': summary.get('rejection_rate_display', 'N/A'),
        'pending_rate': summary.get('pending_rate_display', 'N/A'),
        'approved_days_in_period': str(summary.get('leave_days_in_period_display', '0')),
    }

    now_ts = timezone.now()
    existing_latest = (
        MonthlyLeaveReportSubmission.objects.filter(
            submitted_by=user,
            staff_role=staff_role,
            reporting_year=year,
            reporting_month=month,
            report_scope=report_scope,
        )
        .order_by('-version')
        .first()
    )

    submitted_statuses = {
        MonthlyLeaveReportSubmission.SubmissionStatus.SUBMITTED,
        MonthlyLeaveReportSubmission.SubmissionStatus.RECEIVED,
        MonthlyLeaveReportSubmission.SubmissionStatus.REVIEWED,
        MonthlyLeaveReportSubmission.SubmissionStatus.REVISION_REQUESTED,
        MonthlyLeaveReportSubmission.SubmissionStatus.RESUBMITTED,
    }

    if existing_latest and existing_latest.status not in submitted_statuses:
        sub = existing_latest
        is_resubmission = sub.version > 1
    else:
        next_ver = (existing_latest.version + 1) if existing_latest else 1
        is_resubmission = next_ver > 1
        MonthlyLeaveReportSubmission.objects.filter(
            submitted_by=user,
            staff_role=staff_role,
            reporting_year=year,
            reporting_month=month,
            report_scope=report_scope,
            is_latest=True,
        ).update(is_latest=False)
        sub = MonthlyLeaveReportSubmission(
            submitted_by=user,
            staff_role=staff_role,
            department=dept,
            reporting_month=month,
            reporting_year=year,
            report_scope=report_scope,
            version=next_ver,
            is_latest=True,
        )

    sub.department = dept
    sub.is_latest = True
    sub.total_applications = int(summary.get('submitted_total', 0))
    sub.approved_count = role_approved
    sub.rejected_count = role_rejected
    sub.pending_count = role_pending
    sub.final_approved_count = int(summary.get('submitted_approved', 0))
    sub.final_rejected_count = int(summary.get('submitted_rejected', 0))
    sub.approved_leave_days = summary.get('leave_days_in_period', Decimal('0'))
    sub.summary_snapshot = snapshot_json
    if staff_remarks:
        sub.staff_remarks = staff_remarks.strip()

    if action == 'submit':
        sub.status = (
            MonthlyLeaveReportSubmission.SubmissionStatus.RESUBMITTED
            if is_resubmission
            else MonthlyLeaveReportSubmission.SubmissionStatus.SUBMITTED
        )
        sub.submitted_at = now_ts
        sub.generated_at = sub.generated_at or now_ts
    else:
        sub.status = MonthlyLeaveReportSubmission.SubmissionStatus.GENERATED
        sub.generated_at = now_ts

    if docx_bytes and filename:
        sub.report_filename = filename
        sub.report_file.save(filename, ContentFile(docx_bytes), save=False)

    sub.save()
    return sub


# ---------------------------------------------------------------------------
# CSV & Excel Export Helpers
# ---------------------------------------------------------------------------

def _safe_csv_cell(value) -> str:
    text = '' if value is None else str(value)
    if text and text[0] in ('=', '+', '-', '@'):
        return "'" + text
    return text


def export_leave_report_response(report_data: dict, *, report_title: str, filename_stem: str, export_format: str) -> HttpResponse:
    """
    Exports a generated Monthly or Three-Month leave report as CSV (UTF-8 BOM)
    or Microsoft Excel-compatible XML Spreadsheet (.xls) without duplicate counting.
    """
    summary = report_data['summary']
    rows: list[EnrichedLeaveRecord] = report_data['records']
    period_start: date = report_data['period_start']
    period_end: date = report_data['period_end']
    fmt = (export_format or 'csv').strip().lower()

    headers = [
        'Application ID',
        'Student Name',
        'Roll Number',
        'Department',
        'Year / Batch',
        'Section',
        'Leave Type',
        'Start Date',
        'End Date',
        'Total Leave Days',
        'Approved Days in Period',
        'Submitted Date',
        'Application Status',
        'Final Decision Date',
        'Decision Authority',
        'Reason',
    ]

    data_rows = []
    for row in rows:
        app = row.application
        st = row.student
        approved_in_period = row.days_in_period_display if app.status == LeaveApplication.Status.APPROVED else '0'
        decision_dt_str = (
            timezone.localtime(row.final_decision_date).strftime('%d-%b-%Y %I:%M %p')
            if row.final_decision_date else '-'
        )
        submitted_str = (
            timezone.localtime(app.created_at).strftime('%d-%b-%Y %I:%M %p')
            if app.created_at else '-'
        )
        data_rows.append([
            f'#{app.id}',
            st.user.get_full_name() or st.user.username,
            st.roll_number,
            st.department.code if st.department else '-',
            f'{st.academic_year} ({st.batch})'.strip(),
            st.section,
            app.get_leave_type_display(),
            app.from_date.strftime('%Y-%m-%d'),
            app.to_date.strftime('%Y-%m-%d'),
            row.total_days_display,
            approved_in_period,
            submitted_str,
            app.get_status_display(),
            decision_dt_str,
            row.decision_authority,
            app.reason,
        ])

    if fmt in ('excel', 'xls', 'xlsx'):
        return _build_excel_xml_response(
            report_title=report_title,
            filename=f'{filename_stem}.xls',
            period_start=period_start,
            period_end=period_end,
            summary=summary,
            headers=headers,
            data_rows=data_rows,
        )

    buf = io.StringIO()
    buf.write('\ufeff')
    writer = csv.writer(buf)
    writer.writerow([report_title, f'{period_start.strftime("%d %b %Y")} to {period_end.strftime("%d %b %Y")}'])
    writer.writerow([
        f"Submitted Total: {summary['submitted_total']}",
        f"Approved: {summary['submitted_approved']}",
        f"Rejected: {summary['submitted_rejected']}",
        f"Pending: {summary['submitted_pending']}",
        f"Approved Days (Submitted Apps): {summary['submitted_approved_days_display']}",
        f"Approved Days (Within Period): {summary['leave_days_in_period_display']}",
    ])
    writer.writerow([])
    writer.writerow(headers)
    for dr in data_rows:
        writer.writerow([_safe_csv_cell(col) for col in dr])

    response = HttpResponse(buf.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename_stem}.csv"'
    return response


def _xml_row(cells: list, style_id: str = '') -> str:
    style_attr = f' ss:StyleID="{style_id}"' if style_id else ''
    parts = ['<Row>']
    for cell in cells:
        val = '' if cell is None else str(cell)
        parts.append(f'<Cell{style_attr}><Data ss:Type="String">{xml_escape(val)}</Data></Cell>')
    parts.append('</Row>')
    return ''.join(parts)


def _build_excel_xml_response(
    *,
    report_title: str,
    filename: str,
    period_start: date,
    period_end: date,
    summary: dict,
    headers: list[str],
    data_rows: list[list],
) -> HttpResponse:
    summary_rows = [
        _xml_row([report_title, f'{period_start.strftime("%d %b %Y")} - {period_end.strftime("%d %b %Y")}'], 'Title'),
        _xml_row(['Metric', 'Value'], 'Header'),
        _xml_row(['Total Applications Submitted in Period', summary['submitted_total']]),
        _xml_row(['Approved Applications', summary['submitted_approved']]),
        _xml_row(['Rejected Applications', summary['submitted_rejected']]),
        _xml_row(['Pending Applications', summary['submitted_pending']]),
        _xml_row(['Approved Leave Days (Submitted Apps)', summary['submitted_approved_days_display']]),
        _xml_row(['Approved Leave Days (Falling Within Period)', summary['leave_days_in_period_display']]),
        _xml_row(['Rejected at Mentor Stage', summary['rejected_by_stage']['MENTOR']]),
        _xml_row(['Rejected at Class Teacher Stage', summary['rejected_by_stage']['CLASS_TEACHER']]),
        _xml_row(['Rejected at HOD Stage', summary['rejected_by_stage']['HOD']]),
    ]

    breakdown_rows = [
        _xml_row(['Month', 'Submitted', 'Approved', 'Rejected', 'Pending', 'Approved Days (Submitted)', 'Approved Days (In Month)'], 'Header')
    ]
    for m in summary['monthly_breakdown']:
        breakdown_rows.append(
            _xml_row([
                m['label'],
                m['total'],
                m['approved'],
                m['rejected'],
                m['pending'],
                m['approved_days_submitted_display'],
                m['approved_days_in_month_display'],
            ])
        )

    detail_rows = [_xml_row(headers, 'Header')] + [_xml_row(r) for r in data_rows]

    xml_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<?mso-application progid="Excel.Sheet"?>\n'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"\n'
        ' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">\n'
        ' <Styles>\n'
        '  <Style ss:ID="Title"><Font ss:Bold="1" ss:Size="12"/></Style>\n'
        '  <Style ss:ID="Header"><Font ss:Bold="1" ss:Color="#FFFFFF"/><Interior ss:Color="#0F2B4C" ss:Pattern="Solid"/></Style>\n'
        ' </Styles>\n'
        f' <Worksheet ss:Name="Summary"><Table>{"".join(summary_rows)}</Table></Worksheet>\n'
        f' <Worksheet ss:Name="Monthly Breakdown"><Table>{"".join(breakdown_rows)}</Table></Worksheet>\n'
        f' <Worksheet ss:Name="Leave Applications"><Table>{"".join(detail_rows)}</Table></Worksheet>\n'
        '</Workbook>'
    )
    response = HttpResponse(xml_doc, content_type='application/vnd.ms-excel; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
