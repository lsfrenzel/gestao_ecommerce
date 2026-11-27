"""
Envio de e-mail pela API HTTPS do Resend (https://resend.com/docs/api-reference/emails/send-email).

O Railway bloqueia SMTP de saída (portas 25/465/587) no plano Hobby; por isso o envio usa HTTPS (porta 443).
Ativado quando RESEND_API_KEY está configurada. Sem dependências extras (urllib).
"""

from __future__ import annotations

import json
import logging
from urllib import error, request

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)
API_URL = "https://api.resend.com/emails"


class EmailDeliveryError(Exception):
    pass


class ResendEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages) -> int:
        sent = 0
        for message in email_messages or []:
            try:
                self._send(message)
                sent += 1
            except EmailDeliveryError:
                if not self.fail_silently:
                    raise
        return sent

    def _send(self, message) -> None:
        recipients = message.to or []
        if not recipients and not (message.cc or message.bcc):
            return
        payload = {"from": message.from_email or settings.DEFAULT_FROM_EMAIL, "to": recipients,
                   "subject": message.subject, "text": message.body}
        for content, mimetype in getattr(message, "alternatives", []) or []:
            if mimetype == "text/html":
                payload["html"] = content
        if message.cc:
            payload["cc"] = list(message.cc)
        if message.bcc:
            payload["bcc"] = list(message.bcc)
        if message.reply_to:
            payload["reply_to"] = list(message.reply_to)
        req = request.Request(API_URL, data=json.dumps(payload).encode(), method="POST", headers={
            "Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json",
            "Accept": "application/json", "User-Agent": "FrenzelTech-Ecommerce/1.0"})
        try:
            with request.urlopen(req, timeout=15) as response:  # noqa: S310 — URL fixa da API do Resend
                response.read()
        except error.HTTPError as exc:
            detail = exc.read().decode(errors="ignore")[:300]
            try:
                detail = json.loads(detail).get("message") or detail
            except ValueError:
                pass
            # Nunca registra destinatário nem conteúdo; só o motivo da recusa.
            logger.error("Resend recusou o e-mail (%s): %s", exc.code, detail)
            raise EmailDeliveryError(f"Resend {exc.code}: {detail}") from exc
        except (error.URLError, TimeoutError, OSError) as exc:
            logger.error("Resend indisponível: %s", exc)
            raise EmailDeliveryError(str(exc)) from exc
