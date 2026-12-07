"""
calendar_management/urls.py
============================
URL configuration for the ASM Institution Academic Calendar module.
"""

from django.urls import path
from . import views

app_name = 'calendar_management'

urlpatterns = [
    # Interactive Calendar Views (Month View, Year View, List View)
    path('', views.calendar_overview, name='overview'),
    path('holidays/', views.holidays_list, name='holidays'),
    path('teaching-days/', views.teaching_days_list, name='teaching_days'),

    # HOD Holiday Management Endpoints
    path('add/', views.create_calendar_date, name='create_date'),
    path('<int:pk>/edit/', views.edit_holiday, name='edit_holiday'),
    path('<int:pk>/approve/', views.approve_holiday, name='approve_holiday'),
    path('<int:pk>/reject/', views.reject_holiday, name='reject_holiday'),
    path('<int:pk>/delete/', views.delete_calendar_date, name='delete_date'),
    path('load-festivals/', views.load_indian_festivals_view, name='load_festivals'),
    path('sunday-working-day/', views.declare_sunday_working_day, name='sunday_working'),

    # JSON Date Status & Live Student Calendar API
    path('api/check-dates/', views.check_leave_dates_api, name='api_check_dates'),
    path('api/student-calendar/', views.api_student_calendar, name='api_student_calendar'),
]
