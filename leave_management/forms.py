"""
leave_management/forms.py
=========================
Django forms for leave applications, multi-file proof uploads,
file type & size verification, and approval decision processing.
"""

import os
import re
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.text import get_valid_filename
from calendar_management.services import get_allowed_leave_date_bounds
from .models import LeaveApplication, LeaveDocument, Approval


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """FileField that handles multiple file selections in a single input."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={'multiple': True, 'accept': '.pdf,.jpg,.jpeg,.png'}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        if data:
            files_to_check = data if isinstance(data, (list, tuple)) else [data]
            for f in files_to_check:
                if f and hasattr(f, 'name') and f.name:
                    if '..' in f.name or '/' in f.name or '\\' in f.name or '\x00' in f.name:
                        raise ValidationError(
                            f"File '{f.name}' contains illegal path traversal or control characters."
                        )

        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            result = [single_file_clean(d, initial) for d in data]
        else:
            result = [single_file_clean(data, initial)] if data else []
        return result


class LeaveApplicationForm(forms.ModelForm):
    """
    Form for students to submit leave applications according to the
    college leave application format.
    """

    proof_documents = MultipleFileField(
        required=False,
        help_text='Optional supporting documents (.pdf, .jpg, .jpeg, .png). Maximum 5 files, 5MB each.',
    )

    class Meta:
        model = LeaveApplication
        fields = ['leave_type', 'half_day_session', 'from_date', 'to_date', 'reason']
        widgets = {
            'leave_type': forms.Select(attrs={'class': 'form-select'}),
            'half_day_session': forms.Select(attrs={'class': 'form-select'}),
            'from_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
            'to_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
            'reason': forms.Textarea(attrs={
                'rows': 4,
                'class': 'form-textarea',
                'placeholder': 'State the detailed reason for your leave request...',
            }),
        }

    def __init__(self, *args, today=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = today or timezone.localdate()
        self.min_date, self.max_date = get_allowed_leave_date_bounds(today=self.today)
        min_iso = self.min_date.isoformat()
        max_iso = self.max_date.isoformat()
        for fname in ('from_date', 'to_date'):
            self.fields[fname].required = True
            self.fields[fname].widget.attrs.update({
                'min': min_iso,
                'max': max_iso,
                'data-min-date': min_iso,
                'data-max-date': max_iso,
            })

    def clean(self):
        cleaned_data = super().clean()
        from_date = cleaned_data.get('from_date')
        to_date = cleaned_data.get('to_date')
        leave_type = cleaned_data.get('leave_type')
        half_day_session = cleaned_data.get('half_day_session')

        min_d, max_d = self.min_date, self.max_date
        min_str = min_d.strftime('%d-%m-%Y')
        max_str = max_d.strftime('%d-%m-%Y')

        # 1. Strict Backend Date Window & Ordering Validation
        if from_date:
            if from_date < min_d:
                self.add_error(
                    'from_date',
                    f'Backdated or past dates are not allowed. Start Date must be on or after {min_str}.',
                )
            elif from_date > max_d:
                self.add_error(
                    'from_date',
                    f'Start Date cannot exceed {max_str} (the last day of next month).',
                )

        if to_date:
            if to_date < min_d:
                self.add_error(
                    'to_date',
                    f'Backdated or past dates are not allowed. End Date must be on or after {min_str}.',
                )
            elif to_date > max_d:
                self.add_error(
                    'to_date',
                    f'End Date cannot exceed {max_str} (the last day of next month).',
                )

        if from_date and to_date:
            if to_date < from_date:
                self.add_error('to_date', 'End Date cannot be earlier than Start Date.')

            if leave_type == LeaveApplication.LeaveType.HALF_DAY:
                if from_date != to_date:
                    self.add_error('to_date', 'Half-day leave must be on a single date (From Date = To Date).')
                if half_day_session == LeaveApplication.HalfDaySession.NOT_APPLICABLE:
                    self.add_error('half_day_session', 'Please select Forenoon or Afternoon for half-day leave.')

        # 2. Document Upload Validation
        proof_files = cleaned_data.get('proof_documents') or []

        # Enforce maximum 5 documents
        if len(proof_files) > 5:
            raise ValidationError('You can upload a maximum of 5 supporting proof documents.')

        allowed_extensions = ['.pdf', '.jpg', '.jpeg', '.png']
        dangerous_extensions = {
            '.php', '.phtml', '.php3', '.php4', '.php5', '.phps', '.phar',
            '.exe', '.dll', '.bat', '.cmd', '.sh', '.bash', '.bin',
            '.py', '.pyc', '.js', '.vbs', '.wsf', '.html', '.htm',
            '.svg', '.xml', '.cgi', '.pl', '.asp', '.aspx', '.jsp'
        }
        max_size_bytes = 5 * 1024 * 1024  # 5 MB

        for uploaded_file in proof_files:
            if not uploaded_file:
                continue

            raw_name = uploaded_file.name or ''

            # 1. Path traversal & null-byte security check
            if '\x00' in raw_name or '..' in raw_name or '/' in raw_name or '\\' in raw_name:
                raise ValidationError(
                    f"File '{raw_name}' contains illegal path traversal or control characters."
                )

            # 2. File size validation (non-empty & <= 5MB)
            if uploaded_file.size <= 0:
                raise ValidationError(f"File '{raw_name}' is empty (0 bytes).")
            if uploaded_file.size > max_size_bytes:
                raise ValidationError(
                    f"File '{raw_name}' ({uploaded_file.size / (1024*1024):.1f}MB) exceeds the maximum limit of 5MB."
                )

            # 3. Extension & Double-extension validation
            ext = os.path.splitext(raw_name)[1].lower()
            if ext not in allowed_extensions:
                raise ValidationError(
                    f"Unsupported file format '{ext}'. Allowed formats: {', '.join(allowed_extensions)}"
                )

            # Detect double extensions containing malicious extensions (e.g. payload.php.pdf)
            name_parts = raw_name.lower().split('.')
            if len(name_parts) > 2:
                for part in name_parts[1:-1]:
                    if f".{part}" in dangerous_extensions:
                        raise ValidationError(
                            f"File '{raw_name}' contains suspicious multiple extensions (. {part}) and was blocked."
                        )

            # 4. Magic bytes / real file type inspection
            uploaded_file.seek(0)
            header = uploaded_file.read(32)
            # Read first 4KB to check for embedded script tags or web shells
            preview_sample = header + uploaded_file.read(4096)
            uploaded_file.seek(0)

            is_valid_type = False
            if ext == '.pdf' and header.startswith(b'%PDF-'):
                is_valid_type = True
            elif ext in ['.jpg', '.jpeg'] and header.startswith(b'\xff\xd8\xff'):
                is_valid_type = True
            elif ext == '.png' and header.startswith(b'\x89PNG\r\n\x1a\n'):
                is_valid_type = True

            if not is_valid_type:
                raise ValidationError(
                    f"File '{raw_name}' has an invalid or corrupted file signature for extension '{ext}'."
                )

            # 5. Content inspection for embedded web shells / malicious payloads
            dangerous_signatures = [
                b'<?php', b'<?=', b'<script', b'<%eval', b'eval(', b'base64_decode',
                b'shell_exec', b'system(', b'passthru', b'/bin/sh', b'/bin/bash'
            ]
            lower_sample = preview_sample.lower()
            for sig in dangerous_signatures:
                if sig in lower_sample:
                    raise ValidationError(
                        f"File '{raw_name}' was blocked: potentially dangerous executable code detected."
                    )

        return cleaned_data

