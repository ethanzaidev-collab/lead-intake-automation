"""Plain SMTP. The caller has to know whether a failure happened before or after the message was handed over."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from email.utils import formatdate

from ..errors import Permanent, Retryable


class MaybeSent(Exception):
    """The connection broke while the server had the message. It may have been delivered, so it must not be resent."""


class SMTPMailer:
    def __init__(self, host: str, port: int, sender: str, timeout: float = 10.0) -> None:
        self.host, self.port, self.sender, self.timeout = host, port, sender, timeout

    def send(self, to: str, subject: str, body: str, message_id: str) -> None:
        message = EmailMessage()
        try:
            message["From"], message["To"], message["Subject"] = self.sender, to, subject
        except ValueError as exc:
            raise Permanent("The address or the subject contains characters an email header cannot hold") from exc
        message["Message-ID"], message["Date"] = message_id, formatdate()
        message.set_content(body)
        try:
            server = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        except (OSError, smtplib.SMTPException) as exc:
            raise Retryable("The mail server did not answer") from exc
        try:
            server.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            raise (Permanent if codes and min(codes) >= 500 else Retryable)("The mail server refused the recipient") from exc
        except smtplib.SMTPResponseException as exc:
            raise (Permanent if exc.smtp_code >= 500 else Retryable)(f"The mail server refused the message ({exc.smtp_code})") from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise MaybeSent("The connection broke while sending") from exc
        finally:
            server.close()
