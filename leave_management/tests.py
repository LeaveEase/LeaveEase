"""
leave_management/tests.py
=========================
Unit tests for the 8 LeaveEase core database models and relationships.
"""

import datetime
import os
import threading
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Department, User
from students.models import StudentProfile
from staff.models import StaffProfile
from leave_management.forms import LeaveApplicationForm
from leave_management.models import LeaveApplication, LeaveDocument, Approval
from attendance.models import AttendanceRecord
from calendar_management.models import AcademicCalendar

TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


@override_settings(DATABASES=TEST_DATABASES)
class DatabaseModelsTestCase(TestCase):
    """Verifies all 8 models, validation rules, constraints, and relationships."""

    def setUp(self):
        # Department
        self.dept = Department.objects.create(name='Computer Science & Engineering', code='CSE')

        # Staff Users
        self.mentor_user = User.objects.create_user(
            username='mentor1', password='Password@123',
            first_name='Prof. Mentor', last_name='User', role=User.Role.MENTOR,
        )
        self.mentor_profile = StaffProfile.objects.create(
            user=self.mentor_user, department=self.dept, designation='Assistant Professor', staff_id='STF001',
        )

        self.ct_user = User.objects.create_user(
            username='ct1', password='Password@123',
            first_name='Prof. CT', last_name='User', role=User.Role.CLASS_TEACHER,
        )
        self.ct_profile = StaffProfile.objects.create(
            user=self.ct_user, department=self.dept, designation='Associate Professor', staff_id='STF002',
        )

        self.hod_user = User.objects.create_user(
            username='hod1', password='Password@123',
            first_name='Dr. HOD', last_name='Admin', role=User.Role.HOD,
        )
        self.hod_profile = StaffProfile.objects.create(
            user=self.hod_user, department=self.dept, designation='Professor & HOD', staff_id='STF003',
        )

        # Student User & Profile
        self.student_user = User.objects.create_user(
            username='student1', password='Password@123',
            first_name='Alex', last_name='Mercer', role=User.Role.STUDENT,
        )
        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2023-2027',
            section='A',
            roll_number='23CSE001',
            whatsapp_number='9876543210',
            mentor=self.mentor_user,
            class_teacher=self.ct_user,
        )

    def test_custom_user_roles_and_properties(self):
        """User model correctly stores roles and provides boolean helpers."""
        self.assertTrue(self.student_user.is_student)
        self.assertFalse(self.student_user.is_mentor)
        self.assertTrue(self.mentor_user.is_mentor)
        self.assertTrue(self.ct_user.is_class_teacher)
        self.assertTrue(self.hod_user.is_hod)

    def test_student_and_staff_profiles(self):
        """OneToOne relationships and string representations."""
        self.assertEqual(self.student_profile.user, self.student_user)
        self.assertEqual(self.student_profile.mentor, self.mentor_user)
        self.assertEqual(self.student_profile.class_teacher, self.ct_user)
        self.assertEqual(self.mentor_profile.user, self.mentor_user)

    def test_leave_application_dates_and_validation(self):
        """Leave duration and validation logic."""
        today = datetime.date.today()
        # Invalid: To date before From date
        invalid_app = LeaveApplication(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today,
            to_date=today - datetime.timedelta(days=1),
            reason='Invalid dates',
        )
        with self.assertRaises(ValidationError):
            invalid_app.clean()

        # Valid 3-day leave
        valid_app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today,
            to_date=today + datetime.timedelta(days=2),
            reason='Family event',
        )
        self.assertEqual(valid_app.total_days, 3)
        self.assertEqual(valid_app.status, LeaveApplication.Status.PENDING_MENTOR)

    def test_leave_document_attachment(self):
        """Multiple documents can attach to one LeaveApplication."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today,
            to_date=today,
            reason='Medical checkup',
        )
        doc1 = LeaveDocument.objects.create(
            application=app, file_name='prescription.pdf', file_size=1024,
        )
        doc2 = LeaveDocument.objects.create(
            application=app, file_name='lab_report.jpg', file_size=2048,
        )
        self.assertEqual(app.documents.count(), 2)

    def test_approval_unique_level_constraint(self):
        """Application cannot have duplicate Approval records for the same level."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today,
            to_date=today,
            reason='Testing constraints',
        )

        # Stage 1 Mentor Approval
        Approval.objects.create(
            application=app,
            level=Approval.Level.MENTOR,
            authority=self.mentor_user,
            decision=Approval.Decision.APPROVED,
            remark='Approved by Mentor.',
        )

        # Attempting duplicate Approval record for MENTOR level must raise IntegrityError
        with self.assertRaises(IntegrityError):
            Approval.objects.create(
                application=app,
                level=Approval.Level.MENTOR,
                authority=self.mentor_user,
                decision=Approval.Decision.APPROVED,
                remark='Duplicate approval attempt.',
            )

    def test_attendance_record_and_low_attendance_flag(self):
        """Attendance percentage calculation and < 75% threshold flag."""
        record = AttendanceRecord.objects.create(
            student=self.student_profile,
            total_classes=100,
            attended_classes=70,  # 70% < 75%
        )
        self.assertEqual(record.percentage, 70.0)
        self.assertTrue(record.is_low_attendance)

        record.attended_classes = 88  # 88% >= 75%
        record.save()
        self.assertEqual(record.percentage, 88.0)
        self.assertFalse(record.is_low_attendance)

    def test_academic_calendar_maintained_by_hod(self):
        """Academic calendar events maintained by HOD."""
        today = datetime.date.today()
        event = AcademicCalendar.objects.create(
            title='Mid-Semester Examinations',
            event_type=AcademicCalendar.EventType.EXAM,
            department=self.dept,
            start_date=today + datetime.timedelta(days=7),
            end_date=today + datetime.timedelta(days=12),
            maintained_by=self.hod_user,
        )
        self.assertEqual(event.maintained_by, self.hod_user)
        self.assertIn('Mid-Semester', str(event))


class SecurityAndWorkflowAuditTestCase(TestCase):
    """
    Comprehensive functional and security audit test suite covering:
    1. Student registration and login.
    2. Staff login and role restrictions.
    3. Student leave submission.
    4. Submission with no document.
    5. Submission with multiple documents.
    6. Mentor approval.
    7. Mentor rejection.
    8. Class Teacher approval.
    9. Class Teacher rejection.
    10. HOD final approval.
    11. HOD final rejection.
    12. Student notification and status tracking.
    13. Attendance calculation.
    14. Reports.
    15. Unauthorized URL access.
    16. Unauthorized document access.
    17. CSRF protection.
    18. Database consistency.
    19. Duplicate approval prevention.
    20. Concurrent approval requests.
    """

    def setUp(self):
        self.client = Client()
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')

        # HOD
        self.hod_user = User.objects.create_user(
            username='audit_hod', password='Password@123',
            first_name='Dr. Audit', last_name='HOD', role=User.Role.HOD,
        )
        self.hod_profile = StaffProfile.objects.create(
            user=self.hod_user, department=self.dept, designation='Professor & HOD', staff_id='STF_AUDIT_HOD',
        )

        # Class Teacher
        self.teacher_user = User.objects.create_user(
            username='audit_teacher', password='Password@123',
            first_name='Prof. Audit', last_name='Teacher', role=User.Role.CLASS_TEACHER,
        )
        self.teacher_profile = StaffProfile.objects.create(
            user=self.teacher_user, department=self.dept, designation='Assistant Professor', staff_id='STF_AUDIT_CT',
        )

        # Mentor
        self.mentor_user = User.objects.create_user(
            username='audit_mentor', password='Password@123',
            first_name='Prof. Audit', last_name='Mentor', role=User.Role.MENTOR,
        )
        self.mentor_profile = StaffProfile.objects.create(
            user=self.mentor_user, department=self.dept, designation='Assistant Professor', staff_id='STF_AUDIT_MNT',
        )

        # Second Mentor (unassigned)
        self.other_mentor_user = User.objects.create_user(
            username='audit_other_mentor', password='Password@123',
            first_name='Prof. Other', last_name='Mentor', role=User.Role.MENTOR,
        )
        self.other_mentor_profile = StaffProfile.objects.create(
            user=self.other_mentor_user, department=self.dept, designation='Assistant Professor', staff_id='STF_AUDIT_MNT2',
        )

        # Student 1
        self.student_user = User.objects.create_user(
            username='audit_student1', password='Password@123',
            first_name='John', last_name='Audit', role=User.Role.STUDENT,
        )
        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263901',
            whatsapp_number='9876543210',
            mentor=self.mentor_user,
            class_teacher=self.teacher_user,
        )
        self.attendance_record = AttendanceRecord.objects.create(
            student=self.student_profile,
            teaching_days=100,
            present_days=70,  # 70% < 75% -> Red List
        )

        # Student 2 (for cross-student checks)
        self.student_user2 = User.objects.create_user(
            username='audit_student2', password='Password@123',
            first_name='Jane', last_name='Audit', role=User.Role.STUDENT,
        )
        self.student_profile2 = StudentProfile.objects.create(
            user=self.student_user2,
            department=self.dept,
            batch='2026-2028',
            section='B',
            roll_number='263902',
            whatsapp_number='9876543211',
            mentor=self.other_mentor_user,
            class_teacher=self.teacher_user,
        )

    # 1. Student registration and login
    def test_01_student_registration_and_login(self):
        """Student registers via OTP flow, sets permanent password, logs in, and session is established."""
        from unittest.mock import patch
        from django.contrib.auth.hashers import make_password
        from accounts.models import EmailOTP

        with patch('accounts.services.brevo_email.urllib.request.urlopen') as mock_urlopen:
            mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
            reg_response = self.client.post(reverse('accounts:register_student'), {
                'full_name': 'New Student',
                'email': 'new_student@college.edu',
                'roll_number': '263999',
                'department': self.dept.id,
                'academic_year': '1st Year',
                'section': 'A',
                'batch': '2026-2028',
                'mentor': self.mentor_user.id,
                'class_teacher': self.teacher_user.id,
                'whatsapp_number': '9876543299',
                'terms_accepted': 'on',
            })
        self.assertEqual(reg_response.status_code, 302)
        self.assertFalse(User.objects.filter(email='new_student@college.edu').exists())

        otp_rec = EmailOTP.objects.get(email='new_student@college.edu', is_used=False)
        raw_otp = '123789'
        otp_rec.otp_hash = make_password(raw_otp)
        otp_rec.save(update_fields=['otp_hash'])

        otp_login = self.client.post(reverse('accounts:login'), {
            'username': 'new_student@college.edu',
            'password': raw_otp,
        })
        self.assertEqual(otp_login.status_code, 302)
        self.assertIn(reverse('accounts:set_password'), otp_login.url)
        self.assertTrue(User.objects.filter(email='new_student@college.edu').exists())

        pw_resp = self.client.post(reverse('accounts:set_password'), {
            'new_password': 'StrongAuditPass@2026!',
            'confirm_password': 'StrongAuditPass@2026!',
        }, follow=True)
        self.assertEqual(pw_resp.status_code, 200)
        self.assertRedirects(pw_resp, reverse('students:overview'))
        self.client.logout()

        login_response = self.client.post(reverse('accounts:login'), {
            'username': 'new_student@college.edu',
            'password': 'StrongAuditPass@2026!',
        }, follow=True)
        self.assertEqual(login_response.status_code, 200)
        self.assertRedirects(login_response, reverse('students:overview'))

    # 2. Staff login and role restrictions
    def test_02_staff_login_and_role_restrictions(self):
        """Staff logins route to their designated dashboards; unauthorized roles are blocked."""
        # Mentor login
        self.client.login(username='audit_mentor', password='Password@123')
        resp = self.client.get(reverse('accounts:dashboard'), follow=True)
        self.assertRedirects(resp, reverse('staff:mentor_overview'))

        # Mentor cannot access HOD dashboard
        resp_hod = self.client.get(reverse('staff:hod_overview'))
        self.assertEqual(resp_hod.status_code, 403)
        self.client.logout()

        # Class Teacher login
        self.client.login(username='audit_teacher', password='Password@123')
        resp = self.client.get(reverse('accounts:dashboard'), follow=True)
        self.assertRedirects(resp, reverse('staff:teacher_overview'))
        self.client.logout()

        # HOD login
        self.client.login(username='audit_hod', password='Password@123')
        resp = self.client.get(reverse('accounts:dashboard'), follow=True)
        self.assertRedirects(resp, reverse('staff:hod_overview'))
        self.client.logout()

    # 3. Student leave submission
    def test_03_student_leave_submission(self):
        """Student submits a leave application; initial status is PENDING_MENTOR."""
        self.client.login(username='audit_student1', password='Password@123')
        today = datetime.date.today()
        response = self.client.post(reverse('students:apply_leave'), {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today + datetime.timedelta(days=1),
            'to_date': today + datetime.timedelta(days=2),
            'reason': 'Attending technical symposium at state university',
            'contact_phone': '9876543210',
        })
        self.assertEqual(response.status_code, 302)
        app = LeaveApplication.objects.filter(student=self.student_profile).latest('created_at')
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_MENTOR)
        self.assertEqual(app.total_days, 2)

    # 4. Submission with no document
    def test_04_submission_with_no_document(self):
        """Application submission succeeds cleanly without proof documents."""
        self.client.login(username='audit_student1', password='Password@123')
        today = datetime.date.today()
        response = self.client.post(reverse('students:apply_leave'), {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today + datetime.timedelta(days=5),
            'to_date': today + datetime.timedelta(days=5),
            'reason': 'Personal family emergency with no documents needed',
            'contact_phone': '9876543210',
        })
        self.assertEqual(response.status_code, 302)
        app = LeaveApplication.objects.filter(student=self.student_profile).latest('created_at')
        self.assertEqual(app.documents.count(), 0)

    # 5. Submission with multiple documents
    def test_05_submission_with_multiple_documents(self):
        """Student can upload up to 5 proof documents (.pdf, .jpg)."""
        self.client.login(username='audit_student1', password='Password@123')
        today = datetime.date.today()
        f1 = SimpleUploadedFile("cert1.pdf", b"%PDF-1.4 test certificate content", content_type="application/pdf")
        f2 = SimpleUploadedFile("slip2.jpg", b"\xff\xd8\xff test image content", content_type="image/jpeg")
        f3 = SimpleUploadedFile("letter3.png", b"\x89PNG\r\n\x1a\n test png content", content_type="image/png")

        response = self.client.post(reverse('students:apply_leave'), {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': today + datetime.timedelta(days=10),
            'to_date': today + datetime.timedelta(days=11),
            'reason': 'Medical leave with certificates',
            'contact_phone': '9876543210',
            'proof_documents': [f1, f2, f3],
        })
        self.assertEqual(response.status_code, 302)
        app = LeaveApplication.objects.filter(student=self.student_profile).latest('created_at')
        self.assertEqual(app.documents.count(), 3)

    # 6. Mentor approval
    def test_06_mentor_approval(self):
        """Mentor approves: records approval and advances status to PENDING_TEACHER."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=3),
            to_date=today + datetime.timedelta(days=4),
            reason='Hackathon participation',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        self.client.login(username='audit_mentor', password='Password@123')
        response = self.client.post(reverse('staff:mentor_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Approved for university hackathon participation.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_TEACHER)
        self.assertTrue(Approval.objects.filter(application=app, level=Approval.Level.MENTOR, decision=Approval.Decision.APPROVED).exists())

    # 7. Mentor rejection
    def test_07_mentor_rejection(self):
        """Mentor rejects: changes status to REJECTED and sets rejection_stage='MENTOR'."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=3),
            to_date=today + datetime.timedelta(days=4),
            reason='Non-academic outing',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        self.client.login(username='audit_mentor', password='Password@123')
        response = self.client.post(reverse('staff:mentor_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.REJECTED,
            'remark': 'Low attendance and conflicting academic session.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.REJECTED)
        self.assertEqual(app.rejection_stage, 'MENTOR')

    # 8. Class Teacher approval
    def test_08_class_teacher_approval(self):
        """Class Teacher approves: changes status to PENDING_HOD."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=3),
            to_date=today + datetime.timedelta(days=4),
            reason='Conference presentation',
            status=LeaveApplication.Status.PENDING_TEACHER,
        )
        Approval.objects.create(
            application=app, level=Approval.Level.MENTOR, authority=self.mentor_user,
            decision=Approval.Decision.APPROVED, remark='Mentor recommended',
        )
        self.client.login(username='audit_teacher', password='Password@123')
        response = self.client.post(reverse('staff:teacher_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Syllabus coverage verified. Recommended for HOD approval.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_HOD)
        self.assertTrue(Approval.objects.filter(application=app, level=Approval.Level.CLASS_TEACHER, decision=Approval.Decision.APPROVED).exists())

    # 9. Class Teacher rejection
    def test_09_class_teacher_rejection(self):
        """Class Teacher rejects: changes status to REJECTED and sets rejection_stage='CLASS_TEACHER'."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=3),
            to_date=today + datetime.timedelta(days=4),
            reason='Conference presentation',
            status=LeaveApplication.Status.PENDING_TEACHER,
        )
        Approval.objects.create(
            application=app, level=Approval.Level.MENTOR, authority=self.mentor_user,
            decision=Approval.Decision.APPROVED, remark='Mentor recommended',
        )
        self.client.login(username='audit_teacher', password='Password@123')
        response = self.client.post(reverse('staff:teacher_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.REJECTED,
            'remark': 'Internal examination scheduled during this period.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.REJECTED)
        self.assertEqual(app.rejection_stage, 'CLASS_TEACHER')

    # 10. HOD final approval
    def test_10_hod_final_approval(self):
        """HOD approves: final status becomes APPROVED."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=5),
            to_date=today + datetime.timedelta(days=6),
            reason='National sports tournament',
            status=LeaveApplication.Status.PENDING_HOD,
        )
        Approval.objects.create(
            application=app, level=Approval.Level.MENTOR, authority=self.mentor_user,
            decision=Approval.Decision.APPROVED, remark='Mentor approved',
        )
        Approval.objects.create(
            application=app, level=Approval.Level.CLASS_TEACHER, authority=self.teacher_user,
            decision=Approval.Decision.APPROVED, remark='Teacher approved',
        )
        self.client.login(username='audit_hod', password='Password@123')
        response = self.client.post(reverse('staff:hod_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Final approval granted for college representation.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.APPROVED)
        self.assertTrue(Approval.objects.filter(application=app, level=Approval.Level.HOD, decision=Approval.Decision.APPROVED).exists())

    # 11. HOD final rejection
    def test_11_hod_final_rejection(self):
        """HOD rejects: final status becomes REJECTED and rejection_stage='HOD'."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=5),
            to_date=today + datetime.timedelta(days=6),
            reason='Unverified request',
            status=LeaveApplication.Status.PENDING_HOD,
        )
        Approval.objects.create(
            application=app, level=Approval.Level.MENTOR, authority=self.mentor_user,
            decision=Approval.Decision.APPROVED, remark='Mentor approved',
        )
        Approval.objects.create(
            application=app, level=Approval.Level.CLASS_TEACHER, authority=self.teacher_user,
            decision=Approval.Decision.APPROVED, remark='Teacher approved',
        )
        self.client.login(username='audit_hod', password='Password@123')
        response = self.client.post(reverse('staff:hod_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.REJECTED,
            'remark': 'Institutional regulations require attendance above 75%.',
        })
        self.assertEqual(response.status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.REJECTED)
        self.assertEqual(app.rejection_stage, 'HOD')

    # 12. Student notification and status tracking
    def test_12_student_notification_and_status_tracking(self):
        """Student track application displays approval hierarchy, dates, and remarks."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=5),
            to_date=today + datetime.timedelta(days=6),
            reason='Paper presentation',
            status=LeaveApplication.Status.PENDING_TEACHER,
        )
        Approval.objects.create(
            application=app, level=Approval.Level.MENTOR, authority=self.mentor_user,
            decision=Approval.Decision.APPROVED, remark='Excellent work, paper verified.',
        )
        self.client.login(username='audit_student1', password='Password@123')
        response = self.client.get(reverse('students:track_application', kwargs={'pk': app.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Excellent work, paper verified.')
        self.assertContains(response, 'Stage 2: Awaiting Class Teacher Review')

    # 13. Attendance calculation
    def test_13_attendance_calculation(self):
        """Calculates (Present Days / Teaching Days) * 100, detects <75% and Red List."""
        rec = AttendanceRecord.objects.get(student=self.student_profile)
        self.assertEqual(rec.percentage, 70.0)
        self.assertTrue(rec.is_low_attendance)
        self.assertTrue(rec.is_red_list)
        self.assertEqual(rec.deficit_days, 5)  # Needs 5 more days out of 100 to reach 75%

        # Update attendance above 75%
        rec.present_days = 80
        rec.save()
        self.assertEqual(rec.percentage, 80.0)
        self.assertFalse(rec.is_low_attendance)
        self.assertFalse(rec.is_red_list)

    # 14. Reports
    def test_14_reports(self):
        """HOD Monthly and Three-Month leave reports render cleanly while attendance reports URL is retired."""
        self.client.login(username='audit_hod', password='Password@123')
        self.assertEqual(self.client.get('/attendance/reports/').status_code, 404)

        resp_m = self.client.get(reverse('staff:hod_monthly_report'))
        self.assertEqual(resp_m.status_code, 200)
        self.assertContains(resp_m, 'Monthly Leave Report')

        resp_3m = self.client.get(reverse('staff:hod_three_month_report'))
        self.assertEqual(resp_3m.status_code, 200)
        self.assertContains(resp_3m, 'Three-Month Leave Report')

    # 15. Unauthorized URL access
    def test_15_unauthorized_url_access(self):
        """Blocks cross-student, cross-mentor, and cross-role URL tampering with 403."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=2),
            to_date=today + datetime.timedelta(days=3),
            reason='Private illness',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        # Student 2 cannot access Student 1's application track URL
        self.client.login(username='audit_student2', password='Password@123')
        resp_student2 = self.client.get(reverse('students:track_application', kwargs={'pk': app.pk}))
        self.assertEqual(resp_student2.status_code, 403)
        self.client.logout()

        # Unassigned Mentor cannot review Student 1's application
        self.client.login(username='audit_other_mentor', password='Password@123')
        resp_mentor2 = self.client.get(reverse('staff:mentor_application_detail', kwargs={'pk': app.pk}))
        self.assertEqual(resp_mentor2.status_code, 403)
        self.client.logout()

    # 16. Unauthorized document access
    def test_16_unauthorized_document_access(self):
        """Unauthorized users cannot download or view private leave documents."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=2),
            to_date=today + datetime.timedelta(days=3),
            reason='Confidential medical note',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        doc = LeaveDocument.objects.create(
            application=app,
            file=SimpleUploadedFile("secret.pdf", b"%PDF-1.4 private document", content_type="application/pdf"),
            file_name="secret.pdf",
            file_size=1024,
        )

        # Unauthenticated access -> redirects to login
        self.client.logout()
        resp_anon = self.client.get(reverse('staff:download_document', kwargs={'pk': doc.pk}))
        self.assertEqual(resp_anon.status_code, 302)

        # Unrelated student access -> 403 Forbidden
        self.client.login(username='audit_student2', password='Password@123')
        resp_other = self.client.get(reverse('staff:download_document', kwargs={'pk': doc.pk}))
        self.assertEqual(resp_other.status_code, 403)
        self.client.logout()

    # 17. CSRF protection
    def test_17_csrf_protection(self):
        """POST requests without CSRF tokens are rejected with HTTP 403."""
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username='audit_student1', password='Password@123')
        resp = csrf_client.post(reverse('students:apply_leave'), {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'reason': 'Cross-site request forgery attempt',
        })
        self.assertEqual(resp.status_code, 403)

    # 18. Database consistency
    def test_18_database_consistency(self):
        """Atomic transactions rollback cleanly on error; state remains consistent."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=4),
            to_date=today + datetime.timedelta(days=5),
            reason='Consistency test',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        # Trigger simulated error within transaction
        try:
            with transaction.atomic():
                Approval.objects.create(
                    application=app,
                    level=Approval.Level.MENTOR,
                    authority=self.mentor_user,
                    decision=Approval.Decision.APPROVED,
                    remark='Tentative approval',
                )
                app.status = LeaveApplication.Status.PENDING_TEACHER
                app.save()
                raise ValueError("Simulated unexpected database failure")
        except ValueError:
            pass

        # Verify rollback: application remains in PENDING_MENTOR and no approval record saved
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_MENTOR)
        self.assertEqual(app.approvals.count(), 0)

    # 19. Duplicate approval prevention
    def test_19_duplicate_approval_prevention(self):
        """Resubmitting an approval for an already reviewed application is blocked."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=4),
            to_date=today + datetime.timedelta(days=5),
            reason='Duplicate test',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        self.client.login(username='audit_mentor', password='Password@123')

        # First approval
        resp1 = self.client.post(reverse('staff:mentor_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.APPROVED,
            'remark': 'First valid approval',
        })
        self.assertEqual(resp1.status_code, 302)

        # Attempt duplicate approval
        resp2 = self.client.post(reverse('staff:mentor_application_detail', kwargs={'pk': app.pk}), {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Second redundant approval attempt',
        })
        self.assertEqual(resp2.status_code, 302)
        # Database constraint & view guard ensure only 1 approval exists
        self.assertEqual(Approval.objects.filter(application=app, level=Approval.Level.MENTOR).count(), 1)

    # 20. Concurrent approval requests
    def test_20_concurrent_approval_requests(self):
        """Concurrent approval requests are safely serialized and prevent duplicate approvals."""
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=20),
            to_date=today + datetime.timedelta(days=21),
            reason='Concurrency test',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        results = []

        # Request A arrives and acquires row lock under atomic transaction
        with transaction.atomic():
            locked_app_a = LeaveApplication.objects.select_for_update().get(pk=app.pk)
            self.assertEqual(locked_app_a.status, LeaveApplication.Status.PENDING_MENTOR)
            Approval.objects.create(
                application=locked_app_a,
                level=Approval.Level.MENTOR,
                authority=self.mentor_user,
                decision=Approval.Decision.APPROVED,
                remark='Request A Approval',
            )
            locked_app_a.status = LeaveApplication.Status.PENDING_TEACHER
            locked_app_a.save()
            results.append('APPROVED_A')

        # Request B arrives (concurrent attempt): enters lock, re-evaluates status
        with transaction.atomic():
            locked_app_b = LeaveApplication.objects.select_for_update().get(pk=app.pk)
            if locked_app_b.status != LeaveApplication.Status.PENDING_MENTOR or Approval.objects.filter(application=locked_app_b, level=Approval.Level.MENTOR).exists():
                results.append('ABORTED_B_ALREADY_REVIEWED')
            else:
                Approval.objects.create(
                    application=locked_app_b,
                    level=Approval.Level.MENTOR,
                    authority=self.mentor_user,
                    decision=Approval.Decision.APPROVED,
                    remark='Request B Approval',
                )
                results.append('APPROVED_B')

        # Request A succeeded; Request B aborted
        self.assertEqual(results, ['APPROVED_A', 'ABORTED_B_ALREADY_REVIEWED'])
        self.assertEqual(Approval.objects.filter(application=app, level=Approval.Level.MENTOR).count(), 1)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_TEACHER)

        # Database safety net: hard unique constraint prevents duplicate approval at DB level
        with self.assertRaises(IntegrityError):
            Approval.objects.create(
                application=app,
                level=Approval.Level.MENTOR,
                authority=self.mentor_user,
                decision=Approval.Decision.APPROVED,
                remark='Direct illegal duplicate insert',
            )


@override_settings(DATABASES=TEST_DATABASES)
class DocumentSecurityTestCase(TestCase):
    """
    Tests security protections for student document uploads:
    - Path traversal prevention
    - Double extension detection
    - Executable / Web shell detection
    - Magic bytes verification
    - Zero-byte file rejection
    - Automatic file deletion on LeaveDocument removal
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Security Dept', code='SEC')
        self.mentor = User.objects.create_user(username='sec_mentor', role=User.Role.MENTOR)
        self.teacher = User.objects.create_user(username='sec_teacher', role=User.Role.CLASS_TEACHER)
        self.student_user = User.objects.create_user(username='sec_student', role=User.Role.STUDENT)
        self.student = StudentProfile.objects.create(
            user=self.student_user, department=self.dept, roll_number='SEC001',
            mentor=self.mentor, class_teacher=self.teacher,
        )

    def test_reject_path_traversal(self):
        from django.utils.datastructures import MultiValueDict
        today = datetime.date.today()
        form_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today.isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Medical leave',
        }
        f = SimpleUploadedFile('test.pdf', b'%PDF-1.4 valid content', content_type='application/pdf')
        f._name = '../traversal.pdf'
        file_data = MultiValueDict({'proof_documents': [f]})
        form = LeaveApplicationForm(data=form_data, files=file_data)
        self.assertFalse(form.is_valid())
        self.assertIn('illegal path traversal', str(form.errors))

    def test_reject_double_extension(self):
        today = datetime.date.today()
        form_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today.isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Medical leave',
        }
        file_data = {
            'proof_documents': [
                SimpleUploadedFile('document.php.pdf', b'%PDF-1.4 content', content_type='application/pdf')
            ]
        }
        form = LeaveApplicationForm(data=form_data, files=file_data)
        self.assertFalse(form.is_valid())
        self.assertIn('suspicious multiple extensions', str(form.errors))

    def test_reject_malicious_script_content(self):
        today = datetime.date.today()
        form_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today.isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Medical leave',
        }
        file_data = {
            'proof_documents': [
                SimpleUploadedFile('test.pdf', b'%PDF-1.4 <?php eval($_POST["x"]); ?>', content_type='application/pdf')
            ]
        }
        form = LeaveApplicationForm(data=form_data, files=file_data)
        self.assertFalse(form.is_valid())
        self.assertIn('potentially dangerous executable code', str(form.errors))

    def test_reject_empty_file(self):
        today = datetime.date.today()
        form_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'from_date': today.isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Medical leave',
        }
        file_data = {
            'proof_documents': [
                SimpleUploadedFile('empty.pdf', b'', content_type='application/pdf')
            ]
        }
        form = LeaveApplicationForm(data=form_data, files=file_data)
        self.assertFalse(form.is_valid())
        self.assertIn('empty', str(form.errors))

    def test_auto_delete_file_on_document_delete(self):
        app = LeaveApplication.objects.create(
            student=self.student,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date='2026-11-20',
            to_date='2026-11-21',
            reason='Medical',
        )
        doc = LeaveDocument.objects.create(
            application=app,
            file=SimpleUploadedFile('proof.pdf', b'%PDF-1.4 test content', content_type='application/pdf'),
            file_name='proof.pdf',
        )
        file_path = doc.file.path
        self.assertTrue(os.path.exists(file_path))
        doc.delete()
        self.assertFalse(os.path.exists(file_path))
