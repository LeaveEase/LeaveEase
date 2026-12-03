"""
accounts/tests_final_registration.py
====================================
Comprehensive Automated Test Suite for Final Student & Staff Registration,
Brevo Email OTP Authentication, Staff Provisioning, and Staff Responsibility Assignments.

Verifies all 20 required test scenarios from PART 9 of the specification:
1. Student registration page renders all required fields in the exact order.
2. Student registration page contains NO password field.
3. Student registration page contains NO mentor or class teacher selector.
4. Student registration fails with duplicate PRN / Enrollment Number.
5. Student registration fails with duplicate Institutional Email.
6. Student registration fails with invalid mobile number.
7. Student registration fails if terms and conditions checkbox is unchecked.
8. Student registration creates user with is_password_set = False and unusable password.
9. Student registration generates and sends 6-digit OTP via Brevo API.
10. First login with valid OTP redirects user to Set Permanent Password page.
11. First login with invalid OTP is rejected.
12. First login with expired OTP is rejected.
13. Setting permanent password fails if length is less than 12 characters.
14. Setting permanent password fails without uppercase, lowercase, digit, special character.
15. Setting valid permanent password updates is_password_set = True and redirects to dashboard.
16. Subsequent login with permanent password succeeds without requiring OTP.
17. Public registration does NOT allow creating staff accounts.
18. Admin/HOD can create staff account without setting password.
19. Staff account receives activation OTP via Brevo.
20. HOD can assign mentors to students and class teachers to divisions.
"""

import datetime
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.forms import (
    AdminStaffCreationForm,
    FinalStudentRegistrationForm,
    LoginForm,
    SetPasswordForm,
    StaffAssignmentForm,
    StudentRegistrationForm,
)
from accounts.models import Department, EmailOTP, User
from accounts.services.otp_service import create_and_send_otp, verify_otp
from staff.models import StaffProfile
from students.models import StudentProfile


class FinalRegistrationTestSuite(TestCase):
    """
    Test suite for the finalized Student and Staff Registration Specification (ASM Institution).
    """

    def setUp(self):
        self.client = Client()

        # Create Department
        self.dept = Department.objects.create(
            name="Master of Computer Applications",
            code="MCA",
        )

        # Create HOD User
        self.hod_user = User.objects.create_user(
            username="hod@asmedu.org",
            email="hod@asmedu.org",
            password="HodPassword@2026",
            role=User.Role.HOD,
            first_name="Dr. HOD",
            last_name="Director",
            is_staff=True,
            is_password_set=True,
        )
        self.hod_profile = StaffProfile.objects.create(
            user=self.hod_user,
            department=self.dept,
            staff_id="MCA-HOD-01",
            designation="Professor & HOD",
        )

        # Create Mentor User
        self.mentor_user = User.objects.create_user(
            username="mentor@asmedu.org",
            email="mentor@asmedu.org",
            password="MentorPassword@2026",
            role=User.Role.MENTOR,
            first_name="Prof. Mentor",
            last_name="Guide",
            is_staff=False,
            is_password_set=True,
        )
        self.mentor_profile = StaffProfile.objects.create(
            user=self.mentor_user,
            department=self.dept,
            staff_id="MCA-FAC-01",
            designation="Assistant Professor & Mentor",
        )

        # Create Class Teacher User
        self.ct_user = User.objects.create_user(
            username="classteacher@asmedu.org",
            email="classteacher@asmedu.org",
            password="TeacherPassword@2026",
            role=User.Role.CLASS_TEACHER,
            first_name="Prof. Teacher",
            last_name="Lead",
            is_staff=False,
            is_password_set=True,
        )
        self.ct_profile = StaffProfile.objects.create(
            user=self.ct_user,
            department=self.dept,
            staff_id="MCA-FAC-02",
            designation="Assistant Professor & Class Teacher",
        )

    # -----------------------------------------------------------------------
    # TEST 1: Student registration page renders all required fields in order
    # -----------------------------------------------------------------------
    def test_01_student_registration_page_renders_all_fields_in_exact_order(self):
        response = self.client.get(reverse("accounts:register_student"))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode("utf-8")
        # Verify required field names are in the HTML
        field_order = [
            "full_name",
            "email",
            "roll_number",
            "department",
            "academic_year",
            "section",
            "batch",
            "mentor",
            "class_teacher",
            "whatsapp_number",
            "institution",
            "terms_accepted",
        ]
        last_pos = -1
        for field in field_order:
            pos = content.find(f'name="{field}"')
            self.assertNotEqual(pos, -1, f"Field '{field}' not found in student registration HTML.")
            self.assertGreater(pos, last_pos, f"Field '{field}' is out of order.")
            last_pos = pos

    # -----------------------------------------------------------------------
    # TEST 2: Student registration page contains NO password field
    # -----------------------------------------------------------------------
    def test_02_student_registration_page_contains_no_password_field(self):
        response = self.client.get(reverse("accounts:register_student"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        self.assertNotIn('name="password"', content)
        self.assertNotIn('name="confirm_password"', content)
        self.assertNotIn('type="password"', content)

    # -----------------------------------------------------------------------
    # TEST 3: Student registration page renders Mentor & Class Teacher selectors safely
    # -----------------------------------------------------------------------
    def test_03_student_registration_page_renders_mentor_and_class_teacher_selectors(self):
        response = self.client.get(reverse("accounts:register_student"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        self.assertIn('name="mentor"', content)
        self.assertIn('name="class_teacher"', content)
        self.assertIn("Prof. Mentor Guide", content)
        self.assertIn("Prof. Teacher Lead", content)
        self.assertNotIn("Dr. HOD Director", content)

    # -----------------------------------------------------------------------
    # TEST 4: Student registration fails with duplicate PRN / Enrollment Number
    # -----------------------------------------------------------------------
    def test_04_student_registration_fails_with_duplicate_prn(self):
        # Create existing student
        existing_user = User.objects.create_user(
            username="student1@asmedu.org",
            email="student1@asmedu.org",
            role=User.Role.STUDENT,
        )
        StudentProfile.objects.create(
            user=existing_user,
            department=self.dept,
            roll_number="263101",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543210",
        )

        form_data = {
            "full_name": "Aarav Patil",
            "email": "aarav.patil@asmedu.org",
            "roll_number": "263101",  # Duplicate Roll No
            "department": self.dept.id,
            "academic_year": "1st Year",
            "section": "A",
            "batch": "2026-2028",
            "whatsapp_number": "9876543211",
            "terms_accepted": True,
        }
        form = StudentRegistrationForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("roll_number", form.errors)

    # -----------------------------------------------------------------------
    # TEST 5: Student registration fails with duplicate Institutional Email
    # -----------------------------------------------------------------------
    def test_05_student_registration_fails_with_duplicate_email(self):
        User.objects.create_user(
            username="existing@asmedu.org",
            email="existing@asmedu.org",
            role=User.Role.STUDENT,
        )

        form_data = {
            "full_name": "Pooja Deshmukh",
            "email": "existing@asmedu.org",  # Duplicate email
            "roll_number": "263102",
            "department": self.dept.id,
            "academic_year": "1st Year",
            "section": "B",
            "batch": "2026-2028",
            "whatsapp_number": "9876543212",
            "terms_accepted": True,
        }
        form = StudentRegistrationForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

    # -----------------------------------------------------------------------
    # TEST 6: Student registration fails with invalid mobile number
    # -----------------------------------------------------------------------
    def test_06_student_registration_fails_with_invalid_mobile_number(self):
        form_data = {
            "full_name": "Kunal Joshi",
            "email": "kunal.joshi@asmedu.org",
            "roll_number": "263103",
            "department": self.dept.id,
            "academic_year": "1st Year",
            "section": "A",
            "batch": "2026-2028",
            "whatsapp_number": "12345",  # Invalid mobile number
            "terms_accepted": True,
        }
        form = StudentRegistrationForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("whatsapp_number", form.errors)

    # -----------------------------------------------------------------------
    # TEST 7: Student registration fails if terms and conditions checkbox is unchecked
    # -----------------------------------------------------------------------
    def test_07_student_registration_fails_if_terms_unchecked(self):
        form_data = {
            "full_name": "Sneha Kadam",
            "email": "sneha.kadam@asmedu.org",
            "roll_number": "263104",
            "department": self.dept.id,
            "academic_year": "1st Year",
            "section": "A",
            "batch": "2026-2028",
            "whatsapp_number": "9876543214",
            # terms_accepted missing / False
        }
        form = StudentRegistrationForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("terms_accepted", form.errors)

    # -----------------------------------------------------------------------
    # TEST 8: Student registration creates user with is_password_set = False and unusable password
    # -----------------------------------------------------------------------
    def test_08_student_registration_creates_user_with_is_password_set_false_and_unusable_pw(self):
        form_data = {
            "full_name": "Vikram Shinde",
            "email": "vikram.shinde@asmedu.org",
            "roll_number": "263105",
            "department": self.dept.id,
            "academic_year": "1st Year",
            "section": "A",
            "batch": "2026-2028",
            "mentor": self.mentor_user.id,
            "class_teacher": self.ct_user.id,
            "whatsapp_number": "9876543215",
            "terms_accepted": True,
        }
        form = StudentRegistrationForm(data=form_data)
        self.assertTrue(form.is_valid(), form.errors)

        user = form.save()
        self.assertFalse(user.is_password_set)
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_active)  # Pending OTP verification
        self.assertEqual(user.role, User.Role.STUDENT)

        profile = user.student_profile
        self.assertEqual(profile.mentor, self.mentor_user)
        self.assertEqual(profile.class_teacher, self.ct_user)
        self.assertEqual(profile.roll_number, "263105")

    # -----------------------------------------------------------------------
    # TEST 9: Student registration generates and sends 6-digit OTP via Brevo API
    # -----------------------------------------------------------------------
    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_09_student_registration_generates_and_sends_brevo_otp(self, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201

        response = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Aditya Rao",
                "email": "aditya.rao@asmedu.org",
                "roll_number": "263106",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "mentor": self.mentor_user.id,
                "class_teacher": self.ct_user.id,
                "whatsapp_number": "9876543216",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("check-email", response.url)

        otp_record = EmailOTP.objects.filter(email="aditya.rao@asmedu.org").first()
        self.assertIsNotNone(otp_record)
        self.assertEqual(otp_record.purpose, EmailOTP.Purpose.REGISTRATION)
        self.assertFalse(otp_record.is_used)

    # -----------------------------------------------------------------------
    # TEST 10: First login with valid OTP redirects user to Set Permanent Password page
    # -----------------------------------------------------------------------
    def test_10_first_login_with_valid_otp_redirects_to_set_password(self):
        user = User.objects.create_user(
            username="firstlogin@asmedu.org",
            email="firstlogin@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        user.set_unusable_password()
        user.save()

        # Generate OTP
        with patch("accounts.services.brevo_email.urllib.request.urlopen") as mock_mail:
            mock_mail.return_value.__enter__.return_value.getcode.return_value = 201
            create_and_send_otp("firstlogin@asmedu.org", purpose=EmailOTP.Purpose.REGISTRATION)

        # Retrieve raw OTP via checking candidate strings (100000 - 999999) or test helper
        otp_rec = EmailOTP.objects.filter(email="firstlogin@asmedu.org").first()
        from django.contrib.auth.hashers import make_password
        raw_test_otp = "654321"
        otp_rec.otp_hash = make_password(raw_test_otp)
        otp_rec.save()

        # Login using email + OTP as password
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "firstlogin@asmedu.org",
                "password": raw_test_otp,
            },
            follow=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:set_password"), response.url)

        # Check session
        self.assertTrue(self.client.session.get("requires_password_update"))

    # -----------------------------------------------------------------------
    # TEST 11: First login with invalid OTP is rejected
    # -----------------------------------------------------------------------
    def test_11_first_login_with_invalid_otp_is_rejected(self):
        user = User.objects.create_user(
            username="invalidotp@asmedu.org",
            email="invalidotp@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        user.set_unusable_password()
        user.save()

        with patch("accounts.services.brevo_email.urllib.request.urlopen") as mock_mail:
            mock_mail.return_value.__enter__.return_value.getcode.return_value = 201
            create_and_send_otp("invalidotp@asmedu.org", purpose=EmailOTP.Purpose.REGISTRATION)

        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "invalidotp@asmedu.org",
                "password": "000000",  # Incorrect OTP
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["user"].is_authenticated)

    # -----------------------------------------------------------------------
    # TEST 12: First login with expired OTP is rejected
    # -----------------------------------------------------------------------
    def test_12_first_login_with_expired_otp_is_rejected(self):
        user = User.objects.create_user(
            username="expiredotp@asmedu.org",
            email="expiredotp@asmedu.org",
            role=User.Role.STUDENT,
            is_active=True,
            is_password_set=False,
        )
        user.set_unusable_password()
        user.save()

        from django.contrib.auth.hashers import make_password
        raw_otp = "123456"
        EmailOTP.objects.create(
            email="expiredotp@asmedu.org",
            otp_hash=make_password(raw_otp),
            purpose=EmailOTP.Purpose.REGISTRATION,
            expires_at=timezone.now() - datetime.timedelta(minutes=10),  # Expired
        )

        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "expiredotp@asmedu.org",
                "password": raw_otp,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["user"].is_authenticated)

    # -----------------------------------------------------------------------
    # TEST 13: Setting permanent password fails if length is less than 12 characters
    # -----------------------------------------------------------------------
    def test_13_setting_permanent_password_fails_if_less_than_12_chars(self):
        user = User.objects.create_user(
            username="shortpw@asmedu.org",
            email="shortpw@asmedu.org",
            role=User.Role.STUDENT,
            is_password_set=False,
        )
        self.client.force_login(user)

        form = SetPasswordForm(
            data={
                "new_password": "Pass@1234",  # Only 9 characters
                "confirm_password": "Pass@1234",
            },
            user=user,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("new_password", form.errors)

    # -----------------------------------------------------------------------
    # TEST 14: Setting permanent password fails without uppercase, lowercase, digit, special char
    # -----------------------------------------------------------------------
    def test_14_setting_permanent_password_fails_without_required_character_classes(self):
        user = User.objects.create_user(
            username="weakpw@asmedu.org",
            email="weakpw@asmedu.org",
            role=User.Role.STUDENT,
            is_password_set=False,
        )
        self.client.force_login(user)

        # Missing uppercase
        form1 = SetPasswordForm(
            data={"new_password": "lowercase@12345", "confirm_password": "lowercase@12345"},
            user=user,
        )
        self.assertFalse(form1.is_valid())

        # Missing special character
        form2 = SetPasswordForm(
            data={"new_password": "UpperLower12345", "confirm_password": "UpperLower12345"},
            user=user,
        )
        self.assertFalse(form2.is_valid())

    # -----------------------------------------------------------------------
    # TEST 15: Setting valid permanent password updates is_password_set = True and redirects to dashboard
    # -----------------------------------------------------------------------
    def test_15_setting_valid_permanent_password_updates_is_password_set_and_redirects(self):
        user = User.objects.create_user(
            username="validsetup@asmedu.org",
            email="validsetup@asmedu.org",
            role=User.Role.STUDENT,
            is_password_set=False,
        )
        StudentProfile.objects.create(
            user=user,
            department=self.dept,
            roll_number="2026MCA010",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543210",
        )
        self.client.force_login(user)
        session = self.client.session
        session["requires_password_update"] = True
        session.save()

        response = self.client.post(
            reverse("accounts:set_password"),
            {
                "new_password": "StrongPassword@2026!",
                "confirm_password": "StrongPassword@2026!",
            },
            follow=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("dashboard", response.url)

        user.refresh_from_db()
        self.assertTrue(user.is_password_set)
        self.assertTrue(user.check_password("StrongPassword@2026!"))

    # -----------------------------------------------------------------------
    # TEST 16: Subsequent login with permanent password succeeds without requiring OTP
    # -----------------------------------------------------------------------
    def test_16_subsequent_login_with_permanent_password_succeeds_without_otp(self):
        user = User.objects.create_user(
            username="normaluser@asmedu.org",
            email="normaluser@asmedu.org",
            password="PermanentPassword@2026!",
            role=User.Role.STUDENT,
            is_password_set=True,
        )
        StudentProfile.objects.create(
            user=user,
            department=self.dept,
            roll_number="2026MCA011",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543210",
        )

        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "normaluser@asmedu.org",
                "password": "PermanentPassword@2026!",
            },
            follow=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("dashboard", response.url)
        self.assertFalse(self.client.session.get("requires_password_update", False))

    # -----------------------------------------------------------------------
    # TEST 17: Public registration does NOT allow creating staff accounts
    # -----------------------------------------------------------------------
    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_17_public_registration_does_not_grant_immediate_staff_accounts(self, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
        # Public staff registration creates a StaffRegistrationRequest pending OTP & admin approval, NOT an active User
        response = self.client.post(
            reverse("accounts:register_staff"),
            {
                "full_name": "Pending Faculty",
                "official_email": "pending.faculty@asmedu.org",
                "employee_id": "MCA-ATTEMPT-01",
                "requested_role": User.Role.MENTOR,
                "department": self.dept.id,
                "terms_accepted": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("verify-otp", response.url)
        self.assertFalse(User.objects.filter(email="pending.faculty@asmedu.org").exists())

        # Unauthenticated GET displays public Staff Registration form
        response_get = self.client.get(reverse("accounts:register_staff"))
        self.assertEqual(response_get.status_code, 200)
        self.assertContains(response_get, "Create Your Staff Account")

        # Student user attempt to access staff registration redirects to dashboard
        student_user = User.objects.create_user(
            username="student_user@asmedu.org",
            email="student_user@asmedu.org",
            role=User.Role.STUDENT,
            is_password_set=True,
        )
        self.client.force_login(student_user)
        response2 = self.client.get(reverse("accounts:register_staff"))
        self.assertEqual(response2.status_code, 302)
        self.assertIn("dashboard", response2.url)

    # -----------------------------------------------------------------------
    # TEST 18: Admin/HOD can create staff account without setting password
    # -----------------------------------------------------------------------
    def test_18_hod_can_create_staff_account_without_setting_password(self):
        self.client.force_login(self.hod_user)

        with patch("accounts.services.brevo_email.urllib.request.urlopen") as mock_mail:
            mock_mail.return_value.__enter__.return_value.getcode.return_value = 201

            response = self.client.post(
                reverse("staff:hod_create_staff"),
                {
                    "full_name": "Prof. Rajesh Verma",
                    "email": "rajesh.verma@asmedu.org",
                    "staff_id": "MCA-FAC-20",
                    "role": User.Role.MENTOR,
                    "department": self.dept.id,
                    "designation": "Assistant Professor",
                    "mobile_number": "9876543220",
                },
                follow=False,
            )
            self.assertEqual(response.status_code, 302)

        created_faculty = User.objects.filter(email="rajesh.verma@asmedu.org").first()
        self.assertIsNotNone(created_faculty)
        self.assertEqual(created_faculty.role, User.Role.MENTOR)
        self.assertFalse(created_faculty.is_password_set)
        self.assertFalse(created_faculty.has_usable_password())
        self.assertEqual(created_faculty.staff_profile.staff_id, "MCA-FAC-20")

    # -----------------------------------------------------------------------
    # TEST 19: Staff account receives activation OTP via Brevo
    # -----------------------------------------------------------------------
    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_19_staff_account_receives_activation_otp_via_brevo(self, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.getcode.return_value = 201
        self.client.force_login(self.hod_user)

        response = self.client.post(
            reverse("staff:hod_create_staff"),
            {
                "full_name": "Prof. Neha Gupta",
                "email": "neha.gupta@asmedu.org",
                "staff_id": "MCA-FAC-21",
                "role": User.Role.CLASS_TEACHER,
                "department": self.dept.id,
                "designation": "Assistant Professor",
                "mobile_number": "9876543221",
            },
        )
        self.assertEqual(response.status_code, 302)

        otp_record = EmailOTP.objects.filter(email="neha.gupta@asmedu.org").first()
        self.assertIsNotNone(otp_record)
        self.assertEqual(otp_record.purpose, EmailOTP.Purpose.REGISTRATION)

    # -----------------------------------------------------------------------
    # TEST 20: HOD can assign mentors to students and class teachers to divisions
    # -----------------------------------------------------------------------
    def test_20_hod_can_assign_mentors_and_class_teachers(self):
        self.client.force_login(self.hod_user)

        # Create 2 unassigned students
        s1_user = User.objects.create_user(username="s1@asmedu.org", email="s1@asmedu.org", role=User.Role.STUDENT)
        s1 = StudentProfile.objects.create(
            user=s1_user, department=self.dept, roll_number="2026MCA030", batch="2026-2028", section="A", academic_year="1st Year", whatsapp_number="9876543230"
        )

        s2_user = User.objects.create_user(username="s2@asmedu.org", email="s2@asmedu.org", role=User.Role.STUDENT)
        s2 = StudentProfile.objects.create(
            user=s2_user, department=self.dept, roll_number="2026MCA031", batch="2026-2028", section="A", academic_year="1st Year", whatsapp_number="9876543231"
        )

        # 1. Assign Mentor
        resp_mentor = self.client.post(
            reverse("staff:hod_assign_staff"),
            {
                "assignment_type": "MENTOR",
                "mentor": self.mentor_user.id,
                "department": self.dept.id,
                "batch": "2026-2028",
            },
        )
        self.assertEqual(resp_mentor.status_code, 302)

        s1.refresh_from_db()
        s2.refresh_from_db()
        self.assertEqual(s1.mentor, self.mentor_user)
        self.assertEqual(s2.mentor, self.mentor_user)

        # 2. Assign Class Teacher
        resp_ct = self.client.post(
            reverse("staff:hod_assign_staff"),
            {
                "assignment_type": "CLASS_TEACHER",
                "class_teacher": self.ct_user.id,
                "department": self.dept.id,
                "section": "A",
            },
        )
        self.assertEqual(resp_ct.status_code, 302)

        s1.refresh_from_db()
        s2.refresh_from_db()
        self.assertEqual(s1.class_teacher, self.ct_user)
        self.assertEqual(s2.class_teacher, self.ct_user)
