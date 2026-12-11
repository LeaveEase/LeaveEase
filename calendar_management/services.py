"""
calendar_management/services.py
===============================
Shared ASM Institution Academic Calendar & Leave Date Window service.

Core Rules:
- Every Sunday is dynamically treated as an OFFICIAL WEEKLY HOLIDAY
  (`Sunday – Weekly Holiday`), without storing 52 Sunday rows per year.
- Only the HOD can authorize an exceptional Sunday Working Day with a reason
  and full audit log.
- Fixed National Holidays (26 Jan, 15 Aug, 2 Oct) appear with exact dates
  across every year unless overridden/edited by the HOD.
- Only HOD-approved records (`approval_status='APPROVED'`) become official
  holidays; `PROPOSED` / `REJECTED` festival entries stay hidden from the
  official calendar and Leave warnings until approved by the HOD.
- Overlapping holidays (e.g. a festival falling on Sunday) are merged per date
  for summary/Upcoming Holidays counting so dates are never double-counted.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Optional

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from calendar_management.indian_holidays import (
    VERIFIED_FESTIVAL_YEARS,
    get_national_holidays_for_year,
    get_verified_indian_festivals_for_year,
)
from calendar_management.models import (
    AcademicCalendar,
    AcademicCalendarAuditLog,
    get_calendar_cache_version,
    invalidate_calendar_cache,
)


MONTH_CHOICES = [(m, calendar.month_name[m]) for m in range(1, 13)]

HOLIDAY_CATEGORY_FILTERS = [
    ('ALL', 'All Holidays'),
    ('WEEKLY', 'Weekly Holidays (Sundays)'),
    ('NATIONAL', 'National Holidays'),
    ('FESTIVAL', 'Festival Holidays'),
    ('INSTITUTIONAL', 'Institutional Holidays'),
    ('DEPARTMENT', 'Department Holidays'),
]

CATEGORY_LABELS = {
    'WEEKLY': 'Weekly Holiday',
    'NATIONAL': 'National Holiday',
    'FESTIVAL': 'Festival Holiday',
    'INSTITUTIONAL': 'Institutional Holiday',
    'DEPARTMENT': 'Department Holiday',
    'SUNDAY_OVERRIDE': 'Authorized Sunday Working Day',
}


def get_current_academic_year_label(ref_date: Optional[date] = None) -> str:
    """Computes ASM academic year label using June-May institutional cycle (e.g. 2026-2027)."""
    d = ref_date or timezone.localdate()
    start_year = d.year if d.month >= 6 else d.year - 1
    return f'{start_year}-{start_year + 1}'


def get_allowed_leave_date_bounds(today: Optional[date] = None) -> tuple[date, date]:
    """
    Returns dynamic inclusive (min_date, max_date) allowed for student leave applications:
    - min_date: today's date
    - max_date: last calendar day of the next calendar month
    """
    ref = today or timezone.localdate()
    next_month = 1 if ref.month == 12 else ref.month + 1
    next_year = ref.year + 1 if ref.month == 12 else ref.year
    last_day = calendar.monthrange(next_year, next_month)[1]
    return ref, date(next_year, next_month, last_day)


def get_student_allowed_months(today: Optional[date] = None) -> tuple[tuple[int, int], tuple[int, int]]:
    """
    Returns ((cur_year, cur_month), (next_year, next_month)) dynamically in Asia/Kolkata localdate.
    Students are permitted to inspect only these two calendar months.
    """
    ref = today or timezone.localdate()
    current_ym = (ref.year, ref.month)
    next_ym = (ref.year + 1, 1) if ref.month == 12 else (ref.year, ref.month + 1)
    return current_ym, next_ym


def get_student_allowed_date_range(today: Optional[date] = None) -> tuple[date, date]:
    """Returns inclusive (first_day_of_current_month, last_day_of_next_month)."""
    cur_ym, next_ym = get_student_allowed_months(today=today)
    start_d = date(cur_ym[0], cur_ym[1], 1)
    end_d = date(next_ym[0], next_ym[1], calendar.monthrange(next_ym[0], next_ym[1])[1])
    return start_d, end_d


def is_month_allowed_for_student(year: int, month: int, *, today: Optional[date] = None) -> bool:
    """Checks whether (year, month) falls strictly within current month or next month."""
    cur_ym, next_ym = get_student_allowed_months(today=today)
    return (year, month) in (cur_ym, next_ym)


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
    """Safely resolves department from StaffProfile or StudentProfile in at most 1 query."""
    if not user or not getattr(user, 'pk', None):
        return None
    if hasattr(user, '_cached_user_dept'):
        return user._cached_user_dept

    dept = None
    role = getattr(user, 'role', '')
    if role == 'STUDENT':
        from students.models import StudentProfile
        stp = (
            StudentProfile.objects
            .select_related('department')
            .only('id', 'department_id', 'department__id', 'department__name', 'department__code')
            .filter(user_id=user.pk)
            .first()
        )
        dept = stp.department if stp and stp.department_id else None
    else:
        from staff.models import StaffProfile
        sp = (
            StaffProfile.objects
            .select_related('department')
            .only('id', 'department_id', 'department__id', 'department__name', 'department__code')
            .filter(user_id=user.pk)
            .first()
        )
        if sp and sp.department_id:
            dept = sp.department
        elif getattr(user, 'is_superuser', False) or not role:
            from students.models import StudentProfile
            stp = (
                StudentProfile.objects
                .select_related('department')
                .only('id', 'department_id', 'department__id', 'department__name', 'department__code')
                .filter(user_id=user.pk)
                .first()
            )
            dept = stp.department if stp and stp.department_id else None

    user._cached_user_dept = dept
    return dept


def get_holiday_display_name(entry: AcademicCalendar) -> str:
    return (entry.holiday_info or entry.title or 'Official Holiday').strip()


def _holiday_covers_bounds(entry: AcademicCalendar) -> tuple[Optional[date], Optional[date]]:
    start_d = entry.start_date or entry.calendar_date
    end_d = entry.end_date or entry.calendar_date or start_d
    if start_d and end_d and end_d < start_d:
        end_d = start_d
    return start_d, end_d


def get_holidays_queryset(department=None, *, include_unapproved: bool = False):
    """
    Returns AcademicCalendar holiday entries scoped to College-Wide + `department`.
    By default returns ONLY HOD-approved official holidays (`approval_status='APPROVED'`).
    """
    qs = AcademicCalendar.objects.filter(
        Q(is_holiday=True)
        | Q(day_type=AcademicCalendar.DayType.HOLIDAY)
        | Q(event_type=AcademicCalendar.DayType.HOLIDAY)
    ).select_related('department', 'maintained_by')

    if not include_unapproved:
        qs = qs.filter(approval_status=AcademicCalendar.ApprovalStatus.APPROVED)

    if department is not None:
        qs = qs.filter(Q(department=department) | Q(department__isnull=True))
    return qs.order_by('calendar_date', 'start_date', 'id')


def get_sunday_overrides_queryset(department=None):
    """Returns HOD-approved Sunday working day exceptions."""
    qs = AcademicCalendar.objects.filter(
        holiday_category=AcademicCalendar.HolidayCategory.SUNDAY_OVERRIDE,
        approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
        is_teaching_day=True,
    ).select_related('department', 'maintained_by')
    if department is not None:
        qs = qs.filter(Q(department=department) | Q(department__isnull=True))
    return qs.order_by('calendar_date', 'start_date', 'id')


def _serialize_entry_for_audit(entry: AcademicCalendar | None) -> dict:
    if not entry:
        return {}
    cal_d = entry.calendar_date or entry.start_date
    return {
        'date': cal_d.isoformat() if cal_d else None,
        'name': get_holiday_display_name(entry),
        'category': entry.holiday_category,
        'approval_status': entry.approval_status,
        'department': entry.department.code if entry.department else 'College-Wide',
        'description': entry.description or '',
    }


def record_calendar_audit(
    *,
    entry: AcademicCalendar | None,
    actor,
    action: str,
    previous_value: Optional[dict] = None,
    new_value: Optional[dict] = None,
    reason: str = '',
    title_snapshot: str = '',
    date_snapshot: Optional[date] = None,
) -> AcademicCalendarAuditLog:
    """Writes an immutable HOD modification record into AcademicCalendarAuditLog."""
    snap_title = title_snapshot or (get_holiday_display_name(entry) if entry else 'Calendar Action')
    snap_date = date_snapshot or ((entry.calendar_date or entry.start_date) if entry else None)
    return AcademicCalendarAuditLog.objects.create(
        calendar_entry=entry if (entry and entry.pk) else None,
        entry_title_snapshot=snap_title[:200],
        entry_date_snapshot=snap_date,
        actor=actor,
        action=action,
        previous_value=previous_value or {},
        new_value=new_value or {},
        reason=(reason or '').strip(),
    )


def load_indian_festival_proposals(year: int, actor, *, department=None) -> dict:
    """
    Loads verified regional Indian festival dates for `year` as `PROPOSED`
    entries awaiting HOD review. Never auto-publishes unverified or unapproved dates.
    """
    festivals = get_verified_indian_festivals_for_year(year)
    if not festivals:
        return {
            'verified_year': False,
            'created_count': 0,
            'skipped_count': 0,
            'supported_years': VERIFIED_FESTIVAL_YEARS,
        }

    existing_dates = set(
        AcademicCalendar.objects.filter(
            Q(calendar_date__year=year) | Q(start_date__year=year)
        ).filter(
            Q(is_holiday=True)
            | Q(day_type=AcademicCalendar.DayType.HOLIDAY)
            | Q(event_type=AcademicCalendar.DayType.HOLIDAY)
        ).filter(
            Q(department=department) | Q(department__isnull=True)
        ).values_list('calendar_date', 'holiday_info')
    )
    existing_date_only = {d for d, _ in existing_dates if d}

    created_count = 0
    skipped_count = 0
    with transaction.atomic():
        for spec in festivals:
            d = spec['date']
            if d in existing_date_only:
                skipped_count += 1
                continue
            entry = AcademicCalendar.objects.create(
                calendar_date=d,
                start_date=d,
                end_date=d,
                day_type=AcademicCalendar.DayType.HOLIDAY,
                event_type=AcademicCalendar.DayType.HOLIDAY,
                holiday_category=AcademicCalendar.HolidayCategory.FESTIVAL,
                approval_status=AcademicCalendar.ApprovalStatus.PROPOSED,
                applicable_year=year,
                verification_source=spec['verification_source'],
                is_verified=True,
                title=spec['name'],
                holiday_info=spec['name'],
                description=spec['description'],
                department=department,
                maintained_by=actor,
            )
            existing_date_only.add(d)
            created_count += 1

        if created_count > 0:
            record_calendar_audit(
                entry=None,
                actor=actor,
                action=AcademicCalendarAuditLog.Action.IMPORT_PROPOSALS,
                new_value={'year': year, 'created_proposals': created_count},
                reason=f'Loaded {created_count} verified Indian festival proposal(s) for {year}.',
                title_snapshot=f'Indian Festival Proposals ({year})',
                date_snapshot=date(year, 1, 1),
            )

    return {
        'verified_year': True,
        'created_count': created_count,
        'skipped_count': skipped_count,
        'supported_years': VERIFIED_FESTIVAL_YEARS,
    }


def _resolve_date_entries_for_window(
    start_d: date,
    end_d: date,
    *,
    department=None,
    category_filter: str = 'ALL',
) -> dict[date, dict]:
    """
    Computes exact calendar metadata for every date in [start_d, end_d] in at most
    2 tiny SQL queries (approved holidays + Sunday working-day overrides).
    """
    cat_filter = (category_filter or 'ALL').strip().upper()

    approved_holidays = list(
        get_holidays_queryset(department=department, include_unapproved=False).filter(
            Q(calendar_date__range=(start_d, end_d))
            | Q(start_date__lte=end_d, end_date__gte=start_d)
            | Q(start_date__range=(start_d, end_d), end_date__isnull=True)
        ).distinct()
    )
    sunday_overrides = {
        (e.calendar_date or e.start_date): e
        for e in get_sunday_overrides_queryset(department=department).filter(
            Q(calendar_date__range=(start_d, end_d)) | Q(start_date__range=(start_d, end_d))
        )
        if (e.calendar_date or e.start_date) is not None
    }

    db_holidays_by_date: dict[date, list[AcademicCalendar]] = {}
    for entry in approved_holidays:
        h_start, h_end = _holiday_covers_bounds(entry)
        if not h_start:
            continue
        cur = max(h_start, start_d)
        stop = min(h_end or h_start, end_d)
        while cur <= stop:
            db_holidays_by_date.setdefault(cur, []).append(entry)
            cur += timedelta(days=1)

    national_by_date: dict[date, dict] = {}
    for yr in range(start_d.year, end_d.year + 1):
        for nat in get_national_holidays_for_year(yr):
            if start_d <= nat['date'] <= end_d:
                national_by_date[nat['date']] = nat

    resolved: dict[date, dict] = {}
    cur = start_d
    while cur <= end_d:
        all_items: list[dict] = []
        override_entry = sunday_overrides.get(cur) if cur.weekday() == 6 else None

        # 1. Dynamic Sunday Weekly Holiday (unless HOD declared authorized Sunday working day)
        if cur.weekday() == 6 and override_entry is None:
            all_items.append({
                'id': None,
                'name': 'Sunday – Weekly Holiday',
                'short_name': 'Sunday – Weekly Holiday',
                'category': 'WEEKLY',
                'category_label': CATEGORY_LABELS['WEEKLY'],
                'description': 'Regular weekly non-teaching day as per the ASM Institution academic calendar.',
                'scope_label': 'College-Wide',
                'department_id': None,
                'approval_status_label': 'Official Weekly Holiday',
                'published_by': 'ASM Academic Calendar System',
                'verification_source': 'Recurring Weekly Schedule (Sunday)',
                'is_sunday_weekly': True,
            })

        # 2. Statutory Fixed National Holidays (auto-recognized; avoid duplicate if HOD saved same date as NATIONAL)
        db_entries = db_holidays_by_date.get(cur, [])
        db_national_names = {
            get_holiday_display_name(e).lower()
            for e in db_entries
            if e.holiday_category == AcademicCalendar.HolidayCategory.NATIONAL
        }
        nat_spec = national_by_date.get(cur)
        if nat_spec and nat_spec['name'].lower() not in db_national_names:
            all_items.append({
                'id': None,
                'name': nat_spec['name'],
                'short_name': nat_spec['name'],
                'category': 'NATIONAL',
                'category_label': CATEGORY_LABELS['NATIONAL'],
                'description': nat_spec['description'],
                'scope_label': 'College-Wide',
                'department_id': None,
                'approval_status_label': 'Official National Holiday',
                'published_by': 'Statutory National Holiday (Govt. of India)',
                'verification_source': nat_spec['verification_source'],
                'is_sunday_weekly': False,
            })

        # 3. HOD-Approved Institutional / Festival / Department / National DB Holidays
        for entry in db_entries:
            h_name = get_holiday_display_name(entry)
            cat_code = entry.holiday_category or ('DEPARTMENT' if entry.department_id else 'INSTITUTIONAL')
            if entry.department_id and cat_code == 'INSTITUTIONAL':
                cat_code = 'DEPARTMENT'
            all_items.append({
                'id': entry.pk,
                'name': h_name,
                'short_name': h_name,
                'category': cat_code,
                'category_label': CATEGORY_LABELS.get(cat_code, 'Institutional Holiday'),
                'description': (entry.description or '').strip() or f'{h_name} – Official holiday declared by HOD.',
                'scope_label': f'Department: {entry.department.code}' if entry.department else 'College-Wide',
                'department_id': entry.department_id,
                'approval_status_label': 'HOD Approved (Official)',
                'published_by': (
                    entry.maintained_by.get_full_name() or entry.maintained_by.username
                    if entry.maintained_by else 'Head of Department (HOD)'
                ),
                'verification_source': entry.verification_source or 'HOD Approved Institutional Entry',
                'is_sunday_weekly': False,
            })

        if cat_filter and cat_filter != 'ALL':
            visible_items = [item for item in all_items if item['category'] == cat_filter]
        else:
            visible_items = all_items

        is_holiday_official = bool(all_items)
        is_sunday_working = override_entry is not None
        has_dept_holiday = any(item['category'] == 'DEPARTMENT' for item in visible_items)
        has_sunday = any(item['category'] == 'WEEKLY' for item in visible_items)

        # Deduplicated human summary when Sunday overlaps another holiday
        non_weekly = [i for i in visible_items if not i['is_sunday_weekly']]
        if is_sunday_working:
            primary_name = get_holiday_display_name(override_entry)
            status_label = 'SUNDAY WORKING DAY'
            primary_category = 'SUNDAY_OVERRIDE'
            primary_category_label = CATEGORY_LABELS['SUNDAY_OVERRIDE']
            combined_description = override_entry.description or 'Authorized Sunday Working Day declared by HOD.'
            scope_label = f'Department: {override_entry.department.code}' if override_entry.department else 'College-Wide'
            approval_label = 'HOD Authorized Working Day'
            published_by = override_entry.maintained_by.get_full_name() or override_entry.maintained_by.username
        elif visible_items:
            if len(visible_items) > 1 and has_sunday and non_weekly:
                primary_name = f"Sunday & {', '.join(i['name'] for i in non_weekly)}"
            else:
                primary_name = ', '.join(i['name'] for i in visible_items)
            first_item = non_weekly[0] if non_weekly else visible_items[0]
            status_label = 'HOLIDAY'
            primary_category = first_item['category']
            primary_category_label = first_item['category_label']
            combined_description = ' | '.join(i['description'] for i in visible_items)
            scope_label = first_item['scope_label']
            approval_label = first_item['approval_status_label']
            published_by = first_item['published_by']
        else:
            primary_name = 'Teaching Day'
            status_label = 'TEACHING DAY'
            primary_category = 'TEACHING'
            primary_category_label = 'Teaching Day'
            combined_description = 'Regular academic instruction and teaching day as per the ASM Institution schedule.'
            scope_label = 'College-Wide'
            approval_label = 'Default Working Day'
            published_by = 'ASM Academic Calendar System'

        if has_dept_holiday:
            css_variant = 'department'
        elif visible_items and has_sunday:
            css_variant = 'sunday'
        elif visible_items:
            css_variant = 'holiday'
        elif is_sunday_working:
            css_variant = 'sunday-working'
        else:
            css_variant = 'teaching'

        resolved[cur] = {
            'date': cur,
            'date_iso': cur.isoformat(),
            'date_display': cur.strftime('%d-%m-%Y'),
            'long_date_display': cur.strftime('%d %B %Y'),
            'weekday': cur.strftime('%A'),
            'day_num': cur.day,
            'is_sunday': cur.weekday() == 6,
            'is_sunday_working': is_sunday_working,
            'is_holiday': is_holiday_official,
            'is_visible_holiday': bool(visible_items),
            'is_teaching_day': not is_holiday_official,
            'has_department_holiday': has_dept_holiday,
            'status_label': status_label,
            'css_variant': css_variant,
            'holidays': visible_items,
            'all_official_holidays': all_items,
            'primary_name': primary_name,
            'primary_category': primary_category,
            'primary_category_label': primary_category_label,
            'description': combined_description,
            'scope_label': scope_label,
            'approval_status_label': approval_label,
            'published_by': published_by,
        }
        cur += timedelta(days=1)

    return resolved


def build_month_calendar_grid(
    year: int,
    month: int,
    *,
    department=None,
    today: Optional[date] = None,
    selected_date: Optional[date] = None,
    category_filter: str = 'ALL',
    pre_resolved_map: Optional[dict[date, dict]] = None,
) -> dict:
    """
    Builds a Monday-to-Sunday monthly calendar structure for ASM Institution
    with automatic Sunday holidays, national/institutional/department holidays,
    Today highlighting, and click-to-inspect detail payloads.
    """
    today = today or timezone.localdate()
    dept_key = getattr(department, 'pk', None) or 'all'
    cat_key = (category_filter or 'ALL').strip().upper()
    cache_ver = get_calendar_cache_version()
    cache_key = f'asm_cal_grid:{cache_ver}:{dept_key}:{year}:{month}:{cat_key}:{today.isoformat()}'

    cached_grid = cache.get(cache_key)
    if cached_grid is not None:
        # Clone minimal mutable week flags so `selected_date` highlights accurately without mutating cached copy
        weeks_out = []
        for week in cached_grid['weeks']:
            row = []
            for cell in week:
                c = dict(cell)
                c['is_selected'] = (selected_date is not None and c['date'] == selected_date)
                row.append(c)
            weeks_out.append(row)
        result = dict(cached_grid)
        result['weeks'] = weeks_out
        return result

    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    raw_weeks = cal.monthdatescalendar(year, month)

    grid_start = raw_weeks[0][0]
    grid_end = raw_weeks[-1][-1]
    first_of_month = date(year, month, 1)
    last_of_month = date(year, month, calendar.monthrange(year, month)[1])

    if pre_resolved_map is not None and grid_start in pre_resolved_map and grid_end in pre_resolved_map:
        resolved_map = pre_resolved_map
    else:
        resolved_map = _resolve_date_entries_for_window(
            grid_start, grid_end, department=department, category_filter=cat_key
        )

    weeks = []
    teaching_days_in_month = 0
    holiday_days_in_month = 0
    sunday_holidays_in_month = 0

    for week_dates in raw_weeks:
        row = []
        for d in week_dates:
            meta = dict(resolved_map[d])
            in_month = (d.month == month and d.year == year)
            meta['in_month'] = in_month
            meta['is_today'] = (d == today)
            meta['is_selected'] = (selected_date is not None and d == selected_date)
            if in_month:
                if meta['is_holiday']:
                    holiday_days_in_month += 1
                    if meta['is_sunday'] and not meta['is_sunday_working']:
                        sunday_holidays_in_month += 1
                else:
                    teaching_days_in_month += 1
            row.append(meta)
        weeks.append(row)

    prev_month = 12 if month == 1 else month - 1
    prev_year = year - 1 if month == 1 else year
    next_month = 1 if month == 12 else month + 1
    next_year = year + 1 if month == 12 else year

    payload = {
        'year': year,
        'month': month,
        'month_name': first_of_month.strftime('%B'),
        'month_year_label': first_of_month.strftime('%B %Y'),
        'academic_year_label': get_current_academic_year_label(first_of_month),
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
        'sundays_count': sunday_holidays_in_month,
    }
    cache.set(cache_key, payload, timeout=300)
    return payload


def build_year_calendar_overview(
    year: int,
    *,
    department=None,
    today: Optional[date] = None,
    category_filter: str = 'ALL',
) -> dict:
    """
    Builds a 12-month Year View grid for `year` in ONE resolution pass over Jan 1..Dec 31.
    """
    today = today or timezone.localdate()
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)
    resolved_map = _resolve_date_entries_for_window(
        year_start, year_end, department=department, category_filter=category_filter
    )

    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    months = []
    total_holidays = 0
    total_teaching = 0

    for m in range(1, 13):
        raw_weeks = cal.monthdatescalendar(year, m)
        month_holidays = 0
        month_teaching = 0
        weeks = []
        for week_dates in raw_weeks:
            w_cells = []
            for d in week_dates:
                in_month = (d.month == m and d.year == year)
                if in_month:
                    meta = resolved_map[d]
                    if meta['is_holiday']:
                        month_holidays += 1
                    else:
                        month_teaching += 1
                    w_cells.append({
                        'day_num': d.day,
                        'in_month': True,
                        'is_today': d == today,
                        'is_visible_holiday': meta['is_visible_holiday'],
                        'css_variant': meta['css_variant'],
                        'tooltip': f"{meta['date_display']}: {meta['primary_name']}",
                    })
                else:
                    w_cells.append({'day_num': '', 'in_month': False})
            weeks.append(w_cells)

        total_holidays += month_holidays
        total_teaching += month_teaching
        months.append({
            'year': year,
            'month': m,
            'name': date(year, m, 1).strftime('%B'),
            'short_name': date(year, m, 1).strftime('%b'),
            'weeks': weeks,
            'holidays_count': month_holidays,
            'teaching_days_count': month_teaching,
        })

    return {
        'year': year,
        'prev_year': year - 1,
        'next_year': year + 1,
        'months': months,
        'total_holidays': total_holidays,
        'total_teaching': total_teaching,
        'weekday_short': ['M', 'T', 'W', 'T', 'F', 'S', 'S'],
    }


def get_upcoming_holidays(
    *,
    today: Optional[date] = None,
    department=None,
    limit: int = 5,
    category_filter: str = 'ALL',
    max_date: Optional[date] = None,
    pre_resolved_map: Optional[dict[date, dict]] = None,
) -> list[dict]:
    """
    Returns the next `limit` upcoming official holiday dates starting from `today`,
    optionally bounded by `max_date`, deduplicated per date so overlapping Sunday
    and festival dates count only once.
    """
    ref = today or timezone.localdate()
    horizon_end = max_date if (max_date and max_date >= ref) else (ref + timedelta(days=365))
    dept_key = getattr(department, 'pk', None) or 'all'
    cat_key = (category_filter or 'ALL').strip().upper()
    cache_ver = get_calendar_cache_version()
    cache_key = (
        f'asm_cal_upcoming:{cache_ver}:{dept_key}:{ref.isoformat()}:'
        f'{horizon_end.isoformat()}:{cat_key}:{limit}'
    )
    cached_upcoming = cache.get(cache_key)
    if cached_upcoming is not None:
        return list(cached_upcoming)

    if pre_resolved_map is not None and ref in pre_resolved_map and horizon_end in pre_resolved_map:
        resolved_map = pre_resolved_map
    else:
        resolved_map = _resolve_date_entries_for_window(
            ref,
            horizon_end,
            department=department,
            category_filter=category_filter,
        )
    upcoming = []
    total_days = (horizon_end - ref).days
    for offset in range(total_days + 1):
        d = ref + timedelta(days=offset)
        meta = resolved_map[d]
        if meta['is_visible_holiday']:
            upcoming.append(meta)
            if len(upcoming) >= limit:
                break
    cache.set(cache_key, upcoming, timeout=300)
    return upcoming


def build_student_calendar_payload(
    year: Optional[int] = None,
    month: Optional[int] = None,
    *,
    department=None,
    today: Optional[date] = None,
    selected_date: Optional[date] = None,
    category_filter: str = 'ALL',
) -> dict:
    """
    Builds the two-month Student Academic Calendar payload containing strictly
    Current Month and Next Month metadata, navigation flags, official holiday
    cards for the active month, and upcoming holidays within the 2-month window.
    """
    ref = today or timezone.localdate()
    cur_ym, next_ym = get_student_allowed_months(today=ref)
    target_ym = (year, month) if (year and month and (year, month) in (cur_ym, next_ym)) else cur_ym

    target_year, target_month = target_ym
    is_current_slot = (target_ym == cur_ym)
    slot = 'current' if is_current_slot else 'next'
    _, allowed_end = get_student_allowed_date_range(today=ref)

    dept_key = getattr(department, 'pk', None) or 'all'
    cat_key = (category_filter or 'ALL').strip().upper()
    cache_ver = get_calendar_cache_version()
    grid_cached = cache.get(f'asm_cal_grid:{cache_ver}:{dept_key}:{target_year}:{target_month}:{cat_key}:{ref.isoformat()}') is not None
    up_cached = cache.get(f'asm_cal_upcoming:{cache_ver}:{dept_key}:{ref.isoformat()}:{allowed_end.isoformat()}:{cat_key}:5') is not None

    combined_map = None
    if not grid_cached and not up_cached:
        raw_weeks = calendar.Calendar(firstweekday=calendar.MONDAY).monthdatescalendar(target_year, target_month)
        combined_map = _resolve_date_entries_for_window(
            min(raw_weeks[0][0], ref),
            max(raw_weeks[-1][-1], allowed_end),
            department=department,
            category_filter=cat_key,
        )

    grid = build_month_calendar_grid(
        target_year,
        target_month,
        department=department,
        today=ref,
        selected_date=selected_date,
        category_filter=category_filter,
        pre_resolved_map=combined_map,
    )

    upcoming = get_upcoming_holidays(
        today=ref,
        department=department,
        limit=5,
        category_filter=category_filter,
        max_date=allowed_end,
        pre_resolved_map=combined_map,
    )

    holidays_in_month = []
    for week in grid['weeks']:
        for cell in week:
            if cell['in_month'] and cell['is_visible_holiday']:
                holidays_in_month.append(cell)

    cur_label = date(cur_ym[0], cur_ym[1], 1).strftime('%B %Y')
    next_label = date(next_ym[0], next_ym[1], 1).strftime('%B %Y')

    return {
        'heading': "ASM's Academic Calendar",
        'slot': slot,
        'is_current_slot': is_current_slot,
        'can_go_prev': not is_current_slot,
        'can_go_next': is_current_slot,
        'current_month': {
            'year': cur_ym[0],
            'month': cur_ym[1],
            'label': cur_label,
            'short_label': date(cur_ym[0], cur_ym[1], 1).strftime('%b %Y'),
        },
        'next_month': {
            'year': next_ym[0],
            'month': next_ym[1],
            'label': next_label,
            'short_label': date(next_ym[0], next_ym[1], 1).strftime('%b %Y'),
        },
        'active_month': {
            'year': target_year,
            'month': target_month,
            'label': grid['month_year_label'],
        },
        'calendar_grid': grid,
        'holidays_in_month': holidays_in_month,
        'upcoming_holidays': upcoming,
        'cache_version': get_calendar_cache_version(),
    }


def get_year_holiday_list(
    year: int,
    *,
    department=None,
    category_filter: str = 'ALL',
) -> list[dict]:
    """Returns chronological deduplicated holiday dates across the entire selected year."""
    start_d = date(year, 1, 1)
    end_d = date(year, 12, 31)
    resolved_map = _resolve_date_entries_for_window(
        start_d, end_d, department=department, category_filter=category_filter
    )
    items = []
    cur = start_d
    while cur <= end_d:
        meta = resolved_map[cur]
        if meta['is_visible_holiday'] or meta['is_sunday_working']:
            items.append(meta)
        cur += timedelta(days=1)
    return items


def inspect_date_range_calendar(from_date: date, to_date: date, *, department=None) -> dict:
    """
    Inspects every date in [from_date, to_date] against official ASM Academic Calendar
    holidays (including automatic Sunday Weekly Holidays, National Holidays, and
    HOD-approved Institutional/Festival/Department holidays).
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

    resolved_map = _resolve_date_entries_for_window(
        from_date, to_date, department=department, category_filter='ALL'
    )

    days = []
    holidays_summary = []
    teaching_count = 0
    holiday_count = 0

    cur = from_date
    while cur <= to_date:
        meta = resolved_map[cur]
        is_hol = meta['is_holiday']
        if is_hol:
            holiday_count += 1
            holidays_summary.append({
                'date_display': meta['date_display'],
                'weekday': meta['weekday'],
                'names': [h['name'] for h in meta['holidays']],
                'names_joined': meta['primary_name'],
                'category_label': meta['primary_category_label'],
                'description': meta['description'],
                'is_sunday': meta['is_sunday'],
            })
        else:
            teaching_count += 1

        days.append({
            'date': meta['date_iso'],
            'date_display': meta['date_display'],
            'weekday': meta['weekday'],
            'is_sunday': meta['is_sunday'],
            'is_holiday': is_hol,
            'is_teaching_day': not is_hol,
            'status_label': meta['status_label'],
            'holiday_names': [h['name'] for h in meta['holidays']],
            'primary_name': meta['primary_name'],
            'primary_category_label': meta['primary_category_label'],
            'description': meta['description'],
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
