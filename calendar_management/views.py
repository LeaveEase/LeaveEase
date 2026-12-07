from datetime import date, datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import role_required
from accounts.models import User
from calendar_management.forms import HolidayForm, SundayWorkingDayForm
from calendar_management.indian_holidays import VERIFIED_FESTIVAL_YEARS
from calendar_management.models import AcademicCalendar, AcademicCalendarAuditLog
from calendar_management.services import (
    HOLIDAY_CATEGORY_FILTERS,
    _serialize_entry_for_audit,
    build_month_calendar_grid,
    build_student_calendar_payload,
    build_year_calendar_overview,
    get_current_academic_year_label,
    get_holiday_display_name,
    get_holidays_queryset,
    get_student_allowed_date_range,
    get_student_allowed_months,
    get_sunday_overrides_queryset,
    get_upcoming_holidays,
    get_user_department,
    get_year_holiday_list,
    inspect_date_range_calendar,
    invalidate_calendar_cache,
    is_month_allowed_for_student,
    load_indian_festival_proposals,
    parse_calendar_month_year,
    record_calendar_audit,
)


def _get_role_base_template(user):
    if user.role == User.Role.STUDENT:
        return 'students/base_student.html'
    if user.role == User.Role.MENTOR:
        return 'staff/mentor/base_mentor.html'
    if user.role == User.Role.CLASS_TEACHER:
        return 'staff/teacher/base_teacher.html'
    if user.role == User.Role.HOD:
        return 'staff/hod/base_hod.html'
    return 'base.html'


def _assert_hod_can_manage_holiday(user, entry):
    if user.role != User.Role.HOD:
        raise PermissionDenied("Only the Head of Department can modify holidays.")
    hod_dept = get_user_department(user)
    if entry.department_id and hod_dept and entry.department_id != hod_dept.id:
        raise PermissionDenied("You cannot modify holidays belonging to another department.")


def _parse_iso_date(raw_value):
    if not raw_value:
        return None
    for fmt in ('%Y-%m-%d', '%d-%m-%Y'):
        try:
            return datetime.strptime(raw_value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _resolve_student_requested_month(request, today=None) -> tuple[int, int]:
    """
    Strictly validates requested (year, month) for STUDENT accounts.
    Only Current Month and Next Month (Asia/Kolkata) are accessible.
    Any past month, future month beyond Next Month, or invalid parameter raises 403.
    """
    ref = today or timezone.localdate()
    cur_ym, next_ym = get_student_allowed_months(today=ref)

    raw_slot = (request.GET.get('cal_slot') or '').strip().lower()
    raw_year = request.GET.get('year')
    raw_month = request.GET.get('month')

    if raw_slot:
        if raw_slot == 'current':
            return cur_ym
        if raw_slot == 'next':
            return next_ym
        raise PermissionDenied("Invalid calendar month slot for student access.")

    if raw_year is None and raw_month is None:
        return cur_ym

    req_year = None
    req_month = None
    if raw_year is not None and str(raw_year).strip() != '':
        try:
            req_year = int(str(raw_year).strip())
        except (TypeError, ValueError):
            raise PermissionDenied("Invalid calendar year requested.")
    if raw_month is not None and str(raw_month).strip() != '':
        try:
            req_month = int(str(raw_month).strip())
        except (TypeError, ValueError):
            raise PermissionDenied("Invalid calendar month requested.")
        if not 1 <= req_month <= 12:
            raise PermissionDenied("Invalid calendar month requested.")

    if req_year is not None and req_month is not None:
        if (req_year, req_month) not in (cur_ym, next_ym):
            raise PermissionDenied(
                "Students may only view the current month and next month of the academic calendar."
            )
        return req_year, req_month

    if req_month is not None:
        for ym in (cur_ym, next_ym):
            if ym[1] == req_month:
                return ym
        raise PermissionDenied(
            "Students may only view the current month and next month of the academic calendar."
        )

    if req_year is not None:
        if req_year == cur_ym[0]:
            return cur_ym
        if req_year == next_ym[0]:
            return next_ym
        raise PermissionDenied(
            "Students may only view the current month and next month of the academic calendar."
        )

    return cur_ym


def _serialize_student_calendar_json(student_payload: dict) -> dict:
    """Converts `build_student_calendar_payload` result into a JSON-safe response dict."""
    grid = student_payload['calendar_grid']

    def _serialize_cell(c):
        return {
            'date_iso': c['date_iso'],
            'date_display': c['date_display'],
            'long_date_display': c['long_date_display'],
            'weekday': c['weekday'],
            'day_num': c['day_num'],
            'in_month': c.get('in_month', True),
            'is_today': c.get('is_today', False),
            'is_sunday': c['is_sunday'],
            'is_sunday_working': c['is_sunday_working'],
            'is_holiday': c['is_holiday'],
            'is_visible_holiday': c['is_visible_holiday'],
            'has_department_holiday': c['has_department_holiday'],
            'status_label': c['status_label'],
            'css_variant': c['css_variant'],
            'primary_name': c['primary_name'],
            'primary_category': c['primary_category'],
            'primary_category_label': c['primary_category_label'],
            'description': c['description'],
            'scope_label': c['scope_label'],
            'approval_status_label': c['approval_status_label'],
            'published_by': c['published_by'],
            'holidays': [
                {
                    'name': h['name'],
                    'category': h['category'],
                    'category_label': h['category_label'],
                    'description': h['description'],
                    'scope_label': h['scope_label'],
                    'approval_status_label': h['approval_status_label'],
                }
                for h in c.get('all_official_holidays', c.get('holidays', []))
            ],
        }

    return {
        'ok': True,
        'heading': student_payload['heading'],
        'slot': student_payload['slot'],
        'is_current_slot': student_payload['is_current_slot'],
        'can_go_prev': student_payload['can_go_prev'],
        'can_go_next': student_payload['can_go_next'],
        'current_month': student_payload['current_month'],
        'next_month': student_payload['next_month'],
        'active_month': student_payload['active_month'],
        'academic_year_label': grid['academic_year_label'],
        'teaching_days_count': grid['teaching_days_count'],
        'holidays_count': grid['holidays_count'],
        'sundays_count': grid['sundays_count'],
        'weekday_headers': grid['weekday_headers'],
        'cache_version': student_payload['cache_version'],
        'weeks': [[_serialize_cell(cell) for cell in week] for week in grid['weeks']],
        'holidays_in_month': [_serialize_cell(h) for h in student_payload['holidays_in_month']],
        'upcoming_holidays': [_serialize_cell(u) for u in student_payload['upcoming_holidays']],
    }


def _build_calendar_context(request, *, include_manage_form=False, form_override=None, sunday_form_override=None):
    today = timezone.localdate()
    is_student = request.user.role == User.Role.STUDENT
    is_hod = request.user.role == User.Role.HOD
    dept = get_user_department(request.user)
    selected_date = _parse_iso_date(request.GET.get('selected_date'))

    valid_categories = {key for key, _ in HOLIDAY_CATEGORY_FILTERS}
    category_filter = (request.GET.get('category') or 'ALL').strip().upper()
    if category_filter not in valid_categories:
        category_filter = 'ALL'

    if is_student:
        raw_view = (request.GET.get('view') or '').strip().lower()
        if raw_view in ('year',):
            raise PermissionDenied("Year view is not accessible to student accounts.")
        year, month = _resolve_student_requested_month(request, today=today)
        view_mode = 'month'
        student_payload = build_student_calendar_payload(
            year,
            month,
            department=dept,
            today=today,
            selected_date=selected_date,
            category_filter=category_filter,
        )
        calendar_grid = student_payload['calendar_grid']
        year_overview = None
        year_holiday_list = None
        upcoming_holidays = student_payload['upcoming_holidays']
        allowed_start, allowed_end = get_student_allowed_date_range(today=today)
        all_holidays_qs = get_holidays_queryset(department=dept, include_unapproved=False).filter(
            Q(calendar_date__range=(allowed_start, allowed_end))
            | Q(start_date__lte=allowed_end, end_date__gte=allowed_start)
            | Q(start_date__range=(allowed_start, allowed_end), end_date__isnull=True)
        )
        time_filter = 'upcoming'
        search_query = ''
        month_holidays = [
            h for h in all_holidays_qs.filter(
                calendar_date__year=year,
                calendar_date__month=month,
            )
        ]
        paginator = Paginator(all_holidays_qs, 10)
        holidays_page = paginator.get_page(request.GET.get('page'))
    else:
        student_payload = None
        month, year = parse_calendar_month_year(
            request.GET.get('month'),
            request.GET.get('year'),
            default_date=today,
        )

        view_mode = (request.GET.get('view') or 'month').strip().lower()
        if view_mode not in ('month', 'year', 'list'):
            view_mode = 'month'

        time_filter = (request.GET.get('time_filter') or 'upcoming').strip().lower()
        if time_filter not in ('upcoming', 'past', 'proposed', 'all'):
            time_filter = 'upcoming'

        calendar_grid = build_month_calendar_grid(
            year,
            month,
            department=dept,
            today=today,
            selected_date=selected_date,
            category_filter=category_filter,
        )
        year_overview = (
            build_year_calendar_overview(
                year,
                department=dept,
                today=today,
                category_filter=category_filter,
            )
            if view_mode == 'year'
            else None
        )
        year_holiday_list = (
            get_year_holiday_list(
                year,
                department=dept,
                category_filter=category_filter,
            )
            if view_mode == 'list'
            else None
        )

        upcoming_holidays = get_upcoming_holidays(
            today=today,
            department=dept,
            limit=5,
            category_filter=category_filter,
        )

        all_holidays_qs = get_holidays_queryset(department=dept, include_unapproved=is_hod)
        month_holidays = [
            h for h in all_holidays_qs.filter(
                approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
                calendar_date__year=year,
                calendar_date__month=month,
            )
        ]

        # Manage Holidays table query (filtered by category, time_filter, and optional search)
        if is_hod and time_filter == 'proposed':
            filtered_holidays_qs = all_holidays_qs.filter(
                approval_status=AcademicCalendar.ApprovalStatus.PROPOSED
            )
        else:
            filtered_holidays_qs = all_holidays_qs.filter(
                approval_status=AcademicCalendar.ApprovalStatus.APPROVED
            )
            if time_filter == 'upcoming':
                filtered_holidays_qs = filtered_holidays_qs.filter(calendar_date__gte=today)
            elif time_filter == 'past':
                filtered_holidays_qs = filtered_holidays_qs.filter(calendar_date__lt=today)

        if category_filter == 'NATIONAL':
            filtered_holidays_qs = filtered_holidays_qs.filter(
                holiday_category=AcademicCalendar.HolidayCategory.NATIONAL
            )
        elif category_filter == 'FESTIVAL':
            filtered_holidays_qs = filtered_holidays_qs.filter(
                holiday_category=AcademicCalendar.HolidayCategory.FESTIVAL
            )
        elif category_filter == 'INSTITUTIONAL':
            filtered_holidays_qs = filtered_holidays_qs.filter(
                holiday_category=AcademicCalendar.HolidayCategory.INSTITUTIONAL
            )
        elif category_filter == 'DEPARTMENT':
            filtered_holidays_qs = filtered_holidays_qs.filter(
                Q(holiday_category=AcademicCalendar.HolidayCategory.DEPARTMENT)
                | Q(department__isnull=False)
            )

        search_query = (request.GET.get('q') or '').strip()
        if search_query:
            filtered_holidays_qs = filtered_holidays_qs.filter(
                Q(holiday_info__icontains=search_query)
                | Q(title__icontains=search_query)
                | Q(description__icontains=search_query)
            )

        paginator = Paginator(filtered_holidays_qs, 10)
        holidays_page = paginator.get_page(request.GET.get('page'))

    proposed_holidays = (
        all_holidays_qs.filter(approval_status=AcademicCalendar.ApprovalStatus.PROPOSED)
        if is_hod
        else AcademicCalendar.objects.none()
    )
    sunday_overrides = (
        get_sunday_overrides_queryset(department=dept).order_by('-calendar_date')
        if is_hod
        else AcademicCalendar.objects.none()
    )
    audit_logs = (
        AcademicCalendarAuditLog.objects.select_related('actor').all()[:12]
        if is_hod
        else []
    )

    holiday_form = None
    sunday_form = None
    if include_manage_form and is_hod:
        holiday_form = form_override or HolidayForm(user=request.user, hod_department=dept)
        sunday_form = sunday_form_override or SundayWorkingDayForm(user=request.user, hod_department=dept)

    return {
        'base_template': _get_role_base_template(request.user),
        'is_hod': is_hod,
        'is_hod_manager': is_hod,
        'is_student_restricted': is_student,
        'student_cal': student_payload,
        'can_manage_holidays': is_hod,
        'total_holidays_count': paginator.count,
        'today': today,
        'selected_date': selected_date,
        'selected_date_iso': selected_date.isoformat() if selected_date else '',
        'academic_year_label': get_current_academic_year_label(date(year, month, 1)),
        'view_mode': view_mode,
        'category_filter': category_filter,
        'category_filter_choices': HOLIDAY_CATEGORY_FILTERS,
        'time_filter': time_filter,
        'search_query': search_query,
        'calendar_grid': calendar_grid,
        'year_overview': year_overview,
        'year_holiday_list': year_holiday_list,
        'upcoming_holidays': upcoming_holidays,
        'month_holidays': month_holidays,
        'holidays': holidays_page,
        'holidays_page': holidays_page,
        'proposed_holidays': proposed_holidays,
        'proposed_count': proposed_holidays.count() if is_hod else 0,
        'sunday_overrides': sunday_overrides,
        'audit_logs': audit_logs,
        'supported_festival_years': VERIFIED_FESTIVAL_YEARS,
        'holiday_form': holiday_form,
        'sunday_form': sunday_form,
        'prev_year_val': year - 1,
        'next_year_val': year + 1,
        'page_heading': (
            'ASM Academic Calendar – Current Month & Next Month'
            if is_student
            else 'ASM Institution Academic Calendar'
        ),
        'active_section': 'calendar',
        'manage_post_url': 'calendar_management:overview',
        'edit_url_name': 'calendar_management:edit_holiday',
        'approve_url_name': 'calendar_management:approve_holiday',
        'reject_url_name': 'calendar_management:reject_holiday',
        'delete_url_name': 'calendar_management:delete_date',
        'load_festivals_url_name': 'calendar_management:load_festivals',
        'sunday_working_url_name': 'calendar_management:sunday_working',
        'holidays_url_name': 'calendar_management:holidays',
    }


def _redirect_to_calendar(request, target_date, *, default_route='calendar_management:overview', extra_query=''):
    base_url = reverse(default_route)
    if target_date:
        query = f'?year={target_date.year}&month={target_date.month}&selected_date={target_date.isoformat()}'
    else:
        query = ''
    if extra_query:
        query = f'{query}&{extra_query}' if query else f'?{extra_query}'
    return redirect(f'{base_url}{query}')


# ---------------------------------------------------------------------------
# Shared HOD Mutation Handlers (reused by both calendar_management & staff)
# ---------------------------------------------------------------------------

def handle_hod_create_holiday(request, *, redirect_route='calendar_management:overview'):
    hod_dept = get_user_department(request.user)
    form = HolidayForm(request.POST, user=request.user, hod_department=hod_dept)
    if form.is_valid():
        holiday = form.save(commit=False)
        holiday.maintained_by = request.user
        holiday.approval_status = AcademicCalendar.ApprovalStatus.APPROVED
        holiday.is_verified = True
        if not holiday.verification_source:
            holiday.verification_source = 'HOD Declared Institutional Holiday'
        holiday.save()
        record_calendar_audit(
            entry=holiday,
            actor=request.user,
            action=AcademicCalendarAuditLog.Action.CREATE,
            previous_value=None,
            new_value=_serialize_entry_for_audit(holiday),
            reason=holiday.description or '',
        )
        messages.success(
            request,
            f'Holiday "{get_holiday_display_name(holiday)}" on {holiday.calendar_date.strftime("%d-%m-%Y")} published successfully.'
        )
        return _redirect_to_calendar(request, holiday.calendar_date, default_route=redirect_route), form
    messages.error(request, 'Please correct the errors in the holiday form below.')
    return None, form


def handle_hod_edit_holiday(request, pk, *, cancel_url_name='calendar_management:overview', base_template=None):
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)

    hod_dept = get_user_department(request.user)
    previous_snapshot = _serialize_entry_for_audit(entry)
    form = HolidayForm(
        request.POST or None,
        instance=entry,
        user=request.user,
        hod_department=hod_dept,
    )
    if request.method == 'POST' and form.is_valid():
        updated = form.save(commit=False)
        updated.maintained_by = request.user
        if updated.approval_status == AcademicCalendar.ApprovalStatus.PROPOSED:
            updated.approval_status = AcademicCalendar.ApprovalStatus.APPROVED
        updated.is_verified = True
        updated.save()
        record_calendar_audit(
            entry=updated,
            actor=request.user,
            action=AcademicCalendarAuditLog.Action.EDIT,
            previous_value=previous_snapshot,
            new_value=_serialize_entry_for_audit(updated),
            reason=updated.description or '',
        )
        messages.success(
            request,
            f'Holiday "{get_holiday_display_name(updated)}" ({updated.calendar_date.strftime("%d-%m-%Y")}) updated successfully.'
        )
        return _redirect_to_calendar(request, updated.calendar_date, default_route=cancel_url_name)

    return render(request, 'calendar_management/edit_holiday.html', {
        'base_template': base_template or _get_role_base_template(request.user),
        'cancel_url_name': cancel_url_name,
        'form': form,
        'entry': entry,
        'page_heading': 'Edit Holiday',
        'active_section': 'calendar',
    })


def handle_hod_approve_holiday(request, pk, *, redirect_route='calendar_management:overview'):
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)
    previous_snapshot = _serialize_entry_for_audit(entry)

    # Check if another approved holiday already exists for same date/department/scope
    target_date = entry.calendar_date or entry.start_date
    duplicate_qs = AcademicCalendar.objects.filter(
        day_type=AcademicCalendar.DayType.HOLIDAY,
        approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
        calendar_date=target_date,
    ).exclude(pk=entry.pk)
    if entry.department_id:
        duplicate_qs = duplicate_qs.filter(Q(department_id=entry.department_id) | Q(department__isnull=True))
    else:
        duplicate_qs = duplicate_qs.filter(department__isnull=True)

    entry.approval_status = AcademicCalendar.ApprovalStatus.APPROVED
    entry.maintained_by = request.user
    entry.is_verified = True
    entry.save()

    record_calendar_audit(
        entry=entry,
        actor=request.user,
        action=AcademicCalendarAuditLog.Action.APPROVE,
        previous_value=previous_snapshot,
        new_value=_serialize_entry_for_audit(entry),
        reason=f'Approved proposed holiday "{get_holiday_display_name(entry)}"',
    )
    msg = f'Approved "{get_holiday_display_name(entry)}" ({target_date.strftime("%d-%m-%Y")}) as an official ASM holiday.'
    if duplicate_qs.exists():
        msg += ' Note: Multiple approved holidays now fall on this date and will be grouped cleanly.'
    messages.success(request, msg)
    return _redirect_to_calendar(request, target_date, default_route=redirect_route)


def handle_hod_reject_holiday(request, pk, *, redirect_route='calendar_management:overview'):
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)
    previous_snapshot = _serialize_entry_for_audit(entry)
    target_date = entry.calendar_date or entry.start_date
    title = get_holiday_display_name(entry)

    entry.approval_status = AcademicCalendar.ApprovalStatus.REJECTED
    entry.maintained_by = request.user
    entry.save()

    record_calendar_audit(
        entry=entry,
        actor=request.user,
        action=AcademicCalendarAuditLog.Action.REJECT,
        previous_value=previous_snapshot,
        new_value=_serialize_entry_for_audit(entry),
        reason=(request.POST.get('reason') or f'Dismissed proposed holiday "{title}"').strip(),
    )
    messages.info(request, f'Dismissed proposed holiday "{title}" ({target_date.strftime("%d-%m-%Y")}).')
    return _redirect_to_calendar(request, target_date, default_route=redirect_route, extra_query='time_filter=proposed')


def handle_hod_delete_holiday(request, pk, *, redirect_route='calendar_management:overview'):
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)
    previous_snapshot = _serialize_entry_for_audit(entry)
    cal_date = entry.calendar_date or entry.start_date
    title = get_holiday_display_name(entry)
    is_sunday_override = (
        entry.day_type == AcademicCalendar.DayType.TEACHING_DAY
        and entry.holiday_category == AcademicCalendar.HolidayCategory.SUNDAY_OVERRIDE
    )
    action_type = (
        AcademicCalendarAuditLog.Action.REVERT_SUNDAY
        if is_sunday_override
        else AcademicCalendarAuditLog.Action.DELETE
    )
    record_calendar_audit(
        entry=None,
        actor=request.user,
        action=action_type,
        previous_value=previous_snapshot,
        new_value=None,
        reason=f'Removed "{title}"',
        title_snapshot=title,
        date_snapshot=cal_date,
    )
    entry.delete()
    if is_sunday_override:
        messages.success(
            request,
            f'Reverted Sunday Working Day exception on {cal_date.strftime("%d-%m-%Y")}. That Sunday is again a Weekly Holiday.'
        )
    else:
        messages.success(
            request,
            f'Holiday "{title}" deleted from academic calendar. That date is now a Teaching Day.'
        )
    return _redirect_to_calendar(request, cal_date, default_route=redirect_route)


def handle_hod_load_festivals(request, *, redirect_route='calendar_management:overview'):
    hod_dept = get_user_department(request.user)
    raw_year = request.POST.get('festival_year') or request.GET.get('year')
    try:
        year = int(raw_year)
    except (TypeError, ValueError):
        year = timezone.localdate().year

    result = load_indian_festival_proposals(year, request.user, department=hod_dept)
    if not result['verified_year']:
        supported = ', '.join(str(y) for y in result['supported_years'])
        messages.warning(
            request,
            f'No verified lunar festival catalog is available for {year}. Verified festival years currently available: {supported}. Statutory National Holidays still apply automatically.'
        )
    else:
        record_calendar_audit(
            entry=None,
            actor=request.user,
            action=AcademicCalendarAuditLog.Action.IMPORT_PROPOSALS,
            previous_value=None,
            new_value={'year': year, 'created_count': result['created_count'], 'skipped_count': result['skipped_count']},
            reason=f'Loaded {year} Indian festival proposals for HOD review',
            title_snapshot=f'{year} Indian Festival Proposals',
            date_snapshot=date(year, 1, 1),
        )
        if result['created_count'] > 0:
            messages.success(
                request,
                f'Loaded {result["created_count"]} Indian festival proposal(s) for {year} into HOD Review Queue. Approve the festivals observed by ASM Institution to publish them.'
            )
        else:
            messages.info(
                request,
                f'All {year} Indian festival proposals are already loaded in the HOD review queue or calendar.'
            )
    return _redirect_to_calendar(request, date(year, 1, 1), default_route=redirect_route, extra_query='time_filter=proposed')


def handle_hod_sunday_working_day(request, *, redirect_route='calendar_management:overview'):
    hod_dept = get_user_department(request.user)
    form = SundayWorkingDayForm(request.POST, user=request.user, hod_department=hod_dept)
    if form.is_valid():
        working_date = form.cleaned_data['working_date']
        reason = form.cleaned_data['reason']
        target_dept = form.cleaned_data.get('department')
        override = AcademicCalendar.objects.create(
            calendar_date=working_date,
            start_date=working_date,
            end_date=working_date,
            applicable_year=working_date.year,
            day_type=AcademicCalendar.DayType.TEACHING_DAY,
            event_type=AcademicCalendar.DayType.TEACHING_DAY,
            holiday_category=AcademicCalendar.HolidayCategory.SUNDAY_OVERRIDE,
            approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
            is_verified=True,
            verification_source='HOD Authorized Sunday Working Day Exception',
            is_holiday=False,
            is_teaching_day=True,
            title='Authorized Sunday Working Day',
            holiday_info='',
            teaching_day_info='Authorized Sunday Working Day',
            description=reason,
            department=target_dept,
            maintained_by=request.user,
        )
        record_calendar_audit(
            entry=override,
            actor=request.user,
            action=AcademicCalendarAuditLog.Action.SUNDAY_WORKING_DAY,
            previous_value=None,
            new_value=_serialize_entry_for_audit(override),
            reason=reason,
        )
        messages.success(
            request,
            f'Authorized Sunday {working_date.strftime("%d-%m-%Y")} as an exceptional Working Day.'
        )
        return _redirect_to_calendar(request, working_date, default_route=redirect_route), form
    messages.error(request, 'Please select a valid Sunday and provide a reason.')
    return None, form


# ---------------------------------------------------------------------------
# Public / Authenticated Calendar Views (calendar_management namespace)
# ---------------------------------------------------------------------------

@login_required
def calendar_overview(request):
    """
    ASM Institution Academic Calendar view (shared across Student, Mentor, Class Teacher, HOD).
    Only HOD can submit holiday additions via POST.
    """
    holiday_form_override = None
    if request.method == 'POST':
        if request.user.role != User.Role.HOD:
            raise PermissionDenied("Only the Head of Department can declare holidays.")
        response, holiday_form_override = handle_hod_create_holiday(
            request, redirect_route='calendar_management:overview'
        )
        if response is not None:
            return response

    context = _build_calendar_context(
        request,
        include_manage_form=True,
        form_override=holiday_form_override,
    )
    resp = render(request, 'calendar_management/overview.html', context)
    if request.user.role == User.Role.STUDENT:
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


overview = calendar_overview


@login_required
def holidays_list(request):
    """Redirect/alias to the main Academic Calendar view."""
    context = _build_calendar_context(request, include_manage_form=(request.user.role == User.Role.HOD))
    resp = render(request, 'calendar_management/holidays.html', context)
    if request.user.role == User.Role.STUDENT:
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


@login_required
def teaching_days_list(request):
    """Teaching days are automatic; show the unified ASM Institution Academic Calendar."""
    context = _build_calendar_context(request, include_manage_form=(request.user.role == User.Role.HOD))
    resp = render(request, 'calendar_management/overview.html', context)
    if request.user.role == User.Role.STUDENT:
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


@login_required
@role_required(User.Role.HOD)
def create_calendar_date(request):
    """HOD-only dedicated page to declare an institutional holiday."""
    hod_dept = get_user_department(request.user)
    form = HolidayForm(request.POST or None, user=request.user, hod_department=hod_dept)

    if request.method == 'POST' and form.is_valid():
        holiday = form.save(commit=False)
        holiday.maintained_by = request.user
        holiday.approval_status = AcademicCalendar.ApprovalStatus.APPROVED
        holiday.is_verified = True
        holiday.verification_source = holiday.verification_source or 'HOD Declared Institutional Holiday'
        holiday.save()
        record_calendar_audit(
            entry=holiday,
            actor=request.user,
            action=AcademicCalendarAuditLog.Action.CREATE,
            previous_value=None,
            new_value=_serialize_entry_for_audit(holiday),
            reason=holiday.description or '',
        )
        messages.success(
            request,
            f'Holiday "{get_holiday_display_name(holiday)}" on {holiday.calendar_date.strftime("%d-%m-%Y")} published successfully.'
        )
        return _redirect_to_calendar(request, holiday.calendar_date, default_route='calendar_management:overview')

    return render(request, 'calendar_management/create_date.html', {
        'base_template': _get_role_base_template(request.user),
        'form': form,
        'page_heading': 'Declare Holiday',
        'active_section': 'calendar',
    })


@login_required
@role_required(User.Role.HOD)
def edit_holiday(request, pk):
    """HOD-only holiday edit view."""
    return handle_hod_edit_holiday(request, pk, cancel_url_name='calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
@require_POST
def approve_holiday(request, pk):
    """HOD-only action to approve a proposed festival/holiday onto the official calendar."""
    return handle_hod_approve_holiday(request, pk, redirect_route='calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
@require_POST
def reject_holiday(request, pk):
    """HOD-only action to reject/dismiss a proposed festival."""
    return handle_hod_reject_holiday(request, pk, redirect_route='calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
def delete_calendar_date(request, pk):
    """HOD-only holiday or Sunday working-day exception deletion."""
    if request.method == 'POST':
        return handle_hod_delete_holiday(request, pk, redirect_route='calendar_management:overview')
    return redirect('calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
@require_POST
def load_indian_festivals_view(request):
    """HOD-only action to load verified Indian festival proposals for HOD review."""
    return handle_hod_load_festivals(request, redirect_route='calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
@require_POST
def declare_sunday_working_day(request):
    """HOD-only action to declare an exceptional Sunday as a working day."""
    response, sunday_form = handle_hod_sunday_working_day(
        request, redirect_route='calendar_management:overview'
    )
    if response is not None:
        return response
    context = _build_calendar_context(
        request,
        include_manage_form=True,
        sunday_form_override=sunday_form,
    )
    return render(request, 'calendar_management/overview.html', context)


@login_required
@require_GET
def api_student_calendar(request):
    """
    Live backend JSON endpoint serving the two-month Student Academic Calendar
    (Current Month & Next Month) with strict backend permission checks and no-store caching.
    Also usable by Mentor/CT/HOD for dynamic calendar queries.
    """
    today = timezone.localdate()
    dept = get_user_department(request.user)
    is_student = request.user.role == User.Role.STUDENT

    valid_categories = {key for key, _ in HOLIDAY_CATEGORY_FILTERS}
    category_filter = (request.GET.get('category') or 'ALL').strip().upper()
    if category_filter not in valid_categories:
        category_filter = 'ALL'

    if is_student:
        raw_view = (request.GET.get('view') or '').strip().lower()
        if raw_view in ('year',):
            resp = JsonResponse({'ok': False, 'error': 'Year view is not accessible to students.'}, status=403)
            resp['Cache-Control'] = 'no-store'
            return resp
        try:
            target_year, target_month = _resolve_student_requested_month(request, today=today)
        except PermissionDenied as exc:
            resp = JsonResponse({'ok': False, 'error': str(exc)}, status=403)
            resp['Cache-Control'] = 'no-store'
            return resp
    else:
        target_month, target_year = parse_calendar_month_year(
            request.GET.get('month'),
            request.GET.get('year'),
            default_date=today,
        )

    payload = build_student_calendar_payload(
        target_year,
        target_month,
        department=dept,
        today=today,
        category_filter=category_filter,
    )
    data = _serialize_student_calendar_json(payload)
    resp = JsonResponse(data)
    resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp['Pragma'] = 'no-cache'
    return resp


@login_required
@require_GET
def check_leave_dates_api(request):
    """
    Lightweight JSON API returning Teaching Day / Sunday / Holiday breakdown for a date range.
    Used dynamically on the Leave Application form.
    Students are strictly bounded to [first day of current month, last day of next month].
    """
    raw_from = (request.GET.get('from_date') or '').strip()
    raw_to = (request.GET.get('to_date') or raw_from).strip()
    from_date = _parse_iso_date(raw_from)
    to_date = _parse_iso_date(raw_to)

    if not from_date or not to_date:
        return JsonResponse({'ok': False, 'valid': False, 'error': 'Invalid date format.'}, status=400)
    if to_date < from_date:
        return JsonResponse({'ok': False, 'valid': False, 'error': 'To Date cannot be before From Date.'}, status=400)
    if (to_date - from_date).days > 90:
        return JsonResponse({'ok': False, 'valid': False, 'error': 'Selected range is too large.'}, status=400)

    if request.user.role == User.Role.STUDENT:
        allowed_start, allowed_end = get_student_allowed_date_range()
        if from_date < allowed_start or to_date > allowed_end:
            return JsonResponse(
                {
                    'ok': False,
                    'error': 'Students may only inspect calendar dates within the current month and next month.',
                },
                status=403,
            )

    dept = get_user_department(request.user)
    summary = inspect_date_range_calendar(from_date, to_date, department=dept)
    resp = JsonResponse({
        'ok': True,
        'total_calendar_days': summary['total_calendar_days'],
        'teaching_days_count': summary['teaching_days_count'],
        'holiday_days_count': summary['holiday_days_count'],
        'has_holidays': summary['has_holidays'],
        'holidays': summary['holidays'],
        'days': [
            {
                'date_display': d['date_display'],
                'iso_date': d['date'] if isinstance(d['date'], str) else d['date'].isoformat(),
                'weekday': d['weekday'],
                'is_sunday': d['is_sunday'],
                'is_holiday': d['is_holiday'],
                'is_teaching_day': d['is_teaching_day'],
                'status_label': d['status_label'],
                'primary_name': d['primary_name'],
                'primary_category_label': d['primary_category_label'],
                'description': d['description'],
                'holiday_names': d['holiday_names'],
            }
            for d in summary['days']
        ],
    })
    resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp
