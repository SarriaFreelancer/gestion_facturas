"""
Avisos por correo cuando la automatización con Facture.co deja de funcionar
(por ejemplo, si Facture cambia su pantalla y ya no aparecen los botones).

Destinatarios: variable FACTURE_ALERT_EMAIL del .env (separados por coma).
Usa la configuración SMTP de "Configuración > Correo". Si no hay destinatario
o SMTP, solo deja el aviso en la consola y en el log de auditoría.
Cada tipo de aviso se envía como máximo una vez cada FACTURE_ALERT_HOURS (6 h).
"""
import html
import os
import threading
import time
from datetime import datetime
from typing import Dict

ALERT_EMAILS = os.getenv("FACTURE_ALERT_EMAIL", "").strip()
THROTTLE_SECONDS = max(1, int(os.getenv("FACTURE_ALERT_HOURS", "6") or 6)) * 3600
FAILURES_BEFORE_ALERT = 3

_lock = threading.Lock()
_last_sent: Dict[str, float] = {}
_consecutive_failures: Dict[str, int] = {}


def _send(subject: str, message: str) -> bool:
    print(f"[Aviso Facture] {subject}: {message}")
    if not ALERT_EMAILS:
        return False
    try:
        from backend.repositories.mysql_repository import MySQLRepository
        from backend.services.email_service import EmailNotificationService
        cfg = MySQLRepository().fetch_email_settings() or {}
        body = (
            f"<p><b>{html.escape(subject)}</b></p>"
            f"<p>{html.escape(message)}</p>"
            f"<p style='color:#64748b;font-size:12px'>Gestión de Facturas · {datetime.now():%Y-%m-%d %H:%M}</p>"
        )
        EmailNotificationService.send_html_email(
            smtp_host=cfg.get("smtpHost") or "",
            smtp_port=int(cfg.get("smtpPort") or 587),
            smtp_user=cfg.get("smtpUser") or "",
            smtp_password=cfg.get("smtpPassword") or "",
            sender_name=cfg.get("senderName") or "Gestión de Facturas",
            recipient_emails=ALERT_EMAILS,
            subject=f"[Gestión de Facturas] {subject}",
            html_body=body,
            text_body=f"{subject}\n\n{message}",
        )
        return True
    except Exception as e:
        print(f"[Aviso Facture] No se pudo enviar el correo: {e}")
        return False


def alert(key: str, subject: str, message: str) -> bool:
    """Envía el aviso si no se envió uno igual en las últimas horas."""
    now = time.time()
    with _lock:
        previous = _last_sent.get(key, 0)
        if now - previous < THROTTLE_SECONDS:
            return False
        _last_sent[key] = now
    sent = _send(subject, message)
    if not sent:
        # Si el correo no salió (SMTP caído), no silenciar los próximos avisos.
        with _lock:
            if _last_sent.get(key) == now:
                _last_sent[key] = previous
    return sent


def record_result(key: str, ok: bool, subject: str, message: str) -> None:
    """
    Cuenta fallos seguidos de una tarea en segundo plano (sincronizar, descargar).
    Al llegar a FAILURES_BEFORE_ALERT fallos seguidos envía un aviso; un éxito reinicia la cuenta.
    """
    with _lock:
        if ok:
            _consecutive_failures[key] = 0
            return
        _consecutive_failures[key] = _consecutive_failures.get(key, 0) + 1
        count = _consecutive_failures[key]
    if count >= FAILURES_BEFORE_ALERT:
        alert(key, subject, f"{message} (falló {count} veces seguidas)")
