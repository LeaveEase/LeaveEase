"""
calendar_management/urls.py
============================
URL configuration for the ASM Institution Academic Calendar module.
"""

from django.urls import path
from . import views

app_name = 'calendar_management'

urlpatterns = [
    # Monthly ASM Institution Academic Calendar (visible to Student, Mentor, Class Teacher, HOD)
    path('', views.calendar_overview, name='overview'),
    path('holidays/', views.holidays_list, name='holidays'),
    path('teaching-days/', views.teaching_days_list, name='teaching_days'),

    # HOD Holiday Management Endpoints
    path('add/', views.create_calendar_date, name='create_date'),
    path('<int:pk>/edit/', views.edit_holiday, name='edit_holiday'),
    path('<int:pk>/delete/', views.delete_calendar_date, name='delete_date'),

    # JSON Date Status Inspection for Leave Application Form
    path('api/check-dates/', views.check_leave_dates_api, name='api_check_dates'),
]
