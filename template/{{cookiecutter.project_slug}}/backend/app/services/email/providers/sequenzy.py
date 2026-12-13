{%- if cookiecutter.enable_email %}
"""Sequenzy email provider."""

import html
import logging
import uuid

import httpx

from app.services.email.providers.base import EmailMessage, SendResult

logger = logging.getLogger(__name__)

SEQUENZY_SEND_URL = "https://api.sequenzy.com/api/v1/transactional/send"


class SequenzyProvider:
    def __init__(
        self,
        api_key: str,
        endpoint: str = SEQUENZY_SEND_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._endpoint = endpoint
        self._transport = transport

    async def send(self, message: EmailMessage) -> SendResult:
        if not self._api_key.strip():
            return SendResult(
                provider_message_id="",
                accepted=False,
                error="SEQUENZY_API_KEY is not configured",
            )

        from_addr = (
            f"{message.from_name} <{message.from_email}>" if message.from_name else message.from_email
        )
        body = message.html or (f"<pre>{html.escape(message.text)}</pre>" if message.text else "")
        payload: dict[str, object] = {
            "from": from_addr,
            "to": message.to,
            "subject": message.subject,
            "body": body,
        }
        if message.cc:
            payload["cc"] = message.cc
        if message.bcc:
            payload["bcc"] = message.bcc
        if message.reply_to:
            payload["replyTo"] = message.reply_to

        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
                resp = await client.post(
                    self._endpoint,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            data = resp.json() if resp.content else {}
            if resp.status_code >= 400 or data.get("success") is False:
                detail = data.get("error") or f"HTTP {resp.status_code}"
                logger.error(
                    "sequenzy_email_failed",
                    extra={"status": resp.status_code, "error": detail, "to": message.to},
                )
                return SendResult(
                    provider_message_id="",
                    accepted=False,
                    error=f"Sequenzy API error ({resp.status_code}): {detail}",
                )

            msg_id = str(data.get("emailSendId") or uuid.uuid4())
            logger.info(
                "sequenzy_email_sent",
                extra={
                    "message_id": msg_id,
                    "to": message.to,
                    "subject": message.subject,
                },
            )
            return SendResult(provider_message_id=msg_id, accepted=True)
        except Exception as exc:
            logger.error(
                "sequenzy_email_failed",
                extra={"error": str(exc), "to": message.to},
            )
            return SendResult(provider_message_id="", accepted=False, error=str(exc))

{%- else %}
"""Sequenzy provider — not enabled."""
{%- endif %}
