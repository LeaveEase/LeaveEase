"""
leave_management/charts.py
==========================
Pure-Pillow institutional chart renderer producing crisp PNG charts shared
between the HTML reporting dashboards, Microsoft Word (.docx) reports, and PDFs.

Using one backend chart builder guarantees 100% numeric consistency across every
dashboard metric card, inline chart, and exported document.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from typing import Iterable

from django.core.cache import cache
from PIL import Image, ImageDraw, ImageFont


# Institutional LeaveEase Colour Palette
NAVY = (15, 43, 76)
BLUE = (0, 114, 188)
GREEN = (22, 163, 74)
RED = (220, 38, 38)
AMBER = (217, 119, 6)
PURPLE = (109, 40, 217)
SLATE = (100, 116, 139)
LIGHT_BG = (248, 250, 252)
CARD_BG = (255, 255, 255)
BORDER = (226, 232, 240)
TEXT_DARK = (15, 23, 42)
GRID_LINE = (226, 232, 240)


def _load_font(size: int, *, bold: bool = False):
    candidates = (
        ['arialbd.ttf', 'DejaVuSans-Bold.ttf']
        if bold
        else ['arial.ttf', 'DejaVuSans.ttf']
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _new_canvas(title: str, subtitle: str, width: int = 760, height: int = 380):
    img = Image.new('RGB', (width, height), CARD_BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, width - 1, height - 1], outline=BORDER, width=2)
    draw.rectangle([0, 0, width - 1, 56], fill=NAVY)
    font_title = _load_font(18, bold=True)
    font_sub = _load_font(12, bold=False)
    draw.text((18, 10), title[:62], fill=(255, 255, 255), font=font_title)
    draw.text((18, 34), subtitle[:88], fill=(203, 213, 225), font=font_sub)
    return img, draw


def _to_png_entry(key: str, title: str, subtitle: str, img: Image.Image) -> dict:
    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    png_bytes = buf.getvalue()
    b64 = base64.b64encode(png_bytes).decode('ascii')
    return {
        'key': key,
        'title': title,
        'subtitle': subtitle,
        'png_bytes': png_bytes,
        'data_uri': f'data:image/png;base64,{b64}',
    }


def _draw_vertical_bar_chart(
    *,
    title: str,
    subtitle: str,
    bars: list[tuple[str, float, tuple[int, int, int], str]],
    max_override: float | None = None,
) -> Image.Image:
    width, height = 760, 380
    img, draw = _new_canvas(title, subtitle, width, height)
    font_lbl = _load_font(13, bold=True)
    font_val = _load_font(14, bold=True)
    font_axis = _load_font(11)

    plot_left, plot_right = 68, width - 36
    plot_top, plot_bottom = 86, height - 62
    plot_h = plot_bottom - plot_top
    plot_w = plot_right - plot_left

    max_val = max_override if max_override is not None else max([v for _, v, _, _ in bars] + [1.0])
    if max_val <= 0:
        max_val = 1.0

    # Grid lines
    for step in range(5):
        frac = step / 4.0
        y = int(plot_bottom - frac * plot_h)
        draw.line([(plot_left, y), (plot_right, y)], fill=GRID_LINE, width=1)
        tick_val = max_val * frac
        tick_str = f'{tick_val:.0f}' if max_val >= 4 else f'{tick_val:.1f}'
        draw.text((16, y - 7), tick_str, fill=SLATE, font=font_axis)

    draw.line([(plot_left, plot_top), (plot_left, plot_bottom)], fill=SLATE, width=2)
    draw.line([(plot_left, plot_bottom), (plot_right, plot_bottom)], fill=SLATE, width=2)

    n = max(len(bars), 1)
    slot_w = plot_w / n
    bar_w = min(84, int(slot_w * 0.56))

    for i, (label, val, color, display_val) in enumerate(bars):
        cx = int(plot_left + (i + 0.5) * slot_w)
        x0 = cx - bar_w // 2
        x1 = cx + bar_w // 2
        bar_h = int((max(val, 0) / max_val) * plot_h)
        y0 = max(plot_top, plot_bottom - bar_h)
        if bar_h > 0:
            draw.rectangle([x0, y0, x1, plot_bottom], fill=color)
        else:
            draw.rectangle([x0, plot_bottom - 3, x1, plot_bottom], fill=color)

        draw.text((max(x0, cx - len(display_val) * 4), max(plot_top - 18, y0 - 20)), display_val, fill=TEXT_DARK, font=font_val)
        short_lbl = label[:16]
        draw.text((max(plot_left, cx - len(short_lbl) * 3 - 4), plot_bottom + 12), short_lbl, fill=TEXT_DARK, font=font_lbl)

    return img


def _draw_grouped_bar_chart(
    *,
    title: str,
    subtitle: str,
    groups: list[str],
    series: list[tuple[str, list[float], tuple[int, int, int]]],
) -> Image.Image:
    width, height = 760, 400
    img, draw = _new_canvas(title, subtitle, width, height)
    font_lbl = _load_font(12, bold=True)
    font_val = _load_font(11, bold=True)
    font_axis = _load_font(11)

    # Legend strip at top of plot
    lx = 24
    for s_name, _, s_col in series:
        draw.rectangle([lx, 66, lx + 14, 80], fill=s_col)
        draw.text((lx + 20, 65), s_name, fill=TEXT_DARK, font=font_lbl)
        lx += 28 + len(s_name) * 8

    plot_left, plot_right = 64, width - 30
    plot_top, plot_bottom = 98, height - 58
    plot_h = plot_bottom - plot_top
    plot_w = plot_right - plot_left

    all_vals = [v for _, vals, _ in series for v in vals]
    max_val = max(all_vals + [1.0])

    for step in range(5):
        frac = step / 4.0
        y = int(plot_bottom - frac * plot_h)
        draw.line([(plot_left, y), (plot_right, y)], fill=GRID_LINE, width=1)
        tick_str = f'{int(round(max_val * frac))}'
        draw.text((16, y - 7), tick_str, fill=SLATE, font=font_axis)

    draw.line([(plot_left, plot_top), (plot_left, plot_bottom)], fill=SLATE, width=2)
    draw.line([(plot_left, plot_bottom), (plot_right, plot_bottom)], fill=SLATE, width=2)

    g_count = max(len(groups), 1)
    s_count = max(len(series), 1)
    g_slot = plot_w / g_count
    sub_w = min(36, int((g_slot * 0.72) / s_count))

    for gi, g_label in enumerate(groups):
        gx_center = plot_left + (gi + 0.5) * g_slot
        total_grp_w = s_count * sub_w + (s_count - 1) * 4
        start_x = int(gx_center - total_grp_w / 2)

        for si, (_, vals, col) in enumerate(series):
            val = vals[gi] if gi < len(vals) else 0
            x0 = start_x + si * (sub_w + 4)
            x1 = x0 + sub_w
            bh = int((max(val, 0) / max_val) * plot_h)
            y0 = max(plot_top, plot_bottom - bh)
            if bh > 0:
                draw.rectangle([x0, y0, x1, plot_bottom], fill=col)
            else:
                draw.rectangle([x0, plot_bottom - 2, x1, plot_bottom], fill=col)
            v_str = str(int(val)) if float(val).is_integer() else f'{val:.1f}'
            draw.text((x0 + 2, max(plot_top - 14, y0 - 15)), v_str, fill=TEXT_DARK, font=font_val)

        draw.text((max(plot_left, int(gx_center - len(g_label) * 3 - 4)), plot_bottom + 12), g_label[:20], fill=TEXT_DARK, font=font_lbl)

    return img


def _draw_horizontal_bar_chart(
    *,
    title: str,
    subtitle: str,
    rows: list[tuple[str, float, tuple[int, int, int], str]],
) -> Image.Image:
    width, height = 760, max(320, 120 + len(rows) * 46)
    img, draw = _new_canvas(title, subtitle, width, height)
    font_lbl = _load_font(12, bold=True)
    font_val = _load_font(12, bold=True)

    if not rows:
        draw.text((40, 140), 'No records available in this reporting period.', fill=SLATE, font=font_lbl)
        return img

    max_val = max([v for _, v, _, _ in rows] + [1.0])
    left_label_w = 220
    bar_max_w = width - left_label_w - 110
    y_start = 82

    for idx, (lbl, val, col, disp) in enumerate(rows):
        y = y_start + idx * 44
        draw.text((22, y + 6), lbl[:28], fill=TEXT_DARK, font=font_lbl)
        bw = max(6, int((max(val, 0) / max_val) * bar_max_w)) if val > 0 else 4
        draw.rectangle([left_label_w, y + 2, left_label_w + bw, y + 26], fill=col)
        draw.text((left_label_w + bw + 10, y + 6), disp, fill=TEXT_DARK, font=font_val)

    return img


def build_report_charts(report_data: dict, *, is_three_month: bool = False) -> list[dict]:
    """
    Generates all standardized institutional charts directly from report_data['summary']
    so HTML dashboards and Word (.docx) reports always match identically.
    Caches rendered PNG chart entries briefly per metrics signature to speed up report views.
    """
    s = report_data['summary']
    period_str = f"{report_data['period_start'].strftime('%d %b %Y')} to {report_data['period_end'].strftime('%d %b %Y')}"
    sig_payload = json.dumps(
        {
            'p': period_str,
            '3m': is_three_month,
            'tot': s.get('submitted_total'),
            'app': s.get('submitted_approved'),
            'rej': s.get('submitted_rejected'),
            'pen': s.get('submitted_pending'),
            'ma': s.get('mentor_approved'),
            'mr': s.get('mentor_rejected'),
            'pm': s.get('submitted_pending_mentor'),
            'ta': s.get('teacher_approved'),
            'tr': s.get('teacher_rejected'),
            'pt': s.get('submitted_pending_teacher'),
            'ha': s.get('hod_approved'),
            'hr': s.get('hod_rejected'),
            'ph': s.get('submitted_pending_hod'),
            'mb': s.get('monthly_breakdown', []),
            'tp': s.get('trend_points', []),
            'slb': s.get('student_leave_breakdown', [])[:8],
        },
        default=str,
        sort_keys=True,
    )
    chart_cache_key = f"leave_charts_v1:{hashlib.md5(sig_payload.encode('utf-8')).hexdigest()}"
    cached_charts = cache.get(chart_cache_key)
    if cached_charts is not None:
        return [dict(item) for item in cached_charts]

    charts: list[dict] = []

    # Chart 1: Approved vs Rejected vs Pending Applications
    img_outcomes = _draw_vertical_bar_chart(
        title='Leave Applications Outcome Summary',
        subtitle=f'Final outcomes of applications submitted ({period_str})',
        bars=[
            ('Submitted', float(s['submitted_total']), BLUE, str(s['submitted_total'])),
            ('Final Approved', float(s['submitted_approved']), GREEN, str(s['submitted_approved'])),
            ('Final Rejected', float(s['submitted_rejected']), RED, str(s['submitted_rejected'])),
            ('Pending', float(s['submitted_pending']), AMBER, str(s['submitted_pending'])),
        ],
    )
    charts.append(_to_png_entry('outcome_summary', 'Approved vs Rejected vs Pending Applications', period_str, img_outcomes))

    # Chart 2: Approval Rate, Rejection Rate & Pending Rate (%)
    app_r = float(s['approval_rate']) if s.get('approval_rate') is not None else 0.0
    rej_r = float(s['rejection_rate']) if s.get('rejection_rate') is not None else 0.0
    pen_r = float(s['pending_rate']) if s.get('pending_rate') is not None else 0.0
    img_rates = _draw_vertical_bar_chart(
        title='Approval, Rejection & Pending Rates (%)',
        subtitle='Approval/Rejection Rate = (Outcome / Final Decided) x 100 | Pending Rate = (Pending / Total) x 100',
        bars=[
            ('Approval Rate', app_r, GREEN, s.get('approval_rate_display', 'N/A')),
            ('Rejection Rate', rej_r, RED, s.get('rejection_rate_display', 'N/A')),
            ('Pending Rate', pen_r, AMBER, s.get('pending_rate_display', 'N/A')),
        ],
        max_override=100.0,
    )
    charts.append(_to_png_entry('rates_breakdown', 'Approval, Rejection & Pending Rate (%)', period_str, img_rates))

    # Chart 3: Mentor, Class Teacher & HOD Stage Decision Analysis
    img_stages = _draw_grouped_bar_chart(
        title='Authority Decision Analysis (Mentor vs Class Teacher vs HOD)',
        subtitle='Distinct stage-level decisions (intermediate stage approval != final approval)',
        groups=['Mentor Stage', 'Class Teacher Stage', 'HOD Stage'],
        series=[
            ('Approved', [s.get('mentor_approved', 0), s.get('teacher_approved', 0), s.get('hod_approved', 0)], GREEN),
            ('Rejected', [s.get('mentor_rejected', 0), s.get('teacher_rejected', 0), s.get('hod_rejected', 0)], RED),
            ('Pending', [s.get('submitted_pending_mentor', 0), s.get('submitted_pending_teacher', 0), s.get('submitted_pending_hod', 0)], AMBER),
        ],
    )
    charts.append(_to_png_entry('stage_decisions', 'Mentor, Class Teacher & HOD Decision Analysis', period_str, img_stages))

    # Chart 4: Monthly Trend OR Three-Month Month-by-Month Comparison
    if is_three_month and len(s.get('monthly_breakdown', [])) > 1:
        mb = s['monthly_breakdown']
        img_trend = _draw_grouped_bar_chart(
            title='Three-Month Month-Wise Leave Comparison',
            subtitle='Applications submitted, approved, rejected & pending across the 3-month sequence',
            groups=[m['short_label'] for m in mb],
            series=[
                ('Submitted', [m['total'] for m in mb], BLUE),
                ('Approved', [m['approved'] for m in mb], GREEN),
                ('Rejected', [m['rejected'] for m in mb], RED),
                ('Pending', [m['pending'] for m in mb], AMBER),
            ],
        )
        charts.append(_to_png_entry('trend_series', 'Three-Month Month-Wise Comparison Chart', period_str, img_trend))
    else:
        t_pts = s.get('trend_points', [])
        img_trend = _draw_vertical_bar_chart(
            title='Monthly Leave Application Trend',
            subtitle=f'Weekly distribution of leave applications submitted ({period_str})',
            bars=[(lbl, float(cnt), BLUE, str(cnt)) for lbl, cnt in t_pts],
        )
        charts.append(_to_png_entry('trend_series', 'Monthly Leave Application Trend', period_str, img_trend))

    # Chart 5: Student-Wise Approved Leave-Day Analysis (Top 8 students in scope)
    st_rows = [
        (
            f"{item['roll_number']} - {item['student_name']}",
            item['requested_days_float'],
            PURPLE if item['approved_days_float'] > 0 else SLATE,
            f"{item['approved_days_display']}d appr / {item['requested_days_display']}d req",
        )
        for item in s.get('student_leave_breakdown', [])[:8]
    ]
    if st_rows:
        img_students = _draw_horizontal_bar_chart(
            title='Student-Wise Leave-Day Analysis',
            subtitle='Approved vs Requested leave days per student in authorized scope',
            rows=st_rows,
        )
        charts.append(_to_png_entry('student_leave_days', 'Student-Wise Leave-Day Analysis', period_str, img_students))

    cache.set(chart_cache_key, charts, timeout=120)
    return charts
