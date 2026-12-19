from email.message import EmailMessage
import aiosmtplib
from supportops.config import settings
from typing import Optional

async def send_email(
    to_email: str,
    subject: str,
    plain_body: str,
    html_body: Optional[str] = None,
):
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = settings.mail_from
    msg['To'] = to_email
    msg.set_content(plain_body)

    if html_body:
        msg.add_alternative(html_body, subtype="html")
    use_implicit_tls = settings.mail_use_tls and settings.mail_port == 465
    use_starttls = settings.mail_use_tls and settings.mail_port != 465

    try:
        async with aiosmtplib.SMTP(
            hostname=settings.mail_server,
            port=settings.mail_port,
            username=settings.mail_username or None,
            password=settings.mail_password.get_secret_value() or None,
            use_tls=use_implicit_tls,
            start_tls=use_starttls,
        ) as smtp:
            await smtp.send_message(msg)
            print(f"Email sent to {to_email} with subject {subject}")
    except Exception as e:
        print(f"Failed to send email to {to_email}: {e}")


async def send_password_reset_email(to_email:str, user_name: str, token: str):
    reset_link = f"http://localhost:8000/reset-password/{token}"
    plain_body = f"""Hello {user_name},

    Please use the following link to reset your password:
    {reset_link}

    If you did not request a password reset, please ignore this email.
    """
    html_body = f"""<p>Hello {user_name},</p>
    <p>Please use the following link to reset your password:</p>
    <p><a href="{reset_link}">Reset Password</a></p>
    <p>If you did not request a password reset, please ignore this email.</p>
    """
    await send_email(
        to_email,
        "Password Reset",
        plain_body,
        html_body
    )

