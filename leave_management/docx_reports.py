"""
leave_management/docx_reports.py
================================
Authentic Microsoft Word (.docx) and PDF institutional report builders for
LeaveEase Monthly and Three-Month Leave Reporting.

Supports all 6 required institutional report variants:
1. Mentor Monthly Leave Report
2. Class Teacher Monthly Leave Report
3. HOD Consolidated Monthly Leave Report
4. Mentor Three-Month Leave Report
5. Class Teacher Three-Month Leave Report
6. HOD Consolidated Three-Month Leave Report
"""

from __future__ import annotations

import io
import os
import tempfile
from typing import Optional

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from fpdf import FPDF

from leave_management.charts import build_report_charts
from leave_management.models import LeaveApplication


NAVY_HEX = '0F2B4C'
ALT_ROW_HEX = 'F8FAFC'
BORDER_HEX = 'CBD5E1'
HEADER_TEXT_HEX = 'FFFFFF'

RGB_NAVY = RGBColor(15, 43, 76)
RGB_MUTED = RGBColor(100, 116, 139)
RGB_DARK = RGBColor(15, 23, 42)
RGB_GREEN = RGBColor(22, 101, 52)
RGB_RED = RGBColor(185, 28, 28)


VARIANT_META = {
    'MENTOR_MONTHLY': {
        'title': 'MONTHLY LEAVE MANAGEMENT REPORT (MENTOR)',
        'designation': 'Mentor',
        'subject_prefix': 'Submission of Monthly Student Leave Management Report',
        'is_three_month': False,
    },
    'CLASS_TEACHER_MONTHLY': {
        'title': 'MONTHLY CLASS LEAVE MANAGEMENT REPORT (CLASS TEACHER)',
        'designation': 'Class Teacher',
        'subject_prefix': 'Submission of Monthly Class Student Leave Management Report',
        'is_three_month': False,
    },
    'HOD_MONTHLY': {
        'title': 'DEPARTMENT CONSOLIDATED MONTHLY LEAVE REPORT (HOD)',
        'designation': 'Head of Department (HOD)',
        'subject_prefix': 'Consolidated Monthly Departmental Leave Management Report',
        'is_three_month': False,
    },
    'MENTOR_THREE_MONTH': {
        'title': 'THREE-MONTH LEAVE MANAGEMENT REPORT (MENTOR)',
        'designation': 'Mentor',
        'subject_prefix': 'Submission of Three-Month Student Leave Management Report',
        'is_three_month': True,
    },
    'CLASS_TEACHER_THREE_MONTH': {
        'title': 'THREE-MONTH CLASS LEAVE MANAGEMENT REPORT (CLASS TEACHER)',
        'designation': 'Class Teacher',
        'subject_prefix': 'Submission of Three-Month Class Student Leave Management Report',
        'is_three_month': True,
    },
    'HOD_THREE_MONTH': {
        'title': 'DEPARTMENT CONSOLIDATED THREE-MONTH LEAVE REPORT (HOD)',
        'designation': 'Head of Department (HOD)',
        'subject_prefix': 'Consolidated Three-Month Departmental Leave Management Report',
        'is_three_month': True,
    },
}


def _get_asm_logo_path() -> Optional[str]:
    candidate = os.path.join(settings.BASE_DIR, 'static', 'images', 'asm_logo.png')
    return candidate if os.path.exists(candidate) else None


def _set_cell_shading(cell, fill_hex: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def _set_cell_margins(cell, top=80, bottom=80, left=100, right=100):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement('w:tcMar')
    for side, val in (('top', top), ('bottom', bottom), ('left', left), ('right', right)):
        node = OxmlElement(f'w:{side}')
        node.set(qn('w:w'), str(val))
        node.set(qn('w:type'), 'dxa')
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table, color_hex: str = BORDER_HEX):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'  <w:left w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'  <w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'  <w:right w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def _set_row_repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement('w:tblHeader'))


def _set_row_cant_split(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement('w:cantSplit'))


def _add_page_number_fields(paragraph):
    """Adds real Word PAGE / NUMPAGES XML fields into footer paragraph."""
    run_pre = paragraph.add_run('ASM INSTITUTION | LeaveEase Leave Management System   |   Page ')
    run_pre.font.size = Pt(8.5)
    run_pre.font.color.rgb = RGB_MUTED

    fld_page = OxmlElement('w:fldSimple')
    fld_page.set(qn('w:instr'), 'PAGE')
    paragraph._p.append(fld_page)

    run_mid = paragraph.add_run(' of ')
    run_mid.font.size = Pt(8.5)
    run_mid.font.color.rgb = RGB_MUTED

    fld_total = OxmlElement('w:fldSimple')
    fld_total.set(qn('w:instr'), 'NUMPAGES')
    paragraph._p.append(fld_total)


def _format_approval_summary(approval_obj) -> str:
    if not approval_obj:
        return 'Pending'
    dt_str = (
        timezone.localtime(approval_obj.decision_date).strftime('%d-%b-%Y')
        if approval_obj.decision_date else ''
    )
    rem = (approval_obj.remark or '').strip()
    base = f"{approval_obj.get_decision_display()} ({dt_str})" if dt_str else approval_obj.get_decision_display()
    return f"{base}: {rem}" if rem else base


def build_leave_report_docx_bytes(
    *,
    report_data: dict,
    variant: str,
    prepared_by_name: str,
    department_name: str,
    reporting_period_label: str,
    submission_date_label: Optional[str] = None,
    version_label: str = 'Draft / Preview',
    staff_remarks: str = '',
    hod_review_name: str = 'Head of Department',
) -> bytes:
    """
    Generates a genuine multi-page ASM Institution Microsoft Word (.docx) document
    matching the 4-section specification in Module 8.
    """
    meta = VARIANT_META.get(variant, VARIANT_META['MENTOR_MONTHLY'])
    is_three_month = meta['is_three_month']
    s = report_data['summary']
    rows = report_data['records']
    gen_ts = timezone.localtime(timezone.now()).strftime('%d %B %Y, %I:%M %p IST')
    sub_date_str = submission_date_label or timezone.localtime(timezone.now()).strftime('%d %B %Y')

    doc = Document()

    # Configure standard A4 portrait margins & typography
    section = doc.sections[0]
    section.top_margin = Inches(0.65)
    section.bottom_margin = Inches(0.65)
    section.left_margin = Inches(0.6)
    section.right_margin = Inches(0.6)

    normal_style = doc.styles['Normal']
    normal_style.font.name = 'Calibri'
    normal_style.font.size = Pt(10)
    normal_style.font.color.rgb = RGB_DARK

    # Header & Footer
    header_p = section.header.paragraphs[0]
    header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    h_run = header_p.add_run(f"ASM INSTITUTION | {meta['title']} | {reporting_period_label}")
    h_run.font.size = Pt(8)
    h_run.font.color.rgb = RGB_MUTED

    footer_p = section.footer.paragraphs[0]
    footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_page_number_fields(footer_p)
    gen_p = section.footer.add_paragraph()
    gen_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    g_run = gen_p.add_run(f"Generated on: {gen_ts}")
    g_run.font.size = Pt(7.5)
    g_run.font.color.rgb = RGB_MUTED

    # =========================================================================
    # PAGE 1 – INSTITUTIONAL COVER / REPORT HEADER
    # =========================================================================
    logo_path = _get_asm_logo_path()
    if logo_path:
        p_logo = doc.add_paragraph()
        p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_logo.add_run().add_picture(logo_path, width=Inches(1.05))

    for text, size, bold, color in [
        ('ASM INSTITUTION', 20, True, RGB_NAVY),
        ('LEAVEEASE – STUDENT LEAVE MANAGEMENT SYSTEM', 12, True, RGB_MUTED),
        (meta['title'], 15, True, RGB_NAVY),
    ]:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(4)
        p.paragraph_format.space_after = Pt(4)
        r = p.add_run(text)
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color

    doc.add_paragraph().paragraph_format.space_after = Pt(6)

    cover_rows = [
        ('Reporting Period', reporting_period_label),
        ('Date Window', f"{report_data['period_start'].strftime('%d %b %Y')} to {report_data['period_end'].strftime('%d %b %Y')}"),
        ('Prepared By', prepared_by_name),
        ('Designation', meta['designation']),
        ('Department', department_name or 'All Authorized Departments'),
        ('Submission / Report Date', sub_date_str),
        ('Report Version / Status', version_label),
        ('Submitted To', 'THE HEAD OF DEPARTMENT (HOD), ASM INSTITUTION'),
    ]
    cover_tbl = doc.add_table(rows=len(cover_rows), cols=2)
    cover_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(cover_tbl)
    for idx, (lbl, val) in enumerate(cover_rows):
        row_obj = cover_tbl.rows[idx]
        _set_row_cant_split(row_obj)
        c0, c1 = row_obj.cells[0], row_obj.cells[1]
        c0.width = Inches(2.3)
        c1.width = Inches(4.8)
        _set_cell_shading(c0, ALT_ROW_HEX)
        _set_cell_margins(c0, 90, 90, 120, 120)
        _set_cell_margins(c1, 90, 90, 120, 120)
        p0 = c0.paragraphs[0]
        r0 = p0.add_run(lbl)
        r0.bold = True
        r0.font.color.rgb = RGB_NAVY
        p1 = c1.paragraphs[0]
        p1.add_run(str(val))

    subj_p = doc.add_paragraph()
    subj_p.paragraph_format.space_before = Pt(14)
    sr1 = subj_p.add_run('Subject: ')
    sr1.bold = True
    sr1.font.color.rgb = RGB_NAVY
    subj_p.add_run(f"{meta['subject_prefix']} for {reporting_period_label}.")

    if staff_remarks:
        rem_p = doc.add_paragraph()
        rem_p.paragraph_format.space_before = Pt(6)
        rr1 = rem_p.add_run('Prepared By Remarks: ')
        rr1.bold = True
        rem_p.add_run(staff_remarks)

    doc.add_page_break()

    # =========================================================================
    # PAGE 2 – EXECUTIVE SUMMARY & GRAPHICAL ANALYSIS
    # =========================================================================
    h_exec = doc.add_paragraph()
    hr = h_exec.add_run('EXECUTIVE SUMMARY & STATISTICAL ANALYSIS')
    hr.bold = True
    hr.font.size = Pt(14)
    hr.font.color.rgb = RGB_NAVY

    exec_items = [
        ('Students Covered in Scope', str(s.get('students_covered_count', 0))),
        ('Total Leave Applications Submitted', str(s['submitted_total'])),
        ('Final Approved Applications (HOD Approved)', str(s['submitted_approved'])),
        ('Final Rejected Applications', str(s['submitted_rejected'])),
        ('Pending Applications (Overall)', str(s['submitted_pending'])),
        ('Approved Leave Days (Submitted Apps)', f"{s['submitted_approved_days_display']} day(s)"),
        ('Approved Leave Days (Falling Within Period)', f"{s['leave_days_in_period_display']} day(s)"),
        ('Approval Rate [(Final Approved / Final Decided) x 100]', s.get('approval_rate_display', 'N/A')),
        ('Rejection Rate [(Final Rejected / Final Decided) x 100]', s.get('rejection_rate_display', 'N/A')),
        ('Pending Rate [(Pending / Total Submitted) x 100]', s.get('pending_rate_display', 'N/A')),
        ('Mentor Stage Decisions', f"Approved: {s.get('mentor_approved', 0)} | Rejected: {s.get('mentor_rejected', 0)} | Pending: {s.get('submitted_pending_mentor', 0)}"),
        ('Class Teacher Stage Decisions', f"Approved: {s.get('teacher_approved', 0)} | Rejected: {s.get('teacher_rejected', 0)} | Pending: {s.get('submitted_pending_teacher', 0)}"),
        ('HOD Stage Decisions', f"Approved: {s.get('hod_approved', 0)} | Rejected: {s.get('hod_rejected', 0)} | Pending: {s.get('submitted_pending_hod', 0)}"),
    ]

    att = s.get('absence', {})
    if att.get('available'):
        exec_items.append((
            'Absence Rate [(Recorded Absent / Scheduled Teaching Student-Days) x 100]',
            f"{att['absence_rate_display']} ({att['status_message']})",
        ))
    else:
        exec_items.append((
            'Attendance / Absence Rate Status',
            f"{att.get('status_message', 'Attendance data unavailable – Absence rate cannot be calculated.')} "
            f"(Leave Application Rate: {s.get('leave_application_rate_display', 'N/A')})",
        ))

    exec_tbl = doc.add_table(rows=len(exec_items) + 1, cols=2)
    exec_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(exec_tbl)
    _set_row_repeat_header(exec_tbl.rows[0])
    for col_idx, col_title in enumerate(('Key Performance Metric', 'Computed Value')):
        cell = exec_tbl.rows[0].cells[col_idx]
        _set_cell_shading(cell, NAVY_HEX)
        _set_cell_margins(cell, 80, 80, 100, 100)
        p = cell.paragraphs[0]
        r = p.add_run(col_title)
        r.bold = True
        r.font.size = Pt(9.5)
        r.font.color.rgb = RGBColor(255, 255, 255)

    for idx, (m_lbl, m_val) in enumerate(exec_items, start=1):
        row_obj = exec_tbl.rows[idx]
        _set_row_cant_split(row_obj)
        c0, c1 = row_obj.cells[0], row_obj.cells[1]
        c0.width = Inches(3.8)
        c1.width = Inches(3.3)
        if idx % 2 == 0:
            _set_cell_shading(c0, ALT_ROW_HEX)
            _set_cell_shading(c1, ALT_ROW_HEX)
        _set_cell_margins(c0, 65, 65, 100, 100)
        _set_cell_margins(c1, 65, 65, 100, 100)
        p0 = c0.paragraphs[0]
        r0 = p0.add_run(m_lbl)
        r0.bold = True
        r0.font.size = Pt(9)
        p1 = c1.paragraphs[0]
        r1 = p1.add_run(m_val)
        r1.font.size = Pt(9)

    # Month-by-Month table for Three-Month reports
    if is_three_month and s.get('monthly_breakdown'):
        pm = doc.add_paragraph()
        pm.paragraph_format.space_before = Pt(10)
        pmr = pm.add_run('THREE-MONTH BREAKDOWN')
        pmr.bold = True
        pmr.font.size = Pt(11.5)
        pmr.font.color.rgb = RGB_NAVY

        mb_rows = s['monthly_breakdown']
        mb_tbl = doc.add_table(rows=len(mb_rows) + 1, cols=6)
        mb_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(mb_tbl)
        _set_row_repeat_header(mb_tbl.rows[0])
        for ci, ct in enumerate(('Month', 'Submitted', 'Final Approved', 'Final Rejected', 'Pending', 'Approved Days')):
            cell = mb_tbl.rows[0].cells[ci]
            _set_cell_shading(cell, NAVY_HEX)
            _set_cell_margins(cell, 70, 70, 80, 80)
            rr = cell.paragraphs[0].add_run(ct)
            rr.bold = True
            rr.font.size = Pt(8.5)
            rr.font.color.rgb = RGBColor(255, 255, 255)
        for ri, m in enumerate(mb_rows, start=1):
            row_obj = mb_tbl.rows[ri]
            _set_row_cant_split(row_obj)
            vals = (m['label'], m['total'], m['approved'], m['rejected'], m['pending'], f"{m['approved_days_in_month_display']} d")
            for ci, v in enumerate(vals):
                c = row_obj.cells[ci]
                if ri % 2 == 0:
                    _set_cell_shading(c, ALT_ROW_HEX)
                _set_cell_margins(c, 60, 60, 80, 80)
                c.paragraphs[0].add_run(str(v)).font.size = Pt(8.5)

    # Embed Graphical Charts generated from the EXACT backend summary
    charts = build_report_charts(report_data, is_three_month=is_three_month)
    if charts:
        hc = doc.add_paragraph()
        hc.paragraph_format.space_before = Pt(12)
        hcr = hc.add_run('GRAPHICAL ANALYSIS')
        hcr.bold = True
        hcr.font.size = Pt(12)
        hcr.font.color.rgb = RGB_NAVY

        for ch in charts:
            cp = doc.add_paragraph()
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cp.paragraph_format.space_before = Pt(6)
            cp.paragraph_format.space_after = Pt(4)
            cp.add_run().add_picture(io.BytesIO(ch['png_bytes']), width=Inches(6.2))

    doc.add_page_break()

    # =========================================================================
    # PAGE 3 ONWARDS – DETAILED STUDENT RECORDS
    # =========================================================================
    hd = doc.add_paragraph()
    hdr = hd.add_run(f'DETAILED STUDENT LEAVE RECORDS ({len(rows)} APPLICATION(S))')
    hdr.bold = True
    hdr.font.size = Pt(13)
    hdr.font.color.rgb = RGB_NAVY

    if rows:
        headers = [
            'Sr.',
            'App ID',
            'Student Name',
            'Roll No.',
            'Class / Dept',
            'Leave Dates',
            'Days',
            'Mentor Decision',
            'Class Teacher Decision',
            'HOD Decision',
            'Final Status',
        ]
        det_tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
        det_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(det_tbl)
        _set_row_repeat_header(det_tbl.rows[0])

        col_widths = [0.35, 0.48, 1.05, 0.72, 0.68, 0.92, 0.42, 0.78, 0.78, 0.72, 0.75]
        for ci, title_txt in enumerate(headers):
            cell = det_tbl.rows[0].cells[ci]
            cell.width = Inches(col_widths[ci])
            _set_cell_shading(cell, NAVY_HEX)
            _set_cell_margins(cell, 70, 70, 50, 50)
            rr = cell.paragraphs[0].add_run(title_txt)
            rr.bold = True
            rr.font.size = Pt(7.5)
            rr.font.color.rgb = RGBColor(255, 255, 255)

        for idx, rec in enumerate(rows, start=1):
            app = rec.application
            st = rec.student
            row_obj = det_tbl.rows[idx]
            _set_row_cant_split(row_obj)
            dates_str = f"{app.from_date.strftime('%d-%b-%y')}\nto {app.to_date.strftime('%d-%b-%y')}\n({app.get_leave_type_display()})"
            dept_cls = f"{st.department.code if st.department else '-'}\nSec {st.section}\n({st.academic_year or st.batch})"
            vals = [
                str(idx),
                f"#{app.id}",
                st.user.get_full_name() or st.user.username,
                st.roll_number,
                dept_cls,
                dates_str,
                f"{rec.total_days_display}d",
                _format_approval_summary(rec.mentor_approval),
                _format_approval_summary(rec.teacher_approval),
                _format_approval_summary(rec.hod_approval),
                app.get_status_display(),
            ]
            for ci, v in enumerate(vals):
                c = row_obj.cells[ci]
                c.width = Inches(col_widths[ci])
                if idx % 2 == 0:
                    _set_cell_shading(c, ALT_ROW_HEX)
                _set_cell_margins(c, 55, 55, 45, 45)
                run = c.paragraphs[0].add_run(v)
                run.font.size = Pt(7.3)
                if ci == 10:
                    run.bold = True
                    if app.status == LeaveApplication.Status.APPROVED:
                        run.font.color.rgb = RGB_GREEN
                    elif app.status == LeaveApplication.Status.REJECTED:
                        run.font.color.rgb = RGB_RED

        # Detailed Application Reasons & Proof Document Summary
        h_rem = doc.add_paragraph()
        h_rem.paragraph_format.space_before = Pt(12)
        h_rem_r = h_rem.add_run('APPLICATION REASONS & SUPPORTING DOCUMENT DETAILS')
        h_rem_r.bold = True
        h_rem_r.font.size = Pt(11)
        h_rem_r.font.color.rgb = RGB_NAVY

        for rec in rows:
            app = rec.application
            st = rec.student
            rp = doc.add_paragraph()
            rp.paragraph_format.space_before = Pt(3)
            rp.paragraph_format.space_after = Pt(3)
            r_head = rp.add_run(
                f"App #{app.id} — {st.user.get_full_name() or st.user.username} ({st.roll_number}) "
                f"[Submitted: {timezone.localtime(app.created_at).strftime('%d-%b-%Y')} | "
                f"Docs: {rec.documents_count} attached] : "
            )
            r_head.bold = True
            r_head.font.size = Pt(8.5)
            r_body = rp.add_run(f"Reason: {app.reason}")
            r_body.font.size = Pt(8.5)
    else:
        ep = doc.add_paragraph('No leave applications recorded matching the selected reporting criteria.')
        ep.runs[0].font.color.rgb = RGB_MUTED

    # Staff-Wise Report Submission Status table for HOD consolidated reports
    if report_data.get('staff_submissions'):
        hs = doc.add_paragraph()
        hs.paragraph_format.space_before = Pt(12)
        hsr = hs.add_run('STAFF REPORT SUBMISSION STATUS')
        hsr.bold = True
        hsr.font.size = Pt(11.5)
        hsr.font.color.rgb = RGB_NAVY

        ss_list = report_data['staff_submissions']
        ss_tbl = doc.add_table(rows=len(ss_list) + 1, cols=6)
        ss_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(ss_tbl)
        _set_row_repeat_header(ss_tbl.rows[0])
        for ci, ct in enumerate(('Staff Name', 'Staff ID', 'Role', 'Dept / Class', 'Version', 'Submission Status')):
            cell = ss_tbl.rows[0].cells[ci]
            _set_cell_shading(cell, NAVY_HEX)
            _set_cell_margins(cell, 65, 65, 70, 70)
            rr = cell.paragraphs[0].add_run(ct)
            rr.bold = True
            rr.font.size = Pt(8.5)
            rr.font.color.rgb = RGBColor(255, 255, 255)
        for ri, st_row in enumerate(ss_list, start=1):
            row_obj = ss_tbl.rows[ri]
            _set_row_cant_split(row_obj)
            vals = (
                st_row['staff_name'],
                st_row['staff_id'],
                st_row['role_label'],
                f"{st_row['department_code']} / {st_row['assigned_division']}",
                f"v{st_row['version']}" if st_row['version'] else '-',
                st_row['status_label'],
            )
            for ci, v in enumerate(vals):
                c = row_obj.cells[ci]
                if ri % 2 == 0:
                    _set_cell_shading(c, ALT_ROW_HEX)
                _set_cell_margins(c, 55, 55, 70, 70)
                c.paragraphs[0].add_run(str(v)).font.size = Pt(8.3)

    doc.add_page_break()

    # =========================================================================
    # FINAL PAGE – DECLARATION AND SIGNATURES
    # =========================================================================
    h_dec = doc.add_paragraph()
    hdr_dec = h_dec.add_run('DECLARATION & OFFICIAL SIGNATURES')
    hdr_dec.bold = True
    hdr_dec.font.size = Pt(14)
    hdr_dec.font.color.rgb = RGB_NAVY

    decl_p = doc.add_paragraph(
        f"I hereby declare that the student leave records, decision remarks, and statistical summaries "
        f"presented in this {meta['title']} for the reporting period {reporting_period_label} have been "
        f"compiled directly from official ASM Institution LeaveEase database records and reflect verified "
        f"decisions recorded in accordance with institutional policy."
    )
    decl_p.paragraph_format.space_before = Pt(8)
    decl_p.paragraph_format.space_after = Pt(20)

    sig_tbl = doc.add_table(rows=1, cols=2)
    sig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(sig_tbl)
    _set_row_cant_split(sig_tbl.rows[0])

    left_cell = sig_tbl.rows[0].cells[0]
    right_cell = sig_tbl.rows[0].cells[1]
    left_cell.width = Inches(3.55)
    right_cell.width = Inches(3.55)
    _set_cell_margins(left_cell, 140, 140, 140, 140)
    _set_cell_margins(right_cell, 140, 140, 140, 140)

    lp = left_cell.paragraphs[0]
    lr1 = lp.add_run('Prepared By:\n\n')
    lr1.bold = True
    lr1.font.color.rgb = RGB_NAVY
    lp.add_run(
        f"Name: {prepared_by_name}\n\n"
        f"Designation: {meta['designation']}\n\n"
        f"Signature: ______________________\n\n"
        f"Date: {sub_date_str}"
    )

    rp = right_cell.paragraphs[0]
    rr1 = rp.add_run('Reviewed By:\n\n')
    rr1.bold = True
    rr1.font.color.rgb = RGB_NAVY
    rp.add_run(
        f"Name: {hod_review_name}\n\n"
        f"Designation: Head of Department\n\n"
        f"Signature: ______________________\n\n"
        f"Date: ______________________"
    )

    seal_p = doc.add_paragraph()
    seal_p.paragraph_format.space_before = Pt(28)
    sr = seal_p.add_run('Institution Seal: __________________')
    sr.bold = True
    sr.font.color.rgb = RGB_NAVY

    out_buf = io.BytesIO()
    doc.save(out_buf)
    return out_buf.getvalue()


def _pdf_safe(text: str) -> str:
    """Normalizes Unicode strings to clean Latin-1 safe characters for standard PDF fonts."""
    s = str(text or '').replace('\u2013', '-').replace('\u2014', '-').replace('\u2022', '*')
    return s.encode('latin-1', 'replace').decode('latin-1')


def build_leave_report_pdf_bytes(
    *,
    report_data: dict,
    variant: str,
    prepared_by_name: str,
    department_name: str,
    reporting_period_label: str,
) -> bytes:
    """Generates a clean downloadable institutional PDF report reusing the same metrics & charts."""
    meta = VARIANT_META.get(variant, VARIANT_META['MENTOR_MONTHLY'])
    is_three_month = meta['is_three_month']
    s = report_data['summary']
    rows = report_data['records']

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    logo_path = _get_asm_logo_path()
    if logo_path:
        try:
            pdf.image(logo_path, x=14, y=10, w=18)
        except Exception:
            pass

    pdf.set_font('Helvetica', 'B', 15)
    pdf.set_text_color(15, 43, 76)
    pdf.cell(0, 8, _pdf_safe('ASM INSTITUTION - LEAVEEASE'), new_x='LMARGIN', new_y='NEXT', align='C')
    pdf.set_font('Helvetica', 'B', 12)
    pdf.cell(0, 7, _pdf_safe(meta['title']), new_x='LMARGIN', new_y='NEXT', align='C')
    pdf.set_font('Helvetica', '', 9.5)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(
        0,
        6,
        _pdf_safe(f"Period: {reporting_period_label} | Prepared By: {prepared_by_name} ({meta['designation']}) | Dept: {department_name}"),
        new_x='LMARGIN',
        new_y='NEXT',
        align='C',
    )
    pdf.ln(5)

    # Executive Summary Table
    pdf.set_font('Helvetica', 'B', 11)
    pdf.set_text_color(15, 43, 76)
    pdf.cell(0, 7, 'Executive Summary & Rates', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(15, 23, 42)
    att = s.get('absence', {})
    summary_pairs = [
        ('Students Covered', str(s.get('students_covered_count', 0))),
        ('Total Submitted Applications', str(s['submitted_total'])),
        ('Final Approved / Final Rejected / Pending', f"{s['submitted_approved']} / {s['submitted_rejected']} / {s['submitted_pending']}"),
        ('Approved Leave Days (In Period / Submitted)', f"{s['leave_days_in_period_display']} d / {s['submitted_approved_days_display']} d"),
        ('Approval Rate / Rejection Rate / Pending Rate', f"{s.get('approval_rate_display', 'N/A')} / {s.get('rejection_rate_display', 'N/A')} / {s.get('pending_rate_display', 'N/A')}"),
        ('Mentor Decisions (Approved/Rejected/Pending)', f"{s.get('mentor_approved', 0)} / {s.get('mentor_rejected', 0)} / {s.get('submitted_pending_mentor', 0)}"),
        ('Class Teacher Decisions (Approved/Rejected/Pending)', f"{s.get('teacher_approved', 0)} / {s.get('teacher_rejected', 0)} / {s.get('submitted_pending_teacher', 0)}"),
        ('Attendance / Absence Rate', att.get('absence_rate_display') if att.get('available') else att.get('status_message', 'N/A')),
    ]
    for lbl, val in summary_pairs:
        pdf.set_font('Helvetica', 'B', 8.5)
        pdf.cell(85, 6, _pdf_safe(lbl), border=1)
        pdf.set_font('Helvetica', '', 8.5)
        pdf.cell(105, 6, _pdf_safe(val)[:85], border=1, new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)

    # Charts
    charts = build_report_charts(report_data, is_three_month=is_three_month)
    for ch in charts[:4]:
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tmp:
            tmp.write(ch['png_bytes'])
            tmp_path = tmp.name
        try:
            if pdf.get_y() > 195:
                pdf.add_page()
            pdf.image(tmp_path, x=15, w=180)
            pdf.ln(3)
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    # Detailed Applications
    pdf.add_page()
    pdf.set_font('Helvetica', 'B', 11)
    pdf.set_text_color(15, 43, 76)
    pdf.cell(0, 7, f'Detailed Student Leave Records ({len(rows)})', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font('Helvetica', 'B', 7.5)
    col_ws = [13, 36, 22, 34, 13, 34, 38]
    for h_txt, cw in zip(('ID', 'Student Name', 'Roll No', 'Dates', 'Days', 'Mentor / CT', 'Final Status'), col_ws):
        pdf.cell(cw, 6, h_txt, border=1)
    pdf.ln()

    pdf.set_font('Helvetica', '', 7.2)
    pdf.set_text_color(15, 23, 42)
    for rec in rows:
        app = rec.application
        st = rec.student
        m_txt = rec.mentor_approval.get_decision_display() if rec.mentor_approval else 'Pending'
        t_txt = rec.teacher_approval.get_decision_display() if rec.teacher_approval else 'Pending'
        row_vals = [
            f"#{app.id}",
            (st.user.get_full_name() or st.user.username)[:22],
            st.roll_number[:13],
            f"{app.from_date.strftime('%d/%m')} - {app.to_date.strftime('%d/%m/%y')}",
            f"{rec.total_days_display}d",
            f"M:{m_txt[:4]} CT:{t_txt[:4]}",
            app.get_status_display()[:24],
        ]
        for v, cw in zip(row_vals, col_ws):
            pdf.cell(cw, 5.5, _pdf_safe(v), border=1)
        pdf.ln()

    raw_out = pdf.output()
    return bytes(raw_out)


def build_docx_http_response(docx_bytes: bytes, *, filename_stem: str) -> HttpResponse:
    response = HttpResponse(
        docx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename_stem}.docx"'
    return response


def build_pdf_http_response(pdf_bytes: bytes, *, filename_stem: str) -> HttpResponse:
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename_stem}.pdf"'
    return response
