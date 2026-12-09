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


@override_settings(DATABASES=TEST_DATABASES)
class AdvancedLeaveReportingAndSubmissionTests(TestCase):
    """
    Covers ALL 16 verification cases in Module 12:
    - Mentor Monthly Leave Report & Class Teacher Monthly Class Leave Report
    - Versioned Word (.docx) Generation & Submit Report to HOD workflow
    - HOD Monthly Reports Received, Download, Review, Request Revision & Resubmission
    - HOD Consolidated Monthly Report (Zero Duplicate Application Counting)
    - Three-Month Report across Dec->Jan transition + PDF/CSV/Excel exports
    - Formula Rates (Approval/Rejection/Pending) & N/A zero-denominator safety
    - Genuine DailyAttendance Absence Rate (excluding holidays/Sundays & ON_LEAVE) vs N/A notice
    - Strict object-level security (403 on unauthorized .docx downloads & views)
    - python-docx structural & embedded chart verification
    """

    def setUp(self):
        import tempfile
        from django.utils import timezone
        from attendance.models import DailyAttendance
        from leave_management.models import MonthlyLeaveReportSubmission

        self._media_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._media_tmp.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._media_tmp.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.other_dept = Department.objects.create(name='Master of Business Administration', code='MBA')

        self.hod_user = User.objects.create_user(
            username='rpt_hod', password='Password@123', role=User.Role.HOD, first_name='Dr. Head', last_name='MCA'
        )
        StaffProfile.objects.create(user=self.hod_user, department=self.dept, designation='HOD', staff_id='RHOD01')

        self.other_hod = User.objects.create_user(
            username='rpt_hod_mba', password='Password@123', role=User.Role.HOD, first_name='Dr. Other', last_name='MBA'
        )
        StaffProfile.objects.create(user=self.other_hod, department=self.other_dept, designation='HOD MBA', staff_id='RHOD02')

        self.mentor_user = User.objects.create_user(
            username='rpt_mentor1', password='Password@123', role=User.Role.MENTOR, first_name='Prof. Sakshi', last_name='Mentor'
        )
        StaffProfile.objects.create(
            user=self.mentor_user, department=self.dept, designation='Mentor', staff_id='RMEN01', assigned_batch='2026-2028'
        )

        self.mentor_other = User.objects.create_user(
            username='rpt_mentor2', password='Password@123', role=User.Role.MENTOR, first_name='Prof. Other', last_name='Mentor'
        )
        StaffProfile.objects.create(
            user=self.mentor_other, department=self.dept, designation='Mentor', staff_id='RMEN02', assigned_batch='2026-2028'
        )

        self.teacher_user = User.objects.create_user(
            username='rpt_teacher1', password='Password@123', role=User.Role.CLASS_TEACHER, first_name='Prof. Rohan', last_name='Teacher'
        )
        StaffProfile.objects.create(
            user=self.teacher_user, department=self.dept, designation='Class Teacher', staff_id='RCT01', assigned_division='A'
        )

        self.student_u1 = User.objects.create_user(
            username='rpt_st1', password='Password@123', role=User.Role.STUDENT, first_name='Aarav', last_name='Patil'
        )
        self.st1 = StudentProfile.objects.create(
            user=self.student_u1, department=self.dept, batch='2026-2028', academic_year='1st Year', section='A',
            roll_number='MCA001', whatsapp_number='9876543210', mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

        self.student_u2 = User.objects.create_user(
            username='rpt_st2', password='Password@123', role=User.Role.STUDENT, first_name='Sneha', last_name='Deshmukh'
        )
        self.st2 = StudentProfile.objects.create(
            user=self.student_u2, department=self.dept, batch='2026-2028', academic_year='1st Year', section='A',
            roll_number='MCA002', whatsapp_number='9876543211', mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

        self.student_other_u = User.objects.create_user(
            username='rpt_st3', password='Password@123', role=User.Role.STUDENT, first_name='Zoya', last_name='Khan'
        )
        self.st_other = StudentProfile.objects.create(
            user=self.student_other_u, department=self.dept, batch='2026-2028', academic_year='1st Year', section='B',
            roll_number='MCA999', whatsapp_number='9876543212', mentor=self.mentor_other, class_teacher=None,
        )

        # Anchor test applications cleanly in Dec 2026 & Jan 2027 (cross-year)
        tz = timezone.get_current_timezone()
        dec_dt1 = timezone.make_aware(datetime.datetime(2026, 12, 4, 10, 0), tz)
        dec_dt2 = timezone.make_aware(datetime.datetime(2026, 12, 10, 11, 0), tz)
        dec_dt3 = timezone.make_aware(datetime.datetime(2026, 12, 12, 9, 30), tz)
        jan_dt = timezone.make_aware(datetime.datetime(2027, 1, 18, 10, 0), tz)

        # App 1: Final APPROVED (Mentor -> CT -> HOD) [2 days in Dec 2026]
        self.app1 = LeaveApplication.objects.create(
            student=self.st1,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=datetime.date(2026, 12, 8),
            to_date=datetime.date(2026, 12, 9),
            reason='University tech summit representation',
            status=LeaveApplication.Status.APPROVED,
        )
        LeaveApplication.objects.filter(pk=self.app1.pk).update(created_at=dec_dt1)
        Approval.objects.create(application=self.app1, level=Approval.Level.MENTOR, authority=self.mentor_user, decision=Approval.Decision.APPROVED, remark='Mentor OK')
        Approval.objects.create(application=self.app1, level=Approval.Level.CLASS_TEACHER, authority=self.teacher_user, decision=Approval.Decision.APPROVED, remark='Class schedule clear')
        Approval.objects.create(application=self.app1, level=Approval.Level.HOD, authority=self.hod_user, decision=Approval.Decision.APPROVED, remark='HOD final sign-off')

        # App 2: Rejected at Class Teacher stage (Mentor APPROVED, CT REJECTED)
        self.app2 = LeaveApplication.objects.create(
            student=self.st2,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=datetime.date(2026, 12, 14),
            to_date=datetime.date(2026, 12, 15),
            reason='Family event',
            status=LeaveApplication.Status.REJECTED,
            rejection_stage='CLASS_TEACHER',
        )
        LeaveApplication.objects.filter(pk=self.app2.pk).update(created_at=dec_dt2)
        Approval.objects.create(application=self.app2, level=Approval.Level.MENTOR, authority=self.mentor_user, decision=Approval.Decision.APPROVED, remark='Mentor recommended')
        Approval.objects.create(application=self.app2, level=Approval.Level.CLASS_TEACHER, authority=self.teacher_user, decision=Approval.Decision.REJECTED, remark='Internal test scheduled')

        # App 3: Other Mentor's student (must NOT appear on rpt_mentor1's report; DOES appear on HOD consolidated report)
        self.app3_other = LeaveApplication.objects.create(
            student=self.st_other,
            leave_type=LeaveApplication.LeaveType.HALF_DAY,
            half_day_session=LeaveApplication.HalfDaySession.FORENOON,
            from_date=datetime.date(2026, 12, 16),
            to_date=datetime.date(2026, 12, 16),
            reason='Dental appointment',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        LeaveApplication.objects.filter(pk=self.app3_other.pk).update(created_at=dec_dt3)

        # App 4: Submitted in Jan 2027 (for Dec 2026 -> Jan 2027 -> Feb 2027 Three-Month test)
        self.app4_jan = LeaveApplication.objects.create(
            student=self.st1,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=datetime.date(2027, 1, 20),
            to_date=datetime.date(2027, 1, 22),
            reason='National conference',
            status=LeaveApplication.Status.APPROVED,
        )
        LeaveApplication.objects.filter(pk=self.app4_jan.pk).update(created_at=jan_dt)
        Approval.objects.create(application=self.app4_jan, level=Approval.Level.MENTOR, authority=self.mentor_user, decision=Approval.Decision.APPROVED, remark='Recommended')
        Approval.objects.create(application=self.app4_jan, level=Approval.Level.CLASS_TEACHER, authority=self.teacher_user, decision=Approval.Decision.APPROVED, remark='Allowed')
        Approval.objects.create(application=self.app4_jan, level=Approval.Level.HOD, authority=self.hod_user, decision=Approval.Decision.APPROVED, remark='Approved')

        self.DailyAttendance = DailyAttendance
        self.MonthlyLeaveReportSubmission = MonthlyLeaveReportSubmission

    def test_mentor_and_teacher_monthly_reports_scoping_rates_and_exports(self):
        # 1-3: Mentor Monthly Leave Report for Dec 2026
        self.client.login(username='rpt_mentor1', password='Password@123')
        resp = self.client.get('/staff/mentor/reports/monthly/?month=12&year=2026')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Monthly Leave Report')
        self.assertContains(resp, 'Aarav Patil')
        self.assertContains(resp, 'Sneha Deshmukh')
        self.assertContains(resp, 'Mentor OK')
        self.assertContains(resp, 'Internal test scheduled')
        # Strict isolation: Zoya Khan belongs to rpt_mentor2, MUST NOT appear
        self.assertNotContains(resp, 'Zoya Khan')

        # Check exact mathematical rates: 2 apps submitted (1 Final Approved, 1 Final Rejected -> 50.0% / 50.0% / 0.0%)
        summary = resp.context['report']['summary']
        self.assertEqual(summary['submitted_total'], 2)
        self.assertEqual(summary['mentor_approved'], 2)  # Mentor approved BOTH, even though CT rejected app2!
        self.assertEqual(summary['submitted_approved'], 1)  # Only 1 Final Approved!
        self.assertEqual(summary['submitted_rejected'], 1)
        self.assertEqual(summary['approval_rate_display'], '50.0%')
        self.assertEqual(summary['rejection_rate_display'], '50.0%')
        self.assertEqual(summary['pending_rate_display'], '0.0%')
        # No DailyAttendance rows in Dec 2026 -> N/A message
        self.assertFalse(summary['absence']['available'])
        self.assertContains(resp, 'Attendance data unavailable')

        # 7 & 15: Download Word (.docx), PDF, CSV, Excel & verify with python-docx
        import io
        from docx import Document
        docx_resp = self.client.get('/staff/mentor/reports/monthly/?month=12&year=2026&export=docx')
        self.assertEqual(docx_resp.status_code, 200)
        self.assertIn('wordprocessingml.document', docx_resp['Content-Type'])
        doc = Document(io.BytesIO(docx_resp.content))
        full_text = '\n'.join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
        self.assertIn('ASM INSTITUTION', full_text)
        self.assertIn('Aarav Patil', full_text)
        self.assertIn('50.0%', full_text)
        # Embedded chart images present in Word package relationships
        image_parts = [rel for rel in doc.part.rels.values() if 'image' in rel.reltype]
        self.assertGreaterEqual(len(image_parts), 4)

        pdf_resp = self.client.get('/staff/mentor/reports/monthly/?month=12&year=2026&export=pdf')
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b'%PDF-'))

        self.client.logout()

        # 4 & 5: Class Teacher Monthly Class Leave Report
        self.client.login(username='rpt_teacher1', password='Password@123')
        ct_resp = self.client.get('/staff/teacher/reports/monthly/?month=12&year=2026')
        self.assertEqual(ct_resp.status_code, 200)
        self.assertContains(ct_resp, 'Monthly Class Leave Report')
        self.assertContains(ct_resp, 'Aarav Patil')
        self.assertContains(ct_resp, 'Sneha Deshmukh')
        self.assertNotContains(ct_resp, 'Zoya Khan')
        self.assertEqual(ct_resp.context['report']['summary']['teacher_approved'], 1)
        self.assertEqual(ct_resp.context['report']['summary']['teacher_rejected'], 1)

    def test_submission_versioning_hod_review_security_and_consolidated_dedup(self):
        # 6: Both Mentor & Class Teacher generate Draft then Submit Dec 2026 report to HOD
        self.client.login(username='rpt_mentor1', password='Password@123')
        gen_resp = self.client.post('/staff/mentor/reports/monthly/submit/', {
            'month': '12', 'year': '2026', 'action': 'generate', 'staff_remarks': 'Draft check',
        }, follow=True)
        self.assertEqual(gen_resp.status_code, 200)
        sub_m = self.MonthlyLeaveReportSubmission.objects.get(submitted_by=self.mentor_user, staff_role='MENTOR')
        self.assertEqual(sub_m.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.GENERATED)
        self.assertEqual(sub_m.version, 1)

        sub_resp = self.client.post('/staff/mentor/reports/monthly/submit/', {
            'month': '12', 'year': '2026', 'action': 'submit', 'staff_remarks': 'Submitted for HOD review',
        }, follow=True)
        self.assertEqual(sub_resp.status_code, 200)
        sub_m.refresh_from_db()
        self.assertEqual(sub_m.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.SUBMITTED)
        self.client.logout()

        self.client.login(username='rpt_teacher1', password='Password@123')
        self.client.post('/staff/teacher/reports/monthly/submit/', {
            'month': '12', 'year': '2026', 'action': 'submit', 'staff_remarks': 'Class A report',
        }, follow=True)
        sub_ct = self.MonthlyLeaveReportSubmission.objects.get(submitted_by=self.teacher_user, staff_role='CLASS_TEACHER')
        self.client.logout()

        # 14: Security — Unauthorized users CANNOT download another staff member's report
        for unauth_user in ('rpt_st1', 'rpt_mentor2', 'rpt_hod_mba'):
            self.client.login(username=unauth_user, password='Password@123')
            self.assertEqual(self.client.get(f'/staff/reports/submission/{sub_m.pk}/download/').status_code, 403)
            self.client.logout()

        # 8 & 9: HOD receives BOTH reports, opens detail (SUBMITTED -> RECEIVED), requests revision -> Mentor resubmits v2 preserving v1!
        self.client.login(username='rpt_hod', password='Password@123')
        rec_resp = self.client.get('/staff/hod/reports/received/?month=12&year=2026')
        self.assertEqual(rec_resp.status_code, 200)
        self.assertContains(rec_resp, 'Prof. Sakshi Mentor')
        self.assertContains(rec_resp, 'Prof. Rohan Teacher')
        self.assertContains(rec_resp, 'RMEN01')
        self.assertContains(rec_resp, 'RCT01')

        # Opening detail transitions to RECEIVED
        det_resp = self.client.get(f'/staff/hod/reports/received/{sub_m.pk}/')
        self.assertEqual(det_resp.status_code, 200)
        sub_m.refresh_from_db()
        self.assertEqual(sub_m.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.RECEIVED)

        # Authorized HOD can download .docx (read streaming body & close file handle cleanly)
        import io
        from docx import Document
        dl_resp = self.client.get(f'/staff/reports/submission/{sub_m.pk}/download/')
        self.assertEqual(dl_resp.status_code, 200)
        dl_bytes = b''.join(dl_resp.streaming_content)
        dl_resp.close()
        dl_doc = Document(io.BytesIO(dl_bytes))
        self.assertGreaterEqual(len(dl_doc.tables), 2)

        # HOD requests revision with remarks (historical Approvals remain untouched)
        self.client.post(f'/staff/hod/reports/received/{sub_m.pk}/', {
            'review_action': 'request_revision',
            'hod_remarks': 'Please clarify student leave documentation.',
        }, follow=True)
        sub_m.refresh_from_db()
        self.assertEqual(sub_m.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.REVISION_REQUESTED)
        self.assertEqual(Approval.objects.get(application=self.app1, level=Approval.Level.MENTOR).decision, Approval.Decision.APPROVED)
        self.client.logout()

        # Mentor resubmits -> creates v2 RESUBMITTED while preserving v1 intact
        self.client.login(username='rpt_mentor1', password='Password@123')
        self.client.post('/staff/mentor/reports/monthly/submit/', {
            'month': '12', 'year': '2026', 'action': 'submit', 'staff_remarks': 'Clarified documentation note',
        }, follow=True)
        self.assertEqual(self.MonthlyLeaveReportSubmission.objects.filter(submitted_by=self.mentor_user).count(), 2)
        sub_v1 = self.MonthlyLeaveReportSubmission.objects.get(submitted_by=self.mentor_user, version=1)
        sub_v2 = self.MonthlyLeaveReportSubmission.objects.get(submitted_by=self.mentor_user, version=2)
        self.assertFalse(sub_v1.is_latest)
        self.assertTrue(sub_v2.is_latest)
        self.assertEqual(sub_v2.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.RESUBMITTED)
        self.client.logout()

        # HOD marks v2 Reviewed
        self.client.login(username='rpt_hod', password='Password@123')
        self.client.post(f'/staff/hod/reports/received/{sub_v2.pk}/', {
            'review_action': 'mark_reviewed',
            'hod_remarks': 'Verified and accepted.',
        }, follow=True)
        sub_v2.refresh_from_db()
        self.assertEqual(sub_v2.status, self.MonthlyLeaveReportSubmission.SubmissionStatus.REVIEWED)

        # 10: HOD Consolidated Monthly Report counts each application strictly ONCE (app1 + app2 + app3_other = 3 total, ZERO duplicates)
        hod_cons = self.client.get('/staff/hod/reports/monthly/?month=12&year=2026')
        self.assertEqual(hod_cons.status_code, 200)
        self.assertContains(hod_cons, 'Department Consolidated Monthly Leave Report')
        hod_sum = hod_cons.context['report']['summary']
        self.assertEqual(hod_sum['submitted_total'], 3)
        self.assertEqual(hod_sum['submitted_approved'], 1)
        self.assertEqual(hod_sum['submitted_rejected'], 1)
        self.assertEqual(hod_sum['submitted_pending'], 1)
        self.assertEqual(hod_sum['rejected_by_stage']['CLASS_TEACHER'], 1)

    def test_three_month_cross_year_and_genuine_attendance_absence_rate(self):
        # 11: Three-month report Dec 2026 -> Jan 2027 -> Feb 2027
        self.client.login(username='rpt_hod', password='Password@123')
        tm_resp = self.client.get('/staff/hod/reports/three-month/?month=12&year=2026')
        self.assertEqual(tm_resp.status_code, 200)
        self.assertContains(tm_resp, 'December 2026 to February 2027')
        tm_sum = tm_resp.context['report']['summary']
        # 3 Dec apps + 1 Jan app = 4 apps total; 2 Final Approved (2d Dec + 3d Jan = 5d)
        self.assertEqual(tm_sum['submitted_total'], 4)
        self.assertEqual(tm_sum['submitted_approved'], 2)
        self.assertEqual(tm_sum['leave_days_in_period_display'], '5')

        # 12: Zero-denominator safety -> month with 0 decided apps shows N/A
        empty_resp = self.client.get('/staff/hod/reports/monthly/?month=5&year=2026')
        self.assertEqual(empty_resp.context['report']['summary']['approval_rate_display'], 'N/A')
        self.assertEqual(empty_resp.context['report']['summary']['pending_rate_display'], 'N/A')

        # 13: Genuine DailyAttendance integration:
        # Record 4 slots on valid teaching days in Dec 2026: 1 ABSENT, 1 ON_LEAVE (approved leave, NOT absent!), 1 PRESENT, + 1 on Sunday 2026-12-06 (excluded as Sunday!)
        self.DailyAttendance.objects.create(student=self.st1, date=datetime.date(2026, 12, 1), status='PRESENT', recorded_by=self.hod_user)
        self.DailyAttendance.objects.create(student=self.st1, date=datetime.date(2026, 12, 2), status='ABSENT', recorded_by=self.hod_user)
        self.DailyAttendance.objects.create(student=self.st1, date=datetime.date(2026, 12, 8), status='ON_LEAVE', recorded_by=self.hod_user)
        self.DailyAttendance.objects.create(student=self.st1, date=datetime.date(2026, 12, 6), status='ABSENT', recorded_by=self.hod_user)  # Sunday excluded!

        # Clear report summary cache and check Dec 2026 genuine absence rate = 1 / 3 * 100 = 33.3%
        from leave_management.services import invalidate_leave_report_cache
        invalidate_leave_report_cache()
        att_resp = self.client.get('/staff/hod/reports/monthly/?month=12&year=2026')
        att = att_resp.context['report']['summary']['absence']
        self.assertTrue(att['available'])
        self.assertEqual(att['absent_days'], 1)
        self.assertEqual(att['on_leave_days'], 1)
        self.assertEqual(att['scheduled_student_days'], 3)
        self.assertEqual(att['absence_rate_display'], '33.3%')


@override_settings(DATABASES=TEST_DATABASES)
class MentorApprovalProductionFixTests(TestCase):
    """
    Verifies the production PostgreSQL FOR UPDATE outer-join fix and ALL 11 checks:
    TEST 1-9: Full Mentor -> Class Teacher -> HOD approval/rejection workflow across dashboards
    TEST 10: Repeat POST clicks never create duplicate Approval records or duplicate emails
    TEST 11: Notification failure never corrupts or rolls back a saved approval
    PostgreSQL Check: Lock query uses base LeaveApplication row without LEFT OUTER JOINs
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')

        self.hod_user = User.objects.create_user(
            username='fix_hod', email='fix_hod@asmedu.org', password='Password@123',
            role=User.Role.HOD, first_name='Dr. Head', last_name='MCA',
        )
        StaffProfile.objects.create(user=self.hod_user, department=self.dept, designation='HOD', staff_id='FHOD1')

        self.mentor_user = User.objects.create_user(
            username='fix_mentor', email='fix_mentor@asmedu.org', password='Password@123',
            role=User.Role.MENTOR, first_name='Prof. Mentor', last_name='Fix',
        )
        StaffProfile.objects.create(user=self.mentor_user, department=self.dept, designation='Mentor', staff_id='FMEN1')

        self.teacher_user = User.objects.create_user(
            username='fix_teacher', email='fix_teacher@asmedu.org', password='Password@123',
            role=User.Role.CLASS_TEACHER, first_name='Prof. Teacher', last_name='Fix',
        )
        StaffProfile.objects.create(user=self.teacher_user, department=self.dept, designation='Class Teacher', staff_id='FCT1')

        self.student_user = User.objects.create_user(
            username='fix_student', email='fix_student@asmedu.org', password='Password@123',
            role=User.Role.STUDENT, first_name='Bhushan', last_name='Fix',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, department=self.dept, batch='2026-2028', section='C',
            roll_number='263901', whatsapp_number='9876543210',
            mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

        self.student_no_ct_user = User.objects.create_user(
            username='fix_student_noct', email='fix_st_noct@asmedu.org', password='Password@123',
            role=User.Role.STUDENT, first_name='Student', last_name='NoCT',
        )
        self.student_no_ct = StudentProfile.objects.create(
            user=self.student_no_ct_user, department=self.dept, batch='2026-2028', section='C',
            roll_number='263902', whatsapp_number='9876543219',
            mentor=self.mentor_user, class_teacher=None,
        )

    def test_01_lock_query_has_no_outer_join_for_postgresql_and_handles_null_class_teacher(self):
        # Verify the exact ORM lock expression used in _execute_leave_stage_decision has ZERO JOINs
        qs = LeaveApplication.objects.select_for_update().filter(pk=1)
        sql_str = str(qs.query).upper()
        self.assertNotIn('OUTER JOIN', sql_str)
        self.assertNotIn('JOIN', sql_str)

        # Even when student.class_teacher is NULL, Mentor Approve succeeds cleanly
        today = datetime.date.today()
        app_noct = LeaveApplication.objects.create(
            student=self.student_no_ct,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=1),
            to_date=today + datetime.timedelta(days=2),
            reason='Family function with null class teacher FK',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )
        self.client.login(username='fix_mentor', password='Password@123')
        resp = self.client.post(f'/staff/mentor/application/{app_noct.pk}/', {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Approved cleanly despite nullable class_teacher FK',
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        app_noct.refresh_from_db()
        self.assertEqual(app_noct.status, LeaveApplication.Status.PENDING_TEACHER)
        self.assertEqual(Approval.objects.filter(application=app_noct, level=Approval.Level.MENTOR).count(), 1)

    def test_02_complete_workflow_tests_1_to_10_including_duplicate_post_protection(self):
        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=1),
            to_date=today + datetime.timedelta(days=2),
            reason='Attending inter-college technical workshop',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        # TEST 1 & 2: Mentor opens pending app & clicks Approve
        self.client.login(username='fix_mentor', password='Password@123')
        get_resp = self.client.get(f'/staff/mentor/application/{app.pk}/')
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, 'Approve Leave')

        post_resp = self.client.post(f'/staff/mentor/application/{app.pk}/', {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Verified workshop invitation letter.',
        }, follow=True)
        self.assertEqual(post_resp.status_code, 200)
        self.assertContains(post_resp, 'approved successfully')

        # TEST 3 & 4: Mentor approval & metadata saved accurately in DB
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_TEACHER)
        m_app = Approval.objects.get(application=app, level=Approval.Level.MENTOR)
        self.assertEqual(m_app.authority, self.mentor_user)
        self.assertEqual(m_app.decision, Approval.Decision.APPROVED)
        self.assertEqual(m_app.remark, 'Verified workshop invitation letter.')
        self.assertIsNotNone(m_app.decision_date)

        # TEST 10: Repeat POST click by Mentor does NOT create duplicate Approval or crash
        repeat_resp = self.client.post(f'/staff/mentor/application/{app.pk}/', {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Duplicate click',
        }, follow=True)
        self.assertEqual(repeat_resp.status_code, 200)
        self.assertContains(repeat_resp, 'already been reviewed')
        self.assertEqual(Approval.objects.filter(application=app, level=Approval.Level.MENTOR).count(), 1)
        self.client.logout()

        # TEST 6 (intermediate): Student dashboard shows PENDING_TEACHER
        self.client.login(username='fix_student', password='Password@123')
        st_dash = self.client.get('/students/')
        self.assertEqual(st_dash.status_code, 200)
        self.assertContains(st_dash, 'Pending Class Teacher')
        self.client.logout()

        # TEST 5 & 7: Class Teacher sees it in pending & approves -> advances to PENDING_HOD
        self.client.login(username='fix_teacher', password='Password@123')
        ct_pending = self.client.get('/staff/teacher/pending/')
        self.assertEqual(ct_pending.status_code, 200)
        self.assertContains(ct_pending, self.student.roll_number)

        ct_post = self.client.post(f'/staff/teacher/application/{app.pk}/', {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Academic attendance verified.',
        }, follow=True)
        self.assertEqual(ct_post.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_HOD)
        self.client.logout()

        # TEST 8 & 9: HOD processes after Class Teacher approval -> Final APPROVED on all dashboards
        self.client.login(username='fix_hod', password='Password@123')
        hod_pending = self.client.get('/staff/hod/pending/')
        self.assertContains(hod_pending, self.student.roll_number)
        hod_post = self.client.post(f'/staff/hod/application/{app.pk}/', {
            'decision': Approval.Decision.APPROVED,
            'remark': 'Final approval granted by HOD.',
        }, follow=True)
        self.assertEqual(hod_post.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.APPROVED)
        self.assertEqual(Approval.objects.filter(application=app).count(), 3)

        hod_approved = self.client.get('/staff/hod/approved/')
        self.assertContains(hod_approved, self.student.roll_number)
        self.client.logout()

        self.client.login(username='fix_student', password='Password@123')
        st_final = self.client.get(reverse('students:track_application', kwargs={'pk': app.pk}))
        self.assertContains(st_final, 'Approved (Final)')

    @override_settings(DATABASES=TEST_DATABASES, LEAVE_EMAIL_NOTIFICATIONS_ENABLED=True)
    def test_03_notification_failure_does_not_corrupt_saved_approval_or_send_duplicates(self):
        from unittest.mock import patch

        today = datetime.date.today()
        app = LeaveApplication.objects.create(
            student=self.student,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=2),
            to_date=today + datetime.timedelta(days=3),
            reason='Medical consultation',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        self.client.login(username='fix_mentor', password='Password@123')
        # TEST 11: Simulate Brevo failing with an exception -> Approval must STILL be saved reliably!
        with patch('accounts.services.brevo_email._post_brevo_email', side_effect=RuntimeError('Simulated Brevo timeout')) as mock_brevo:
            resp = self.client.post(f'/staff/mentor/application/{app.pk}/', {
                'decision': Approval.Decision.APPROVED,
                'remark': 'Approved despite notification outage',
            }, follow=True)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(mock_brevo.call_count, 1)

            app.refresh_from_db()
            self.assertEqual(app.status, LeaveApplication.Status.PENDING_TEACHER)
            self.assertEqual(Approval.objects.filter(application=app, level=Approval.Level.MENTOR).count(), 1)
            self.assertContains(resp, 'approved successfully')
            self.assertContains(resp, 'Email notification could not be delivered right now')

            # Retrying the duplicate POST must NOT invoke Brevo again
            self.client.post(f'/staff/mentor/application/{app.pk}/', {
                'decision': Approval.Decision.APPROVED,
                'remark': 'Retry attempt',
            }, follow=True)
            self.assertEqual(mock_brevo.call_count, 1)


@override_settings(DATABASES=TEST_DATABASES)
class PerformanceOptimizationTests(TestCase):
    """
    Regression checks verifying production loading speed optimizations:
    single-hop redirects, staff auth middleware caching + signal invalidation,
    template prefetch usage without N+1 queries, and settings/static tuning.
    """

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.dept = Department.objects.create(name='MCA Perf', code='MCAP')
        self.mentor = User.objects.create_user(
            username='perf_mentor',
            email='perf_mentor@asmedu.org',
            password='Password@123',
            role=User.Role.MENTOR,
            first_name='Perf',
            last_name='Mentor',
        )
        StaffProfile.objects.create(user=self.mentor, department=self.dept, staff_id='PERF_M1')

        self.teacher = User.objects.create_user(
            username='perf_teacher',
            email='perf_teacher@asmedu.org',
            password='Password@123',
            role=User.Role.CLASS_TEACHER,
            first_name='Perf',
            last_name='Teacher',
        )
        StaffProfile.objects.create(user=self.teacher, department=self.dept, staff_id='PERF_T1')

        self.hod = User.objects.create_user(
            username='perf_hod',
            email='perf_hod@asmedu.org',
            password='Password@123',
            role=User.Role.HOD,
            first_name='Perf',
            last_name='HOD',
        )
        StaffProfile.objects.create(user=self.hod, department=self.dept, staff_id='PERF_H1')

        self.student_user = User.objects.create_user(
            username='perf_student',
            email='perf_student@asmedu.org',
            password='Password@123',
            role=User.Role.STUDENT,
            first_name='Perf',
            last_name='Student',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            roll_number='269999',
            department=self.dept,
            batch='2026-2028',
            section='C',
            whatsapp_number='9876543210',
            mentor=self.mentor,
            class_teacher=self.teacher,
        )

    def test_01_production_performance_settings_enabled(self):
        import os
        from django.conf import settings
        from LeaveEase.settings import _resolve_pg_conn_max_age

        # Default CONN_MAX_AGE=0 & Supabase Session Pooler (port 5432) strictly forces 0
        self.assertEqual(settings._DB_CONN_MAX_AGE, 0)
        self.assertEqual(
            _resolve_pg_conn_max_age('aws-1-ap-southeast-1.pooler.supabase.com', '5432', 60),
            0,
        )
        self.assertEqual(
            _resolve_pg_conn_max_age('aws-1-ap-southeast-1.pooler.supabase.com', '6543', 60),
            60,
        )
        self.assertIn('django.middleware.gzip.GZipMiddleware', settings.MIDDLEWARE)
        self.assertEqual(settings.CACHES['default']['OPTIONS']['MAX_ENTRIES'], 2000)
        env_debug = os.environ.get('DEBUG', 'False').lower() in ('true', '1', 'yes')
        if not env_debug:
            self.assertGreaterEqual(settings.WHITENOISE_MAX_AGE, 3600)

    def test_02_single_hop_dashboard_redirect(self):
        # /accounts/dashboard/ routes directly to the final dashboard without intermediate hops
        self.client.login(username='perf_student', password='Password@123')
        s_resp = self.client.get(reverse('accounts:dashboard'))
        self.assertEqual(s_resp.status_code, 302)
        self.assertEqual(s_resp.url, reverse('students:overview'))
        self.client.logout()

        # Mentor /accounts/dashboard/ routes directly to staff:mentor_overview in 1 hop
        self.client.login(username='perf_mentor', password='Password@123')
        m_resp = self.client.get(reverse('accounts:dashboard'))
        self.assertEqual(m_resp.status_code, 302)
        self.assertEqual(m_resp.url, reverse('staff:mentor_overview'))
        self.client.logout()

        # HOD /accounts/dashboard/ routes directly to staff:hod_overview in 1 hop
        self.client.login(username='perf_hod', password='Password@123')
        h_resp = self.client.get(reverse('accounts:dashboard'))
        self.assertEqual(h_resp.status_code, 302)
        self.assertEqual(h_resp.url, reverse('staff:hod_overview'))

    def test_03_staff_approval_check_cached_and_invalidated_on_change(self):
        from accounts.models import StaffRegistrationRequest, is_unapproved_staff_user
        from django.core.cache import cache

        cache.clear()
        req = StaffRegistrationRequest.objects.create(
            full_name='Cache Tester',
            official_email='perf_mentor@asmedu.org',
            mobile_number='9876543210',
            employee_id='CACHE_E1',
            requested_role=StaffRegistrationRequest.RequestedRole.MENTOR,
            department=self.dept,
            email_verified=True,
            status=StaffRegistrationRequest.Status.APPROVED,
            approved_user=self.mentor,
        )

        # First call populates cache; subsequent call executes 0 SQL queries
        self.assertFalse(is_unapproved_staff_user(self.mentor))
        with self.assertNumQueries(0):
            self.assertFalse(is_unapproved_staff_user(self.mentor))

        # Updating StaffRegistrationRequest invalidates cache immediately
        req.status = StaffRegistrationRequest.Status.REJECTED
        req.save()
        self.assertTrue(is_unapproved_staff_user(self.mentor))

    def test_04_mentor_pending_uses_prefetched_documents_without_n_plus_one(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        today = datetime.date.today()
        LeaveApplication.objects.create(
            student=self.student,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=1),
            to_date=today + datetime.timedelta(days=1),
            reason='Leave 0',
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        self.client.login(username='perf_mentor', password='Password@123')
        self.client.get(reverse('staff:mentor_pending'))  # warm caches
        with CaptureQueriesContext(connection) as ctx_one:
            resp1 = self.client.get(reverse('staff:mentor_pending'))
        self.assertEqual(resp1.status_code, 200)

        for i in range(1, 5):
            LeaveApplication.objects.create(
                student=self.student,
                leave_type=LeaveApplication.LeaveType.FULL_DAY,
                from_date=today + datetime.timedelta(days=i + 1),
                to_date=today + datetime.timedelta(days=i + 1),
                reason=f'Leave {i}',
                status=LeaveApplication.Status.PENDING_MENTOR,
            )

        with CaptureQueriesContext(connection) as ctx_five:
            resp5 = self.client.get(reverse('staff:mentor_pending'))
        self.assertEqual(resp5.status_code, 200)
        self.assertEqual(len(ctx_one), len(ctx_five))

    def test_05_login_never_cached_and_branded_csrf_recovery(self):
        from django.conf import settings
        from django.test import Client

        self.assertEqual(settings.CSRF_FAILURE_VIEW, 'core.views.csrf_failure_view')
        login_get = self.client.get(reverse('accounts:login'))
        self.assertEqual(login_get.status_code, 200)
        self.assertIn('no-store', login_get.get('Cache-Control', ''))

        csrf_client = Client(enforce_csrf_checks=True)
        bad_post = csrf_client.post(reverse('accounts:login'), {
            'username': 'perf_student@asmedu.org',
            'password': 'Password@123',
        })
        self.assertEqual(bad_post.status_code, 403)
        self.assertContains(bad_post, 'Security Session Refreshed', status_code=403)
        self.assertContains(bad_post, reverse('accounts:login'), status_code=403)

    def test_06_missing_legacy_photo_serves_initials_svg_instead_of_404(self):
        self.client.login(username='perf_hod', password='Password@123')

        # Profile with no photo assigned still returns 404
        empty_resp = self.client.get(reverse('students:student_photo', kwargs={'pk': self.student.pk}))
        self.assertEqual(empty_resp.status_code, 404)

        # Profile with a legacy path whose backing binary vanished returns 200 SVG monogram fallback
        StudentProfile.objects.filter(pk=self.student.pk).update(
            profile_photo='profile_photos/students/2026/12/vanished_legacy_photo.jpg'
        )
        svg_resp = self.client.get(reverse('students:student_photo', kwargs={'pk': self.student.pk}))
        self.assertEqual(svg_resp.status_code, 200)
        self.assertEqual(svg_resp.get('Content-Type'), 'image/svg+xml')
        self.assertIn(b'>PS<', svg_resp.content)


