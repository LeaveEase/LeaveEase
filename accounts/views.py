"""
accounts/views.py
=================
Authentication and dashboard views for LeaveEase.

Views
-----
- **login_view** / **logout_view** : Session-based authentication with cryptographic password checks.
- **register_student** : Public self-registration (strictly creates role=STUDENT accounts).
- **register_staff** : Staff registration (strictly restricted to HOD).
- **dashboard** : Role-based dispatcher redirecting to dedicated dashboard views.
- **student_dashboard** : Dedicated student dashboard (role=STUDENT).
- **mentor_dashboard** : Dedicated mentor dashboard (role=MENTOR, CLASS_TEACHER).
- **class_teacher_dashboard** : Dedicated class teacher dashboard (role=CLASS_TEACHER).
- **hod_dashboard** : Dedicated HOD dashboard (role=HOD).
- **profile_view** : View / edit own profile.
"""

from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache

from .decorators import role_required
from .forms import (
    LoginForm,
    PublicStaffRegistrationForm,
    STAFF_DIRECTORY_MAP,
    UpdatePasswordForm,
    ForgotPasswordForm,
    ResetPasswordForm,
    StaffMyProfileForm,
    StudentProfileForm,
    StudentRegistrationForm,
    VerifyOTPForm,
)
from .models import EmailOTP, StaffProfile, StaffRegistrationRequest, StudentProfile, User, is_unapproved_staff_user
from .services.otp_service import create_and_send_otp
from .services.roster_service import normalize_email


def get_client_ip(request):
    """Extracts client IP address safely considering proxy headers."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


# ---------------------------------------------------------------------------
# Authentication: Login (Unified Standard Password & First-Time Brevo OTP)
# ---------------------------------------------------------------------------

@never_cache
def login_view(request):
    """
    Unified Login View:
    - First login: user enters institutional email and the 6-digit OTP received via Brevo.
      Validates OTP, creates restricted session, and redirects to Set Permanent Password.
    - Subsequent logins: user enters institutional email and permanent password.
      Authenticates directly and redirects to role dashboard without asking for OTP.
    """
    if request.user.is_authenticated:
        if request.session.get('requires_password_update') or not getattr(request.user, 'is_password_set', True):
            return redirect('accounts:set_password')
        return redirect('accounts:dashboard')

    email_param = request.GET.get('email', '').strip()
    registered = request.GET.get('registered')
    initial_data = {'username': email_param} if email_param else None

    form = LoginForm(
        request.POST or None,
        initial=initial_data,
        pending_student=request.session.get('pending_student_registration'),
    )
    if request.method == 'POST' and form.is_valid():
        user = form.cleaned_data['user']
        requires_password_setup = form.cleaned_data.get('requires_password_setup', False)
        if form.cleaned_data.get('consumed_pending_student'):
            request.session.pop('pending_student_registration', None)
            request.session.pop('student_reg_email', None)

        login(request, user)

        if requires_password_setup or not user.is_password_set:
            request.session['requires_password_update'] = True
            messages.info(
                request,
                "First-time authentication verified! Please establish your permanent account password."
            )
            return redirect('accounts:set_password')

        messages.success(request, f"Welcome back, {user.get_full_name() or user.username}!")
        next_url = request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('accounts:dashboard')

    return render(request, 'accounts/login.html', {
        'form': form,
        'email_hint': email_param,
        'registered': registered,
    })


def logout_view(request):
    """Log out and redirect to login page with notice."""
    logout(request)
    messages.info(request, 'You have been logged out successfully.')
    return redirect('accounts:login')


# ---------------------------------------------------------------------------
# Check Email & Student OTP Verification Page
# ---------------------------------------------------------------------------

@never_cache
def check_email_view(request):
    """
    Check Email instructions and OTP verification page following Student registration.
    Displays instructions for checking email, allows direct 6-digit OTP verification
    to activate the pending student account and proceed to Set Your Own Password,
    or navigating to first-time login with email + 6-digit OTP.
    """
    if request.user.is_authenticated:
        if request.session.get('requires_password_update') or not getattr(request.user, 'is_password_set', True):
            return redirect('accounts:set_password')
        return redirect('accounts:dashboard')

    email = (request.GET.get('email') or request.POST.get('email') or request.session.get('student_reg_email', '')).strip().lower()
    form = VerifyOTPForm(request.POST or None, email=email, purpose=EmailOTP.Purpose.REGISTRATION)

    if request.method == 'POST':
        if not email:
            messages.error(request, "No registration email found. Please register again.")
            return redirect('accounts:register_student')

        if form.is_valid():
            pending_payload = request.session.get('pending_student_registration')
            with transaction.atomic():
                student_user = User.objects.filter(
                    email__iexact=email,
                    role=User.Role.STUDENT,
                ).select_related('student_profile').first()

                if student_user is None and isinstance(pending_payload, dict) and (pending_payload.get('email') or '').lower() == email:
                    try:
                        student_user = StudentRegistrationForm.create_student_from_payload(
                            pending_payload,
                            is_active=True,
                        )
                    except ValidationError as exc:
                        messages.error(request, exc.messages[0] if exc.messages else "Could not complete registration.")
                        return redirect('accounts:register_student')
                elif not student_user or not hasattr(student_user, 'student_profile'):
                    messages.error(request, "Student registration record not found or expired. Please register again.")
                    return redirect('accounts:register_student')
                elif not student_user.is_active:
                    student_user.is_active = True
                    student_user.save(update_fields=['is_active'])

            request.session.pop('pending_student_registration', None)
            request.session.pop('student_reg_email', None)
            login(request, student_user)
            request.session['requires_password_update'] = True
            messages.success(
                request,
                "Email verified successfully! Your student account is now active. Please set your permanent password."
            )
            return redirect('accounts:set_password')

    return render(request, 'accounts/check_email.html', {
        'email': email,
        'form': form,
    })


# ---------------------------------------------------------------------------
# Registration Entrypoints (Student & Staff Public Registration)
# ---------------------------------------------------------------------------

def register_view(request):
    """
    Registration Entrypoint:
    Displays public registration options for Student and Staff accounts,
    or delegates direct student POST submissions.
    Security: Never auto-provisions privileged staff roles.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    if request.method == 'POST' and 'roll_number' in request.POST:
        return register_student(request)

    return render(request, 'accounts/register.html')


def verify_otp_view(request):
    """
    Legacy registration OTP route: redirects safely to Check Your Email or Staff OTP verification.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    if request.session.get('staff_reg_email'):
        return redirect('accounts:verify_staff_otp')

    email = (request.GET.get('email') or request.session.get('student_reg_email') or request.session.get('reg_email') or '').strip().lower()
    if email:
        return redirect(f"{reverse('accounts:check_email')}?email={email}")
    return redirect('accounts:register')


def resend_otp_view(request):
    """
    Allows resending an OTP code with 60-second cooldown enforcement
    for pending student registration or pending staff email verification.
    """
    purpose_param = (request.POST.get('purpose') or '').strip()
    is_staff_flow = (
        purpose_param == EmailOTP.Purpose.STAFF_EMAIL_VERIFICATION
        or bool(request.session.get('staff_reg_email') and not request.POST.get('email'))
    )

    email = (
        request.POST.get('email')
        or (request.session.get('staff_reg_email') if is_staff_flow else request.session.get('student_reg_email'))
        or request.GET.get('email', '')
    ).strip().lower()

    if not email:
        messages.error(request, "No registration in progress. Please submit your registration details first.")
        return redirect('accounts:register')

    ip_addr = get_client_ip(request)
    purpose = EmailOTP.Purpose.STAFF_EMAIL_VERIFICATION if is_staff_flow else EmailOTP.Purpose.REGISTRATION
    user = User.objects.filter(email__iexact=email).first() if not is_staff_flow else None

    success, message, _ = create_and_send_otp(
        email=email,
        purpose=purpose,
        user=user,
        ip_address=ip_addr,
    )

    if success:
        messages.success(request, f"A fresh 6-digit verification code has been sent to {email}.")
    else:
        messages.error(request, message)

    if is_staff_flow:
        return redirect(f"{reverse('accounts:verify_staff_otp')}?email={email}")
    return redirect(f"{reverse('accounts:check_email')}?email={email}")


def complete_registration_view(request):
    """
    Legacy endpoint locked down: public users cannot bypass Student or Staff
    registration/approval flows via this route.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')
    messages.info(request, "Please use the Student or Staff registration portal.")
    return redirect('accounts:register')


@never_cache
def register_student(request):
    """
    Public Student Registration Page (ASM Institution).
    Validates registration details, stores pending data in session (without creating
    a DB User row until OTP verification succeeds), dispatches a 6-digit Brevo OTP,
    and redirects to Check Your Email.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    form = StudentRegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        payload = form.to_pending_payload()
        email = payload['email']
        ip_addr = get_client_ip(request)
        request.session['pending_student_registration'] = payload
        request.session['student_reg_email'] = email

        # Dispatch 6-digit OTP via Brevo before creating any account record in DB
        success, message, _ = create_and_send_otp(
            email=email,
            purpose=EmailOTP.Purpose.REGISTRATION,
            user=None,
            ip_address=ip_addr,
        )

        if success:
            messages.success(
                request,
                f"A 6-digit verification code has been dispatched to {email}. Verify your OTP to activate your student account."
            )
        else:
            messages.warning(
                request,
                f"Your account has not been created yet because email delivery encountered an issue: {message} Please use Resend Verification Code."
            )

        return redirect(f"{reverse('accounts:check_email')}?email={email}")

    return render(request, 'accounts/register_student.html', {'form': form})


@never_cache
def register_staff(request):
    """
    Public Staff Registration Page (ASM Institution).
    Allows prospective Mentor, Class Teacher, or HOD applicants to submit their details
    without requiring an existing login.

    Security:
    - Never creates an active User or StaffProfile directly.
    - Stores a StaffRegistrationRequest (PENDING_EMAIL_VERIFICATION), sends Brevo OTP,
      and redirects to email OTP verification before entering PENDING_ADMIN_APPROVAL.
    - If an authenticated HOD/Superuser posts AdminStaffCreationForm data, preserves admin provisioning.
    """
    if request.user.is_authenticated:
        if (request.user.role == User.Role.HOD or request.user.is_superuser) and request.method == 'POST' and 'staff_id' in request.POST:
            from .forms import AdminStaffCreationForm
            admin_form = AdminStaffCreationForm(request.POST)
            if admin_form.is_valid():
                user = admin_form.save()
                ip_addr = get_client_ip(request)
                success, message, _ = create_and_send_otp(
                    email=user.email,
                    purpose=EmailOTP.Purpose.REGISTRATION,
                    user=user,
                    ip_address=ip_addr,
                )
                if success:
                    messages.success(
                        request,
                        f"Staff account for {user.get_full_name() or user.username} created successfully! "
                        f"An activation OTP has been dispatched to {user.email}."
                    )
                else:
                    messages.warning(request, f"Staff account created, but email notification failed: {message}")
                return redirect('staff:hod_staff')
            return render(request, 'staff/hod/create_staff.html', {'form': admin_form})
        return redirect('accounts:dashboard')

    initial_data = None
    selected_staff_key = request.GET.get('staff_member', '').strip()
    if request.method == 'GET' and selected_staff_key in STAFF_DIRECTORY_MAP:
        entry = STAFF_DIRECTORY_MAP[selected_staff_key]
        initial_data = {
            'staff_member': selected_staff_key,
            'full_name': entry['full_name'],
            'official_email': entry['email'],
            'mobile_number': entry['mobile'],
        }

    form = PublicStaffRegistrationForm(request.POST or None, initial=initial_data)
    if request.method == 'POST' and form.is_valid():
        staff_req = form.save()
        ip_addr = get_client_ip(request)

        request.session['staff_reg_request_id'] = staff_req.id
        request.session['staff_reg_email'] = staff_req.official_email

        success, message, _ = create_and_send_otp(
            email=staff_req.official_email,
            purpose=EmailOTP.Purpose.STAFF_EMAIL_VERIFICATION,
            ip_address=ip_addr,
        )

        if success:
            messages.success(
                request,
                f"Staff registration details received! A 6-digit verification OTP has been sent to {staff_req.official_email}."
            )
        else:
            messages.warning(
                request,
                f"Registration request saved, but OTP email delivery encountered an issue: {message}. Please try resending the code."
            )

        return redirect(f"{reverse('accounts:verify_staff_otp')}?email={staff_req.official_email}")

    return render(request, 'accounts/register_staff.html', {
        'form': form,
        'staff_directory': STAFF_DIRECTORY_MAP,
    })


@never_cache
def verify_staff_otp_view(request):
    """
    Verifies the 6-digit Brevo OTP for a public staff registration request.
    On verification, updates status to PENDING_ADMIN_APPROVAL and displays the
    administrator approval notice without granting login or dashboard access.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    email = (
        request.GET.get('email')
        or request.POST.get('email')
        or request.session.get('staff_reg_email', '')
    ).strip().lower()

    if not email:
        messages.warning(request, "Please submit your staff registration details first.")
        return redirect('accounts:register_staff')

    staff_req = (
        StaffRegistrationRequest.objects
        .filter(official_email__iexact=email)
        .order_by('-created_at')
        .first()
    )

    if not staff_req:
        messages.error(request, "Staff registration request not found. Please register again.")
        return redirect('accounts:register_staff')

    if staff_req.status == StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL:
        return render(request, 'accounts/verify_staff_otp.html', {
            'email': email,
            'staff_req': staff_req,
            'awaiting_approval': True,
            'approval_message': (
                "Your email has been verified successfully. Your staff registration is awaiting "
                "administrator approval. You will receive an update after verification."
            ),
        })

    if staff_req.status in (StaffRegistrationRequest.Status.APPROVED, StaffRegistrationRequest.Status.REJECTED):
        return render(request, 'accounts/verify_staff_otp.html', {
            'email': email,
            'staff_req': staff_req,
            'awaiting_approval': False,
            'already_reviewed': True,
        })

    form = VerifyOTPForm(
        request.POST or None,
        email=email,
        purpose=EmailOTP.Purpose.STAFF_EMAIL_VERIFICATION,
    )

    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            locked_req = StaffRegistrationRequest.objects.select_for_update().get(pk=staff_req.pk)
            locked_req.email_verified = True
            if locked_req.status == StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION:
                locked_req.status = StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
            locked_req.save(update_fields=['email_verified', 'status', 'updated_at'])
            staff_req = locked_req

        request.session.pop('staff_reg_request_id', None)
        request.session.pop('staff_reg_email', None)

        approval_message = (
            "Your email has been verified successfully. Your staff registration is awaiting "
            "administrator approval. You will receive an update after verification."
        )
        messages.success(request, approval_message)
        return render(request, 'accounts/verify_staff_otp.html', {
            'email': email,
            'staff_req': staff_req,
            'awaiting_approval': True,
            'approval_message': approval_message,
        })

    return render(request, 'accounts/verify_staff_otp.html', {
        'form': form,
        'email': email,
        'staff_req': staff_req,
        'awaiting_approval': False,
    })


@never_cache
@login_required
def set_password_view(request):
    """
    Step 2: Mandatory Permanent Password Setup.
    Enforces password complexity (min 12 chars, uppercase, lowercase, numbers, special chars)
    and marks user setup complete (is_password_set=True).
    """
    # Security guard: never allow unapproved or inactive staff to set password
    if not request.user.is_superuser and request.user.role in (User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD):
        if not request.user.is_active or is_unapproved_staff_user(request.user):
            logout(request)
            messages.error(request, "Your staff account is not approved for access.")
            return redirect('accounts:login')

    if request.user.is_password_set and not request.session.get('requires_password_update'):
        return redirect('accounts:dashboard')

    from .forms import SetPasswordForm
    form = SetPasswordForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        request.session.pop('requires_password_update', None)
        messages.success(
            request,
            "Your permanent password has been set successfully! Welcome to LeaveEase.",
        )
        if user.is_student:
            return redirect('accounts:student_dashboard')
        elif user.is_mentor:
            return redirect('accounts:mentor_dashboard')
        elif user.is_class_teacher:
            return redirect('accounts:class_teacher_dashboard')
        elif user.is_hod:
            return redirect('accounts:hod_dashboard')
        return redirect('accounts:dashboard')

    return render(request, 'accounts/update_password.html', {'form': form})

update_password_view = set_password_view


@never_cache
def forgot_password_view(request):
    """
    Forgot Password Step 1: User submits email to receive a password reset OTP.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    form = ForgotPasswordForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email']
        user = User.objects.filter(email__iexact=email).first()
        ip_addr = get_client_ip(request)

        success, message, _ = create_and_send_otp(
            email=email,
            purpose=EmailOTP.Purpose.PASSWORD_RESET,
            user=user,
            ip_address=ip_addr,
        )

        if success:
            messages.success(
                request,
                f"A 6-digit password reset code has been sent to {email}. "
                "Please enter it below to set your new password.",
            )
            return redirect(f"{reverse('accounts:reset_password')}?email={email}")
        else:
            messages.error(request, message)
            form.add_error('email', message)

    return render(request, 'accounts/forgot_password.html', {'form': form})


@never_cache
def reset_password_view(request):
    """
    Forgot Password Step 2: User verifies reset OTP and updates their password.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    email = (request.GET.get('email') or request.POST.get('email') or '').strip().lower()
    initial_data = {'email': email} if email else {}

    form = ResetPasswordForm(request.POST or None, initial=initial_data)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(
            request,
            "Your password has been reset successfully! Please log in with your new password.",
        )
        return redirect(f"{reverse('accounts:login')}?email={email}")

    return render(request, 'accounts/reset_password.html', {
        'form': form,
        'email': email,
    })


# ---------------------------------------------------------------------------
# Dashboards (Role-based dispatch & dedicated views)
# ---------------------------------------------------------------------------

def _get_direct_dashboard_url_name(user) -> str:
    """
    Resolves the final dashboard URL name in a single hop so logins and
    `/accounts/dashboard/` never chain 2-3 sequential HTTP 302 redirects.
    """
    if user.is_hod or (user.is_superuser and not StudentProfile.objects.filter(user=user).exists()):
        return 'staff:hod_overview'
    elif user.is_student:
        return 'students:overview'
    elif user.is_mentor:
        return 'staff:mentor_overview'
    elif user.is_class_teacher:
        return 'staff:teacher_overview'
    elif user.is_superuser:
        return 'admin:index'
    return 'accounts:profile'


@login_required
def dashboard(request):
    """
    Central router that redirects each authenticated user directly to their role-specific dashboard.
    Intercepts users requiring permanent password creation and routes to set_password.
    """
    if request.session.get('requires_password_update') or not getattr(request.user, 'is_password_set', True):
        return redirect('accounts:set_password')

    return redirect(_get_direct_dashboard_url_name(request.user))


@login_required
@role_required(User.Role.STUDENT)
def student_dashboard(request):
    """Dashboard entrypoint for students: routes to complete student dashboard."""
    return redirect('students:overview')


@login_required
@role_required(User.Role.MENTOR, User.Role.CLASS_TEACHER)
def mentor_dashboard(request):
    """Dashboard entrypoint for Mentors: routes to complete Mentor dashboard."""
    return redirect('staff:mentor_overview')


@login_required
@role_required(User.Role.CLASS_TEACHER)
def class_teacher_dashboard(request):
    """Dashboard entrypoint for Class Teachers: routes to complete Class Teacher dashboard."""
    return redirect('staff:teacher_overview')


@login_required
@role_required(User.Role.HOD)
def hod_dashboard(request):
    """Dashboard view restricted to HOD (routes to complete HOD Dashboard)."""
    return redirect('staff:hod_overview')


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------

@login_required
def profile_view(request):
    """View and edit own profile for Students (delegated) and Staff / Admin."""
    user = request.user
    context = {'user': user}

    if user.is_student:
        try:
            _ = user.student_profile
            return redirect('students:profile')
        except User.student_profile.RelatedObjectDoesNotExist:
            return render(request, 'accounts/profile.html', context)

    staff_profile = StaffProfile.objects.select_related('department').filter(user=user).first()
    is_edit_mode = request.GET.get('edit') == '1'
    form = StaffMyProfileForm(
        request.POST or None,
        request.FILES or None,
        user=user,
        staff_profile=staff_profile,
    )
    if request.method == 'POST':
        if form.is_valid():
            form.save()
            messages.success(request, 'Your profile details and photograph have been updated successfully.')
            return redirect('accounts:profile')
        is_edit_mode = True
        messages.error(request, 'Please correct the errors below before saving.')

    context['profile'] = staff_profile
    context['form'] = form
    context['is_edit_mode'] = is_edit_mode
    context['active_section'] = 'profile'
    return render(request, 'accounts/profile.html', context)

