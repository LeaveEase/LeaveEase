"""
staff/urls.py
=============
URL configuration for the staff application (Mentor, Class Teacher, HOD).
"""

from django.urls import path
from . import views

app_name = 'staff'

urlpatterns = [
    # Fallback staff landing
    path('', views.mentor_overview, name='index'),

    # Mentor Dashboard Routes
    path('mentor/', views.mentor_overview, name='mentor_overview'),
    path('mentor/pending/', views.mentor_pending_requests, name='mentor_pending'),
    path('mentor/approved/', views.mentor_approved_requests, name='mentor_approved'),
    path('mentor/rejected/', views.mentor_rejected_requests, name='mentor_rejected'),
    path('mentor/reports/monthly/', views.mentor_monthly_report, name='mentor_monthly_report'),
    path('mentor/reports/monthly/submit/', views.mentor_monthly_report_submit, name='mentor_monthly_report_submit'),
    path('mentor/reports/three-month/', views.mentor_three_month_report, name='mentor_three_month_report'),
    path('mentor/reports/three-month/submit/', views.mentor_three_month_report_submit, name='mentor_three_month_report_submit'),
    path('mentor/students/', views.mentor_student_profiles, name='mentor_students'),

    # Detail & Review Routes (Mentor)
    path('mentor/students/<int:pk>/', views.mentor_student_detail, name='mentor_student_detail'),
    path('mentor/application/<int:pk>/', views.mentor_application_detail, name='mentor_application_detail'),

    # Class Teacher Dashboard Routes
    path('teacher/', views.teacher_overview, name='teacher_overview'),
    path('teacher/pending/', views.teacher_pending_requests, name='teacher_pending'),
    path('teacher/approved/', views.teacher_approved_requests, name='teacher_approved'),
    path('teacher/rejected/', views.teacher_rejected_requests, name='teacher_rejected'),
    path('teacher/reports/monthly/', views.teacher_monthly_report, name='teacher_monthly_report'),
    path('teacher/reports/monthly/submit/', views.teacher_monthly_report_submit, name='teacher_monthly_report_submit'),
    path('teacher/reports/three-month/', views.teacher_three_month_report, name='teacher_three_month_report'),
    path('teacher/reports/three-month/submit/', views.teacher_three_month_report_submit, name='teacher_three_month_report_submit'),
    path('teacher/students/', views.teacher_student_profiles, name='teacher_students'),

    # Detail & Review Routes (Class Teacher)
    path('teacher/students/<int:pk>/', views.teacher_student_detail, name='teacher_student_detail'),
    path('teacher/application/<int:pk>/', views.teacher_application_detail, name='teacher_application_detail'),

    # HOD Dashboard Routes (9 Core Sections & Detail/Edit Views)
    path('hod/', views.hod_overview, name='hod_overview'),
    path('hod/pending/', views.hod_pending_requests, name='hod_pending'),
    path('hod/approved/', views.hod_approved_requests, name='hod_approved'),
    path('hod/rejected/', views.hod_rejected_requests, name='hod_rejected'),
    path('hod/application/<int:pk>/', views.hod_application_detail, name='hod_application_detail'),
    path('hod/students/', views.hod_student_management, name='hod_students'),
    path('hod/students/<int:pk>/', views.hod_student_detail, name='hod_student_detail'),
    path('hod/students/<int:pk>/edit/', views.hod_student_edit, name='hod_student_edit'),
    path('hod/students/<int:pk>/lifecycle/<str:action>/', views.hod_student_lifecycle, name='hod_student_lifecycle'),
    path('hod/staff/', views.hod_staff_management, name='hod_staff'),
    path('hod/staff/<int:pk>/detail/', views.hod_staff_detail, name='hod_staff_detail'),
    path('hod/staff/<int:pk>/edit/', views.hod_staff_edit, name='hod_staff_edit'),
    path('hod/staff/<int:pk>/lifecycle/<str:action>/', views.hod_staff_lifecycle, name='hod_staff_lifecycle'),
    path('hod/staff/requests/', views.hod_staff_requests, name='hod_staff_requests'),
    path('hod/staff/requests/<int:pk>/review/', views.hod_review_staff_request, name='hod_review_staff_request'),
    path('hod/staff/create/', views.hod_create_staff, name='hod_create_staff'),
    path('hod/staff/assign/', views.hod_assign_staff, name='hod_assign_staff'),
    path('hod/calendar/', views.hod_calendar, name='hod_calendar'),
    path('hod/calendar/<int:pk>/edit/', views.hod_calendar_edit, name='hod_calendar_edit'),
    path('hod/calendar/<int:pk>/approve/', views.hod_calendar_approve, name='hod_calendar_approve'),
    path('hod/calendar/<int:pk>/reject/', views.hod_calendar_reject, name='hod_calendar_reject'),
    path('hod/calendar/<int:pk>/delete/', views.hod_calendar_delete, name='hod_calendar_delete'),
    path('hod/calendar/load-festivals/', views.hod_calendar_load_festivals, name='hod_calendar_load_festivals'),
    path('hod/calendar/sunday-working-day/', views.hod_calendar_sunday_working, name='hod_calendar_sunday_working'),
    path('hod/reports/', views.hod_reports, name='hod_reports'),
    path('hod/reports/received/', views.hod_received_reports, name='hod_received_reports'),
    path('hod/reports/received/<int:pk>/', views.hod_received_report_detail, name='hod_received_report_detail'),
    path('hod/reports/monthly/', views.hod_monthly_report, name='hod_monthly_report'),
    path('hod/reports/three-month/', views.hod_three_month_report, name='hod_three_month_report'),

    # Protected photographs, report downloads & proof document download
    path('reports/submission/<int:pk>/download/', views.report_submission_download, name='report_submission_download'),
    path('photo/<int:pk>/', views.staff_photo_view, name='staff_photo'),
    path('document/<int:pk>/download/', views.download_document, name='download_document'),
]
