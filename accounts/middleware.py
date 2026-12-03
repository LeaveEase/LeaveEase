"""
accounts/middleware.py
======================
Enforces mandatory password updates after first OTP verification.

Security rules:
- Any authenticated user with ``is_password_set=False`` or ``request.session['requires_password_update']``
  is strictly confined to the Update Password workflow.
- Access to any dashboard, student module, staff module, leave management,
  attendance, or API endpoint is blocked until permanent password setup is complete.
"""

from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

from .models import is_unapproved_staff_user


class MandatoryPasswordUpdateMiddleware:
    """
    Middleware that intercepts requests from authenticated users who have not yet
    configured their permanent password, redirecting them to the Set Password page.
    Also blocks unapproved staff accounts from accessing protected views.
    """

    ALLOWED_PATH_PREFIXES = (
        '/accounts/set-password/',
        '/accounts/update-password/',
        '/accounts/logout/',
        '/static/',
        '/media/',
    )

    ASSET_PATH_PREFIXES = (
        '/static/',
        '/media/',
        '/favicon.ico',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        current_path = request.path
        if any(current_path.startswith(prefix) for prefix in self.ASSET_PATH_PREFIXES):
            return self.get_response(request)

        if request.user.is_authenticated:
            # Block deactivated or deleted users immediately (including students deactivated mid-session)
            if getattr(request.user, 'is_deleted', False) or (
                not request.user.is_active
                and getattr(request.user, 'is_password_set', True)
            ):
                logout(request)
                messages.error(request, "Your account is inactive or removed. Please contact the administrator.")
                return redirect('accounts:login')

            # Skip extra StaffRegistrationRequest query on lightweight photo fetches
            if (
                not current_path.startswith(('/students/photo/', '/staff/photo/'))
                and not request.user.is_superuser
                and request.user.role in ('MENTOR', 'CLASS_TEACHER', 'HOD')
            ):
                if not request.user.is_active or is_unapproved_staff_user(request.user):
                    logout(request)
                    messages.error(request, "Your staff account is not approved for access.")
                    return redirect('accounts:login')

            requires_pw_change = (
                request.session.get('requires_password_update', False)
                or not getattr(request.user, 'is_password_set', True)
            )

            if requires_pw_change:
                # Allow access only to set-password / update-password, logout, and static assets
                if not any(current_path.startswith(prefix) for prefix in self.ALLOWED_PATH_PREFIXES):
                    messages.warning(
                        request,
                        "You must set a permanent password before accessing your account dashboard.",
                    )
                    return redirect('accounts:set_password')

        return self.get_response(request)
