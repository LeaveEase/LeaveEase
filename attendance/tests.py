import datetime
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from accounts.models import Department, User
from students.models import StudentProfile
from attendance.models import AttendanceRecord, DailyAttendance, TeachingDay


TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


@override_settings(DATABASES=TEST_DATABASES)
class AttendanceRecordModelTest(TestCase):
    """
    Unit tests for AttendanceRecord calculations and constraints:
    Formula: Attendance Percentage = (Present Days / Teaching Days) * 100
    Identifies low attendance (< 75%) and Red List eligibility.
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Computer Science and Engineering', code='CSE')
        self.student_user = User.objects.create_user(
            username='student1',
            email='student1@college.edu',
            password='password123',
            role=User.Role.STUDENT,
            first_name='Bob',
            last_name='Jones'
        )
        self.profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263101',
            whatsapp_number='+919876543210',
        )

    def test_attendance_percentage_and_low_warning(self):
        """Attendance percentage correctly computed via (Present Days / Teaching Days) * 100."""
        record = AttendanceRecord.objects.create(
            student=self.profile,
            teaching_days=100,
            present_days=80,
        )
        self.assertEqual(record.percentage, 80.0)
        self.assertFalse(record.is_low_attendance)
        self.assertFalse(record.is_red_list)
        self.assertEqual(record.deficit_days, 0)

        # Drop to 70% -> triggers low attendance (< 75%)
        record.present_days = 70
        record.save()
        self.assertEqual(record.percentage, 70.0)
        self.assertTrue(record.is_low_attendance)
        self.assertTrue(record.is_red_list)
        # Needs 75 days to reach 75%, so deficit is 75 - 70 = 5 days
        self.assertEqual(record.deficit_days, 5)

    def test_legacy_aliases_compatibility(self):
        """total_classes and attended_classes synchronize automatically with teaching_days and present_days."""
        record = AttendanceRecord.objects.create(
            student=self.profile,
            total_classes=100,
            attended_classes=80,
        )
        self.assertEqual(record.teaching_days, 100)
        self.assertEqual(record.present_days, 80)
        self.assertEqual(record.percentage, 80.0)

        record.attended_classes = 70
        record.save()
        self.assertEqual(record.present_days, 70)
        self.assertEqual(record.percentage, 70.0)
        self.assertTrue(record.is_low_attendance)

    def test_attended_cannot_exceed_total_classes(self):
        """Validation error when present days exceed teaching days."""
        record = AttendanceRecord(
            student=self.profile,
            teaching_days=50,
            present_days=60,
        )
        with self.assertRaises(ValidationError):
            record.full_clean()


@override_settings(DATABASES=TEST_DATABASES)
class TeachingDayAndDailyAttendanceTest(TestCase):
    """
    Tests for TeachingDay and DailyAttendance models:
    - HOD manages teaching days.
    - HOD records student attendance.
    - Prevents duplicate attendance entries for the same student and date.
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.hod_user = User.objects.create_user(
            username='hod_user',
            password='Password@123',
            role=User.Role.HOD,
            first_name='Dr. Head',
            last_name='Department',
            is_staff=True,
        )
        self.student_user = User.objects.create_user(
            username='student1',
            password='Password@123',
            role=User.Role.STUDENT,
            first_name='Alice',
            last_name='Student',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263101',
            whatsapp_number='9876543210',
        )

    def test_hod_manages_teaching_days(self):
        """HOD can declare and manage official teaching days."""
        today = datetime.date.today()
        day = TeachingDay.objects.create(
            date=today,
            department=self.dept,
            batch='2026-2028',
            section='A',
            description='Advanced Algorithms Lecture',
            declared_by=self.hod_user,
        )
        self.assertIn('Teaching Day', str(day))
        self.assertEqual(day.declared_by, self.hod_user)

    def test_prevent_duplicate_daily_attendance_entries(self):
        """Prevent duplicate attendance entries for the same student and date at database level."""
        today = datetime.date.today()

        # 1st entry
        DailyAttendance.objects.create(
            student=self.student,
            date=today,
            status=DailyAttendance.Status.PRESENT,
            recorded_by=self.hod_user,
        )

        # 2nd entry on same student and date must raise IntegrityError
        with self.assertRaises(IntegrityError):
            DailyAttendance.objects.create(
                student=self.student,
                date=today,
                status=DailyAttendance.Status.ABSENT,
                recorded_by=self.hod_user,
            )


@override_settings(DATABASES=TEST_DATABASES)
class AttendanceRetirementVerificationTest(TestCase):
    """
    Verifies that the active Attendance UI and routes have been safely retired
    from Student, Mentor, Class Teacher, and HOD dashboards while preserving
    historical attendance models and database records.
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.hod_user = User.objects.create_user(
            username='hod_retired_check',
            password='Password@123',
            role=User.Role.HOD,
            first_name='Dr. Head',
            last_name='Department',
            is_staff=True,
        )
        self.mentor_user = User.objects.create_user(
            username='mentor_retired_check',
            password='Password@123',
            role=User.Role.MENTOR,
            first_name='Prof. Faculty',
            last_name='Mentor',
        )
        self.teacher_user = User.objects.create_user(
            username='teacher_retired_check',
            password='Password@123',
            role=User.Role.CLASS_TEACHER,
            first_name='Prof. Class',
            last_name='Teacher',
        )
        self.st1_user = User.objects.create_user(
            username='st_retired_check',
            password='Password@123',
            role=User.Role.STUDENT,
            first_name='Good',
            last_name='Student',
        )
        self.st1 = StudentProfile.objects.create(
            user=self.st1_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263101',
            whatsapp_number='9876543210',
            mentor=self.mentor_user,
            class_teacher=self.teacher_user,
        )
        AttendanceRecord.objects.create(student=self.st1, teaching_days=100, present_days=85)

    def test_retired_attendance_urls_return_404(self):
        self.client.login(username='hod_retired_check', password='Password@123')
        for url in [
            '/attendance/',
            '/attendance/import/',
            '/attendance/record/',
            '/attendance/red-list/',
            '/attendance/reports/',
            '/staff/hod/attendance/',
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_dashboards_do_not_render_attendance_navigation_or_cards(self):
        role_urls = [
            ('st_retired_check', '/students/', ['Academic Attendance Status']),
            ('mentor_retired_check', '/staff/mentor/', ['Attendance Records', 'Red List']),
            ('teacher_retired_check', '/staff/teacher/', ['Daily Attendance Operations', 'Record Daily Attendance', 'Import Attendance', 'Red List']),
            ('hod_retired_check', '/staff/hod/', ['Attendance Management', 'Manage Teaching Days', 'Low Attendance', 'Periodic Attendance Reports']),
        ]
        for username, url, forbidden_strings in role_urls:
            self.client.login(username=username, password='Password@123')
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            for snippet in forbidden_strings:
                self.assertNotContains(resp, snippet)
            self.client.logout()

    def test_historical_attendance_model_records_preserved(self):
        self.assertEqual(AttendanceRecord.objects.filter(student=self.st1).count(), 1)

