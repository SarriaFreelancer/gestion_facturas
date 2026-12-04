"""Flujos con Playwright: lectura inteligente, eventos DIAN y descargas de PDF."""
from backend.services.facture_common import *  # noqa: F401,F403
from backend.services.facture_common import _build_chromium_args  # noqa: F401


class FactureWorkflowMixin:
    async def inspect_and_analyze_invoice(self, target_doc_number: str, force_download: bool = False, force_reanalysis: bool = False) -> Dict[str, Any]:
        """
        Descarga la factura en PDF desde Facture.co (si no está descargada),
        ejecuta la lectura inteligente (IA / PDF Parser) para extraer ítems, precios,
        subtotal sin IVA, IVA discriminado y totales, y sugiere la vinculación a Proveedor.
        Protege tokens de IA reutilizando lecturas previas aprobadas o realizadas a menos que se fuerce reanálisis.
        """
        clean_doc = target_doc_number.strip()
        expected_pdf_name = f"Factura_{clean_doc.replace(' ', '_').replace('/', '_')}.pdf"
        dest_pdf_path = os.path.join(UPLOADS_DIR, expected_pdf_name)

        doc_data = None
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM facture_inbox_documents WHERE documentNumber = %s OR id = %s", 
                            (clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}"))
                doc_data = cur.fetchone()

        if not doc_data:
            doc_data = {
                "documentNumber": clean_doc,
                "issuerName": "",
                "issuerNit": "",
                "emissionDate": "",
                "dueDate": "",
                "detailAmount": 0.0,
                "rawDetail": "",
                "aiReadingStatus": "PENDIENTE",
                "aiShortSummary": ""
            }

        current_status = doc_data.get("aiReadingStatus") or "PENDIENTE"
        has_cached_items = False
        cached_items = []
        if doc_data.get("itemsJson"):
            try:
                cached_items = json.loads(doc_data["itemsJson"]) if isinstance(doc_data["itemsJson"], str) else doc_data["itemsJson"]
                if isinstance(cached_items, list) and len(cached_items) > 0:
                    has_cached_items = True
            except Exception:
                pass

        # 1. PROTECCIÓN DE TOKENS Y CONSENSO:
        # Solo reutilizar si la lectura fue explícitamente APROBADA o si ya tiene CONSENSO CONFIRMADO con ítems válidos
        is_approved = (current_status == "APROBADA")
        is_consensus_confirmed = bool(doc_data.get("consensusConfirmed"))
        is_generic_single_item = (len(cached_items) == 1 and any(
            g in (cached_items[0].get("descripcion") or "").upper() 
            for g in ["SE RECIBE DOCUMENTO", "SERVICIO / SUMINISTRO"]
        ))
        valid_cached_reading = (has_cached_items and not is_generic_single_item and is_consensus_confirmed)

        if not force_reanalysis and (is_approved or valid_cached_reading):
            subtotal = float(doc_data.get("subtotalAmount") or 0.0)
            iva = float(doc_data.get("ivaAmount") or 0.0)
            total = float(doc_data.get("detailAmount") or 0.0)
            short_sum = doc_data.get("aiShortSummary") or InvoiceAIService._build_short_summary(cached_items, doc_data.get("rawDetail") or "")

            analysis = {
                "emisor": {"razonSocial": doc_data.get("issuerName"), "nit": doc_data.get("issuerNit")},
                "receptor": {"razonSocial": "ALIMENTOS ENRIKO SAS", "nit": "890330035-2"},
                "numeroFactura": clean_doc,
                "numeroReferencia": doc_data.get("referenceNumber") or "",
                "numeroContrato": doc_data.get("contractNumber") or "",
                "fechaEmision": doc_data.get("emissionDate"),
                "fechaVencimiento": doc_data.get("dueDate"),
                "subtotalSinIva": subtotal,
                "totalIva": iva,
                "totalConIva": total,
                "totalPagarNeto": total,
                "items": cached_items,
                "resumenCorto": short_sum,
                "conceptoPrincipalSugerido": short_sum,
                "resumenEjecutivo": doc_data.get("aiSummary") or f"Factura {clean_doc} de {doc_data.get('issuerName')} por ${total:,.2f} ({len(cached_items)} ítems)",
                "aiReadingStatus": current_status,
                "aiReused": True,
                "tokensConsumed": 0
            }

            supplier_match = self.match_supplier_and_concept(
                issuer_name=doc_data.get("issuerName") or "",
                issuer_nit=doc_data.get("issuerNit") or "",
                amount=total,
                raw_detail=short_sum
            )

            linked_invoice = None
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT id, area, supplier, contractNumber, enFacture, approvalStatus, dianEventsStatus, aiShortSummary FROM invoices WHERE invoiceNumber = %s", (clean_doc,))
                    linked_invoice = cur.fetchone()

            recurrent_match = self.evaluate_recurrent_match(doc_data)

            return {
                "success": True,
                "documentNumber": clean_doc,
                "analysis": analysis,
                "supplierMatch": supplier_match,
                "linkedInvoice": linked_invoice,
                "recurrentMatch": recurrent_match,
                "dianEventsStatus": (linked_invoice.get("dianEventsStatus") if linked_invoice else None) or ("COMPLETADO" if doc_data.get("dianStatus") == "ACEPTADO" else "PENDIENTE"),
                "dianStatus": doc_data.get("dianStatus") or "PENDIENTE",
                "pdfAvailable": os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100,
                "aiSkipped": False,
                "aiReused": True,
                "aiReadingStatus": current_status,
                "pdfUrl": f"/uploads/invoices/{expected_pdf_name}" if os.path.exists(dest_pdf_path) else None
            }

        # 2. Información de Proveedor y Match Recurrente (Solo sugerencia de metadatos, NUNCA sobreescribe ítems)
        recurrent_match = self.evaluate_recurrent_match(doc_data)

        # 3. Marcar estado como 'LEYENDO' en BD
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE facture_inbox_documents 
                    SET aiReadingStatus = 'LEYENDO', updatedAt = NOW()
                    WHERE documentNumber = %s OR id = %s
                """, (clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}"))

        # 4. Verificar si el PDF existente en disco coincide realmente con esta factura
        alt_clean = self._normalize_doc_id(clean_doc)
        alt_pdf_path = os.path.join(UPLOADS_DIR, f"Factura_{alt_clean}.pdf")
        db_pdf_rel = (doc_data.get("pdfPath") or "").strip()
        db_pdf_abs = os.path.abspath(db_pdf_rel) if db_pdf_rel else ""

        if not os.path.exists(dest_pdf_path) or os.path.getsize(dest_pdf_path) <= 100:
            for cand_path in [alt_pdf_path, db_pdf_abs]:
                if cand_path and os.path.exists(cand_path) and os.path.getsize(cand_path) > 100:
                    try:
                        import shutil
                        if os.path.abspath(cand_path) != os.path.abspath(dest_pdf_path):
                            shutil.copyfile(cand_path, dest_pdf_path)
                        break
                    except Exception:
                        pass

        if os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100 and not force_download:
            try:
                pdf_text = InvoiceAIService.extract_text_from_pdf(dest_pdf_path)
                norm_pdf_text = re.sub(r"[^A-Za-z0-9]", "", pdf_text or "").upper()
                norm_doc = self._normalize_doc_id(clean_doc)
                norm_num_only = re.sub(r"^[A-Z]+", "", norm_doc)
                if len(norm_pdf_text) > 50:
                    doc_matches = (
                        clean_doc.upper() in pdf_text.upper()
                        or (norm_doc and norm_doc in norm_pdf_text)
                        or (norm_num_only and len(norm_num_only) >= 4 and norm_num_only in norm_pdf_text)
                    )
                    if not doc_matches:
                        print(f"[AVISO] El PDF en disco {dest_pdf_path} no corresponde a la factura {clean_doc}. Eliminando archivo cruzado para re-descargar.")
                        try:
                            os.remove(dest_pdf_path)
                        except Exception:
                            pass
            except Exception as e:
                print(f"Error verificando PDF en disco: {e}")

        # 5. Descargar PDF vía Playwright ÚNICAMENTE si no existe en disco o si se solicitó force_download
        pdf_already_on_disk = os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100
        if not pdf_already_on_disk or force_download:
            creds = self.get_credentials()
            username = creds.get("username") or FACTURE_USERNAME
            password = creds.get("password") or FACTURE_PASSWORD
            nit = creds.get("nit") or FACTURE_NIT

            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True, args=PLAYWRIGHT_CHROMIUM_ARGS)
                    context = await browser.new_context(
                        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                        viewport={"width": 1440, "height": 900},
                        accept_downloads=True
                    )
                    page = await context.new_page()

                    # Login & Empresa
                    await self._ensure_logged_in(page, username, password, nit)

                    # Navegar y buscar documento en su carpeta correspondiente o global
                    folder_hint = (doc_data.get("folderType") or "Recibidos").lower()
                    await self._navigate_to_inbox_recibidos(page)

                    found = False
                    if "contado" in folder_hint:
                        contado_btn = page.locator('text="Contado"').first
                        if await contado_btn.count() > 0:
                            await contado_btn.click()
                            await page.wait_for_timeout(2000)
                        if "procesados" in folder_hint:
                            proc_t = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                            if await proc_t.count() > 0:
                                await proc_t.click()
                                await page.wait_for_timeout(1500)
                    elif "procesados" in folder_hint:
                        proc_t = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                        if await proc_t.count() > 0:
                            await proc_t.click()
                            await page.wait_for_timeout(1500)

                    found = await self._find_and_open_invoice_with_pagination(page, clean_doc, max_pages=20)

                    if not found:
                        await self._navigate_to_inbox_recibidos(page)
                        found = await self._find_and_open_invoice_with_pagination(page, clean_doc, max_pages=15)

                    if found:
                        try:
                            await page.wait_for_selector("mat-card", timeout=4000)
                            card_text = await page.inner_text("mat-card")
                            remitente_m = re.search(r"Remitente:\s*([^\n\r]+)", card_text)
                            monto_m = re.search(r"Monto:\s*\$\s*([\d,.]+)", card_text)
                            emision_m = re.search(r"Fecha de emisi[oó]n:\s*([\d\-]+)", card_text)
                            vence_m = re.search(r"Fecha de vencimiento:\s*([\d\-]+)", card_text)
                            tracking_m = re.search(r"Tracking ID:\s*([a-zA-Z0-9\-]+)", card_text)

                            if remitente_m: doc_data["issuerName"] = remitente_m.group(1).strip()
                            if emision_m: doc_data["emissionDate"] = emision_m.group(1).strip()
                            if vence_m: doc_data["dueDate"] = vence_m.group(1).strip()
                            if tracking_m: doc_data["trackingId"] = tracking_m.group(1).strip()
                            if monto_m: doc_data["detailAmount"] = InvoiceAIService._parse_currency_str(monto_m.group(1))
                        except Exception:
                            pass

                        download_btn = page.locator(
                            'button:has(mat-icon:has-text("get_app")), '
                            'button[mattooltip="Descargar PDF"]:has(mat-icon:has-text("get_app")), '
                            'mat-icon:has-text("get_app"), '
                            'button[mattooltip="Descargar PDF"]'
                        ).first
                        if await download_btn.count() > 0:
                            try:
                                await download_btn.wait_for(state="visible", timeout=8000)
                                async with page.expect_download(timeout=25000) as download_info:
                                    await download_btn.click()
                                download = await download_info.value
                                await download.save_as(dest_pdf_path)
                                ensure_extracted_pdf(dest_pdf_path)

                                if alt_pdf_path != dest_pdf_path and os.path.exists(dest_pdf_path):
                                    try:
                                        import shutil
                                        shutil.copyfile(dest_pdf_path, alt_pdf_path)
                                    except Exception:
                                        pass

                                with self.repo.get_connection() as conn:
                                    with conn.cursor() as cur:
                                        cur.execute("""
                                            UPDATE facture_inbox_documents 
                                            SET pdfDownloaded = 1, pdfPath = %s, updatedAt = NOW()
                                            WHERE documentNumber = %s OR documentNumber = %s OR id = %s
                                        """, (dest_pdf_path, clean_doc, doc_data.get("documentNumber", clean_doc), doc_data.get("id", "")))
                            except Exception as dl_err:
                                print(f"Aviso durante descarga de PDF: {dl_err}")
                                pass

                    await browser.close()
            except Exception as e:
                print(f"Error descargando PDF en vivo: {e}")

        # 6. Validación de disponibilidad del PDF físico antes de llamar a la IA
        pdf_exists = os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100

        if not pdf_exists:
            print(f"[AVISO] Factura {clean_doc}: PDF no disponible. Omitiendo lectura con IA para no gastar tokens.")
            analysis = InvoiceAIService._deterministic_invoice_parser("", doc_data)
            analysis["aiSkipped"] = True
            analysis["aiReason"] = "El visor no encontró el archivo PDF físico de la factura. Se omitió la llamada a IA para proteger tokens."

            supplier_match = self.match_supplier_and_concept(
                issuer_name=doc_data.get("issuerName") or "",
                issuer_nit=doc_data.get("issuerNit") or "",
                amount=float(doc_data.get("detailAmount") or 0.0),
                raw_detail=analysis.get("resumenCorto") or doc_data.get("rawDetail") or ""
            )

            linked_invoice = None
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT id, area, supplier, contractNumber, enFacture, approvalStatus, dianEventsStatus, aiShortSummary FROM invoices WHERE invoiceNumber = %s", (clean_doc,))
                    linked_invoice = cur.fetchone()

            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE facture_inbox_documents SET aiReadingStatus = 'PENDIENTE' WHERE documentNumber = %s OR id = %s", (clean_doc, f"facture-{clean_doc}"))

            return {
                "success": True,
                "documentNumber": clean_doc,
                "analysis": analysis,
                "supplierMatch": supplier_match,
                "linkedInvoice": linked_invoice,
                "recurrentMatch": recurrent_match,
                "pdfAvailable": False,
                "aiSkipped": True,
                "aiReadingStatus": "PENDIENTE",
                "message": "El visor no encontró el archivo PDF de la factura. Se omitió la lectura con IA para no consumir tokens.",
                "pdfUrl": None
            }

        # 7. Análisis con IA Multimodal (Gemini AI)
        analysis = InvoiceAIService.analyze_invoice_pdf(dest_pdf_path, doc_data)

        # 8. Matching de Proveedor y Concepto
        emisor_info = analysis.get("emisor") if isinstance(analysis.get("emisor"), dict) else {}
        supplier_match = self.match_supplier_and_concept(
            issuer_name=doc_data.get("issuerName") or emisor_info.get("razonSocial") or "",
            issuer_nit=doc_data.get("issuerNit") or emisor_info.get("nit") or "",
            amount=float(analysis.get("totalConIva") or doc_data.get("detailAmount") or 0.0),
            raw_detail=analysis.get("resumenCorto") or analysis.get("conceptoPrincipalSugerido") or doc_data.get("rawDetail") or ""
        )

        # 9. Actualizar base de datos con los resultados del análisis
        items_json_str = json.dumps(analysis.get("items", []))
        detected_contract = analysis.get("numeroContrato") or ""
        short_summary = analysis.get("resumenCorto") or ""
        total_con_iva = float(analysis.get("totalConIva") or 0.0)
        if total_con_iva <= 0:
            total_con_iva = round(float(analysis.get("subtotalSinIva") or 0.0) + float(analysis.get("totalIva") or 0.0), 2)

        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE facture_inbox_documents
                    SET subtotalAmount = %s,
                        ivaAmount = %s,
                        itemsJson = %s,
                        aiSummary = %s,
                        aiShortSummary = %s,
                        aiReadingStatus = 'LECTURA REALIZADA',
                        detailAmount = IF((detailAmount <= 0 OR detailAmount IS NULL) AND %s > 0, %s, detailAmount),
                        contractNumber = IF(%s != '', %s, contractNumber),
                        dueDate = IF(%s != '', %s, dueDate),
                        pdfDownloaded = IF(%s = 1, 1, pdfDownloaded),
                        pdfPath = IF(%s != '', %s, pdfPath),
                        consensusConfirmed = %s,
                        verificationPasses = %s
                    WHERE documentNumber = %s OR id = %s
                """, (
                    analysis.get("subtotalSinIva", 0.0),
                    analysis.get("totalIva", 0.0),
                    items_json_str,
                    analysis.get("resumenEjecutivo", ""),
                    short_summary,
                    total_con_iva, total_con_iva,
                    detected_contract, detected_contract,
                    doc_data.get("dueDate", ""), doc_data.get("dueDate", ""),
                    1 if os.path.exists(dest_pdf_path) else 0,
                    dest_pdf_path if os.path.exists(dest_pdf_path) else "",
                    dest_pdf_path if os.path.exists(dest_pdf_path) else "",
                    1 if analysis.get("consensusConfirmed") else 0,
                    int(analysis.get("verificationPasses") or 2),
                    clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}"
                ))

                # Si ya existe en invoices, actualizar inmediatamente valores, ítems, contrato y resumen
                cur.execute("""
                    UPDATE invoices
                    SET aiShortSummary = %s,
                        service = IF(service = '' OR service LIKE '%%Se recibe documento%%', %s, service),
                        itemsJson = IF(%s IS NOT NULL AND %s != '' AND %s != '[]', %s, itemsJson),
                        value = IF(%s > 0, %s, value),
                        amount = IF(%s > 0, %s, amount),
                        contractNumber = IF((contractNumber IS NULL OR contractNumber = '') AND %s != '', %s, contractNumber),
                        aiReadingStatus = 'LECTURA REALIZADA',
                        updatedAt = NOW()
                    WHERE invoiceNumber = %s OR id = %s OR (pdfOriginalName IS NOT NULL AND INSTR(pdfOriginalName, %s) > 0)
                """, (
                    short_summary, short_summary,
                    items_json_str, items_json_str, items_json_str, items_json_str,
                    total_con_iva, total_con_iva,
                    total_con_iva, total_con_iva,
                    detected_contract, detected_contract,
                    clean_doc, clean_doc, clean_doc
                ))

                # Si existe en invoices, regenerar presolicitud SAP para que refleje de inmediato los ítems leídos
                cur.execute("SELECT id FROM invoices WHERE invoiceNumber = %s OR id = %s LIMIT 1", (clean_doc, clean_doc))
                inv_match = cur.fetchone()
                if inv_match:
                    try:
                        self.repo.regenerate_sap_presolicitud(inv_match["id"])
                    except Exception:
                        pass
                conn.commit()

        linked_invoice = None
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, area, supplier, contractNumber, enFacture, approvalStatus, dianEventsStatus, aiShortSummary FROM invoices WHERE invoiceNumber = %s", (clean_doc,))
                linked_invoice = cur.fetchone()

        analysis["aiReadingStatus"] = "LECTURA REALIZADA"
        return {
            "success": True,
            "documentNumber": clean_doc,
            "analysis": analysis,
            "supplierMatch": supplier_match,
            "linkedInvoice": linked_invoice,
            "recurrentMatch": recurrent_match,
            "dianEventsStatus": (linked_invoice.get("dianEventsStatus") if linked_invoice else None) or ("COMPLETADO" if doc_data.get("dianStatus") == "ACEPTADO" else "PENDIENTE"),
            "dianStatus": doc_data.get("dianStatus") or "PENDIENTE",
            "pdfAvailable": True,
            "aiSkipped": bool(analysis.get("aiSkipped", False)),
            "aiReadingStatus": "LECTURA REALIZADA",
            "pdfUrl": f"/uploads/invoices/{expected_pdf_name}" if os.path.exists(dest_pdf_path) else None
        }

    async def process_single_invoice_workflow(
        self, 
        target_doc_number: str, 
        execute_events: bool = False,
        download_pdf: bool = True,
        override_responsible: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Flujo de Fases Automatizado:
        - FASE 1: Login en Facture.co & Selección de Empresa (NIT 890330035).
        - FASE 2: Navegación a Documentos -> Inbox -> Recibidos.
        - FASE 3: Búsqueda con Paginación Automática del documento.
        - FASE 4: Apertura y Ejecución de Eventos en Barra Superior (Acuse, Recibo, Aceptación con 3 campos).
        - FASE 5: Descarga de la Factura en PDF.
        - FASE 6: Retorno Seguro a Recibidos mediante botón de flecha atrás.
        """
        creds = self.get_credentials()
        username = creds.get("username") or FACTURE_USERNAME
        password = creds.get("password") or FACTURE_PASSWORD
        nit = creds.get("nit") or FACTURE_NIT

        resp_name = (override_responsible or {}).get("name") or creds.get("responsibleName") or FACTURE_RESPONSIBLE_NAME
        resp_last = (override_responsible or {}).get("lastName") or creds.get("responsibleLastName") or FACTURE_RESPONSIBLE_LAST_NAME
        resp_id = (override_responsible or {}).get("idNumber") or creds.get("responsibleIdNumber") or FACTURE_RESPONSIBLE_ID

        steps_log = []
        downloaded_file_path = None

        self.add_audit_log(
            action_type="WORKFLOW_START",
            status="INFO",
            message=f"Iniciando flujo automatizado por fases para documento {target_doc_number}.",
            doc_number=target_doc_number
        )

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=PLAYWRIGHT_CHROMIUM_ARGS)
                context = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1440, "height": 900},
                    accept_downloads=True
                )
                page = await context.new_page()

                # --- FASE 1: LOGIN & SELECCIÓN DE EMPRESA ---
                steps_log.append({"phase": 1, "name": "Autenticación", "status": "RUNNING"})
                await self._ensure_logged_in(page, username, password, nit)
                steps_log[-1]["status"] = "SUCCESS"

                # --- FASE 2: NAVEGACIÓN A INBOX -> RECIBIDOS / CARPETA DEL DOCUMENTO ---
                steps_log.append({"phase": 2, "name": "Navegación a Recibidos", "status": "RUNNING"})
                folder_hint = "Recibidos"
                try:
                    with self.repo.get_connection() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT folderType FROM facture_inbox_documents WHERE documentNumber = %s OR id = %s LIMIT 1",
                                (target_doc_number, f"facture-{target_doc_number.replace(' ', '-').replace('/', '-')}")
                            )
                            row_f = cur.fetchone()
                            if row_f and row_f.get("folderType"):
                                folder_hint = row_f["folderType"]
                except Exception:
                    pass

                await self._navigate_to_inbox_recibidos(page)
                folder_lower = folder_hint.lower()
                if "contado" in folder_lower:
                    contado_btn = page.locator('text="Contado"').first
                    if await contado_btn.count() > 0:
                        await contado_btn.click()
                        await page.wait_for_timeout(2500)
                if "procesados" in folder_lower:
                    proc_t = page.locator("div[role='tab']:has-text('PROCESADOS'), .mat-mdc-tab:has-text('PROCESADOS'), button:has-text('PROCESADOS')").first
                    if await proc_t.count() > 0:
                        await proc_t.click()
                        await page.wait_for_timeout(2500)
                steps_log[-1]["status"] = "SUCCESS"

                # --- FASE 3: BÚSQUEDA Y PAGINACIÓN ---
                steps_log.append({"phase": 3, "name": "Búsqueda & Paginación", "status": "RUNNING"})
                found = await self._find_and_open_invoice_with_pagination(page, target_doc_number, max_pages=20)
                if not found and "contado" not in folder_lower:
                    # Respaldo: buscar en Contado -> Recibidos si no estaba en Crédito
                    contado_btn = page.locator('text="Contado"').first
                    if await contado_btn.count() > 0:
                        await contado_btn.click()
                        await page.wait_for_timeout(2500)
                        found = await self._find_and_open_invoice_with_pagination(page, target_doc_number, max_pages=15)
                if not found:
                    steps_log[-1]["status"] = "NOT_FOUND"
                    raise ValueError(f"El documento {target_doc_number} no fue encontrado en las páginas de {folder_hint}.")
                steps_log[-1]["status"] = "SUCCESS"

                # Extraer y persistir detalles completos del <mat-card> de la factura
                try:
                    await page.wait_for_selector("mat-card", timeout=4000)
                    card_text = await page.inner_text("mat-card")
                    remitente_m = re.search(r"Remitente:\s*([^\n\r]+)", card_text)
                    tipo_doc_m = re.search(r"Tipo de documento:\s*([^\n\r]+)", card_text)
                    num_doc_m = re.search(r"No\.\s*de documento:\s*([^\n\r]+)", card_text)
                    monto_m = re.search(r"Monto:\s*\$\s*([\d,.]+)", card_text)
                    emision_m = re.search(r"Fecha de emisi[oó]n:\s*([\d\-]+)", card_text)
                    vence_m = re.search(r"Fecha de vencimiento:\s*([\d\-]+)", card_text)
                    tracking_m = re.search(r"Tracking ID:\s*([a-zA-Z0-9\-]+)", card_text)

                    card_issuer = remitente_m.group(1).strip() if remitente_m else ""
                    card_doc_type = tipo_doc_m.group(1).strip() if tipo_doc_m else ""
                    card_doc_num = num_doc_m.group(1).strip() if num_doc_m else target_doc_number
                    card_amount = float(monto_m.group(1).replace(",", "")) if monto_m else 0.0
                    card_emission = emision_m.group(1).strip() if emision_m else ""
                    card_vence = vence_m.group(1).strip() if vence_m else ""
                    card_tracking = tracking_m.group(1).strip() if tracking_m else ""

                    with self.repo.get_connection() as conn:
                        with conn.cursor() as cur:
                            cur.execute("""
                                UPDATE facture_inbox_documents
                                SET issuerName = IF(%s != '', %s, issuerName),
                                    docType = IF(%s != '', %s, docType),
                                    emissionDate = IF(%s != '', %s, emissionDate),
                                    dueDate = %s,
                                    trackingId = %s,
                                    detailAmount = IF(%s > 0, %s, detailAmount)
                                WHERE documentNumber = %s OR id = %s
                            """, (
                                card_issuer, card_issuer,
                                card_doc_type, card_doc_type,
                                card_emission, card_emission,
                                card_vence,
                                card_tracking,
                                card_amount, card_amount,
                                target_doc_number, f"facture-{target_doc_number.replace(' ', '-').replace('/', '-')}"
                            ))
                except Exception:
                    pass

                # --- FASE 4: EJECUCIÓN DE EVENTOS EN BARRA SUPERIOR ---
                if execute_events:
                    dian_events = {"030": "NO_ENCONTRADO", "032": "NO_ENCONTRADO", "033": "NO_ENCONTRADO"}
                    steps_log.append({"phase": 4, "name": "Eventos DIAN / RADIAN", "status": "RUNNING"})
                    
                    # 1. Evento: Acuse de Recibo (030) - Icono 'drafts'
                    acuse_btn = page.locator('button:has(mat-icon:has-text("drafts")), button:has-text("Acuse"), button[title*="Acuse"]').first
                    if await acuse_btn.count() > 0 and await acuse_btn.is_visible():
                        dian_events["030"] = "EJECUTADO"
                        self.add_audit_log(
                            action_type="EVENT_030_ACUSE",
                            status="INFO",
                            message=f"Ejecutando doble click en Acuse (drafts) para documento {target_doc_number}...",
                            doc_number=target_doc_number
                        )
                        await acuse_btn.dblclick()
                        await page.wait_for_timeout(3000)

                        # Esperar apertura del formulario con el campo Motivo
                        motive_select = page.locator('mat-select[formcontrolname="motive"], mat-form-field:has(mat-label:has-text("Motivo")) mat-select').first
                        if await motive_select.count() > 0 and await motive_select.is_visible():
                            await motive_select.click()
                            await page.wait_for_timeout(1200)

                            # Seleccionar opción "Acuse" en el overlay desplegable
                            acuse_option = page.locator('mat-option:has-text("Acuse"), .mat-mdc-option:has-text("Acuse"), [role="option"]:has-text("Acuse")').first
                            if await acuse_option.count() > 0 and await acuse_option.is_visible():
                                await acuse_option.click()
                                await page.wait_for_timeout(1000)

                            # Click en botón Guardar
                            guardar_btn = page.locator('button[mattooltip="Guardar"], button[mattooltip*="Guardar"], button:has-text("Guardar"), button:has(mat-icon:has-text("save"))').first
                            if await guardar_btn.count() == 0:
                                g_tip = page.locator('div[role="tooltip"]:has-text("Guardar")').first
                                if await g_tip.count() > 0:
                                    g_id = await g_tip.get_attribute("id")
                                    if g_id:
                                        guardar_btn = page.locator(f'button[aria-describedby="{g_id}"]').first

                            if await guardar_btn.count() > 0 and await guardar_btn.is_visible():
                                await guardar_btn.click()
                                await page.wait_for_timeout(3500)

                            # Confirmar modal si aparece después de Guardar
                            post_confirm = page.locator('mat-dialog-container button:has-text("Aceptar"), mat-dialog-container button:has-text("Confirmar"), mat-dialog-container button:has-text("Sí")').first
                            if await post_confirm.count() > 0 and await post_confirm.is_visible():
                                await post_confirm.click()
                                await page.wait_for_timeout(2000)

                            # Click en botón Volver
                            volver_btn = page.locator('button[mattooltip="Volver"], button[mattooltip*="Volver"], button:has-text("Volver"), button:has(mat-icon:has-text("arrow_back")), button:has(mat-icon:has-text("keyboard_backspace"))').first
                            if await volver_btn.count() == 0:
                                v_tip = page.locator('div[role="tooltip"]:has-text("Volver")').first
                                if await v_tip.count() > 0:
                                    v_id = await v_tip.get_attribute("id")
                                    if v_id:
                                        volver_btn = page.locator(f'button[aria-describedby="{v_id}"]').first

                            if await volver_btn.count() > 0 and await volver_btn.is_visible():
                                await volver_btn.click()
                                await page.wait_for_timeout(3000)

                    # 2. Evento: Recibo del Bien / Servicio (032) - Icono 'received' SVG -> /action/RECEIVEGOODS
                    recibo_btn = page.locator('button:has(mat-icon[svgicon="received"]), button:has(mat-icon[data-mat-icon-name="received"]), button:has-text("Recibo de Bien"), button:has-text("Recepción de Bien"), button:has-text("Recibo del bien"), button[title*="Recibo"]').first
                    if await recibo_btn.count() > 0 and await recibo_btn.is_visible():
                        dian_events["032"] = "EJECUTADO"
                        self.add_audit_log(
                            action_type="EVENT_032_RECIBO",
                            status="INFO",
                            message=f"Ejecutando Recibo de Bien / Servicio (RECEIVEGOODS) para documento {target_doc_number}...",
                            doc_number=target_doc_number
                        )
                        await recibo_btn.click()
                        await page.wait_for_timeout(2500)
                        if "RECEIVEGOODS" not in (page.url or "").upper() and await page.locator('mat-form-field:has(mat-label:has-text("Motivo"))').count() == 0:
                            await recibo_btn.dblclick()
                            await page.wait_for_timeout(2500)

                        # 2.1 Seleccionar Motivo -> Otro
                        motive_rec_select = page.locator('mat-form-field:has(mat-label:has-text("Motivo")) mat-select, mat-select[formcontrolname="motive"]').first
                        if await motive_rec_select.count() > 0 and await motive_rec_select.is_visible():
                            await motive_rec_select.click()
                            await page.wait_for_timeout(1000)
                            otro_option = page.locator('mat-option:has-text("Otro"), .mat-mdc-option:has-text("Otro"), [role="option"]:has-text("Otro")').first
                            if await otro_option.count() > 0 and await otro_option.is_visible():
                                await otro_option.click()
                                await page.wait_for_timeout(800)

                        # 2.2 Seleccionar Tipo de identificación -> Cédula de Ciudadanía
                        id_type_select = page.locator('mat-form-field:has(mat-label:has-text("Tipo de identificaci")) mat-select, mat-select[formcontrolname*="type" i], mat-select[formcontrolname*="identif" i]').first
                        if await id_type_select.count() > 0 and await id_type_select.is_visible():
                            await id_type_select.click()
                            await page.wait_for_timeout(1000)
                            cc_option = page.locator('mat-option:has-text("Cédula de Ciudadanía"), .mat-mdc-option:has-text("Cédula de Ciudadanía"), [role="option"]:has-text("Cédula de Ciudadanía")').first
                            if await cc_option.count() > 0 and await cc_option.is_visible():
                                await cc_option.click()
                                await page.wait_for_timeout(800)

                        # 2.3 Llenar No. de identificación, Nombres y Apellidos
                        rec_id_input = page.locator('mat-form-field:has(mat-label:has-text("No. de identificaci")) input, input[formcontrolname*="identif" i], input[formcontrolname*="document" i], input[placeholder*="identificaci" i]').first
                        if await rec_id_input.count() > 0 and await rec_id_input.is_visible():
                            await rec_id_input.fill(resp_id)

                        rec_name_input = page.locator('mat-form-field:has(mat-label:has-text("Nombres")) input, input[formcontrolname*="first" i], input[formcontrolname="name"], input[placeholder*="Nombres" i]').first
                        if await rec_name_input.count() > 0 and await rec_name_input.is_visible():
                            await rec_name_input.fill(resp_name)

                        rec_last_input = page.locator('mat-form-field:has(mat-label:has-text("Apellidos")) input, input[formcontrolname*="last" i], input[placeholder*="Apellidos" i]').first
                        if await rec_last_input.count() > 0 and await rec_last_input.is_visible():
                            await rec_last_input.fill(resp_last)

                        await page.wait_for_timeout(500)

                        # 2.4 Click en botón Guardar (icono floppy disk abajo a la derecha)
                        save_rec_btn = page.locator('button:has(mat-icon:has-text("save")), button[mattooltip*="Guardar"], button:has-text("Guardar")').first
                        if await save_rec_btn.count() > 0 and await save_rec_btn.is_visible():
                            await save_rec_btn.click()
                            await page.wait_for_timeout(4000)

                        confirm_btn = page.locator('mat-dialog-container button:has-text("Aceptar"), mat-dialog-container button:has-text("Confirmar"), mat-dialog-container button:has-text("Sí")').first
                        if await confirm_btn.count() > 0 and await confirm_btn.is_visible():
                            await confirm_btn.click()
                            await page.wait_for_timeout(3000)

                    # 3. Evento: Aceptación Expresa (033) - Icono 'check_circle' -> Aceptar documento
                    acept_btn = page.locator('button:has(mat-icon:has-text("check_circle")), button[mattooltip*="Aceptar" i], button[mattooltip*="Aceptaci" i], button:has-text("Aceptación"), button:has-text("Aceptación expresa")').first
                    if await acept_btn.count() > 0 and await acept_btn.is_visible():
                        dian_events["033"] = "EJECUTADO"
                        self.add_audit_log(
                            action_type="EVENT_033_ACEPTACION",
                            status="INFO",
                            message=f"Ejecutando Aceptación Expresa (033) para documento {target_doc_number}...",
                            doc_number=target_doc_number
                        )
                        await acept_btn.click()
                        await page.wait_for_timeout(2500)
                        if await page.locator('h2:has-text("Aceptar documento"), app-inbox-action').count() == 0:
                            await acept_btn.dblclick()
                            await page.wait_for_timeout(2500)

                        # 3.1 Seleccionar Motivo -> Aceptación
                        motive_acc_select = page.locator('mat-form-field:has(mat-label:has-text("Motivo")) mat-select, mat-select[formcontrolname="motive"]').first
                        if await motive_acc_select.count() > 0 and await motive_acc_select.is_visible():
                            await motive_acc_select.click()
                            await page.wait_for_timeout(1000)
                            acc_option = page.locator('mat-option:has-text("Aceptación"), .mat-mdc-option:has-text("Aceptación"), [role="option"]:has-text("Aceptación")').first
                            if await acc_option.count() > 0 and await acc_option.is_visible():
                                await acc_option.click()
                                await page.wait_for_timeout(800)

                        # 3.2 Click en botón Guardar (icono floppy disk abajo a la derecha)
                        save_acc_btn = page.locator('button:has(mat-icon:has-text("save")), button[mattooltip*="Guardar"], button:has-text("Guardar")').first
                        if await save_acc_btn.count() > 0 and await save_acc_btn.is_visible():
                            await save_acc_btn.click()
                            await page.wait_for_timeout(4000)

                        # Confirmar modal si aparece después de Guardar
                        send_btn = page.locator('mat-dialog-container button:has-text("Enviar"), mat-dialog-container button:has-text("Aceptar"), mat-dialog-container button:has-text("Confirmar"), mat-dialog-container button:has-text("Sí")').first
                        if await send_btn.count() > 0 and await send_btn.is_visible():
                            await send_btn.click()
                            await page.wait_for_timeout(3000)

                    steps_log[-1]["events"] = dian_events
                    if all(v == "EJECUTADO" for v in dian_events.values()):
                        steps_log[-1]["status"] = "SUCCESS"
                    elif "EJECUTADO" in dian_events.values():
                        # Solo algunos eventos: no marcar la factura como aceptada.
                        steps_log[-1]["status"] = "PARTIAL"
                    else:
                        # No apareció ningún botón de evento: no marcar la factura como aceptada.
                        steps_log[-1]["status"] = "NO_EVENT_BUTTONS"
                    if steps_log[-1]["status"] == "SUCCESS":
                        try:
                            with self.repo.get_connection() as conn:
                                with conn.cursor() as cur:
                                    cur.execute("UPDATE invoices SET dianEventsStatus = 'COMPLETADO' WHERE invoiceNumber = %s", (target_doc_number,))
                                    cur.execute("UPDATE facture_inbox_documents SET dianStatus = 'ACEPTADO' WHERE documentNumber = %s OR id = %s", (target_doc_number, f"facture-{target_doc_number}"))
                                    conn.commit()
                        except Exception as db_e:
                            print(f"Aviso actualizando DIAN status en DB: {db_e}")
                else:
                    steps_log.append({"phase": 4, "name": "Eventos DIAN / RADIAN", "status": "SKIPPED_READONLY"})

                # --- FASE 5: DESCARGA DEL PDF ---
                if download_pdf:
                    steps_log.append({"phase": 5, "name": "Descarga de Factura (PDF)", "status": "RUNNING"})
                    download_btn = page.locator(
                        'button:has(mat-icon:has-text("get_app")), '
                        'button[mattooltip="Descargar PDF"]:has(mat-icon:has-text("get_app")), '
                        'mat-icon:has-text("get_app"), '
                        'button[mattooltip="Descargar PDF"]'
                    ).first
                    
                    if await download_btn.count() > 0:
                        try:
                            await download_btn.wait_for(state="visible", timeout=8000)
                            async with page.expect_download(timeout=25000) as download_info:
                                await download_btn.click()
                            download = await download_info.value
                            clean_fname = f"Factura_{target_doc_number.replace(' ', '_').replace('/', '_')}.pdf"
                            dest_path = os.path.join(UPLOADS_DIR, clean_fname)
                            await download.save_as(dest_path)
                            ensure_extracted_pdf(dest_path)

                            # Copiar a la jerarquía de carpetas: uploads/<Área>/<Proveedor>/<Año>/<Mes>/
                            final_storage_path = dest_path
                            try:
                                with self.repo.get_connection() as conn:
                                    with conn.cursor() as cur:
                                        cur.execute("SELECT issuerName, emissionDate, issuerNit FROM facture_inbox_documents WHERE documentNumber = %s OR id = %s", (target_doc_number, f"facture-{target_doc_number}"))
                                        f_doc = cur.fetchone() or {}
                                        iss_name = f_doc.get("issuerName") or "Proveedores_Varios"
                                        iss_emiss = f_doc.get("emissionDate") or ""
                                        iss_nit = f_doc.get("issuerNit") or ""
                                        
                                        sup_area = "General"
                                        cur.execute("SELECT area FROM suppliers WHERE LOWER(name) = LOWER(%s) OR nit = %s LIMIT 1", (iss_name, iss_nit))
                                        s_row = cur.fetchone()
                                        if s_row and s_row.get("area"):
                                            sup_area = s_row["area"]

                                        hier_folder = ensure_invoice_target_dir(
                                            area_name=sup_area,
                                            supplier_name=iss_name,
                                            date_str=iss_emiss
                                        )
                                        hier_file = os.path.join(hier_folder, clean_fname)
                                        import shutil
                                        shutil.copyfile(dest_path, hier_file)
                                        final_storage_path = hier_file
                            except Exception as hier_e:
                                print(f"Aviso guardando en jerarquía de carpetas Facture: {hier_e}")

                            downloaded_file_path = final_storage_path
                            steps_log[-1]["status"] = "SUCCESS"
                            steps_log[-1]["filePath"] = final_storage_path

                            alt_clean = self._normalize_doc_id(target_doc_number)
                            alt_pdf_path = os.path.join(UPLOADS_DIR, f"Factura_{alt_clean}.pdf")
                            if alt_pdf_path != dest_path and os.path.exists(dest_path):
                                try:
                                    import shutil
                                    shutil.copyfile(dest_path, alt_pdf_path)
                                except Exception:
                                    pass

                            with self.repo.get_connection() as conn:
                                with conn.cursor() as cur:
                                    cur.execute("""
                                        UPDATE facture_inbox_documents 
                                        SET pdfDownloaded = 1, pdfPath = %s, updatedAt = NOW()
                                        WHERE documentNumber = %s OR id = %s
                                    """, (final_storage_path, target_doc_number, f"facture-{target_doc_number}"))
                        except Exception as dl_err:
                            steps_log[-1]["status"] = f"ERROR: {str(dl_err)}"
                    else:
                        steps_log[-1]["status"] = "DOWNLOAD_BUTTON_NOT_FOUND"

                # --- FASE 6: RETORNO A RECIBIDOS CON BOTÓN DE FLECHA ATRÁS ---
                steps_log.append({"phase": 6, "name": "Retorno a Recibidos", "status": "RUNNING"})
                back_btn = page.locator('button:has-text("arrow_back"), button mat-icon:has-text("arrow_back"), button[aria-label="Volver"], button[aria-label="Atrás"], button:has-text("Volver")').first
                if await back_btn.count() > 0 and await back_btn.is_visible():
                    await back_btn.click()
                    await page.wait_for_timeout(3000)
                    steps_log[-1]["status"] = "SUCCESS"
                    # El estado DIAN se actualiza en la FASE 4 solo cuando se ejecutan eventos;
                    # una descarga sin eventos no debe marcar la factura como ACEPTADA.
                else:
                    # Fallback de navegación hacia atrás
                    await page.go_back()
                    await page.wait_for_timeout(2000)
                    steps_log[-1]["status"] = "SUCCESS_VIA_HISTORY"

                await browser.close()

            self.add_audit_log(
                action_type="WORKFLOW_COMPLETE",
                status="SUCCESS",
                message=f"Flujo completado para factura {target_doc_number}. Fases: {[s['name'] + ': ' + s['status'] for s in steps_log]}",
                doc_number=target_doc_number
            )

            return {
                "success": True,
                "documentNumber": target_doc_number,
                "steps": steps_log,
                "dianEvents": next((st.get("events") for st in steps_log if st.get("phase") == 4 and st.get("events")), None),
                "downloadedPdf": downloaded_file_path,
                "completedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }

        except Exception as e:
            err_msg = str(e) or repr(e)
            self.add_audit_log(
                action_type="WORKFLOW_ERROR",
                status="ERROR",
                message=f"Error en flujo automatizado para {target_doc_number}: {err_msg}",
                doc_number=target_doc_number
            )
            return {
                "success": False,
                "documentNumber": target_doc_number,
                "steps": steps_log,
                "error": err_msg,
                "completedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }

    async def download_single_pdf_live(self, target_doc_number: str) -> Optional[str]:
        """
        Descarga el PDF de un documento específico de Facture.co en vivo usando Playwright.
        Retorna la ruta absoluta del PDF descargado o None si falló.
        """
        clean_doc = target_doc_number.strip()
        clean_fname = f"Factura_{clean_doc.replace(' ', '_').replace('/', '_')}.pdf"
        dest_pdf_path = os.path.join(UPLOADS_DIR, clean_fname)

        if os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100:
            return dest_pdf_path

        creds = self.get_credentials()
        username = creds.get("username") or FACTURE_USERNAME
        password = creds.get("password") or FACTURE_PASSWORD
        nit = creds.get("nit") or FACTURE_NIT

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=PLAYWRIGHT_CHROMIUM_ARGS)
                context = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1440, "height": 900},
                    accept_downloads=True
                )
                page = await context.new_page()

                # 1. Login
                await self._ensure_logged_in(page, username, password, nit)

                # 2. Navegar a Inbox
                await self._navigate_to_inbox_recibidos(page)

                # 3. Buscar y abrir documento
                folder_hint = "Recibidos"
                try:
                    with self.repo.get_connection() as conn:
                        with conn.cursor() as cur:
                            cur.execute("SELECT folderType FROM facture_inbox_documents WHERE documentNumber = %s LIMIT 1", (clean_doc,))
                            r = cur.fetchone()
                            if r and r.get("folderType"):
                                folder_hint = r["folderType"]
                except Exception:
                    pass

                if "contado" in folder_hint.lower():
                    contado_btn = page.locator('text="Contado"').first
                    if await contado_btn.count() > 0:
                        await contado_btn.click()
                        await page.wait_for_timeout(2000)
                    if "procesados" in folder_hint.lower():
                        proc_t = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                        if await proc_t.count() > 0:
                            await proc_t.click()
                            await page.wait_for_timeout(1500)
                elif "procesados" in folder_hint.lower():
                    proc_t = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                    if await proc_t.count() > 0:
                        await proc_t.click()
                        await page.wait_for_timeout(1500)

                found = await self._find_and_open_invoice_with_pagination(page, clean_doc, max_pages=15)
                if not found:
                    await self._navigate_to_inbox_recibidos(page)
                    found = await self._find_and_open_invoice_with_pagination(page, clean_doc, max_pages=10)

                if found:
                    await page.wait_for_timeout(2000)
                    dl_btn = page.locator(
                        'button[mattooltip*="Descargar PDF"], '
                        'button:has(mat-icon:has-text("get_app")), '
                        'button:has(mat-icon:has-text("description")):has-text("Descargar PDF"), '
                        'button[mattooltip="Descargar PDF"]'
                    ).first
                    if await dl_btn.count() > 0:
                        await dl_btn.wait_for(state="visible", timeout=8000)
                        async with page.expect_download(timeout=25000) as dl_info:
                            await dl_btn.click()
                        dl = await dl_info.value
                        await dl.save_as(dest_pdf_path)
                        ensure_extracted_pdf(dest_pdf_path)

                        alt_clean = self._normalize_doc_id(clean_doc)
                        alt_pdf_path = os.path.join(UPLOADS_DIR, f"Factura_{alt_clean}.pdf")
                        if alt_pdf_path != dest_pdf_path and os.path.exists(dest_pdf_path):
                            try:
                                import shutil
                                shutil.copyfile(dest_pdf_path, alt_pdf_path)
                            except Exception:
                                pass

                        with self.repo.get_connection() as conn:
                            with conn.cursor() as cur:
                                rel_path = f"uploads/invoices/{clean_fname}"
                                cur.execute("""
                                    UPDATE facture_inbox_documents 
                                    SET pdfDownloaded = 1, pdfPath = %s, updatedAt = NOW()
                                    WHERE documentNumber = %s OR id = %s
                                """, (rel_path, clean_doc, f"facture-{clean_doc}"))
                                cur.execute("""
                                    UPDATE invoices
                                    SET pdfPath = %s
                                    WHERE invoiceNumber = %s AND (pdfPath IS NULL OR pdfPath = '')
                                """, (rel_path, clean_doc))

                await browser.close()
        except Exception as e:
            print(f"[download_single_pdf_live] Error para {clean_doc}: {e}")

        if os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100:
            return dest_pdf_path
        return None

    async def batch_download_inbox_pdfs(
        self, max_docs: int = 50, folder: str = "Recibidos", only_docs: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Descarga masiva de PDFs de Facture.co con Playwright:
        Ingresa a cada factura pendiente en la bandeja de Facture, pulsa el botón de descarga y almacena el PDF en local.
        Con only_docs solo abre esas facturas y deja de pasar páginas en cuanto las ha visto todas;
        las que no aparezcan se devuelven en "notFound".
        """
        targets = {str(d).strip() for d in (only_docs or []) if str(d).strip()} or None
        seen_targets = set()
        creds = self.get_credentials()
        username = creds.get("username") or FACTURE_USERNAME
        password = creds.get("password") or FACTURE_PASSWORD
        nit = creds.get("nit") or FACTURE_NIT

        downloaded_count = 0
        skipped_count = 0
        errors = []

        self.add_audit_log(
            action_type="BATCH_PDF_DOWNLOAD_START",
            status="INFO",
            message=f"Iniciando descarga masiva de PDFs para hasta {max_docs} facturas en {folder}."
        )

        if has_active_user_playwright_op() or not PLAYWRIGHT_SESSION_LOCK.acquire(blocking=False):
            return {"success": True, "downloaded": 0, "skipped": 0, "errors": [], "deferred": True}

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=PLAYWRIGHT_CHROMIUM_ARGS)
                context = await browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
                page = await context.new_page()

                # Login & NIT
                await self._ensure_logged_in(page, username, password, nit)

                await self._navigate_to_inbox_recibidos(page)

                # Si es contado o procesados, cambiar a la pestaña correspondiente
                folder_lower = folder.lower().strip()
                if "contado" in folder_lower:
                    contado_btn = page.locator('text="Contado"').first
                    if await contado_btn.count() > 0:
                        await contado_btn.click()
                        await page.wait_for_timeout(3000)
                    if "procesados" in folder_lower:
                        proc_t = page.locator("div[role='tab']:has-text('PROCESADOS'), .mat-mdc-tab:has-text('PROCESADOS'), button:has-text('PROCESADOS')").first
                        if await proc_t.count() > 0:
                            await proc_t.click()
                            await page.wait_for_timeout(3000)
                    else:
                        rec_t = page.locator("div[role='tab']:has-text('RECIBIDOS'), .mat-mdc-tab:has-text('RECIBIDOS')").first
                        if await rec_t.count() > 0 and await rec_t.is_enabled():
                            await rec_t.click()
                            await page.wait_for_timeout(2500)
                elif "procesados" in folder_lower:
                    proc_t = page.locator("div[role='tab']:has-text('PROCESADOS'), .mat-mdc-tab:has-text('PROCESADOS')").first
                    if await proc_t.count() > 0 and await proc_t.is_enabled():
                        await proc_t.click()
                        await page.wait_for_timeout(3000)
                else:
                    rec_t = page.locator("div[role='tab']:has-text('RECIBIDOS'), .mat-mdc-tab:has-text('RECIBIDOS')").first
                    if await rec_t.count() > 0 and await rec_t.is_enabled():
                        await rec_t.click()
                        await page.wait_for_timeout(2500)

                current_page = 1
                while downloaded_count < max_docs and not has_active_user_playwright_op():
                    await page.wait_for_timeout(2500)
                    rows = page.locator("tr")
                    row_count = await rows.count()
                    if row_count <= 1:
                        break

                    for i in range(row_count):
                        if downloaded_count >= max_docs or has_active_user_playwright_op():
                            break

                        row = page.locator("tr").nth(i)
                        cells = await row.locator("td").all()
                        if len(cells) < 4:
                            continue

                        doc_num = (await cells[3].inner_text()).strip()
                        if not doc_num or doc_num.lower() == 'flag' or doc_num.startswith('mat-'):
                            continue
                        if targets is not None:
                            if doc_num not in targets:
                                continue
                            seen_targets.add(doc_num)

                        clean_fname = f"Factura_{doc_num.replace(' ', '_').replace('/', '_')}.pdf"
                        dest_pdf_path = os.path.join(UPLOADS_DIR, clean_fname)

                        # Si ya existe con tamaño válido, saltar (y dejarlo marcado como descargado en BD)
                        if os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100:
                            skipped_count += 1
                            self._mark_pdf_downloaded(doc_num, clean_fname)
                            continue

                        # En Facture.co la celda de la columna Documento (índice 3) abre el visor
                        doc_cell = row.locator("td").nth(3)
                        if await doc_cell.count() == 0:
                            doc_cell = row.locator("mat-cell").nth(3)
                        if await doc_cell.count() == 0:
                            doc_cell = row.locator(f"td:has-text('{doc_num}'), mat-cell:has-text('{doc_num}')").first

                        if await doc_cell.count() > 0 and await doc_cell.is_visible():
                            try:
                                cell_doc_text = (await doc_cell.inner_text()).strip()
                                if cell_doc_text:
                                    doc_num = cell_doc_text
                                clean_fname = f"Factura_{doc_num.replace(' ', '_').replace('/', '_')}.pdf"
                                dest_pdf_path = os.path.join(UPLOADS_DIR, clean_fname)

                                # Si ya existe localmente antes de hacer click
                                if os.path.exists(dest_pdf_path) and os.path.getsize(dest_pdf_path) > 100:
                                    skipped_count += 1
                                    self._mark_pdf_downloaded(doc_num, clean_fname)
                                    continue

                                await doc_cell.click()
                                await page.wait_for_timeout(2500)

                                dl_btn = page.locator('button:has(mat-icon:has-text("get_app")), button[mattooltip="Descargar PDF"], button:has-text("Descargar PDF"), mat-icon:has-text("get_app")').first
                                if await dl_btn.count() > 0:
                                    await dl_btn.wait_for(state="visible", timeout=8000)
                                    async with page.expect_download(timeout=25000) as dl_info:
                                        await dl_btn.click()
                                    dl = await dl_info.value
                                    await dl.save_as(dest_pdf_path)
                                    ensure_extracted_pdf(dest_pdf_path)

                                    alt_clean = self._normalize_doc_id(doc_num)
                                    alt_pdf_path = os.path.join(UPLOADS_DIR, f"Factura_{alt_clean}.pdf")
                                    if alt_pdf_path != dest_pdf_path and os.path.exists(dest_pdf_path):
                                        try:
                                            import shutil
                                            shutil.copyfile(dest_pdf_path, alt_pdf_path)
                                        except Exception:
                                            pass

                                    with self.repo.get_connection() as conn:
                                        with conn.cursor() as cur:
                                            rel_path = f"uploads/invoices/{clean_fname}"
                                            cur.execute("""
                                                UPDATE facture_inbox_documents 
                                                SET pdfDownloaded = 1, pdfPath = %s, updatedAt = NOW()
                                                WHERE documentNumber = %s OR id = %s
                                            """, (rel_path, doc_num, f"facture-{doc_num}"))
                                            cur.execute("""
                                                UPDATE invoices
                                                SET pdfPath = %s
                                                WHERE invoiceNumber = %s AND (pdfPath IS NULL OR pdfPath = '')
                                            """, (rel_path, doc_num))
                                            try:
                                                conn.commit()
                                            except Exception:
                                                pass

                                    downloaded_count += 1
                                    print(f"[Batch] Factura {doc_num} descargada exitosamente ({os.path.getsize(dest_pdf_path)} bytes)")

                            except Exception as dl_err:
                                errors.append(f"{doc_num}: {str(dl_err)}")
                            finally:
                                back_btn = page.locator('button:has-text("arrow_back"), button mat-icon:has-text("arrow_back"), button[aria-label="Volver"], button[aria-label="Atrás"], button:has-text("Volver")').first
                                if await back_btn.count() > 0 and await back_btn.is_visible():
                                    await back_btn.click()
                                    await page.wait_for_timeout(2000)
                                else:
                                    await page.go_back()
                                    await page.wait_for_timeout(2500)

                    # Ya se vieron todas las facturas buscadas: no recorrer el resto de páginas.
                    if targets is not None and targets <= seen_targets:
                        break

                    # Intentar avanzar a la siguiente página si aún faltan
                    if downloaded_count < max_docs:
                        next_page_btn = page.locator('button.mat-mdc-paginator-navigation-next, button[aria-label="Next page"], button[aria-label="Página siguiente"], button.mat-paginator-navigation-next').first
                        if await next_page_btn.count() > 0 and not await next_page_btn.is_disabled():
                            await next_page_btn.click()
                            current_page += 1
                            await page.wait_for_timeout(2500)
                        else:
                            break

                await browser.close()

        except Exception as e:
            self.add_audit_log(
                action_type="BATCH_PDF_DOWNLOAD_ERROR",
                status="ERROR",
                message=f"Error en descarga masiva: {str(e)}"
            )
            return {
                "success": False,
                "error": str(e),
                "downloaded": downloaded_count,
                "skipped": skipped_count
            }
        finally:
            try:
                PLAYWRIGHT_SESSION_LOCK.release()
            except RuntimeError:
                pass

        self.add_audit_log(
            action_type="BATCH_PDF_DOWNLOAD_SUCCESS",
            status="SUCCESS",
            message=f"Descarga masiva completada: {downloaded_count} PDFs descargados, {skipped_count} ya existían."
        )

        return {
            "success": True,
            "downloaded": downloaded_count,
            "skipped": skipped_count,
            "errors": errors[:5],
            # Solo se informa "no encontrada" si se recorrió la bandeja entera (sin cortar por el
            # límite del lote ni por ceder el turno al usuario).
            "notFound": sorted(targets - seen_targets)
            if targets is not None and downloaded_count < max_docs and not has_active_user_playwright_op()
            else [],
        }
