"""
accounts/services/brevo_email.py
================================
Brevo Transactional Email API client for LeaveEase.

Endpoint:
    POST https://api.brevo.com/v3/smtp/email

Security:
- Credentials read strictly from environment variables:
    BREVO_API_KEY, BREVO_SENDER_EMAIL, BREVO_SENDER_NAME.
- Never hardcodes or logs API keys.
- Never exposes OTPs in error messages or application logs.
- Safe timeouts and exception handling.
"""

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Tuple

logger = logging.getLogger(__name__)

BREVO_API_ENDPOINT = "https://api.brevo.com/v3/smtp/email"
DEFAULT_SENDER_NAME = "LeaveEase - ASM Institution"
DEFAULT_SENDER_EMAIL = "leaveease03@gmail.com"
EMAIL_SUBJECT = "Your LeaveEase Account Verification OTP"
HTTP_TIMEOUT_SECONDS = 10


def get_brevo_config() -> Tuple[str, str, str]:
    """
    Retrieves and validates Brevo API credentials from environment variables.
    Returns (api_key, sender_email, sender_name).
    """
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    sender_email = os.environ.get("BREVO_SENDER_EMAIL", DEFAULT_SENDER_EMAIL).strip()
    sender_name = os.environ.get("BREVO_SENDER_NAME", DEFAULT_SENDER_NAME).strip()
    return api_key, sender_email, sender_name


def build_otp_email_html(otp: str, recipient_email: str) -> str:
    """
    Generates a professional HTML email template incorporating LeaveEase & ASM Institution branding.
    """
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{EMAIL_SUBJECT}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f4f7f6; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #2d3748; line-height: 1.6;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color: #f4f7f6; padding: 40px 15px;">
        <tr>
            <td align="center">
                <table role="presentation" width="100%" style="max-width: 560px; background-color: #ffffff; border-radius: 8px; overflow: hidden; box-shadow: 0 4px 6px rgba(0, 0, 0, 0.05); border: 1px solid #e2e8f0;">
                    <!-- Header -->
                    <tr>
                        <td style="background-color: #0072bc; padding: 28px 32px; text-align: center;">
                            <div style="font-size: 11px; font-weight: 700; letter-spacing: 1.5px; text-transform: uppercase; color: #e0f2fe; margin-bottom: 6px;">
                                Audyogik Shikshan Mandal (ASM Institution)
                            </div>
                            <h1 style="margin: 0; font-size: 26px; font-weight: 800; color: #ffffff; letter-spacing: -0.5px;">
                                Leave<span style="color: #48bb78;">Ease</span>
                            </h1>
                            <div style="font-size: 13px; color: #bae6fd; margin-top: 4px;">
                                College Leave &amp; Attendance Management System
                            </div>
                        </td>
                    </tr>
                    <!-- Body Content -->
                    <tr>
                        <td style="padding: 36px 32px;">
                            <p style="margin-top: 0; font-size: 15px; color: #2d3748;">
                                Dear User,
                            </p>
                            <p style="font-size: 15px; color: #4a5568;">
                                Welcome to <strong>LeaveEase - ASM Institution</strong>. Please use the verification code below to complete your authentication:
                            </p>
                            <!-- OTP Box -->
                            <div style="margin: 28px 0; text-align: center;">
                                <div style="display: inline-block; background-color: #f0fdf4; border: 2px dashed #48bb78; border-radius: 8px; padding: 18px 36px; text-align: center;">
                                    <div style="font-size: 11px; text-transform: uppercase; letter-spacing: 1.2px; color: #2f855a; font-weight: 700; margin-bottom: 6px;">
                                        One-Time Verification Code
                                    </div>
                                    <div style="font-size: 34px; font-weight: 800; letter-spacing: 8px; color: #0072bc; font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;">
                                        {otp}
                                    </div>
                                </div>
                            </div>
                            <!-- Security Notices -->
                            <div style="background-color: #eff6ff; border-left: 4px solid #0072bc; padding: 12px 16px; border-radius: 4px; margin-bottom: 24px;">
                                <p style="margin: 0; font-size: 13px; color: #1e3a8a;">
                                    &#9201; <strong>Validity:</strong> This OTP is valid for <strong>5 minutes</strong> and can only be used once.<br>
                                    &#128274; <strong>Security:</strong> Never share this code with anyone. Institutional staff will never ask for your OTP.
                                </p>
                            </div>
                            <p style="font-size: 13px; color: #718096; margin-bottom: 28px;">
                                If you did not request this account or verification, please ignore this email. No changes will be made to your account.
                            </p>
                            <div style="border-top: 1px solid #e2e8f0; padding-top: 20px;">
                                <p style="margin: 0; font-size: 13px; color: #4a5568;">
                                    Regards,<br>
                                    <strong>LeaveEase Team</strong><br>
                                    ASM Institution
                                </p>
                            </div>
                        </td>
                    </tr>
                    <!-- Footer -->
                    <tr>
                        <td style="background-color: #f8fafc; padding: 20px 32px; text-align: center; border-top: 1px solid #e2e8f0;">
                            <p style="margin: 0; font-size: 11px; color: #94a3b8;">
                                This is an automated transactional security message from LeaveEase (ASM Institution).<br>
                                Please do not reply directly to this email.
                            </p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""


def build_otp_email_text(otp: str) -> str:
    """
    Generates plain-text content required by email clients without HTML rendering.
    """
    return (
        "Dear User,\n\n"
        "Welcome to LeaveEase - ASM Institution.\n\n"
        "Your one-time verification code is:\n\n"
        f"{otp}\n\n"
        "This OTP is valid for 5 minutes and can only be used once.\n\n"
        "If you did not request this account, please ignore this email.\n\n"
        "Regards,\n"
        "LeaveEase Team\n"
        "ASM Institution\n"
    )


def _post_brevo_email(
    recipient_email: str,
    subject: str,
    html_content: str,
    text_content: str,
) -> Tuple[bool, str]:
    """
    Dispatches a transactional email via the Brevo HTTP API.
    Returns (success: bool, error_message: str).
    """
    api_key, sender_email, sender_name = get_brevo_config()

    if not api_key:
        logger.error("Brevo API key is not configured in environment (BREVO_API_KEY).")
        return False, "Email service is temporarily unavailable. Please contact the administrator."

    payload = {
        "sender": {
            "name": sender_name,
            "email": sender_email,
        },
        "to": [
            {
                "email": recipient_email,
            }
        ],
        "subject": subject,
        "htmlContent": html_content,
        "textContent": text_content,
    }

    headers = {
        "api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            BREVO_API_ENDPOINT,
            data=data,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status_code = response.getcode()
            if status_code in (200, 201, 202):
                logger.info("Successfully dispatched email via Brevo to %s", recipient_email)
                return True, ""
            logger.error("Brevo API returned non-success HTTP status %d", status_code)
            return False, "Failed to deliver email. Please try again."

    except urllib.error.HTTPError as http_err:
        try:
            raw_err = http_err.read().decode("utf-8", errors="replace")
            err_data = json.loads(raw_err)
            err_msg = err_data.get("message", "API request rejected")
        except Exception:
            err_msg = http_err.reason
        logger.error("Brevo HTTP error %d: %s", http_err.code, err_msg)
        return False, "Email service error. Please try again in a few moments."

    except urllib.error.URLError as url_err:
        logger.error("Brevo connection failed: %s", url_err.reason)
        return False, "Unable to reach email service. Please check your internet connection and try again."

    except TimeoutError:
        logger.error("Brevo API request timed out after %d seconds.", HTTP_TIMEOUT_SECONDS)
        return False, "Email service timed out. Please try again."

    except Exception:
        logger.exception("Unexpected error occurred while dispatching email via Brevo.")
        return False, "An unexpected error occurred while sending email. Please try again."


def send_otp_email(recipient_email: str, otp: str) -> Tuple[bool, str]:
    """
    Sends the OTP transactional email via the Brevo HTTP API.
    """
    return _post_brevo_email(
        recipient_email=recipient_email,
        subject=EMAIL_SUBJECT,
        html_content=build_otp_email_html(otp, recipient_email),
        text_content=build_otp_email_text(otp),
    )


def send_staff_approval_email(
    recipient_email: str,
    full_name: str,
    assigned_role_display: str,
) -> Tuple[bool, str]:
    """
    Sends a notification email via Brevo when an administrator approves a staff registration.
    """
    from html import escape
    safe_name = escape(full_name or "Faculty Member")
    safe_role = escape(assigned_role_display or "Staff")
    subject = "LeaveEase Staff Registration Approved – ASM Institution"
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:0;background-color:#f4f7f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:32px 15px;">
    <tr><td align="center">
      <table role="presentation" width="100%" style="max-width:560px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">
        <tr>
          <td style="background-color:#0f2b4c;padding:24px 32px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#cbd5e1;margin-bottom:4px;">ASM Institution</div>
            <h1 style="margin:0;font-size:24px;color:#ffffff;">Leave<span style="color:#22c55e;">Ease</span></h1>
          </td>
        </tr>
        <tr>
          <td style="padding:32px;">
            <p style="margin-top:0;">Dear <strong>{safe_name}</strong>,</p>
            <p>Your staff registration for <strong>LeaveEase (ASM Institution)</strong> has been <strong>approved</strong> by the administrator.</p>
            <p><strong>Assigned Role:</strong> {safe_role}</p>
            <div style="background:#f0fdf4;border-left:4px solid #16a34a;padding:12px 16px;border-radius:4px;margin:20px 0;">
              <strong>First-Time Login Instructions:</strong><br>
              A separate 6-digit one-time verification code (OTP) has been dispatched to your email. Use your registered email address as the username and the 6-digit OTP as your temporary password to sign in and set your own permanent password.
            </div>
            <p style="margin-bottom:0;">Regards,<br><strong>LeaveEase Administration</strong><br>ASM Institution</p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""
    text_content = (
        f"Dear {full_name or 'Faculty Member'},\n\n"
        "Your staff registration for LeaveEase (ASM Institution) has been approved by the administrator.\n"
        f"Assigned Role: {assigned_role_display}\n\n"
        "A separate 6-digit OTP has been sent to your email. Sign in with your registered email and the 6-digit OTP "
        "to set your permanent password.\n\n"
        "Regards,\nLeaveEase Administration\nASM Institution\n"
    )
    return _post_brevo_email(recipient_email, subject, html_content, text_content)


def send_leave_stage_notification_email(
    *,
    recipient_email: str,
    recipient_name: str,
    application_id: int,
    student_name: str,
    roll_number: str,
    stage_label: str,
    outcome_summary: str,
    remark: str = "",
) -> Tuple[bool, str]:
    """
    Sends a safe, non-blocking Brevo notification when a leave stage decision is recorded.
    Never logs credentials or exposes secrets; callers handle failed delivery gracefully.
    """
    from html import escape
    if not recipient_email or not recipient_email.strip():
        return False, "Recipient email address is unavailable."

    safe_recipient = escape(recipient_name or "User")
    safe_student = escape(student_name or "Student")
    safe_roll = escape(roll_number or "-")
    safe_stage = escape(stage_label)
    safe_outcome = escape(outcome_summary)
    safe_remark = escape(remark.strip()) if remark and remark.strip() else "No remarks recorded."

    subject = f"LeaveEase Leave Update (#{application_id}) – {stage_label}"
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:0;background-color:#f4f7f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:28px 14px;">
    <tr><td align="center">
      <table role="presentation" width="100%" style="max-width:560px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">
        <tr>
          <td style="background-color:#0f2b4c;padding:20px 28px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#cbd5e1;">ASM Institution</div>
            <h1 style="margin:4px 0 0;font-size:22px;color:#ffffff;">Leave<span style="color:#22c55e;">Ease</span></h1>
          </td>
        </tr>
        <tr>
          <td style="padding:26px 28px;">
            <p style="margin-top:0;">Dear <strong>{safe_recipient}</strong>,</p>
            <p>Leave application <strong>#{application_id}</strong> for <strong>{safe_student}</strong> (Roll No: <strong>{safe_roll}</strong>) has been updated at <strong>{safe_stage}</strong>.</p>
            <div style="background:#f8fafc;border-left:4px solid #0f2b4c;padding:12px 16px;border-radius:4px;margin:16px 0;">
              <div><strong>Status:</strong> {safe_outcome}</div>
              <div style="margin-top:6px;"><strong>Remarks:</strong> {safe_remark}</div>
            </div>
            <p style="font-size:13px;color:#64748b;margin-bottom:0;">Please log in to the LeaveEase portal to view complete details.<br><br>Regards,<br><strong>LeaveEase – ASM Institution</strong></p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""
    text_content = (
        f"Dear {recipient_name or 'User'},\n\n"
        f"Leave application #{application_id} for {student_name} (Roll No: {roll_number}) "
        f"has been updated at {stage_label}.\n"
        f"Status: {outcome_summary}\n"
        f"Remarks: {remark.strip() if remark and remark.strip() else 'No remarks recorded.'}\n\n"
        "Please log in to LeaveEase to view details.\n\n"
        "Regards,\nLeaveEase - ASM Institution\n"
    )
    return _post_brevo_email(recipient_email.strip(), subject, html_content, text_content)


def send_staff_rejection_email(
    recipient_email: str,
    full_name: str,
    remarks: str = "",
) -> Tuple[bool, str]:
    """
    Sends a safe rejection notification email via Brevo when an administrator rejects a staff registration.
    """
    from html import escape
    safe_name = escape(full_name or "Applicant")
    safe_remarks = escape(remarks.strip()) if remarks else "Please contact the institution administrator for further details."
    subject = "LeaveEase Staff Registration Update – ASM Institution"
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:0;background-color:#f4f7f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:32px 15px;">
    <tr><td align="center">
      <table role="presentation" width="100%" style="max-width:560px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">
        <tr>
          <td style="background-color:#0f2b4c;padding:24px 32px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#cbd5e1;margin-bottom:4px;">ASM Institution</div>
            <h1 style="margin:0;font-size:24px;color:#ffffff;">Leave<span style="color:#22c55e;">Ease</span></h1>
          </td>
        </tr>
        <tr>
          <td style="padding:32px;">
            <p style="margin-top:0;">Dear <strong>{safe_name}</strong>,</p>
            <p>Thank you for submitting your staff registration request for <strong>LeaveEase (ASM Institution)</strong>.</p>
            <p>After administrative review, your registration request could not be approved at this time.</p>
            <div style="background:#f8fafc;border-left:4px solid #64748b;padding:12px 16px;border-radius:4px;margin:20px 0;">
              <strong>Administrator Remarks:</strong><br>{safe_remarks}
            </div>
            <p style="margin-bottom:0;">Regards,<br><strong>LeaveEase Administration</strong><br>ASM Institution</p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""
    text_content = (
        f"Dear {full_name or 'Applicant'},\n\n"
        "Thank you for submitting your staff registration request for LeaveEase (ASM Institution).\n"
        "After administrative review, your registration request could not be approved at this time.\n"
        f"Administrator Remarks: {remarks.strip() if remarks else 'Please contact the institution administrator for further details.'}\n\n"
        "Regards,\nLeaveEase Administration\nASM Institution\n"
    )
    return _post_brevo_email(recipient_email, subject, html_content, text_content)


def send_leave_stage_notification_email(
    *,
    recipient_email: str,
    recipient_name: str,
    application_id: int,
    student_name: str,
    roll_number: str,
    stage_label: str,
    outcome_summary: str,
    remark: str = "",
) -> Tuple[bool, str]:
    """
    Sends a safe, non-blocking Brevo notification when a leave stage decision is recorded.
    Never logs credentials or exposes secrets; callers handle failed delivery gracefully.
    """
    from html import escape
    if not recipient_email or not recipient_email.strip():
        return False, "Recipient email address is unavailable."

    safe_recipient = escape(recipient_name or "User")
    safe_student = escape(student_name or "Student")
    safe_roll = escape(roll_number or "-")
    safe_stage = escape(stage_label)
    safe_outcome = escape(outcome_summary)
    safe_remark = escape(remark.strip()) if remark and remark.strip() else "No remarks recorded."

    subject = f"LeaveEase Leave Update (#{application_id}) – {stage_label}"
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:0;background-color:#f4f7f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:28px 14px;">
    <tr><td align="center">
      <table role="presentation" width="100%" style="max-width:560px;background:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">
        <tr>
          <td style="background-color:#0f2b4c;padding:20px 28px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#cbd5e1;">ASM Institution</div>
            <h1 style="margin:4px 0 0;font-size:22px;color:#ffffff;">Leave<span style="color:#22c55e;">Ease</span></h1>
          </td>
        </tr>
        <tr>
          <td style="padding:26px 28px;">
            <p style="margin-top:0;">Dear <strong>{safe_recipient}</strong>,</p>
            <p>Leave application <strong>#{application_id}</strong> for <strong>{safe_student}</strong> (Roll No: <strong>{safe_roll}</strong>) has been updated at <strong>{safe_stage}</strong>.</p>
            <div style="background:#f8fafc;border-left:4px solid #0f2b4c;padding:12px 16px;border-radius:4px;margin:16px 0;">
              <div><strong>Status:</strong> {safe_outcome}</div>
              <div style="margin-top:6px;"><strong>Remarks:</strong> {safe_remark}</div>
            </div>
            <p style="font-size:13px;color:#64748b;margin-bottom:0;">Please log in to the LeaveEase portal to view complete details.<br><br>Regards,<br><strong>LeaveEase – ASM Institution</strong></p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""
    text_content = (
        f"Dear {recipient_name or 'User'},\n\n"
        f"Leave application #{application_id} for {student_name} (Roll No: {roll_number}) "
        f"has been updated at {stage_label}.\n"
        f"Status: {outcome_summary}\n"
        f"Remarks: {remark.strip() if remark and remark.strip() else 'No remarks recorded.'}\n\n"
        "Please log in to LeaveEase to view details.\n\n"
        "Regards,\nLeaveEase - ASM Institution\n"
    )
    return _post_brevo_email(recipient_email.strip(), subject, html_content, text_content)
