"""
calendar_management/views.py
============================
Views for ASM Institution Academic Calendar display (Student, Mentor,
Class Teacher, HOD) and HOD-exclusive Holiday Management (Create, Edit, Delete).

Core Rule:
- Every normal date is automatically considered a TEACHING DAY.
- Only the HOD can declare, edit, or delete HOLIDAY exceptions.
"""

import datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from accounts.decorators import role_required
from accounts.models import User
from .forms import HolidayForm
from .models import AcademicCalendar
from .services import (
    build_month_calendar_grid,
    get_holidays_queryset,
    get_user_department,
    inspect_date_range_calendar,
    parse_calendar_month_year,
)


def _assert_hod_can_manage_holiday(user, entry: AcademicCalendar) -> None:
    """Enforces HOD role and department boundary on holiday edit/delete."""
    if not user or user.role != User.Role.HOD:
        raise PermissionDenied('Only HOD authorities can manage institutional holidays.')
    hod_dept = get_user_department(user)
    if hod_dept and not user.is_superuser:
        if entry.department_id is not None and entry.department_id != hod_dept.pk:
            raise PermissionDenied('You may only modify holidays within your assigned department or college-wide scope.')


def _build_calendar_context(request, *, include_manage_form: bool = True, edit_instance: AcademicCalendar | None = None) -> dict:
    """Shared context builder for both /calendar/ and /staff/hod/calendar/."""
    user = request.user
    user_dept = get_user_department(user)
    # Superusers view all holidays; scoped users view College-Wide + their Department holidays
    scoped_dept = None if user.is_superuser else user_dept

    month, year = parse_calendar_month_year(request.GET.get('month'), request.GET.get('year'))
    cal_grid = build_month_calendar_grid(year, month, department=scoped_dept)

    holidays_qs = get_holidays_queryset(department=scoped_dept)
    search_query = request.GET.get('q', '').strip()
    if search_query:
        holidays_qs = holidays_qs.filter(
            Q(holiday_info__icontains=search_query)
            | Q(title__icontains=search_query)
            | Q(description__icontains=search_query)
        )

    scope_filter = request.GET.get('scope', '').strip().upper()
    if scope_filter == 'COLLEGE':
        holidays_qs = holidays_qs.filter(department__isnull=True)
    elif scope_filter == 'DEPARTMENT':
        holidays_qs = holidays_qs.filter(department__isnull=False)

    paginator = Paginator(holidays_qs, 10)
    holidays_page = paginator.get_page(request.GET.get('page', 1))

    form = None
    if include_manage_form and user.role == User.Role.HOD:
        form = HolidayForm(
            request.POST if request.method == 'POST' else None,
            instance=edit_instance,
            user=user,
            hod_department=user_dept,
        )

    return {
        'calendar_grid': cal_grid,
        'holidays_page': holidays_page,
        'total_holidays_count': paginator.count,
        'search_query': search_query,
        'scope_filter': scope_filter,
        'form': form,
        'edit_instance': edit_instance,
        'is_hod_manager': user.role == User.Role.HOD,
        'user_department': user_dept,
        'active_section': 'calendar_overview',
    }


@login_required
def calendar_overview(request):
    """
    ASM Institution Academic Calendar (Monthly Grid).
    Visible to Students, Mentors, Class Teachers, and HOD.
    Only HOD can declare/manage holidays; unauthorized POST requests are blocked (403).
    """
    if request.method == 'POST':
        if request.user.role != User.Role.HOD:
            raise PermissionDenied('Only HOD authorities can manage institutional holidays.')

        user_dept = get_user_department(request.user)
        form = HolidayForm(request.POST, user=request.user, hod_department=user_dept)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.maintained_by = request.user
            entry.save()
            messages.success(
                request,
                f'Holiday "{entry.holiday_info}" on {entry.calendar_date.strftime("%d-%m-%Y")} published successfully.'
            )
            return redirect(f'{request.path}?year={entry.calendar_date.year}&month={entry.calendar_date.month}')
        messages.error(request, 'Please correct the errors in the Holiday form below.')

    context = _build_calendar_context(request, include_manage_form=(request.user.role == User.Role.HOD))
    return render(request, 'calendar_management/overview.html', context)


@login_required
@role_required(User.Role.HOD)
def create_calendar_date(request):
    """Dedicated HOD view to add a holiday."""
    user_dept = get_user_department(request.user)
    form = HolidayForm(request.POST or None, user=request.user, hod_department=user_dept)
    if request.method == 'POST':
        if form.is_valid():
            entry = form.save(commit=False)
            entry.maintained_by = request.user
            entry.save()
            messages.success(
                request,
                f'Holiday "{entry.holiday_info}" ({entry.calendar_date.strftime("%d-%m-%Y")}) saved successfully.'
            )
            return redirect(f'/calendar/?year={entry.calendar_date.year}&month={entry.calendar_date.month}')
        messages.error(request, 'Please correct the errors below.')

    return render(request, 'calendar_management/create_date.html', {
        'form': form,
        'page_heading': 'Declare Institutional Holiday',
        'active_section': 'calendar_add',
    })


@login_required
@role_required(User.Role.HOD)
def edit_holiday(request, pk):
    """HOD view to edit an existing holiday (and preserve scope/duplicate rules)."""
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)

    user_dept = get_user_department(request.user)
    form = HolidayForm(
        request.POST or None,
        instance=entry,
        user=request.user,
        hod_department=user_dept,
    )
    if request.method == 'POST' and form.is_valid():
        updated = form.save(commit=False)
        updated.maintained_by = request.user
        updated.save()
        messages.success(
            request,
            f'Holiday "{updated.holiday_info}" ({updated.calendar_date.strftime("%d-%m-%Y")}) updated successfully.'
        )
        return redirect(f'/calendar/?year={updated.calendar_date.year}&month={updated.calendar_date.month}')

    return render(request, 'calendar_management/edit_holiday.html', {
        'form': form,
        'entry': entry,
        'page_heading': 'Edit Holiday',
        'active_section': 'calendar_holidays',
    })


@login_required
def holidays_list(request):
    """Paginated list of declared Institutional Holidays visible to all authenticated roles."""
    user_dept = None if request.user.is_superuser else get_user_department(request.user)
    holidays_qs = get_holidays_queryset(department=user_dept)
    paginator = Paginator(holidays_qs, 15)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    return render(request, 'calendar_management/holidays.html', {
        'entries': page_obj,
        'page_obj': page_obj,
        'total_count': paginator.count,
        'is_hod_manager': request.user.role == User.Role.HOD,
        'page_heading': 'Institutional Holidays',
        'active_section': 'calendar_holidays',
    })


@login_required
def teaching_days_list(request):
    """Redirects or renders current month calendar noting all non-holiday dates are Teaching Days."""
    return redirect('calendar_management:overview')


@login_required
@role_required(User.Role.HOD)
def delete_calendar_date(request, pk):
    """Deletes an existing holiday so that date automatically reverts to a Teaching Day."""
    entry = get_object_or_404(AcademicCalendar, pk=pk)
    _assert_hod_can_manage_holiday(request.user, entry)
    if request.method == 'POST':
        title = entry.holiday_info or entry.title or str(entry.calendar_date)
        cal_date = entry.calendar_date or entry.start_date
        entry.delete()
        messages.success(
            request,
            f'Holiday "{title}" deleted. {cal_date.strftime("%d-%m-%Y") if cal_date else "That date"} is now a Teaching Day.'
        )
        if cal_date:
            return redirect(f'/calendar/?year={cal_date.year}&month={cal_date.month}')
    return redirect('calendar_management:overview')


@login_required
def check_leave_dates_api(request):
    """
    Lightweight authenticated endpoint used by Leave Application form to inspect
    whether selected dates fall on Teaching Days or Official Holidays.
    """
    raw_from = (request.GET.get('from_date') or '').strip()
    raw_to = (request.GET.get('to_date') or raw_from).strip()
    if not raw_from:
        return JsonResponse({'ok': False, 'error': 'from_date is required'}, status=400)
    try:
        from_d = datetime.date.fromisoformat(raw_from)
        to_d = datetime.date.fromisoformat(raw_to)
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'Invalid ISO date format (expected YYYY-MM-DD)'}, status=400)

    if to_d < from_d:
        return JsonResponse({'ok': False, 'error': 'End Date cannot be earlier than Start Date.'}, status=400)

    # Cap range inspection to 90 days to guard against abusive URL params
    if (to_d - from_d).days > 90:
        return JsonResponse({'ok': False, 'error': 'Date range too large.'}, status=400)

    dept = get_user_department(request.user)
    info = inspect_date_range_calendar(from_d, to_d, department=dept)
    info['ok'] = True
    return JsonResponse(info)
