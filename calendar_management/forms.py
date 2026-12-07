"""
calendar_management/forms.py
============================
Forms for HOD Holiday Management in ASM Institution Academic Calendar.

All normal dates are Teaching Days by default; only HOD-declared holidays are
created, edited, or deleted as exceptions.
"""

from django import forms
from django.db.models import Q

from accounts.models import Department
from .models import AcademicCalendar


class HolidayForm(forms.ModelForm):
    """
    Form for HOD to declare, edit, or scope an institutional holiday.
    Prevents duplicate holidays for the same date and applicable scope.
    """

    SCOPE_COLLEGE = 'COLLEGE'
    SCOPE_DEPARTMENT = 'DEPARTMENT'
    SCOPE_CHOICES = [
        (SCOPE_COLLEGE, 'College-wide Holiday (All Departments)'),
        (SCOPE_DEPARTMENT, 'Department-specific Holiday'),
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
            'placeholder': 'e.g. Republic Day, Diwali Holiday, Ambedkar Jayanti',
        }),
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
                'placeholder': 'Optional holiday description or institutional circular remarks...',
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
            self.fields['holiday_name'].initial = (
                self.instance.holiday_info or self.instance.title or ''
            )
            if self.instance.department_id:
                self.fields['scope'].initial = self.SCOPE_DEPARTMENT
                self.fields['department'].initial = self.instance.department_id
            else:
                self.fields['scope'].initial = self.SCOPE_COLLEGE

    def clean(self):
        cleaned_data = super().clean()
        holiday_date = cleaned_data.get('holiday_date')
        holiday_name = (cleaned_data.get('holiday_name') or '').strip()
        scope = cleaned_data.get('scope')
        department = cleaned_data.get('department')

        if not holiday_name:
            self.add_error('holiday_name', 'Please enter a Holiday Name.')
        else:
            cleaned_data['holiday_name'] = holiday_name

        if scope == self.SCOPE_COLLEGE:
            resolved_dept = None
        else:
            if not department and self.hod_department:
                department = self.hod_department
            if not department:
                self.add_error('department', 'Please select a department for a Department-specific Holiday.')
            elif self.hod_department and not (self.user and self.user.is_superuser):
                if department.pk != self.hod_department.pk:
                    self.add_error('department', 'You may only declare department holidays for your assigned department.')
            resolved_dept = department

        cleaned_data['resolved_department'] = resolved_dept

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

        entry.calendar_date = holiday_date
        entry.start_date = holiday_date
        entry.end_date = holiday_date
        entry.day_type = AcademicCalendar.DayType.HOLIDAY
        entry.event_type = AcademicCalendar.DayType.HOLIDAY
        entry.is_holiday = True
        entry.is_teaching_day = False
        entry.title = holiday_name
        entry.holiday_info = holiday_name
        entry.teaching_day_info = ''
        entry.department = resolved_dept

        if commit:
            entry.save()
        return entry


# Alias kept for backward compatibility if referenced directly
AcademicCalendarDateForm = HolidayForm
