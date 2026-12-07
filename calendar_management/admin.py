"""
calendar_management/admin.py
============================
Admin configuration for AcademicCalendar model.
"""

from django.contrib import admin
from .models import AcademicCalendar, AcademicCalendarAuditLog


@admin.register(AcademicCalendar)
class AcademicCalendarAdmin(admin.ModelAdmin):
    list_display = (
        'title',
        'holiday_category',
        'approval_status',
        'day_type',
        'calendar_date',
        'is_teaching_day',
        'is_holiday',
        'department',
        'maintained_by',
        'created_at',
    )
    list_filter = ('holiday_category', 'approval_status', 'day_type', 'is_teaching_day', 'is_holiday', 'department')
    search_fields = ('title', 'description', 'holiday_info', 'teaching_day_info', 'maintained_by__username')


@admin.register(AcademicCalendarAuditLog)
class AcademicCalendarAuditLogAdmin(admin.ModelAdmin):
    list_display = ('action', 'entry_title_snapshot', 'entry_date_snapshot', 'actor', 'created_at')
    list_filter = ('action', 'created_at')
    search_fields = ('entry_title_snapshot', 'actor__username', 'reason')
