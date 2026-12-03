"""
students/services.py
====================
Domain services for Student My Profile:
- Secure profile photograph validation and sanitization (Pillow verification).
- Student profile completion calculator across Sections A-L (strictly excluding staff-owned fields).
"""

import os
import uuid
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, ImageOps, UnidentifiedImageError


ALLOWED_PHOTO_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
ALLOWED_PHOTO_FORMATS = {'JPEG', 'PNG', 'WEBP'}
MAX_PROFILE_PHOTO_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_PROFILE_PHOTO_DIMENSION = (600, 600)


def validate_and_sanitize_profile_photo(uploaded_file, prefix='student'):
    """
    Validates extension, byte size, and actual binary image integrity using Pillow.
    Rebuilds a safe, non-guessable filename without path traversal components.
    """
    if not uploaded_file:
        return uploaded_file

    original_name = os.path.basename(getattr(uploaded_file, 'name', '') or '')
    _, ext = os.path.splitext(original_name.lower())
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise ValidationError(
            'Invalid image file type. Allowed formats are JPG, JPEG, PNG, and WEBP.'
        )

    size = getattr(uploaded_file, 'size', None)
    if size is not None and size > MAX_PROFILE_PHOTO_BYTES:
        raise ValidationError(
            'Profile photograph must not exceed 2 MB in size.'
        )

    # Read bytes once and verify binary image content via Pillow
    try:
        uploaded_file.seek(0)
        raw_bytes = uploaded_file.read()
        if len(raw_bytes) > MAX_PROFILE_PHOTO_BYTES:
            raise ValidationError('Profile photograph must not exceed 2 MB in size.')
        if len(raw_bytes) == 0:
            raise ValidationError('Uploaded photograph file is empty.')

        with Image.open(BytesIO(raw_bytes)) as img:
            img_format = (img.format or '').upper()
            img.verify()

        if img_format not in ALLOWED_PHOTO_FORMATS:
            raise ValidationError(
                'Unsupported or corrupted image content. Please upload a valid JPG, PNG, or WEBP image.'
            )
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValidationError(
            'The uploaded file is not a valid image or is corrupted.'
        )
    finally:
        try:
            uploaded_file.seek(0)
        except Exception:
            pass

    # Resize & optimize validated image so uploads and page loads stay fast across mobile/serverless
    safe_ext = '.jpg' if img_format == 'JPEG' else f'.{img_format.lower()}'
    base_name = get_valid_filename(os.path.splitext(original_name)[0])[:40] or 'photo'
    sanitized_name = f'{prefix}_{base_name}_{uuid.uuid4().hex[:10]}{safe_ext}'

    out_buf = BytesIO()
    with Image.open(BytesIO(raw_bytes)) as src_img:
        img = ImageOps.exif_transpose(src_img)
        img.thumbnail(MAX_PROFILE_PHOTO_DIMENSION, Image.Resampling.LANCZOS)
        if img_format == 'JPEG':
            if img.mode not in ('RGB', 'L'):
                img = img.convert('RGB')
            img.save(out_buf, format='JPEG', quality=82, optimize=True)
            content_type = 'image/jpeg'
        elif img_format == 'WEBP':
            img.save(out_buf, format='WEBP', quality=82, method=4)
            content_type = 'image/webp'
        else:
            img.save(out_buf, format='PNG', optimize=True)
            content_type = 'image/png'

    return SimpleUploadedFile(sanitized_name, out_buf.getvalue(), content_type=content_type)


def _is_filled(value) -> bool:
    """Returns True if a scalar or list field has meaningful content."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return True


def calculate_student_profile_completion(profile) -> dict:
    """
    Computes Student My Profile completion across student-owned Sections A-L only.
    Strictly excludes staff-owned mentoring, performance, and HOD signature fields.
    """
    user = getattr(profile, 'user', None)
    full_name = user.get_full_name().strip() if user else ''
    email = (user.email or '').strip() if user else ''

    sections_spec = [
        {
            'key': 'section_a',
            'title': 'Section A: Personal Details',
            'values': [full_name, profile.roll_number, profile.date_of_birth, profile.gender],
        },
        {
            'key': 'section_b',
            'title': 'Section B: Contact Details',
            'values': [profile.whatsapp_number, profile.alternate_mobile_number, email],
        },
        {
            'key': 'section_c',
            'title': 'Section C: Personal Background',
            'values': [profile.blood_group, profile.category, profile.permanent_address],
        },
        {
            'key': 'section_d',
            'title': 'Section D: Family Details',
            'values': [
                profile.parent_guardian_name,
                profile.parent_contact_number,
                profile.parent_occupation,
                profile.local_guardian,
            ],
        },
        {
            'key': 'section_e',
            'title': 'Section E: Residence Details',
            'values': [profile.residence_type],
        },
        {
            'key': 'section_f',
            'title': 'Section F: Previous Education',
            'values': [
                profile.tenth_percentage,
                profile.tenth_passing_year,
                profile.twelfth_percentage,
                profile.twelfth_passing_year,
                profile.previous_degree,
                profile.previous_university,
                profile.previous_percentage_cgpa,
                profile.previous_passing_year,
            ],
        },
        {
            'key': 'section_g',
            'title': 'Section G: MCA Academic Information',
            'values': [profile.academic_year, profile.semester, profile.mca_year or profile.batch],
        },
        {
            'key': 'section_h',
            'title': 'Section H: Profile Photograph',
            'values': [profile.profile_photo.name if profile.profile_photo else ''],
        },
        {
            'key': 'section_i',
            'title': 'Section I: Skills and Interests',
            'values': [profile.programming_languages, profile.areas_of_interest],
        },
        {
            'key': 'section_j',
            'title': 'Section J: Career Goals',
            'values': [
                profile.career_aspiration,
                profile.certifications_courses,
                profile.projects_internships,
                profile.achievements_awards,
                profile.hobbies_cocurricular,
                profile.short_term_goals,
                profile.long_term_goals,
            ],
        },
        {
            'key': 'section_k',
            'title': 'Section K: Self-Assessment',
            'values': [
                profile.rating_technical_skills,
                profile.rating_communication_skills,
                profile.rating_problem_solving,
                profile.rating_time_management,
                profile.rating_teamwork_leadership,
                profile.rating_confidence_motivation,
            ],
        },
        {
            'key': 'section_l',
            'title': 'Section L: Challenges and Support',
            'values': [
                profile.areas_of_concern,
                profile.support_needed,
                profile.challenges_description,
            ],
        },
    ]

    total_count = 0
    completed_count = 0
    section_status = []
    incomplete_sections = []

    for spec in sections_spec:
        vals = spec['values']
        sec_total = len(vals)
        sec_done = sum(1 for v in vals if _is_filled(v))
        total_count += sec_total
        completed_count += sec_done
        is_complete = sec_done == sec_total
        if not is_complete:
            incomplete_sections.append(spec['title'])
        section_status.append({
            'key': spec['key'],
            'title': spec['title'],
            'completed': sec_done,
            'total': sec_total,
            'is_complete': is_complete,
        })

    percentage = round((completed_count / total_count) * 100) if total_count else 0

    return {
        'percentage': percentage,
        'completed_count': completed_count,
        'total_count': total_count,
        'section_status': section_status,
        'incomplete_sections': incomplete_sections,
    }
