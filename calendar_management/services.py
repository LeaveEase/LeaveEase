"""
calendar_management/services.py
===============================
Shared ASM Institution Academic Calendar & Leave Date Window service.

Rules:
- Every normal date is automatically a TEACHING DAY by default.
- Only HOD-declared HOLIDAY records (`is_holiday=True`, `day_type='HOLIDAY'`,
  or `event_type='HOLIDAY'`) override a date to HOLIDAY.
- Reuses existing `calendar_management_academiccalendar` table without duplicating
  tables or removing historical records.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Optional

from django.db.models import Q
from django.utils import timezone

from calendar_management.models import AcademicCalendar


MONTH_CHOICES = [(m, calendar.month_name[m]) for m in range(1, 13)]


def get_allowed_leave_date_bounds(today: Optional[date] = None) -> tuple[date, date]:
    """
    Returns dynamic inclusive (min_date, max_date) allowed for student leave applications:
    - min_date: today's date
    - max_date: last calendar day of the next calendar month
    Handles December -> January rollover and leap-year February automatically.
    """
    ref = today or timezone.localdate()
    next_month = 1 if ref.month == 12 else ref.month + 1
    next_year = ref.year + 1 if ref.month == 12 else ref.year
    last_day = calendar.monthrange(next_year, next_month)[1]
    return ref, date(next_year, next_month, last_day)


def parse_calendar_month_year(raw_month, raw_year, *, default_date: Optional[date] = None) -> tuple[int, int]:
    """Safely parses month (1-12) and year (2000-2100) query params with localdate fallback."""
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


def get_user_department(user):
    """Safely resolves department from StaffProfile or StudentProfile without raising RelatedObjectDoesNotExist."""
    if not user or not getattr(user, 'pk', None):
        return None
    if hasattr(user, 'staff_profile'):
        try:
            sp = user.staff_profile
            if sp and sp.department_id:
                return sp.department
        except Exception:
            pass
    if hasattr(user, 'student_profile'):
        try:
            stp = user.student_profile
            if stp and stp.department_id:
                return stp.department
        except Exception:
            pass
    return None


def get_holidays_queryset(department=None):
    """
    Returns official HOLIDAY records from AcademicCalendar, scoped to College-Wide
    plus the specified department when provided.
    """
    qs = AcademicCalendar.objects.filter(
        Q(is_holiday=True)
        | Q(day_type=AcademicCalendar.DayType.HOLIDAY)
        | Q(event_type=AcademicCalendar.DayType.HOLIDAY)
    ).select_related('department', 'maintained_by')

    if department is not None:
        qs = qs.filter(Q(department=department) | Q(department__isnull=True))
    return qs.order_by('calendar_date', 'start_date', 'id')


def _holiday_covers_bounds(entry: AcademicCalendar) -> tuple[Optional[date], Optional[date]]:
    start_d = entry.start_date or entry.calendar_date
    end_d = entry.end_date or entry.calendar_date or start_d
    if start_d and end_d and end_d < start_d:
        end_d = start_d
    return start_d, end_d


def get_holiday_display_name(entry: AcademicCalendar) -> str:
    return (entry.holiday_info or entry.title or 'Official Holiday').strip()


def _holidays_for_window(start_d: date, end_d: date, *, department=None) -> list[AcademicCalendar]:
    """Fetches official holiday records overlapping [start_d, end_d] in a single query."""
    qs = get_holidays_queryset(department=department).filter(
        Q(calendar_date__range=(start_d, end_d))
        | Q(start_date__lte=end_d, end_date__gte=start_d)
        | Q(start_date__range=(start_d, end_d), end_date__isnull=True)
    )
    return list(qs.distinct())


def build_month_calendar_grid(year: int, month: int, *, department=None, today: Optional[date] = None) -> dict:
    """
    Builds a Monday-to-Sunday monthly calendar structure for ASM Institution.
    Every date defaults to TEACHING DAY unless an official HOD Holiday exists.
    """
    today = today or timezone.localdate()
    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    raw_weeks = cal.monthdatescalendar(year, month)

    grid_start = raw_weeks[0][0]
    grid_end = raw_weeks[-1][-1]
    first_of_month = date(year, month, 1)
    last_of_month = date(year, month, calendar.monthrange(year, month)[1])

    holiday_records = _holidays_for_window(grid_start, grid_end, department=department)

    holidays_by_date: dict[date, list[dict]] = {}
    for entry in holiday_records:
        h_start, h_end = _holiday_covers_bounds(entry)
        if not h_start:
            continue
        cur = max(h_start, grid_start)
        stop = min(h_end or h_start, grid_end)
        h_name = get_holiday_display_name(entry)
        scope_label = entry.department.code if entry.department else 'College-Wide'
        while cur <= stop:
            holidays_by_date.setdefault(cur, []).append({
                'id': entry.pk,
                'name': h_name,
                'description': entry.description,
                'scope_label': scope_label,
                'department_id': entry.department_id,
            })
            cur += timedelta(days=1)

    weeks = []
    teaching_days_in_month = 0
    holiday_days_in_month = 0

    for week_dates in raw_weeks:
        row = []
        for d in week_dates:
            in_month = (d.month == month and d.year == year)
            day_holidays = holidays_by_date.get(d, [])
            is_holiday = bool(day_holidays)
            is_teaching = not is_holiday
            if in_month:
                if is_holiday:
                    holiday_days_in_month += 1
                else:
                    teaching_days_in_month += 1
            row.append({
                'date': d,
                'date_iso': d.isoformat(),
                'date_display': d.strftime('%d-%m-%Y'),
                'day_num': d.day,
                'in_month': in_month,
                'is_today': d == today,
                'is_holiday': is_holiday,
                'is_teaching_day': is_teaching,
                'status_label': 'HOLIDAY' if is_holiday else 'TEACHING DAY',
                'holidays': day_holidays,
            })
        weeks.append(row)

    prev_month = 12 if month == 1 else month - 1
    prev_year = year - 1 if month == 1 else year
    next_month = 1 if month == 12 else month + 1
    next_year = year + 1 if month == 12 else year

    return {
        'year': year,
        'month': month,
        'month_name': first_of_month.strftime('%B'),
        'month_year_label': first_of_month.strftime('%B %Y'),
        'first_of_month': first_of_month,
        'last_of_month': last_of_month,
        'today': today,
        'prev_year': prev_year,
        'prev_month': prev_month,
        'prev_label': date(prev_year, prev_month, 1).strftime('%b %Y'),
        'next_year': next_year,
        'next_month': next_month,
        'next_label': date(next_year, next_month, 1).strftime('%b %Y'),
        'weekday_headers': ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'],
        'weeks': weeks,
        'teaching_days_count': teaching_days_in_month,
        'holidays_count': holiday_days_in_month,
    }


def inspect_date_range_calendar(from_date: date, to_date: date, *, department=None) -> dict:
    """
    Inspects every date in [from_date, to_date] against official ASM Academic Calendar
    holidays so leave forms and reviews clearly distinguish Teaching Days vs Holidays.
    """
    if not from_date or not to_date or to_date < from_date:
        return {
            'days': [],
            'total_calendar_days': 0,
            'teaching_days_count': 0,
            'holiday_days_count': 0,
            'holidays': [],
            'has_holidays': False,
            'all_holidays': False,
        }

    holiday_records = _holidays_for_window(from_date, to_date, department=department)
    holidays_by_date: dict[date, list[dict]] = {}
    for entry in holiday_records:
        h_start, h_end = _holiday_covers_bounds(entry)
        if not h_start:
            continue
        cur = max(h_start, from_date)
        stop = min(h_end or h_start, to_date)
        h_name = get_holiday_display_name(entry)
        scope_label = entry.department.code if entry.department else 'College-Wide'
        while cur <= stop:
            holidays_by_date.setdefault(cur, []).append({
                'name': h_name,
                'description': entry.description,
                'scope_label': scope_label,
            })
            cur += timedelta(days=1)

    days = []
    holidays_summary = []
    teaching_count = 0
    holiday_count = 0

    cur = from_date
    while cur <= to_date:
        day_holidays = holidays_by_date.get(cur, [])
        is_holiday = bool(day_holidays)
        if is_holiday:
            holiday_count += 1
            holidays_summary.append({
                'date_display': cur.strftime('%d-%m-%Y'),
                'weekday': cur.strftime('%A'),
                'names': [h['name'] for h in day_holidays],
                'names_joined': ', '.join(h['name'] for h in day_holidays),
            })
        else:
            teaching_count += 1
        days.append({
            'date': cur.isoformat(),
            'date_display': cur.strftime('%d-%m-%Y'),
            'weekday': cur.strftime('%A'),
            'is_holiday': is_holiday,
            'is_teaching_day': not is_holiday,
            'status_label': 'HOLIDAY' if is_holiday else 'TEACHING DAY',
            'holiday_names': [h['name'] for h in day_holidays],
        })
        cur += timedelta(days=1)

    total = len(days)
    return {
        'days': days,
        'total_calendar_days': total,
        'teaching_days_count': teaching_count,
        'holiday_days_count': holiday_count,
        'holidays': holidays_summary,
        'has_holidays': holiday_count > 0,
        'all_holidays': total > 0 and holiday_count == total,
    }
