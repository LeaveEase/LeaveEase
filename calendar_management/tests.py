import datetime
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from accounts.models import Department, User
from calendar_management.models import AcademicCalendar


TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


@override_settings(DATABASES=TEST_DATABASES)
class AcademicCalendarModelTest(TestCase):
    def setUp(self):
        self.dept = Department.objects.create(name='Computer Science and Engineering', code='CSE')
        self.hod_user = User.objects.create_user(
            username='hod_user',
            email='hod@college.edu',
            password='password123',
            role=User.Role.HOD,
            first_name='Head',
            last_name='Department'
        )

    def test_create_academic_calendar_entry(self):
        start = datetime.date(2026, 8, 1)
        end = datetime.date(2026, 8, 5)
        event = AcademicCalendar.objects.create(
            title='Mid-Semester Exam',
            event_type=AcademicCalendar.EventType.EXAM,
            department=self.dept,
            start_date=start,
            end_date=end,
            maintained_by=self.hod_user,
        )
        self.assertIn('Mid-Semester Exam', str(event))
        self.assertIn('Examination', str(event))

    def test_end_date_before_start_date_invalid(self):
        event = AcademicCalendar(
            title='Invalid Schedule',
            event_type=AcademicCalendar.EventType.HOLIDAY,
            department=self.dept,
            start_date=datetime.date(2026, 8, 10),
            end_date=datetime.date(2026, 8, 5),
            maintained_by=self.hod_user,
        )
        with self.assertRaises(ValidationError):
            event.full_clean()

    def test_maintained_by_must_be_hod(self):
        student_user = User.objects.create_user(
            username='student1',
            email='student1@college.edu',
            password='password123',
            role=User.Role.STUDENT,
        )
        event = AcademicCalendar(
            title='Student Event',
            event_type=AcademicCalendar.EventType.COLLEGE_EVENT,
            department=self.dept,
            start_date=datetime.date(2026, 8, 1),
            end_date=datetime.date(2026, 8, 2),
            maintained_by=student_user,
        )
        with self.assertRaises(ValidationError):
            event.full_clean()

    def test_day_type_and_holiday_teaching_day_flags(self):
        """Calendar date, day type, holiday info, and teaching day info are tracked and configured."""
        cal_date = datetime.date(2026, 10, 2)
        holiday_entry = AcademicCalendar.objects.create(
            calendar_date=cal_date,
            day_type=AcademicCalendar.DayType.HOLIDAY,
            description='National Holiday celebration',
            holiday_info='Gandhi Jayanti',
            maintained_by=self.hod_user,
            department=self.dept,
        )
        self.assertTrue(holiday_entry.is_holiday)
        self.assertFalse(holiday_entry.is_teaching_day)
        self.assertEqual(holiday_entry.holiday_info, 'Gandhi Jayanti')
        self.assertEqual(holiday_entry.start_date, cal_date)

        # Teaching Day
        teach_date = datetime.date(2026, 10, 5)
        teach_entry = AcademicCalendar.objects.create(
            calendar_date=teach_date,
            day_type=AcademicCalendar.DayType.TEACHING_DAY,
            description='Instruction and lab practicals',
            teaching_day_info='Regular Instruction Schedule',
            maintained_by=self.hod_user,
            department=self.dept,
        )
        self.assertTrue(teach_entry.is_teaching_day)
        self.assertFalse(teach_entry.is_holiday)
        self.assertEqual(teach_entry.teaching_day_info, 'Regular Instruction Schedule')


@override_settings(DATABASES=TEST_DATABASES)
class AcademicCalendarViewsTest(TestCase):
    """
    Comprehensive tests for Module 1 (ASM Institution Academic Calendar):
    1. Normal dates automatically display as TEACHING DAY.
    2. HOD can publish College-Wide and Department-specific holidays (duplicates blocked).
    3. Published holiday appears inside the monthly grid with its name.
    4. Calendar is visible to Student, Mentor, Class Teacher, and HOD without HOD edit controls for non-HODs.
    5. Student, Mentor, and Class Teacher receive 403 on create/edit/delete holiday endpoints.
    6. HOD can edit and delete holidays; deleted holiday reverts date to TEACHING DAY.
    7. Cross-year month navigation and leave-date check API work accurately.
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.other_dept = Department.objects.create(name='Master of Business Administration', code='MBA')

        self.hod_user = User.objects.create_user(
            username='cal_hod', password='Password@123', role=User.Role.HOD, first_name='Dr. Head', last_name='Dept', is_staff=True
        )
        from staff.models import StaffProfile
        from students.models import StudentProfile
        StaffProfile.objects.create(user=self.hod_user, department=self.dept, designation='HOD', staff_id='HODCAL1')

        self.hod_other = User.objects.create_user(
            username='cal_hod_other', password='Password@123', role=User.Role.HOD, first_name='Other', last_name='HOD', is_staff=True
        )
        StaffProfile.objects.create(user=self.hod_other, department=self.other_dept, designation='HOD MBA', staff_id='HODCAL2')

        self.mentor_user = User.objects.create_user(
            username='cal_mentor', password='Password@123', role=User.Role.MENTOR, first_name='Mentor', last_name='User'
        )
        StaffProfile.objects.create(user=self.mentor_user, department=self.dept, designation='Mentor', staff_id='MENCAL1')

        self.teacher_user = User.objects.create_user(
            username='cal_teacher', password='Password@123', role=User.Role.CLASS_TEACHER, first_name='Teacher', last_name='User'
        )
        StaffProfile.objects.create(user=self.teacher_user, department=self.dept, designation='Class Teacher', staff_id='CTCAL1')

        self.student_user = User.objects.create_user(
            username='cal_student', password='Password@123', role=User.Role.STUDENT, first_name='Student', last_name='User'
        )
        StudentProfile.objects.create(
            user=self.student_user, department=self.dept, batch='2026-2028', section='A', roll_number='CAL001',
            whatsapp_number='9876543210', mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

        self.today = datetime.date.today()
        self.holiday_date = datetime.date(self.today.year, self.today.month, 15)
        self.holiday = AcademicCalendar.objects.create(
            calendar_date=self.holiday_date,
            day_type=AcademicCalendar.DayType.HOLIDAY,
            holiday_info='Founder Memorial Day',
            description='Official college-wide holiday',
            maintained_by=self.hod_user,
            department=None,
        )

    def test_normal_dates_automatically_display_as_teaching_days(self):
        self.client.login(username='cal_student', password='Password@123')
        resp = self.client.get(f'/calendar/?year={self.today.year}&month={self.today.month}')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'ASM Institution Academic Calendar')
        self.assertContains(resp, 'TEACHING DAY')
        self.assertContains(resp, 'HOLIDAY')
        self.assertContains(resp, 'Founder Memorial Day')
        # Student must NOT see HOD holiday management form controls
        self.assertNotContains(resp, 'Declare New Holiday')
        self.assertNotContains(resp, 'Save &amp; Publish Holiday')

    def test_calendar_visible_to_mentor_class_teacher_and_hod(self):
        for username, expect_manage in [
            ('cal_student', False),
            ('cal_mentor', False),
            ('cal_teacher', False),
            ('cal_hod', True),
        ]:
            self.client.login(username=username, password='Password@123')
            resp = self.client.get('/calendar/')
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'Founder Memorial Day')
            if expect_manage:
                self.assertContains(resp, 'Declare New Holiday')
            else:
                self.assertNotContains(resp, 'Declare New Holiday')
            self.client.logout()

    def test_non_hod_roles_blocked_from_creating_editing_deleting_holidays(self):
        new_date_str = datetime.date(self.today.year, self.today.month, 20).isoformat()
        for username in ['cal_student', 'cal_mentor', 'cal_teacher']:
            self.client.login(username=username, password='Password@123')
            self.assertEqual(self.client.post('/calendar/', {
                'holiday_date': new_date_str,
                'holiday_name': 'Unauthorized Holiday',
                'scope': 'COLLEGE',
            }).status_code, 403)
            self.assertEqual(self.client.get('/calendar/add/').status_code, 403)
            self.assertEqual(self.client.get(f'/calendar/{self.holiday.pk}/edit/').status_code, 403)
            self.assertEqual(self.client.post(f'/calendar/{self.holiday.pk}/delete/').status_code, 403)
            self.assertEqual(self.client.get('/staff/hod/calendar/').status_code, 403)
            self.client.logout()

    def test_hod_publish_duplicate_prevention_edit_and_delete_returns_to_teaching_day(self):
        self.client.login(username='cal_hod', password='Password@123')
        target_date = datetime.date(self.today.year, self.today.month, 22)

        # 1. Duplicate holiday on same date & scope (College-Wide) blocked
        dup_resp = self.client.post('/staff/hod/calendar/', {
            'holiday_date': self.holiday_date.isoformat(),
            'holiday_name': 'Duplicate Founder Day',
            'scope': 'COLLEGE',
            'description': 'Should be blocked',
        })
        self.assertEqual(dup_resp.status_code, 200)
        self.assertContains(dup_resp, 'already declared')

        # 2. Publish new Department Holiday
        pub_resp = self.client.post('/staff/hod/calendar/', {
            'holiday_date': target_date.isoformat(),
            'holiday_name': 'MCA Annual Tech Fest Holiday',
            'scope': 'DEPARTMENT',
            'department': self.dept.pk,
            'description': 'Department holiday',
        }, follow=True)
        self.assertEqual(pub_resp.status_code, 200)
        self.assertContains(pub_resp, 'MCA Annual Tech Fest Holiday')
        created = AcademicCalendar.objects.get(holiday_info='MCA Annual Tech Fest Holiday')

        # Other department HOD cannot edit or delete MCA holiday
        self.client.logout()
        self.client.login(username='cal_hod_other', password='Password@123')
        self.assertEqual(self.client.get(f'/staff/hod/calendar/{created.pk}/edit/').status_code, 403)
        self.assertEqual(self.client.post(f'/staff/hod/calendar/{created.pk}/delete/').status_code, 403)
        self.client.logout()

        # 3. MCA HOD edits holiday name
        self.client.login(username='cal_hod', password='Password@123')
        edit_resp = self.client.post(f'/staff/hod/calendar/{created.pk}/edit/', {
            'holiday_date': target_date.isoformat(),
            'holiday_name': 'MCA Tech Fest Break (Updated)',
            'scope': 'DEPARTMENT',
            'department': self.dept.pk,
            'description': 'Updated remarks',
        }, follow=True)
        self.assertEqual(edit_resp.status_code, 200)
        self.assertContains(edit_resp, 'MCA Tech Fest Break (Updated)')

        # 4. Delete holiday -> date reverts automatically to TEACHING DAY
        del_resp = self.client.post(f'/staff/hod/calendar/{created.pk}/delete/', follow=True)
        self.assertEqual(del_resp.status_code, 200)
        self.assertContains(del_resp, 'now a Teaching Day')
        self.assertFalse(AcademicCalendar.objects.filter(pk=created.pk).exists())

        cal_resp = self.client.get(f'/calendar/?year={target_date.year}&month={target_date.month}')
        grid_cells = [c for week in cal_resp.context['calendar_grid']['weeks'] for c in week if c['date'] == target_date]
        self.assertEqual(len(grid_cells), 1)
        self.assertTrue(grid_cells[0]['is_teaching_day'])
        self.assertFalse(grid_cells[0]['is_holiday'])

    def test_cross_year_month_navigation_and_date_check_api(self):
        self.client.login(username='cal_student', password='Password@123')
        dec_resp = self.client.get('/calendar/?year=2026&month=12')
        self.assertEqual(dec_resp.status_code, 200)
        self.assertContains(dec_resp, 'December 2026')
        self.assertContains(dec_resp, 'year=2027&amp;month=1')

        # API returns TEACHING DAY vs HOLIDAY breakdown cleanly
        d1 = self.holiday_date.isoformat()
        api_resp = self.client.get(f'/calendar/api/check-dates/?from_date={d1}&to_date={d1}')
        self.assertEqual(api_resp.status_code, 200)
        data = api_resp.json()
        self.assertTrue(data['ok'])
        self.assertTrue(data['has_holidays'])
        self.assertEqual(data['holiday_days_count'], 1)
        self.assertEqual(data['teaching_days_count'], 0)
