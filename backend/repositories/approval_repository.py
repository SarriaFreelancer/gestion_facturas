import json
from typing import List, Dict, Any, Optional
from backend.repositories.base_repository import BaseRepository

class ApprovalRepositoryMixin(BaseRepository):
    """Módulo de repositorio para el módulo de aprobación y rechazo de facturas por jefes de área."""

    def fetch_invoices_for_area_approval(
        self, 
        area: Optional[str] = None, 
        status: Optional[str] = "Pendiente",
        user_role: Optional[str] = None,
        authorized_areas: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                sql = """
                    SELECT 
                        i.*,
                        s.sapCode as supplierSapCode,
                        s.nit as supplierNit,
                        s.services as supplierServices,
                        ca.costCenterCode as areaCostCenterCode,
                        ca.director as areaDirector,
                        ca.headOrCoord as areaHead,
                        COALESCE(NULLIF(i.aiShortSummary, ''), NULLIF(f.aiShortSummary, ''), '') as coalescedAiShortSummary,
                        f.itemsJson as factureItemsJson,
                        f.subtotalAmount as factureSubtotal,
                        f.ivaAmount as factureIva,
                        f.detailAmount as factureDetailAmount,
                        f.aiReadingStatus as factureAiReadingStatus,
                        f.contractNumber as factureContractNumber
                    FROM invoices i
                    LEFT JOIN suppliers s ON (LOWER(s.name) = LOWER(i.supplier) OR (s.name != '' AND INSTR(i.supplier, s.name) > 0))
                    LEFT JOIN company_areas ca ON (LOWER(ca.name) = LOWER(i.area))
                    LEFT JOIN facture_inbox_documents f ON (f.documentNumber = i.invoiceNumber)
                    WHERE 1=1
                """
                params = []
                if status and status != "Todos":
                    if status.lower() == "pendiente":
                        sql += " AND (i.approvalStatus = 'Pendiente' OR i.approvalStatus = 'PENDIENTE' OR i.approvalStatus = 'LISTA_PARA_FIRMA' OR i.approvalStatus IS NULL OR i.approvalStatus = '') AND (i.signed IS NULL OR i.signed != 'SÍ')"
                    elif status.lower() == "aprobado":
                        sql += " AND (i.approvalStatus = 'Aprobado' OR i.approvalStatus = 'APROBADO' OR i.signed = 'SÍ')"
                    elif status.lower() == "rechazado":
                        sql += " AND (i.approvalStatus = 'Rechazado' OR i.approvalStatus = 'RECHAZADO')"
                    else:
                        sql += " AND i.approvalStatus = %s"
                        params.append(status)
                
                # Para rol Aprobador de Área: Solo áreas autorizadas y eventos DIAN completados
                if user_role == "aprobador_area":
                    sql += " AND (i.dianEventsStatus = 'COMPLETADO' OR i.dianEventsStatus = 'COMPLETADOS')"
                    if authorized_areas and len(authorized_areas) > 0:
                        placeholders = ','.join(['%s'] * len(authorized_areas))
                        sql += f" AND (i.area IN ({placeholders}) OR ca.name IN ({placeholders}))"
                        params.extend(authorized_areas)
                        params.extend(authorized_areas)
                    else:
                        return []
                else:
                    if area and area != "Todos":
                        sql += " AND (i.area = %s OR ca.name = %s)"
                        params.extend([area, area])

                sql += " ORDER BY i.createdAt DESC"
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                for r in rows:
                    val = float(r.get("value") or 0.0)
                    f_val = float(r.get("factureDetailAmount") or 0.0)
                    f_sub = float(r.get("factureSubtotal") or 0.0)
                    f_iva = float(r.get("factureIva") or 0.0)
                    if f_val <= 0 and f_sub > 0:
                        f_val = round(f_sub + f_iva, 2)
                    if val <= 0 and f_val > 0:
                        val = f_val
                    r["value"] = val
                    r["amount"] = val
                    r["subtotalAmount"] = f_sub if f_sub > 0 else (round(val / 1.19, 2) if val > 0 else 0.0)
                    r["ivaAmount"] = f_iva if f_iva > 0 else round(val - r["subtotalAmount"], 2)

                    if not r.get("contractNumber") and r.get("factureContractNumber"):
                        r["contractNumber"] = r.get("factureContractNumber")

                    if r.get("factureAiReadingStatus") == "APROBADA":
                        r["aiReadingStatus"] = "APROBADA"
                    
                    ai_short = (r.get("coalescedAiShortSummary") or r.get("aiShortSummary") or "").strip()
                    if "SE RECIBE DOCUMENTO" in ai_short.upper():
                        ai_short = ""

                    raw_items = r.get("itemsJson") or r.get("factureItemsJson")
                    if raw_items:
                        if isinstance(raw_items, str):
                            try:
                                r["itemsJson"] = json.loads(raw_items)
                            except Exception:
                                r["itemsJson"] = []
                        elif isinstance(raw_items, list):
                            r["itemsJson"] = raw_items
                    else:
                        r["itemsJson"] = []

                    if not ai_short and r["itemsJson"]:
                        try:
                            from backend.services.invoice_ai_service import InvoiceAIService
                            built = InvoiceAIService._build_short_summary(r["itemsJson"], f"Servicio {r.get('supplier')}")
                            if built and "SE RECIBE DOCUMENTO" not in built.upper():
                                ai_short = built
                        except Exception:
                            pass

                    if not ai_short and r.get("supplier"):
                        ai_short = f"Servicio {r.get('supplier')}"

                    r["aiShortSummary"] = ai_short

                    # Reemplazar 'Se recibe documento' por resumen corto AI
                    srv_curr = str(r.get("service") or "").strip()
                    if not srv_curr or "SE RECIBE DOCUMENTO" in srv_curr.upper() or srv_curr.startswith("Facturación Electrónica DIAN"):
                        r["service"] = ai_short or f"Servicio {r.get('supplier') or 'Facturación'}"

                    # Determinar si el concepto del proveedor o la factura está marcado como Solo Requiere Firma
                    only_sig = bool(r.get("onlyRequiresSignature"))
                    if not only_sig and r.get("supplierServices"):
                        try:
                            s_services = json.loads(r["supplierServices"]) if isinstance(r["supplierServices"], str) else (r["supplierServices"] or [])
                            inv_srv = (r.get("service") or "").strip().lower()
                            for s in s_services:
                                s_name = (s.get("serviceName") or "").strip().lower()
                                if s.get("onlyRequiresSignature"):
                                    # Si coincide el nombre del concepto o el proveedor solo tiene un concepto
                                    if len(s_services) == 1 or s_name == inv_srv or s_name in inv_srv or inv_srv in s_name:
                                        only_sig = True
                                        break
                        except Exception:
                            pass
                    r["onlyRequiresSignature"] = 1 if only_sig else 0
                return rows

    def approve_invoices_by_area(self, invoice_ids: List[str], approver_name: str) -> Dict[str, Any]:
        if not invoice_ids:
            return {"success": True, "count": 0}
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                format_strings = ','.join(['%s'] * len(invoice_ids))
                sql = f"""
                    UPDATE invoices 
                    SET approvalStatus = 'Aprobado',
                        signed = 'SÍ',
                        approvedBy = %s,
                        approvedAt = NOW(),
                        updatedAt = NOW()
                    WHERE id IN ({format_strings})
                """
                cur.execute(sql, tuple([approver_name] + invoice_ids))
                updated = cur.rowcount
                return {"success": True, "approvedCount": updated, "message": f"{updated} facturas aprobadas y firmadas exitosamente."}

    def reject_invoices_by_area(self, invoice_ids: List[str], rejector_name: str, reason: str = "") -> Dict[str, Any]:
        if not invoice_ids:
            return {"success": True, "count": 0}
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                format_strings = ','.join(['%s'] * len(invoice_ids))
                sql = f"""
                    UPDATE invoices 
                    SET approvalStatus = 'Rechazado',
                        signed = 'NO',
                        approvedBy = %s,
                        approvedAt = NOW(),
                        updatedAt = NOW()
                    WHERE id IN ({format_strings})
                """
                cur.execute(sql, tuple([rejector_name] + invoice_ids))
                updated = cur.rowcount
                return {"success": True, "rejectedCount": updated, "message": f"{updated} facturas rechazadas."}
