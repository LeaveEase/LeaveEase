import datetime
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from accounts.models import Department, User
from attendance.models import AttendanceRecord
from leave_management.forms import LeaveApplicationForm
from leave_management.models import LeaveApplication, LeaveDocument, Approval
from students.models import StudentProfile


TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


@override_settings(DATABASES=TEST_DATABASES)
class StudentProfileModelTest(TestCase):
    def setUp(self):
        self.dept = Department.objects.create(name='Computer Science and Engineering', code='CSE')
        self.mentor_user = User.objects.create_user(
            username='mentor1',
            email='mentor1@college.edu',
            password='password123',
            role=User.Role.MENTOR,
            first_name='Mentor',
            last_name='One'
        )
        self.teacher_user = User.objects.create_user(
            username='teacher1',
            email='teacher1@college.edu',
            password='password123',
            role=User.Role.CLASS_TEACHER,
            first_name='Teacher',
            last_name='One'
        )
        self.student_user = User.objects.create_user(
            username='student1',
            email='student1@college.edu',
            password='password123',
            role=User.Role.STUDENT,
            first_name='Alice',
            last_name='Smith'
        )

    def test_create_student_profile(self):
        profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2023-2027',
            section='A',
            roll_number='23CS001',
            whatsapp_number='+919876543210',
            mentor=self.mentor_user,
            class_teacher=self.teacher_user,
        )
        self.assertEqual(str(profile), '23CS001 - Alice Smith')
        self.assertEqual(profile.mentor, self.mentor_user)
        self.assertEqual(profile.class_teacher, self.teacher_user)

    def test_student_profile_mentor_role_validation(self):
        invalid_mentor = User.objects.create_user(
            username='notmentor',
            email='notmentor@college.edu',
            password='password123',
            role=User.Role.STUDENT,
        )
        profile = StudentProfile(
            user=self.student_user,
            department=self.dept,
            batch='2023-2027',
            section='A',
            roll_number='23CS002',
            whatsapp_number='+919876543210',
            mentor=invalid_mentor,
        )
        with self.assertRaises(ValidationError):
            profile.full_clean()


@override_settings(DATABASES=TEST_DATABASES)
class StudentDashboardAndLeaveApplicationTests(TestCase):
    """
    Exhaustive tests for the LeaveEase Student Dashboard:
    1. Overview, Applications list, Apply, Track, and Profile sections.
    2. Leave application submission & validation.
    3. Multi-file proof document uploads (up to 5 files, size & signature checks).
    4. Object-level access prevention (student A cannot view student B's leaves).
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.mentor = User.objects.create_user(
            username='mentor_test',
            password='Password@123',
            role=User.Role.MENTOR,
            first_name='Prof. Mentor',
            last_name='User',
        )
        self.teacher = User.objects.create_user(
            username='teacher_test',
            password='Password@123',
            role=User.Role.CLASS_TEACHER,
            first_name='Prof. Teacher',
            last_name='User',
        )
        self.student_user = User.objects.create_user(
            username='student_alice',
            password='Password@123',
            role=User.Role.STUDENT,
            first_name='Alice',
            last_name='Student',
        )
        self.profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263101',
            whatsapp_number='+919876543210',
            mentor=self.mentor,
            class_teacher=self.teacher,
        )
        self.attendance = AttendanceRecord.objects.create(
            student=self.profile,
            total_classes=100,
            attended_classes=88,
        )

        # Other student for security isolation tests
        self.other_user = User.objects.create_user(
            username='student_bob',
            password='Password@123',
            role=User.Role.STUDENT,
            first_name='Bob',
            last_name='Other',
        )
        self.other_profile = StudentProfile.objects.create(
            user=self.other_user,
            department=self.dept,
            batch='2026-2028',
            section='B',
            roll_number='263201',
            whatsapp_number='+919876543211',
            mentor=self.mentor,
            class_teacher=self.teacher,
        )

    # --- Dashboard Sections Rendering ---

    def test_overview_section_renders(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'students/dashboard_overview.html')
        self.assertContains(response, '263101')
        self.assertContains(response, 'Assigned Leave Authorities')
        self.assertNotContains(response, 'Academic Attendance Status')

    def test_apply_leave_page_renders_with_academic_info(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/apply/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'students/apply_leave.html')
        self.assertContains(response, '263101')
        self.assertContains(response, '2026-2028')
        self.assertContains(response, 'Prof. Mentor User')

    def test_my_applications_section_renders(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/applications/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'students/applications_list.html')

    def test_pending_applications_section_renders(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/applications/pending/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pending Applications')

    def test_approved_applications_section_renders(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/applications/approved/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Approved Applications')

    def test_rejected_applications_section_renders(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/applications/rejected/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rejected Applications')

    def test_profile_section_renders_and_updates(self):
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get('/students/profile/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '263101')

        # Update WhatsApp number
        update_response = self.client.post('/students/profile/', {
            'whatsapp_number': '+919123456789',
        }, follow=True)
        self.assertEqual(update_response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.whatsapp_number, '+919123456789')

    # --- Leave Submission Functional Tests ---

    def test_successful_leave_submission_without_proof(self):
        """Student submits a full-day leave application without proof documents."""
        self.client.login(username='student_alice', password='Password@123')
        today = datetime.date.today()
        from_date = today + datetime.timedelta(days=2)
        to_date = today + datetime.timedelta(days=4)

        post_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': from_date.strftime('%Y-%m-%d'),
            'to_date': to_date.strftime('%Y-%m-%d'),
            'reason': 'Attending sibling wedding ceremony in hometown.',
        }
        response = self.client.post('/students/apply/', post_data, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'students/track_application.html')

        leave = LeaveApplication.objects.get(student=self.profile)
        self.assertEqual(leave.status, LeaveApplication.Status.PENDING_MENTOR)
        self.assertEqual(leave.total_days, 3)
        self.assertEqual(leave.documents.count(), 0)

    def test_successful_leave_submission_with_proof_documents(self):
        """Student submits leave with multiple valid proof attachments."""
        self.client.login(username='student_alice', password='Password@123')
        from_date = datetime.date.today() + datetime.timedelta(days=1)

        pdf_content = b"%PDF-1.4 sample pdf content for medical certificate"
        pdf_file = SimpleUploadedFile("medical_cert.pdf", pdf_content, content_type="application/pdf")

        jpeg_content = b"\xff\xd8\xff\xe0" + b"sample jpeg image bytes"
        jpg_file = SimpleUploadedFile("hospital_slip.jpg", jpeg_content, content_type="image/jpeg")

        post_data = {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': from_date.strftime('%Y-%m-%d'),
            'to_date': from_date.strftime('%Y-%m-%d'),
            'reason': 'Fever and medical consultation.',
            'proof_documents': [pdf_file, jpg_file],
        }
        response = self.client.post('/students/apply/', post_data, follow=True)
        self.assertEqual(response.status_code, 200)

        leave = LeaveApplication.objects.filter(student=self.profile).first()
        self.assertIsNotNone(leave)
        self.assertEqual(leave.documents.count(), 2)

    def test_date_validation_to_date_before_from_date(self):
        """Form rejects To Date earlier than From Date."""
        today = datetime.date.today()
        form = LeaveApplicationForm(data={
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': (today + datetime.timedelta(days=5)).isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Invalid dates test',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('to_date', form.errors)

    def test_half_day_validation_rules(self):
        """Half-day leave must be on a single date and require Forenoon/Afternoon."""
        today = datetime.date.today()
        # 1. Multi-day half-day rejected
        form1 = LeaveApplicationForm(data={
            'leave_type': LeaveApplication.LeaveType.HALF_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.FORENOON,
            'from_date': (today + datetime.timedelta(days=1)).isoformat(),
            'to_date': (today + datetime.timedelta(days=2)).isoformat(),
            'reason': 'Half day multi days',
        })
        self.assertFalse(form1.is_valid())
        self.assertIn('to_date', form1.errors)

        # 2. Session NOT_APPLICABLE rejected
        form2 = LeaveApplicationForm(data={
            'leave_type': LeaveApplication.LeaveType.HALF_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': (today + datetime.timedelta(days=1)).isoformat(),
            'to_date': (today + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Half day missing session',
        })
        self.assertFalse(form2.is_valid())
        self.assertIn('half_day_session', form2.errors)

    def test_proof_documents_max_limit_enforced(self):
        """Uploading more than 5 proof documents is rejected."""
        today = datetime.date.today()
        files = [
            SimpleUploadedFile(f"doc_{i}.pdf", b"%PDF-1.4 file content", content_type="application/pdf")
            for i in range(6)
        ]
        form = LeaveApplicationForm(
            data={
                'leave_type': LeaveApplication.LeaveType.FULL_DAY,
                'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
                'from_date': today.isoformat(),
                'to_date': today.isoformat(),
                'reason': 'Testing file limit',
            },
            files={'proof_documents': files}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('You can upload a maximum of 5', str(form.errors))

    def test_proof_document_invalid_type_rejected(self):
        """Uploading an executable or unsupported file extension is rejected."""
        today = datetime.date.today()
        exe_file = SimpleUploadedFile("malicious.exe", b"MZ fake executable content", content_type="application/x-msdownload")
        form = LeaveApplicationForm(
            data={
                'leave_type': LeaveApplication.LeaveType.FULL_DAY,
                'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
                'from_date': today.isoformat(),
                'to_date': today.isoformat(),
                'reason': 'Testing file types',
            },
            files={'proof_documents': [exe_file]}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('Unsupported file format', str(form.errors))

    # --- Object-Level Security & Authorization ---

    def test_student_cannot_view_another_students_application(self):
        """Student A cannot access or track Student B's leave application."""
        # Create application for student B (Bob)
        bobs_leave = LeaveApplication.objects.create(
            student=self.other_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=datetime.date.today(),
            to_date=datetime.date.today(),
            reason="Bob's private leave request.",
            status=LeaveApplication.Status.PENDING_MENTOR,
        )

        # Alice attempts to access Bob's application
        self.client.login(username='student_alice', password='Password@123')
        response = self.client.get(f'/students/track/{bobs_leave.pk}/')
        self.assertEqual(response.status_code, 403)

    # --- Module 2 & 3: Dynamic Allowed Date Bounds, Backend Tamper Protection & Calendar Integration ---

    def test_leave_form_date_bounds_rules_and_cross_year_window(self):
        """
        Verifies exact Module 2 rules:
        - Start date >= today
        - End date <= last day of next calendar month
        - Rejects previous month, past dates in current month, > next-month-end, and to < from
        """
        ref_today = datetime.date(2026, 12, 7)

        # Valid: today, future in current month, cross-month Dec->Jan, and next month Jan 31
        for f_str, t_str in [
            ('2026-12-07', '2026-12-07'),
            ('2026-12-10', '2026-12-12'),
            ('2026-12-28', '2027-01-05'),
            ('2027-01-15', '2027-01-31'),
        ]:
            form = LeaveApplicationForm(
                data={
                    'leave_type': LeaveApplication.LeaveType.FULL_DAY,
                    'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
                    'from_date': f_str,
                    'to_date': t_str,
                    'reason': 'Valid window test',
                },
                today=ref_today,
            )
            self.assertTrue(form.is_valid(), f"Expected valid for {f_str}..{t_str}, got {form.errors}")

        # Invalid: previous month, past day in current month, end < start, > Jan 31
        for f_str, t_str in [
            ('2026-11-30', '2026-12-02'),
            ('2026-12-05', '2026-12-10'),
            ('2027-01-10', '2027-01-05'),
            ('2027-02-01', '2027-02-05'),
        ]:
            form = LeaveApplicationForm(
                data={
                    'leave_type': LeaveApplication.LeaveType.FULL_DAY,
                    'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
                    'from_date': f_str,
                    'to_date': t_str,
                    'reason': 'Invalid window test',
                },
                today=ref_today,
            )
            self.assertFalse(form.is_valid(), f"Expected invalid for {f_str}..{t_str}")

    def test_tampered_http_post_invalid_dates_rejected_cleanly(self):
        """Direct HTTP POST with backdated, out-of-range, or malformed dates is rejected cleanly (never 500)."""
        from calendar_management.services import get_allowed_leave_date_bounds
        self.client.login(username='student_alice', password='Password@123')
        min_d, max_d = get_allowed_leave_date_bounds()

        # Verify min/max attributes and helper notice on GET /students/apply/
        get_resp = self.client.get('/students/apply/')
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, f'min="{min_d.isoformat()}"')
        self.assertContains(get_resp, f'max="{max_d.isoformat()}"')
        self.assertContains(get_resp, 'DD-MM-YYYY')

        bad_payloads = [
            ((min_d - datetime.timedelta(days=1)).isoformat(), min_d.isoformat(), 'Past date'),
            ((min_d - datetime.timedelta(days=32)).isoformat(), (min_d - datetime.timedelta(days=31)).isoformat(), 'Previous month'),
            (min_d.isoformat(), (max_d + datetime.timedelta(days=1)).isoformat(), 'Beyond next month'),
            ((min_d + datetime.timedelta(days=3)).isoformat(), (min_d + datetime.timedelta(days=1)).isoformat(), 'End before start'),
            ('2026-99-99', '2026-99-99', 'Malformed date string'),
        ]
        for f_val, t_val, label in bad_payloads:
            resp = self.client.post('/students/apply/', {
                'leave_type': LeaveApplication.LeaveType.FULL_DAY,
                'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
                'from_date': f_val,
                'to_date': t_val,
                'reason': f'Tampered POST test: {label}',
            })
            self.assertEqual(resp.status_code, 200, f"Should render friendly error on {label}")
            self.assertFalse(LeaveApplication.objects.filter(reason=f'Tampered POST test: {label}').exists())

    def test_holiday_notice_on_leave_application_without_blocking_workflow(self):
        """Applying on an HOD-declared holiday warns clearly and continues through Mentor -> CT -> HOD workflow."""
        from calendar_management.models import AcademicCalendar
        hod_user = User.objects.create_user(
            username='wf_hod', password='Password@123', role=User.Role.HOD, first_name='HOD', last_name='MCA', is_staff=True
        )
        today = timezone.localdate()
        holiday_d = today + datetime.timedelta(days=2)
        # Ensure holiday_d and holiday_d + 1 are both non-Sunday weekdays so one is always a Teaching Day
        while holiday_d.weekday() >= 5 or (holiday_d + datetime.timedelta(days=1)).weekday() == 6:
            holiday_d += datetime.timedelta(days=1)
        AcademicCalendar.objects.create(
            calendar_date=holiday_d,
            day_type=AcademicCalendar.DayType.HOLIDAY,
            holiday_info='Institutional Convocation Holiday',
            maintained_by=hod_user,
            department=None,
        )

        self.client.login(username='student_alice', password='Password@123')
        resp = self.client.post('/students/apply/', {
            'leave_type': LeaveApplication.LeaveType.FULL_DAY,
            'half_day_session': LeaveApplication.HalfDaySession.NOT_APPLICABLE,
            'from_date': holiday_d.isoformat(),
            'to_date': (holiday_d + datetime.timedelta(days=1)).isoformat(),
            'reason': 'Travel around convocation',
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Institutional Convocation Holiday')
        self.assertContains(resp, 'HOLIDAY')
        self.assertContains(resp, 'TEACHING DAY')

        app = LeaveApplication.objects.get(student=self.profile, reason='Travel around convocation')
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_MENTOR)
        self.client.logout()

        # Verify Mentor -> Class Teacher -> HOD sequential approval workflow stays intact
        self.client.login(username='mentor_test', password='Password@123')
        self.client.post(f'/staff/mentor/application/{app.pk}/', {'decision': 'APPROVED', 'remark': 'Mentor OK'})
        self.client.logout()

        self.client.login(username='teacher_test', password='Password@123')
        self.client.post(f'/staff/teacher/application/{app.pk}/', {'decision': 'APPROVED', 'remark': 'CT OK'})
        self.client.logout()

        self.client.login(username='wf_hod', password='Password@123')
        self.client.post(f'/staff/hod/application/{app.pk}/', {'decision': 'APPROVED', 'remark': 'HOD Final OK'})
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.APPROVED)

