"""
accounts/tests_otp_auth.py
==========================
Comprehensive Automated Test Suite for Brevo Email OTP Authentication in LeaveEase.
Workflow:
- Login remains standard username + password for existing users.
- Email OTP is exclusively used during Registration.
"""

import datetime
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Department, EmailOTP, User
from accounts.services.otp_service import (
    OTP_EXPIRY_MINUTES,
    RESEND_COOLDOWN_SECONDS,
    create_and_send_otp,
    generate_secure_otp,
    verify_otp,
)
from staff.models import StaffProfile
from students.models import StudentProfile


class EmailOTPAuthenticationTests(TestCase):
    """
    Test suite verifying the full end-to-end security and authentication workflow.
    """

    def setUp(self):
        self.client = Client()

        # Create Department
        self.dept = Department.objects.create(
            name="Master of Computer Applications",
            code="MCA",
        )

        # Create sample faculty accounts (Mentor, Class Teacher, HOD)
        self.hod_user = User.objects.create_user(
            username="hod_user",
            email="hod@asmedu.org",
            password="HodPassword@2026",
            role=User.Role.HOD,
            first_name="Dr. HOD",
            last_name="Faculty",
            is_staff=True,
            is_password_set=True,
        )
        StaffProfile.objects.create(
            user=self.hod_user,
            department=self.dept,
            designation="Professor & HOD",
            staff_id="MCA-HOD-01",
        )

        self.ct_user = User.objects.create_user(
            username="teacher_user",
            email="shivanidhabadge@asmedu.org",
            password="TeacherPassword@2026",
            role=User.Role.CLASS_TEACHER,
            first_name="Prof. Shivani",
            last_name="Dhabadge",
            is_staff=True,
            is_password_set=True,
        )
        StaffProfile.objects.create(
            user=self.ct_user,
            department=self.dept,
            designation="Assistant Professor & Class Teacher",
            staff_id="MCA-FAC-01",
        )

        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mrunalikoli@asmedu.org",
            password="MentorPassword@2026",
            role=User.Role.MENTOR,
            first_name="Prof. Mrunali",
            last_name="Koli",
            is_staff=True,
            is_password_set=True,
        )
        StaffProfile.objects.create(
            user=self.mentor_user,
            department=self.dept,
            designation="Assistant Professor & Mentor",
            staff_id="MCA-FAC-04",
        )

        self.student_email = "student.test@asmedu.org"

    # -----------------------------------------------------------------------
    # TEST 1: Student registers publicly and requests OTP via Brevo
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_01_student_registration_requests_otp_successfully(self, mock_send_email):
        mock_send_email.return_value = (True, "")

        response = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Student Test",
                "email": self.student_email,
                "roll_number": "263501",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "mentor": self.mentor_user.id,
                "class_teacher": self.ct_user.id,
                "whatsapp_number": "9876543210",
                "terms_accepted": "on",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(mock_send_email.called)

        # Verify an EmailOTP was created with valid hash
        otp_record = EmailOTP.objects.filter(email=self.student_email).first()
        self.assertIsNotNone(otp_record)
        self.assertFalse(otp_record.is_used)
        self.assertEqual(otp_record.purpose, EmailOTP.Purpose.REGISTRATION)
        # Verify plaintext OTP is NEVER stored in database
        sent_otp = mock_send_email.call_args[0][1]
        self.assertNotEqual(otp_record.otp_hash, sent_otp)
        self.assertTrue(otp_record.otp_hash.startswith("pbkdf2_sha256$"))

    # -----------------------------------------------------------------------
    # TEST 2: Student enters an incorrect OTP during registration verification
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_02_incorrect_otp_rejected_with_safe_error(self, mock_send_email):
        mock_send_email.return_value = (True, "")
        create_and_send_otp(self.student_email, purpose=EmailOTP.Purpose.REGISTRATION)

        response = self.client.post(
            f"{reverse('accounts:check_email')}?email={self.student_email}",
            {"email": self.student_email, "otp": "000000"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "attempt")
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    # -----------------------------------------------------------------------
    # TEST 3: Student enters an expired OTP
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_03_expired_otp_rejected(self, mock_send_email):
        mock_send_email.return_value = (True, "")
        _, _, otp_record = create_and_send_otp(self.student_email, purpose=EmailOTP.Purpose.REGISTRATION)

        # Force record to be expired
        otp_record.expires_at = timezone.now() - datetime.timedelta(minutes=1)
        otp_record.save(update_fields=["expires_at"])

        sent_otp = mock_send_email.call_args[0][1]
        response = self.client.post(
            f"{reverse('accounts:check_email')}?email={self.student_email}",
            {"email": self.student_email, "otp": sent_otp},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "expired")
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    # -----------------------------------------------------------------------
    # TEST 4: Student enters the correct OTP -> Activates account & redirects to Set Password
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_04_correct_otp_redirects_to_set_password(self, mock_send_email):
        mock_send_email.return_value = (True, "")
        user = User.objects.create_user(
            username=self.student_email,
            email=self.student_email,
            role=User.Role.STUDENT,
            is_active=False,
            is_password_set=False,
        )
        StudentProfile.objects.create(
            user=user,
            department=self.dept,
            roll_number="2026MCA502",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543210",
        )
        create_and_send_otp(self.student_email, purpose=EmailOTP.Purpose.REGISTRATION, user=user)
        sent_otp = mock_send_email.call_args[0][1]

        response = self.client.post(
            f"{reverse('accounts:check_email')}?email={self.student_email}",
            {"email": self.student_email, "otp": sent_otp},
            follow=False,
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:set_password"), response.url)
        user.refresh_from_db()
        self.assertTrue(user.is_active)

    # -----------------------------------------------------------------------
    # TEST 5: Set password requires authentication first
    # -----------------------------------------------------------------------
    def test_05_set_password_blocks_unauthenticated_access(self):
        response = self.client.get(reverse("accounts:set_password"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    # -----------------------------------------------------------------------
    # TEST 6: Password shorter than 12 characters -> Validation error
    # -----------------------------------------------------------------------
    def test_06_password_length_validation(self):
        user = User.objects.create_user(
            username="student_short",
            email="short@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("accounts:set_password"),
            {
                "new_password": "Short1@",
                "confirm_password": "Short1@",
            },
        )
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_password_set)

    # -----------------------------------------------------------------------
    # TEST 7: Password mismatch -> Validation error
    # -----------------------------------------------------------------------
    def test_07_password_mismatch_validation(self):
        user = User.objects.create_user(
            username="student_mismatch",
            email="mismatch@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("accounts:set_password"),
            {
                "new_password": "PasswordA@12345",
                "confirm_password": "PasswordB@67890",
            },
        )
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_password_set)

    # -----------------------------------------------------------------------
    # TEST 8: Successful password setup completes student activation
    # -----------------------------------------------------------------------
    def test_08_successful_password_setup(self):
        user = User.objects.create_user(
            username="student_success",
            email="success@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        StudentProfile.objects.create(
            user=user,
            department=self.dept,
            batch="2026-2028",
            section="A",
            roll_number="261001",
            whatsapp_number="9876543210",
        )
        self.client.force_login(user)
        session = self.client.session
        session["requires_password_update"] = True
        session.save()

        response = self.client.post(
            reverse("accounts:set_password"),
            {
                "new_password": "ValidPassword@2026!",
                "confirm_password": "ValidPassword@2026!",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)

        user.refresh_from_db()
        self.assertTrue(user.is_password_set)
        self.assertTrue(user.check_password("ValidPassword@2026!"))

    # -----------------------------------------------------------------------
    # TEST 9: Standard Login with permanent password works without OTP
    # -----------------------------------------------------------------------
    def test_09_login_with_permanent_password_succeeds_without_otp(self):
        User.objects.create_user(
            username="registered_student",
            email="reg.student@asmedu.org",
            password="PermanentPassword@2026",
            role=User.Role.STUDENT,
            is_password_set=True,
        )

        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "registered_student",
                "password": "PermanentPassword@2026",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.username, "registered_student")

    # -----------------------------------------------------------------------
    # TEST 10: Mentor logs in via standard login -> Mentor Dashboard
    # -----------------------------------------------------------------------
    def test_10_mentor_login_redirects_to_mentor_dashboard(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "mentor_user",
                "password": "MentorPassword@2026",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("/staff/mentor/", response.request["PATH_INFO"])

    # -----------------------------------------------------------------------
    # TEST 11: Class Teacher logs in via standard login -> Class Teacher Dashboard
    # -----------------------------------------------------------------------
    def test_11_class_teacher_login_redirects_to_class_teacher_dashboard(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "teacher_user",
                "password": "TeacherPassword@2026",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("/staff/teacher/", response.request["PATH_INFO"])

    # -----------------------------------------------------------------------
    # TEST 12: HOD logs in via standard login -> HOD Dashboard
    # -----------------------------------------------------------------------
    def test_12_hod_login_redirects_to_hod_dashboard(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "hod_user",
                "password": "HodPassword@2026",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("/staff/hod/", response.request["PATH_INFO"])

    # -----------------------------------------------------------------------
    # TEST 13: Student attempts to access staff dashboard -> 403 Forbidden
    # -----------------------------------------------------------------------
    def test_13_unauthorized_dashboard_access_blocked(self):
        student = User.objects.create_user(
            username="student_user",
            email="student@asmedu.org",
            password="StudentPassword@2026",
            role=User.Role.STUDENT,
        )
        self.client.force_login(student)

        # Attempt to access HOD dashboard
        response = self.client.get(reverse("accounts:hod_dashboard"))
        self.assertEqual(response.status_code, 403)

    # -----------------------------------------------------------------------
    # TEST 14: User attempts to reuse an OTP -> Reuse rejected
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_14_otp_reuse_is_rejected(self, mock_send_email):
        mock_send_email.return_value = (True, "")
        create_and_send_otp(self.student_email, purpose=EmailOTP.Purpose.REGISTRATION)
        sent_otp = mock_send_email.call_args[0][1]

        # First verification succeeds
        is_valid1, _, _ = verify_otp(self.student_email, sent_otp, purpose=EmailOTP.Purpose.REGISTRATION)
        self.assertTrue(is_valid1)

        # Second verification with exact same OTP MUST fail
        is_valid2, msg2, _ = verify_otp(self.student_email, sent_otp, purpose=EmailOTP.Purpose.REGISTRATION)
        self.assertFalse(is_valid2)
        self.assertIn("already been used", msg2.lower())

    # -----------------------------------------------------------------------
    # TEST 15: User repeatedly requests OTPs -> Rate limit and 60-second cooldown enforced
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_15_rate_limiting_and_cooldown_enforced(self, mock_send_email):
        mock_send_email.return_value = (True, "")

        # 1st request succeeds
        success1, _, _ = create_and_send_otp(self.student_email)
        self.assertTrue(success1)

        # Immediate 2nd request rejected by 60s cooldown
        success2, msg2, _ = create_and_send_otp(self.student_email)
        self.assertFalse(success2)
        self.assertIn("wait", msg2.lower())

    # -----------------------------------------------------------------------
    # TEST 16: Brevo API is unavailable -> Safe failure message; account stays inactive
    # -----------------------------------------------------------------------
    @patch("accounts.services.otp_service.send_otp_email")
    def test_16_brevo_failure_handled_gracefully(self, mock_send_email):
        # Simulate Brevo network timeout
        mock_send_email.return_value = (False, "Brevo service connection timed out")

        response = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Unreachable Test",
                "email": "unreachable@asmedu.org",
                "roll_number": "263599",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "mentor": self.mentor_user.id,
                "class_teacher": self.ct_user.id,
                "whatsapp_number": "9876543298",
                "terms_accepted": "on",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "connection timed out")
        # Strictly guarantee NO User or StudentProfile entry is created in DB without OTP verification
        self.assertIsNone(User.objects.filter(email="unreachable@asmedu.org").first())
        self.assertFalse(StudentProfile.objects.filter(roll_number="263599").exists())

    @patch("accounts.services.otp_service.send_otp_email")
    def test_17_check_email_otp_creates_student_only_after_otp_verification(self, mock_send_email):
        mock_send_email.return_value = (True, "")
        email = "checkemail.deferred@asmedu.org"
        reg_resp = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Deferred Student",
                "email": email,
                "roll_number": "263588",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "mentor": self.mentor_user.id,
                "class_teacher": self.ct_user.id,
                "whatsapp_number": "9876543288",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(reg_resp.status_code, 302)
        self.assertFalse(User.objects.filter(email=email).exists())
        self.assertFalse(StudentProfile.objects.filter(roll_number="263588").exists())

        sent_otp = mock_send_email.call_args[0][1]
        verify_resp = self.client.post(
            f"{reverse('accounts:check_email')}?email={email}",
            {"email": email, "otp": sent_otp},
        )
        self.assertEqual(verify_resp.status_code, 302)
        self.assertIn(reverse("accounts:set_password"), verify_resp.url)
        created_user = User.objects.get(email=email)
        self.assertTrue(created_user.is_active)
        self.assertTrue(
            StudentProfile.objects.filter(
                user=created_user,
                roll_number="263588",
                mentor=self.mentor_user,
                class_teacher=self.ct_user,
            ).exists()
        )
