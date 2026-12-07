"""
calendar_management/forms.py
============================
Forms for HOD-exclusive Holiday Management and Sunday Working-Day Overrides
in the ASM Institution Academic Calendar.
"""

from django import forms
from django.db.models import Q

from accounts.models import Department
from .models import AcademicCalendar


class HolidayForm(forms.ModelForm):
    """
    Form for HOD to declare or edit an official ASM holiday
    (National, Festival, Institutional, or Department-specific).
    """

    SCOPE_COLLEGE = 'COLLEGE'
    SCOPE_DEPARTMENT = 'DEPARTMENT'
    SCOPE_CHOICES = [
        (SCOPE_COLLEGE, 'College-wide Holiday (All Departments)'),
        (SCOPE_DEPARTMENT, 'Department-specific Holiday'),
    ]

    CATEGORY_CHOICES = [
        (AcademicCalendar.HolidayCategory.INSTITUTIONAL, 'Institutional Holiday'),
        (AcademicCalendar.HolidayCategory.NATIONAL, 'National Holiday'),
        (AcademicCalendar.HolidayCategory.FESTIVAL, 'Festival Holiday'),
        (AcademicCalendar.HolidayCategory.DEPARTMENT, 'Department Holiday'),
    ]

    holiday_date = forms.DateField(
        label='Holiday Date',
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
    )
    holiday_name = forms.CharField(
        label='Holiday Name',
        max_length=200,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'e.g. Republic Day, Diwali Holiday, ASM Annual Day',
        }),
    )
    holiday_category = forms.ChoiceField(
        label='Holiday Category',
        choices=CATEGORY_CHOICES,
        initial=AcademicCalendar.HolidayCategory.INSTITUTIONAL,
        required=False,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    scope = forms.ChoiceField(
        label='Applicable Scope',
        choices=SCOPE_CHOICES,
        initial=SCOPE_COLLEGE,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    department = forms.ModelChoiceField(
        label='Department (when Department-specific)',
        queryset=Department.objects.all().order_by('name'),
        required=False,
        empty_label='Select Department',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    class Meta:
        model = AcademicCalendar
        fields = ['description']
        widgets = {
            'description': forms.Textarea(attrs={
                'rows': 3,
                'class': 'form-textarea',
                'placeholder': 'Provide meaningful holiday details or institutional circular notes...',
            }),
        }

    def __init__(self, *args, user=None, hod_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.hod_department = hod_department

        if hod_department and not (user and user.is_superuser):
            self.fields['department'].queryset = Department.objects.filter(pk=hod_department.pk)
            self.fields['department'].initial = hod_department

        if self.instance and self.instance.pk:
            self.fields['holiday_date'].initial = self.instance.calendar_date or self.instance.start_date
            self.fields['holiday_name'].initial = self.instance.holiday_info or self.instance.title or ''
            if self.instance.holiday_category in dict(self.CATEGORY_CHOICES):
                self.fields['holiday_category'].initial = self.instance.holiday_category
            if self.instance.department_id:
                self.fields['scope'].initial = self.SCOPE_DEPARTMENT
                self.fields['department'].initial = self.instance.department_id
            else:
                self.fields['scope'].initial = self.SCOPE_COLLEGE

    def clean(self):
        cleaned_data = super().clean()
        holiday_date = cleaned_data.get('holiday_date')
        holiday_name = (cleaned_data.get('holiday_name') or '').strip()
        holiday_category = cleaned_data.get('holiday_category') or AcademicCalendar.HolidayCategory.INSTITUTIONAL
        scope = cleaned_data.get('scope')
        department = cleaned_data.get('department')

        if not holiday_name:
            self.add_error('holiday_name', 'Please enter a Holiday Name.')
        else:
            cleaned_data['holiday_name'] = holiday_name

        if scope == self.SCOPE_COLLEGE:
            resolved_dept = None
            if holiday_category == AcademicCalendar.HolidayCategory.DEPARTMENT:
                holiday_category = AcademicCalendar.HolidayCategory.INSTITUTIONAL
        else:
            if not department and self.hod_department:
                department = self.hod_department
            if not department:
                self.add_error('department', 'Please select a department for a Department-specific Holiday.')
            elif self.hod_department and not (self.user and self.user.is_superuser):
                if department.pk != self.hod_department.pk:
                    self.add_error('department', 'You may only declare department holidays for your assigned department.')
            resolved_dept = department
            if holiday_category == AcademicCalendar.HolidayCategory.INSTITUTIONAL:
                holiday_category = AcademicCalendar.HolidayCategory.DEPARTMENT

        cleaned_data['resolved_department'] = resolved_dept
        cleaned_data['resolved_category'] = holiday_category

        if holiday_date and not self.errors:
            dup_qs = AcademicCalendar.objects.filter(
                Q(is_holiday=True)
                | Q(day_type=AcademicCalendar.DayType.HOLIDAY)
                | Q(event_type=AcademicCalendar.DayType.HOLIDAY)
            ).filter(
                Q(calendar_date=holiday_date)
                | Q(start_date__lte=holiday_date, end_date__gte=holiday_date)
                | Q(start_date=holiday_date, end_date__isnull=True)
            )
            if resolved_dept is None:
                dup_qs = dup_qs.filter(department__isnull=True)
            else:
                dup_qs = dup_qs.filter(department=resolved_dept)

            if self.instance and self.instance.pk:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)

            if dup_qs.exists():
                scope_text = 'College-wide' if resolved_dept is None else resolved_dept.code
                raise forms.ValidationError(
                    f'A {scope_text} holiday is already declared on {holiday_date.strftime("%d-%m-%Y")}.'
                )

        return cleaned_data

    def save(self, commit=True):
        entry = super().save(commit=False)
        holiday_date = self.cleaned_data['holiday_date']
        holiday_name = self.cleaned_data['holiday_name']
        resolved_dept = self.cleaned_data.get('resolved_department')
        resolved_cat = self.cleaned_data.get('resolved_category') or AcademicCalendar.HolidayCategory.INSTITUTIONAL

        entry.calendar_date = holiday_date
        entry.start_date = holiday_date
        entry.end_date = holiday_date
        entry.applicable_year = holiday_date.year
        entry.day_type = AcademicCalendar.DayType.HOLIDAY
        entry.event_type = AcademicCalendar.DayType.HOLIDAY
        entry.holiday_category = resolved_cat
        entry.approval_status = AcademicCalendar.ApprovalStatus.APPROVED
        entry.is_verified = True
        if not entry.verification_source:
            entry.verification_source = 'HOD Declared Institutional Holiday'
        entry.is_holiday = True
        entry.is_teaching_day = False
        entry.title = holiday_name
        entry.holiday_info = holiday_name
        entry.teaching_day_info = ''
        entry.department = resolved_dept
        if not (entry.description or '').strip():
            entry.description = f'{holiday_name} – Official holiday approved by Head of Department.'

        if commit:
            entry.save()
        return entry


class SundayWorkingDayForm(forms.Form):
    """
    HOD-exclusive form to authorize an exceptional Sunday as an official Working Day
    with mandatory reason and audit trail.
    """

    working_date = forms.DateField(
        label='Sunday Date',
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
    )
    reason = forms.CharField(
        label='Authorization Reason / Purpose *',
        max_length=300,
        widget=forms.Textarea(attrs={
            'rows': 2,
            'class': 'form-textarea',
            'placeholder': 'e.g. Compensatory extra practical lectures / University Examination duty...',
        }),
    )
    department = forms.ModelChoiceField(
        label='Applicable Scope',
        queryset=Department.objects.all().order_by('name'),
        required=False,
        empty_label='College-Wide (All Departments)',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    def __init__(self, *args, user=None, hod_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.hod_department = hod_department
        if hod_department and not (user and user.is_superuser):
            self.fields['department'].queryset = Department.objects.filter(pk=hod_department.pk)

    def clean_working_date(self):
        d = self.cleaned_data.get('working_date')
        if d and d.weekday() != 6:
            raise forms.ValidationError(
                f'{d.strftime("%d-%m-%Y")} is a {d.strftime("%A")}, not a Sunday. Only Sunday dates need a working-day override.'
            )
        return d

    def clean_reason(self):
        val = (self.cleaned_data.get('reason') or '').strip()
        if not val:
            raise forms.ValidationError('A clear institutional reason is mandatory to declare a Sunday as a working day.')
        return val

    def clean(self):
        cleaned = super().clean()
        d = cleaned.get('working_date')
        dept = cleaned.get('department')
        if dept and self.hod_department and not (self.user and self.user.is_superuser):
            if dept.pk != self.hod_department.pk:
                self.add_error('department', 'You may only declare Sunday overrides for your own department or College-Wide.')
        if d:
            dup = AcademicCalendar.objects.filter(
                calendar_date=d,
                holiday_category=AcademicCalendar.HolidayCategory.SUNDAY_OVERRIDE,
                approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
            )
            if dept is None:
                dup = dup.filter(department__isnull=True)
            else:
                dup = dup.filter(department=dept)
            if dup.exists():
                raise forms.ValidationError(f'Sunday {d.strftime("%d-%m-%Y")} is already authorized as a working day.')
        return cleaned


AcademicCalendarDateForm = HolidayForm
