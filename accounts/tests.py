"""
accounts/tests.py
=================
Tests for the accounts app: models, forms, views, and decorators.

Uses Django's test framework with an in-memory SQLite database
so that tests run without requiring a live MySQL server.
"""

from unittest.mock import patch
from django.test import TestCase, RequestFactory, override_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password

from .decorators import role_required
from .forms import LoginForm, StudentRegistrationForm
from .models import Department, EmailOTP, StudentProfile, StaffProfile

User = get_user_model()


# We use SQLite for tests so they run in the sandbox without MySQL
TEST_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}


@override_settings(DATABASES=TEST_DATABASES)
class UserModelTests(TestCase):
    """Tests for the custom User model."""

    def test_create_user_default_role(self):
        """New users should default to STUDENT role."""
        user = User.objects.create_user(username='testuser', password='testpass123')
        self.assertEqual(user.role, User.Role.STUDENT)

    def test_role_properties(self):
        """Role convenience properties should return correct booleans."""
        student = User(role=User.Role.STUDENT)
        self.assertTrue(student.is_student)
        self.assertFalse(student.is_mentor)

        mentor = User(role=User.Role.MENTOR)
        self.assertTrue(mentor.is_mentor)
        self.assertFalse(mentor.is_student)

        ct = User(role=User.Role.CLASS_TEACHER)
        self.assertTrue(ct.is_class_teacher)

        hod = User(role=User.Role.HOD)
        self.assertTrue(hod.is_hod)

    def test_str_representation(self):
        """__str__ should include name and role."""
        user = User(username='john', first_name='John', last_name='Doe', role=User.Role.STUDENT)
        self.assertIn('John Doe', str(user))
        self.assertIn('Student', str(user))


@override_settings(DATABASES=TEST_DATABASES)
class DepartmentModelTests(TestCase):
    """Tests for the Department model."""

    def test_create_department(self):
        dept = Department.objects.create(name='Computer Science', code='CSE')
        self.assertEqual(str(dept), 'Computer Science (CSE)')

    def test_unique_code(self):
        """Department codes must be unique."""
        Department.objects.create(name='Computer Science', code='CSE')
        with self.assertRaises(Exception):
            Department.objects.create(name='Computer Science 2', code='CSE')


@override_settings(DATABASES=TEST_DATABASES)
class StudentProfileTests(TestCase):
    """Tests for the StudentProfile model."""

    def setUp(self):
        self.dept = Department.objects.create(name='Computer Science', code='CSE')
        self.student_user = User.objects.create_user(
            username='student1', password='pass123456',
            first_name='Test', last_name='Student',
            role=User.Role.STUDENT,
        )
        self.mentor = User.objects.create_user(
            username='mentor1', password='pass123456',
            role=User.Role.MENTOR,
        )
        self.ct = User.objects.create_user(
            username='ct1', password='pass123456',
            role=User.Role.CLASS_TEACHER,
        )

    def test_create_student_profile(self):
        profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2023-2027',
            section='A',
            roll_number='CSE001',
            whatsapp_number='9876543210',
            mentor=self.mentor,
            class_teacher=self.ct,
        )
        self.assertEqual(profile.user, self.student_user)
        self.assertIn('CSE001', str(profile))

    def test_unique_roll_number(self):
        """Roll numbers must be unique."""
        StudentProfile.objects.create(
            user=self.student_user, department=self.dept,
            batch='2023-2027', section='A', roll_number='CSE001',
            whatsapp_number='9876543210',
        )
        user2 = User.objects.create_user(username='student2', password='pass123456', role=User.Role.STUDENT)
        with self.assertRaises(Exception):
            StudentProfile.objects.create(
                user=user2, department=self.dept,
                batch='2023-2027', section='A', roll_number='CSE001',
                whatsapp_number='9876543211',
            )


@override_settings(DATABASES=TEST_DATABASES)
class StaffProfileTests(TestCase):
    """Tests for the StaffProfile model."""

    def test_create_staff_profile(self):
        dept = Department.objects.create(name='Electronics', code='ECE')
        mentor_user = User.objects.create_user(
            username='mentor2', password='pass123456',
            first_name='Staff', last_name='Member',
            role=User.Role.MENTOR,
        )
        profile = StaffProfile.objects.create(
            user=mentor_user, department=dept,
            designation='Assistant Professor',
        )
        self.assertIn('ECE', str(profile))


@override_settings(DATABASES=TEST_DATABASES)
class DecoratorTests(TestCase):
    """Tests for role_required decorator."""

    def setUp(self):
        self.factory = RequestFactory()
        self.student = User.objects.create_user(
            username='dec_student', password='pass123456',
            role=User.Role.STUDENT,
        )
        self.mentor = User.objects.create_user(
            username='dec_mentor', password='pass123456',
            role=User.Role.MENTOR,
        )

    def test_allowed_role(self):
        """Users with an allowed role should pass through."""
        @role_required(User.Role.STUDENT)
        def view(request):
            from django.http import HttpResponse
            return HttpResponse('OK')

        request = self.factory.get('/test/')
        request.user = self.student
        response = view(request)
        self.assertEqual(response.status_code, 200)

    def test_disallowed_role(self):
        """Users with a disallowed role should get 403."""
        @role_required(User.Role.HOD)
        def view(request):
            from django.http import HttpResponse
            return HttpResponse('OK')

        request = self.factory.get('/test/')
        request.user = self.student
        response = view(request)
        self.assertEqual(response.status_code, 403)


@override_settings(DATABASES=TEST_DATABASES)
class LoginFormTests(TestCase):
    """Tests for the LoginForm."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='loginuser', password='securepass123',
        )

    def test_valid_login(self):
        form = LoginForm(data={'username': 'loginuser', 'password': 'securepass123'})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['user'], self.user)

    def test_invalid_password(self):
        form = LoginForm(data={'username': 'loginuser', 'password': 'wrongpass'})
        self.assertFalse(form.is_valid())

    def test_nonexistent_user(self):
        form = LoginForm(data={'username': 'nobody', 'password': 'pass123'})
        self.assertFalse(form.is_valid())


@override_settings(DATABASES=TEST_DATABASES)
class AuthenticationAndRoleTests(TestCase):
    """
    Comprehensive tests for the LeaveEase Authentication Module:
    1. Student login & registration (role=STUDENT hardcoded, password hashed).
    2. Mentor login & dashboard redirection.
    3. Class Teacher login & dashboard redirection.
    4. HOD login & dashboard redirection.
    5. Logout functionality.
    6. Role-based access control & unauthorized dashboard blocking (403).
    7. Inactive user blocking.
    8. Staff registration restricted strictly to HOD.
    """

    def setUp(self):
        self.dept = Department.objects.create(name='Master of Computer Applications', code='MCA')

        # 1. HOD User
        self.hod_user = User.objects.create_user(
            username='hod_user',
            password='Password@123',
            email='hod@leaveease.edu',
            role=User.Role.HOD,
            first_name='Head',
            last_name='Department',
            is_staff=True,
        )
        self.hod_profile = StaffProfile.objects.create(
            user=self.hod_user,
            department=self.dept,
            designation='Professor & HOD',
            staff_id='MCA-HOD-01',
        )

        # 2. Class Teacher User
        self.teacher_user = User.objects.create_user(
            username='teacher_user',
            password='Password@123',
            email='teacher@leaveease.edu',
            role=User.Role.CLASS_TEACHER,
            first_name='Prof. Shivani',
            last_name='Dhabadge',
            is_staff=True,
        )
        self.teacher_profile = StaffProfile.objects.create(
            user=self.teacher_user,
            department=self.dept,
            designation='Assistant Professor & Class Teacher',
            staff_id='MCA-CT-01',
        )

        # 3. Mentor User
        self.mentor_user = User.objects.create_user(
            username='mentor_user',
            password='Password@123',
            email='mentor@leaveease.edu',
            role=User.Role.MENTOR,
            first_name='Prof. Mrunali',
            last_name='Koli',
            is_staff=True,
        )
        self.mentor_profile = StaffProfile.objects.create(
            user=self.mentor_user,
            department=self.dept,
            designation='Assistant Professor & Mentor',
            staff_id='MCA-MEN-01',
        )

        # 4. Student User
        self.student_user = User.objects.create_user(
            username='student_user',
            password='Password@123',
            email='student@leaveease.edu',
            role=User.Role.STUDENT,
            first_name='Tanishka',
            last_name='Admuthe',
        )
        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            department=self.dept,
            batch='2026-2028',
            section='A',
            roll_number='263101',
            whatsapp_number='+918788843080',
            mentor=self.mentor_user,
            class_teacher=self.teacher_user,
        )

    # --- 1. Login Tests for All Four Roles ---

    def test_student_login_and_redirect(self):
        """Student login redirects to student dashboard."""
        response = self.client.post('/accounts/login/', {
            'username': 'student_user',
            'password': 'Password@123',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'students/dashboard_overview.html')
        self.assertTrue(response.context['user'].is_authenticated)
        self.assertEqual(response.context['user'].role, User.Role.STUDENT)

    def test_mentor_login_and_redirect(self):
        """Mentor login redirects to mentor dashboard."""
        response = self.client.post('/accounts/login/', {
            'username': 'mentor_user',
            'password': 'Password@123',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'staff/mentor/overview.html')
        self.assertEqual(response.context['user'].role, User.Role.MENTOR)

    def test_class_teacher_login_and_redirect(self):
        """Class Teacher login redirects to class teacher dashboard."""
        response = self.client.post('/accounts/login/', {
            'username': 'teacher_user',
            'password': 'Password@123',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'staff/teacher/overview.html')
        self.assertEqual(response.context['user'].role, User.Role.CLASS_TEACHER)

    def test_hod_login_and_redirect(self):
        """HOD login redirects to HOD dashboard."""
        response = self.client.post('/accounts/login/', {
            'username': 'hod_user',
            'password': 'Password@123',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'staff/hod/overview.html')
        self.assertEqual(response.context['user'].role, User.Role.HOD)

    # --- 2. Public Student Registration ---

    @patch('accounts.services.brevo_email.urllib.request.urlopen')
    def test_public_registration_creates_student_only(self, mock_urlopen):
        """Public registration defers DB User creation until OTP verification, then creates STUDENT only."""
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
        post_data = {
            'full_name': 'New Student',
            'email': 'newstudent@leaveease.edu',
            'department': self.dept.id,
            'academic_year': '1st Year',
            'batch': '2026-2028',
            'section': 'A',
            'roll_number': '263199',
            'whatsapp_number': '9988776655',
            'terms_accepted': 'on',
            'mentor': self.mentor_user.id,
            'class_teacher': self.teacher_user.id,
            'role': 'HOD',  # Attempted privilege escalation
        }
        response = self.client.post('/accounts/register/', post_data, follow=True)
        self.assertEqual(response.status_code, 200)
        # No DB user entry before OTP authentication
        self.assertFalse(User.objects.filter(email='newstudent@leaveease.edu').exists())

        otp_rec = EmailOTP.objects.get(email='newstudent@leaveease.edu', is_used=False)
        raw_otp = '554433'
        otp_rec.otp_hash = make_password(raw_otp)
        otp_rec.save(update_fields=['otp_hash'])

        verify_resp = self.client.post(
            '/accounts/check-email/?email=newstudent@leaveease.edu',
            {'email': 'newstudent@leaveease.edu', 'otp': raw_otp},
        )
        self.assertEqual(verify_resp.status_code, 302)

        created_user = User.objects.get(email='newstudent@leaveease.edu')
        # Role must be strictly STUDENT despite attempted tampering
        self.assertEqual(created_user.role, User.Role.STUDENT)
        self.assertTrue(created_user.is_active)
        self.assertFalse(created_user.is_password_set)
        self.assertFalse(created_user.is_staff)
        self.assertFalse(created_user.is_superuser)
        self.assertEqual(created_user.student_profile.mentor, self.mentor_user)
        self.assertEqual(created_user.student_profile.class_teacher, self.teacher_user)
        # StudentProfile and AttendanceRecord created
        self.assertTrue(hasattr(created_user, 'student_profile'))
        self.assertTrue(hasattr(created_user.student_profile, 'attendance_record'))

    def test_student_registration_form_initial_and_choices(self):
        """Student registration form pre-selects MCA and provides Section choices."""
        response = self.client.get('/accounts/register/student/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Master of Computer Applications (MCA)')
        self.assertContains(response, '2026-2028')
        self.assertContains(response, '<option value="A"')

    # --- 3. Logout Functionality ---

    def test_logout_redirects_and_clears_session(self):
        """Logging out clears session and redirects to login."""
        self.client.login(username='student_user', password='Password@123')
        response = self.client.get('/accounts/logout/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/login.html')
        self.assertFalse(response.context['user'].is_authenticated)

    # --- 4. Protection of Authenticated Routes ---

    def test_unauthenticated_access_redirects_to_login(self):
        """Protected pages redirect unauthenticated requests to login."""
        urls = [
            '/accounts/dashboard/',
            '/accounts/dashboard/student/',
            '/accounts/dashboard/mentor/',
            '/accounts/dashboard/teacher/',
            '/accounts/dashboard/hod/',
            '/accounts/profile/',
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn('/accounts/login/', response['Location'])

    # --- 5. Preventing Unauthorized Dashboard Access (403 Forbidden) ---

    def test_student_cannot_access_staff_dashboards(self):
        """Student receives 403 Forbidden when trying to access staff or HOD dashboards."""
        self.client.login(username='student_user', password='Password@123')
        forbidden_urls = [
            '/accounts/dashboard/mentor/',
            '/accounts/dashboard/teacher/',
            '/accounts/dashboard/hod/',
        ]
        for url in forbidden_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    def test_mentor_cannot_access_unauthorized_dashboards(self):
        """Mentor cannot access Student or HOD dashboard."""
        self.client.login(username='mentor_user', password='Password@123')
        forbidden_urls = [
            '/accounts/dashboard/student/',
            '/accounts/dashboard/teacher/',
            '/accounts/dashboard/hod/',
        ]
        for url in forbidden_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    def test_class_teacher_cannot_access_hod_dashboard(self):
        """Class teacher cannot access HOD dashboard."""
        self.client.login(username='teacher_user', password='Password@123')
        forbidden_urls = [
            '/accounts/dashboard/student/',
            '/accounts/dashboard/hod/',
        ]
        for url in forbidden_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    @patch('accounts.services.brevo_email.urllib.request.urlopen')
    def test_public_staff_registration_requires_admin_approval(self, mock_urlopen):
        """Public staff registration creates a pending request and never activates a staff account directly."""
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
        response_post = self.client.post('/accounts/register/staff/', {
            'full_name': 'Prof. Applicant',
            'official_email': 'applicant@asmedu.org',
            'employee_id': 'APP-01',
            'requested_role': 'MENTOR',
            'department': self.dept.id,
            'terms_accepted': 'on',
        })
        self.assertEqual(response_post.status_code, 302)
        self.assertIn('/accounts/register/staff/verify-otp/', response_post['Location'])
        self.assertFalse(User.objects.filter(email='applicant@asmedu.org').exists())

        response_get = self.client.get('/accounts/register/staff/')
        self.assertEqual(response_get.status_code, 200)
        self.assertContains(response_get, 'Create Your Staff Account')

    def test_login_page_has_student_registration_link(self):
        """Login page offers links for Student registration."""
        response = self.client.get('/accounts/login/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Student Registration')

    @patch('accounts.services.brevo_email.urllib.request.urlopen')
    def test_hod_can_provision_staff_account(self, mock_urlopen):
        """HOD can provision staff accounts through administrative interface."""
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
        self.client.login(username='hod_user', password='Password@123')
        post_data = {
            'full_name': 'Prof. Mrunali Koli',
            'email': 'mrunali.koli@asmedu.org',
            'staff_id': 'MCA-FAC-04',
            'role': User.Role.MENTOR,
            'department': self.dept.id,
            'designation': 'Assistant Professor',
            'mobile_number': '9876543210',
        }
        response = self.client.post('/accounts/register/staff/', post_data, follow=True)
        self.assertEqual(response.status_code, 200)

        created_user = User.objects.get(email='mrunali.koli@asmedu.org')
        self.assertEqual(created_user.role, User.Role.MENTOR)
        self.assertEqual(created_user.first_name, 'Prof.')
        self.assertFalse(created_user.is_password_set)
        self.assertFalse(created_user.has_usable_password())
        self.assertEqual(created_user.staff_profile.staff_id, 'MCA-FAC-04')

    # --- 6. Inactive User Access Prevention ---

    def test_inactive_user_cannot_login(self):
        """Inactive accounts cannot authenticate."""
        self.student_user.is_active = False
        self.student_user.save()

        response = self.client.post('/accounts/login/', {
            'username': 'student_user',
            'password': 'Password@123',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], None, 'This account is inactive.')

    def test_inactive_session_blocked(self):
        """An active session that gets marked inactive is barred from dashboards."""
        self.client.login(username='student_user', password='Password@123')
        self.student_user.is_active = False
        self.student_user.save()

        response = self.client.get('/accounts/dashboard/student/')
        # Inactive user cannot authenticate; redirected to login
        self.assertIn(response.status_code, [302, 403])
        if response.status_code == 302:
            self.assertIn('/accounts/login/', response['Location'])

