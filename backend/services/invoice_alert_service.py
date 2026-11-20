import os
import json
import time
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional
from backend.repositories.base_repository import BaseRepository
from backend.services.email_service import EmailNotificationService

class InvoiceAlertService:
    def __init__(self):
        self.repo = BaseRepository()

    def get_area_contact_email(self, area_name: str, fallback_email: Optional[str] = None) -> Optional[str]:
        """Obtiene el correo de contacto de seguimiento del administrador/coordinador del área."""
        if fallback_email and "@" in fallback_email:
            return fallback_email.strip()

        clean_area = (area_name or "").strip()
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                if clean_area:
                    cur.execute(
                        "SELECT email, director, headOrCoord FROM company_areas WHERE LOWER(name) = LOWER(%s) OR name LIKE %s",
                        (clean_area, f"%{clean_area}%")
                    )
                    row = cur.fetchone()
                    if row and row.get("email") and "@" in str(row["email"]):
                        return str(row["email"]).strip()

                # Fallback: consultar configuración general de correo
                cur.execute("SELECT recipientEmail, ccEmails FROM email_settings LIMIT 1")
                settings = cur.fetchone()
                if settings and settings.get("recipientEmail"):
                    return str(settings["recipientEmail"]).strip()

        return None

    def check_and_dispatch_alerts(self, target_year: Optional[int] = None, target_month: Optional[int] = None) -> Dict[str, Any]:
        """
        Calcula fechas estimadas de llegada de facturas para conceptos recurrentes / solo firma,
        genera alertas preventivas o de seguimiento y envía correos al contacto del área.
        """
        now = datetime.now()
        y = target_year or now.year
        m = target_month or now.month
        month_period = f"{y}-{m:02d}"
        today_date = now.strftime("%Y-%m-%d")
        current_day = now.day

        # 1. Obtener configuración SMTP
        smtp_settings = {}
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM email_settings LIMIT 1")
                smtp_settings = cur.fetchone() or {}

        smtp_host = smtp_settings.get("smtpHost") or "smtp.office365.com"
        smtp_port = int(smtp_settings.get("smtpPort") or 587)
        smtp_user = smtp_settings.get("smtpUser") or ""
        smtp_password = smtp_settings.get("smtpPassword") or ""
        sender_name = smtp_settings.get("senderName") or "Gestión de Facturas - Alimentos Enriko"
        can_send_emails = bool(smtp_user and smtp_password)

        created_alerts = []
        emails_sent_count = 0

        # 2. Consultar proveedores activos con sus servicios y área
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, name, area, contact, email, services FROM suppliers WHERE status = 'Activo'")
                suppliers = cur.fetchall()

                # Consultar facturas ya recibidas en facture_inbox_documents para el periodo
                cur.execute("""
                    SELECT documentNumber, issuerName, emissionDate, detailAmount, aiReadingStatus,
                           isSyncedToMain, onlyRequiresSignature
                    FROM facture_inbox_documents
                    WHERE emissionDate LIKE %s OR receptionDate LIKE %s
                """, (f"{month_period}%", f"{month_period}%"))
                inbox_docs = cur.fetchall()

                # Consultar facturas ya vinculadas en invoices para el periodo
                cur.execute("""
                    SELECT id, supplier, service, invoiceNumber, value, onlyRequiresSignature,
                           approvalStatus, aiReadingStatus, emissionDate
                    FROM invoices
                    WHERE emissionDate LIKE %s OR id LIKE %s
                """, (f"{month_period}%", f"%{month_period}%"))
                main_invoices = cur.fetchall()

                for sup in suppliers:
                    sup_id = sup["id"]
                    sup_name = sup["name"]
                    sup_area = sup.get("area") or "General"
                    raw_services = sup.get("services")
                    services = []
                    if isinstance(raw_services, str) and raw_services.strip():
                        try:
                            services = json.loads(raw_services)
                        except Exception:
                            services = []
                    elif isinstance(raw_services, list):
                        services = raw_services

                    for srv_idx, srv in enumerate(services):
                        if srv.get("enabled") == False:
                            continue

                        srv_name = srv.get("serviceName") or f"Servicio #{srv_idx + 1}"
                        only_sig = bool(srv.get("onlyRequiresSignature"))

                        # Día estimado de llegada: configurado o deducido (por defecto día 5 si es solo firma o recurrente)
                        exp_day = srv.get("expectedDayOfMonth")
                        if not exp_day:
                            # Intentar inferir de facturas previas de este proveedor
                            exp_day = 5

                        try:
                            exp_day = max(1, min(28, int(exp_day)))
                        except Exception:
                            exp_day = 5

                        estimated_date_str = f"{y}-{m:02d}-{exp_day:02d}"
                        alert_id_base = f"alert-{sup_id}-{srv_idx}-{month_period}"

                        # Verificar si ya existe factura vinculada a este concepto en el mes
                        matching_inv = None
                        for inv in main_invoices:
                            if (inv.get("supplier", "").lower() == sup_name.lower()) and (
                                inv.get("service", "").lower() == srv_name.lower() or
                                f"-{srv_idx}-" in inv.get("id", "")
                            ):
                                matching_inv = inv
                                break

                        # Verificar si hay documento en Facture Inbox de este proveedor en el periodo
                        matching_inbox = None
                        for doc in inbox_docs:
                            if sup_name.lower() in (doc.get("issuerName") or "").lower():
                                matching_inbox = doc
                                break

                        contact_email = self.get_area_contact_email(
                            area_name=sup_area,
                            fallback_email=srv.get("trackingContactEmail") or sup.get("email")
                        )

                        # --- CASO A: Factura ya llegó y está lista para Firma de Jefes (Solo Requiere Firma) ---
                        if only_sig and (matching_inv or matching_inbox):
                            doc_num = (matching_inv and matching_inv.get("invoiceNumber")) or (matching_inbox and matching_inbox.get("documentNumber")) or "N/A"
                            doc_val = float((matching_inv and matching_inv.get("value")) or (matching_inbox and matching_inbox.get("detailAmount")) or 0.0)
                            alert_id = f"{alert_id_base}-ARRIVED-SIG"

                            cur.execute("SELECT id, emailSent FROM invoice_alerts WHERE id = %s", (alert_id,))
                            existing_alert = cur.fetchone()

                            if not existing_alert:
                                msg = f"La factura {doc_num} de {sup_name} ({srv_name}) por ${doc_val:,.2f} ha sido recibida y leída con IA. Solo requiere Firma y está lista para aprobación de los Jefes."
                                cur.execute("""
                                    INSERT INTO invoice_alerts (
                                        id, supplierId, supplierName, conceptName, area, alertType,
                                        estimatedDate, monthPeriod, invoiceNumber, amount, contactEmail,
                                        emailSent, status, message
                                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                """, (
                                    alert_id, sup_id, sup_name, srv_name, sup_area,
                                    "ARRIVED_AWAITING_SIGNATURE", estimated_date_str, month_period,
                                    doc_num, doc_val, contact_email, 0, "PENDIENTE", msg
                                ))

                                # Enviar correo al contacto del área si está configurado
                                if can_send_emails and contact_email:
                                    subject = f"✍️ Factura lista para Firma de Jefes: {sup_name} ({doc_num})"
                                    html_body = f"""
                                    <div style="font-family: Arial, sans-serif; color: #1e293b; max-width: 600px; padding: 20px; border: 1px solid #e2e8f0; rounded: 12px;">
                                        <div style="background: linear-gradient(135deg, #16a34a, #15803d); color: white; padding: 16px; border-radius: 8px; margin-bottom: 20px;">
                                            <h2 style="margin: 0; font-size: 18px;">Gestión de Facturas - Alimentos Enriko</h2>
                                            <p style="margin: 4px 0 0 0; font-size: 13px;">Notificación de Factura Lista para Firma</p>
                                        </div>
                                        <p>Hola,</p>
                                        <p>Te informamos que la factura del servicio recurrente <strong>{srv_name}</strong> del proveedor <strong>{sup_name}</strong> ya fue recibida en Facture y procesada con IA.</p>
                                        
                                        <div style="background: #f8fafc; border-left: 4px solid #16a34a; padding: 12px 16px; margin: 16px 0; border-radius: 4px;">
                                            <p style="margin: 4px 0;"><strong>Factura:</strong> {doc_num}</p>
                                            <p style="margin: 4px 0;"><strong>Proveedor:</strong> {sup_name}</p>
                                            <p style="margin: 4px 0;"><strong>Concepto:</strong> {srv_name}</p>
                                            <p style="margin: 4px 0;"><strong>Área:</strong> {sup_area}</p>
                                            <p style="margin: 4px 0;"><strong>Valor Total:</strong> ${doc_val:,.2f}</p>
                                            <p style="margin: 4px 0;"><strong>Trámite:</strong> <span style="background: #dcfce7; color: #15803d; padding: 2px 8px; border-radius: 4px; font-weight: bold;">Solo Requiere Firma (Sin Solicitud de Compra)</span></p>
                                        </div>

                                        <p>Ya se encuentra disponible en el sistema para que los Jefes de Área procedan con su revisión y firma de aprobación correspondiente.</p>
                                        <p style="font-size: 12px; color: #64748b; margin-top: 24px; border-top: 1px solid #e2e8f0; padding-top: 12px;">
                                            Notificación automática generada por el módulo de seguimiento de Facturación Electrónica de Alimentos Enriko S.A.S.
                                        </p>
                                    </div>
                                    """
                                    try:
                                        EmailNotificationService.send_html_email(
                                            smtp_host=smtp_host,
                                            smtp_port=smtp_port,
                                            smtp_user=smtp_user,
                                            smtp_password=smtp_password,
                                            sender_name=sender_name,
                                            recipient_emails=contact_email,
                                            subject=subject,
                                            html_body=html_body
                                        )
                                        cur.execute("UPDATE invoice_alerts SET emailSent = 1, emailSentAt = NOW(), status = 'NOTIFICADO' WHERE id = %s", (alert_id,))
                                        emails_sent_count += 1
                                    except Exception as mail_err:
                                        print(f"Aviso enviando correo de firma a {contact_email}: {mail_err}")

                                created_alerts.append({"id": alert_id, "type": "ARRIVED_AWAITING_SIGNATURE", "supplier": sup_name})

                        # --- CASO B: Factura aún NO ha llegado y estamos cerca de la fecha estimada o ya pasó ---
                        elif not matching_inv and not matching_inbox:
                            diff_days = exp_day - current_day

                            # Alerta preventiva: 3 días antes de la fecha estimada hasta el mismo día
                            if 0 <= diff_days <= 3:
                                alert_id = f"{alert_id_base}-UPCOMING"
                                cur.execute("SELECT id FROM invoice_alerts WHERE id = %s", (alert_id,))
                                if not cur.fetchone():
                                    msg = f"Aviso Preventivo: La factura de {sup_name} ({srv_name}) tiene fecha estimada de llegada el {estimated_date_str} (en {diff_days} día(s))."
                                    cur.execute("""
                                        INSERT INTO invoice_alerts (
                                            id, supplierId, supplierName, conceptName, area, alertType,
                                            estimatedDate, monthPeriod, contactEmail, status, message
                                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                    """, (alert_id, sup_id, sup_name, srv_name, sup_area, "UPCOMING_DUE", estimated_date_str, month_period, contact_email, "PENDIENTE", msg))

                                    if can_send_emails and contact_email and diff_days == 1:
                                        subject = f"📅 Aviso Preventivo: Próxima llegada de Factura {sup_name} ({estimated_date_str})"
                                        html_body = f"""
                                        <div style="font-family: Arial, sans-serif; color: #1e293b; max-width: 600px; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
                                            <div style="background: linear-gradient(135deg, #2563eb, #1d4ed8); color: white; padding: 16px; border-radius: 8px; margin-bottom: 20px;">
                                                <h2 style="margin: 0; font-size: 18px;">Alimentos Enriko - Seguimiento de Facturación</h2>
                                                <p style="margin: 4px 0 0 0; font-size: 13px;">Aviso de Fecha Estimada de Llegada</p>
                                            </div>
                                            <p>Estimado contacto de seguimiento del área <strong>{sup_area}</strong>,</p>
                                            <p>Te recordamos que la factura mensual para el servicio <strong>{srv_name}</strong> de <strong>{sup_name}</strong> tiene fecha estimada de llegada el próximo <strong>{estimated_date_str}</strong>.</p>
                                            <p>Por favor estar atento a su recepción en la bandeja de entrada de Facture.co para su lectura y trámite oportuno.</p>
                                        </div>
                                        """
                                        try:
                                            EmailNotificationService.send_html_email(
                                                smtp_host=smtp_host,
                                                smtp_port=smtp_port,
                                                smtp_user=smtp_user,
                                                smtp_password=smtp_password,
                                                sender_name=sender_name,
                                                recipient_emails=contact_email,
                                                subject=subject,
                                                html_body=html_body
                                            )
                                            cur.execute("UPDATE invoice_alerts SET emailSent = 1, emailSentAt = NOW(), status = 'NOTIFICADO' WHERE id = %s", (alert_id,))
                                            emails_sent_count += 1
                                        except Exception as mail_err:
                                            print(f"Aviso enviando correo preventivo a {contact_email}: {mail_err}")

                                    created_alerts.append({"id": alert_id, "type": "UPCOMING_DUE", "supplier": sup_name})

                            # Alerta de retraso: ya pasó la fecha estimada en más de 2 días
                            elif diff_days < -2:
                                alert_id = f"{alert_id_base}-OVERDUE"
                                cur.execute("SELECT id FROM invoice_alerts WHERE id = %s", (alert_id,))
                                if not cur.fetchone():
                                    days_late = abs(diff_days)
                                    msg = f"Alerta de Retraso: La factura de {sup_name} ({srv_name}) debió llegar el {estimated_date_str} (hace {days_late} días) y aún no ha sido recibida en Facture."
                                    cur.execute("""
                                        INSERT INTO invoice_alerts (
                                            id, supplierId, supplierName, conceptName, area, alertType,
                                            estimatedDate, monthPeriod, contactEmail, status, message
                                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                    """, (alert_id, sup_id, sup_name, srv_name, sup_area, "OVERDUE", estimated_date_str, month_period, contact_email, "PENDIENTE", msg))

                                    if can_send_emails and contact_email:
                                        subject = f"⚠️ Alerta: Factura pendiente de recepción - {sup_name} ({srv_name})"
                                        html_body = f"""
                                        <div style="font-family: Arial, sans-serif; color: #1e293b; max-width: 600px; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
                                            <div style="background: linear-gradient(135deg, #dc2626, #b91c1c); color: white; padding: 16px; border-radius: 8px; margin-bottom: 20px;">
                                                <h2 style="margin: 0; font-size: 18px;">Alerta de Seguimiento - Factura Pendiente</h2>
                                                <p style="margin: 4px 0 0 0; font-size: 13px;">Área: {sup_area}</p>
                                            </div>
                                            <p>Atención contacto de seguimiento del área <strong>{sup_area}</strong>,</p>
                                            <p>La factura recurrente de <strong>{sup_name}</strong> ({srv_name}) tenía fecha estimada de llegada el <strong>{estimated_date_str}</strong> y aún no se registra en la bandeja de entrada de Facture.co.</p>
                                            <p>Te sugerimos contactar al proveedor para confirmar el envío oportuno de la factura electrónica DIAN.</p>
                                        </div>
                                        """
                                        try:
                                            EmailNotificationService.send_html_email(
                                                smtp_host=smtp_host,
                                                smtp_port=smtp_port,
                                                smtp_user=smtp_user,
                                                smtp_password=smtp_password,
                                                sender_name=sender_name,
                                                recipient_emails=contact_email,
                                                subject=subject,
                                                html_body=html_body
                                            )
                                            cur.execute("UPDATE invoice_alerts SET emailSent = 1, emailSentAt = NOW(), status = 'NOTIFICADO' WHERE id = %s", (alert_id,))
                                            emails_sent_count += 1
                                        except Exception as mail_err:
                                            print(f"Aviso enviando correo de retraso a {contact_email}: {mail_err}")

                                    created_alerts.append({"id": alert_id, "type": "OVERDUE", "supplier": sup_name})

        return {
            "success": True,
            "period": month_period,
            "newAlertsCount": len(created_alerts),
            "emailsSentCount": emails_sent_count,
            "alerts": created_alerts
        }

    def get_active_alerts(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Devuelve las alertas activas para el módulo de notificaciones y panel de control."""
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT * FROM invoice_alerts 
                    ORDER BY createdAt DESC 
                    LIMIT %s
                """, (limit,))
                return cur.fetchall()

alert_service = InvoiceAlertService()
