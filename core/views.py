"""
core/views.py
=============
Public website views for LeaveEase under ASM Institution.

Views:
- home_view: Complete public home page with hero, workflow, features, and benefits.
- about_view: Comprehensive About Us page detailing institutional mission, vision, and approval workflow.
- contact_view: Public Contact Us page with contact details and verified message submission form.
- privacy_view: Privacy policy statement.
- terms_view: Terms and conditions statement.
"""

import logging
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from .forms import ContactForm

logger = logging.getLogger(__name__)


def home_view(request):
    """
    Public Home Page for LeaveEase.
    """
    # Contextual target for the 'Apply for Leave' hero action
    try:
        is_student = request.user.is_authenticated and getattr(request.user, 'is_student', False)
    except Exception:
        is_student = False

    if is_student:
        apply_url = '/students/apply/'
    else:
        apply_url = '/accounts/login/?next=/students/apply/'

    context = {
        'active_nav': 'home',
        'apply_url': apply_url,
    }
    return render(request, 'public/home.html', context)


def about_view(request):
    """
    Public About Us Page detailing institutional background and governance.
    """
    context = {
        'active_nav': 'about',
    }
    return render(request, 'public/about.html', context)


def contact_view(request):
    """
    Public Contact Us Page handling inquiries and saving to MySQL.
    """
    if request.method == 'POST':
        form = ContactForm(request.POST)
        if form.is_valid():
            contact_msg = form.save()
            messages.success(
                request,
                f"Thank you, {contact_msg.full_name}! Your message regarding '{contact_msg.get_subject_display()}' "
                "has been received successfully. The ASM LeaveEase support desk will contact you soon."
            )
            return redirect('core:contact')
    else:
        form = ContactForm()

    context = {
        'active_nav': 'contact',
        'form': form,
    }
    return render(request, 'public/contact.html', context)


def privacy_view(request):
    """
    Public Privacy Policy page.
    """
    return render(request, 'public/privacy.html', {'active_nav': 'privacy'})


def terms_view(request):
    """
    Public Terms and Conditions page.
    """
    return render(request, 'public/terms.html', {'active_nav': 'terms'})


def csrf_failure_view(request, reason=''):
    """
    Renders a clean ASM LeaveEase recovery page on stale/missing CSRF submissions
    while preserving strict HTTP 403 rejection.
    """
    logger.warning("CSRF verification failed on %s: %s", request.path, reason)
    retry_url = request.get_full_path() if request.method == 'POST' and request.path else reverse('accounts:login')
    return render(request, '403_csrf.html', {'retry_url': retry_url, 'reason': reason}, status=403)

