"""
URL configuration for LeaveEase project.

Routes top-level URLs to each modular application.
"""

from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView
from accounts import views as account_views

urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url='/static/images/asm_logo.png', permanent=False)),
    path('admin/', admin.site.urls),

    # Modular Applications
    path('accounts/', include('accounts.urls')),
    path('students/', include('students.urls')),
    path('staff/', include('staff.urls')),
    path('leave-management/', include('leave_management.urls')),
    path('calendar/', include('calendar_management.urls')),
    path('reports/', include('reports.urls')),

    # Public Website (Home, About Us, Contact Us)
    path('', include('core.urls')),
]
