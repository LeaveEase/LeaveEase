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
from django.core.paginator import Paginator
from django.db.models import Q
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.http import HttpResponse
from django.utils import timezone

from accounts.models import Department, User
from leave_management.models import Approval, LeaveApplication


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


def get_year_choices(base_qs=None) -> list[int]:
    """Builds a sorted list of selectable years covering existing records and current/next year."""
    current_year = timezone.localdate().year
    years = {current_year - 1, current_year, current_year + 1}
    if base_qs is not None:
        for dt in base_qs.dates('created_at', 'year'):
            years.add(dt.year)
        for dt in base_qs.dates('from_date', 'year'):
            years.add(dt.year)
    return sorted(years, reverse=True)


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
    """Returns the Department attached to an HOD user's StaffProfile, if any."""
    from staff.models import StaffProfile
    profile = StaffProfile.objects.select_related('department').filter(user=user).first()
    return profile.department if profile and profile.department else None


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

def _compute_period_summary(
    *,
    scoped_base,
    period_start: date,
    period_end: date,
    months_meta: list[dict],
    student_query: str = '',
) -> dict:
    """
    Computes accurate, duplicate-free summary metrics from actual database rows.
    Counts each LeaveApplication strictly once.
    """
    dt_start, dt_end = _aware_datetime_range(period_start, period_end)

    # Apply student/department filter without status filter so period totals stay complete
    filtered_base = apply_common_filters(scoped_base, student_query=student_query)

    submitted_rows = list(
        filtered_base.filter(created_at__gte=dt_start, created_at__lte=dt_end).values_list(
            'id', 'status', 'rejection_stage', 'leave_type', 'from_date', 'to_date', 'created_at'
        )
    )

    submitted_total = len(submitted_rows)
    submitted_approved = 0
    submitted_rejected = 0
    submitted_pending = 0
    submitted_pending_mentor = 0
    submitted_pending_teacher = 0
    submitted_pending_hod = 0
    submitted_approved_days = Decimal('0')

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
            'approved_days_submitted': Decimal('0'),
            'approved_days_in_month': Decimal('0'),
        }
        for m in months_meta
    }

    for app_id, st, rej_stage, l_type, f_date, t_date, created_at in submitted_rows:
        c_date = _local_date(created_at)
        bucket = month_buckets.get((c_date.year, c_date.month)) if c_date else None
        if bucket is not None:
            bucket['total'] += 1

        if st == LeaveApplication.Status.APPROVED:
            submitted_approved += 1
            dur = calculate_leave_total_days(l_type, f_date, t_date)
            submitted_approved_days += dur
            if bucket is not None:
                bucket['approved'] += 1
                bucket['approved_days_submitted'] += dur
        elif st == LeaveApplication.Status.REJECTED:
            submitted_rejected += 1
            if bucket is not None:
                bucket['rejected'] += 1
            if rej_stage in rejected_by_stage:
                rejected_by_stage[rej_stage] += 1
            else:
                missing_stage_rejected_ids.append(app_id)
        else:
            submitted_pending += 1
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

    return {
        'submitted_total': submitted_total,
        'submitted_approved': submitted_approved,
        'submitted_rejected': submitted_rejected,
        'submitted_pending': submitted_pending,
        'submitted_pending_mentor': submitted_pending_mentor,
        'submitted_pending_teacher': submitted_pending_teacher,
        'submitted_pending_hod': submitted_pending_hod,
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
    }


def build_period_leave_report(
    user: User,
    scope: str,
    *,
    months_meta: list[dict],
    student_query: str = '',
    status_filter: str = '',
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

    cache_ver = get_report_cache_version()
    cache_key = (
        f"leave_rpt:{cache_ver}:{scope}:{user.pk}:{department_id or 'all'}:"
        f"{period_start.isoformat()}:{period_end.isoformat()}:{(student_query or '').strip().lower()}"
    )
    summary = cache.get(cache_key)
    if summary is None:
        summary = _compute_period_summary(
            scoped_base=scoped_base,
            period_start=period_start,
            period_end=period_end,
            months_meta=months_meta,
            student_query=student_query,
        )
        cache.set(cache_key, summary, timeout=60)

    table_qs = (
        apply_common_filters(
            scoped_base.filter(created_at__gte=dt_start, created_at__lte=dt_end),
            student_query=student_query,
            status_filter=status_filter,
        )
        .select_related(
            'student__user',
            'student__department',
            'student__mentor',
            'student__class_teacher',
        )
        .prefetch_related('documents', 'approvals__authority')
        .order_by('-created_at', '-id')
    )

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

    hod_dept = resolve_hod_department(user) if scope == 'HOD' else None
    departments = (
        Department.objects.all().order_by('name')
        if scope == 'HOD' and (user.is_superuser or hod_dept is None)
        else ([hod_dept] if hod_dept else [])
    )

    return {
        'period_start': period_start,
        'period_end': period_end,
        'months_meta': months_meta,
        'summary': summary,
        'records': rows,
        'page_obj': page_obj,
        'filtered_count': filtered_count,
        'year_choices': get_year_choices(scoped_base),
        'month_choices': MONTH_CHOICES,
        'departments': departments,
        'can_filter_department': scope == 'HOD' and (user.is_superuser or hod_dept is None),
    }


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
