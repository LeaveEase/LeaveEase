"""
accounts/tests_public_registration_and_approval.py
================================================
Comprehensive Automated Test Suite for LeaveEase Public Student & Staff Registration,
Brevo OTP Authentication, Administrator Approval Workflow, Password Setup,
Role-Based Access Control, and End-to-End Leave Approval Preservation.

Covers all 25 scenarios required in PART 10.
"""

import datetime
import json
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Department, EmailOTP, StaffRegistrationRequest, User
from accounts.services.otp_service import create_and_send_otp
from attendance.models import AttendanceRecord
from leave_management.models import Approval, LeaveApplication
from staff.models import StaffProfile
from students.models import StudentProfile


class PublicRegistrationAndApprovalTestSuite(TestCase):
    """End-to-end test suite covering all 25 finalized LeaveEase requirements."""

    def setUp(self):
        self.client = Client()
        self.dept = Department.objects.create(
            name="Master of Computer Applications",
            code="MCA",
        )
        self.dept_cs = Department.objects.create(
            name="Computer Science",
            code="CS",
        )

        # Existing HOD Administrator
        self.hod_user = User.objects.create_user(
            username="hod.admin@asmedu.org",
            email="hod.admin@asmedu.org",
            password="HodAdminPassword@2026!",
            role=User.Role.HOD,
            first_name="Dr. Admin",
            last_name="HOD",
            is_staff=True,
            is_password_set=True,
        )
        self.hod_profile = StaffProfile.objects.create(
            user=self.hod_user,
            department=self.dept,
            staff_id="ASM-HOD-001",
            designation="Professor & HOD",
        )

    def _mock_brevo_success(self, mock_urlopen):
        mock_resp = mock_urlopen.return_value.__enter__.return_value
        mock_resp.getcode.return_value = 201
        return mock_resp

    # ------------------------------------------------------------------
    # Scenarios 1 - 9: Student Public Registration & OTP Verification
    # ------------------------------------------------------------------

    def test_01_02_03_student_public_registration_fields_and_absent_controls(self):
        """1, 2, 3: Student can publicly access form; exact field order including Mentor & Class Teacher; no password fields."""
        response = self.client.get(reverse("accounts:register_student"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn("Create Your Student Account", html)
        self.assertIn("ASM Institution", html)
        self.assertNotIn("PlacePMS", html)
        self.assertIn("1st Year", html)
        self.assertIn("2nd Year", html)
        self.assertNotIn("3rd Year", html)
        self.assertNotIn("4th Year", html)

        expected_order = [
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
        for field_name in expected_order:
            pos = html.find(f'name="{field_name}"')
            self.assertNotEqual(pos, -1, f"Missing student field: {field_name}")
            self.assertGreater(pos, last_pos, f"Student field out of order: {field_name}")
            last_pos = pos

        self.assertNotIn('name="password"', html)
        self.assertNotIn('name="confirm_password"', html)
        self.assertNotIn('type="password"', html)
        self.assertIn('name="mentor"', html)
        self.assertIn('name="class_teacher"', html)

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_01_08_09_student_public_registration_brevo_otp_and_activation(self, mock_urlopen):
        """1, 8, 9: Student registers -> pending-verification -> Brevo OTP -> verify -> password setup -> active."""
        self._mock_brevo_success(mock_urlopen)

        resp = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Riya Kulkarni",
                "email": "riya.kulkarni@asmedu.org",
                "roll_number": "263101",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543210",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:check_email"), resp.url)

        # Verify Brevo HTTP request payload
        self.assertTrue(mock_urlopen.called)
        req_obj = mock_urlopen.call_args[0][0]
        self.assertEqual(req_obj.full_url, "https://api.brevo.com/v3/smtp/email")
        payload = json.loads(req_obj.data.decode("utf-8"))
        self.assertEqual(payload["to"][0]["email"], "riya.kulkarni@asmedu.org")

        # Strictly NO User, StudentProfile, or AttendanceRecord exists in DB prior to OTP authentication
        self.assertFalse(User.objects.filter(email="riya.kulkarni@asmedu.org").exists())
        self.assertFalse(StudentProfile.objects.filter(roll_number="263101").exists())

        # Submitting registration again with same email before OTP verification stays clean (no duplicate block)
        retry_resp = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Riya Kulkarni",
                "email": "riya.kulkarni@asmedu.org",
                "roll_number": "263101",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543210",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(retry_resp.status_code, 302)
        self.assertIn(reverse("accounts:check_email"), retry_resp.url)
        self.assertFalse(User.objects.filter(email="riya.kulkarni@asmedu.org").exists())

        # Wrong OTP login attempt must also leave DB free of unauthenticated user entries
        otp_rec = EmailOTP.objects.get(email="riya.kulkarni@asmedu.org", is_used=False)
        raw_otp = "246810"
        otp_rec.otp_hash = make_password(raw_otp)
        otp_rec.save(update_fields=["otp_hash"])

        bad_login = self.client.post(
            reverse("accounts:login"),
            {"username": "riya.kulkarni@asmedu.org", "password": "999999"},
        )
        self.assertEqual(bad_login.status_code, 200)
        self.assertFalse(User.objects.filter(email="riya.kulkarni@asmedu.org").exists())

        # First-time login with email + valid 6-digit OTP creates active User & StudentProfile and creates restricted session
        login_resp = self.client.post(
            reverse("accounts:login"),
            {
                "username": "riya.kulkarni@asmedu.org",
                "password": raw_otp,
            },
        )
        self.assertEqual(login_resp.status_code, 302)
        self.assertIn(reverse("accounts:set_password"), login_resp.url)

        student = User.objects.get(email="riya.kulkarni@asmedu.org")
        self.assertFalse(student.has_usable_password())
        self.assertIsNone(student.student_profile.mentor)
        self.assertIsNone(student.student_profile.class_teacher)
        otp_rec.refresh_from_db()
        self.assertTrue(student.is_active)
        self.assertTrue(otp_rec.is_used)

        # Dashboard blocked until permanent password is set
        dash_block = self.client.get(reverse("accounts:student_dashboard"))
        self.assertEqual(dash_block.status_code, 302)
        self.assertIn(reverse("accounts:set_password"), dash_block.url)

        # Complete password setup
        pw_resp = self.client.post(
            reverse("accounts:set_password"),
            {
                "new_password": "RiyaSecurePass@2026!",
                "confirm_password": "RiyaSecurePass@2026!",
            },
        )
        self.assertEqual(pw_resp.status_code, 302)
        self.assertIn(reverse("accounts:student_dashboard"), pw_resp.url)

        student.refresh_from_db()
        self.assertTrue(student.is_password_set)
        self.assertTrue(student.check_password("RiyaSecurePass@2026!"))

    def test_04_05_06_07_student_validation_rejections(self):
        """4, 5, 6, 7: Duplicate email, duplicate PRN, missing required fields, invalid mobile rejected."""
        u = User.objects.create_user(
            username="dup@asmedu.org",
            email="dup@asmedu.org",
            role=User.Role.STUDENT,
        )
        StudentProfile.objects.create(
            user=u,
            department=self.dept,
            roll_number="263200",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543211",
        )

        # Duplicate email
        r1 = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Test Student",
                "email": "dup@asmedu.org",
                "roll_number": "263201",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543212",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(r1.status_code, 200)
        self.assertContains(r1, "already registered")

        # Duplicate Roll No
        r2 = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Test Student",
                "email": "unique2@asmedu.org",
                "roll_number": "263200",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543212",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertContains(r2, "Roll No is already registered")

        # Missing required fields
        r3 = self.client.post(reverse("accounts:register_student"), {})
        self.assertEqual(r3.status_code, 200)
        self.assertFalse(r3.context["form"].is_valid())

        # Invalid mobile number (non-digit string 'assd')
        r4 = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Test Student",
                "email": "unique3@asmedu.org",
                "roll_number": "263203",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "assd",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(r4.status_code, 200)
        self.assertIn("whatsapp_number", r4.context["form"].errors)

        # Full name with numbers rejected
        r5 = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "122",
                "email": "unique4@asmedu.org",
                "roll_number": "263204",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543212",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(r5.status_code, 200)
        self.assertIn("full_name", r5.context["form"].errors)

        # Roll No must be strictly 6 digits
        for bad_roll in ["2026MCA001", "12345", "1234567", "26310A"]:
            r6 = self.client.post(
                reverse("accounts:register_student"),
                {
                    "full_name": "Valid Name",
                    "email": "unique5@asmedu.org",
                    "roll_number": bad_roll,
                    "department": self.dept.id,
                    "academic_year": "1st Year",
                    "section": "A",
                    "batch": "2026-2028",
                    "whatsapp_number": "9876543212",
                    "terms_accepted": "on",
                },
            )
            self.assertEqual(r6.status_code, 200)
            self.assertIn("roll_number", r6.context["form"].errors)

    # ------------------------------------------------------------------
    # Scenarios 10 - 16: Staff Public Registration, OTP & Pending Blocking
    # ------------------------------------------------------------------

    def test_10_11_12_staff_public_registration_access_fields_and_no_password(self):
        """10, 11, 12: Staff can publicly access registration; exact field order; no password fields."""
        resp = self.client.get(reverse("accounts:register_staff"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertIn("Create Your Staff Account", html)
        self.assertIn("ASM Institution", html)
        self.assertNotIn("PlacePMS", html)

        expected_order = [
            "full_name",
            "official_email",
            "employee_id",
            "requested_role",
            "department",
            "mobile_number",
            "institution",
            "terms_accepted",
        ]
        last_pos = -1
        for field_name in expected_order:
            pos = html.find(f'name="{field_name}"')
            self.assertNotEqual(pos, -1, f"Missing staff field: {field_name}")
            self.assertGreater(pos, last_pos, f"Staff field out of order: {field_name}")
            last_pos = pos

        self.assertNotIn('name="password"', html)
        self.assertNotIn('name="confirm_password"', html)
        self.assertNotIn('type="password"', html)
        self.assertIn('name="staff_member"', html)
        self.assertIn("Prof. Milind Deshkar", html)
        self.assertIn("Prof. Sakshi Kulkarni", html)

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_11b_staff_directory_dropdown_autofetches_email_and_phone(self, mock_urlopen):
        """Selecting a default staff name automatically fetches email and phone number."""
        self._mock_brevo_success(mock_urlopen)

        # GET verifies embedded JSON directory data has exact email & phone for all 14 staff
        get_resp = self.client.get(reverse("accounts:register_staff"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn("milinddeshkar@asmedu.org", html)
        self.assertIn("9503054057", html)
        self.assertIn("sanjanapawale@asmedu.org", html)
        self.assertIn("7722031638", html)

        # POST selecting staff_member without typing full_name/official_email/mobile resolves from directory
        post_resp = self.client.post(
            reverse("accounts:register_staff"),
            {
                "staff_member": "milind_deshkar",
                "employee_id": "ASM-FAC-001",
                "requested_role": User.Role.MENTOR,
                "department": self.dept.id,
                "terms_accepted": "on",
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        req_obj = StaffRegistrationRequest.objects.get(employee_id="ASM-FAC-001")
        self.assertEqual(req_obj.full_name, "Prof. Milind Deshkar")
        self.assertEqual(req_obj.official_email, "milinddeshkar@asmedu.org")
        self.assertEqual(req_obj.mobile_number, "9503054057")
        self.assertEqual(req_obj.status, StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION)

    def test_13_duplicate_employee_id_and_email_rejected(self):
        """13: Duplicate Employee ID is rejected for staff registration."""
        r = self.client.post(
            reverse("accounts:register_staff"),
            {
                "full_name": "Prof. Duplicate",
                "official_email": "dup.staff@asmedu.org",
                "employee_id": "ASM-HOD-001",  # Exists on self.hod_profile
                "requested_role": User.Role.MENTOR,
                "department": self.dept.id,
                "mobile_number": "9876543219",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn("employee_id", r.context["form"].errors)

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_14_15_16_staff_otp_verification_sets_pending_admin_approval_and_blocks_dashboards(self, mock_urlopen):
        """14, 15, 16: Staff verifies email OTP -> PENDING_ADMIN_APPROVAL -> cannot access dashboards."""
        self._mock_brevo_success(mock_urlopen)

        resp = self.client.post(
            reverse("accounts:register_staff"),
            {
                "full_name": "Prof. Ananya Joshi",
                "official_email": "ananya.joshi@asmedu.org",
                "employee_id": "ASM-FAC-501",
                "requested_role": User.Role.HOD,  # Requests HOD publicly
                "department": self.dept.id,
                "mobile_number": "9876543222",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:verify_staff_otp"), resp.url)

        staff_req = StaffRegistrationRequest.objects.get(official_email="ananya.joshi@asmedu.org")
        self.assertEqual(staff_req.status, StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION)
        self.assertFalse(staff_req.email_verified)
        # No User or StaffProfile created yet
        self.assertFalse(User.objects.filter(email="ananya.joshi@asmedu.org").exists())

        otp_rec = EmailOTP.objects.get(
            email="ananya.joshi@asmedu.org",
            purpose=EmailOTP.Purpose.STAFF_EMAIL_VERIFICATION,
            is_used=False,
        )
        raw_otp = "112233"
        otp_rec.otp_hash = make_password(raw_otp)
        otp_rec.save(update_fields=["otp_hash"])

        verify_resp = self.client.post(
            reverse("accounts:verify_staff_otp"),
            {"email": "ananya.joshi@asmedu.org", "otp": raw_otp},
        )
        self.assertEqual(verify_resp.status_code, 200)
        self.assertContains(
            verify_resp,
            "Your email has been verified successfully. Your staff registration is awaiting administrator approval. You will receive an update after verification.",
        )

        staff_req.refresh_from_db()
        self.assertTrue(staff_req.email_verified)
        self.assertEqual(staff_req.status, StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL)
        self.assertFalse(User.objects.filter(email="ananya.joshi@asmedu.org").exists())

        # Pending staff cannot login or access any staff dashboard
        login_attempt = self.client.post(
            reverse("accounts:login"),
            {"username": "ananya.joshi@asmedu.org", "password": raw_otp},
        )
        self.assertEqual(login_attempt.status_code, 200)
        self.assertContains(login_attempt, "awaiting administrator approval")
        self.assertFalse(login_attempt.context["user"].is_authenticated)

        for dash_url in [
            reverse("accounts:mentor_dashboard"),
            reverse("accounts:class_teacher_dashboard"),
            reverse("accounts:hod_dashboard"),
            reverse("staff:hod_staff_requests"),
        ]:
            r = self.client.get(dash_url)
            self.assertEqual(r.status_code, 302)
            self.assertIn(reverse("accounts:login"), r.url)

    # ------------------------------------------------------------------
    # Scenarios 17 - 24: Admin Approval, Rejection, Dashboards & Escalation
    # ------------------------------------------------------------------

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def _create_verified_staff_request(self, email, emp_id, requested_role, mock_urlopen):
        self._mock_brevo_success(mock_urlopen)
        return StaffRegistrationRequest.objects.create(
            full_name=f"Prof. {emp_id}",
            official_email=email,
            employee_id=emp_id,
            requested_role=requested_role,
            department=self.dept,
            mobile_number="9876500001",
            status=StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL,
            email_verified=True,
        )

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_17_19_20_21_22_admin_approves_all_staff_roles_and_first_time_password_setup(self, mock_urlopen):
        """17, 19, 20, 21, 22: Admin approves Mentor, Class Teacher, HOD -> OTP -> Password Setup -> Dashboards."""
        self._mock_brevo_success(mock_urlopen)

        role_targets = [
            ("mentor.new@asmedu.org", "ASM-FAC-601", User.Role.MENTOR, "staff:mentor_overview"),
            ("ct.new@asmedu.org", "ASM-FAC-602", User.Role.CLASS_TEACHER, "staff:teacher_overview"),
            ("hod.new@asmedu.org", "ASM-FAC-603", User.Role.HOD, "staff:hod_overview"),
        ]

        for email, emp_id, role_val, expected_url_name in role_targets:
            req_obj = self._create_verified_staff_request(email, emp_id, role_val)

            # Admin/HOD reviews pending queue and approves
            self.client.force_login(self.hod_user)
            queue_resp = self.client.get(reverse("staff:hod_staff_requests"))
            self.assertEqual(queue_resp.status_code, 200)
            self.assertContains(queue_resp, emp_id)

            approve_resp = self.client.post(
                reverse("staff:hod_review_staff_request", args=[req_obj.pk]),
                {
                    "action": "APPROVE",
                    "assigned_role": role_val,
                    "admin_remarks": f"Verified {role_val} credentials.",
                },
            )
            self.assertEqual(approve_resp.status_code, 302)

            req_obj.refresh_from_db()
            self.assertEqual(req_obj.status, StaffRegistrationRequest.Status.APPROVED)
            self.assertEqual(req_obj.reviewed_by, self.hod_user)
            self.assertIsNotNone(req_obj.reviewed_at)

            staff_user = User.objects.get(email=email)
            self.assertEqual(staff_user.role, role_val)
            self.assertTrue(staff_user.is_active)
            self.assertFalse(staff_user.is_password_set)
            self.assertEqual(staff_user.staff_profile.staff_id, emp_id)

            # Logout admin and perform first-time staff login using OTP
            self.client.logout()
            otp_rec = EmailOTP.objects.get(
                email=email,
                purpose=EmailOTP.Purpose.FIRST_LOGIN,
                is_used=False,
            )
            raw_otp = "778899"
            otp_rec.otp_hash = make_password(raw_otp)
            otp_rec.save(update_fields=["otp_hash"])

            first_login = self.client.post(
                reverse("accounts:login"),
                {"username": email, "password": raw_otp},
            )
            self.assertEqual(first_login.status_code, 302)
            self.assertIn(reverse("accounts:set_password"), first_login.url)

            # Set permanent password
            pw_resp = self.client.post(
                reverse("accounts:set_password"),
                {
                    "new_password": "StaffStrongPass@2026!",
                    "confirm_password": "StaffStrongPass@2026!",
                },
                follow=True,
            )
            self.assertEqual(pw_resp.status_code, 200)
            self.assertIn(reverse(expected_url_name), pw_resp.request["PATH_INFO"])

            # Subsequent normal login without OTP
            self.client.logout()
            normal_login = self.client.post(
                reverse("accounts:login"),
                {"username": email, "password": "StaffStrongPass@2026!"},
                follow=True,
            )
            self.assertEqual(normal_login.status_code, 200)
            self.assertIn(reverse(expected_url_name), normal_login.request["PATH_INFO"])
            self.client.logout()

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_18_23_admin_rejects_staff_and_rejected_cannot_access_dashboards(self, mock_urlopen):
        """18, 23: Admin rejects staff registration -> status REJECTED -> no dashboard access."""
        self._mock_brevo_success(mock_urlopen)
        req_obj = self._create_verified_staff_request(
            "rejected.staff@asmedu.org",
            "ASM-FAC-701",
            User.Role.MENTOR,
        )

        self.client.force_login(self.hod_user)
        resp = self.client.post(
            reverse("staff:hod_review_staff_request", args=[req_obj.pk]),
            {
                "action": "REJECT",
                "admin_remarks": "Employee ID not found in current semester payroll.",
            },
        )
        self.assertEqual(resp.status_code, 302)

        req_obj.refresh_from_db()
        self.assertEqual(req_obj.status, StaffRegistrationRequest.Status.REJECTED)
        self.assertEqual(req_obj.reviewed_by, self.hod_user)
        self.assertIn("payroll", req_obj.admin_remarks)
        self.assertFalse(User.objects.filter(email="rejected.staff@asmedu.org").exists())

        self.client.logout()
        login_resp = self.client.post(
            reverse("accounts:login"),
            {"username": "rejected.staff@asmedu.org", "password": "AnyPassword@123"},
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertContains(login_resp, "not approved")
        self.assertFalse(login_resp.context["user"].is_authenticated)

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_24_applicants_cannot_grant_themselves_privileged_roles(self, mock_urlopen):
        """24: Public applicants cannot escalate roles via form tampering, URLs, or legacy routes."""
        self._mock_brevo_success(mock_urlopen)

        # 1a. Tampering mentor field with HOD/ineligible user is strictly rejected
        bad_mentor_resp = self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Tamper Student",
                "email": "tamper.student@asmedu.org",
                "roll_number": "263999",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543299",
                "terms_accepted": "on",
                "mentor": self.hod_user.id,
            },
        )
        self.assertEqual(bad_mentor_resp.status_code, 200)
        self.assertIn("mentor", bad_mentor_resp.context["form"].errors)

        # 1b. Student posting extra 'role=HOD', 'is_staff', 'is_superuser' cannot escalate
        self.client.post(
            reverse("accounts:register_student"),
            {
                "full_name": "Tamper Student",
                "email": "tamper.student@asmedu.org",
                "roll_number": "263999",
                "department": self.dept.id,
                "academic_year": "1st Year",
                "section": "A",
                "batch": "2026-2028",
                "whatsapp_number": "9876543299",
                "terms_accepted": "on",
                "role": "HOD",
                "is_staff": "True",
                "is_superuser": "True",
            },
        )
        self.assertFalse(User.objects.filter(email="tamper.student@asmedu.org").exists())
        otp_rec = EmailOTP.objects.get(email="tamper.student@asmedu.org", is_used=False)
        raw_otp = "778899"
        otp_rec.otp_hash = make_password(raw_otp)
        otp_rec.save(update_fields=["otp_hash"])
        self.client.post(
            f"{reverse('accounts:check_email')}?email=tamper.student@asmedu.org",
            {"email": "tamper.student@asmedu.org", "otp": raw_otp},
        )
        u = User.objects.get(email="tamper.student@asmedu.org")
        self.assertEqual(u.role, User.Role.STUDENT)
        self.assertFalse(u.is_staff)
        self.assertFalse(u.is_superuser)
        self.assertIsNone(u.student_profile.mentor)
        self.client.logout()

        # 2. Public staff applicant requesting HOD only creates PENDING_EMAIL_VERIFICATION request, no User
        self.client.post(
            reverse("accounts:register_staff"),
            {
                "full_name": "Tamper Staff",
                "official_email": "tamper.staff@asmedu.org",
                "employee_id": "ASM-FAC-999",
                "requested_role": User.Role.HOD,
                "department": self.dept.id,
                "terms_accepted": "on",
                "status": "APPROVED",
            },
        )
        self.assertFalse(User.objects.filter(email="tamper.staff@asmedu.org").exists())
        staff_req = StaffRegistrationRequest.objects.get(official_email="tamper.staff@asmedu.org")
        self.assertEqual(staff_req.status, StaffRegistrationRequest.Status.PENDING_EMAIL_VERIFICATION)

        # 3. Admin can override requested HOD role and assign MENTOR instead
        staff_req.email_verified = True
        staff_req.status = StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
        staff_req.save()
        self.client.force_login(self.hod_user)
        self.client.post(
            reverse("staff:hod_review_staff_request", args=[staff_req.pk]),
            {
                "action": "APPROVE",
                "assigned_role": User.Role.MENTOR,
                "admin_remarks": "Approved as Mentor only.",
            },
        )
        approved_staff = User.objects.get(email="tamper.staff@asmedu.org")
        self.assertEqual(approved_staff.role, User.Role.MENTOR)

        # 4. Approved Mentor cannot access HOD dashboard or staff approval endpoint
        self.client.force_login(approved_staff)
        # Before password setup, middleware redirects to set-password
        self.assertIn(reverse("accounts:set_password"), self.client.get(reverse("accounts:hod_dashboard")).url)
        # After password setup, role_required returns 403 Forbidden
        approved_staff.set_password("MentorPass@2026!")
        approved_staff.is_password_set = True
        approved_staff.save()
        self.client.force_login(approved_staff)
        self.assertEqual(self.client.get(reverse("accounts:hod_dashboard")).status_code, 403)
        self.assertEqual(self.client.get(reverse("staff:hod_staff_requests")).status_code, 403)

    # ------------------------------------------------------------------
    # Scenario 25: Existing LeaveEase 3-Tier Approval Workflow Preserved
    # ------------------------------------------------------------------

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_25_existing_leave_approval_workflow_and_assignments_remain_functional(self, mock_urlopen):
        """25: Student -> Mentor -> Class Teacher -> HOD leave approval workflow works end-to-end."""
        self._mock_brevo_success(mock_urlopen)

        mentor = User.objects.create_user(
            username="wf.mentor@asmedu.org",
            email="wf.mentor@asmedu.org",
            password="MentorPass@2026!",
            role=User.Role.MENTOR,
            first_name="Prof.",
            last_name="Mentor",
            is_password_set=True,
        )
        StaffProfile.objects.create(user=mentor, department=self.dept, staff_id="WF-MEN-1")

        ct = User.objects.create_user(
            username="wf.ct@asmedu.org",
            email="wf.ct@asmedu.org",
            password="TeacherPass@2026!",
            role=User.Role.CLASS_TEACHER,
            first_name="Prof.",
            last_name="Teacher",
            is_password_set=True,
        )
        StaffProfile.objects.create(user=ct, department=self.dept, staff_id="WF-CT-1")

        student = User.objects.create_user(
            username="wf.student@asmedu.org",
            email="wf.student@asmedu.org",
            password="StudentPass@2026!",
            role=User.Role.STUDENT,
            first_name="WF",
            last_name="Student",
            is_password_set=True,
        )
        sp = StudentProfile.objects.create(
            user=student,
            department=self.dept,
            roll_number="2026MCA888",
            batch="2026-2028",
            section="A",
            academic_year="1st Year",
            whatsapp_number="9876543288",
        )
        AttendanceRecord.objects.create(student=sp, total_classes=100, attended_classes=90)

        # HOD assigns Mentor & Class Teacher using existing StaffAssignmentForm
        self.client.force_login(self.hod_user)
        self.client.post(
            reverse("staff:hod_assign_staff"),
            {
                "assignment_type": "MENTOR",
                "mentor": mentor.id,
                "department": self.dept.id,
                "batch": "2026-2028",
            },
        )
        self.client.post(
            reverse("staff:hod_assign_staff"),
            {
                "assignment_type": "CLASS_TEACHER",
                "class_teacher": ct.id,
                "department": self.dept.id,
                "section": "A",
            },
        )
        sp.refresh_from_db()
        self.assertEqual(sp.mentor, mentor)
        self.assertEqual(sp.class_teacher, ct)

        # Student creates leave application
        today = datetime.date.today() + datetime.timedelta(days=2)
        app = LeaveApplication.objects.create(
            student=sp,
            leave_type=LeaveApplication.LeaveType.FULL_DAY,
            from_date=today,
            to_date=today,
            reason="Medical checkup",
        )

        # Stage 1: Mentor approves
        self.client.force_login(mentor)
        self.client.post(
            reverse("staff:mentor_application_detail", args=[app.pk]),
            {"decision": Approval.Decision.APPROVED, "remark": "Mentor approved"},
        )
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_TEACHER)

        # Stage 2: Class Teacher approves
        self.client.force_login(ct)
        self.client.post(
            reverse("staff:teacher_application_detail", args=[app.pk]),
            {"decision": Approval.Decision.APPROVED, "remark": "Class teacher approved"},
        )
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.PENDING_HOD)

        # Stage 3: HOD final approval
        self.client.force_login(self.hod_user)
        self.client.post(
            reverse("staff:hod_application_detail", args=[app.pk]),
            {"decision": Approval.Decision.APPROVED, "remark": "HOD approved"},
        )
        app.refresh_from_db()
        self.assertEqual(app.status, LeaveApplication.Status.APPROVED)

    def test_26_admin_superuser_without_staff_profile_or_request_can_login_and_review(self):
        """Regression: Superusers/Admins created directly can log in and access HOD/Admin dashboards."""
        su = User.objects.create_superuser(
            username="superadmin",
            email="superadmin@asmedu.org",
            password="SuperAdminPass@2026!",
        )
        # Default role on createsuperuser is STUDENT, with no StudentProfile, StaffProfile, or StaffRegistrationRequest
        login_resp = self.client.post(
            reverse("accounts:login"),
            {"username": "superadmin", "password": "SuperAdminPass@2026!"},
            follow=True,
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertIn(reverse("staff:hod_overview"), login_resp.request["PATH_INFO"])
        self.assertEqual(self.client.get(reverse("staff:hod_staff_requests")).status_code, 200)
        self.assertTrue(su.is_superuser)

    @patch("accounts.services.brevo_email.urllib.request.urlopen")
    def test_27_staff_dual_role_mentor_and_class_teacher_registration_and_approval(self, mock_urlopen):
        """Staff holding both roles can select Mentor & Class Teacher and receive dual access."""
        self._mock_brevo_success(mock_urlopen)

        # Registration form displays the combined Mentor & Class Teacher option
        reg_get = self.client.get(reverse("accounts:register_staff"))
        self.assertEqual(reg_get.status_code, 200)
        self.assertContains(reg_get, "Mentor &amp; Class Teacher")

        # Submit staff registration with MENTOR_CLASS_TEACHER
        reg_post = self.client.post(
            reverse("accounts:register_staff"),
            {
                "staff_member": "vijaya_jadhav",
                "employee_id": "ASM-DUAL-01",
                "requested_role": StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER,
                "department": self.dept.id,
                "terms_accepted": "on",
            },
        )
        self.assertEqual(reg_post.status_code, 302)
        req = StaffRegistrationRequest.objects.get(employee_id="ASM-DUAL-01")
        req.email_verified = True
        req.status = StaffRegistrationRequest.Status.PENDING_ADMIN_APPROVAL
        req.save(update_fields=["email_verified", "status"])

        # HOD approves with MENTOR_CLASS_TEACHER -> creates CLASS_TEACHER user with dual designation & access
        self.client.force_login(self.hod_user)
        approve_resp = self.client.post(
            reverse("staff:hod_review_staff_request", args=[req.pk]),
            {
                "action": "APPROVE",
                "assigned_role": StaffRegistrationRequest.RequestedRole.MENTOR_CLASS_TEACHER,
                "admin_remarks": "Dual responsibility approved",
            },
            follow=True,
        )
        self.assertEqual(approve_resp.status_code, 200)

        dual_user = User.objects.get(email="vijayajadhav@asmedu.org")
        self.assertEqual(dual_user.role, User.Role.CLASS_TEACHER)
        self.assertIn("Mentor & Class Teacher", dual_user.staff_profile.designation)

        # Once password is set, user can access BOTH Class Teacher & Mentor dashboards
        dual_user.set_password("DualPass@2026!")
        dual_user.is_password_set = True
        dual_user.save()
        self.client.force_login(dual_user)
        self.assertEqual(self.client.get(reverse("staff:teacher_overview")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff:mentor_overview")).status_code, 200)
