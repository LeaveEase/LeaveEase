import datetime
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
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


@override_settings(DATABASES=TEST_DATABASES)
class EnhancedASMAcademicCalendarTests(TestCase):
    """
    Comprehensive tests covering Sections 1-10 of Enhanced ASM Institution Academic Calendar:
    - Dynamic Sunday Weekly Holidays (0 DB rows generated) & HOD Working-Sunday Override + Revert
    - Automatic Statutory National Holidays (26 Jan, 15 Aug, 2 Oct)
    - Verified Indian Festival Proposals (only HOD-approved festivals publish; unverified years warn cleanly)
    - Overlap deduplication on Sundays & Upcoming 5 Holidays panel
    - Month View, Year View (12 mini-months), List View, Category Filters & Academic Year label
    - Modal data-* attributes & role-based security (403 on all mutations for Student/Mentor/Class Teacher)
    - Full HOD audit logging (`AcademicCalendarAuditLog`)
    - Leave Application API breakdown (Sunday/Holiday names & descriptions)
    """

    def setUp(self):
        from staff.models import StaffProfile
        from students.models import StudentProfile

        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.other_dept = Department.objects.create(name='Master of Business Administration', code='MBA')

        self.hod_user = User.objects.create_user(
            username='enh_hod', password='Password@123', role=User.Role.HOD, first_name='Dr. Head', last_name='ASM'
        )
        StaffProfile.objects.create(user=self.hod_user, department=self.dept, designation='HOD', staff_id='EHOD1')

        self.hod_other = User.objects.create_user(
            username='enh_hod_mba', password='Password@123', role=User.Role.HOD, first_name='MBA', last_name='HOD'
        )
        StaffProfile.objects.create(user=self.hod_other, department=self.other_dept, designation='HOD', staff_id='EHOD2')

        self.mentor_user = User.objects.create_user(
            username='enh_mentor', password='Password@123', role=User.Role.MENTOR, first_name='Mentor', last_name='One'
        )
        StaffProfile.objects.create(user=self.mentor_user, department=self.dept, designation='Mentor', staff_id='EMEN1')

        self.teacher_user = User.objects.create_user(
            username='enh_teacher', password='Password@123', role=User.Role.CLASS_TEACHER, first_name='Class', last_name='Teacher'
        )
        StaffProfile.objects.create(user=self.teacher_user, department=self.dept, designation='Class Teacher', staff_id='ECT1')

        self.student_user = User.objects.create_user(
            username='enh_student', password='Password@123', role=User.Role.STUDENT, first_name='Student', last_name='One'
        )
        StudentProfile.objects.create(
            user=self.student_user, department=self.dept, batch='2026-2028', section='A', roll_number='ENH001',
            whatsapp_number='9876543210', mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

    def test_automatic_sundays_across_months_with_zero_db_rows(self):
        from calendar_management.services import build_month_calendar_grid

        self.assertEqual(AcademicCalendar.objects.count(), 0)
        grid_dec = build_month_calendar_grid(2026, 12, today=datetime.date(2026, 12, 7))
        sundays_dec = [c for w in grid_dec['weeks'] for c in w if c['in_month'] and c['is_sunday']]
        self.assertEqual(len(sundays_dec), 4)
        for s_cell in sundays_dec:
            self.assertTrue(s_cell['is_holiday'])
            self.assertEqual(s_cell['css_variant'], 'sunday')
            self.assertIn('Sunday', s_cell['primary_name'])
        # Confirm still 0 DB rows persisted for Sundays
        self.assertEqual(AcademicCalendar.objects.count(), 0)

        # Cross-year January 2027 Sundays + Republic Day (26 Jan)
        grid_jan = build_month_calendar_grid(2027, 1, today=datetime.date(2027, 1, 5))
        jan26 = [c for w in grid_jan['weeks'] for c in w if c['date'] == datetime.date(2027, 1, 26)][0]
        self.assertTrue(jan26['is_holiday'])
        self.assertIn('Republic Day', jan26['primary_name'])

    def test_national_holidays_and_indian_festival_approval_workflow(self):
        from calendar_management.models import AcademicCalendarAuditLog

        # National holidays (Jan 26, Aug 15, Oct 2) appear automatically for Mentor (full calendar access)
        self.client.login(username='enh_mentor', password='Password@123')
        aug_resp = self.client.get('/calendar/?year=2026&month=8')
        self.assertEqual(aug_resp.status_code, 200)
        self.assertContains(aug_resp, 'Independence Day')
        self.assertContains(aug_resp, 'ASM INSTITUTION ACADEMIC CALENDAR')
        self.assertContains(aug_resp, 'Academic Year 2026-2027')
        self.client.logout()

        # HOD loads 2026 Indian festival proposals
        self.client.login(username='enh_hod', password='Password@123')
        load_resp = self.client.post('/staff/hod/calendar/load-festivals/', {'festival_year': '2026'}, follow=True)
        self.assertEqual(load_resp.status_code, 200)
        diwali_prop = AcademicCalendar.objects.filter(
            applicable_year=2026,
            holiday_info__icontains='Diwali',
            approval_status=AcademicCalendar.ApprovalStatus.PROPOSED,
        ).first()
        self.assertIsNotNone(diwali_prop)

        # Unapproved proposal MUST NOT show to Mentor on Nov 2026 grid
        self.client.logout()
        self.client.login(username='enh_mentor', password='Password@123')
        nov_before = self.client.get('/calendar/?year=2026&month=11')
        self.assertNotContains(nov_before, diwali_prop.holiday_info)
        self.client.logout()

        # HOD approves Diwali proposal -> now appears + creates audit log
        self.client.login(username='enh_hod', password='Password@123')
        app_resp = self.client.post(f'/staff/hod/calendar/{diwali_prop.pk}/approve/', follow=True)
        self.assertEqual(app_resp.status_code, 200)
        diwali_prop.refresh_from_db()
        self.assertEqual(diwali_prop.approval_status, AcademicCalendar.ApprovalStatus.APPROVED)
        self.assertTrue(
            AcademicCalendarAuditLog.objects.filter(
                calendar_entry=diwali_prop,
                action=AcademicCalendarAuditLog.Action.APPROVE,
                actor=self.hod_user,
            ).exists()
        )

        # Now Mentor sees Diwali on Nov 2026 grid
        self.client.logout()
        self.client.login(username='enh_mentor', password='Password@123')
        nov_after = self.client.get('/calendar/?year=2026&month=11')
        self.assertContains(nov_after, diwali_prop.holiday_info)

        # Unverified future year shows helpful notice instead of guessing lunar dates
        self.client.logout()
        self.client.login(username='enh_hod', password='Password@123')
        unv_resp = self.client.post('/staff/hod/calendar/load-festivals/', {'festival_year': '2032'}, follow=True)
        self.assertContains(unv_resp, 'No verified lunar festival catalog')

    def test_sunday_working_day_exception_audit_and_revert(self):
        from calendar_management.models import AcademicCalendarAuditLog
        from calendar_management.services import build_month_calendar_grid

        sunday_date = datetime.date(2026, 12, 13)  # Confirmed Sunday
        self.client.login(username='enh_hod', password='Password@123')
        resp = self.client.post('/staff/hod/calendar/sunday-working-day/', {
            'working_date': sunday_date.isoformat(),
            'reason': 'Extra MCA Practical Examination Session',
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Working Day')

        grid = build_month_calendar_grid(2026, 12, today=datetime.date(2026, 12, 7))
        sun_cell = [c for w in grid['weeks'] for c in w if c['date'] == sunday_date][0]
        self.assertTrue(sun_cell['is_sunday_working'])
        self.assertTrue(sun_cell['is_teaching_day'])
        self.assertFalse(sun_cell['is_holiday'])
        self.assertEqual(sun_cell['css_variant'], 'sunday-working')

        ov_entry = AcademicCalendar.objects.get(
            calendar_date=sunday_date,
            holiday_category=AcademicCalendar.HolidayCategory.SUNDAY_OVERRIDE,
        )
        self.assertTrue(
            AcademicCalendarAuditLog.objects.filter(
                calendar_entry=ov_entry,
                action=AcademicCalendarAuditLog.Action.SUNDAY_WORKING_DAY,
            ).exists()
        )

        # Revert exception -> Sunday becomes Weekly Holiday again
        rev_resp = self.client.post(f'/staff/hod/calendar/{ov_entry.pk}/delete/', follow=True)
        self.assertContains(rev_resp, 'Weekly Holiday')
        grid_after = build_month_calendar_grid(2026, 12, today=datetime.date(2026, 12, 7))
        sun_cell_after = [c for w in grid_after['weeks'] for c in w if c['date'] == sunday_date][0]
        self.assertTrue(sun_cell_after['is_holiday'])
        self.assertEqual(sun_cell_after['css_variant'], 'sunday')

    def test_overlap_deduplication_views_filters_and_upcoming_limit(self):
        from calendar_management.services import build_month_calendar_grid, get_upcoming_holidays

        # Put an approved festival on Sunday 2026-11-08 (Diwali 2026 is Sunday)
        diwali_sunday = datetime.date(2026, 11, 8)
        AcademicCalendar.objects.create(
            calendar_date=diwali_sunday,
            day_type=AcademicCalendar.DayType.HOLIDAY,
            holiday_category=AcademicCalendar.HolidayCategory.FESTIVAL,
            approval_status=AcademicCalendar.ApprovalStatus.APPROVED,
            holiday_info='Diwali',
            description='Festival of Lights',
            maintained_by=self.hod_user,
        )
        # Month grid counts 5 Sundays (1,8,15,22,29) -> 5 distinct holiday dates (NOT 6!)
        grid_nov = build_month_calendar_grid(2026, 11, today=datetime.date(2026, 11, 1))
        self.assertEqual(grid_nov['holidays_count'], 5)
        cell_nov8 = [c for w in grid_nov['weeks'] for c in w if c['date'] == diwali_sunday][0]
        holiday_names = [h['name'] for h in cell_nov8['holidays']]
        self.assertIn('Sunday – Weekly Holiday', holiday_names)
        self.assertIn('Diwali', holiday_names)

        # Upcoming holidays deduplicated and capped at 5
        upcoming = get_upcoming_holidays(today=datetime.date(2026, 11, 7), limit=5)
        self.assertEqual(len(upcoming), 5)
        dates_seen = [u['date'] for u in upcoming]
        self.assertEqual(len(dates_seen), len(set(dates_seen)))

        # Year view, List view, and Category filters return 200 with expected content for staff (Mentor)
        self.client.login(username='enh_mentor', password='Password@123')
        year_resp = self.client.get('/calendar/?year=2026&view=year')
        self.assertEqual(year_resp.status_code, 200)
        self.assertContains(year_resp, 'January 2026')
        self.assertContains(year_resp, 'December 2026')

        list_resp = self.client.get('/calendar/?year=2026&view=list&category=NATIONAL')
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, 'Republic Day')
        self.assertContains(list_resp, 'Independence Day')
        self.assertContains(list_resp, 'Gandhi Jayanti')

    def test_role_security_on_all_new_hod_endpoints(self):
        prop = AcademicCalendar.objects.create(
            calendar_date=datetime.date(2026, 12, 24),
            day_type=AcademicCalendar.DayType.HOLIDAY,
            holiday_category=AcademicCalendar.HolidayCategory.FESTIVAL,
            approval_status=AcademicCalendar.ApprovalStatus.PROPOSED,
            holiday_info='Test Proposal',
            maintained_by=self.hod_user,
        )
        for username in ['enh_student', 'enh_mentor', 'enh_teacher']:
            self.client.login(username=username, password='Password@123')
            self.assertEqual(self.client.post('/calendar/load-festivals/', {'festival_year': '2026'}).status_code, 403)
            self.assertEqual(self.client.post('/calendar/sunday-working-day/', {'working_date': '2026-12-13', 'reason': 'No'}).status_code, 403)
            self.assertEqual(self.client.post(f'/calendar/{prop.pk}/approve/').status_code, 403)
            self.assertEqual(self.client.post(f'/calendar/{prop.pk}/reject/').status_code, 403)
            self.assertEqual(self.client.post(f'/staff/hod/calendar/{prop.pk}/approve/').status_code, 403)
            self.assertEqual(self.client.post('/staff/hod/calendar/load-festivals/', {'festival_year': '2026'}).status_code, 403)
            self.client.logout()


@override_settings(DATABASES=TEST_DATABASES)
class StudentAcademicCalendarVisibilityTests(TestCase):
    """
    Tests all Section 1-9 requirements for Student Academic Calendar Visibility:
    1. Student sees Current Month by default & can switch to Next Month.
    2. Student CANNOT access previous months, months beyond Next Month, or Year View (403).
    3. HOD publish/edit/approve/delete updates reflect immediately on Student Dashboard & API
       with automatic cache invalidation (no student logout/login required).
    4. Dec->Jan transition, month rollover, and leap year (Feb 2028) calculate dynamically in Asia/Kolkata.
    5. Automatic Sunday weekly holidays & deduplicated overlaps stay accurate.
    6. Unauthorized calendar API requests (/calendar/api/student-calendar/, /calendar/api/check-dates/) return 403.
    """

    def setUp(self):
        from staff.models import StaffProfile
        from students.models import StudentProfile

        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.hod_user = User.objects.create_user(
            username='vis_hod', password='Password@123', role=User.Role.HOD, first_name='Dr. Head', last_name='HOD'
        )
        StaffProfile.objects.create(user=self.hod_user, department=self.dept, designation='HOD', staff_id='VHOD1')

        self.mentor_user = User.objects.create_user(
            username='vis_mentor', password='Password@123', role=User.Role.MENTOR, first_name='Mentor', last_name='Vis'
        )
        StaffProfile.objects.create(user=self.mentor_user, department=self.dept, designation='Mentor', staff_id='VMEN1')

        self.teacher_user = User.objects.create_user(
            username='vis_teacher', password='Password@123', role=User.Role.CLASS_TEACHER, first_name='CT', last_name='Vis'
        )
        StaffProfile.objects.create(user=self.teacher_user, department=self.dept, designation='Class Teacher', staff_id='VCT1')

        self.student_user = User.objects.create_user(
            username='vis_student', password='Password@123', role=User.Role.STUDENT, first_name='Student', last_name='Vis'
        )
        StudentProfile.objects.create(
            user=self.student_user, department=self.dept, batch='2026-2028', section='A', roll_number='VIS001',
            whatsapp_number='9876543210', mentor=self.mentor_user, class_teacher=self.teacher_user,
        )

    def test_student_dashboard_and_portal_two_month_navigation_and_restrictions(self):
        from calendar_management.services import get_student_allowed_months

        today = timezone.localdate()
        cur_ym, next_ym = get_student_allowed_months(today=today)
        prev_ym = (cur_ym[0] - 1, 12) if cur_ym[1] == 1 else (cur_ym[0], cur_ym[1] - 1)
        beyond_ym = (next_ym[0] + 1, 1) if next_ym[1] == 12 else (next_ym[0], next_ym[1] + 1)

        self.client.login(username='vis_student', password='Password@123')

        # 1. Default Student Dashboard renders Current Month & clean ASM's Academic Calendar heading
        dash_cur = self.client.get('/students/')
        self.assertEqual(dash_cur.status_code, 200)
        self.assertContains(dash_cur, 'Academic Calendar')
        self.assertNotContains(dash_cur, 'Current Month &amp; Next Month')
        self.assertNotContains(dash_cur, 'Live Sync Active')
        self.assertNotContains(dash_cur, 'Automatic Sundays')
        self.assertContains(dash_cur, datetime.date(cur_ym[0], cur_ym[1], 1).strftime('%B %Y'))
        self.assertContains(dash_cur, 'Sunday')

        # 2. Switching to Next Month works on both Dashboard & /calendar/
        dash_next = self.client.get(f'/students/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertEqual(dash_next.status_code, 200)
        self.assertContains(dash_next, datetime.date(next_ym[0], next_ym[1], 1).strftime('%B %Y'))
        self.assertContains(dash_next, 'Previous Month')

        cal_next = self.client.get(f'/calendar/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertEqual(cal_next.status_code, 200)
        self.assertContains(cal_next, datetime.date(next_ym[0], next_ym[1], 1).strftime('%B %Y'))

        # 3 & 4. Previous months, beyond-next months, and Year View are strictly rejected (403)
        self.assertEqual(self.client.get(f'/calendar/?year={prev_ym[0]}&month={prev_ym[1]}').status_code, 403)
        self.assertEqual(self.client.get(f'/calendar/?year={beyond_ym[0]}&month={beyond_ym[1]}').status_code, 403)
        self.assertEqual(self.client.get(f'/students/?year={prev_ym[0]}&month={prev_ym[1]}').status_code, 403)
        self.assertEqual(self.client.get(f'/students/?year={beyond_ym[0]}&month={beyond_ym[1]}').status_code, 403)
        self.assertEqual(self.client.get('/calendar/?view=year').status_code, 403)
        self.assertEqual(self.client.get('/students/?view=year').status_code, 403)

    def test_hod_live_publish_edit_delete_reflects_on_student_without_relogin(self):
        from django.test import Client
        from calendar_management.services import get_student_allowed_months

        today = timezone.localdate()
        _, next_ym = get_student_allowed_months(today=today)
        target_holiday_date = datetime.date(next_ym[0], next_ym[1], 20)
        if target_holiday_date.weekday() == 6:
            target_holiday_date = datetime.date(next_ym[0], next_ym[1], 21)

        student_client = Client()
        hod_client = Client()
        self.assertTrue(student_client.login(username='vis_student', password='Password@123'))
        self.assertTrue(hod_client.login(username='vis_hod', password='Password@123'))

        # Initial Student Next Month fetch has no custom holiday yet
        api_before = student_client.get(f'/calendar/api/student-calendar/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertEqual(api_before.status_code, 200)
        self.assertEqual(api_before['Cache-Control'], 'no-store, no-cache, must-revalidate, max-age=0')
        self.assertNotContains(api_before, 'ASM Institutional Celebration')

        # HOD publishes holiday for Next Month
        pub_resp = hod_client.post('/staff/hod/calendar/', {
            'holiday_date': target_holiday_date.isoformat(),
            'holiday_name': 'ASM Institutional Celebration',
            'holiday_category': 'INSTITUTIONAL',
            'scope': 'COLLEGE',
            'description': 'Annual ASM Institution foundation celebration.',
        }, follow=True)
        self.assertEqual(pub_resp.status_code, 200)
        entry = AcademicCalendar.objects.get(holiday_info='ASM Institutional Celebration')

        # Student sees new holiday IMMEDIATELY on Student Dashboard & JSON API WITHOUT re-logging in
        dash_after_pub = student_client.get(f'/students/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertContains(dash_after_pub, 'ASM Institutional Celebration')
        self.assertContains(dash_after_pub, 'HOD Approved (Official)')
        self.assertContains(dash_after_pub, 'Annual ASM Institution foundation celebration.')

        api_after_pub = student_client.get(f'/calendar/api/student-calendar/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertEqual(api_after_pub.status_code, 200)
        hol_names = [h['primary_name'] for h in api_after_pub.json()['holidays_in_month']]
        self.assertIn('ASM Institutional Celebration', hol_names)

        # HOD edits holiday title & description -> cache invalidates automatically -> Student sees edited info
        edit_resp = hod_client.post(f'/staff/hod/calendar/{entry.pk}/edit/', {
            'holiday_date': target_holiday_date.isoformat(),
            'holiday_name': 'ASM Foundation Day (Updated)',
            'holiday_category': 'INSTITUTIONAL',
            'scope': 'COLLEGE',
            'description': 'Revised official holiday description by HOD.',
        }, follow=True)
        self.assertEqual(edit_resp.status_code, 200)

        dash_after_edit = student_client.get(f'/students/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertContains(dash_after_edit, 'ASM Foundation Day (Updated)')
        self.assertContains(dash_after_edit, 'Revised official holiday description by HOD.')
        self.assertNotContains(dash_after_edit, 'ASM Institutional Celebration')

        # HOD deletes holiday -> disappears immediately from Student Dashboard & API without re-login
        del_resp = hod_client.post(f'/staff/hod/calendar/{entry.pk}/delete/', follow=True)
        self.assertEqual(del_resp.status_code, 200)

        dash_after_del = student_client.get(f'/students/?year={next_ym[0]}&month={next_ym[1]}')
        self.assertNotContains(dash_after_del, 'ASM Foundation Day (Updated)')

        api_after_del = student_client.get(f'/calendar/api/student-calendar/?year={next_ym[0]}&month={next_ym[1]}')
        hol_names_del = [h['primary_name'] for h in api_after_del.json()['holidays_in_month']]
        self.assertNotIn('ASM Foundation Day (Updated)', hol_names_del)

    def test_december_to_january_rollover_leap_year_and_timezone_boundaries(self):
        from unittest.mock import patch
        from calendar_management.services import (
            build_student_calendar_payload,
            get_student_allowed_date_range,
            get_student_allowed_months,
        )

        # Case A: 31 Dec 2026 -> Dec 2026 & Jan 2027 allowed (with Republic Day on 26 Jan 2027)
        dec31 = datetime.date(2026, 12, 31)
        cur_ym, next_ym = get_student_allowed_months(today=dec31)
        self.assertEqual(cur_ym, (2026, 12))
        self.assertEqual(next_ym, (2027, 1))
        jan_payload = build_student_calendar_payload(2027, 1, department=self.dept, today=dec31)
        jan26_cards = [h for h in jan_payload['holidays_in_month'] if h['date'] == datetime.date(2027, 1, 26)]
        self.assertEqual(len(jan26_cards), 1)
        self.assertEqual(jan26_cards[0]['primary_name'], 'Republic Day')

        # Case B: 1 Jan 2027 -> Jan 2027 & Feb 2027 allowed (Dec 2026 no longer allowed)
        with patch('django.utils.timezone.localdate', return_value=datetime.date(2027, 1, 1)):
            self.client.login(username='vis_student', password='Password@123')
            self.assertEqual(self.client.get('/calendar/?year=2026&month=12').status_code, 403)
            self.assertEqual(self.client.get('/calendar/?year=2027&month=1').status_code, 200)
            self.assertEqual(self.client.get('/calendar/?year=2027&month=2').status_code, 200)
            self.assertEqual(self.client.get('/calendar/?year=2027&month=3').status_code, 403)
            self.client.logout()

        # Case C: Leap Year Feb 2028 (29 days)
        start_d, end_d = get_student_allowed_date_range(today=datetime.date(2028, 1, 15))
        self.assertEqual(start_d, datetime.date(2028, 1, 1))
        self.assertEqual(end_d, datetime.date(2028, 2, 29))

    def test_unauthorized_student_calendar_api_requests_rejected(self):
        from calendar_management.services import get_student_allowed_months

        today = timezone.localdate()
        cur_ym, next_ym = get_student_allowed_months(today=today)
        prev_ym = (cur_ym[0] - 1, 12) if cur_ym[1] == 1 else (cur_ym[0], cur_ym[1] - 1)
        beyond_ym = (next_ym[0] + 1, 1) if next_ym[1] == 12 else (next_ym[0], next_ym[1] + 1)

        # Unauthenticated rejected (302 redirect to login)
        self.assertEqual(self.client.get('/calendar/api/student-calendar/').status_code, 302)

        # Authenticated student rejected with 403 on unauthorized API calls
        self.client.login(username='vis_student', password='Password@123')
        self.assertEqual(
            self.client.get(f'/calendar/api/student-calendar/?year={prev_ym[0]}&month={prev_ym[1]}').status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f'/calendar/api/student-calendar/?year={beyond_ym[0]}&month={beyond_ym[1]}').status_code,
            403,
        )
        self.assertEqual(self.client.get('/calendar/api/student-calendar/?view=year').status_code, 403)

        # Date range inspection API also rejects past or beyond-next-month dates for students
        past_day = datetime.date(prev_ym[0], prev_ym[1], 10).isoformat()
        future_day = datetime.date(beyond_ym[0], beyond_ym[1], 10).isoformat()
        self.assertEqual(
            self.client.get(f'/calendar/api/check-dates/?from_date={past_day}&to_date={past_day}').status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f'/calendar/api/check-dates/?from_date={future_day}&to_date={future_day}').status_code,
            403,
        )
        self.client.logout()

        # Mentor can access unrestricted calendar months & Year View without mutation rights
        self.client.login(username='vis_mentor', password='Password@123')
        self.assertEqual(self.client.get(f'/calendar/?year={beyond_ym[0]}&month={beyond_ym[1]}').status_code, 200)
        self.assertEqual(self.client.get('/calendar/?view=year').status_code, 200)
        self.assertEqual(self.client.post('/calendar/', {'holiday_date': datetime.date(next_ym[0], next_ym[1], 15).isoformat(), 'holiday_name': 'Blocked', 'scope': 'COLLEGE'}).status_code, 403)


