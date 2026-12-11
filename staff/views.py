"""
staff/views.py
==============
Views for faculty authorities (Mentor, Class Teacher, HOD).

Implements the complete Mentor Dashboard:
1. Overview
2. Pending Requests
3. Approved Requests
4. Rejected Requests
5. Student Profiles
6. Application Review & Decision processing (Approve / Reject with audit trail)
7. Individual Student Profile Details
"""

import calendar
import logging
import os
from urllib.parse import urlencode
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

logger = logging.getLogger('staff')

from LeaveEase.storage import build_protected_file_response
from accounts.decorators import role_required
from accounts.forms import CONFIGURED_ACADEMIC_YEARS, CONFIGURED_BATCHES, CONFIGURED_CLASS_DIVISIONS
from accounts.models import Department, EmailOTP, StaffRegistrationRequest, User
from accounts.services.lifecycle_service import (
    _build_dependent_snapshot,
    deactivate_user_account,
    permanently_delete_or_anonymize_account,
    restore_user_account,
)
from django.utils import timezone
from calendar_management.forms import HolidayForm
from calendar_management.models import AcademicCalendar
from calendar_management.services import get_holidays_queryset, get_user_department, inspect_date_range_calendar
from calendar_management.views import (
    _assert_hod_can_manage_holiday,
    _build_calendar_context,
    handle_hod_approve_holiday,
    handle_hod_create_holiday,
    handle_hod_delete_holiday,
    handle_hod_edit_holiday,
    handle_hod_load_festivals,
    handle_hod_reject_holiday,
    handle_hod_sunday_working_day,
)
from leave_management.models import Approval, LeaveApplication, LeaveDocument, MonthlyLeaveReportSubmission
from leave_management.services import (
    build_period_leave_report,
    export_leave_report_response,
    get_filtered_leave_records,
    get_month_bounds,
    get_staff_report_submission_history,
    get_three_month_sequence,
    parse_month_year,
    resolve_hod_department,
    save_staff_monthly_report_submission,
)
from staff.forms import (
    AcademicCalendarForm,
    AcademicPerformanceForm,
    AccountLifecycleConfirmForm,
    AdminStaffEditForm,
    AdminStudentEditForm,
    ClassTeacherReviewForm,
    HODReviewForm,
    MentoringMeetingLogForm,
    MentoringRecordForm,
    MentorReviewForm,
)
from staff.models import (
    AcademicPerformanceRecord,
    MentoringMeetingLog,
    MentoringRecord,
    StaffProfile,
)
from students.models import StudentProfile
from students.services import calculate_student_profile_completion


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _get_mentor_profile(user):
    """Safely returns the staff profile for the faculty member, or None."""
    if not user or not getattr(user, 'pk', None):
        return None
    return StaffProfile.objects.select_related('department').filter(user=user).first()


def _dispatch_leave_stage_notification(application, *, stage_level: str, decision: str, remark: str):
    """
    Sends non-blocking Brevo email notifications strictly AFTER transaction commit.
    Never raises or rolls back an already saved decision; logs delivery errors cleanly.
    Returns (attempted: bool, delivered: bool, error_msg: str).
    """
    if not getattr(settings, 'LEAVE_EMAIL_NOTIFICATIONS_ENABLED', True):
        return False, False, ''

    try:
        from accounts.services.brevo_email import send_leave_stage_notification_email
        student = application.student
        student_user = student.user
        student_name = student_user.get_full_name() or student_user.username
        roll_no = student.roll_number

        targets = []
        if decision == Approval.Decision.APPROVED:
            if stage_level == Approval.Level.MENTOR:
                stage_label = 'Stage 1: Mentor Review'
                outcome_summary = 'Approved by Mentor — Forwarded to Class Teacher'
                if student.class_teacher and student.class_teacher.email:
                    targets.append((
                        student.class_teacher.email,
                        student.class_teacher.get_full_name() or student.class_teacher.username,
                    ))
            elif stage_level == Approval.Level.CLASS_TEACHER:
                stage_label = 'Stage 2: Class Teacher Review'
                outcome_summary = 'Approved by Class Teacher — Forwarded to HOD'
                hod_profiles = StaffProfile.objects.select_related('user').filter(
                    department=student.department,
                    user__role=User.Role.HOD,
                    user__is_active=True,
                )
                for hp in hod_profiles:
                    if hp.user.email:
                        targets.append((hp.user.email, hp.user.get_full_name() or hp.user.username))
            else:
                stage_label = 'Stage 3: HOD Final Review'
                outcome_summary = 'FINAL APPROVED'
                if student_user.email:
                    targets.append((student_user.email, student_name))
        else:
            stage_label = {
                Approval.Level.MENTOR: 'Stage 1: Mentor Review',
                Approval.Level.CLASS_TEACHER: 'Stage 2: Class Teacher Review',
                Approval.Level.HOD: 'Stage 3: HOD Final Review',
            }.get(stage_level, 'Leave Review')
            outcome_summary = f'REJECTED ({stage_label})'
            if student_user.email:
                targets.append((student_user.email, student_name))

        if not targets:
            return False, False, ''

        all_ok = True
        last_err = ''
        for email, name in targets:
            ok, err = send_leave_stage_notification_email(
                recipient_email=email,
                recipient_name=name,
                application_id=application.pk,
                student_name=student_name,
                roll_number=roll_no,
                stage_label=stage_label,
                outcome_summary=outcome_summary,
                remark=remark,
            )
            if not ok:
                all_ok = False
                last_err = err
                logger.warning(
                    "Leave notification email failed (non-fatal) for app #%s (%s): %s",
                    application.pk, stage_level, err,
                )
        return True, all_ok, last_err
    except Exception:
        logger.exception("Unexpected error dispatching leave notification for app #%s", application.pk)
        return True, False, 'Email notification delivery failed.'


def _execute_leave_stage_decision(
    request,
    application: LeaveApplication,
    *,
    level: str,
    expected_status: str,
    approved_next_status: str,
    rejection_stage: str,
    decision: str,
    remark: str,
    already_decided_url_name: str,
    success_redirect_name: str,
    already_decided_message: str,
):
    """
    Transactionally records an Approval row and advances/halts LeaveApplication status.
    Locks ONLY the LeaveApplication table row (no nullable select_related outer joins,
    guaranteeing compatibility with PostgreSQL `SELECT ... FOR UPDATE`).
    """
    pk = application.pk
    already_decided = False

    try:
        with transaction.atomic():
            app_locked = LeaveApplication.objects.select_for_update().get(pk=pk)
            if (
                app_locked.status != expected_status
                or Approval.objects.filter(application=app_locked, level=level).exists()
            ):
                already_decided = True
            else:
                Approval.objects.create(
                    application=app_locked,
                    level=level,
                    authority=request.user,
                    decision=decision,
                    remark=remark,
                )

                if decision == Approval.Decision.APPROVED:
                    app_locked.status = approved_next_status
                    app_locked.save(update_fields=['status', 'updated_at'])
                else:
                    app_locked.status = LeaveApplication.Status.REJECTED
                    app_locked.rejection_stage = rejection_stage
                    app_locked.save(update_fields=['status', 'rejection_stage', 'updated_at'])
    except (IntegrityError, DatabaseError) as exc:
        logger.exception(
            "Database error while recording %s decision on leave application #%s by user %s",
            level, pk, request.user.pk,
        )
        if isinstance(exc, IntegrityError) or Approval.objects.filter(application_id=pk, level=level).exists():
            messages.error(request, already_decided_message)
            return redirect(already_decided_url_name, pk=pk)
        messages.error(
            request,
            "Unable to save your review decision right now due to a database error. No partial changes were saved; please try again.",
        )
        return redirect(already_decided_url_name, pk=pk)

    if already_decided:
        messages.error(request, already_decided_message)
        return redirect(already_decided_url_name, pk=pk)

    if decision == Approval.Decision.APPROVED:
        if level == Approval.Level.MENTOR:
            ct = application.student.class_teacher
            teacher_name = ct.get_full_name() if ct else 'Assigned Class Teacher'
            messages.success(
                request,
                f'Leave application #{pk} approved successfully and forwarded to Class Teacher ({teacher_name}).',
            )
        elif level == Approval.Level.CLASS_TEACHER:
            messages.success(
                request,
                f'Leave application #{pk} approved successfully and forwarded to the HOD dashboard.',
            )
        else:
            messages.success(
                request,
                f'Leave application #{pk} for student {application.student.roll_number} has been granted FINAL APPROVAL.',
            )
    else:
        if level == Approval.Level.HOD:
            messages.warning(
                request,
                f'Leave application #{pk} for student {application.student.roll_number} has been REJECTED at final stage.',
            )
        else:
            messages.warning(
                request,
                f'Leave application #{pk} has been rejected with official remarks saved.',
            )

    attempted, delivered, _ = _dispatch_leave_stage_notification(
        application,
        stage_level=level,
        decision=decision,
        remark=remark,
    )
    if attempted and not delivered:
        messages.info(
            request,
            'Decision saved. Email notification could not be delivered right now; all dashboards reflect the updated status.',
        )

    logger.info(
        "Recorded %s %s decision for LeaveApplication #%s by user %s",
        level, decision, pk, request.user.pk,
    )
    return redirect(success_redirect_name)


LEAVE_NAV_CONFIG = {
    'MENTOR': {
        'base_template': 'staff/mentor/base_mentor.html',
        'role_scope_label': 'Mentor Leave Management (Assigned Mentees)',
        'detail_url_name': 'staff:mentor_application_detail',
        'nav_urls': {
            'pending': 'staff:mentor_pending',
            'approved': 'staff:mentor_approved',
            'rejected': 'staff:mentor_rejected',
            'monthly': 'staff:mentor_monthly_report',
            'three_month': 'staff:mentor_three_month_report',
        },
        'approved_template': 'staff/mentor/approved_requests.html',
        'rejected_template': 'staff/mentor/rejected_requests.html',
    },
    'CLASS_TEACHER': {
        'base_template': 'staff/teacher/base_teacher.html',
        'role_scope_label': 'Class Teacher Leave Management (Assigned Class)',
        'detail_url_name': 'staff:teacher_application_detail',
        'nav_urls': {
            'pending': 'staff:teacher_pending',
            'approved': 'staff:teacher_approved',
            'rejected': 'staff:teacher_rejected',
            'monthly': 'staff:teacher_monthly_report',
            'three_month': 'staff:teacher_three_month_report',
        },
        'approved_template': 'staff/teacher/approved_requests.html',
        'rejected_template': 'staff/teacher/rejected_requests.html',
    },
    'HOD': {
        'base_template': 'staff/hod/base_hod.html',
        'role_scope_label': 'HOD Department Leave Management',
        'detail_url_name': 'staff:hod_application_detail',
        'nav_urls': {
            'pending': 'staff:hod_pending',
            'approved': 'staff:hod_approved',
            'rejected': 'staff:hod_rejected',
            'monthly': 'staff:hod_monthly_report',
            'three_month': 'staff:hod_three_month_report',
        },
        'approved_template': 'staff/hod/approved_requests.html',
        'rejected_template': 'staff/hod/rejected_requests.html',
    },
}


def _build_filter_querystring(request, allowed_keys):
    params = []
    for key in allowed_keys:
        val = (request.GET.get(key) or '').strip()
        if val:
            params.append((key, val))
    return urlencode(params)


def _render_approved_records(request, scope):
    cfg = LEAVE_NAV_CONFIG[scope]
    search_query = request.GET.get('q', '').strip()
    section_filter = request.GET.get('section', '').strip()
    result = get_filtered_leave_records(
        request.user,
        scope,
        'APPROVED',
        student_query=search_query,
        section_filter=section_filter,
        page_number=request.GET.get('page', 1),
        per_page=20,
    )
    context = {
        **result,
        'applications': [row.application for row in result['records']],
        'search_query': search_query,
        'section_filter': section_filter,
        'filter_querystring': _build_filter_querystring(request, ['q', 'section']),
        'page_heading': 'Approved Leave Records (Finalized)',
        'active_section': 'approved',
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
        'detail_url_name': cfg['detail_url_name'],
    }
    return render(request, cfg['approved_template'], context)


def _render_rejected_records(request, scope):
    cfg = LEAVE_NAV_CONFIG[scope]
    search_query = request.GET.get('q', '').strip()
    stage_filter = request.GET.get('stage', '').strip()
    result = get_filtered_leave_records(
        request.user,
        scope,
        'REJECTED',
        student_query=search_query,
        stage_filter=stage_filter,
        page_number=request.GET.get('page', 1),
        per_page=20,
    )
    context = {
        **result,
        'applications': [row.application for row in result['records']],
        'search_query': search_query,
        'stage_filter': stage_filter,
        'filter_querystring': _build_filter_querystring(request, ['q', 'stage']),
        'page_heading': 'Rejected Leave Records',
        'active_section': 'rejected',
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
        'detail_url_name': cfg['detail_url_name'],
    }
    return render(request, cfg['rejected_template'], context)


def _resolve_report_variant(scope: str, *, is_three_month: bool) -> str:
    if scope == 'MENTOR':
        return 'MENTOR_THREE_MONTH' if is_three_month else 'MENTOR_MONTHLY'
    if scope == 'CLASS_TEACHER':
        return 'CLASS_TEACHER_THREE_MONTH' if is_three_month else 'CLASS_TEACHER_MONTHLY'
    return 'HOD_THREE_MONTH' if is_three_month else 'HOD_MONTHLY'


def _resolve_report_heading(scope: str, *, is_three_month: bool, period_label: str) -> str:
    if is_three_month:
        if scope == 'HOD':
            return f'Department Consolidated Three-Month Leave Report ({period_label})'
        if scope == 'CLASS_TEACHER':
            return f'Class Three-Month Leave Report ({period_label})'
        return f'Three-Month Leave Report ({period_label})'
    if scope == 'HOD':
        return f'Department Consolidated Monthly Leave Report ({period_label})'
    if scope == 'CLASS_TEACHER':
        return f'Monthly Class Leave Report ({period_label})'
    return f'Monthly Leave Report ({period_label})'


def _export_report_response(request, report, scope: str, *, is_three_month: bool, period_label: str, filename_stem: str, export_fmt: str):
    dept_name = 'All Departments'
    sp = _get_mentor_profile(request.user)
    if request.GET.get('department') and report.get('departments'):
        for d in report['departments']:
            if str(d.pk) == str(request.GET.get('department')):
                dept_name = d.name
                break
    elif sp and sp.department:
        dept_name = sp.department.name

    variant = _resolve_report_variant(scope, is_three_month=is_three_month)
    prepared_by = request.user.get_full_name() or request.user.username

    if export_fmt in ('word', 'docx'):
        from leave_management.docx_reports import build_docx_http_response, build_leave_report_docx_bytes
        docx_bytes = build_leave_report_docx_bytes(
            report_data=report,
            variant=variant,
            prepared_by_name=prepared_by,
            department_name=dept_name,
            reporting_period_label=period_label,
        )
        return build_docx_http_response(docx_bytes, filename_stem=filename_stem)

    if export_fmt == 'pdf':
        from leave_management.docx_reports import build_leave_report_pdf_bytes, build_pdf_http_response
        pdf_bytes = build_leave_report_pdf_bytes(
            report_data=report,
            variant=variant,
            prepared_by_name=prepared_by,
            department_name=dept_name,
            reporting_period_label=period_label,
        )
        return build_pdf_http_response(pdf_bytes, filename_stem=filename_stem)

    title = _resolve_report_heading(scope, is_three_month=is_three_month, period_label=period_label)
    return export_leave_report_response(
        report,
        report_title=title,
        filename_stem=filename_stem,
        export_format=export_fmt,
    )


def _render_monthly_report(request, scope):
    cfg = LEAVE_NAV_CONFIG[scope]
    selected_month, selected_year = parse_month_year(request.GET.get('month'), request.GET.get('year'))
    start_d, end_d = get_month_bounds(selected_year, selected_month)
    months_meta = [{
        'year': selected_year,
        'month': selected_month,
        'label': start_d.strftime('%B %Y'),
        'short_label': start_d.strftime('%b %Y'),
        'start_date': start_d,
        'end_date': end_d,
    }]

    status_filter = request.GET.get('status', '').strip()
    category_filter = request.GET.get('category', 'ALL').strip().upper()
    section_filter = request.GET.get('section', '').strip()
    sort_by = request.GET.get('sort', 'newest').strip()
    student_query = request.GET.get('q', '').strip()
    department_id = request.GET.get('department', '').strip()
    export_fmt = request.GET.get('export', '').strip().lower()

    report = build_period_leave_report(
        request.user,
        scope,
        months_meta=months_meta,
        student_query=student_query,
        status_filter=status_filter,
        category_filter=category_filter,
        section_filter=section_filter,
        sort_by=sort_by,
        department_id=department_id,
        page_number=request.GET.get('page', 1),
        per_page=20,
        paginate=not bool(export_fmt),
    )
    month_label = start_d.strftime('%B %Y')

    if export_fmt in ('word', 'docx', 'pdf', 'csv', 'excel', 'xls', 'xlsx'):
        filename_stem = f"leave_monthly_report_{scope.lower()}_{selected_year}_{selected_month:02d}"
        return _export_report_response(
            request,
            report,
            scope,
            is_three_month=False,
            period_label=month_label,
            filename_stem=filename_stem,
            export_fmt=export_fmt,
        )

    from leave_management.charts import build_report_charts
    charts = build_report_charts(report, is_three_month=False)
    latest_submission = None
    version_history = []
    submit_url_name = ''
    if scope in ('MENTOR', 'CLASS_TEACHER'):
        latest_submission, version_history = get_staff_report_submission_history(
            request.user,
            scope,
            selected_year,
            selected_month,
            MonthlyLeaveReportSubmission.ReportScope.MONTHLY,
        )
        submit_url_name = (
            'staff:mentor_monthly_report_submit'
            if scope == 'MENTOR'
            else 'staff:teacher_monthly_report_submit'
        )

    context = {
        'base_template': cfg['base_template'],
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
        'scope_code': scope,
        'detail_url_name': cfg['detail_url_name'],
        'report': report,
        'charts': charts,
        'latest_submission': latest_submission,
        'version_history': version_history,
        'submit_url_name': submit_url_name,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'selected_month_label': month_label,
        'status_filter': status_filter,
        'category_filter': category_filter,
        'section_filter': section_filter,
        'sort_by': sort_by,
        'student_query': student_query,
        'department_id': department_id,
        'filter_querystring': _build_filter_querystring(
            request, ['month', 'year', 'status', 'category', 'section', 'sort', 'q', 'department']
        ),
        'page_heading': _resolve_report_heading(scope, is_three_month=False, period_label=month_label),
        'active_section': 'monthly_report',
    }
    return render(request, 'staff/leave_records/monthly_report.html', context)


def _render_three_month_report(request, scope):
    cfg = LEAVE_NAV_CONFIG[scope]
    today = timezone.localdate()
    default_m0 = (today.month - 1) - 2
    default_year = today.year + (default_m0 // 12)
    default_month = (default_m0 % 12) + 1
    default_start = get_month_bounds(default_year, default_month)[0]

    selected_month, selected_year = parse_month_year(
        request.GET.get('month'),
        request.GET.get('year'),
        default_date=default_start,
    )
    months_meta = get_three_month_sequence(selected_year, selected_month)
    range_label = f"{months_meta[0]['label']} to {months_meta[-1]['label']}"

    status_filter = request.GET.get('status', '').strip()
    category_filter = request.GET.get('category', 'ALL').strip().upper()
    section_filter = request.GET.get('section', '').strip()
    sort_by = request.GET.get('sort', 'newest').strip()
    student_query = request.GET.get('q', '').strip()
    department_id = request.GET.get('department', '').strip()
    export_fmt = request.GET.get('export', '').strip().lower()

    report = build_period_leave_report(
        request.user,
        scope,
        months_meta=months_meta,
        student_query=student_query,
        status_filter=status_filter,
        category_filter=category_filter,
        section_filter=section_filter,
        sort_by=sort_by,
        department_id=department_id,
        page_number=request.GET.get('page', 1),
        per_page=20,
        paginate=not bool(export_fmt),
    )

    if export_fmt in ('word', 'docx', 'pdf', 'csv', 'excel', 'xls', 'xlsx'):
        end_m = months_meta[-1]
        filename_stem = (
            f"leave_3month_report_{scope.lower()}_"
            f"{selected_year}_{selected_month:02d}_to_{end_m['year']}_{end_m['month']:02d}"
        )
        return _export_report_response(
            request,
            report,
            scope,
            is_three_month=True,
            period_label=range_label,
            filename_stem=filename_stem,
            export_fmt=export_fmt,
        )

    from leave_management.charts import build_report_charts
    charts = build_report_charts(report, is_three_month=True)
    latest_submission = None
    version_history = []
    submit_url_name = ''
    if scope in ('MENTOR', 'CLASS_TEACHER'):
        latest_submission, version_history = get_staff_report_submission_history(
            request.user,
            scope,
            selected_year,
            selected_month,
            MonthlyLeaveReportSubmission.ReportScope.THREE_MONTH,
        )
        submit_url_name = (
            'staff:mentor_three_month_report_submit'
            if scope == 'MENTOR'
            else 'staff:teacher_three_month_report_submit'
        )

    context = {
        'base_template': cfg['base_template'],
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
        'scope_code': scope,
        'detail_url_name': cfg['detail_url_name'],
        'report': report,
        'charts': charts,
        'latest_submission': latest_submission,
        'version_history': version_history,
        'submit_url_name': submit_url_name,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'range_label': range_label,
        'status_filter': status_filter,
        'category_filter': category_filter,
        'section_filter': section_filter,
        'sort_by': sort_by,
        'student_query': student_query,
        'department_id': department_id,
        'filter_querystring': _build_filter_querystring(
            request, ['month', 'year', 'status', 'category', 'section', 'sort', 'q', 'department']
        ),
        'page_heading': _resolve_report_heading(scope, is_three_month=True, period_label=range_label),
        'active_section': 'three_month_report',
    }
    return render(request, 'staff/leave_records/three_month_report.html', context)


def _handle_staff_report_submission(request, scope: str, *, is_three_month: bool = False):
    """Generates versioned .docx institutional report and optionally submits/resubmits it to HOD."""
    selected_month, selected_year = parse_month_year(request.POST.get('month'), request.POST.get('year'))
    action = (request.POST.get('action') or 'generate').strip().lower()
    if action not in ('generate', 'submit'):
        action = 'generate'
    staff_remarks = (request.POST.get('staff_remarks') or '').strip()

    if is_three_month:
        months_meta = get_three_month_sequence(selected_year, selected_month)
        period_label = f"{months_meta[0]['label']} to {months_meta[-1]['label']}"
        report_scope = MonthlyLeaveReportSubmission.ReportScope.THREE_MONTH
        redirect_name = 'staff:mentor_three_month_report' if scope == 'MENTOR' else 'staff:teacher_three_month_report'
    else:
        start_d, end_d = get_month_bounds(selected_year, selected_month)
        months_meta = [{
            'year': selected_year,
            'month': selected_month,
            'label': start_d.strftime('%B %Y'),
            'short_label': start_d.strftime('%b %Y'),
            'start_date': start_d,
            'end_date': end_d,
        }]
        period_label = start_d.strftime('%B %Y')
        report_scope = MonthlyLeaveReportSubmission.ReportScope.MONTHLY
        redirect_name = 'staff:mentor_monthly_report' if scope == 'MENTOR' else 'staff:teacher_monthly_report'

    report = build_period_leave_report(
        request.user,
        scope,
        months_meta=months_meta,
        paginate=False,
    )
    sp = _get_mentor_profile(request.user)
    dept_name = sp.department.name if sp and sp.department else 'ASM Institution'
    prepared_by = request.user.get_full_name() or request.user.username

    latest_prev, _ = get_staff_report_submission_history(
        request.user, scope, selected_year, selected_month, report_scope
    )
    submitted_statuses = {
        MonthlyLeaveReportSubmission.SubmissionStatus.SUBMITTED,
        MonthlyLeaveReportSubmission.SubmissionStatus.RECEIVED,
        MonthlyLeaveReportSubmission.SubmissionStatus.REVIEWED,
        MonthlyLeaveReportSubmission.SubmissionStatus.REVISION_REQUESTED,
        MonthlyLeaveReportSubmission.SubmissionStatus.RESUBMITTED,
    }
    if latest_prev and latest_prev.status not in submitted_statuses:
        next_ver = latest_prev.version
    elif latest_prev:
        next_ver = latest_prev.version + 1
    else:
        next_ver = 1

    from leave_management.docx_reports import build_leave_report_docx_bytes
    scope_tag = '3month' if is_three_month else 'monthly'
    ver_label = f"Version {next_ver} ({'Submitted' if action == 'submit' else 'Generated Draft'})"
    docx_bytes = build_leave_report_docx_bytes(
        report_data=report,
        variant=_resolve_report_variant(scope, is_three_month=is_three_month),
        prepared_by_name=prepared_by,
        department_name=dept_name,
        reporting_period_label=period_label,
        version_label=ver_label,
        staff_remarks=staff_remarks,
    )
    filename = f"leave_{scope_tag}_{scope.lower()}_{request.user.username}_{selected_year}_{selected_month:02d}_v{next_ver}.docx"

    sub = save_staff_monthly_report_submission(
        user=request.user,
        staff_role=scope,
        year=selected_year,
        month=selected_month,
        report_scope=report_scope,
        action=action,
        staff_remarks=staff_remarks,
        docx_bytes=docx_bytes,
        filename=filename,
        report_data=report,
    )

    if action == 'submit':
        messages.success(
            request,
            f"Report v{sub.version} for {period_label} submitted successfully to HOD ({sub.get_status_display()})."
        )
    else:
        messages.success(
            request,
            f"Word report (.docx) v{sub.version} generated for {period_label}. You can review/download it or click Submit Report to HOD."
        )

    from django.urls import reverse
    return redirect(f"{reverse(redirect_name)}?month={selected_month}&year={selected_year}#submit-hod")


# ---------------------------------------------------------------------------
# 1. Mentor Overview
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_overview(request):
    """
    Section 1: Mentor Dashboard Overview.
    Displays metrics for assigned students, pending review counts, and recent requests.
    """
    staff_profile = _get_mentor_profile(request.user)
    applications = LeaveApplication.objects.filter(student__mentor=request.user)

    app_stats = applications.aggregate(
        pending_count=Count('id', filter=Q(status=LeaveApplication.Status.PENDING_MENTOR), distinct=True),
        approved_count=Count('id', filter=Q(status=LeaveApplication.Status.APPROVED), distinct=True),
        rejected_count=Count('id', filter=Q(status=LeaveApplication.Status.REJECTED), distinct=True),
    )
    pending_count = app_stats['pending_count'] or 0
    approved_count = app_stats['approved_count'] or 0
    rejected_count = app_stats['rejected_count'] or 0
    students_count = StudentProfile.objects.filter(mentor=request.user).count()

    recent_pending = list(
        applications.filter(status=LeaveApplication.Status.PENDING_MENTOR)
        .select_related('student__user', 'student__department')
        .prefetch_related('documents')
        .order_by('-created_at')[:5]
    )

    context = {
        'staff_profile': staff_profile,
        'pending_count': pending_count,
        'approved_count': approved_count,
        'rejected_count': rejected_count,
        'students_count': students_count,
        'mentored_students_count': students_count,
        'pending_mentor_count': pending_count,
        'recent_pending': recent_pending,
        'active_section': 'overview',
    }
    return render(request, 'staff/mentor/overview.html', context)


# ---------------------------------------------------------------------------
# 2. Pending Requests
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_pending_requests(request):
    """
    Section 2: Pending leave requests awaiting Stage 1 (Mentor) decision.
    Strictly limited to students assigned to this mentor.
    """
    applications = LeaveApplication.objects.filter(
        student__mentor=request.user,
        status=LeaveApplication.Status.PENDING_MENTOR,
    ).select_related('student__user', 'student__department').prefetch_related('documents').order_by('-created_at')

    cfg = LEAVE_NAV_CONFIG['MENTOR']
    context = {
        'applications': applications,
        'total_count': applications.count(),
        'page_heading': 'Pending Leave Applications (Stage 1: Mentor)',
        'active_section': 'pending',
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
    }
    return render(request, 'staff/mentor/pending_requests.html', context)


# ---------------------------------------------------------------------------
# 3. Approved Leave Records (Mentor)
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_approved_requests(request):
    """
    Section 3: Final APPROVED leave applications belonging to assigned mentored students.
    """
    return _render_approved_records(request, 'MENTOR')


# ---------------------------------------------------------------------------
# 4. Rejected Leave Records (Mentor)
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_rejected_requests(request):
    """
    Section 4: Final REJECTED leave applications belonging to assigned mentored students.
    """
    return _render_rejected_records(request, 'MENTOR')


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_monthly_report(request):
    """Mentor Monthly Leave Report scoped strictly to assigned mentored students."""
    return _render_monthly_report(request, 'MENTOR')


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
@require_POST
def mentor_monthly_report_submit(request):
    """Generate Word report draft or Submit/Resubmit Mentor Monthly Report to HOD."""
    return _handle_staff_report_submission(request, 'MENTOR', is_three_month=False)


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_three_month_report(request):
    """Mentor Three-Month Leave Report scoped strictly to assigned mentored students."""
    return _render_three_month_report(request, 'MENTOR')


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
@require_POST
def mentor_three_month_report_submit(request):
    """Generate/Submit Mentor Three-Month Leave Report version."""
    return _handle_staff_report_submission(request, 'MENTOR', is_three_month=True)


# ---------------------------------------------------------------------------
# 5. Student Profiles
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_student_profiles(request):
    """
    Section 5: Complete list of all students assigned to this mentor.
    """
    students = list(
        StudentProfile.objects.filter(mentor=request.user)
        .select_related('user', 'department', 'class_teacher')
        .annotate(leave_count=Count('leave_applications'))
        .order_by('roll_number')
    )

    context = {
        'students': students,
        'total_count': len(students),
        'page_heading': 'My Mentored Students',
        'active_section': 'students',
    }
    return render(request, 'staff/mentor/student_profiles.html', context)


# ---------------------------------------------------------------------------
# Student Detail View (from Student Profiles list)
# ---------------------------------------------------------------------------

def _handle_mentoring_post(request, student_profile, is_hod_or_admin=False):
    """
    Shared handler for authorized staff updating MentoringRecord,
    AcademicPerformanceRecord, or MentoringMeetingLog for a student.
    Returns (handled: bool, mentoring_form, academic_form, meeting_form).
    """
    mentoring_record, _ = MentoringRecord.objects.get_or_create(student=student_profile)
    action = request.POST.get('mentoring_action', '')

    if request.method == 'POST' and action == 'save_mentoring':
        mentoring_form = MentoringRecordForm(
            request.POST,
            instance=mentoring_record,
            is_hod_or_admin=is_hod_or_admin,
        )
        academic_form = AcademicPerformanceForm()
        meeting_form = MentoringMeetingLogForm()
        if mentoring_form.is_valid():
            rec = mentoring_form.save(commit=False)
            rec.student = student_profile
            rec.updated_by = request.user
            rec.save()
            messages.success(request, 'Mentoring summary & observations saved successfully.')
            return True, mentoring_form, academic_form, meeting_form
        messages.error(request, 'Please correct the errors in the Mentoring Record form.')
        return False, mentoring_form, academic_form, meeting_form

    if request.method == 'POST' and action == 'add_academic':
        mentoring_form = MentoringRecordForm(instance=mentoring_record, is_hod_or_admin=is_hod_or_admin)
        academic_form = AcademicPerformanceForm(request.POST)
        meeting_form = MentoringMeetingLogForm()
        if academic_form.is_valid():
            cd = academic_form.cleaned_data
            AcademicPerformanceRecord.objects.update_or_create(
                student=student_profile,
                semester=cd['semester'],
                defaults={
                    'sgpa': cd.get('sgpa'),
                    'cgpa': cd.get('cgpa'),
                    'backlogs_atkt': cd.get('backlogs_atkt') or 0,
                    'attendance_percentage': cd.get('attendance_percentage'),
                    'remarks': cd.get('remarks', ''),
                    'updated_by': request.user,
                },
            )
            messages.success(request, f"Academic performance record for {cd['semester']} saved.")
            return True, mentoring_form, academic_form, meeting_form
        messages.error(request, 'Please correct the errors in the Academic Performance form.')
        return False, mentoring_form, academic_form, meeting_form

    if request.method == 'POST' and action == 'add_meeting':
        mentoring_form = MentoringRecordForm(instance=mentoring_record, is_hod_or_admin=is_hod_or_admin)
        academic_form = AcademicPerformanceForm()
        meeting_form = MentoringMeetingLogForm(request.POST)
        if meeting_form.is_valid():
            log = meeting_form.save(commit=False)
            log.student = student_profile
            log.mentor = request.user
            log.save()
            messages.success(request, 'Mentoring meeting log added successfully.')
            return True, mentoring_form, academic_form, meeting_form
        messages.error(request, 'Please correct the errors in the Mentoring Meeting Log form.')
        return False, mentoring_form, academic_form, meeting_form

    return (
        False,
        MentoringRecordForm(instance=mentoring_record, is_hod_or_admin=is_hod_or_admin),
        AcademicPerformanceForm(),
        MentoringMeetingLogForm(),
    )


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_student_detail(request, pk):
    """
    Detailed academic, full My Profile, mentoring record, performance, and meeting logs
    of an assigned student. Strict object-level access control.
    """
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related('user', 'department', 'mentor', 'class_teacher'),
        pk=pk,
    )

    if student_profile.mentor != request.user:
        raise PermissionDenied("Access denied. You are not the assigned Mentor for this student.")

    handled, mentoring_form, academic_form, meeting_form = _handle_mentoring_post(
        request,
        student_profile,
        is_hod_or_admin=False,
    )
    if handled:
        return redirect('staff:mentor_student_detail', pk=student_profile.pk)

    applications = student_profile.leave_applications.order_by('-created_at')
    completion_summary = calculate_student_profile_completion(student_profile)
    academic_performances = student_profile.academic_performances.all()
    meeting_logs = student_profile.meeting_logs.select_related('mentor').all()

    context = {
        'student_profile': student_profile,
        'applications': applications,
        'completion_summary': completion_summary,
        'mentoring_record': getattr(student_profile, 'mentoring_record', None),
        'academic_performances': academic_performances,
        'meeting_logs': meeting_logs,
        'mentoring_form': mentoring_form,
        'academic_form': academic_form,
        'meeting_form': meeting_form,
        'active_section': 'students',
    }
    return render(request, 'staff/mentor/student_detail.html', context)


# ---------------------------------------------------------------------------
# Application Review & Decision Processing (Approve / Reject)
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_application_detail(request, pk):
    """
    Detailed review page for a specific leave application.
    Displays:
    - Complete student profile
    - Complete original leave application & dates
    - All attached proof documents
    - Review action form (Approve / Reject with remarks)

    Security:
    - Only the assigned Mentor can view or decide on this application.
    - Prevents duplicate decisions.
    - Uses database transactions.
    """
    application = get_object_or_404(
        LeaveApplication.objects.select_related(
            'student__user',
            'student__department',
            'student__class_teacher',
        ).prefetch_related('documents', 'approvals__authority'),
        pk=pk
    )

    # Security: Only assigned mentor can access
    if application.student.mentor != request.user:
        raise PermissionDenied("Access denied. You are not the assigned Mentor for this student.")

    approvals = application.approvals.order_by('decision_date')
    documents = application.documents.all()
    mentor_approval = approvals.filter(level=Approval.Level.MENTOR).first()
    teacher_approval = approvals.filter(level=Approval.Level.CLASS_TEACHER).first()
    hod_approval = approvals.filter(level=Approval.Level.HOD).first()

    form = MentorReviewForm(request.POST or None)

    if request.method == 'POST':
        # Check if already reviewed at Mentor level
        if mentor_approval or application.status != LeaveApplication.Status.PENDING_MENTOR:
            messages.error(request, 'This leave application has already been reviewed at the Mentor stage.')
            return redirect('staff:mentor_application_detail', pk=pk)

        if form.is_valid():
            decision = form.cleaned_data['decision']
            remark = form.cleaned_data.get('remark', '').strip()
            return _execute_leave_stage_decision(
                request,
                application,
                level=Approval.Level.MENTOR,
                expected_status=LeaveApplication.Status.PENDING_MENTOR,
                approved_next_status=LeaveApplication.Status.PENDING_TEACHER,
                rejection_stage='MENTOR',
                decision=decision,
                remark=remark,
                already_decided_url_name='staff:mentor_application_detail',
                success_redirect_name='staff:mentor_pending',
                already_decided_message='This leave application has already been reviewed at the Mentor stage.',
            )

    context = {
        'application': application,
        'student': application.student,
        'approvals': approvals,
        'documents': documents,
        'mentor_approval': mentor_approval,
        'teacher_approval': teacher_approval,
        'hod_approval': hod_approval,
        'calendar_breakdown': inspect_date_range_calendar(
            application.from_date,
            application.to_date,
            department=application.student.department,
        ),
        'form': form,
        'is_pending_mentor': application.status == LeaveApplication.Status.PENDING_MENTOR and not mentor_approval,
        'active_section': 'pending',
    }
    return render(request, 'staff/mentor/application_detail.html', context)


# ---------------------------------------------------------------------------
# Protected Document Download
# ---------------------------------------------------------------------------

@login_required
def download_document(request, pk):
    """
    Secure document download endpoint ensuring private files cannot be accessed
    by unauthorized parties.
    """
    document = get_object_or_404(LeaveDocument, pk=pk)
    student_profile = document.application.student

    # Verify authorization
    is_authorized = False
    if request.user.role == User.Role.STUDENT and student_profile.user == request.user:
        is_authorized = True
    elif request.user.role in [User.Role.MENTOR, User.Role.CLASS_TEACHER] and (
        student_profile.mentor == request.user or student_profile.class_teacher == request.user
    ):
        is_authorized = True
    elif request.user.role == User.Role.HOD:
        is_authorized = True

    if not is_authorized:
        return HttpResponseForbidden('You do not have permission to view or download this document.')

    return build_protected_file_response(
        document.file,
        default_mime='application/octet-stream',
        not_found_message='The requested file was not found on the server.',
        as_attachment=False,
        filename=document.file_name or os.path.basename(document.file.name or ''),
    )


# ---------------------------------------------------------------------------
# Class Teacher Dashboard Views (Stage 2 Review Authority)
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_overview(request):
    """
    Class Teacher Section 1: Overview & Summary Metrics.
    Displays metrics for assigned students in their class, pending Stage 2 reviews,
    and recent mentor-approved leave requests.
    """
    staff_profile = _get_mentor_profile(request.user)
    applications = LeaveApplication.objects.filter(student__class_teacher=request.user)

    app_stats = applications.aggregate(
        pending_count=Count('id', filter=Q(status=LeaveApplication.Status.PENDING_TEACHER), distinct=True),
        approved_count=Count('id', filter=Q(status=LeaveApplication.Status.APPROVED), distinct=True),
        rejected_count=Count('id', filter=Q(status=LeaveApplication.Status.REJECTED), distinct=True),
    )
    pending_count = app_stats['pending_count'] or 0
    approved_count = app_stats['approved_count'] or 0
    rejected_count = app_stats['rejected_count'] or 0

    role_counts = StudentProfile.objects.aggregate(
        students_count=Count('id', filter=Q(class_teacher=request.user)),
        mentored_students_count=Count('id', filter=Q(mentor=request.user)),
    )
    students_count = role_counts['students_count'] or 0
    mentored_students_count = role_counts['mentored_students_count'] or 0

    recent_pending = list(
        applications.filter(status=LeaveApplication.Status.PENDING_TEACHER)
        .select_related('student__user', 'student__department', 'student__mentor')
        .prefetch_related('documents', 'approvals__authority')
        .order_by('-created_at')[:5]
    )

    pending_mentor_count = LeaveApplication.objects.filter(
        student__mentor=request.user,
        status=LeaveApplication.Status.PENDING_MENTOR,
    ).count()

    context = {
        'staff_profile': staff_profile,
        'pending_count': pending_count,
        'approved_count': approved_count,
        'rejected_count': rejected_count,
        'students_count': students_count,
        'mentored_students_count': mentored_students_count,
        'pending_mentor_count': pending_mentor_count,
        'recent_pending': recent_pending,
        'active_section': 'overview',
    }
    return render(request, 'staff/teacher/overview.html', context)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_pending_requests(request):
    """
    Class Teacher Section 2: Pending requests.
    The Class Teacher must see ONLY applications assigned to them AND approved by the Mentor (status=PENDING_TEACHER).
    """
    applications = LeaveApplication.objects.filter(
        student__class_teacher=request.user,
        status=LeaveApplication.Status.PENDING_TEACHER,
    ).select_related(
        'student__user', 'student__department', 'student__mentor'
    ).prefetch_related('documents', 'approvals__authority').order_by('-created_at')

    cfg = LEAVE_NAV_CONFIG['CLASS_TEACHER']
    context = {
        'applications': applications,
        'total_count': applications.count(),
        'page_heading': 'Pending Leave Applications (Mentor Approved)',
        'active_section': 'pending',
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
    }
    return render(request, 'staff/teacher/pending_requests.html', context)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_approved_requests(request):
    """
    Class Teacher Section 3: Final APPROVED leave records belonging to assigned students.
    """
    return _render_approved_records(request, 'CLASS_TEACHER')


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_rejected_requests(request):
    """
    Class Teacher Section 4: Final REJECTED leave records belonging to assigned students.
    """
    return _render_rejected_records(request, 'CLASS_TEACHER')


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_monthly_report(request):
    """Class Teacher Monthly Leave Report scoped strictly to assigned students."""
    return _render_monthly_report(request, 'CLASS_TEACHER')


@login_required
@role_required(User.Role.CLASS_TEACHER)
@require_POST
def teacher_monthly_report_submit(request):
    """Generate Word report draft or Submit/Resubmit Class Teacher Monthly Report to HOD."""
    return _handle_staff_report_submission(request, 'CLASS_TEACHER', is_three_month=False)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_three_month_report(request):
    """Class Teacher Three-Month Leave Report scoped strictly to assigned students."""
    return _render_three_month_report(request, 'CLASS_TEACHER')


@login_required
@role_required(User.Role.CLASS_TEACHER)
@require_POST
def teacher_three_month_report_submit(request):
    """Generate/Submit Class Teacher Three-Month Leave Report version."""
    return _handle_staff_report_submission(request, 'CLASS_TEACHER', is_three_month=True)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_student_profiles(request):
    """
    Class Teacher Section 5: Student Roster for this Class Teacher's assigned section/class.
    """
    students = list(
        StudentProfile.objects.filter(class_teacher=request.user)
        .select_related('user', 'department', 'mentor')
        .annotate(leave_count=Count('leave_applications'))
        .order_by('roll_number')
    )

    context = {
        'students': students,
        'total_count': len(students),
        'page_heading': 'Class Student Roster',
        'active_section': 'students',
    }
    return render(request, 'staff/teacher/student_profiles.html', context)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_student_detail(request, pk):
    """
    Detailed academic profile of an assigned student.
    Strict object-level access control enforced: must be assigned to this Class Teacher.
    """
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related('user', 'department', 'mentor'),
        pk=pk
    )

    if student_profile.class_teacher != request.user:
        raise PermissionDenied("Access denied. You are not the assigned Class Teacher for this student.")

    applications = student_profile.leave_applications.order_by('-created_at')

    context = {
        'student_profile': student_profile,
        'applications': applications,
        'active_section': 'students',
    }
    return render(request, 'staff/teacher/student_detail.html', context)


@login_required
@role_required(User.Role.CLASS_TEACHER)
def teacher_application_detail(request, pk):
    """
    Class Teacher Application Review Interface.
    Shows:
    - Complete student profile (Name, Roll, Section, WhatsApp, Attendance % with <75% warning).
    - Complete original leave application (dates, duration, leave type, reason).
    - Attached proof documents with secure download options.
    - Mentor's decision and Mentor's remarks (from Stage 1 review).
    - Submission date and application status.
    - Class Teacher remarks and action buttons (Approve / Reject).

    Security:
    - Never permit the Class Teacher to approve or access an application that is still pending Mentor approval.
    - Only the assigned Class Teacher can access or decide on this application.
    - Prevent duplicate decisions.
    - Database transactions (transaction.atomic).
    """
    application = get_object_or_404(
        LeaveApplication.objects.select_related(
            'student__user',
            'student__department',
            'student__mentor',
            'student__class_teacher',
        ).prefetch_related('documents', 'approvals__authority'),
        pk=pk
    )

    # 1. Security: Only assigned Class Teacher can access
    if application.student.class_teacher != request.user:
        raise PermissionDenied("Access denied. You are not the assigned Class Teacher for this student.")

    # 2. Security: Never permit Class Teacher to approve/access an application still pending Mentor approval
    if application.status == LeaveApplication.Status.PENDING_MENTOR:
        raise PermissionDenied("Access denied. This leave application is still pending Mentor approval and cannot be reviewed by the Class Teacher.")

    approvals = application.approvals.order_by('decision_date')
    documents = application.documents.all()
    mentor_approval = approvals.filter(level=Approval.Level.MENTOR).first()
    teacher_approval = approvals.filter(level=Approval.Level.CLASS_TEACHER).first()
    hod_approval = approvals.filter(level=Approval.Level.HOD).first()

    form = ClassTeacherReviewForm(request.POST or None)

    if request.method == 'POST':
        # Guard: Must be strictly in PENDING_TEACHER state
        if teacher_approval or application.status != LeaveApplication.Status.PENDING_TEACHER:
            messages.error(request, 'This leave application is not awaiting Class Teacher review or has already been decided.')
            return redirect('staff:teacher_application_detail', pk=pk)

        if form.is_valid():
            decision = form.cleaned_data['decision']
            remark = form.cleaned_data.get('remark', '').strip()
            return _execute_leave_stage_decision(
                request,
                application,
                level=Approval.Level.CLASS_TEACHER,
                expected_status=LeaveApplication.Status.PENDING_TEACHER,
                approved_next_status=LeaveApplication.Status.PENDING_HOD,
                rejection_stage='CLASS_TEACHER',
                decision=decision,
                remark=remark,
                already_decided_url_name='staff:teacher_application_detail',
                success_redirect_name='staff:teacher_pending',
                already_decided_message='This leave application is not awaiting Class Teacher review or has already been decided.',
            )

    context = {
        'application': application,
        'student': application.student,
        'approvals': approvals,
        'documents': documents,
        'mentor_approval': mentor_approval,
        'teacher_approval': teacher_approval,
        'hod_approval': hod_approval,
        'calendar_breakdown': inspect_date_range_calendar(
            application.from_date,
            application.to_date,
            department=application.student.department,
        ),
        'form': form,
        'is_pending_teacher': application.status == LeaveApplication.Status.PENDING_TEACHER and not teacher_approval,
        'active_section': 'pending',
    }
    return render(request, 'staff/teacher/application_detail.html', context)


# ===========================================================================
# Head of Department (HOD) Dashboard Views (Final Authority & Administration)
# ===========================================================================

@login_required
@role_required(User.Role.HOD)
def hod_overview(request):
    """
    HOD Section 1: Overview & Executive Summary.
    Displays metrics across the department:
    - Pending final approvals (status=PENDING_HOD)
    - Total approved leaves
    - Total rejected leaves
    - Total students enrolled
    - Total faculty staff
    - Upcoming calendar events
    - Quick action table for recent PENDING_HOD requests
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    # Base querysets (scoped to department if present, or all)
    app_qs = LeaveApplication.objects.all()
    if dept and not request.user.is_superuser:
        app_qs = app_qs.filter(student__department=dept)

    app_stats = app_qs.aggregate(
        pending_final_count=Count('id', filter=Q(status=LeaveApplication.Status.PENDING_HOD)),
        approved_count=Count('id', filter=Q(status=LeaveApplication.Status.APPROVED)),
        rejected_count=Count('id', filter=Q(status=LeaveApplication.Status.REJECTED)),
    )
    pending_final_count = app_stats['pending_final_count'] or 0
    approved_count = app_stats['approved_count'] or 0
    rejected_count = app_stats['rejected_count'] or 0

    student_qs = StudentProfile.objects.all()
    if dept and not request.user.is_superuser:
        student_qs = student_qs.filter(department=dept)
    total_students = student_qs.count()

    staff_qs = User.objects.filter(role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER])
    if dept and not request.user.is_superuser:
        staff_qs = staff_qs.filter(staff_profile__department=dept)
    total_staff = staff_qs.count()

    # Official declared holidays count (cached under calendar cache version)
    from django.core.cache import cache as _staff_cache
    from calendar_management.models import get_calendar_cache_version
    _cal_ver = get_calendar_cache_version()
    _cal_dept = dept if not request.user.is_superuser else None
    _cal_cnt_key = f"hod_cal_cnt:{_cal_ver}:{getattr(_cal_dept, 'pk', None) or 'all'}"
    calendar_events_count = _staff_cache.get(_cal_cnt_key)
    if calendar_events_count is None:
        calendar_events_count = get_holidays_queryset(_cal_dept).count()
        _staff_cache.set(_cal_cnt_key, calendar_events_count, timeout=300)

    # Pending staff registration approvals
    staff_req_qs = StaffRegistrationRequest.objects.filter(
        status=StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
    )
    if dept and not request.user.is_superuser:
        staff_req_qs = staff_req_qs.filter(department=dept)
    pending_staff_requests_count = staff_req_qs.count()

    # Recent pending final reviews
    recent_pending = app_qs.filter(
        status=LeaveApplication.Status.PENDING_HOD
    ).select_related(
        'student__user', 'student__department', 'student__mentor', 'student__class_teacher'
    ).prefetch_related('documents', 'approvals__authority').order_by('-created_at')[:6]

    context = {
        'staff_profile': staff_profile,
        'department': dept,
        'pending_final_count': pending_final_count,
        'approved_count': approved_count,
        'rejected_count': rejected_count,
        'total_students': total_students,
        'total_staff': total_staff,
        'calendar_events_count': calendar_events_count,
        'pending_staff_requests_count': pending_staff_requests_count,
        'recent_pending': recent_pending,
        'active_section': 'overview',
    }
    return render(request, 'staff/hod/overview.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_pending_requests(request):
    """
    HOD Section 2: Pending Final Approvals.
    Strictly applications with status = PENDING_HOD.
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    applications = LeaveApplication.objects.filter(
        status=LeaveApplication.Status.PENDING_HOD
    )
    if dept:
        applications = applications.filter(student__department=dept)

    search_query = request.GET.get('q', '').strip()
    if search_query:
        applications = applications.filter(
            Q(student__roll_number__icontains=search_query) |
            Q(student__user__first_name__icontains=search_query) |
            Q(student__user__last_name__icontains=search_query)
        )

    section_filter = request.GET.get('section', '').strip()
    if section_filter:
        applications = applications.filter(student__section__iexact=section_filter)

    applications = applications.select_related(
        'student__user', 'student__department', 'student__mentor', 'student__class_teacher'
    ).prefetch_related('documents', 'approvals__authority').order_by('-created_at')

    cfg = LEAVE_NAV_CONFIG['HOD']
    context = {
        'applications': applications,
        'total_count': applications.count(),
        'search_query': search_query,
        'section_filter': section_filter,
        'page_heading': 'Pending Final Approvals (Stage 3)',
        'active_section': 'pending',
        'nav_urls': cfg['nav_urls'],
        'role_scope_label': cfg['role_scope_label'],
    }
    return render(request, 'staff/hod/pending_requests.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_approved_requests(request):
    """
    HOD Section 3: Final APPROVED departmental leave records.
    """
    return _render_approved_records(request, 'HOD')


@login_required
@role_required(User.Role.HOD)
def hod_rejected_requests(request):
    """
    HOD Section 4: Final REJECTED departmental leave records (all rejection stages).
    """
    return _render_rejected_records(request, 'HOD')


@login_required
@role_required(User.Role.HOD)
def hod_monthly_report(request):
    """HOD Monthly Leave Report scoped to authorized departmental leave records."""
    return _render_monthly_report(request, 'HOD')


@login_required
@role_required(User.Role.HOD)
def hod_three_month_report(request):
    """HOD Three-Month Leave Report scoped to authorized departmental leave records."""
    return _render_three_month_report(request, 'HOD')


@login_required
@role_required(User.Role.HOD)
def hod_application_detail(request, pk):
    """
    HOD Application Review Interface (Stage 3 Final Authority).
    Shows:
    - Complete student profile (Name, Roll, Batch, Section, WhatsApp, Attendance % with <75% warning).
    - Complete original leave application (dates, duration, leave type, session, reason).
    - Attached proof documents with secure download options.
    - Stage 1 Mentor approval & remarks.
    - Stage 2 Class Teacher approval & remarks.
    - Total leave duration and historical leave records.
    - HOD decision form (Final Approve / Final Reject with remarks).

    Actions:
    - Final Approve: status -> APPROVED, save HOD approval record, notify student.
    - Final Reject: status -> REJECTED, rejection_stage='HOD', save HOD rejection record, notify student.
    """
    application = get_object_or_404(
        LeaveApplication.objects.select_related(
            'student__user',
            'student__department',
            'student__mentor',
            'student__class_teacher',
        ).prefetch_related('documents', 'approvals__authority'),
        pk=pk
    )
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and application.student.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only inspect leave applications from your assigned department.')

    approvals = application.approvals.order_by('decision_date')
    documents = application.documents.all()
    mentor_approval = approvals.filter(level=Approval.Level.MENTOR).first()
    teacher_approval = approvals.filter(level=Approval.Level.CLASS_TEACHER).first()
    hod_approval = approvals.filter(level=Approval.Level.HOD).first()

    # Past leave history of this student (excluding current application)
    student_history = LeaveApplication.objects.filter(
        student=application.student
    ).exclude(pk=application.pk).order_by('-created_at')[:10]

    form = HODReviewForm(request.POST or None)

    if request.method == 'POST':
        # Guard: Must be strictly in PENDING_HOD state and no HOD approval yet
        if hod_approval or application.status != LeaveApplication.Status.PENDING_HOD:
            messages.error(request, 'This leave application is not awaiting HOD final review or has already been decided.')
            return redirect('staff:hod_application_detail', pk=pk)

        if form.is_valid():
            decision = form.cleaned_data['decision']
            remark = form.cleaned_data.get('remark', '').strip()
            return _execute_leave_stage_decision(
                request,
                application,
                level=Approval.Level.HOD,
                expected_status=LeaveApplication.Status.PENDING_HOD,
                approved_next_status=LeaveApplication.Status.APPROVED,
                rejection_stage='HOD',
                decision=decision,
                remark=remark,
                already_decided_url_name='staff:hod_application_detail',
                success_redirect_name='staff:hod_pending',
                already_decided_message='This leave application is not awaiting HOD final review or has already been decided.',
            )

    context = {
        'application': application,
        'student': application.student,
        'approvals': approvals,
        'documents': documents,
        'mentor_approval': mentor_approval,
        'teacher_approval': teacher_approval,
        'hod_approval': hod_approval,
        'student_history': student_history,
        'calendar_breakdown': inspect_date_range_calendar(
            application.from_date,
            application.to_date,
            department=application.student.department,
        ),
        'form': form,
        'is_pending_hod': application.status == LeaveApplication.Status.PENDING_HOD and not hod_approval,
        'active_section': 'pending',
    }
    return render(request, 'staff/hod/application_detail.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_student_management(request):
    """
    HOD / Admin Section 5: Student Management.
    Complete student directory with search (Name/PRN/Email), filters
    (Department/Course, Academic Year, Batch, Division/Section, Account Status),
    pagination, and View/Edit/Deactivate/Restore/Delete actions.
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    students = StudentProfile.objects.select_related(
        'user', 'department', 'mentor', 'class_teacher'
    )

    if dept and not request.user.is_superuser:
        students = students.filter(department=dept)

    search_query = request.GET.get('q', '').strip()
    if search_query:
        students = students.filter(
            Q(roll_number__icontains=search_query) |
            Q(user__first_name__icontains=search_query) |
            Q(user__last_name__icontains=search_query) |
            Q(user__email__icontains=search_query)
        )

    dept_filter = request.GET.get('department', '').strip()
    if dept_filter:
        students = students.filter(department_id=dept_filter)

    year_filter = request.GET.get('academic_year', '').strip()
    if year_filter:
        students = students.filter(academic_year__iexact=year_filter)

    batch_filter = request.GET.get('batch', '').strip()
    if batch_filter:
        students = students.filter(batch__iexact=batch_filter)

    section_filter = request.GET.get('section', '').strip()
    if section_filter:
        students = students.filter(section__iexact=section_filter)

    status_filter = request.GET.get('status', '').strip()
    if status_filter == 'active':
        students = students.filter(user__is_active=True, user__is_deleted=False)
    elif status_filter == 'inactive':
        students = students.filter(user__is_active=False, user__is_deleted=False)
    elif status_filter == 'deleted':
        students = students.filter(user__is_deleted=True)
    else:
        students = students.filter(user__is_deleted=False)

    students = students.order_by('roll_number')
    total_count = students.count()

    paginator = Paginator(students, 15)
    page_obj = paginator.get_page(request.GET.get('page'))

    filter_rows = list(StudentProfile.objects.values_list('batch', 'section', 'academic_year').distinct())
    batches = sorted({r[0] for r in filter_rows if r[0]})
    sections = sorted({r[1] for r in filter_rows if r[1]})
    academic_years = sorted({r[2] for r in filter_rows if r[2]})
    departments = Department.objects.all().order_by('name')

    context = {
        'students': page_obj,
        'page_obj': page_obj,
        'total_count': total_count,
        'departments': departments,
        'academic_years': academic_years,
        'batches': batches,
        'sections': sections,
        'search_query': search_query,
        'dept_filter': dept_filter,
        'year_filter': year_filter,
        'batch_filter': batch_filter,
        'section_filter': section_filter,
        'status_filter': status_filter,
        'page_heading': 'Student Management Directory',
        'active_section': 'students',
    }
    return render(request, 'staff/hod/students.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_student_detail(request, pk):
    """
    Admin / HOD comprehensive view of a student's complete profile (Sections A-L),
    mentoring observations/performance/logs (editable), attendance standing, and lifecycle actions.
    """
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related('user', 'department', 'mentor', 'class_teacher'),
        pk=pk,
    )
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and student_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only inspect students from your assigned department.')

    handled, mentoring_form, academic_form, meeting_form = _handle_mentoring_post(
        request,
        student_profile,
        is_hod_or_admin=True,
    )
    if handled:
        return redirect('staff:hod_student_detail', pk=student_profile.pk)

    applications = student_profile.leave_applications.select_related('student__user').prefetch_related(
        'documents', 'approvals__authority'
    ).order_by('-created_at')
    completion_summary = calculate_student_profile_completion(student_profile)
    academic_performances = student_profile.academic_performances.all()
    meeting_logs = student_profile.meeting_logs.select_related('mentor').all()

    context = {
        'student_profile': student_profile,
        'applications': applications,
        'completion_summary': completion_summary,
        'mentoring_record': getattr(student_profile, 'mentoring_record', None),
        'academic_performances': academic_performances,
        'meeting_logs': meeting_logs,
        'mentoring_form': mentoring_form,
        'academic_form': academic_form,
        'meeting_form': meeting_form,
        'active_section': 'students',
    }
    return render(request, 'staff/hod/student_detail.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_student_edit(request, pk):
    """Admin / HOD edit page for updating a student's profile & assignments."""
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related('user', 'department'),
        pk=pk,
    )
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and student_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only edit students from your assigned department.')

    form = AdminStudentEditForm(
        request.POST or None,
        request.FILES or None,
        instance=student_profile,
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f"Student profile for {student_profile.roll_number} updated successfully.")
        return redirect('staff:hod_student_detail', pk=student_profile.pk)

    return render(request, 'staff/hod/student_edit.html', {
        'student_profile': student_profile,
        'form': form,
        'active_section': 'students',
        'page_heading': f'Edit Student: {student_profile.roll_number}',
    })


@login_required
@role_required(User.Role.HOD)
def hod_student_lifecycle(request, pk, action):
    """
    Admin / HOD lifecycle action page (Deactivate / Restore / Retention-Safe Permanent Delete)
    for a student account, enforcing confirmation & audit trail.
    """
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related('user', 'department'),
        pk=pk,
    )
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and student_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only manage students from your assigned department.')

    action_map = {
        'deactivate': ('DEACTIVATE', 'Deactivate Student Account', deactivate_user_account),
        'restore': ('RESTORE', 'Restore Student Account', restore_user_account),
        'delete': ('PERMANENT_DELETE', 'Permanently Delete / Anonymize Student Account', permanently_delete_or_anonymize_account),
    }
    if action not in action_map:
        raise Http404('Unsupported lifecycle action.')

    action_type, page_title, service_fn = action_map[action]
    form = AccountLifecycleConfirmForm(request.POST or None, action_type=action_type)
    snapshot = _build_dependent_snapshot(student_profile.user)

    if request.method == 'POST' and form.is_valid():
        try:
            service_fn(request.user, student_profile.user, reason=form.cleaned_data.get('reason', ''))
            messages.success(request, f"{page_title} completed successfully.")
            return redirect('staff:hod_students')
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, exc.message if hasattr(exc, 'message') else str(exc))

    return render(request, 'staff/hod/account_lifecycle_confirm.html', {
        'target_kind': 'student',
        'target_user': student_profile.user,
        'student_profile': student_profile,
        'action': action,
        'action_type': action_type,
        'page_title': page_title,
        'form': form,
        'snapshot': snapshot,
        'cancel_url_name': 'staff:hod_student_detail',
        'cancel_pk': student_profile.pk,
        'active_section': 'students',
    })


@login_required
@role_required(User.Role.HOD)
def hod_staff_management(request):
    """
    HOD / Admin Section 6: Staff Management.
    Complete directory of staff accounts with photo, Employee ID, Email,
    Role/Designation, Department, Mobile, Approval Status, Account Status,
    search, filters, pagination, and management actions.
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    faculty_users = User.objects.filter(
        role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD]
    ).select_related(
        'staff_profile__department',
        'staff_registration_request',
    ).annotate(
        mentee_count=Count('mentored_students', distinct=True),
        class_student_count=Count('class_students', distinct=True),
    )

    if dept and not request.user.is_superuser:
        faculty_users = faculty_users.filter(staff_profile__department=dept)

    role_filter = request.GET.get('role', '').strip()
    if role_filter in [User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD]:
        faculty_users = faculty_users.filter(role=role_filter)

    dept_filter = request.GET.get('department', '').strip()
    if dept_filter:
        faculty_users = faculty_users.filter(staff_profile__department_id=dept_filter)

    status_filter = request.GET.get('status', '').strip()
    if status_filter == 'active':
        faculty_users = faculty_users.filter(is_active=True, is_deleted=False)
    elif status_filter == 'inactive':
        faculty_users = faculty_users.filter(is_active=False, is_deleted=False)
    elif status_filter == 'deleted':
        faculty_users = faculty_users.filter(is_deleted=True)
    else:
        faculty_users = faculty_users.filter(is_deleted=False)

    search_query = request.GET.get('q', '').strip()
    if search_query:
        faculty_users = faculty_users.filter(
            Q(first_name__icontains=search_query) |
            Q(last_name__icontains=search_query) |
            Q(username__icontains=search_query) |
            Q(email__icontains=search_query) |
            Q(staff_profile__staff_id__icontains=search_query)
        )

    faculty_users = faculty_users.order_by('role', 'first_name', 'last_name')
    total_count = faculty_users.count()

    paginator = Paginator(faculty_users, 15)
    page_obj = paginator.get_page(request.GET.get('page'))

    pending_req_qs = StaffRegistrationRequest.objects.filter(
        status=StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
    )
    if dept and not request.user.is_superuser:
        pending_req_qs = pending_req_qs.filter(department=dept)

    context = {
        'faculty_members': page_obj,
        'page_obj': page_obj,
        'total_count': total_count,
        'pending_requests_count': pending_req_qs.count(),
        'departments': Department.objects.all().order_by('name'),
        'role_filter': role_filter,
        'dept_filter': dept_filter,
        'status_filter': status_filter,
        'search_query': search_query,
        'page_heading': 'Faculty Staff Management',
        'active_section': 'staff',
    }
    return render(request, 'staff/hod/staff.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_staff_detail(request, pk):
    """Admin / HOD full view of an individual staff member's profile and assignments."""
    target_user = get_object_or_404(
        User.objects.select_related('staff_profile__department', 'staff_registration_request'),
        pk=pk,
        role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD],
    )
    target_profile = getattr(target_user, 'staff_profile', None)
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and target_profile and target_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only view staff from your assigned department.')

    mentored_students = target_user.mentored_students.select_related('user').order_by('roll_number')
    class_students = target_user.class_students.select_related('user').order_by('roll_number')
    lifecycle_events = target_user.lifecycle_events.select_related('performed_by').all()[:10]

    return render(request, 'staff/hod/staff_detail.html', {
        'staff_user': target_user,
        'staff_profile': target_profile,
        'mentored_students': mentored_students,
        'class_students': class_students,
        'lifecycle_events': lifecycle_events,
        'active_section': 'staff',
        'page_heading': f'Staff Profile: {target_user.get_full_name() or target_user.username}',
    })


@login_required
@role_required(User.Role.HOD)
def hod_staff_edit(request, pk):
    """Admin / HOD edit page for a staff member's account & StaffProfile."""
    target_user = get_object_or_404(
        User.objects.select_related('staff_profile__department'),
        pk=pk,
        role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD],
    )
    target_profile = getattr(target_user, 'staff_profile', None)
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and target_profile and target_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only edit staff from your assigned department.')

    form = AdminStaffEditForm(
        request.POST or None,
        request.FILES or None,
        staff_user=target_user,
        staff_profile=target_profile,
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f"Staff profile for {target_user.get_full_name() or target_user.username} updated successfully.")
        return redirect('staff:hod_staff_detail', pk=target_user.pk)

    return render(request, 'staff/hod/staff_edit.html', {
        'staff_user': target_user,
        'staff_profile': target_profile,
        'form': form,
        'active_section': 'staff',
        'page_heading': f'Edit Staff: {target_user.get_full_name() or target_user.username}',
    })


@login_required
@role_required(User.Role.HOD)
def hod_staff_lifecycle(request, pk, action):
    """
    Admin / HOD lifecycle action page (Deactivate / Restore / Retention-Safe Permanent Delete)
    for a staff account, enforcing self-protection, superuser protection, and audit logging.
    """
    target_user = get_object_or_404(
        User.objects.select_related('staff_profile__department'),
        pk=pk,
        role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD],
    )
    target_profile = getattr(target_user, 'staff_profile', None)
    if not request.user.is_superuser:
        hod_profile = _get_mentor_profile(request.user)
        if hod_profile and hod_profile.department and target_profile and target_profile.department_id != hod_profile.department_id:
            raise PermissionDenied('You may only manage staff from your assigned department.')

    action_map = {
        'deactivate': ('DEACTIVATE', 'Deactivate Staff Account', deactivate_user_account),
        'restore': ('RESTORE', 'Restore Staff Account', restore_user_account),
        'delete': ('PERMANENT_DELETE', 'Permanently Delete / Anonymize Staff Account', permanently_delete_or_anonymize_account),
    }
    if action not in action_map:
        raise Http404('Unsupported lifecycle action.')

    action_type, page_title, service_fn = action_map[action]
    form = AccountLifecycleConfirmForm(request.POST or None, action_type=action_type)
    snapshot = _build_dependent_snapshot(target_user)

    if request.method == 'POST' and form.is_valid():
        try:
            service_fn(request.user, target_user, reason=form.cleaned_data.get('reason', ''))
            messages.success(request, f"{page_title} completed successfully.")
            return redirect('staff:hod_staff')
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, exc.message if hasattr(exc, 'message') else str(exc))

    return render(request, 'staff/hod/account_lifecycle_confirm.html', {
        'target_kind': 'staff',
        'target_user': target_user,
        'staff_profile': target_profile,
        'action': action,
        'action_type': action_type,
        'page_title': page_title,
        'form': form,
        'snapshot': snapshot,
        'cancel_url_name': 'staff:hod_staff_detail',
        'cancel_pk': target_user.pk,
        'active_section': 'staff',
    })


@login_required
def staff_photo_view(request, pk):
    """Protected staff profile photograph endpoint for authenticated institutional users."""
    staff_profile = get_object_or_404(StaffProfile.objects.select_related('user'), pk=pk)
    initials = (
        f"{(staff_profile.user.first_name or '')[:1]}"
        f"{(staff_profile.user.last_name or '')[:1]}"
    ).strip() or (staff_profile.user.username or 'F')[:2]
    return build_protected_file_response(
        staff_profile.profile_photo,
        default_mime='image/jpeg',
        not_found_message='Staff photograph not found.',
        cache_max_age=3600,
        request=request,
        fallback_initials=initials,
    )


@login_required
@role_required(User.Role.HOD)
def hod_staff_requests(request):
    """
    Admin / HOD Section: Staff Registration Approval Queue & History.
    Displays email-verified staff applications awaiting approval as well as
    approved and rejected registration history.
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    base_qs = StaffRegistrationRequest.objects.select_related('department', 'reviewed_by', 'approved_user')
    if dept and not request.user.is_superuser:
        base_qs = base_qs.filter(department=dept)

    pending_requests = base_qs.filter(
        status=StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
    ).order_by('created_at')

    history_requests = base_qs.filter(
        status__in=[
            StaffRegistrationRequest.Status.APPROVED,
            StaffRegistrationRequest.Status.REJECTED,
        ]
    ).order_by('-reviewed_at', '-updated_at')

    context = {
        'pending_requests': pending_requests,
        'history_requests': history_requests,
        'pending_count': pending_requests.count(),
        'role_choices': [
            (User.Role.MENTOR, 'Mentor'),
            (User.Role.CLASS_TEACHER, 'Class Teacher'),
            (StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER, 'Mentor & Class Teacher'),
            (User.Role.HOD, 'HOD'),
        ],
        'page_heading': 'Staff Registration Approvals',
        'active_section': 'staff_requests',
    }
    return render(request, 'staff/hod/staff_requests.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_review_staff_request(request, pk):
    """
    Processes administrator approval or rejection of a pending StaffRegistrationRequest.
    - Approval: atomically creates/activates User + StaffProfile with authorized role,
      dispatches approval email + first-time login OTP via Brevo.
    - Rejection: records reviewer, timestamp, remarks, and sends safe rejection notification.
    """
    if request.method != 'POST':
        return redirect('staff:hod_staff_requests')

    from accounts.forms import StaffApprovalActionForm, generate_unique_username, split_full_name
    from accounts.services.brevo_email import send_staff_approval_email, send_staff_rejection_email
    from accounts.services.otp_service import create_and_send_otp

    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    form = StaffApprovalActionForm(request.POST)
    if not form.is_valid():
        for field, errors in form.errors.items():
            for err in errors:
                messages.error(request, err)
        return redirect('staff:hod_staff_requests')

    action = form.cleaned_data['action']
    assigned_role = form.cleaned_data.get('assigned_role')
    remarks = form.cleaned_data['admin_remarks']

    approval_user = None
    outcome_status = None
    req_snapshot = None

    with transaction.atomic():
        staff_req = get_object_or_404(
            StaffRegistrationRequest.objects.select_for_update(),
            pk=pk,
        )

        if dept and not request.user.is_superuser and staff_req.department_id != dept.id:
            raise PermissionDenied("You are not authorized to review requests outside your department.")

        if staff_req.status != StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL or not staff_req.email_verified:
            messages.error(request, "This staff registration request is not awaiting administrator approval.")
            return redirect('staff:hod_staff_requests')

        if action == 'APPROVE':
            allowed_approval_roles = (
                User.Role.MENTOR,
                User.Role.CLASS_TEACHER,
                StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER,
                User.Role.HOD,
            )
            if assigned_role not in allowed_approval_roles:
                messages.error(request, "Invalid authorized staff role selected.")
                return redirect('staff:hod_staff_requests')

            is_dual_role = assigned_role == StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER
            effective_user_role = User.Role.CLASS_TEACHER if is_dual_role else assigned_role

            # Prevent duplicate User or StaffProfile records
            existing_user = User.objects.filter(email__iexact=staff_req.official_email).first()
            existing_profile_by_id = StaffProfile.objects.filter(staff_id__iexact=staff_req.employee_id).first()

            if existing_user and getattr(staff_req, 'approved_user_id', None) != existing_user.id:
                messages.error(request, f"A user account with email {staff_req.official_email} already exists.")
                return redirect('staff:hod_staff_requests')

            if existing_profile_by_id and (not existing_user or existing_profile_by_id.user_id != existing_user.id):
                messages.error(request, f"Employee ID {staff_req.employee_id} is already assigned to another staff profile.")
                return redirect('staff:hod_staff_requests')

            first_name, last_name = split_full_name(staff_req.full_name)
            is_staff_flag = effective_user_role == User.Role.HOD

            if existing_user is None:
                username = generate_unique_username(staff_req.official_email)
                approval_user = User(
                    username=username,
                    email=staff_req.official_email,
                    first_name=first_name,
                    last_name=last_name,
                    role=effective_user_role,
                    is_active=True,
                    is_password_set=False,
                    is_staff=is_staff_flag,
                    is_superuser=False,
                )
                approval_user.set_unusable_password()
                approval_user.save()
            else:
                approval_user = existing_user
                approval_user.first_name = first_name
                approval_user.last_name = last_name
                approval_user.role = effective_user_role
                approval_user.is_active = True
                approval_user.is_staff = is_staff_flag
                approval_user.save()

            designation_label = (
                'Professor & HOD' if effective_user_role == User.Role.HOD
                else ('Assistant Professor (Mentor & Class Teacher)' if is_dual_role
                      else ('Assistant Professor & Class Teacher' if effective_user_role == User.Role.CLASS_TEACHER
                            else 'Assistant Professor & Mentor'))
            )

            profile, created = StaffProfile.objects.get_or_create(
                user=approval_user,
                defaults={
                    'department': staff_req.department,
                    'staff_id': staff_req.employee_id,
                    'designation': designation_label,
                    'mobile_number': staff_req.mobile_number,
                },
            )
            if not created:
                profile.department = staff_req.department
                profile.staff_id = staff_req.employee_id
                profile.designation = designation_label
                profile.mobile_number = staff_req.mobile_number
                profile.save()

            staff_req.status = StaffRegistrationRequest.Status.APPROVED
            staff_req.admin_remarks = remarks
            staff_req.reviewed_by = request.user
            staff_req.reviewed_at = timezone.now()
            staff_req.approved_user = approval_user
            staff_req.save()
            outcome_status = 'APPROVED'
            req_snapshot = staff_req
        else:
            staff_req.status = StaffRegistrationRequest.Status.REJECTED
            staff_req.admin_remarks = remarks
            staff_req.reviewed_by = request.user
            staff_req.reviewed_at = timezone.now()
            staff_req.save()
            outcome_status = 'REJECTED'
            req_snapshot = staff_req

    if outcome_status == 'APPROVED' and approval_user:
        role_display = approval_user.get_role_display()
        email_ok, email_err = send_staff_approval_email(
            recipient_email=approval_user.email,
            full_name=req_snapshot.full_name,
            assigned_role_display=role_display,
        )
        otp_ok, otp_msg, _ = create_and_send_otp(
            email=approval_user.email,
            purpose=EmailOTP.Purpose.FIRST_LOGIN,
            user=approval_user,
            ip_address=request.META.get('REMOTE_ADDR'),
        )
        if email_ok and otp_ok:
            messages.success(
                request,
                f"Staff registration for {req_snapshot.full_name} approved as {role_display}. "
                f"Approval notice and first-time login OTP sent to {approval_user.email}."
            )
        else:
            messages.warning(
                request,
                f"Staff registration approved as {role_display}, but email delivery reported an issue: {email_err or otp_msg}"
            )
    elif outcome_status == 'REJECTED' and req_snapshot:
        rej_ok, rej_err = send_staff_rejection_email(
            recipient_email=req_snapshot.official_email,
            full_name=req_snapshot.full_name,
            remarks=remarks,
        )
        if rej_ok:
            messages.warning(
                request,
                f"Staff registration for {req_snapshot.full_name} has been rejected and notification email sent."
            )
        else:
            messages.warning(
                request,
                f"Staff registration for {req_snapshot.full_name} has been rejected (email notice issue: {rej_err})."
            )

    return redirect('staff:hod_staff_requests')


@login_required
@role_required(User.Role.HOD)
def hod_create_staff(request):
    """
    HOD Action: Create new faculty staff member (Mentor, Class Teacher, HOD).
    Strict Security Rules:
    - Zero password input.
    - User account created in uninitialized state (is_password_set=False).
    - Activation OTP generated and dispatched via Brevo.
    """
    from accounts.forms import AdminStaffCreationForm
    from accounts.models import EmailOTP
    from accounts.services.otp_service import create_and_send_otp

    form = AdminStaffCreationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        ip_addr = request.META.get('REMOTE_ADDR')

        success, message, _ = create_and_send_otp(
            email=user.email,
            purpose=EmailOTP.Purpose.REGISTRATION,
            user=user,
            ip_address=ip_addr,
        )

        if success:
            messages.success(
                request,
                f"Faculty account for {user.get_full_name() or user.username} provisioned successfully! "
                f"An activation 6-digit OTP has been sent via Brevo to {user.email}."
            )
        else:
            messages.warning(
                request,
                f"Faculty account created, but email notification failed: {message}"
            )
        return redirect('staff:hod_staff')

    context = {
        'form': form,
        'page_heading': 'Create New Faculty Staff Account',
        'active_section': 'staff',
    }
    return render(request, 'staff/hod/create_staff.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_assign_staff(request):
    """
    HOD Action: Administrative Staff Responsibility Assignment.
    Assigns Mentors to student profiles/batches, or Class Teachers to divisions/courses.
    """
    from accounts.forms import StaffAssignmentForm

    form = StaffAssignmentForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        count, atype = form.execute_assignment()
        if atype == 'HOD':
            messages.success(
                request,
                f"Successfully assigned HOD to department {form.cleaned_data['department'].name}."
            )
        else:
            role_label = 'Mentor' if atype == 'MENTOR' else 'Class Teacher'
            messages.success(
                request,
                f"Successfully updated {role_label} assignments for {count} student profile(s)."
            )
        return redirect('staff:hod_staff')

    context = {
        'form': form,
        'page_heading': 'Assign Faculty Staff Responsibilities',
        'active_section': 'staff',
    }
    return render(request, 'staff/hod/assign_staff.html', context)


def _apply_hod_calendar_url_names(context):
    context['page_heading'] = 'ASM Institution Academic Calendar'
    context['active_section'] = 'calendar'
    context['manage_post_url'] = 'staff:hod_calendar'
    context['edit_url_name'] = 'staff:hod_calendar_edit'
    context['approve_url_name'] = 'staff:hod_calendar_approve'
    context['reject_url_name'] = 'staff:hod_calendar_reject'
    context['delete_url_name'] = 'staff:hod_calendar_delete'
    context['load_festivals_url_name'] = 'staff:hod_calendar_load_festivals'
    context['sunday_working_url_name'] = 'staff:hod_calendar_sunday_working'
    return context


@login_required
@role_required(User.Role.HOD)
def hod_calendar(request):
    """
    HOD Section 7: ASM Institution Academic Calendar & Holiday Management.
    Normal dates are Teaching Days automatically; Sundays are Weekly Holidays automatically;
    HOD declares, approves, edits, or deletes Holidays and Sunday Working Day exceptions.
    """
    holiday_form_override = None
    if request.method == 'POST':
        response, holiday_form_override = handle_hod_create_holiday(
            request, redirect_route='staff:hod_calendar'
        )
        if response is not None:
            return response

    context = _build_calendar_context(
        request,
        include_manage_form=True,
        form_override=holiday_form_override,
    )
    _apply_hod_calendar_url_names(context)
    return render(request, 'staff/hod/calendar.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_calendar_edit(request, pk):
    """Edit an existing HOD-declared holiday within authorized scope."""
    return handle_hod_edit_holiday(
        request,
        pk,
        cancel_url_name='staff:hod_calendar',
        base_template='staff/hod/base_hod.html',
    )


@login_required
@role_required(User.Role.HOD)
def hod_calendar_approve(request, pk):
    """Approve a proposed festival/holiday into the official ASM calendar."""
    if request.method == 'POST':
        return handle_hod_approve_holiday(request, pk, redirect_route='staff:hod_calendar')
    return redirect('staff:hod_calendar')


@login_required
@role_required(User.Role.HOD)
def hod_calendar_reject(request, pk):
    """Reject/dismiss a proposed festival from the HOD review queue."""
    if request.method == 'POST':
        return handle_hod_reject_holiday(request, pk, redirect_route='staff:hod_calendar')
    return redirect('staff:hod_calendar')


@login_required
@role_required(User.Role.HOD)
def hod_calendar_load_festivals(request):
    """Load verified Indian festival proposals for HOD review."""
    if request.method == 'POST':
        return handle_hod_load_festivals(request, redirect_route='staff:hod_calendar')
    return redirect('staff:hod_calendar')


@login_required
@role_required(User.Role.HOD)
def hod_calendar_sunday_working(request):
    """Declare an exceptional Sunday as an authorized Working Day with audit trail."""
    if request.method == 'POST':
        response, sunday_form = handle_hod_sunday_working_day(
            request, redirect_route='staff:hod_calendar'
        )
        if response is not None:
            return response
        context = _build_calendar_context(
            request,
            include_manage_form=True,
            sunday_form_override=sunday_form,
        )
        _apply_hod_calendar_url_names(context)
        return render(request, 'staff/hod/calendar.html', context)
    return redirect('staff:hod_calendar')


@login_required
@role_required(User.Role.HOD)
def hod_calendar_delete(request, pk):
    """
    Deletes an academic calendar holiday or Sunday Working Day exception maintained by HOD.
    Once removed, a date automatically reverts to Teaching Day (or Sunday Weekly Holiday).
    """
    if request.method == 'POST':
        return handle_hod_delete_holiday(request, pk, redirect_route='staff:hod_calendar')
    return redirect('staff:hod_calendar')


@login_required
@role_required(User.Role.HOD)
def hod_reports(request):
    """
    HOD Section 9: Department Leave Reports & Analytics.
    Statistical breakdown of leave applications:
    - Status distribution (Pending Mentor, Pending CT, Pending HOD, Approved, Rejected)
    - Leave type breakdown (Full Day vs Half Day)
    - Section-wise comparison
    - Rejection stage breakdown (Mentor vs Class Teacher vs HOD)
    """
    staff_profile = _get_mentor_profile(request.user)
    dept = staff_profile.department if staff_profile and staff_profile.department else None

    app_qs = LeaveApplication.objects.all()
    if dept:
        app_qs = app_qs.filter(student__department=dept)

    total_apps = app_qs.count()
    pending_mentor = app_qs.filter(status=LeaveApplication.Status.PENDING_MENTOR).count()
    pending_teacher = app_qs.filter(status=LeaveApplication.Status.PENDING_TEACHER).count()
    pending_hod = app_qs.filter(status=LeaveApplication.Status.PENDING_HOD).count()
    approved_count = app_qs.filter(status=LeaveApplication.Status.APPROVED).count()
    rejected_count = app_qs.filter(status=LeaveApplication.Status.REJECTED).count()

    full_day_count = app_qs.filter(leave_type=LeaveApplication.LeaveType.FULL_DAY).count()
    half_day_count = app_qs.filter(leave_type=LeaveApplication.LeaveType.HALF_DAY).count()

    rej_mentor = app_qs.filter(rejection_stage='MENTOR').count()
    rej_teacher = app_qs.filter(rejection_stage='CLASS_TEACHER').count()
    rej_hod = app_qs.filter(rejection_stage='HOD').count()

    # Section-wise breakdown
    sections = ['A', 'B']
    section_stats = []
    for sec in sections:
        sec_apps = app_qs.filter(student__section=sec)
        sec_total = sec_apps.count()
        sec_approved = sec_apps.filter(status=LeaveApplication.Status.APPROVED).count()
        sec_rejected = sec_apps.filter(status=LeaveApplication.Status.REJECTED).count()
        sec_pending = sec_total - sec_approved - sec_rejected
        approval_rate = round((sec_approved / sec_total * 100), 1) if sec_total > 0 else 0.0
        section_stats.append({
            'section': sec,
            'total': sec_total,
            'approved': sec_approved,
            'rejected': sec_rejected,
            'pending': sec_pending,
            'approval_rate': approval_rate,
        })

    def pct(val, total):
        return round((val / total * 100), 1) if total > 0 else 0.0

    context = {
        'total_apps': total_apps,
        'pending_mentor': pending_mentor,
        'pending_teacher': pending_teacher,
        'pending_hod': pending_hod,
        'approved_count': approved_count,
        'rejected_count': rejected_count,
        'full_day_count': full_day_count,
        'half_day_count': half_day_count,
        'rej_mentor': rej_mentor,
        'rej_teacher': rej_teacher,
        'rej_hod': rej_hod,
        'section_stats': section_stats,
        'pct_approved': pct(approved_count, total_apps),
        'pct_rejected': pct(rejected_count, total_apps),
        'pct_pending': pct((pending_mentor + pending_teacher + pending_hod), total_apps),
        'pct_full_day': pct(full_day_count, total_apps),
        'pct_half_day': pct(half_day_count, total_apps),
        'page_heading': 'Leave Reports & Analytics',
        'active_section': 'reports',
    }
    return render(request, 'staff/hod/reports.html', context)


# ---------------------------------------------------------------------------
# Module 3 & 4: Secure Report Download + HOD Monthly Reports Received & Review
# ---------------------------------------------------------------------------

def _assert_hod_can_access_submission(user: User, sub: MonthlyLeaveReportSubmission):
    if user.role != User.Role.HOD and not user.is_superuser:
        raise PermissionDenied("Only Head of Department may review submitted staff reports.")
    hod_dept = resolve_hod_department(user)
    if hod_dept and not user.is_superuser and sub.department_id and sub.department_id != hod_dept.id:
        raise PermissionDenied("You cannot access monthly report submissions from another department.")


@login_required
def report_submission_download(request, pk):
    """
    Secure download endpoint for generated/submitted .docx monthly leave reports.
    Allows only the report author OR authorized HOD in that department (403 otherwise).
    """
    sub = get_object_or_404(MonthlyLeaveReportSubmission.objects.select_related('submitted_by', 'department'), pk=pk)

    is_owner = (sub.submitted_by_id == request.user.pk)
    is_authorized_hod = False
    if request.user.role == User.Role.HOD or request.user.is_superuser:
        hod_dept = resolve_hod_department(request.user)
        if request.user.is_superuser or not hod_dept or not sub.department_id or sub.department_id == hod_dept.id:
            is_authorized_hod = True

    if not (is_owner or is_authorized_hod):
        return HttpResponseForbidden("You do not have permission to download this leave report.")

    if sub.report_file and sub.report_file.name:
        return build_protected_file_response(
            sub.report_file,
            default_mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            as_attachment=True,
            filename=sub.report_filename or f'leave_report_v{sub.version}.docx',
            not_found_message='Generated report file could not be found.',
            request=request,
        )
    return HttpResponseForbidden('Report document file is not generated yet.')


@login_required
@role_required(User.Role.HOD)
def hod_received_reports(request):
    """
    Module 4: HOD Monthly Reports Received management view.
    Lists submitted monthly/3-month reports from authorized Mentors & Class Teachers.
    """
    hod_dept = resolve_hod_department(request.user)
    qs = (
        MonthlyLeaveReportSubmission.objects
        .select_related('submitted_by', 'submitted_by__staff_profile', 'department', 'reviewed_by')
        .exclude(status__in=[
            MonthlyLeaveReportSubmission.SubmissionStatus.NOT_GENERATED,
            MonthlyLeaveReportSubmission.SubmissionStatus.DRAFT,
            MonthlyLeaveReportSubmission.SubmissionStatus.GENERATED,
        ])
    )
    if hod_dept and not request.user.is_superuser:
        qs = qs.filter(department=hod_dept)

    raw_month = request.GET.get('month', '').strip()
    raw_year = request.GET.get('year', '').strip()
    role_filter = request.GET.get('role', '').strip().upper()
    status_filter = request.GET.get('status', '').strip().upper()
    staff_query = request.GET.get('q', '').strip()
    department_id = request.GET.get('department', '').strip()
    show_versions = request.GET.get('versions', 'latest').strip().lower()

    if show_versions != 'all':
        qs = qs.filter(is_latest=True)
    if raw_month.isdigit():
        qs = qs.filter(reporting_month=int(raw_month))
    if raw_year.isdigit():
        qs = qs.filter(reporting_year=int(raw_year))
    if role_filter in ('MENTOR', 'CLASS_TEACHER'):
        qs = qs.filter(staff_role=role_filter)
    if status_filter in dict(MonthlyLeaveReportSubmission.SubmissionStatus.choices):
        qs = qs.filter(status=status_filter)
    if department_id and (request.user.is_superuser or not hod_dept):
        try:
            qs = qs.filter(department_id=int(department_id))
        except ValueError:
            pass
    if staff_query:
        qs = qs.filter(
            Q(submitted_by__first_name__icontains=staff_query)
            | Q(submitted_by__last_name__icontains=staff_query)
            | Q(submitted_by__username__icontains=staff_query)
            | Q(submitted_by__staff_profile__staff_id__icontains=staff_query)
        )

    paginator = Paginator(qs.order_by('-submitted_at', '-reporting_year', '-reporting_month', '-version'), 15)
    page_obj = paginator.get_page(request.GET.get('page'))

    from leave_management.services import MONTH_CHOICES, get_year_choices
    departments = (
        Department.objects.all().order_by('name')
        if (request.user.is_superuser or hod_dept is None)
        else [hod_dept]
    )

    context = {
        'page_heading': 'Monthly Reports Received from Mentors & Class Teachers',
        'active_section': 'received_reports',
        'submissions_page': page_obj,
        'total_received_count': paginator.count,
        'month_choices': MONTH_CHOICES,
        'year_choices': get_year_choices(),
        'departments': departments,
        'can_filter_department': request.user.is_superuser or hod_dept is None,
        'status_choices': [
            (k, v) for k, v in MonthlyLeaveReportSubmission.SubmissionStatus.choices
            if k not in ('NOT_GENERATED', 'DRAFT', 'GENERATED')
        ],
        'selected_month': raw_month,
        'selected_year': raw_year,
        'role_filter': role_filter,
        'status_filter': status_filter,
        'staff_query': staff_query,
        'department_id': department_id,
        'show_versions': show_versions,
    }
    return render(request, 'staff/hod/received_reports.html', context)


@login_required
@role_required(User.Role.HOD)
def hod_received_report_detail(request, pk):
    """
    HOD Review page for an individual Mentor or Class Teacher monthly report submission.
    HOD can view student-wise records, download .docx, inspect prior versions,
    and Mark as Reviewed or Request Revision (never altering historical Approval records).
    """
    sub = get_object_or_404(
        MonthlyLeaveReportSubmission.objects.select_related(
            'submitted_by', 'submitted_by__staff_profile', 'department', 'reviewed_by'
        ),
        pk=pk,
    )
    _assert_hod_can_access_submission(request.user, sub)

    if request.method == 'POST':
        review_action = (request.POST.get('review_action') or '').strip().lower()
        hod_remarks = (request.POST.get('hod_remarks') or '').strip()

        if review_action == 'mark_reviewed':
            sub.status = MonthlyLeaveReportSubmission.SubmissionStatus.REVIEWED
            sub.reviewed_by = request.user
            sub.reviewed_at = timezone.now()
            sub.hod_remarks = hod_remarks or 'Report reviewed by Head of Department.'
            sub.save()
            messages.success(request, f'Report v{sub.version} marked as Reviewed by HOD.')
            return redirect('staff:hod_received_report_detail', pk=sub.pk)
        elif review_action == 'request_revision':
            if not hod_remarks:
                messages.error(request, 'Please enter HOD review remarks explaining the revision required.')
            else:
                sub.status = MonthlyLeaveReportSubmission.SubmissionStatus.REVISION_REQUESTED
                sub.reviewed_by = request.user
                sub.reviewed_at = timezone.now()
                sub.hod_remarks = hod_remarks
                sub.save()
                messages.warning(request, f'Revision requested for report v{sub.version}. Staff can now submit a revised version.')
                return redirect('staff:hod_received_report_detail', pk=sub.pk)
    else:
        if sub.status in (
            MonthlyLeaveReportSubmission.SubmissionStatus.SUBMITTED,
            MonthlyLeaveReportSubmission.SubmissionStatus.RESUBMITTED,
        ):
            sub.status = MonthlyLeaveReportSubmission.SubmissionStatus.RECEIVED
            sub.save(update_fields=['status', 'updated_at'])

    if sub.report_scope == MonthlyLeaveReportSubmission.ReportScope.THREE_MONTH:
        months_meta = get_three_month_sequence(sub.reporting_year, sub.reporting_month)
        is_three_month = True
    else:
        start_d, end_d = get_month_bounds(sub.reporting_year, sub.reporting_month)
        months_meta = [{
            'year': sub.reporting_year,
            'month': sub.reporting_month,
            'label': start_d.strftime('%B %Y'),
            'short_label': start_d.strftime('%b %Y'),
            'start_date': start_d,
            'end_date': end_d,
        }]
        is_three_month = False

    report = build_period_leave_report(
        sub.submitted_by,
        sub.staff_role,
        months_meta=months_meta,
        paginate=False,
    )
    from leave_management.charts import build_report_charts
    charts = build_report_charts(report, is_three_month=is_three_month)
    _, version_history = get_staff_report_submission_history(
        sub.submitted_by,
        sub.staff_role,
        sub.reporting_year,
        sub.reporting_month,
        sub.report_scope,
    )

    context = {
        'page_heading': f'Review Report – {sub.submitted_by.get_full_name() or sub.submitted_by.username} ({sub.reporting_period_label})',
        'active_section': 'received_reports',
        'submission': sub,
        'report': report,
        'charts': charts,
        'version_history': version_history,
    }
    return render(request, 'staff/hod/received_report_detail.html', context)


