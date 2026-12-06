"""
core/tests.py
=============
Automated test suite for LeaveEase public website pages, branding, and contact forms.
"""

import io
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.files.base import ContentFile
from django.http import Http404
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from core.models import ContactMessage, StoredMediaFile
from LeaveEase.storage import DatabaseStorage, SupabaseStorage, build_protected_file_response

User = get_user_model()


class PublicWebsiteTests(TestCase):
    """
    Test public-facing views: Home, About Us, Contact Us, Privacy, and Terms.
    """

    def setUp(self):
        self.client = Client()

    def test_home_page_renders_successfully(self):
        """Test home page responds with HTTP 200 and required branding & content."""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'public/home.html')
        self.assertTemplateUsed(response, 'public/base_public.html')

        # Check key sections and branding text
        self.assertContains(response, 'Simplifying College')
        self.assertContains(response, 'Leave Management')
        self.assertContains(response, 'Apply for Leave')
        self.assertContains(response, 'How It Works')
        self.assertContains(response, 'Student Applies')
        self.assertContains(response, 'Mentor Reviews')
        self.assertContains(response, 'Class Teacher Reviews')
        self.assertContains(response, 'HOD Final Approval')
        self.assertContains(response, 'ASM Institution')
        self.assertContains(response, 'Audyogik Shikshan Mandal')
        self.assertContains(response, 'asm-logo.png')
        self.assertContains(response, 'leaveease-logo.svg')

    def test_about_page_renders_successfully(self):
        """Test About Us page displays mission, vision, objectives, and approval process."""
        response = self.client.get(reverse('core:about'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'public/about.html')

        self.assertContains(response, 'About LeaveEase')
        self.assertContains(response, 'Who We Are')
        self.assertContains(response, 'Our Vision')
        self.assertContains(response, 'Our Mission')
        self.assertContains(response, 'Our Objectives')
        self.assertContains(response, 'Our Approval Process')
        self.assertContains(response, 'HOD &ndash; Final Decision')

    def test_contact_page_get(self):
        """Test Contact Us page renders contact information and form."""
        response = self.client.get(reverse('core:contact'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'public/contact.html')

        self.assertContains(response, 'Connect With Support')
        self.assertContains(response, 'support@leaveease.in')
        self.assertContains(response, '+91 98765 43210')
        self.assertContains(response, 'Send Us a Message')
        self.assertContains(response, 'id_full_name')
        self.assertContains(response, 'id_email')
        self.assertContains(response, 'id_subject')
        self.assertContains(response, 'id_message')

    def test_contact_form_submission_success(self):
        """Test submitting valid contact form creates record and shows success message."""
        payload = {
            'full_name': 'Rahul Sharma',
            'email': 'rahul.sharma@example.com',
            'subject': 'LEAVE_POLICY',
            'message': 'Hello, I have a question regarding medical leave document requirements.',
        }
        response = self.client.post(reverse('core:contact'), data=payload, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Thank you, Rahul Sharma!')

        # Verify database record
        msg = ContactMessage.objects.filter(email='rahul.sharma@example.com').first()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.full_name, 'Rahul Sharma')
        self.assertEqual(msg.subject, 'LEAVE_POLICY')
        self.assertEqual(msg.is_resolved, False)
        self.assertIn('Rahul Sharma', str(msg))

    def test_contact_form_submission_invalid(self):
        """Test submitting invalid contact form (short message) renders validation error."""
        payload = {
            'full_name': 'R',
            'email': 'not-an-email',
            'subject': 'GENERAL',
            'message': 'short',
        }
        response = self.client.post(reverse('core:contact'), data=payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter a valid full name')
        self.assertContains(response, 'Enter a valid email address')
        self.assertContains(response, 'Message is too short')

        # Verify no database record was created
        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_apply_for_leave_button_context(self):
        """Test hero apply button routes unauthenticated users to login and students to apply."""
        # Unauthenticated
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.context['apply_url'], '/accounts/login/?next=/students/apply/')

        # Student user
        student_user = User.objects.create_user(
            username='std_test',
            email='std_test@example.com',
            password='Password123!',
            role=User.Role.STUDENT,
        )
        self.client.force_login(student_user)
        response_auth = self.client.get(reverse('core:home'))
        self.assertEqual(response_auth.context['apply_url'], '/students/apply/')

    def test_privacy_and_terms_pages(self):
        """Test Privacy Policy and Terms and Conditions pages render with 200 OK."""
        res_priv = self.client.get(reverse('core:privacy'))
        self.assertEqual(res_priv.status_code, 200)
        self.assertContains(res_priv, 'Privacy Policy')

        res_terms = self.client.get(reverse('core:terms'))
        self.assertEqual(res_terms.status_code, 200)
        self.assertContains(res_terms, 'Terms and Conditions')

    def test_auth_pages_contain_home_page_notation(self):
        """Test Login, Student Registration, and Staff Registration pages contain footer Home navigation."""
        home_url = reverse('core:home')
        auth_urls = [
            reverse('accounts:login'),
            reverse('accounts:register_student'),
            reverse('accounts:register_staff'),
        ]
        for url in auth_urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'Return to Home Page')
            self.assertContains(response, f'href="{home_url}"')
            self.assertNotContains(response, 'auth-home-nav')

    def test_vercel_proxy_and_favicon_configuration(self):
        """Test Vercel forwarded HTTPS host renders 200 and /favicon.ico does not 404."""
        home_resp = self.client.get(
            '/',
            HTTP_HOST='leave-ease-pi.vercel.app',
            HTTP_X_FORWARDED_PROTO='https',
        )
        self.assertEqual(home_resp.status_code, 200)
        fav_resp = self.client.get('/favicon.ico')
        self.assertEqual(fav_resp.status_code, 302)
        self.assertIn('/static/images/asm_logo.png', fav_resp['Location'])

    def test_dashboard_renders_responsive_mobile_sidebar_controls(self):
        """Authenticated dashboard templates render mobile/tablet drawer toggle, sidebar, and backdrop."""
        from accounts.models import Department
        from students.models import StudentProfile

        dept = Department.objects.create(name='MCA', code='MCA')
        student_user = User.objects.create_user(
            username='mobile_student',
            email='mobile@asmedu.org',
            password='Password123!',
            role=User.Role.STUDENT,
            is_password_set=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            department=dept,
            roll_number='263777',
            batch='2026-2028',
            section='A',
            whatsapp_number='9876543210',
        )
        self.client.force_login(student_user)
        resp = self.client.get('/students/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="sidebarToggleBtn"')
        self.assertContains(resp, 'id="dashboardSidebar"')
        self.assertContains(resp, 'id="sidebarBackdrop"')
        self.assertContains(resp, 'id="sidebarCloseBtn"')
        self.assertContains(resp, 'style.css?v=20261204_1')


class _MockHTTPResponse:
    def __init__(self, status=200, body=b'', headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {'Content-Length': str(len(body))}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class SupabaseStorageTests(TestCase):
    """Verify private SupabaseStorage backend and storage-agnostic response helpers."""

    def setUp(self):
        self.storage = SupabaseStorage(
            supabase_url='https://example.supabase.co',
            service_key='service-role-test-key',
            bucket='leaveease-media',
        )

    @patch('LeaveEase.storage.urlopen')
    def test_save_auto_creates_private_bucket_on_missing_bucket(self, mock_urlopen):
        missing_bucket_err = HTTPError(
            url='https://example.supabase.co/storage/v1/object/leaveease-media/a.jpg',
            code=400,
            msg='Bad Request',
            hdrs=None,
            fp=io.BytesIO(b'{"message":"Bucket not found"}'),
        )
        mock_urlopen.side_effect = [
            missing_bucket_err,
            _MockHTTPResponse(status=200, body=b'{"name":"leaveease-media"}'),
            _MockHTTPResponse(status=200, body=b'{"Key":"leaveease-media/a.jpg"}'),
        ]

        saved_name = self.storage._save('profile_photos\\students\\a.jpg', ContentFile(b'imgbytes'))
        self.assertEqual(saved_name, 'profile_photos/students/a.jpg')
        self.assertEqual(mock_urlopen.call_count, 3)

    @patch('LeaveEase.storage.urlopen')
    def test_exists_open_and_delete(self, mock_urlopen):
        not_found = HTTPError(
            url='https://example.supabase.co/storage/v1/object/leaveease-media/missing.pdf',
            code=404,
            msg='Not Found',
            hdrs=None,
            fp=io.BytesIO(b'{}'),
        )
        mock_urlopen.side_effect = [
            not_found,
            _MockHTTPResponse(status=200),
            _MockHTTPResponse(status=200, body=b'%PDF-1.4 sample'),
            _MockHTTPResponse(status=200, body=b'[]'),
        ]

        self.assertFalse(self.storage.exists('missing.pdf'))
        self.assertTrue(self.storage.exists('leave_documents/sample.pdf'))
        opened = self.storage._open('leave_documents/sample.pdf')
        self.assertEqual(opened.read(), b'%PDF-1.4 sample')
        self.storage.delete('leave_documents/sample.pdf')

    def test_auth_headers_omit_bearer_for_opaque_sb_secret_keys(self):
        opaque_storage = SupabaseStorage(
            supabase_url='https://example.supabase.co',
            service_key='sb_secret_opaque_key_without_jwt_dots',
            bucket='leaveease-media',
        )
        opaque_headers = opaque_storage._auth_headers()
        self.assertEqual(opaque_headers['apikey'], 'sb_secret_opaque_key_without_jwt_dots')
        self.assertNotIn('Authorization', opaque_headers)

        jwt_storage = SupabaseStorage(
            supabase_url='https://example.supabase.co',
            service_key='eyJhbGciOiJIUzI1NiJ9.payload.sig',
            bucket='leaveease-media',
        )
        jwt_headers = jwt_storage._auth_headers()
        self.assertEqual(jwt_headers['Authorization'], 'Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig')

    def test_build_protected_file_response_uses_storage_api_not_local_path(self):
        fake_field = SimpleNamespace(
            name='profile_photos/students/test.jpg',
            storage=self.storage,
            open=lambda mode='rb': ContentFile(b'jpeg-bytes', name='test.jpg'),
        )
        resp = build_protected_file_response(
            fake_field,
            default_mime='image/jpeg',
            not_found_message='Missing',
            cache_max_age=3600,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'image/jpeg')
        self.assertEqual(resp['Cache-Control'], 'private, max-age=3600')

        def _raise_missing(mode='rb'):
            raise FileNotFoundError('missing')

        missing_field = SimpleNamespace(
            name='profile_photos/students/missing.jpg',
            storage=self.storage,
            open=_raise_missing,
        )
        with self.assertRaises(Http404):
            build_protected_file_response(
                missing_field,
                default_mime='image/jpeg',
                not_found_message='Missing',
            )


class DatabaseStorageTests(TestCase):
    """Tests for persistent PostgreSQL/DB-backed media storage and ETag 304 responses."""

    def test_database_storage_roundtrip_upsert_and_delete(self):
        storage = DatabaseStorage()
        saved_name = storage.save('profile_photos/students/2026/12/test_avatar.jpg', ContentFile(b'avatar-bytes-v1'))
        self.assertEqual(saved_name, 'profile_photos/students/2026/12/test_avatar.jpg')
        self.assertTrue(storage.exists(saved_name))
        self.assertEqual(storage.size(saved_name), len(b'avatar-bytes-v1'))
        self.assertEqual(storage.open(saved_name, 'rb').read(), b'avatar-bytes-v1')

        # Overwrite / upsert via _save preserves path cleanly
        storage._save(saved_name, ContentFile(b'avatar-bytes-v2-updated'))
        self.assertEqual(StoredMediaFile.objects.filter(name=saved_name).count(), 1)
        self.assertEqual(storage.open(saved_name, 'rb').read(), b'avatar-bytes-v2-updated')

        # ETag & 304 Not Modified support
        fake_field = SimpleNamespace(
            name=saved_name,
            open=lambda mode='rb': storage.open(saved_name, mode),
        )
        req_miss = SimpleNamespace(META={})
        resp_200 = build_protected_file_response(
            fake_field,
            default_mime='image/jpeg',
            not_found_message='Missing',
            cache_max_age=86400,
            request=req_miss,
        )
        self.assertEqual(resp_200.status_code, 200)
        etag = resp_200['ETag']
        self.assertTrue(etag)

        req_hit = SimpleNamespace(META={'HTTP_IF_NONE_MATCH': etag})
        resp_304 = build_protected_file_response(
            fake_field,
            default_mime='image/jpeg',
            not_found_message='Missing',
            cache_max_age=86400,
            request=req_hit,
        )
        self.assertEqual(resp_304.status_code, 304)

        storage.delete(saved_name)
        self.assertFalse(storage.exists(saved_name))
