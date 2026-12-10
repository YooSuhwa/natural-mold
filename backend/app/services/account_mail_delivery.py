from dataclasses import dataclass
from email.message import EmailMessage

import httpx
from anyio.to_thread import run_sync

from app.config import settings
from app.exceptions import ExternalServiceError
from app.outbound.client import outbound_http_client


@dataclass(frozen=True, slots=True)
class AccountEmail:
    recipient: str
    subject: str
    text: str
    delivery_id: str


async def deliver(message: AccountEmail, *, sender: str, api_key: str) -> None:
    try:
        if settings.app_env != "production" and settings.account_mail_local_smtp_port:
            import smtplib

            def send_local() -> None:
                mail = EmailMessage()
                mail["From"] = sender
                mail["To"] = message.recipient
                mail["Subject"] = message.subject
                mail.set_content(message.text)
                with smtplib.SMTP(
                    "127.0.0.1", settings.account_mail_local_smtp_port, timeout=8
                ) as client:
                    client.send_message(mail)

            await run_sync(send_local)
            return

        async with outbound_http_client(timeout=8, https_only=True, ssrf_guard=True) as client:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Idempotency-Key": message.delivery_id,
                },
                json={
                    "from": sender,
                    "to": [message.recipient],
                    "subject": message.subject,
                    "text": message.text,
                },
            )
        response.raise_for_status()
    except (httpx.HTTPError, OSError):
        raise ExternalServiceError(
            "account_mail_send_failed", "메일을 전송하지 못했습니다. 발송 설정을 확인해 주세요."
        ) from None
