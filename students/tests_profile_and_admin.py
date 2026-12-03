"""
students/tests_profile_and_admin.py
===================================
Comprehensive tests for:
- Student My Profile (Sections A-L, View/Edit/Cancel, optional preservation,
  locked PRN/email, Pillow photo validation, protected photo serving,
  profile completion percentage).
- Read-only Staff Mentoring Details & Confidential Notes isolation.
- Staff Mentoring Management (Mentor & HOD updates).
- Admin Student & Staff Profile Management (search, filters, pagination, edit).
- Secure Account Lifecycle (Deactivate, Restore, Retention-Safe Permanent Delete,
  AccountLifecycleAudit, Self-Protection & Last-Superuser Protection).
"""

import datetime
import shutil
import tempfile
from io import BytesIO

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from accounts.models import AccountLifecycleAudit, Department, User
from accounts.services.lifecycle_service import (
    deactivate_user_account,
    permanently_delete_or_anonymize_account,
    restore_user_account,
)
from attendance.models import AttendanceRecord
from leave_management.models import Approval, LeaveApplication
from staff.models import (
    AcademicPerformanceRecord,
    MentoringMeetingLog,
    MentoringRecord,
    StaffProfile,
)
from students.models import StudentProfile
from students.services import calculate_student_profile_completion


TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


def _make_test_image_bytes(fmt='JPEG', size=(60, 60), color=(20, 70, 140)):
    buf = BytesIO()
    img = Image.new('RGB', size, color=color)
    img.save(buf, format=fmt)
    buf.seek(0)
    return buf.read()


class ProfileAndAdminTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_media = tempfile.mkdtemp(prefix='leaveease_test_media_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._temp_media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self._media_override = override_settings(
            DATABASES=TEST_DATABASES,
            MEDIA_ROOT=self._temp_media,
        )
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.dept_mca = Department.objects.create(name='Master of Computer Applications', code='MCA')
        self.dept_mba = Department.objects.create(name='Master of Business Administration', code='MBA')

        # Admin Superuser
        self.superuser = User.objects.create_superuser(
            username='admin_root',
            email='admin@asmedu.org',
            password='Password@123',
            first_name='Admin',
            last_name='Root',
            role=User.Role.HOD,
        )
        # Second HOD
        self.hod_user = User.objects.create_user(
            username='hod_mca',
            email='hod.mca@asmedu.org',
            password='Password@123',
            first_name='Prof. Milind',
            last_name='Deshkar',
            role=User.Role.HOD,
        )
        StaffProfile.objects.create(
            user=self.hod_user,
            department=self.dept_mca,
            designation='Professor & HOD',
            staff_id='MCA-HOD-01',
            mobile_number='9503054057',
        )

        # Mentors & Class Teachers
        self.mentor_user = User.objects.create_user(
            username='mentor_leena',
            email='leenapatil@asmedu.org',
            password='Password@123',
            first_name='Prof. Leena',
            last_name='Patil',
            role=User.Role.MENTOR,
        )
        self.mentor_staff_profile = StaffProfile.objects.create(
            user=self.mentor_user,
            department=self.dept_mca,
            designation='Assistant Professor',
            staff_id='MCA-FAC-02',
            mobile_number='8308829227',
        )

        self.other_mentor = User.objects.create_user(
            username='mentor_sudhir',
            email='sudhirsitanagre@asmedu.org',
            password='Password@123',
            first_name='Prof. Sudhir',
            last_name='Sitanagre',
            role=User.Role.MENTOR,
        )
        StaffProfile.objects.create(
            user=self.other_mentor,
            department=self.dept_mca,
            designation='Assistant Professor',
            staff_id='MCA-FAC-03',
            mobile_number='7387011177',
        )

        self.teacher_user = User.objects.create_user(
            username='teacher_shivani',
            email='shivanidhabadge@asmedu.org',
            password='Password@123',
            first_name='Prof. Shivani',
            last_name='Dhabadge',
            role=User.Role.CLASS_TEACHER,
        )
        StaffProfile.objects.create(
            user=self.teacher_user,
            department=self.dept_mca,
            designation='Class Teacher',
            staff_id='MCA-FAC-09',
            mobile_number='8421873082',
        )

        # Primary Student
        self.student_user = User.objects.create_user(
            username='arpit@asmedu.org',
            email='arpit@asmedu.org',
            password='Password@123',
            first_name='Arpit',
            last_name='Bavankule',
            role=User.Role.STUDENT,
            is_password_set=True,
        )
        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept_mca,
            batch='2026-2028',
            academic_year='1st Year',
            section='A',
            roll_number='263101',
            whatsapp_number='9876543210',
            mentor=self.mentor_user,
            class_teacher=self.teacher_user,
        )
        AttendanceRecord.objects.create(
            student=self.student_profile,
            total_classes=40,
            attended_classes=36,
        )

        # Second Student (for cross-student isolation tests)
        self.other_student_user = User.objects.create_user(
            username='priya@asmedu.org',
            email='priya@asmedu.org',
            password='Password@123',
            first_name='Priya',
            last_name='Sharma',
            role=User.Role.STUDENT,
            is_password_set=True,
        )
        self.other_student_profile = StudentProfile.objects.create(
            user=self.other_student_user,
            department=self.dept_mba,
            batch='2025-2027',
            academic_year='2nd Year',
            section='B',
            roll_number='263202',
            whatsapp_number='9876500001',
            mentor=self.other_mentor,
            class_teacher=self.teacher_user,
        )

    def test_01_student_profile_access_and_autopopulation(self):
        # Unauthenticated redirects to login
        anon_resp = self.client.get('/students/profile/')
        self.assertEqual(anon_resp.status_code, 302)
        self.assertIn('/accounts/login/', anon_resp.url)

        # Pending password user is blocked by middleware & decorator
        self.student_user.is_password_set = False
        self.student_user.save(update_fields=['is_password_set'])
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        pw_resp = self.client.get('/students/profile/')
        self.assertEqual(pw_resp.status_code, 302)
        self.assertIn('/accounts/set-password/', pw_resp.url)

        # Password set student views auto-populated My Profile
        self.student_user.is_password_set = True
        self.student_user.save(update_fields=['is_password_set'])
        resp = self.client.get('/students/profile/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Arpit Bavankule')
        self.assertContains(resp, '263101')
        self.assertContains(resp, 'arpit@asmedu.org')
        self.assertContains(resp, 'Edit Profile')

    def test_02_student_profile_full_edit_and_optional_preservation(self):
        self.client.login(username='arpit@asmedu.org', password='Password@123')

        post_data = {
            'action': 'save_profile',
            'full_name': 'Arpit Rajesh Bavankule',
            'date_of_birth': '2003-05-14',
            'gender': StudentProfile.Gender.MALE,
            'whatsapp_number': '9876543211',
            'alternate_mobile_number': '9822001122',
            'blood_group': 'O+',
            'category': 'Open',
            'permanent_address': 'Pune, Maharashtra',
            'parent_guardian_name': 'Rajesh Bavankule',
            'parent_contact_number': '9822334455',
            'parent_occupation': 'Engineer',
            'local_guardian': 'Uncle - 9800001111',
            'residence_type': StudentProfile.ResidenceType.HOSTEL,
            'tenth_percentage': '86.40',
            'tenth_passing_year': '2019',
            'twelfth_percentage': '81.20',
            'twelfth_passing_year': '2021',
            'previous_degree': 'BCA',
            'previous_university': 'SPPU',
            'previous_percentage_cgpa': '8.90 CGPA',
            'previous_passing_year': '2025',
            'academic_year': '1st Year',
            'semester': 'Semester I',
            'mca_year': StudentProfile.MCAYear.BATCH_2026_2028,
            'programming_languages': ['Python', 'Java'],
            'areas_of_interest': ['AI / ML', 'Web Development'],
            'career_aspiration': StudentProfile.CareerAspiration.PLACEMENT,
            'certifications_courses': 'AWS Cloud Practitioner',
            'projects_internships': 'LeaveEase Portal',
            'achievements_awards': 'Hackathon Winner',
            'hobbies_cocurricular': 'Chess',
            'short_term_goals': 'Master Django & Cloud',
            'long_term_goals': 'Senior Software Architect',
            'rating_technical_skills': '4',
            'rating_communication_skills': '4',
            'rating_problem_solving': '5',
            'rating_time_management': '4',
            'rating_teamwork_leadership': '4',
            'rating_confidence_motivation': '5',
            'areas_of_concern': ['Placement'],
            'support_needed': ['Career Guidance'],
            'challenges_description': 'Need mock technical interviews.',
            # Forged immutable & staff-owned fields must be ignored:
            'roll_number': '999999',
            'email': 'hacker@evil.com',
            'overall_progress': 'EXCELLENT',
            'confidential_notes': 'Tampered note',
        }
        resp = self.client.post('/students/profile/?edit=1', post_data, follow=True)
        self.assertEqual(resp.status_code, 200)

        self.student_profile.refresh_from_db()
        self.student_user.refresh_from_db()

        self.assertEqual(self.student_user.get_full_name(), 'Arpit Rajesh Bavankule')
        # PRN & email stay locked
        self.assertEqual(self.student_profile.roll_number, '263101')
        self.assertEqual(self.student_user.email, 'arpit@asmedu.org')
        self.assertEqual(self.student_profile.blood_group, 'O+')
        self.assertEqual(self.student_profile.residence_type, StudentProfile.ResidenceType.HOSTEL)
        self.assertEqual(self.student_profile.programming_languages, ['Python', 'Java'])
        self.assertEqual(self.student_profile.rating_problem_solving, 5)
        self.assertFalse(MentoringRecord.objects.filter(student=self.student_profile).exists())

        # Partial update with empty optional fields preserves previously saved data
        resp2 = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Rajesh Bavankule',
            'whatsapp_number': '9876543211',
            'blood_group': '',
            'permanent_address': '',
            'tenth_percentage': '',
        }, follow=True)
        self.assertEqual(resp2.status_code, 200)
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.blood_group, 'O+')
        self.assertEqual(self.student_profile.permanent_address, 'Pune, Maharashtra')
        self.assertEqual(str(self.student_profile.tenth_percentage), '86.40')

    def test_03_student_profile_validation_errors(self):
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        resp = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit123',
            'whatsapp_number': 'invalidphone',
            'alternate_mobile_number': 'abc',
            'date_of_birth': '2099-01-01',
            'tenth_percentage': '120.5',
            'rating_technical_skills': '9',
        })
        self.assertEqual(resp.status_code, 200)
        form = resp.context['form']
        self.assertTrue(form.errors)
        self.assertIn('full_name', form.errors)
        self.assertIn('whatsapp_number', form.errors)
        self.assertIn('alternate_mobile_number', form.errors)
        self.assertIn('date_of_birth', form.errors)
        self.assertIn('tenth_percentage', form.errors)
        self.assertIn('rating_technical_skills', form.errors)

    def test_04_photo_upload_validation_and_access_control(self):
        self.client.login(username='arpit@asmedu.org', password='Password@123')

        # Reject bad extension
        bad_ext = SimpleUploadedFile('evil.txt', b'not an image', content_type='text/plain')
        resp_ext = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Bavankule',
            'whatsapp_number': '9876543210',
            'profile_photo': bad_ext,
        })
        self.assertIn('profile_photo', resp_ext.context['form'].errors)

        # Reject fake bytes inside .jpg
        fake_jpg = SimpleUploadedFile('fake.jpg', b'Just plain text pretending to be jpeg', content_type='image/jpeg')
        resp_fake = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Bavankule',
            'whatsapp_number': '9876543210',
            'profile_photo': fake_jpg,
        })
        self.assertIn('profile_photo', resp_fake.context['form'].errors)

        # Reject oversized > 2 MB
        oversized = SimpleUploadedFile('big.jpg', b'\xff\xd8\xff' + b'0' * (2 * 1024 * 1024 + 50), content_type='image/jpeg')
        resp_big = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Bavankule',
            'whatsapp_number': '9876543210',
            'profile_photo': oversized,
        })
        self.assertIn('profile_photo', resp_big.context['form'].errors)

        # Valid JPEG image succeeds
        valid_img = SimpleUploadedFile('../../my_avatar.jpg', _make_test_image_bytes('JPEG'), content_type='image/jpeg')
        resp_ok = self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Bavankule',
            'whatsapp_number': '9876543210',
            'profile_photo': valid_img,
        }, follow=True)
        self.assertEqual(resp_ok.status_code, 200)
        self.student_profile.refresh_from_db()
        self.assertTrue(bool(self.student_profile.profile_photo.name))
        self.assertNotIn('..', self.student_profile.profile_photo.name)

        # Owner can view their photo
        photo_resp = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(photo_resp.status_code, 200)
        photo_resp.close()

        # Other student CANNOT view Arpit's photo
        self.client.logout()
        self.client.login(username='priya@asmedu.org', password='Password@123')
        forbidden_resp = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(forbidden_resp.status_code, 403)

        # Unassigned mentor CANNOT view Arpit's photo
        self.client.logout()
        self.client.login(username='mentor_sudhir', password='Password@123')
        unassigned_resp = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(unassigned_resp.status_code, 403)

        # Assigned mentor CAN view Arpit's photo (with private browser caching)
        self.client.logout()
        self.client.login(username='mentor_leena', password='Password@123')
        assigned_resp = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(assigned_resp.status_code, 200)
        self.assertEqual(assigned_resp.get('Cache-Control'), 'private, max-age=3600')
        assigned_resp.close()

        # Assigned Class Teacher sees photo on detail page and can fetch it
        self.client.logout()
        self.client.login(username='teacher_shivani', password='Password@123')
        ct_detail = self.client.get(f'/staff/teacher/students/{self.student_profile.pk}/')
        self.assertEqual(ct_detail.status_code, 200)
        self.assertContains(ct_detail, f'/students/photo/{self.student_profile.pk}/')
        ct_photo = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(ct_photo.status_code, 200)
        ct_photo.close()

        # HOD can view student's photo and student sees it after logout/login
        self.client.logout()
        self.client.login(username='hod_mca', password='Password@123')
        hod_photo = self.client.get(f'/students/photo/{self.student_profile.pk}/')
        self.assertEqual(hod_photo.status_code, 200)
        hod_photo.close()

        self.client.logout()
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        relogin_prof = self.client.get('/students/profile/')
        self.assertEqual(relogin_prof.status_code, 200)
        self.assertContains(relogin_prof, f'/students/photo/{self.student_profile.pk}/')

    def test_05_completion_calculation_and_non_blocking_dashboard(self):
        summary_initial = calculate_student_profile_completion(self.student_profile)
        self.assertGreater(summary_initial['percentage'], 0)
        self.assertLess(summary_initial['percentage'], 100)

        # Incomplete profile never blocks student overview or apply-leave access
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        ov = self.client.get('/students/')
        self.assertEqual(ov.status_code, 200)
        self.assertContains(ov, f"{summary_initial['percentage']}%")
        self.assertEqual(self.client.get('/students/apply/').status_code, 200)

        # Adding staff-only MentoringRecord must NOT change student profile completion percentage
        MentoringRecord.objects.create(
            student=self.student_profile,
            overall_progress=MentoringRecord.ProgressChoice.EXCELLENT,
            mentor_remarks='Very disciplined',
            confidential_notes='Top secret staff note',
        )
        summary_after_staff = calculate_student_profile_completion(self.student_profile)
        self.assertEqual(summary_initial['percentage'], summary_after_staff['percentage'])

    def test_06_staff_mentoring_edit_and_student_readonly_confidential_isolation(self):
        # Assigned mentor updates mentoring summary, academic record, and meeting log
        self.client.login(username='mentor_leena', password='Password@123')
        url = f'/staff/mentor/students/{self.student_profile.pk}/'

        self.client.post(url, {
            'mentoring_action': 'save_mentoring',
            'allotment_date': '2026-08-01',
            'overall_progress': MentoringRecord.ProgressChoice.GOOD,
            'behaviour_discipline': MentoringRecord.BehaviourChoice.EXCELLENT,
            'referred_to': MentoringRecord.ReferredToChoice.PLACEMENT_CELL,
            'mentor_remarks': 'Keep practicing DSA problems.',
            'confidential_notes': 'INTERNAL CONFIDENTIAL STAFF OBSERVATION ONLY',
            'mentor_signature_name': 'Prof. Leena Patil',
            'mentor_signed_at': '2026-11-21',
        }, follow=True)

        self.client.post(url, {
            'mentoring_action': 'add_academic',
            'semester': 'Semester I',
            'sgpa': '8.75',
            'cgpa': '8.75',
            'backlogs_atkt': '0',
            'attendance_percentage': '90.00',
            'remarks': 'Distinction',
        }, follow=True)

        self.client.post(url, {
            'mentoring_action': 'add_meeting',
            'meeting_date': '2026-11-21',
            'meeting_mode': MentoringMeetingLog.Mode.IN_PERSON,
            'topics_discussed': 'Reviewed semester I goals and attendance.',
            'action_plan': 'Complete Django capstone.',
            'mentee_signature': 'Arpit',
            'mentor_signature': 'Prof. Leena Patil',
        }, follow=True)

        # Student sees public mentoring details, performance, and meeting logs, but NEVER confidential_notes
        self.client.logout()
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        profile_resp = self.client.get('/students/profile/')
        self.assertEqual(profile_resp.status_code, 200)
        self.assertContains(profile_resp, 'Keep practicing DSA problems.')
        self.assertContains(profile_resp, '8.75')
        self.assertContains(profile_resp, 'Reviewed semester I goals and attendance.')
        self.assertNotContains(profile_resp, 'INTERNAL CONFIDENTIAL STAFF OBSERVATION ONLY')

        # Student can sign Mentee Declaration
        self.client.post('/students/profile/', {'action': 'sign_declaration'}, follow=True)
        rec = MentoringRecord.objects.get(student=self.student_profile)
        self.assertTrue(rec.student_declaration)
        self.assertEqual(rec.student_signature_name, 'Arpit Bavankule')

    def test_07_admin_student_and_staff_management_search_filters_edit(self):
        self.client.login(username='admin_root', password='Password@123')

        # Superuser sees all departments in Student directory
        list_resp = self.client.get('/staff/hod/students/')
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, '263101')
        self.assertContains(list_resp, '263202')

        # Search by PRN / email
        search_resp = self.client.get('/staff/hod/students/?q=priya@asmedu.org')
        self.assertContains(search_resp, '<code>263202</code>', html=True)
        self.assertNotContains(search_resp, '<code>263101</code>', html=True)

        # Filter by Academic Year
        yr_resp = self.client.get('/staff/hod/students/?academic_year=1st%20Year')
        self.assertContains(yr_resp, '<code>263101</code>', html=True)
        self.assertNotContains(yr_resp, '<code>263202</code>', html=True)

        # Admin edits student profile
        edit_resp = self.client.post(f'/staff/hod/students/{self.student_profile.pk}/edit/', {
            'full_name': 'Arpit B',
            'email': 'arpit.updated@asmedu.org',
            'roll_number': '263101',
            'department': self.dept_mca.pk,
            'academic_year': '2nd Year',
            'semester': 'Semester III',
            'mca_year': StudentProfile.MCAYear.SECOND,
            'section': 'B',
            'batch': '2026-2028',
            'whatsapp_number': '9876543219',
            'mentor': self.mentor_user.pk,
            'class_teacher': self.teacher_user.pk,
        }, follow=True)
        self.assertEqual(edit_resp.status_code, 200)
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.academic_year, '2nd Year')
        self.assertEqual(self.student_profile.section, 'B')
        self.assertEqual(self.student_profile.user.email, 'arpit.updated@asmedu.org')

        # Admin Staff directory & Edit
        staff_list = self.client.get('/staff/hod/staff/?q=MCA-FAC-02')
        self.assertEqual(staff_list.status_code, 200)
        self.assertContains(staff_list, 'Prof. Leena Patil')
        self.assertContains(staff_list, 'MCA-FAC-02')

        staff_edit = self.client.post(f'/staff/hod/staff/{self.mentor_user.pk}/edit/', {
            'full_name': 'Dr. Leena Patil',
            'email': 'leenapatil@asmedu.org',
            'role': User.Role.MENTOR,
            'staff_id': 'MCA-FAC-02',
            'department': self.dept_mca.pk,
            'designation': 'Associate Professor',
            'mobile_number': '8308829228',
        }, follow=True)
        self.assertEqual(staff_edit.status_code, 200)
        self.mentor_staff_profile.refresh_from_db()
        self.assertEqual(self.mentor_staff_profile.designation, 'Associate Professor')
        self.assertEqual(self.mentor_staff_profile.mobile_number, '8308829228')

    def test_08_deactivate_restore_and_retention_safe_delete_with_protections(self):
        # Create historical leave application & approval linked to student & mentor
        today = datetime.date.today()
        leave = LeaveApplication.objects.create(
            student=self.student_profile,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today + datetime.timedelta(days=1),
            to_date=today + datetime.timedelta(days=2),
            reason='Family event',
            status=LeaveApplication.Status.PENDING_TEACHER,
        )
        Approval.objects.create(
            application=leave,
            level=Approval.Level.MENTOR,
            authority=self.mentor_user,
            decision=Approval.Decision.APPROVED,
            remark='Approved cleanly',
        )

        # Authorization boundary: Student & Mentor CANNOT access admin lifecycle routes
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        self.assertEqual(
            self.client.get(f'/staff/hod/students/{self.other_student_profile.pk}/lifecycle/deactivate/').status_code,
            403,
        )
        self.client.logout()
        self.client.login(username='mentor_leena', password='Password@123')
        self.assertEqual(
            self.client.get(f'/staff/hod/students/{self.student_profile.pk}/lifecycle/delete/').status_code,
            403,
        )
        self.client.logout()

        # Login as superuser for lifecycle testing
        self.client.login(username='admin_root', password='Password@123')

        # 1. Soft Deactivate student -> blocks login while retaining all records
        self.client.post(f'/staff/hod/students/{self.student_profile.pk}/lifecycle/deactivate/', {
            'reason': 'Temporary leave of absence',
        }, follow=True)
        self.student_user.refresh_from_db()
        self.assertFalse(self.student_user.is_active)
        self.assertFalse(self.student_user.is_deleted)
        self.assertTrue(LeaveApplication.objects.filter(pk=leave.pk).exists())

        # Deactivated user cannot log in
        other_client = self.client_class()
        login_attempt = other_client.post('/accounts/login/', {
            'username': 'arpit@asmedu.org',
            'password': 'Password@123',
        })
        self.assertEqual(login_attempt.status_code, 200)
        self.assertContains(login_attempt, 'inactive')

        # 2. Restore student -> login works again
        self.client.post(f'/staff/hod/students/{self.student_profile.pk}/lifecycle/restore/', {
            'reason': 'Rejoined classes',
        }, follow=True)
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.is_active)

        # 3. Retention-compliant Permanent Delete / Anonymize student & mentor
        self.client.post(f'/staff/hod/students/{self.student_profile.pk}/lifecycle/delete/', {
            'reason': 'Graduated / withdrawn retention policy',
            'confirm_phrase': 'DELETE',
        }, follow=True)
        self.student_user.refresh_from_db()
        self.student_profile.refresh_from_db()
        self.assertTrue(self.student_user.is_deleted)
        self.assertFalse(self.student_user.is_active)
        self.assertEqual(self.student_user.first_name, 'Removed')
        self.assertIn('@anonymized.invalid', self.student_user.email)
        # Historical leave, attendance, and approvals MUST still exist!
        self.assertTrue(LeaveApplication.objects.filter(pk=leave.pk).exists())
        self.assertTrue(Approval.objects.filter(application=leave).exists())
        self.assertTrue(AttendanceRecord.objects.filter(student=self.student_profile).exists())

        # Audit log recorded all 3 actions
        audits = AccountLifecycleAudit.objects.filter(target_user=self.student_user)
        self.assertEqual(audits.count(), 3)
        self.assertEqual(audits.first().action, AccountLifecycleAudit.Action.PERMANENT_DELETE)
        self.assertEqual(audits.first().dependent_records_snapshot['leave_applications'], 1)

        # Deleted user cannot log in even with old email
        del_login = other_client.post('/accounts/login/', {
            'username': 'arpit@asmedu.org',
            'password': 'Password@123',
        })
        self.assertEqual(del_login.status_code, 200)

        # 4. Self-protection & last-superuser protection
        with self.assertRaises(ValidationError):
            deactivate_user_account(self.superuser, self.superuser, reason='Self')
        with self.assertRaises(ValidationError):
            permanently_delete_or_anonymize_account(self.superuser, self.superuser, reason='Self')
        with self.assertRaises(PermissionDenied):
            deactivate_user_account(self.hod_user, self.superuser, reason='Unauthorized')
        # Restoring an anonymized user is blocked
        with self.assertRaises(ValidationError):
            restore_user_account(self.superuser, self.student_user, reason='Invalid restore')

    def test_09_staff_own_profile_edit_and_photo_upload_layout(self):
        # Authenticated student hitting /accounts/profile/ delegates to /students/profile/
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        stu_redir = self.client.get('/accounts/profile/')
        self.assertEqual(stu_redir.status_code, 302)
        self.assertIn('/students/profile/', stu_redir['Location'])
        self.client.logout()

        # Staff member views & edits own profile with passport photo upload
        self.client.login(username='mentor_leena', password='Password@123')
        edit_page = self.client.get('/accounts/profile/?edit=1')
        self.assertEqual(edit_page.status_code, 200)
        self.assertContains(edit_page, 'Profile Photograph Upload')
        self.assertContains(edit_page, 'profile-photo-panel')

        staff_img = SimpleUploadedFile('mentor.png', _make_test_image_bytes('PNG'), content_type='image/png')
        save_resp = self.client.post('/accounts/profile/?edit=1', {
            'full_name': 'Prof. Leena Patil',
            'designation': 'Senior Assistant Professor',
            'mobile_number': '8308829229',
            'profile_photo': staff_img,
        }, follow=True)
        self.assertEqual(save_resp.status_code, 200)
        self.assertContains(save_resp, 'Senior Assistant Professor')
        self.assertContains(save_resp, 'kv-box-grid')

        self.mentor_staff_profile.refresh_from_db()
        self.assertTrue(bool(self.mentor_staff_profile.profile_photo.name))
        photo_resp = self.client.get(f'/staff/photo/{self.mentor_staff_profile.pk}/')
        self.assertEqual(photo_resp.status_code, 200)
        photo_resp.close()

    def test_10_student_profile_print_view_and_mca_cohort_year(self):
        # Create confidential mentoring note to confirm print sheet strictly hides it
        MentoringRecord.objects.create(
            student=self.student_profile,
            overall_progress=MentoringRecord.ProgressChoice.GOOD,
            mentor_remarks='Maintain attendance above 85%.',
            confidential_notes='SECRET PRINT TEST DO NOT EXPOSE',
        )

        # Unauthenticated & mentor access to student print URL blocked
        self.assertEqual(self.client.get('/students/profile/print/').status_code, 302)
        self.client.login(username='mentor_leena', password='Password@123')
        self.assertEqual(self.client.get('/students/profile/print/').status_code, 403)
        self.client.logout()

        # Student sees 2026-2028 Student by default in Section G and can switch to 2025-2027
        self.client.login(username='arpit@asmedu.org', password='Password@123')
        view_resp = self.client.get('/students/profile/')
        self.assertEqual(view_resp.status_code, 200)
        self.assertContains(view_resp, '2026-2028 Student')
        self.assertContains(view_resp, '/students/profile/print/')

        # Update Section G cohort year to 2025-2027
        self.client.post('/students/profile/?edit=1', {
            'full_name': 'Arpit Bavankule',
            'whatsapp_number': '9876543210',
            'academic_year': '2nd Year',
            'semester': 'Semester III',
            'mca_year': '2025-2027',
        }, follow=True)
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.mca_year, '2025-2027')
        self.assertEqual(self.student_profile.batch, '2025-2027')

        # Printable form displays official ASM letterhead & saved student details
        print_resp = self.client.get('/students/profile/print/')
        self.assertEqual(print_resp.status_code, 200)
        self.assertContains(print_resp, 'Audyogik Shikshan Mandal')
        self.assertContains(print_resp, 'INSTITUTE OF BUSINESS MANAGEMENT')
        self.assertContains(print_resp, 'Chinchwad')
        self.assertContains(print_resp, 'Approved by AICTE, New Delhi')
        self.assertContains(print_resp, '2025-2027 Student')
        self.assertContains(print_resp, 'Maintain attendance above 85%.')
        self.assertNotContains(print_resp, 'SECRET PRINT TEST DO NOT EXPOSE')
