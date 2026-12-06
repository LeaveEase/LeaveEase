"""
staff/forms.py
==============
Forms for faculty reviews, mentor decisions, class teacher approvals,
HOD final reviews, and academic calendar management.
"""

from django import forms
from django.db import transaction

from accounts.forms import (
    CONFIGURED_ACADEMIC_YEARS,
    CONFIGURED_BATCHES,
    CONFIGURED_CLASS_DIVISIONS,
    split_full_name,
    validate_indian_mobile,
    validate_person_name,
)
from accounts.models import Department, User
from calendar_management.models import AcademicCalendar
from leave_management.models import Approval
from staff.models import (
    AcademicPerformanceRecord,
    MentoringMeetingLog,
    MentoringRecord,
    StaffProfile,
)
from students.forms import SEMESTER_CHOICES
from students.models import StudentProfile
from students.services import validate_and_sanitize_profile_photo


class MentorReviewForm(forms.Form):
    """
    Form for assigned Mentors to record their review decision and remarks.
    """

    decision = forms.ChoiceField(
        choices=[
            (Approval.Decision.APPROVED, 'Approve'),
            (Approval.Decision.REJECTED, 'Reject'),
        ],
        widget=forms.HiddenInput(),
    )
    remark = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 3,
            'class': 'form-textarea',
            'placeholder': 'Enter official mentor remarks or justification...',
        }),
        required=False,
        help_text='Remarks are optional for approval, but mandatory for rejection.',
    )

    def clean(self):
        cleaned_data = super().clean()
        decision = cleaned_data.get('decision')
        remark = (cleaned_data.get('remark') or '').strip()

        if decision == Approval.Decision.REJECTED and not remark:
            self.add_error('remark', 'Remarks are mandatory when rejecting a leave application.')

        return cleaned_data


class ClassTeacherReviewForm(forms.Form):
    """
    Form for assigned Class Teachers to record their Stage 2 review decision and remarks.
    """

    decision = forms.ChoiceField(
        choices=[
            (Approval.Decision.APPROVED, 'Approve'),
            (Approval.Decision.REJECTED, 'Reject'),
        ],
        widget=forms.HiddenInput(),
    )
    remark = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 3,
            'class': 'form-textarea',
            'placeholder': 'Enter official Class Teacher remarks, observations, or feedback...',
        }),
        required=False,
        help_text='Remarks are optional for approval, but mandatory for rejection.',
    )

    def clean(self):
        cleaned_data = super().clean()
        decision = cleaned_data.get('decision')
        remark = (cleaned_data.get('remark') or '').strip()

        if decision == Approval.Decision.REJECTED and not remark:
            self.add_error('remark', 'Remarks are mandatory when rejecting a leave application.')

        return cleaned_data


class HODReviewForm(forms.Form):
    """
    Form for Head of Department (HOD) to record final approval or rejection decision and remarks.
    """

    decision = forms.ChoiceField(
        choices=[
            (Approval.Decision.APPROVED, 'Final Approve'),
            (Approval.Decision.REJECTED, 'Final Reject'),
        ],
        widget=forms.HiddenInput(),
    )
    remark = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 3,
            'class': 'form-textarea',
            'placeholder': 'Enter official HOD final remarks, observations, or directives...',
        }),
        required=False,
        help_text='Remarks are optional for final approval, but mandatory for rejection.',
    )

    def clean(self):
        cleaned_data = super().clean()
        decision = cleaned_data.get('decision')
        remark = (cleaned_data.get('remark') or '').strip()

        if decision == Approval.Decision.REJECTED and not remark:
            self.add_error('remark', 'Remarks are mandatory when rejecting a leave application.')

        return cleaned_data


class AcademicCalendarForm(forms.ModelForm):
    """
    Form for HOD to create and update institutional calendar milestones and events.
    """

    class Meta:
        model = AcademicCalendar
        fields = ['title', 'event_type', 'department', 'start_date', 'end_date', 'description']
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'e.g. Mid-Term Examinations, Deepavali Break, Sports Day',
            }),
            'event_type': forms.Select(attrs={'class': 'form-select'}),
            'department': forms.Select(attrs={'class': 'form-select'}),
            'start_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
            'end_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
            'description': forms.Textarea(attrs={
                'rows': 3,
                'class': 'form-textarea',
                'placeholder': 'Optional details, affected batches, or examination scope...',
            }),
        }

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')

        if start_date and end_date and end_date < start_date:
            self.add_error('end_date', 'End Date cannot be earlier than Start Date.')

        return cleaned_data


# ---------------------------------------------------------------------------
# Staff Mentoring Management Forms (Sections B, C, G, H, I)
# ---------------------------------------------------------------------------

class MentoringRecordForm(forms.ModelForm):
    """
    Form for authorized Mentor / HOD to update official mentoring summary,
    observations, confidential notes, and mentor/HOD signatures.
    """

    class Meta:
        model = MentoringRecord
        fields = [
            'allotment_date',
            'overall_progress',
            'behaviour_discipline',
            'referred_to',
            'mentor_remarks',
            'confidential_notes',
            'mentor_signature_name',
            'mentor_signed_at',
            'hod_signature_name',
            'hod_signed_at',
        ]
        widgets = {
            'allotment_date': forms.DateInput(attrs={'type': 'date'}),
            'mentor_signed_at': forms.DateInput(attrs={'type': 'date'}),
            'hod_signed_at': forms.DateInput(attrs={'type': 'date'}),
            'mentor_remarks': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Constructive guidance shared with the student...'}),
            'confidential_notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Strictly confidential staff-only notes (hidden from student)...'}),
        }

    def __init__(self, *args, is_hod_or_admin=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_hod_or_admin = is_hod_or_admin
        if not is_hod_or_admin:
            self.fields['hod_signature_name'].widget.attrs['readonly'] = True
            self.fields['hod_signed_at'].widget.attrs['readonly'] = True

    def clean(self):
        cleaned = super().clean()
        if not self.is_hod_or_admin and self.instance and self.instance.pk:
            cleaned['hod_signature_name'] = self.instance.hod_signature_name
            cleaned['hod_signed_at'] = self.instance.hod_signed_at
        return cleaned


class AcademicPerformanceForm(forms.ModelForm):
    """
    Form for authorized Mentor / Class Teacher / HOD to add or update
    semester-wise MCA Academic Performance Record (Section C).
    """

    semester = forms.ChoiceField(
        choices=[c for c in SEMESTER_CHOICES if c[0]],
        label='Semester',
    )

    class Meta:
        model = AcademicPerformanceRecord
        fields = [
            'semester',
            'sgpa',
            'cgpa',
            'backlogs_atkt',
            'attendance_percentage',
            'remarks',
        ]
        widgets = {
            'sgpa': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'max': '10', 'placeholder': '0.00 - 10.00'}),
            'cgpa': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'max': '10', 'placeholder': '0.00 - 10.00'}),
            'backlogs_atkt': forms.NumberInput(attrs={'min': '0', 'max': '20'}),
            'attendance_percentage': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'max': '100', 'placeholder': '0.00 - 100.00'}),
            'remarks': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Academic remarks for this semester...'}),
        }

    def clean_sgpa(self):
        val = self.cleaned_data.get('sgpa')
        if val is not None and (val < 0 or val > 10):
            raise forms.ValidationError('SGPA must be between 0 and 10.')
        return val

    def clean_cgpa(self):
        val = self.cleaned_data.get('cgpa')
        if val is not None and (val < 0 or val > 10):
            raise forms.ValidationError('CGPA must be between 0 and 10.')
        return val

    def clean_attendance_percentage(self):
        val = self.cleaned_data.get('attendance_percentage')
        if val is not None and (val < 0 or val > 100):
            raise forms.ValidationError('Attendance percentage must be between 0 and 100.')
        return val


class MentoringMeetingLogForm(forms.ModelForm):
    """
    Form for authorized Mentor / Class Teacher / HOD to log a mentoring meeting (Section G).
    """

    class Meta:
        model = MentoringMeetingLog
        fields = [
            'meeting_date',
            'meeting_mode',
            'topics_discussed',
            'action_plan',
            'mentee_signature',
            'mentor_signature',
        ]
        widgets = {
            'meeting_date': forms.DateInput(attrs={'type': 'date'}),
            'topics_discussed': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Key points and academic/personal progress discussed...'}),
            'action_plan': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Agreed action items and follow-up goals...'}),
        }


# ---------------------------------------------------------------------------
# Admin Student & Staff Profile Management Forms
# ---------------------------------------------------------------------------

class AdminStudentEditForm(forms.ModelForm):
    """
    Allows administrators / HODs to update core student account & profile details.
    """

    full_name = forms.CharField(max_length=150, label='Full Name')
    email = forms.EmailField(max_length=254, label='Institutional Email ID')
    academic_year = forms.ChoiceField(
        choices=CONFIGURED_ACADEMIC_YEARS,
        label='Academic Year',
    )
    section = forms.ChoiceField(
        choices=CONFIGURED_CLASS_DIVISIONS,
        label='Class / Division',
    )
    batch = forms.ChoiceField(
        choices=CONFIGURED_BATCHES,
        label='Batch',
    )
    semester = forms.ChoiceField(
        choices=SEMESTER_CHOICES,
        required=False,
        label='Semester',
    )
    profile_photo = forms.FileField(
        required=False,
        label='Profile Photograph',
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.webp'}),
    )

    class Meta:
        model = StudentProfile
        fields = [
            'roll_number',
            'department',
            'academic_year',
            'semester',
            'mca_year',
            'section',
            'batch',
            'whatsapp_number',
            'alternate_mobile_number',
            'mentor',
            'class_teacher',
            'profile_photo',
        ]
        widgets = {
            'whatsapp_number': forms.TextInput(attrs={'maxlength': '15'}),
            'alternate_mobile_number': forms.TextInput(attrs={'maxlength': '15'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._existing_photo = getattr(self.instance, 'profile_photo', None) if self.instance and self.instance.pk else None
        if self.instance and self.instance.pk:
            user = self.instance.user
            self.fields['full_name'].initial = (user.get_full_name() or user.username).strip()
            self.fields['email'].initial = user.email

        self.fields['mentor'].queryset = User.objects.filter(
            role__in=[User.Role.MENTOR, User.Role.CLASS_TEACHER],
            is_deleted=False,
        ).order_by('first_name', 'last_name')
        self.fields['class_teacher'].queryset = User.objects.filter(
            role=User.Role.CLASS_TEACHER,
            is_deleted=False,
        ).order_by('first_name', 'last_name')

        # Ensure current batch/section values are selectable even if legacy values exist
        for fname, field in (('batch', self.fields['batch']), ('section', self.fields['section']), ('academic_year', self.fields['academic_year'])):
            cur = getattr(self.instance, fname, '')
            if cur and all(cur != c[0] for c in field.choices):
                field.choices = list(field.choices) + [(cur, cur)]

    def clean_full_name(self):
        return validate_person_name(self.cleaned_data.get('full_name'))

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        qs = User.objects.filter(email__iexact=email)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.user_id)
        if qs.exists():
            raise forms.ValidationError('Another account is already using this email address.')
        return email

    def clean_whatsapp_number(self):
        raw = (self.cleaned_data.get('whatsapp_number') or '').strip()
        normalized = validate_indian_mobile(raw)
        compact = raw.replace(' ', '').replace('-', '')
        if compact.startswith('+91') and len(compact) == 13:
            return compact
        return normalized

    def clean_alternate_mobile_number(self):
        val = (self.cleaned_data.get('alternate_mobile_number') or '').strip()
        if not val:
            return ''
        return validate_indian_mobile(val)

    def clean_profile_photo(self):
        photo = self.cleaned_data.get('profile_photo')
        if not photo or photo == self._existing_photo:
            return self._existing_photo
        return validate_and_sanitize_profile_photo(photo, prefix='student')

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit=False)
        if not profile.profile_photo and self._existing_photo:
            profile.profile_photo = self._existing_photo
        first_name, last_name = split_full_name(self.cleaned_data['full_name'])
        user = profile.user
        user.first_name = first_name
        user.last_name = last_name
        user.email = self.cleaned_data['email']
        if commit:
            user.save(update_fields=['first_name', 'last_name', 'email'])
            profile.save()
        return profile


class AdminStaffEditForm(forms.Form):
    """
    Allows administrators / HODs to update staff account & StaffProfile details.
    """

    full_name = forms.CharField(max_length=150, label='Full Name')
    email = forms.EmailField(max_length=254, label='Official Email ID')
    role = forms.ChoiceField(
        choices=[
            (User.Role.MENTOR, 'Mentor'),
            (User.Role.CLASS_TEACHER, 'Class Teacher'),
            ('MENTOR_CLASS_TEACHER', 'Mentor & Class Teacher'),
            (User.Role.HOD, 'HOD'),
        ],
        label='Assigned Role',
    )
    staff_id = forms.CharField(max_length=30, label='Employee ID')
    department = forms.ModelChoiceField(
        queryset=Department.objects.all().order_by('name'),
        label='Department',
    )
    designation = forms.CharField(max_length=100, required=False, label='Designation')
    mobile_number = forms.CharField(max_length=15, required=False, label='Mobile Number')
    assigned_division = forms.CharField(max_length=20, required=False, label='Assigned Division')
    assigned_batch = forms.CharField(max_length=20, required=False, label='Assigned Batch')
    profile_photo = forms.FileField(
        required=False,
        label='Staff Photograph',
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.webp'}),
    )

    def __init__(self, *args, staff_user=None, staff_profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.staff_user = staff_user
        self.staff_profile = staff_profile
        self._existing_photo = getattr(staff_profile, 'profile_photo', None) if staff_profile else None

        if staff_user and not self.is_bound:
            self.fields['full_name'].initial = (staff_user.get_full_name() or staff_user.username).strip()
            self.fields['email'].initial = staff_user.email
            self.fields['role'].initial = staff_user.role
            if staff_profile:
                self.fields['staff_id'].initial = staff_profile.staff_id or ''
                self.fields['department'].initial = staff_profile.department_id
                self.fields['designation'].initial = staff_profile.designation
                self.fields['mobile_number'].initial = staff_profile.mobile_number
                self.fields['assigned_division'].initial = staff_profile.assigned_division
                self.fields['assigned_batch'].initial = staff_profile.assigned_batch

    def clean_full_name(self):
        return validate_person_name(self.cleaned_data.get('full_name'))

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        qs = User.objects.filter(email__iexact=email)
        if self.staff_user:
            qs = qs.exclude(pk=self.staff_user.pk)
        if qs.exists():
            raise forms.ValidationError('Another account is already using this email address.')
        return email

    def clean_staff_id(self):
        emp_id = (self.cleaned_data.get('staff_id') or '').strip().upper()
        if not emp_id:
            raise forms.ValidationError('Employee ID is required.')
        qs = StaffProfile.objects.filter(staff_id__iexact=emp_id)
        if self.staff_profile and self.staff_profile.pk:
            qs = qs.exclude(pk=self.staff_profile.pk)
        if qs.exists():
            raise forms.ValidationError('Another staff member already has this Employee ID.')
        return emp_id

    def clean_mobile_number(self):
        val = (self.cleaned_data.get('mobile_number') or '').strip()
        if not val:
            return ''
        return validate_indian_mobile(val)

    def clean_profile_photo(self):
        photo = self.cleaned_data.get('profile_photo')
        if not photo or photo == self._existing_photo:
            return self._existing_photo
        return validate_and_sanitize_profile_photo(photo, prefix='staff')

    @transaction.atomic
    def save(self):
        selected_role = self.cleaned_data['role']
        is_dual = selected_role == 'MENTOR_CLASS_TEACHER'
        effective_role = User.Role.CLASS_TEACHER if is_dual else selected_role

        first_name, last_name = split_full_name(self.cleaned_data['full_name'])
        self.staff_user.first_name = first_name
        self.staff_user.last_name = last_name
        self.staff_user.email = self.cleaned_data['email']
        self.staff_user.role = effective_role
        self.staff_user.save(update_fields=['first_name', 'last_name', 'email', 'role'])

        if self.staff_profile is None:
            self.staff_profile = StaffProfile(user=self.staff_user)

        self.staff_profile.staff_id = self.cleaned_data['staff_id']
        self.staff_profile.department = self.cleaned_data['department']
        desig = (self.cleaned_data.get('designation') or '').strip()
        if is_dual and not desig:
            desig = 'Assistant Professor (Mentor & Class Teacher)'
        self.staff_profile.designation = desig
        self.staff_profile.mobile_number = self.cleaned_data.get('mobile_number') or ''
        self.staff_profile.assigned_division = (self.cleaned_data.get('assigned_division') or '').strip()
        self.staff_profile.assigned_batch = (self.cleaned_data.get('assigned_batch') or '').strip()
        photo = self.cleaned_data.get('profile_photo')
        if photo:
            self.staff_profile.profile_photo = photo
        self.staff_profile.save()
        return self.staff_user


class AccountLifecycleConfirmForm(forms.Form):
    """
    Confirmation form for Deactivate, Restore, and Permanent Delete/Anonymize actions.
    """

    reason = forms.CharField(
        label='Reason / Administrative Remarks',
        required=False,
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': 'Provide official reason for audit log...',
        }),
    )
    confirm_phrase = forms.CharField(
        label='Confirmation Text',
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'Type DELETE to confirm'}),
    )

    def __init__(self, *args, action_type='DEACTIVATE', **kwargs):
        super().__init__(*args, **kwargs)
        self.action_type = action_type
        if action_type in ('DEACTIVATE', 'PERMANENT_DELETE'):
            self.fields['reason'].required = True

    def clean(self):
        cleaned = super().clean()
        if self.action_type == 'PERMANENT_DELETE':
            phrase = (cleaned.get('confirm_phrase') or '').strip().upper()
            if phrase != 'DELETE':
                self.add_error('confirm_phrase', 'Please type DELETE in uppercase to confirm permanent removal.')
        return cleaned

