"""Datos de Facture en MySQL: credenciales, bandeja, log de auditoría y estado de PDFs."""
from backend.services.facture_common import *  # noqa: F401,F403
from backend.services.facture_common import _build_chromium_args  # noqa: F401


class FactureDataMixin:
    def get_credentials(self) -> Dict[str, Any]:
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM facture_credentials WHERE id = 'default'")
                row = cur.fetchone()
                if not row:
                    return {
                        "id": "default",
                        "username": FACTURE_USERNAME,
                        "password": FACTURE_PASSWORD,
                        "nit": FACTURE_NIT,
                        "companyName": FACTURE_COMPANY_NAME,
                        "responsibleName": FACTURE_RESPONSIBLE_NAME,
                        "responsibleLastName": FACTURE_RESPONSIBLE_LAST_NAME,
                        "responsibleIdNumber": FACTURE_RESPONSIBLE_ID,
                        "recibidosCount": 2148,
                        "contadoCount": 458,
                        "lastSyncAt": datetime.now()
                    }
                return row

    def save_credentials(self, data: Dict[str, Any]) -> bool:
        current = self.get_credentials()
        new_pass = data.get("password", "").strip()
        if not new_pass or new_pass.startswith("••••"):
            password_to_save = current.get("password") or FACTURE_PASSWORD
        else:
            password_to_save = new_pass

        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO facture_credentials (
                        id, username, password, nit, companyName,
                        responsibleName, responsibleLastName, responsibleIdNumber, autoSync
                    )
                    VALUES ('default', %s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        username = VALUES(username),
                        password = VALUES(password),
                        nit = VALUES(nit),
                        companyName = VALUES(companyName),
                        responsibleName = VALUES(responsibleName),
                        responsibleLastName = VALUES(responsibleLastName),
                        responsibleIdNumber = VALUES(responsibleIdNumber),
                        autoSync = VALUES(autoSync);
                """, (
                    (data.get("username") or FACTURE_USERNAME).strip(),
                    password_to_save,
                    (data.get("nit") or FACTURE_NIT).strip(),
                    (data.get("companyName") or FACTURE_COMPANY_NAME).strip(),
                    (data.get("responsibleName") or FACTURE_RESPONSIBLE_NAME).strip(),
                    (data.get("responsibleLastName") or FACTURE_RESPONSIBLE_LAST_NAME).strip(),
                    data.get("responsibleIdNumber", "").strip(),
                    int(data.get("autoSync", 0) or 0)
                ))
                return True

    def get_inbox_documents(
        self, 
        folder: Optional[str] = None, 
        payment_type: Optional[str] = None,
        status_tab: Optional[str] = None,
        search: Optional[str] = None, 
        limit: int = 10000
    ) -> List[Dict[str, Any]]:
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                sql = """
                    SELECT f.*,
                           IF(i.id IS NOT NULL, 1, 0) as isSyncedToMain,
                           i.id as linkedInvoiceId,
                           i.area as linkedArea,
                           i.supplier as linkedSupplier,
                           i.contractNumber as linkedContractNumber,
                           i.approvalStatus as linkedApprovalStatus,
                           i.enFacture as linkedEnFacture,
                           COALESCE(NULLIF(f.aiReadingStatus, ''), NULLIF(i.aiReadingStatus, ''), 'PENDIENTE') as aiReadingStatus,
                           COALESCE(NULLIF(f.aiShortSummary, ''), NULLIF(i.aiShortSummary, ''), '') as aiShortSummary
                    FROM facture_inbox_documents f
                    LEFT JOIN invoices i ON f.documentNumber = i.invoiceNumber
                    WHERE 1=1
                """
                params = []
                if folder and folder.lower() != "todos":
                    f_clean = folder.strip()
                    if f_clean.lower() in ["recibidos", "recibidos (crédito)", "recibidos (credito)"]:
                        sql += " AND f.folderType IN ('Recibidos', 'Recibidos (Crédito)')"
                    elif f_clean.lower() in ["contado", "recibidos (contado)", "recibidos ( contado )"]:
                        sql += " AND f.folderType IN ('Recibidos (contado)', 'Contado')"
                    elif f_clean.lower() in ["procesados (contado)", "procesados ( contado )"]:
                        sql += " AND f.folderType = 'Procesados (contado)'"
                    elif f_clean.lower() in ["procesados", "procesados (crédito)", "procesados (credito)"]:
                        sql += " AND f.folderType IN ('Procesados', 'Procesados (Crédito)')"
                    else:
                        sql += " AND (f.folderType = %s OR f.paymentType = %s)"
                        params.extend([f_clean, f_clean])
                if payment_type and payment_type.lower() != "todos":
                    sql += " AND f.paymentType = %s"
                    params.append(payment_type)
                if status_tab and status_tab.lower() != "todos":
                    sql += " AND f.statusTab = %s"
                    params.append(status_tab)
                if search and search.strip():
                    term = f"%{search.strip()}%"
                    sql += " AND (f.documentNumber LIKE %s OR f.issuerName LIKE %s OR f.issuerNit LIKE %s OR f.rawDetail LIKE %s)"
                    params.extend([term, term, term, term])
                sql += " ORDER BY GREATEST(COALESCE(NULLIF(f.emissionDate, ''), '1970-01-01'), COALESCE(NULLIF(f.receptionDate, ''), '1970-01-01')) DESC, f.receptionDate DESC, f.createdAt DESC LIMIT %s"
                params.append(limit)
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                for r in rows:
                    if "detailAmount" in r and r["detailAmount"] is not None:
                        r["detailAmount"] = float(r["detailAmount"])
                    if not r.get("linkedInvoiceId"):
                        r["isSyncedToMain"] = 0

                    # Sanitizar aiShortSummary: NUNCA permitir texto genérico de recepción
                    ai_s = (r.get("aiShortSummary") or "").strip()
                    if "SE RECIBE DOCUMENTO" in ai_s.upper():
                        ai_s = ""

                    if not ai_s:
                        # Si no hay aiShortSummary, intentar construir a partir de itemsJson
                        raw_items = r.get("itemsJson")
                        if raw_items:
                            try:
                                itms = json.loads(raw_items) if isinstance(raw_items, str) else raw_items
                                if itms and isinstance(itms, list):
                                    built = InvoiceAIService._build_short_summary(itms, f"Servicio {r.get('issuerName')}")
                                    if built and "SE RECIBE DOCUMENTO" not in built.upper():
                                        ai_s = built
                            except Exception:
                                pass
                    if not ai_s and r.get("issuerName"):
                        ai_s = f"Servicio {r.get('issuerName')}"

                    r["aiShortSummary"] = ai_s
                return rows

    def get_audit_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM facture_audit_logs ORDER BY timestamp DESC LIMIT %s", (limit,))
                return cur.fetchall()

    def add_audit_log(self, action_type: str, status: str, message: str, doc_number: Optional[str] = None, issuer: Optional[str] = None):
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO facture_audit_logs (actionType, documentNumber, issuerName, status, message)
                    VALUES (%s, %s, %s, %s, %s)
                """, (action_type, doc_number, issuer, status, message))

    def mark_dian_events_completed(self, doc_num: str) -> None:
        """Marca la factura como aceptada cuando los tres eventos DIAN quedaron ejecutados."""
        try:
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE invoices SET dianEventsStatus = 'COMPLETADO' WHERE invoiceNumber = %s", (doc_num,))
                    cur.execute("UPDATE facture_inbox_documents SET dianStatus = 'ACEPTADO' WHERE documentNumber = %s OR id = %s", (doc_num, f"facture-{doc_num}"))
        except Exception as e:
            print(f"Aviso actualizando DIAN status en DB: {e}")

    def _mark_pdf_downloaded(self, doc_num: str, clean_fname: str) -> None:
        """Marca en BD que el PDF de la factura ya está en el servidor (si aún no lo estaba)."""
        try:
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE facture_inbox_documents
                        SET pdfDownloaded = 1, pdfPath = COALESCE(NULLIF(pdfPath, ''), %s), updatedAt = NOW()
                        WHERE (documentNumber = %s OR id = %s) AND (pdfDownloaded = 0 OR pdfDownloaded IS NULL)
                    """, (f"uploads/invoices/{clean_fname}", doc_num, f"facture-{doc_num}"))
        except Exception as e:
            print(f"[Batch] Aviso marcando PDF existente de {doc_num}: {e}")

    def sync_local_pdfs_with_db(self) -> Dict[str, Any]:
        """
        Escanea el directorio local `uploads/invoices`, extrae PDFs de archivos ZIP si existen,
        y actualiza en la base de datos `pdfDownloaded = 1` y `pdfPath` para cada factura encontrada.
        """
        if not os.path.exists(UPLOADS_DIR):
            return {"synced": 0}

        matched = 0
        try:
            files = os.listdir(UPLOADS_DIR)
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    for f in files:
                        full_p = os.path.join(UPLOADS_DIR, f)
                        if not os.path.isfile(full_p) or os.path.getsize(full_p) < 100:
                            continue
                        
                        # Extraer si es zip
                        ensure_extracted_pdf(full_p)

                        if not f.lower().endswith(".pdf"):
                            continue

                        # Extraer posible número de factura
                        clean_name = f[:-4]
                        if clean_name.lower().startswith("factura_"):
                            doc_id = clean_name[8:]
                        else:
                            doc_id = clean_name
                        
                        doc_id_clean = doc_id.replace("_", " ").strip()
                        doc_norm = self._normalize_doc_id(doc_id_clean)

                        cur.execute("""
                            SELECT documentNumber FROM facture_inbox_documents 
                            WHERE documentNumber = %s 
                               OR documentNumber = %s 
                               OR id = %s
                               OR documentNumber LIKE %s
                            LIMIT 1
                        """, (
                            doc_id_clean,
                            doc_id.replace("_", "-"),
                            f"facture-{doc_id_clean}",
                            f"%{doc_norm}%" if doc_norm else "___NONE___"
                        ))
                        row = cur.fetchone()
                        if row:
                            target_doc = row["documentNumber"]
                            rel_path = f"uploads/invoices/{f}"
                            cur.execute("""
                                UPDATE facture_inbox_documents 
                                SET pdfDownloaded = 1, pdfPath = %s, updatedAt = NOW()
                                WHERE documentNumber = %s
                            """, (rel_path, target_doc))
                            cur.execute("""
                                UPDATE invoices 
                                SET pdfPath = %s 
                                WHERE invoiceNumber = %s AND (pdfPath IS NULL OR pdfPath = '')
                            """, (rel_path, target_doc))
                            matched += 1
                    try:
                        conn.commit()
                    except Exception:
                        pass

            if matched > 0:
                print(f"[sync_local_pdfs_with_db] Sincronizados {matched} PDFs locales en la base de datos.")
        except Exception as e:
            print(f"[sync_local_pdfs_with_db] Error: {e}")

        return {"synced": matched}
