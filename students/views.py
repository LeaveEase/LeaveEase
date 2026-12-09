"""
students/views.py
=================
Views for the complete LeaveEase Student Dashboard:
1. Overview
2. Apply for Leave
3. My Applications (All)
4. Pending Applications
5. Approved Applications
6. Rejected Applications
7. Track Application
8. Profile & Contact Management
Plus secure proof document downloads.
"""

import os
import re
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import get_valid_filename

from LeaveEase.storage import build_protected_file_response
from accounts.decorators import role_required
from accounts.models import User
from calendar_management.services import (
    build_student_calendar_payload,
    get_allowed_leave_date_bounds,
    inspect_date_range_calendar,
)
from calendar_management.views import _resolve_student_requested_month
from leave_management.forms import LeaveApplicationForm
from leave_management.models import LeaveApplication, LeaveDocument, Approval
from staff.models import MentoringRecord
from students.forms import StudentMyProfileForm
from students.models import StudentProfile
from students.services import calculate_student_profile_completion


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _get_student_profile_or_redirect(request):
    """Retrieves authenticated student profile or redirects if incomplete."""
    try:
        return (
            StudentProfile.objects
            .select_related('user', 'department', 'mentor', 'class_teacher')
            .get(user=request.user)
        )
    except (AttributeError, StudentProfile.DoesNotExist):
        return None


# ---------------------------------------------------------------------------
# 1. Overview
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def student_dashboard_overview(request):
    """
    Section 1: Student Dashboard Overview.
    Displays leave metrics, assigned faculty, and recent leaves.
    """
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        messages.error(request, 'Student profile not found. Please contact administration.')
        return redirect('accounts:profile')

    applications = profile.leave_applications.all()
    counts = applications.aggregate(
        total_count=Count('id'),
        pending_count=Count(
            'id',
            filter=Q(
                status__in=[
                    LeaveApplication.Status.PENDING_MENTOR,
                    LeaveApplication.Status.PENDING_TEACHER,
                    LeaveApplication.Status.PENDING_HOD,
                ]
            ),
        ),
        approved_count=Count('id', filter=Q(status=LeaveApplication.Status.APPROVED)),
        rejected_count=Count('id', filter=Q(status=LeaveApplication.Status.REJECTED)),
    )
    recent_applications = list(applications.order_by('-created_at')[:5])

    completion_summary = calculate_student_profile_completion(profile)

    today = timezone.localdate()
    if (request.GET.get('view') or '').strip().lower() == 'year':
        raise PermissionDenied("Year view is not accessible to student accounts.")
    cal_year, cal_month = _resolve_student_requested_month(request, today=today)
    student_cal = build_student_calendar_payload(
        cal_year,
        cal_month,
        department=profile.department,
        today=today,
    )

    context = {
        'active_section': 'overview',
        'profile': profile,
        'total_count': counts['total_count'] or 0,
        'pending_count': counts['pending_count'] or 0,
        'approved_count': counts['approved_count'] or 0,
        'rejected_count': counts['rejected_count'] or 0,
        'recent_applications': recent_applications,
        'completion_summary': completion_summary,
        'student_cal': student_cal,
        'calendar_grid': student_cal['calendar_grid'],
        'upcoming_holidays': student_cal['upcoming_holidays'],
        'today': today,
        'is_student_restricted': True,
    }
    resp = render(request, 'students/dashboard_overview.html', context)
    resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return resp


# ---------------------------------------------------------------------------
# 2. Apply for Leave
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def apply_leave(request):
    """
    Section 2: Apply for Leave.
    Pre-populates academic profile from authenticated session, validates
    leave dates and up to 5 optional proof documents, and creates record in MySQL.
    """
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        messages.error(request, 'Please complete your student profile before applying for leave.')
        return redirect('accounts:profile')

    if not profile.mentor or not profile.class_teacher:
        messages.warning(
            request,
            'Warning: Assigned Mentor or Class Teacher is missing. '
            'Your application will need approval assignment from your department HOD.'
        )

    form = LeaveApplicationForm(request.POST or None, request.FILES or None)
    min_date, max_date = form.min_date, form.max_date
    calendar_preview = None

    if request.method == 'POST' and form.is_valid():
        cal_info = inspect_date_range_calendar(
            form.cleaned_data['from_date'],
            form.cleaned_data['to_date'],
            department=profile.department,
        )
        with transaction.atomic():
            leave = form.save(commit=False)
            leave.student = profile
            leave.status = LeaveApplication.Status.PENDING_MENTOR
            leave.save()

            # Process up to 5 optional proof documents with strict filename sanitization
            uploaded_files = request.FILES.getlist('proof_documents')
            for f in uploaded_files:
                clean_name = get_valid_filename(os.path.basename(f.name))
                clean_name = re.sub(r'[^a-zA-Z0-9_.-]', '_', clean_name)
                f.name = clean_name
                LeaveDocument.objects.create(
                    application=leave,
                    file=f,
                    file_name=clean_name,
                    file_size=f.size,
                )

        if cal_info['has_holidays']:
            holiday_list = ', '.join(f"{h['date_display']} ({h['names_joined']})" for h in cal_info['holidays'])
            messages.warning(
                request,
                f'Academic Calendar Notice: Your leave range includes official holiday date(s): {holiday_list}. '
                f'Remaining Teaching Days: {cal_info["teaching_days_count"]}.'
            )

        messages.success(
            request,
            f'Leave application #{leave.id} submitted successfully! Forwarded to your Mentor for Stage 1 review.'
        )
        return redirect('students:track_application', pk=leave.pk)

    if form.is_bound and form.cleaned_data.get('from_date') and form.cleaned_data.get('to_date'):
        if form.cleaned_data['to_date'] >= form.cleaned_data['from_date']:
            calendar_preview = inspect_date_range_calendar(
                form.cleaned_data['from_date'],
                form.cleaned_data['to_date'],
                department=profile.department,
            )

    context = {
        'active_section': 'apply',
        'form': form,
        'profile': profile,
        'min_date_iso': min_date.isoformat(),
        'max_date_iso': max_date.isoformat(),
        'min_date_display': min_date.strftime('%d-%m-%Y'),
        'max_date_display': max_date.strftime('%d-%m-%Y'),
        'calendar_preview': calendar_preview,
    }
    return render(request, 'students/apply_leave.html', context)


# ---------------------------------------------------------------------------
# 3. My Applications (All)
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def my_applications(request):
    """Section 3: List all applications submitted by the authenticated student."""
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    applications = profile.leave_applications.order_by('-created_at')
    context = {
        'profile': profile,
        'applications': applications,
        'page_heading': 'My Leave Applications',
        'active_tab': 'all',
        'total_count': applications.count(),
    }
    return render(request, 'students/applications_list.html', context)


# ---------------------------------------------------------------------------
# 4. Pending Applications
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def pending_applications(request):
    """Section 4: Filtered view of in-review applications."""
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    applications = profile.leave_applications.filter(
        status__in=[
            LeaveApplication.Status.PENDING_MENTOR,
            LeaveApplication.Status.PENDING_TEACHER,
            LeaveApplication.Status.PENDING_HOD,
        ]
    ).order_by('-created_at')

    context = {
        'profile': profile,
        'applications': applications,
        'page_heading': 'Pending Applications',
        'active_tab': 'pending',
        'total_count': applications.count(),
    }
    return render(request, 'students/applications_list.html', context)


# ---------------------------------------------------------------------------
# 5. Approved Applications
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def approved_applications(request):
    """Section 5: Filtered view of approved applications."""
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    applications = profile.leave_applications.filter(
        status=LeaveApplication.Status.APPROVED
    ).order_by('-created_at')

    context = {
        'profile': profile,
        'applications': applications,
        'page_heading': 'Approved Applications',
        'active_tab': 'approved',
        'total_count': applications.count(),
    }
    return render(request, 'students/applications_list.html', context)


# ---------------------------------------------------------------------------
# 6. Rejected Applications
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def rejected_applications(request):
    """Section 6: Filtered view of rejected applications with rejection stage & remarks."""
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    applications = profile.leave_applications.filter(
        status=LeaveApplication.Status.REJECTED
    ).order_by('-created_at')

    context = {
        'profile': profile,
        'applications': applications,
        'page_heading': 'Rejected Applications',
        'active_tab': 'rejected',
        'total_count': applications.count(),
    }
    return render(request, 'students/applications_list.html', context)


# ---------------------------------------------------------------------------
# 7. Track Application
# ---------------------------------------------------------------------------

@login_required
@role_required(User.Role.STUDENT)
def track_application(request, pk):
    """
    Section 7: Step-by-step visual tracker and audit details.
    Object-level security: Prevents students from accessing another student's applications.
    """
    profile = _get_student_profile_or_redirect(request)
    application = get_object_or_404(LeaveApplication, pk=pk)

    # Object-level authorization check
    if application.student != profile:
        raise PermissionDenied("You do not have permission to access another student's leave application.")

    approvals = application.approvals.order_by('decision_date')
    documents = application.documents.all()

    # Build stage state dictionary
    mentor_approval = approvals.filter(level=Approval.Level.MENTOR).first()
    teacher_approval = approvals.filter(level=Approval.Level.CLASS_TEACHER).first()
    hod_approval = approvals.filter(level=Approval.Level.HOD).first()
    calendar_breakdown = inspect_date_range_calendar(
        application.from_date,
        application.to_date,
        department=profile.department,
    )

    context = {
        'profile': profile,
        'application': application,
        'approvals': approvals,
        'documents': documents,
        'mentor_approval': mentor_approval,
        'teacher_approval': teacher_approval,
        'hod_approval': hod_approval,
        'calendar_breakdown': calendar_breakdown,
    }
    return render(request, 'students/track_application.html', context)


# ---------------------------------------------------------------------------
# 8. My Profile & Protected Photograph Serving
# ---------------------------------------------------------------------------

def _build_safe_student_mentoring_context(profile):
    """
    Returns read-only staff mentoring context for the student.
    Explicitly omits confidential_notes from student-facing data.
    """
    record = getattr(profile, 'mentoring_record', None)
    safe_record = None
    if record:
        safe_record = {
            'allotment_date': record.allotment_date,
            'overall_progress': record.get_overall_progress_display() if record.overall_progress else '',
            'behaviour_discipline': record.get_behaviour_discipline_display() if record.behaviour_discipline else '',
            'referred_to': record.get_referred_to_display() if record.referred_to else '',
            'mentor_remarks': record.mentor_remarks,
            'student_declaration': record.student_declaration,
            'student_signature_name': record.student_signature_name,
            'student_signed_at': record.student_signed_at,
            'mentor_signature_name': record.mentor_signature_name,
            'mentor_signed_at': record.mentor_signed_at,
            'hod_signature_name': record.hod_signature_name,
            'hod_signed_at': record.hod_signed_at,
        }
    return safe_record


@login_required
@role_required(User.Role.STUDENT)
def student_profile_view(request):
    """
    Section 8: Comprehensive Student My Profile (View / Edit modes, photo upload,
    completion percentage, and read-only Staff Mentoring summary).
    Strictly scoped to the authenticated student's own profile.
    """
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    is_edit_mode = request.GET.get('edit') == '1'
    form = StudentMyProfileForm(instance=profile)

    if request.method == 'POST':
        action = request.POST.get('action', 'save_profile')
        if action == 'sign_declaration':
            record, _ = MentoringRecord.objects.get_or_create(student=profile)
            record.student_declaration = True
            record.student_signature_name = (
                profile.user.get_full_name() or profile.user.username
            )
            record.student_signed_at = timezone.now().date()
            record.save(
                update_fields=[
                    'student_declaration',
                    'student_signature_name',
                    'student_signed_at',
                    'updated_at',
                ]
            )
            messages.success(request, 'Mentee declaration signed and recorded.')
            return redirect('students:profile')

        form = StudentMyProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your profile details have been saved successfully.')
            return redirect('students:profile')
        is_edit_mode = True
        messages.error(request, 'Please correct the errors below and try saving again.')

    completion_summary = calculate_student_profile_completion(profile)
    mentoring_summary = _build_safe_student_mentoring_context(profile)
    academic_performances = profile.academic_performances.all()
    meeting_logs = profile.meeting_logs.select_related('mentor').all()

    context = {
        'active_section': 'profile',
        'profile': profile,
        'form': form,
        'is_edit_mode': is_edit_mode,
        'completion_summary': completion_summary,
        'mentoring_summary': mentoring_summary,
        'academic_performances': academic_performances,
        'meeting_logs': meeting_logs,
    }
    return render(request, 'students/profile.html', context)


@login_required
@role_required(User.Role.STUDENT)
def student_profile_print_view(request):
    """
    Printable official ASM IBMR MCA Mentor-Mentee Student Profile sheet.
    Strictly scoped to the authenticated student's own profile and omits confidential_notes.
    """
    profile = _get_student_profile_or_redirect(request)
    if not profile:
        return redirect('accounts:profile')

    context = {
        'profile': profile,
        'completion_summary': calculate_student_profile_completion(profile),
        'mentoring_summary': _build_safe_student_mentoring_context(profile),
        'academic_performances': profile.academic_performances.all(),
        'meeting_logs': profile.meeting_logs.select_related('mentor').all(),
    }
    return render(request, 'students/profile_print.html', context)


@login_required
def student_photo_view(request, pk):
    """
    Protected student profile photograph endpoint enforcing strict object-level access control.
    """
    target_profile = get_object_or_404(StudentProfile.objects.select_related('user'), pk=pk)

    is_owner = (
        request.user.role == User.Role.STUDENT
        and target_profile.user_id == request.user.pk
    )
    is_assigned_staff = (
        request.user.role in (User.Role.MENTOR, User.Role.CLASS_TEACHER)
        and (
            target_profile.mentor_id == request.user.pk
            or target_profile.class_teacher_id == request.user.pk
        )
    )
    is_hod_or_admin = (
        request.user.is_superuser
        or request.user.role == User.Role.HOD
    )

    if not (is_owner or is_assigned_staff or is_hod_or_admin):
        return HttpResponseForbidden('You do not have permission to view this photograph.')

    initials = (
        f"{(target_profile.user.first_name or '')[:1]}"
        f"{(target_profile.user.last_name or '')[:1]}"
    ).strip() or (target_profile.user.username or 'S')[:2]
    return build_protected_file_response(
        target_profile.profile_photo,
        default_mime='image/jpeg',
        not_found_message='Profile photograph not found.',
        cache_max_age=3600,
        request=request,
        fallback_initials=initials,
    )


# ---------------------------------------------------------------------------
# Document Download (Protected)
# ---------------------------------------------------------------------------

@login_required
def download_document(request, pk):
    """
    Secure document download endpoint with strict object-level access control.
    Guarantees only the application owner, assigned mentor/class teacher, or HOD can access.
    """
    document = get_object_or_404(LeaveDocument, pk=pk)
    student_profile = document.application.student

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
        return HttpResponseForbidden('You do not have permission to download this document.')

    return build_protected_file_response(
        document.file,
        default_mime='application/octet-stream',
        not_found_message='The requested file was not found on the server.',
        as_attachment=True,
        filename=document.file_name or os.path.basename(document.file.name or ''),
        request=request,
    )
