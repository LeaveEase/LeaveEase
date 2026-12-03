"""
accounts/forms.py
=================
Forms for user registration, login, and profile management.

Forms
-----
- **LoginForm** : Username + password authentication.
- **StudentRegistrationForm** : Creates a User (role=STUDENT) and a
  linked StudentProfile in one step.
- **StaffRegistrationForm** : Creates a User (role=MENTOR/CT/HOD) and a
  linked StaffProfile. Intended for HOD / admin use.
- **StudentProfileForm** : Lets students update their own profile.
"""

import re

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.db import transaction

from accounts.models import Department, EmailOTP, StaffRegistrationRequest, User, is_unapproved_staff_user
from students.models import StudentProfile
from staff.models import StaffProfile


# ---------------------------------------------------------------------------
# Configured Academic Options & Shared Validation Helpers
# ---------------------------------------------------------------------------

CONFIGURED_ACADEMIC_YEARS = [
    ('1st Year', '1st Year'),
    ('2nd Year', '2nd Year'),
]

CONFIGURED_CLASS_DIVISIONS = [
    ('A', 'Division A'),
    ('B', 'Division B'),
    ('C', 'Division C'),
]

CONFIGURED_BATCHES = [
    ('2026-2028', '2026-2028'),
    ('2025-2027', '2025-2027'),
    ('2024-2026', '2024-2026'),
    ('2023-2027', '2023-2027'),
]


def validate_person_name(raw_name: str) -> str:
    """Validates a full name (must contain alphabetic characters only; digits are rejected)."""
    name = (raw_name or '').strip()
    if len(name) < 2:
        raise forms.ValidationError('Please enter a valid full name (at least 2 characters).')
    if re.search(r'\d', name):
        raise forms.ValidationError('Full Name must contain characters only; numbers are not allowed.')
    if not re.match(r"^[A-Za-z][A-Za-z\s.'-]{1,149}$", name) or len(re.findall(r'[A-Za-z]', name)) < 2:
        raise forms.ValidationError('Full Name must contain valid alphabetic characters only.')
    return ' '.join(name.split())


def validate_indian_mobile(raw_mobile: str) -> str:
    """Normalizes and validates a 10-digit Indian mobile number (digits only)."""
    raw = (raw_mobile or '').strip()
    if re.search(r'[A-Za-z]', raw) or not re.match(r'^[\d\s\-+]+$', raw):
        raise forms.ValidationError('Mobile number must contain numbers only; text or characters are not allowed.')
    num = re.sub(r'[\s\-+]', '', raw)
    if num.startswith('91') and len(num) == 12:
        num = num[2:]
    if not re.match(r'^[6-9]\d{9}$', num):
        raise forms.ValidationError('Enter a valid 10-digit Indian mobile number (numbers only, e.g. 9876543210).')
    return num


def split_full_name(full_name: str):
    """Splits full_name into (first_name, last_name)."""
    parts = full_name.strip().split(' ', 1)
    return parts[0], (parts[1] if len(parts) > 1 else '')


def generate_unique_username(base_email: str) -> str:
    """Generates a unique username derived from email."""
    username = base_email
    counter = 1
    while User.objects.filter(username__iexact=username).exists():
        username = f"{base_email}_{counter}"
        counter += 1
    return username


# ---------------------------------------------------------------------------
# Registration Request (Step 1: Email OTP Registration)
# ---------------------------------------------------------------------------

class RegistrationRequestForm(forms.Form):
    """
    Step 1: Public Registration Form.
    Accepts College Email Address and validates institutional authorization.
    """

    email = forms.EmailField(
        label='College Email Address',
        max_length=254,
        widget=forms.EmailInput(attrs={
            'placeholder': 'Enter your official college email (e.g. name@asmedu.org)',
            'autofocus': True,
        }),
    )

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        from accounts.services.roster_service import determine_institutional_eligibility

        # Check if already registered with a completed password
        existing = User.objects.filter(email__iexact=email, is_active=True).first()
        if existing and getattr(existing, 'is_password_set', True):
            raise forms.ValidationError(
                'An account with this email is already registered. Please log in or reset your password.'
            )

        # Check institutional authorization
        is_eligible, role_or_reason, meta = determine_institutional_eligibility(email)
        if not is_eligible:
            raise forms.ValidationError(role_or_reason)

        self.cleaned_data['resolved_role'] = role_or_reason
        self.cleaned_data['resolved_meta'] = meta
        return email


# ---------------------------------------------------------------------------
# Login (Standard Username / College Email + Permanent Password)
# ---------------------------------------------------------------------------

class LoginForm(forms.Form):
    """
    Standard Login Form:
    Authenticates with Username or College Email + Password.
    Login flow remains standard; OTP is reserved exclusively for Registration.
    """

    username = forms.CharField(
        label='Username',
        max_length=150,
        widget=forms.TextInput(attrs={
            'placeholder': 'Username or College Email',
            'autofocus': True,
        }),
    )
    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Password',
        }),
    )

    def __init__(self, *args, pending_student=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending_student = pending_student if isinstance(pending_student, dict) else None

    def clean(self):
        cleaned = super().clean()
        identifier = (cleaned.get('username') or '').strip()
        secret = (cleaned.get('password') or '').strip()

        if not identifier or not secret:
            return cleaned

        # Locate existing user by username or email
        existing_user = (
            User.objects.filter(username__iexact=identifier).first()
            or User.objects.filter(email__iexact=identifier).first()
        )

        if existing_user is None:
            # First-time student verification via Email + 6-digit OTP when pending in session
            if self.pending_student and (self.pending_student.get('email') or '').lower() == identifier.lower():
                from accounts.services.otp_service import verify_otp
                pending_email = self.pending_student['email']
                is_valid, msg, _ = verify_otp(pending_email, secret)
                if not is_valid:
                    raise forms.ValidationError(
                        msg or 'Invalid or expired 6-digit verification OTP. If your code expired, please request a new one.'
                    )
                try:
                    created_user = StudentRegistrationForm.create_student_from_payload(
                        self.pending_student,
                        is_active=True,
                    )
                except forms.ValidationError as exc:
                    raise forms.ValidationError(exc.messages[0] if exc.messages else 'Registration could not be completed.')
                cleaned['user'] = created_user
                cleaned['requires_password_setup'] = True
                cleaned['consumed_pending_student'] = True
                return cleaned

            # Surface safe status messages for pending or rejected public staff registrations
            staff_req = (
                StaffRegistrationRequest.objects
                .filter(official_email__iexact=identifier)
                .order_by('-created_at')
                .first()
            )
            if staff_req:
                if staff_req.status == StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION:
                    raise forms.ValidationError(
                        'Please verify your email address using the 6-digit OTP sent to your official email.'
                    )
                if staff_req.status == StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL:
                    raise forms.ValidationError(
                        'Your staff registration is awaiting administrator approval. You cannot log in yet.'
                    )
                if staff_req.status == StaffRegistrationRequest.Status.REJECTED:
                    raise forms.ValidationError(
                        'Your staff registration request was not approved. Please contact the administrator.'
                    )
            raise forms.ValidationError('Invalid email/username or password.')

        if getattr(existing_user, 'is_deleted', False):
            raise forms.ValidationError(
                'This account has been deactivated or removed. Contact the administrator.'
            )

        # Block any staff user linked to a non-approved registration request or inactive status
        if existing_user.role in (User.Role.MENTOR, User.Role.CLASS_TEACHER, User.Role.HOD):
            if is_unapproved_staff_user(existing_user):
                raise forms.ValidationError(
                    'Your staff account is not approved for login.'
                )
            if not existing_user.is_active:
                raise forms.ValidationError('This account is inactive.')

        # Pending-verification student (is_active=False, is_password_set=False) activates only on valid OTP
        is_pending_student = (
            existing_user.role == User.Role.STUDENT
            and not existing_user.is_active
            and not getattr(existing_user, 'is_password_set', True)
            and hasattr(existing_user, 'student_profile')
        )

        if not existing_user.is_active and not is_pending_student:
            raise forms.ValidationError('This account is inactive.')

        # FIRST LOGIN VIA BREVO OTP: If permanent password has not been established yet
        if not getattr(existing_user, 'is_password_set', True):
            from accounts.services.otp_service import verify_otp
            is_valid, msg, otp_rec = verify_otp(existing_user.email, secret)
            if not is_valid:
                raise forms.ValidationError(
                    msg or 'Invalid or expired 6-digit verification OTP. If your code expired, please request a new one.'
                )
            if is_pending_student:
                with transaction.atomic():
                    existing_user.is_active = True
                    existing_user.save(update_fields=['is_active'])
            cleaned['user'] = existing_user
            cleaned['requires_password_setup'] = True
            return cleaned

        # STANDARD PERMANENT PASSWORD AUTHENTICATION
        user = authenticate(username=existing_user.username, password=secret)
        if user is None:
            raise forms.ValidationError('Invalid email/username or password.')

        if not user.is_active:
            raise forms.ValidationError('This account is inactive.')

        cleaned['user'] = user
        cleaned['requires_password_setup'] = False
        return cleaned


# ---------------------------------------------------------------------------
# Verify OTP Form (Step 2 of Registration)
# ---------------------------------------------------------------------------

class VerifyOTPForm(forms.Form):
    """
    Step 2: OTP Verification Form for Registration.
    """

    otp = forms.CharField(
        label='Verification Code (OTP)',
        max_length=6,
        min_length=6,
        widget=forms.TextInput(attrs={
            'placeholder': '6-digit OTP',
            'maxlength': '6',
            'autocomplete': 'one-time-code',
            'autofocus': True,
            'style': 'letter-spacing: 6px; font-weight: 700; font-size: 1.3rem; text-align: center;',
        }),
    )

    def __init__(self, *args, email=None, purpose=EmailOTP.Purpose.REGISTRATION, **kwargs):
        super().__init__(*args, **kwargs)
        self.email = email
        self.purpose = purpose

    def clean_otp(self):
        otp = self.cleaned_data['otp'].strip()
        if not self.email:
            raise forms.ValidationError('Session expired. Please start registration again.')

        from accounts.services.otp_service import verify_otp

        is_valid, msg, otp_record = verify_otp(
            self.email, otp, purpose=self.purpose
        )
        if not is_valid:
            raise forms.ValidationError(msg)

        self.cleaned_data['otp_record'] = otp_record
        return otp


# ---------------------------------------------------------------------------
# Update Password & Set Permanent Password (First-Time Login Security Setup)
# ---------------------------------------------------------------------------

class UpdatePasswordForm(forms.Form):
    """
    Mandatory Permanent Password Setup Form.
    Enforces minimum 12 characters, uppercase letter, lowercase letter, digit,
    special character, matching confirmation, and Django password validators.
    """

    new_password = forms.CharField(
        label='New Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Enter new password (min. 12 characters)',
            'autofocus': True,
        }),
    )
    confirm_password = forms.CharField(
        label='Confirm Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Confirm your password',
        }),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean(self):
        import re
        cleaned = super().clean()
        pw = cleaned.get('new_password')
        cpw = cleaned.get('confirm_password')

        if pw and cpw:
            if pw != cpw:
                self.add_error('confirm_password', 'Passwords do not match.')

            if len(pw) < 12:
                self.add_error('new_password', 'Password must be at least 12 characters long.')
            elif not re.search(r'[A-Z]', pw):
                self.add_error('new_password', 'Password must contain at least one uppercase letter (A-Z).')
            elif not re.search(r'[a-z]', pw):
                self.add_error('new_password', 'Password must contain at least one lowercase letter (a-z).')
            elif not re.search(r'[0-9]', pw):
                self.add_error('new_password', 'Password must contain at least one digit (0-9).')
            elif not re.search(r'[^A-Za-z0-9]', pw):
                self.add_error('new_password', 'Password must contain at least one special character.')

            # Run Django built-in validators (common passwords, user attribute similarity, etc.)
            if self.user:
                try:
                    validate_password(pw, user=self.user)
                except forms.ValidationError as e:
                    self.add_error('new_password', e)

        return cleaned

    def save(self):
        if not self.user:
            raise ValueError('User must be provided to save updated password.')
        pw = self.cleaned_data['new_password']
        self.user.set_password(pw)
        self.user.is_password_set = True
        self.user.save()
        return self.user


SetPasswordForm = UpdatePasswordForm


# ---------------------------------------------------------------------------
# Forgot Password & Reset Password Workflow
# ---------------------------------------------------------------------------

class ForgotPasswordForm(forms.Form):
    """
    Step 1 of Forgot Password: User enters college email to receive an OTP.
    """

    email = forms.EmailField(
        label='College Email Address',
        widget=forms.EmailInput(attrs={
            'placeholder': 'Enter your registered college email',
            'autofocus': True,
        }),
    )

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if not User.objects.filter(email__iexact=email, is_active=True).exists():
            raise forms.ValidationError('No active account found with this email address.')
        return email


class ResetPasswordForm(forms.Form):
    """
    Step 2 of Forgot Password: User inputs OTP and sets new password.
    """

    email = forms.EmailField(widget=forms.HiddenInput())
    otp = forms.CharField(
        label='6-Digit Verification Code (OTP)',
        max_length=6,
        min_length=6,
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter 6-digit OTP',
            'autofocus': True,
            'maxlength': '6',
        }),
    )
    new_password = forms.CharField(
        label='New Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Enter new password (min. 8 characters)',
        }),
    )
    confirm_password = forms.CharField(
        label='Confirm New Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Confirm your new password',
        }),
    )

    def clean(self):
        import re
        from accounts.services.otp_service import verify_otp
        from accounts.models import EmailOTP

        cleaned = super().clean()
        email = cleaned.get('email', '').strip().lower()
        otp = cleaned.get('otp', '').strip()
        pw = cleaned.get('new_password')
        cpw = cleaned.get('confirm_password')

        if email and otp:
            is_valid, msg, _ = verify_otp(email, otp, purpose=EmailOTP.Purpose.PASSWORD_RESET)
            if not is_valid:
                self.add_error('otp', msg)

        if pw and cpw:
            if pw != cpw:
                self.add_error('confirm_password', 'Passwords do not match.')

            if len(pw) < 8:
                self.add_error('new_password', 'Password must be at least 8 characters long.')
            elif not re.search(r'[A-Z]', pw):
                self.add_error('new_password', 'Password must contain at least one uppercase letter (A-Z).')
            elif not re.search(r'[a-z]', pw):
                self.add_error('new_password', 'Password must contain at least one lowercase letter (a-z).')
            elif not re.search(r'[0-9]', pw):
                self.add_error('new_password', 'Password must contain at least one digit (0-9).')
            elif not re.search(r'[^A-Za-z0-9]', pw):
                self.add_error('new_password', 'Password must contain at least one special character.')

            user = User.objects.filter(email__iexact=email).first()
            if user:
                try:
                    validate_password(pw, user=user)
                except forms.ValidationError as e:
                    self.add_error('new_password', e)

        return cleaned

    def save(self):
        email = self.cleaned_data['email'].strip().lower()
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            raise ValueError('User matching email does not exist.')
        pw = self.cleaned_data['new_password']
        user.set_password(pw)
        user.is_password_set = True
        user.save()
        return user



# ---------------------------------------------------------------------------
# Student Registration (Final Approved Specification)
# ---------------------------------------------------------------------------

class StudentRegistrationForm(forms.Form):
    """
    Final Student Registration Form for LeaveEase (ASM Institution).

    Sections:
    - SECTION A: Personal Information
      1. Full Name (Required, valid name)
      2. Institutional Email Address (Required, unique, verified via Brevo OTP)
    - SECTION B: Academic Information
      3. PRN / Enrollment Number (Required, unique, stored in roll_number)
      4. Course (Required, administrator-configured courses from Department)
      5. Academic Year (Required, administrator-configured academic years)
      6. Class / Division (Required, configured classes and divisions)
      7. Batch (Required, configured academic batches)
      8. Mentor Selection (Active institutional Mentor / Dual-role faculty)
      9. Class Teacher Selection (Active institutional Class Teacher)
    - SECTION C: Contact Information
      10. WhatsApp / Mobile Number (Required, 10-digit Indian mobile number)
    - SECTION D: Institution Details
      11. Institution (Fixed, non-editable default 'ASM Institution')
      12. Terms and Conditions (Required declaration checkbox)

    Strict Security Constraints:
    - Zero password fields (password is created on first login via Brevo OTP).
    - Mentor and Class Teacher dropdowns strictly filter active, non-deleted faculty roles only.
    """

    # SECTION A – PERSONAL INFORMATION
    full_name = forms.CharField(
        label='Full Name',
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter your full name',
            'autofocus': True,
            'pattern': r"[A-Za-z][A-Za-z\s.'-]{1,149}",
            'title': 'Full Name must contain characters only (numbers are not allowed).',
        }),
    )
    email = forms.EmailField(
        label='Institutional Email Address',
        max_length=254,
        required=True,
        widget=forms.EmailInput(attrs={
            'placeholder': 'name@asmedu.org',
        }),
    )

    # SECTION B – ACADEMIC INFORMATION
    roll_number = forms.CharField(
        label='Roll No',
        max_length=6,
        min_length=6,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'e.g. 263101',
            'maxlength': '6',
            'inputmode': 'numeric',
            'pattern': r'\d{6}',
            'title': 'Roll No must be exactly 6 digits (e.g. 263101).',
        }),
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(),
        label='Course',
        required=True,
        empty_label='- Select Course -',
    )
    academic_year = forms.ChoiceField(
        label='Academic Year',
        choices=CONFIGURED_ACADEMIC_YEARS,
        required=True,
        initial='1st Year',
    )
    section = forms.ChoiceField(
        label='Class / Division',
        choices=CONFIGURED_CLASS_DIVISIONS,
        required=True,
        initial='A',
    )
    batch = forms.ChoiceField(
        label='Batch',
        choices=CONFIGURED_BATCHES,
        required=True,
        initial='2026-2028',
    )
    mentor = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label='Select Mentor',
        required=False,
        empty_label='- Select Mentor -',
        error_messages={'required': 'Please select your Mentor.'},
    )
    class_teacher = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label='Select Class Teacher',
        required=False,
        empty_label='- Select Class Teacher -',
        error_messages={'required': 'Please select your Class Teacher.'},
    )

    # SECTION C – CONTACT INFORMATION
    whatsapp_number = forms.CharField(
        label='WhatsApp / Mobile Number',
        max_length=15,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': '10-digit mobile number',
            'maxlength': '10',
            'inputmode': 'numeric',
            'pattern': r'[6-9]\d{9}',
            'title': 'Enter a valid 10-digit mobile number (numbers only).',
        }),
    )

    # SECTION D – INSTITUTION DETAILS
    institution = forms.CharField(
        label='Institution',
        initial='ASM Institution',
        required=False,
        disabled=True,
        widget=forms.TextInput(attrs={
            'readonly': 'readonly',
            'value': 'ASM Institution',
        }),
    )
    terms_accepted = forms.BooleanField(
        label='I declare that the information provided is correct and belongs to me as a student of ASM Institution.',
        required=True,
        error_messages={
            'required': 'You must accept the terms and conditions to proceed with registration.'
        },
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.all().order_by('name')
        self.fields['department'].label_from_instance = lambda d: f"{d.name} ({d.code})"
        mca_dept = Department.objects.filter(code='MCA').first() or Department.objects.first()
        if mca_dept and not self.initial.get('department'):
            self.fields['department'].initial = mca_dept

        mentor_qs = User.objects.filter(
            role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER],
            is_active=True,
            is_deleted=False,
        ).order_by('first_name', 'last_name', 'username')
        ct_qs = User.objects.filter(
            role=User.Role.CLASS_TEACHER,
            is_active=True,
            is_deleted=False,
        ).order_by('first_name', 'last_name', 'username')

        self.fields['mentor'].queryset = mentor_qs
        self.fields['mentor'].label_from_instance = (
            lambda u: f"{u.get_full_name() or u.username}"
            + (" (Class Teacher / Mentor)" if u.role == User.Role.CLASS_TEACHER else "")
        )
        self.fields['mentor'].required = mentor_qs.exists()

        self.fields['class_teacher'].queryset = ct_qs
        self.fields['class_teacher'].label_from_instance = lambda u: u.get_full_name() or u.username
        self.fields['class_teacher'].required = ct_qs.exists()

    def clean_full_name(self):
        return validate_person_name(self.cleaned_data['full_name'])

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this institutional email is already registered.')
        if StaffRegistrationRequest.objects.filter(
            official_email__iexact=email
        ).exclude(status=StaffRegistrationRequest.Status.REJECTED).exists():
            raise forms.ValidationError('This email address is already associated with an existing registration.')
        return email

    def clean_roll_number(self):
        roll = self.cleaned_data['roll_number'].strip()
        if not roll:
            raise forms.ValidationError('Roll No is required.')
        if not re.match(r'^\d{6}$', roll):
            raise forms.ValidationError('Roll No must be exactly 6 digits (e.g. 263101).')
        if StudentProfile.objects.filter(roll_number__iexact=roll).exists():
            raise forms.ValidationError('A student with this Roll No is already registered.')
        return roll

    def clean_whatsapp_number(self):
        return validate_indian_mobile(self.cleaned_data['whatsapp_number'])

    def to_pending_payload(self) -> dict:
        """Return a JSON-serializable registration payload without writing to the database."""
        cd = self.cleaned_data
        return {
            'full_name': cd['full_name'],
            'email': cd['email'],
            'roll_number': cd['roll_number'],
            'department_id': cd['department'].pk,
            'academic_year': cd['academic_year'],
            'section': cd['section'],
            'batch': cd['batch'],
            'mentor_id': cd['mentor'].pk if cd.get('mentor') else None,
            'class_teacher_id': cd['class_teacher'].pk if cd.get('class_teacher') else None,
            'whatsapp_number': cd['whatsapp_number'],
        }

    @classmethod
    def create_student_from_payload(cls, payload: dict, *, is_active: bool = True):
        """
        Persist User, StudentProfile, and initial AttendanceRecord atomically
        once OTP verification has succeeded.
        """
        from attendance.models import AttendanceRecord

        email = (payload.get('email') or '').strip().lower()
        roll_number = (payload.get('roll_number') or '').strip()
        department = Department.objects.filter(pk=payload.get('department_id')).first()
        if not department:
            raise forms.ValidationError('Selected department no longer exists. Please register again.')

        mentor = None
        if payload.get('mentor_id'):
            mentor = User.objects.filter(
                pk=payload['mentor_id'],
                role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER],
                is_active=True,
                is_deleted=False,
            ).first()

        class_teacher = None
        if payload.get('class_teacher_id'):
            class_teacher = User.objects.filter(
                pk=payload['class_teacher_id'],
                role=User.Role.CLASS_TEACHER,
                is_active=True,
                is_deleted=False,
            ).first()

        first_name, last_name = split_full_name(payload.get('full_name', ''))
        username = generate_unique_username(email)

        with transaction.atomic():
            if User.objects.filter(email__iexact=email).exists():
                raise forms.ValidationError('An account with this institutional email is already registered.')
            if StudentProfile.objects.filter(roll_number__iexact=roll_number).exists():
                raise forms.ValidationError('A student with this Roll No is already registered.')

            user = User(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                role=User.Role.STUDENT,
                is_active=is_active,
                is_password_set=False,
                is_staff=False,
                is_superuser=False,
            )
            user.set_unusable_password()
            user.save()

            profile = StudentProfile.objects.create(
                user=user,
                department=department,
                roll_number=roll_number,
                academic_year=payload['academic_year'],
                section=payload['section'],
                batch=payload['batch'],
                whatsapp_number=payload['whatsapp_number'],
                mentor=mentor,
                class_teacher=class_teacher,
            )

            AttendanceRecord.objects.get_or_create(
                student=profile,
                defaults={'total_classes': 100, 'attended_classes': 85}
            )

        return user

    def save(self):
        return self.create_student_from_payload(self.to_pending_payload(), is_active=False)


FinalStudentRegistrationForm = StudentRegistrationForm


# ---------------------------------------------------------------------------
# Public Staff Registration Form (Requires Email OTP + Admin Approval)
# ---------------------------------------------------------------------------

STAFF_DIRECTORY = [
    {
        'key': 'milind_deshkar',
        'full_name': 'Prof. Milind Deshkar',
        'email': 'milinddeshkar@asmedu.org',
        'mobile': '9503054057',
    },
    {
        'key': 'leena_patil',
        'full_name': 'Prof. Leena Patil',
        'email': 'leenapatil@asmedu.org',
        'mobile': '8308829227',
    },
    {
        'key': 'sudhir_sitanagre',
        'full_name': 'Prof. Sudhir Sitanagre',
        'email': 'sudhirsitanagre@asmedu.org',
        'mobile': '7387011177',
    },
    {
        'key': 'vijaya_jadhav',
        'full_name': 'Prof. Vijaya Jadhav',
        'email': 'vijayajadhav@asmedu.org',
        'mobile': '7028732721',
    },
    {
        'key': 'prasad_mahamuni',
        'full_name': 'Prof. Prasad Mahamuni',
        'email': 'prasad.mahamuni@asmedu.org',
        'mobile': '8766936140',
    },
    {
        'key': 'prashant_kori',
        'full_name': 'Prof. Prashant Kori',
        'email': 'prashantkori@asmedu.org',
        'mobile': '9972401048',
    },
    {
        'key': 'ranjeeta_mondol',
        'full_name': 'Prof. Ranjeeta Mondol',
        'email': 'ranjeetamondol@asmedu.org',
        'mobile': '8269111525',
    },
    {
        'key': 'nandini_umap',
        'full_name': 'Prof. Nandini Umap',
        'email': 'nandiniumap@asmedu.org',
        'mobile': '9763651224',
    },
    {
        'key': 'shivani_dhabadge',
        'full_name': 'Prof. Shivani Dhabadge',
        'email': 'shivanidhabadge@asmedu.org',
        'mobile': '8421873082',
    },
    {
        'key': 'mrunali_koli',
        'full_name': 'Prof. Mrunali Koli',
        'email': 'mrunalikoli@asmedu.org',
        'mobile': '9767037183',
    },
    {
        'key': 'sanjana_pawale',
        'full_name': 'Prof. Sanjana Pawale',
        'email': 'sanjanapawale@asmedu.org',
        'mobile': '7722031638',
    },
    {
        'key': 'swati_sagar',
        'full_name': 'Prof. Swati Sagar',
        'email': 'swatisagar@asmedu.org',
        'mobile': '9860064323',
    },
    {
        'key': 'anjali_yeldi',
        'full_name': 'Prof. Anjali Yeldi',
        'email': 'anjaliyeldi@asmedu.org',
        'mobile': '8379988111',
    },
    {
        'key': 'sakshi_kulkarni',
        'full_name': 'Prof. Sakshi Kulkarni',
        'email': 'sakshilalekulkarni@asmedu.org',
        'mobile': '9075400918',
    },
]

STAFF_DIRECTORY_MAP = {item['key']: item for item in STAFF_DIRECTORY}

STAFF_DIRECTORY_CHOICES = (
    [('', '- Select Staff Name -')]
    + [(item['key'], item['full_name']) for item in STAFF_DIRECTORY]
    + [('other', 'Other Staff (Enter Manually)')]
)


class PublicStaffRegistrationForm(forms.Form):
    """
    Public Staff Registration Form for LeaveEase (ASM Institution).

    Includes a default Staff Name dropdown (14 faculty members) that automatically
    fetches Official College Email and Mobile Number, while also supporting manual entry.
    """

    # SECTION A – PERSONAL INFORMATION
    staff_member = forms.ChoiceField(
        label='Staff Name (Select from List)',
        choices=STAFF_DIRECTORY_CHOICES,
        required=False,
    )
    full_name = forms.CharField(
        label='Full Name',
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'Auto-filled on selecting name, or enter full name',
            'pattern': r"[A-Za-z][A-Za-z\s.'-]{1,149}",
            'title': 'Full Name must contain characters only (numbers are not allowed).',
        }),
    )
    official_email = forms.EmailField(
        label='Official College Email',
        max_length=254,
        required=False,
        widget=forms.EmailInput(attrs={
            'placeholder': 'faculty@asmedu.org',
        }),
    )
    employee_id = forms.CharField(
        label='Employee ID',
        max_length=30,
        required=True,
        widget=forms.TextInput(attrs={
            'placeholder': 'e.g. ASM-FAC-101',
        }),
    )

    # SECTION B – PROFESSIONAL INFORMATION
    requested_role = forms.ChoiceField(
        label='Designation / Requested Role',
        choices=[
            ('', '- Select Requested Role -'),
            (User.Role.MENTOR, 'Mentor'),
            (User.Role.CLASS_TEACHER, 'Class Teacher'),
            (StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER, 'Mentor & Class Teacher'),
            (User.Role.HOD, 'HOD'),
        ],
        required=True,
        help_text='Select "Mentor & Class Teacher" if you hold both roles.',
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(),
        label='Department',
        required=True,
        empty_label='- Select Department -',
    )
    mobile_number = forms.CharField(
        label='Mobile Number',
        max_length=15,
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': 'Auto-filled on selecting name, or 10-digit mobile',
            'maxlength': '10',
            'inputmode': 'numeric',
            'pattern': r'[6-9]\d{9}',
            'title': 'Enter a valid 10-digit mobile number (numbers only).',
        }),
    )

    # SECTION C – INSTITUTION
    institution = forms.CharField(
        label='Institution',
        initial='ASM Institution',
        required=False,
        disabled=True,
        widget=forms.TextInput(attrs={
            'readonly': 'readonly',
            'value': 'ASM Institution',
        }),
    )
    terms_accepted = forms.BooleanField(
        label='I declare that the information provided is accurate and I am an authorized faculty/staff member of ASM Institution. My role requires administrator approval.',
        required=True,
        error_messages={
            'required': 'You must accept the terms and conditions to submit your staff registration.'
        },
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.all().order_by('name')
        self.fields['department'].label_from_instance = lambda d: f"{d.name} ({d.code})"

    def _validate_unique_email(self, email: str) -> str:
        email = (email or '').strip().lower()
        if not email:
            raise forms.ValidationError('Official College Email is required.')
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this official email is already registered.')
        existing_req = StaffRegistrationRequest.objects.filter(
            official_email__iexact=email
        ).exclude(status=StaffRegistrationRequest.Status.REJECTED).first()
        if existing_req:
            if existing_req.status == StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL:
                raise forms.ValidationError('A registration request with this email is already awaiting administrator approval.')
            if existing_req.status == StaffRegistrationRequest.Status.APPROVED:
                raise forms.ValidationError('This email address has already been approved.')
        return email

    def clean_employee_id(self):
        emp_id = self.cleaned_data['employee_id'].strip().upper()
        if not emp_id:
            raise forms.ValidationError('Employee ID is required.')
        if StaffProfile.objects.filter(staff_id__iexact=emp_id).exists():
            raise forms.ValidationError('A staff member with this Employee ID is already registered.')
        staff_key = (self.data.get('staff_member') or '').strip()
        resolved_email = (self.data.get('official_email') or '').strip().lower()
        if not resolved_email and staff_key in STAFF_DIRECTORY_MAP:
            resolved_email = STAFF_DIRECTORY_MAP[staff_key]['email'].lower()
        existing_req = StaffRegistrationRequest.objects.filter(
            employee_id__iexact=emp_id
        ).exclude(status=StaffRegistrationRequest.Status.REJECTED).first()
        if existing_req and existing_req.official_email.lower() != resolved_email:
            raise forms.ValidationError('A registration request with this Employee ID is already in progress.')
        return emp_id

    def clean_mobile_number(self):
        raw = (self.cleaned_data.get('mobile_number') or '').strip()
        if not raw:
            return ''
        return validate_indian_mobile(raw)

    def clean(self):
        cleaned = super().clean()
        staff_key = (cleaned.get('staff_member') or '').strip()
        directory_entry = STAFF_DIRECTORY_MAP.get(staff_key)

        full_name = (cleaned.get('full_name') or '').strip()
        official_email = (cleaned.get('official_email') or '').strip().lower()
        mobile_number = (cleaned.get('mobile_number') or '').strip()

        if directory_entry:
            if not full_name:
                full_name = directory_entry['full_name']
            if not official_email:
                official_email = directory_entry['email'].lower()
            if not mobile_number:
                mobile_number = directory_entry['mobile']

        if not full_name:
            self.add_error('full_name', 'Full Name is required. Select a staff name or enter it manually.')
        else:
            try:
                cleaned['full_name'] = validate_person_name(full_name)
            except forms.ValidationError as exc:
                self.add_error('full_name', exc)

        if not official_email:
            self.add_error('official_email', 'Official College Email is required.')
        else:
            try:
                cleaned['official_email'] = self._validate_unique_email(official_email)
            except forms.ValidationError as exc:
                self.add_error('official_email', exc)

        if mobile_number:
            try:
                cleaned['mobile_number'] = validate_indian_mobile(mobile_number)
            except forms.ValidationError as exc:
                self.add_error('mobile_number', exc)
        else:
            cleaned['mobile_number'] = ''

        return cleaned

    def save(self):
        cd = self.cleaned_data
        email = cd['official_email']
        emp_id = cd['employee_id']

        with transaction.atomic():
            # Reuse an unverified request for the same email if user re-submits before verifying
            existing_unverified = StaffRegistrationRequest.objects.filter(
                official_email__iexact=email,
                status=StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION,
            ).first()
            if existing_unverified:
                existing_unverified.full_name = cd['full_name']
                existing_unverified.employee_id = emp_id
                existing_unverified.requested_role = cd['requested_role']
                existing_unverified.department = cd['department']
                existing_unverified.mobile_number = cd['mobile_number']
                existing_unverified.email_verified = False
                existing_unverified.save()
                return existing_unverified

            return StaffRegistrationRequest.objects.create(
                full_name=cd['full_name'],
                official_email=email,
                employee_id=emp_id,
                requested_role=cd['requested_role'],
                department=cd['department'],
                mobile_number=cd['mobile_number'],
                status=StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION,
                email_verified=False,
            )


class StaffApprovalActionForm(forms.Form):
    """
    Form used by Admin / HOD to approve or reject a pending StaffRegistrationRequest.
    Allows assigning the final authorized role and recording administrator remarks.
    """

    action = forms.ChoiceField(
        choices=[
            ('APPROVE', 'Approve Registration'),
            ('REJECT', 'Reject Registration'),
        ],
        required=True,
    )
    assigned_role = forms.ChoiceField(
        label='Authorized Staff Role',
        choices=[
            (User.Role.MENTOR, 'Mentor'),
            (User.Role.CLASS_TEACHER, 'Class Teacher'),
            (StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER, 'Mentor & Class Teacher'),
            (User.Role.HOD, 'HOD'),
        ],
        required=False,
    )
    admin_remarks = forms.CharField(
        label='Administrator Remarks',
        required=False,
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': 'Enter verification remarks (required when rejecting)...',
        }),
    )

    def clean(self):
        cleaned = super().clean()
        action = cleaned.get('action')
        remarks = (cleaned.get('admin_remarks') or '').strip()
        if action == 'APPROVE' and not cleaned.get('assigned_role'):
            self.add_error('assigned_role', 'Please select the authorized staff role to assign.')
        if action == 'REJECT' and not remarks:
            self.add_error('admin_remarks', 'Administrator remarks are required when rejecting a staff registration.')
        cleaned['admin_remarks'] = remarks
        return cleaned

class AdminStaffCreationForm(forms.Form):
    """
    Staff / Faculty Account Creation Form (Admin / HOD Only).

    Sections:
    - SECTION A: Personal Information (Full Name, Official College Email, Staff ID)
    - SECTION B: Professional Information (Role, Department, Mobile Number, Institution)

    Strict Security Constraints:
    - Zero password fields.
    - Password is never set by admin; staff receives activation OTP via Brevo.
    """

    # SECTION A – PERSONAL INFORMATION
    full_name = forms.CharField(
        label='Full Name',
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. Dr. Jane Smith'}),
    )
    email = forms.EmailField(
        label='Official College Email Address',
        max_length=254,
        required=True,
        widget=forms.EmailInput(attrs={'placeholder': 'faculty@asmedu.org'}),
    )
    staff_id = forms.CharField(
        label='Employee ID / Staff ID',
        max_length=30,
        required=True,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. ASM-FAC-101'}),
    )

    # SECTION B – PROFESSIONAL INFORMATION
    role = forms.ChoiceField(
        label='Designation / Authority Role',
        choices=[
            (User.Role.MENTOR, 'Mentor (Stage 1 Approval)'),
            (User.Role.CLASS_TEACHER, 'Class Teacher (Stage 2 Approval)'),
            (StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER, 'Mentor & Class Teacher (Dual Role - Stage 1 & 2)'),
            (User.Role.HOD, 'Head of Department (HOD - Stage 3 Final Approval)'),
        ],
        required=True,
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(),
        label='Department',
        required=True,
        empty_label='- Select Department -',
    )
    designation = forms.CharField(
        label='Official Academic Designation',
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. Assistant Professor'}),
    )
    mobile_number = forms.CharField(
        label='Contact Mobile Number',
        max_length=15,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': '10-digit mobile number'}),
    )
    institution = forms.CharField(
        label='Institution',
        initial='ASM Institution',
        required=False,
        disabled=True,
        widget=forms.TextInput(attrs={'readonly': 'readonly', 'value': 'ASM Institution'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.all().order_by('name')
        self.fields['department'].label_from_instance = lambda d: f"{d.name} ({d.code})"

    def clean_full_name(self):
        return validate_person_name(self.cleaned_data['full_name'])

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email address is already registered.')
        return email

    def clean_staff_id(self):
        sid = self.cleaned_data['staff_id'].strip().upper()
        if StaffProfile.objects.filter(staff_id__iexact=sid).exists():
            raise forms.ValidationError('A faculty member with this Staff/Employee ID is already registered.')
        return sid

    def clean_mobile_number(self):
        raw = (self.cleaned_data.get('mobile_number') or '').strip()
        if not raw:
            return ''
        return validate_indian_mobile(raw)

    def save(self):
        cd = self.cleaned_data
        first_name, last_name = split_full_name(cd['full_name'])
        email = cd['email']
        username = generate_unique_username(email)

        selected_role = cd['role']
        is_dual_role = selected_role == StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER
        role = User.Role.CLASS_TEACHER if is_dual_role else selected_role
        is_staff_user = True if role == User.Role.HOD else False

        with transaction.atomic():
            user = User(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                role=role,
                is_active=True,
                is_password_set=False,
                is_staff=is_staff_user,
                is_superuser=False,
            )
            user.set_unusable_password()
            user.save()

            designation = cd.get('designation') or (
                'Professor & HOD' if role == User.Role.HOD else
                ('Assistant Professor (Mentor & Class Teacher)' if is_dual_role else
                 ('Assistant Professor & Class Teacher' if role == User.Role.CLASS_TEACHER else 'Assistant Professor & Mentor'))
            )

            StaffProfile.objects.create(
                user=user,
                department=cd['department'],
                staff_id=cd['staff_id'],
                designation=designation,
                mobile_number=cd['mobile_number'],
            )

        return user


class StaffAssignmentForm(forms.Form):
    """
    Administrative Staff Responsibility Assignment Form for HOD / Admin.
    Allows assigning:
    - Mentor to selected students or batches.
    - Class Teacher to course, division, and academic year.
    - HOD to an academic department.
    """
    assignment_type = forms.ChoiceField(
        label='Assignment Responsibility Type',
        choices=[
            ('MENTOR', 'Assign Mentor to Students / Batch'),
            ('CLASS_TEACHER', 'Assign Class Teacher to Division / Course'),
            ('HOD', 'Assign HOD to Department'),
        ],
        required=True,
    )
    mentor = forms.ModelChoiceField(
        queryset=User.objects.filter(role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER], is_active=True),
        label='Select Mentor',
        required=False,
        empty_label='- Select Mentor -',
    )
    class_teacher = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.CLASS_TEACHER, is_active=True),
        label='Select Class Teacher',
        required=False,
        empty_label='- Select Class Teacher -',
    )
    hod = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.HOD, is_active=True),
        label='Select HOD',
        required=False,
        empty_label='- Select HOD -',
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(),
        label='Department / Course',
        required=True,
        empty_label='- Select Department -',
    )
    academic_year = forms.ChoiceField(
        label='Academic Year',
        choices=[('', 'All Academic Years')] + CONFIGURED_ACADEMIC_YEARS,
        required=False,
    )
    section = forms.ChoiceField(
        label='Class / Division',
        choices=[('', 'All Divisions')] + CONFIGURED_CLASS_DIVISIONS,
        required=False,
    )
    batch = forms.ChoiceField(
        label='Batch',
        choices=[('', 'All Batches')] + CONFIGURED_BATCHES,
        required=False,
    )
    students = forms.ModelMultipleChoiceField(
        queryset=StudentProfile.objects.all(),
        label='Specific Students (Optional)',
        required=False,
        help_text='Leave empty to assign across the selected batch / division.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['mentor'].label_from_instance = lambda u: u.get_full_name() or u.username
        self.fields['class_teacher'].label_from_instance = lambda u: u.get_full_name() or u.username
        self.fields['hod'].label_from_instance = lambda u: u.get_full_name() or u.username
        self.fields['department'].label_from_instance = lambda d: f"{d.name} ({d.code})"
        self.fields['students'].queryset = StudentProfile.objects.select_related('user').order_by('roll_number')
        self.fields['students'].label_from_instance = lambda s: f"{s.roll_number} - {s.user.get_full_name() or s.user.username} ({s.section})"

    def clean(self):
        cleaned = super().clean()
        atype = cleaned.get('assignment_type')
        if atype == 'MENTOR' and not cleaned.get('mentor'):
            self.add_error('mentor', 'Please select a Mentor to assign.')
        elif atype == 'CLASS_TEACHER':
            if not cleaned.get('class_teacher'):
                self.add_error('class_teacher', 'Please select a Class Teacher to assign.')
            if not cleaned.get('section'):
                self.add_error('section', 'Please select a Class / Division for Class Teacher assignment.')
        elif atype == 'HOD' and not cleaned.get('hod'):
            self.add_error('hod', 'Please select an HOD to assign to the department.')
        return cleaned

    def execute_assignment(self):
        atype = self.cleaned_data['assignment_type']
        dept = self.cleaned_data['department']
        batch = self.cleaned_data.get('batch')
        section = self.cleaned_data.get('section')
        year = self.cleaned_data.get('academic_year')
        selected_students = self.cleaned_data.get('students')

        if atype == 'HOD':
            hod_user = self.cleaned_data['hod']
            profile, _ = StaffProfile.objects.get_or_create(
                user=hod_user,
                defaults={'department': dept, 'designation': 'Professor & HOD'},
            )
            profile.department = dept
            profile.save(update_fields=['department', 'updated_at'])
            return 1, atype

        qs = StudentProfile.objects.filter(department=dept)
        if batch:
            qs = qs.filter(batch=batch)
        if section:
            qs = qs.filter(section=section)
        if year:
            qs = qs.filter(academic_year=year)
        if selected_students and selected_students.exists():
            qs = qs.filter(pk__in=selected_students.values_list('pk', flat=True))

        count = 0
        if atype == 'MENTOR':
            mentor = self.cleaned_data['mentor']
            count = qs.update(mentor=mentor)
            if batch and hasattr(mentor, 'staff_profile'):
                mentor.staff_profile.assigned_batch = batch
                mentor.staff_profile.save()
        elif atype == 'CLASS_TEACHER':
            ct = self.cleaned_data['class_teacher']
            count = qs.update(class_teacher=ct)
            if section and hasattr(ct, 'staff_profile'):
                ct.staff_profile.assigned_division = section
                ct.staff_profile.save()

        return count, atype


# ---------------------------------------------------------------------------
# Staff Registration (Public Faculty Self-Service & HOD)
# ---------------------------------------------------------------------------

OFFICIAL_FACULTY_ROSTER = [
    {
        'key': 'shivani_dhabadge',
        'display_name': 'Prof. Shivani Dhabadge — Class Teacher (Section A)',
        'first_name': 'Prof. Shivani',
        'last_name': 'Dhabadge',
        'role': User.Role.CLASS_TEACHER,
        'designation': 'Assistant Professor & Class Teacher (Section A)',
        'staff_id': 'MCA-FAC-01',
        'default_username': 'shivani.dhabadge',
        'email': 'shivanidhabadge@asmedu.org',
        'contact': '84218 73082',
    },
    {
        'key': 'sanjana_pawle',
        'display_name': 'Prof. Sanjana Pawle — Class Teacher (Section B)',
        'first_name': 'Prof. Sanjana',
        'last_name': 'Pawle',
        'role': User.Role.CLASS_TEACHER,
        'designation': 'Assistant Professor & Class Teacher (Section B)',
        'staff_id': 'MCA-FAC-02',
        'default_username': 'sanjana.pawle',
        'email': 'sanjanapawale@asmedu.org',
        'contact': '7722031638',
    },
    {
        'key': 'sakshi_kulkarni',
        'display_name': 'Prof. Sakshi Kulkarni — Class Teacher (Section C)',
        'first_name': 'Prof. Sakshi',
        'last_name': 'Kulkarni',
        'role': User.Role.CLASS_TEACHER,
        'designation': 'Assistant Professor & Class Teacher (Section C)',
        'staff_id': 'MCA-FAC-03',
        'default_username': 'sakshi.kulkarni',
        'email': 'sakshilalekulkarni@asmedu.org',
        'contact': '90754 00918',
    },
    {
        'key': 'mrunali_koli',
        'display_name': 'Prof. Mrunali Koli — Mentor',
        'first_name': 'Prof. Mrunali',
        'last_name': 'Koli',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-04',
        'default_username': 'mrunali.koli',
        'email': 'mrunalikoli@asmedu.org',
        'contact': '97670 37183',
    },
    {
        'key': 'vijaya_jadhav',
        'display_name': 'Prof. Vijaya Jadhav — Mentor',
        'first_name': 'Prof. Vijaya',
        'last_name': 'Jadhav',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-05',
        'default_username': 'vijaya.jadhav',
        'email': 'vijayajadhav@asmedu.org',
        'contact': '70287 32721',
    },
    {
        'key': 'prasad_mahamuni',
        'display_name': 'Prof. Prasad Mahamuni — Mentor',
        'first_name': 'Prof. Prasad',
        'last_name': 'Mahamuni',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-06',
        'default_username': 'prasad.mahamuni',
        'email': 'prasad.mahamuni@asmedu.org',
        'contact': '87669 36140',
    },
    {
        'key': 'sudhir_sitamagre',
        'display_name': 'Prof. Sudhir Sitanagre — Mentor',
        'first_name': 'Prof. Sudhir',
        'last_name': 'Sitanagre',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-07',
        'default_username': 'sudhir.sitamagre',
        'email': 'sudhirsitanagre@asmedu.org',
        'contact': '73870 11177',
    },
    {
        'key': 'milind_deshkar',
        'display_name': 'Prof. Milind Deshkar — Mentor',
        'first_name': 'Prof. Milind',
        'last_name': 'Deshkar',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-08',
        'default_username': 'milind.deshkar',
        'email': 'milinddeshkar@asmedu.org',
        'contact': '95030 54057',
    },
    {
        'key': 'prashant_kori',
        'display_name': 'Prof. Prashant Kori — Mentor',
        'first_name': 'Prof. Prashant',
        'last_name': 'Kori',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-09',
        'default_username': 'prashant.kori',
        'email': 'prashantkori@asmedu.org',
        'contact': '99724 01048',
    },
    {
        'key': 'leena_patil',
        'display_name': 'Prof. Leena Patil — Mentor',
        'first_name': 'Prof. Leena',
        'last_name': 'Patil',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-10',
        'default_username': 'leena.patil',
        'email': 'leenapatil@asmedu.org',
        'contact': '83088 29227',
    },
    {
        'key': 'ranjeeta_mondol',
        'display_name': 'Prof. Ranjeeta Mondol — Mentor',
        'first_name': 'Prof. Ranjeeta',
        'last_name': 'Mondol',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-11',
        'default_username': 'ranjeeta.mondol',
        'email': 'ranjeetamondol@asmedu.org',
        'contact': '82691 11525',
    },
    {
        'key': 'nandini_umap',
        'display_name': 'Prof. Nandini Umap — Mentor',
        'first_name': 'Prof. Nandini',
        'last_name': 'Umap',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-12',
        'default_username': 'nandini.umap',
        'email': 'nandiniumap@asmedu.org',
        'contact': '97636 51224',
    },
    {
        'key': 'anjali_yeldi',
        'display_name': 'Prof. Anjali Yeldi — Mentor',
        'first_name': 'Prof. Anjali',
        'last_name': 'Yeldi',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-13',
        'default_username': 'anjali.yeldi',
        'email': 'anjaliyeldi@asmedu.org',
        'contact': '83799 88111',
    },
    {
        'key': 'swati_sagar',
        'display_name': 'Prof. Swati Sagar — Mentor',
        'first_name': 'Prof. Swati',
        'last_name': 'Sagar',
        'role': User.Role.MENTOR,
        'designation': 'Assistant Professor & Mentor',
        'staff_id': 'MCA-FAC-14',
        'default_username': 'swati.sagar',
        'email': 'swatisagar@asmedu.org',
        'contact': '98600 64323',
    },
]

ROSTER_MAP = {item['key']: item for item in OFFICIAL_FACULTY_ROSTER}

FACULTY_CHOICES = [
    ('', '- Select Your Name from Official College Roster -'),
] + [
    (item['key'], item['display_name']) for item in OFFICIAL_FACULTY_ROSTER
] + [
    ('other', 'Other Faculty / HOD (Manual Entry)'),
]


class StaffRegistrationForm(forms.Form):
    """
    Faculty / Staff registration form.
    Allows faculty members to select their name directly from the verified college roster,
    or enter their details manually if registering as HOD or outside the roster.
    """

    faculty_member = forms.ChoiceField(
        choices=FACULTY_CHOICES,
        required=True,
        label='Select Your Name from Official College Roster',
        help_text='Select your name from the verified faculty roster, or choose "Other Faculty / HOD".',
    )
    username = forms.CharField(
        max_length=150,
        required=False,
        help_text='Choose your login username (auto-filled on selecting your name).',
        widget=forms.TextInput(attrs={'placeholder': 'Username (e.g. mrunali.koli)'}),
    )
    email = forms.EmailField(
        required=False,
        help_text='Official institutional email address (auto-filled on selecting your name).',
        widget=forms.EmailInput(attrs={'placeholder': 'name@asmedu.org'}),
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'placeholder': 'Password'}),
        validators=[validate_password],
    )
    confirm_password = forms.CharField(
        widget=forms.PasswordInput(attrs={'placeholder': 'Confirm Password'}),
    )
    first_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'First Name (optional if in roster)'}),
    )
    last_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'Last Name (optional if in roster)'}),
    )
    role = forms.ChoiceField(
        choices=[
            (User.Role.MENTOR, 'Mentor'),
            (User.Role.CLASS_TEACHER, 'Class Teacher'),
            (User.Role.HOD, 'HOD'),
        ],
        required=False,
        help_text='Role is automatically derived when selecting from the roster.',
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(),
        required=False,
        empty_label='- Select Department -',
    )
    designation = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. Assistant Professor'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.all().order_by('name')
        self.fields['department'].label_from_instance = lambda d: f"{d.name} ({d.code})"
        mca_dept = Department.objects.filter(code='MCA').first() or Department.objects.first()
        if mca_dept and not self.initial.get('department'):
            self.fields['department'].initial = mca_dept

    def clean(self):
        cleaned = super().clean()
        pw = cleaned.get('password')
        cpw = cleaned.get('confirm_password')
        if pw and cpw and pw != cpw:
            self.add_error('confirm_password', 'Passwords do not match.')

        faculty_key = cleaned.get('faculty_member')
        if faculty_key and faculty_key in ROSTER_MAP:
            info = ROSTER_MAP[faculty_key]
            if not cleaned.get('email'):
                cleaned['email'] = info['email']
            if not cleaned.get('username'):
                cleaned['username'] = info['default_username']
            cleaned['resolved_first_name'] = cleaned.get('first_name') or info['first_name']
            cleaned['resolved_last_name'] = cleaned.get('last_name') or info['last_name']
            cleaned['resolved_role'] = info['role']
            cleaned['resolved_designation'] = cleaned.get('designation') or info['designation']
            cleaned['resolved_staff_id'] = info['staff_id']
            cleaned['resolved_department'] = cleaned.get('department') or Department.objects.filter(code='MCA').first() or Department.objects.first()
            cleaned['default_username'] = info['default_username']
        elif faculty_key == 'other':
            if not cleaned.get('username'):
                self.add_error('username', 'Username is required when entering staff details manually.')
            if not cleaned.get('email'):
                self.add_error('email', 'Email is required when entering staff details manually.')
            if not cleaned.get('first_name'):
                self.add_error('first_name', 'First name is required when entering staff details manually.')
            if not cleaned.get('last_name'):
                self.add_error('last_name', 'Last name is required when entering staff details manually.')
            if not cleaned.get('role'):
                self.add_error('role', 'Role is required when entering staff details manually.')
            if not cleaned.get('department'):
                self.add_error('department', 'Department is required.')
            cleaned['resolved_first_name'] = cleaned.get('first_name', '')
            cleaned['resolved_last_name'] = cleaned.get('last_name', '')
            cleaned['resolved_role'] = cleaned.get('role', User.Role.MENTOR)
            cleaned['resolved_designation'] = cleaned.get('designation') or 'Faculty Member'
            cleaned['resolved_staff_id'] = None
            cleaned['resolved_department'] = cleaned.get('department')
            cleaned['default_username'] = None

        return cleaned

    def clean_username(self):
        username = self.cleaned_data.get('username')
        faculty_key = self.data.get('faculty_member')
        if not username and faculty_key in ROSTER_MAP:
            username = ROSTER_MAP[faculty_key]['default_username']
            self.cleaned_data['username'] = username

        if not username and faculty_key == 'other':
            raise forms.ValidationError('Username is required.')

        default_user = ROSTER_MAP.get(faculty_key, {}).get('default_username') if faculty_key in ROSTER_MAP else None

        if username:
            existing = User.objects.filter(username__iexact=username).first()
            if existing:
                # Allow updating/claiming if this existing user is the seeded roster placeholder
                if default_user and (existing.username.lower() == default_user.lower() or (existing.first_name == ROSTER_MAP[faculty_key]['first_name'] and existing.last_name == ROSTER_MAP[faculty_key]['last_name'])):
                    return username
                raise forms.ValidationError('This username is already taken.')
        return username

    def clean_email(self):
        email = self.cleaned_data.get('email')
        faculty_key = self.data.get('faculty_member')
        if not email and faculty_key in ROSTER_MAP:
            email = ROSTER_MAP[faculty_key]['email']
            self.cleaned_data['email'] = email

        if not email and faculty_key == 'other':
            raise forms.ValidationError('Official email is required.')

        default_user = ROSTER_MAP.get(faculty_key, {}).get('default_username') if faculty_key in ROSTER_MAP else None
        roster_email = ROSTER_MAP.get(faculty_key, {}).get('email') if faculty_key in ROSTER_MAP else None

        if email:
            existing = User.objects.filter(email__iexact=email).first()
            if existing:
                if default_user and (existing.username.lower() == default_user.lower() or (roster_email and existing.email.lower() == roster_email.lower())):
                    return email
                raise forms.ValidationError('An account with this email already exists.')
        return email

    def save(self):
        """Create or claim User and StaffProfile atomically."""
        from django.db import transaction

        cd = self.cleaned_data
        username = cd['username']
        email = cd['email']
        password = cd['password']
        first_name = cd['resolved_first_name']
        last_name = cd['resolved_last_name']
        role = cd['resolved_role']
        designation = cd['resolved_designation']
        staff_id = cd['resolved_staff_id']
        department = cd['resolved_department']
        default_username = cd.get('default_username')

        with transaction.atomic():
            user = None
            if default_username:
                user = User.objects.filter(username=default_username).first()
            if not user:
                user = User.objects.filter(username=username).first()

            if user:
                user.username = username
                user.first_name = first_name
                user.last_name = last_name
                user.email = email
                user.role = role
                user.is_staff = True
                user.is_active = True
                user.set_password(password)
                user.save()
            else:
                user = User(
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    role=role,
                    is_staff=True,
                    is_superuser=(role == User.Role.HOD),
                    is_active=True,
                )
                user.set_password(password)
                user.save()

            if not department:
                department = Department.objects.filter(code='MCA').first() or Department.objects.first()

            profile, _ = StaffProfile.objects.get_or_create(
                user=user,
                defaults={
                    'department': department,
                    'designation': designation,
                    'staff_id': staff_id,
                }
            )
            profile.department = department
            profile.designation = designation
            if staff_id:
                profile.staff_id = staff_id
            profile.save()

        return user


# ---------------------------------------------------------------------------
# Student Profile Edit
# ---------------------------------------------------------------------------

class StudentProfileForm(forms.ModelForm):
    """Allows students to update their own profile details."""

    class Meta:
        model = StudentProfile
        fields = ['whatsapp_number']


class StaffMyProfileForm(forms.Form):
    """
    Allows authenticated Staff (Mentor, Class Teacher, HOD) to update their
    own contact, designation, and profile photograph safely.
    """

    full_name = forms.CharField(
        label='Full Name',
        max_length=150,
        widget=forms.TextInput(attrs={'placeholder': 'Full Name'}),
    )
    designation = forms.CharField(
        label='Designation',
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'e.g. Assistant Professor'}),
    )
    mobile_number = forms.CharField(
        label='Mobile Number',
        max_length=15,
        required=False,
        widget=forms.TextInput(attrs={
            'placeholder': '10-digit mobile number',
            'maxlength': '10',
            'inputmode': 'numeric',
        }),
    )
    profile_photo = forms.FileField(
        label='Profile Photograph',
        required=False,
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.webp'}),
    )

    def __init__(self, *args, user=None, staff_profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.staff_profile = staff_profile
        self._existing_photo = getattr(staff_profile, 'profile_photo', None) if staff_profile else None
        if user and not self.is_bound:
            self.fields['full_name'].initial = (user.get_full_name() or user.username).strip()
            if staff_profile:
                self.fields['designation'].initial = staff_profile.designation
                self.fields['mobile_number'].initial = staff_profile.mobile_number

    def clean_full_name(self):
        return validate_person_name(self.cleaned_data.get('full_name'))

    def clean_mobile_number(self):
        val = (self.cleaned_data.get('mobile_number') or '').strip()
        if not val:
            return getattr(self.staff_profile, 'mobile_number', '') if self.staff_profile else ''
        return validate_indian_mobile(val)

    def clean_profile_photo(self):
        from students.services import validate_and_sanitize_profile_photo
        photo = self.cleaned_data.get('profile_photo')
        if not photo or photo == self._existing_photo:
            return self._existing_photo
        return validate_and_sanitize_profile_photo(photo, prefix='staff')

    @transaction.atomic
    def save(self):
        first_name, last_name = split_full_name(self.cleaned_data['full_name'])
        self.user.first_name = first_name
        self.user.last_name = last_name
        self.user.save(update_fields=['first_name', 'last_name'])

        if self.staff_profile:
            new_designation = (self.cleaned_data.get('designation') or '').strip()
            if new_designation:
                self.staff_profile.designation = new_designation
            new_mobile = self.cleaned_data.get('mobile_number')
            if new_mobile:
                self.staff_profile.mobile_number = new_mobile
            new_photo = self.cleaned_data.get('profile_photo')
            if new_photo:
                self.staff_profile.profile_photo = new_photo
            self.staff_profile.save()
        return self.user

