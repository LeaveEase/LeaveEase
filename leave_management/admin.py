"""
leave_management/admin.py
=========================
Admin configuration for LeaveApplication, LeaveDocument, and Approval models.
"""

from django.contrib import admin
from .models import LeaveApplication, LeaveDocument, Approval, MonthlyLeaveReportSubmission


class LeaveDocumentInline(admin.TabularInline):
    model = LeaveDocument
    extra = 0
    readonly_fields = ('file_name', 'file_size', 'created_at')


class ApprovalInline(admin.TabularInline):
    model = Approval
    extra = 0
    readonly_fields = ('level', 'authority', 'decision', 'remark', 'decision_date')


@admin.register(LeaveApplication)
class LeaveApplicationAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'leave_type', 'from_date', 'to_date', 'status', 'created_at')
    list_filter = ('status', 'leave_type', 'created_at')
    search_fields = ('student__roll_number', 'student__user__username', 'student__user__first_name', 'reason')
    inlines = [LeaveDocumentInline, ApprovalInline]
    readonly_fields = ('created_at', 'updated_at')


@admin.register(LeaveDocument)
class LeaveDocumentAdmin(admin.ModelAdmin):
    list_display = ('id', 'application', 'file_name', 'file_size', 'created_at')
    search_fields = ('file_name', 'application__student__roll_number')


@admin.register(Approval)
class ApprovalAdmin(admin.ModelAdmin):
    list_display = ('id', 'application', 'level', 'authority', 'decision', 'decision_date')
    list_filter = ('level', 'decision', 'decision_date')
    search_fields = ('application__student__roll_number', 'authority__username', 'remark')


@admin.register(MonthlyLeaveReportSubmission)
class MonthlyLeaveReportSubmissionAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'submitted_by', 'staff_role', 'department', 'reporting_month',
        'reporting_year', 'version', 'is_latest', 'status', 'submitted_at', 'reviewed_at',
    )
    list_filter = ('staff_role', 'status', 'reporting_year', 'reporting_month', 'is_latest')
    search_fields = ('submitted_by__username', 'submitted_by__first_name', 'report_filename', 'hod_remarks')
