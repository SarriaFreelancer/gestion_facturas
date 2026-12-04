"""Navegación en Facture.co con Playwright: login, bandeja, búsqueda con paginación y sincronización."""
from backend.services.facture_common import *  # noqa: F401,F403
from backend.services.facture_common import _build_chromium_args  # noqa: F401


class FactureBrowserMixin:
    async def live_sync_inbox(self, max_pages_per_folder: Optional[int] = None) -> Dict[str, Any]:
        """
        Trae la bandeja de Facture.co a la BD.
        max_pages_per_folder=None recorre todas las páginas (sincronización completa).
        Con un número (p. ej. 3) solo lee las primeras páginas de cada carpeta, donde Facture
        muestra lo más reciente: es la sincronización rápida que corre cada pocos minutos.
        """
        quick = bool(max_pages_per_folder)

        def _pages(full_limit: int) -> int:
            return min(full_limit, max_pages_per_folder) if quick else full_limit

        creds = self.get_credentials()
        if creds.get("isSyncing") == 1:
            return {
                "success": False,
                "message": "Una sincronización con Facture.co ya se encuentra en ejecución. Por favor espera a que termine.",
                "alreadyRunning": True
            }

        # Marcar inicio de sincronización en BD
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE facture_credentials SET isSyncing = 1 WHERE id = 'default'")

        username = creds.get("username") or FACTURE_USERNAME
        password = creds.get("password") or FACTURE_PASSWORD
        nit = creds.get("nit") or FACTURE_NIT

        recibidos_credito_count = 0
        procesados_credito_count = 0
        recibidos_contado_count = 0
        procesados_contado_count = 0
        synced_docs = []

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=PLAYWRIGHT_CHROMIUM_ARGS)
                context = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1440, "height": 900}
                )
                page = await context.new_page()

                # 1. Login & NIT
                await self._ensure_logged_in(page, username, password, nit)

                # 3. Documentos -> Inbox
                await page.wait_for_timeout(4000)
                docs_menu = page.locator('text="Documentos"')
                await docs_menu.wait_for(state="visible", timeout=10000)
                await docs_menu.click()
                await page.wait_for_timeout(1000)

                inbox_btn = page.locator('a[href*="inbox"]')
                await inbox_btn.wait_for(state="visible", timeout=10000)
                await inbox_btn.click()

                # 4. Esperar carga inicial
                await page.wait_for_timeout(5000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass

                # Helper para extraer todas las páginas de una tabla
                async def scrape_all_table_pages(folder_label: str, max_pages: int = 50) -> List[Dict[str, Any]]:
                    extracted = []
                    curr_page = 1
                    while curr_page <= max_pages:
                        await page.wait_for_timeout(1500)
                        rows = await page.locator("tr").all()
                        for r in rows:
                            try:
                                cells = await r.locator("td").all()
                                if len(cells) >= 9:
                                    doc_num = (await cells[3].inner_text()).strip() if len(cells) > 3 else ""
                                    doc_type = (await cells[4].inner_text()).strip() if len(cells) > 4 else "FACTURA DE VENTA"
                                    issuer = (await cells[5].inner_text()).strip() if len(cells) > 5 else ""
                                    issuer_nit = (await cells[6].inner_text()).strip() if len(cells) > 6 else ""
                                    emission_date = (await cells[7].inner_text()).strip() if len(cells) > 7 else ""
                                    detail = (await cells[8].inner_text()).strip() if len(cells) > 8 else ""
                                    reception_date = (await cells[9].inner_text()).strip() if len(cells) > 9 else emission_date

                                    # Parsear monto de forma robusta
                                    amount = 0.0
                                    amt_match = re.search(r"\$\s*([0-9.,]+)", detail)
                                    if amt_match:
                                        raw_amt = amt_match.group(1).strip()
                                        if "," in raw_amt and "." in raw_amt:
                                            if raw_amt.rfind(",") > raw_amt.rfind("."):
                                                raw_amt = raw_amt.replace(".", "").replace(",", ".")
                                            else:
                                                raw_amt = raw_amt.replace(",", "")
                                        elif "," in raw_amt:
                                            parts = raw_amt.split(",")
                                            if len(parts[-1]) == 2:
                                                raw_amt = raw_amt.replace(",", ".")
                                            else:
                                                raw_amt = raw_amt.replace(",", "")
                                        elif "." in raw_amt:
                                            parts = raw_amt.split(".")
                                            if len(parts[-1]) == 3 and len(parts) > 1:
                                                raw_amt = raw_amt.replace(".", "")
                                        try:
                                            amount = float(raw_amt)
                                        except Exception:
                                            pass

                                    if doc_num and doc_num.lower() != 'flag' and not doc_num.startswith('mat-'):
                                        extracted.append({
                                            "id": f"facture-{doc_num.replace(' ', '-').replace('/', '-')}",
                                            "documentNumber": doc_num,
                                            "docType": doc_type,
                                            "issuerName": issuer,
                                            "issuerNit": issuer_nit,
                                            "emissionDate": emission_date,
                                            "receptionDate": reception_date,
                                            "detailAmount": amount,
                                            "rawDetail": detail,
                                            "folderType": folder_label,
                                            "stage": "Recepción",
                                            "status": "Pendiente"
                                        })
                            except Exception:
                                pass

                        # Verificar siguiente página
                        next_btn = page.locator('button.mat-mdc-paginator-navigation-next, button[aria-label="Next page"], button[aria-label="Página siguiente"], button.mat-paginator-navigation-next').first
                        if await next_btn.count() > 0:
                            is_disabled = await next_btn.is_disabled()
                            if is_disabled:
                                break
                            await next_btn.click()
                            curr_page += 1
                            await page.wait_for_timeout(2000)
                        else:
                            break
                    return extracted

                # Extraer conteos globales si se encuentran en el texto
                body_text = await page.inner_text("body")
                rec_match = re.search(r"Recibidos\s*\(\s*(\d+)\s*\)", body_text)
                if rec_match:
                    recibidos_credito_count = int(rec_match.group(1))

                cont_match = re.search(r"Contado\s*\(?\s*(\d+)\s*\)?", body_text)
                if cont_match:
                    recibidos_contado_count = int(cont_match.group(1))

                # --- 1. RECIBIDOS (CRÉDITO) - Pestaña RECIBIDOS ---
                docs_recibidos_cred = await scrape_all_table_pages("Recibidos", max_pages=_pages(50))
                synced_docs.extend(docs_recibidos_cred)

                # --- 2. RECIBIDOS (CRÉDITO) - Pestaña PROCESADOS ---
                proc_tab = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                if await proc_tab.count() > 0:
                    try:
                        await proc_tab.click()
                        await page.wait_for_timeout(2500)
                        docs_proc_cred = await scrape_all_table_pages("Procesados", max_pages=_pages(20))
                        synced_docs.extend(docs_proc_cred)
                        procesados_credito_count = len(docs_proc_cred)
                    except Exception:
                        pass

                # --- 3. CONTADO (En sidebar) ---
                contado_node = page.locator('text="Contado"').first
                if await contado_node.count() > 0:
                    try:
                        await contado_node.click()
                        await page.wait_for_timeout(3500)

                        # Pestaña RECIBIDOS en Contado -> Recibidos (contado)
                        rec_tab_cont = page.locator('button:has-text("RECIBIDOS"), div:has-text("RECIBIDOS")').last
                        if await rec_tab_cont.count() > 0:
                            await rec_tab_cont.click()
                            await page.wait_for_timeout(2000)
                        docs_contado_rec = await scrape_all_table_pages("Recibidos (contado)", max_pages=_pages(30))
                        synced_docs.extend(docs_contado_rec)
                        if len(docs_contado_rec) > 0 and recibidos_contado_count == 0:
                            recibidos_contado_count = len(docs_contado_rec)

                        # Pestaña PROCESADOS en Contado -> Procesados (contado)
                        proc_tab_cont = page.locator('button:has-text("PROCESADOS"), div:has-text("PROCESADOS")').last
                        if await proc_tab_cont.count() > 0:
                            await proc_tab_cont.click()
                            await page.wait_for_timeout(2500)
                            docs_contado_proc = await scrape_all_table_pages("Procesados (contado)", max_pages=_pages(20))
                            synced_docs.extend(docs_contado_proc)
                            procesados_contado_count = len(docs_contado_proc)
                    except Exception:
                        pass

                await browser.close()

            # Guardar en base de datos
            with self.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    if quick:
                        # La rápida no recorre todas las páginas: no tocar los conteos totales.
                        cur.execute("UPDATE facture_credentials SET lastSyncAt = NOW() WHERE id = 'default'")
                    else:
                        cur.execute("""
                            UPDATE facture_credentials
                            SET recibidosCount = %s, 
                                contadoCount = %s, 
                                recibidosCreditoCount = %s,
                                procesadosCreditoCount = %s,
                                recibidosContadoCount = %s,
                                procesadosContadoCount = %s,
                                lastSyncAt = NOW()
                            WHERE id = 'default'
                        """, (
                            recibidos_credito_count or len(docs_recibidos_cred),
                            recibidos_contado_count,
                            recibidos_credito_count or len(docs_recibidos_cred),
                            procesados_credito_count,
                            recibidos_contado_count,
                            procesados_contado_count
                        ))

                    for doc in synced_docs:
                        cur.execute("""
                            INSERT INTO facture_inbox_documents (
                                id, documentNumber, docType, issuerName, issuerNit,
                                emissionDate, receptionDate, detailAmount, rawDetail, folderType, stage, status
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON DUPLICATE KEY UPDATE
                                docType = VALUES(docType),
                                issuerName = VALUES(issuerName),
                                issuerNit = VALUES(issuerNit),
                                emissionDate = VALUES(emissionDate),
                                receptionDate = VALUES(receptionDate),
                                detailAmount = VALUES(detailAmount),
                                rawDetail = VALUES(rawDetail),
                                folderType = VALUES(folderType);
                        """, (
                            doc["id"], doc["documentNumber"], doc["docType"], doc["issuerName"],
                            doc["issuerNit"], doc["emissionDate"], doc["receptionDate"],
                            doc["detailAmount"], doc["rawDetail"], doc["folderType"], doc["stage"], doc["status"]
                        ))

            self.add_audit_log(
                action_type="INBOX_SYNC",
                status="SUCCESS",
                message=f"Sincronización {'rápida (primeras páginas)' if quick else 'completa'} completada: {len(synced_docs)} documentos obtenidos en Recibidos (Crédito), Recibidos (contado) y Procesados (contado)."
            )

            return {
                "success": True,
                "recibidosCount": recibidos_credito_count or len(docs_recibidos_cred),
                "contadoCount": recibidos_contado_count,
                "recibidosCreditoCount": recibidos_credito_count or len(docs_recibidos_cred),
                "procesadosCreditoCount": procesados_credito_count,
                "recibidosContadoCount": recibidos_contado_count,
                "procesadosContadoCount": procesados_contado_count,
                "syncedDocsCount": len(synced_docs),
                "lastSyncAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
        except Exception as e:
            err_msg = str(e) or repr(e)
            self.add_audit_log(
                action_type="INBOX_SYNC_ERROR",
                status="ERROR",
                message=f"Error en sincronización con Facture: {err_msg}"
            )
            raise e
        finally:
            try:
                with self.repo.get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE facture_credentials SET isSyncing = 0 WHERE id = 'default'")
            except Exception:
                pass

    async def _ensure_logged_in(self, page, username: str, password: str, nit: str) -> None:
        """
        Garantiza autenticación confiable y rápida en Facture.co:
        - Si la página ya tiene sesión activa o redirigió a /home, /documentos, /inbox, no re-autentica.
        - Usa 'domcontentloaded' para evitar cuelgues causados por 'networkidle' en Angular.
        - Selectores múltiples y tolerantes para el campo de usuario (#mat-input-0, formcontrolname, placeholder).
        - Manejo seguro de formulario de selección de NIT.
        """
        current_url = page.url or ""
        if any(p in current_url for p in ["/home", "/documentos", "/inbox", "/welcome"]):
            try:
                if await page.locator('text="Documentos"').count() > 0:
                    return
            except Exception:
                pass

        try:
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=40000)
        except Exception:
            await page.goto(LOGIN_URL, wait_until="load", timeout=40000)

        await page.wait_for_timeout(1500)

        # Si ya se redirigió directamente a la pantalla principal
        if any(p in (page.url or "") for p in ["/home", "/documentos", "/inbox"]):
            return

        # Selector tolerante para el campo usuario
        user_input = page.locator('input[formcontrolname="usernameField"], input[placeholder*="Usuario"], #mat-input-0, input[type="text"]').first
        try:
            await user_input.wait_for(state="visible", timeout=20000)
        except Exception:
            # Si ya se encuentra en pantalla de NIT o menú principal
            nit_check = page.locator('.cdk-overlay-pane input[formcontrolname="nit"], input[formcontrolname="nit"], #mat-input-2, input[placeholder*="NIT"]').first
            if await nit_check.count() > 0 and await nit_check.is_visible():
                await nit_check.fill(nit)
                send_btn = page.locator('.cdk-overlay-pane button:has-text("Enviar"), mat-dialog-container button:has-text("Enviar"), button:has-text("Enviar")').first
                if await send_btn.count() > 0:
                    await send_btn.click(force=True)
                else:
                    await nit_check.press("Enter")
                await page.wait_for_timeout(3500)
                return
            if await page.locator('text="Documentos"').count() > 0:
                return
            # Reintento con reload
            await page.reload(wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(2000)
            user_input = page.locator('input[formcontrolname="usernameField"], input[placeholder*="Usuario"], #mat-input-0').first
            await user_input.wait_for(state="visible", timeout=15000)

        await user_input.fill(username)

        pass_input = page.locator('input[formcontrolname="passwordField"], input[placeholder*="Contraseña"], #mat-input-1, input[type="password"]').first
        await pass_input.fill(password)

        submit_btn = page.locator('button[type="submit"], button:has-text("Iniciar sesión"), button:has-text("Ingresar")').first
        await submit_btn.click()

        # Esperar hasta que aparezca el menú principal o el modal de selección de NIT
        nit_input = page.locator('.cdk-overlay-pane input[formcontrolname="nit"], input[formcontrolname="nit"], input[placeholder*="NIT"]').first
        docs_loc = page.locator('text="Documentos"').first
        for _ in range(12):
            await page.wait_for_timeout(1000)
            try:
                if await nit_input.count() > 0 and await nit_input.is_visible():
                    break
                if await docs_loc.count() > 0 and await docs_loc.is_visible():
                    return
            except Exception:
                pass

        # Modal de selección de NIT de la empresa
        if await nit_input.count() > 0 and await nit_input.is_visible():
            await nit_input.fill(nit)
            send_btn = page.locator('.cdk-overlay-pane button:has-text("Enviar"), mat-dialog-container button:has-text("Enviar"), button:has-text("Enviar")').first
            if await send_btn.count() > 0:
                await send_btn.click(force=True)
            else:
                await nit_input.press("Enter")
            await page.wait_for_timeout(4000)

    async def _navigate_to_inbox_recibidos(self, page) -> None:
        """Navega de forma segura a Documentos -> Inbox -> Recibidos."""
        # Click en menú Documentos (con reintento único si la sesión se refrescó)
        docs_menu = page.locator('text="Documentos"').first
        try:
            await docs_menu.wait_for(state="visible", timeout=15000)
        except Exception:
            creds = self.get_credentials()
            await page.reload(wait_until="domcontentloaded", timeout=25000)
            await self._ensure_logged_in(
                page,
                creds.get("username") or FACTURE_USERNAME,
                creds.get("password") or FACTURE_PASSWORD,
                creds.get("nit") or FACTURE_NIT
            )
            docs_menu = page.locator('text="Documentos"').first
            await docs_menu.wait_for(state="visible", timeout=15000)
        await docs_menu.click()
        await page.wait_for_timeout(1000)

        # Click en Inbox
        inbox_btn = page.locator('a[href*="inbox"]')
        await inbox_btn.wait_for(state="visible", timeout=15000)
        await inbox_btn.click()
        await page.wait_for_timeout(3000)

        # Seleccionar pestaña Recibidos si existe
        recibidos_tab = page.locator('button:has-text("Recibidos"), div.mat-mdc-tab:has-text("Recibidos"), a:has-text("Recibidos")').first
        if await recibidos_tab.count() > 0:
            try:
                await recibidos_tab.click()
                await page.wait_for_timeout(2000)
            except Exception:
                pass

    @staticmethod
    def _normalize_doc_id(val: str) -> str:
        """Normaliza un identificador de documento para comparación exacta (ej: 'FAC-FS284740' -> 'FS284740', 'FS 284740' -> 'FS284740')."""
        if not val:
            return ""
        clean = re.sub(r"[^A-Za-z0-9]", "", val).upper()
        for prefix in ["FACTURADEVENTA", "FACTURA", "FAC", "NOTACREDITO", "NOTA", "NC"]:
            if clean.startswith(prefix) and len(clean) > len(prefix):
                clean = clean[len(prefix):]
        return clean

    async def _find_and_open_invoice_with_pagination(self, page, target_doc_number: str, max_pages: int = 15) -> bool:
        """
        Busca un documento específico en la tabla de Recibidos con COINCIDENCIA EXACTA NORMALIZADA.
        Si no se encuentra en la página actual, navega por el paginador hasta encontrarlo.
        """
        clean_target = target_doc_number.strip().upper()
        target_norm = self._normalize_doc_id(clean_target)
        current_page_num = 1

        while current_page_num <= max_pages:
            await page.wait_for_timeout(1500)

            # 1. Buscar filas de la tabla y comprobar coincidencia EXACTA del número de documento
            rows = page.locator("mat-table mat-row, table tbody tr, tr")
            row_count = await rows.count()
            
            for i in range(row_count):
                row = rows.nth(i)
                cells = row.locator("mat-cell, td")
                cell_count = await cells.count()
                matched = False
                
                for c in range(cell_count):
                    try:
                        cell_raw = (await cells.nth(c).inner_text()).strip()
                        cell_norm = self._normalize_doc_id(cell_raw)
                        if (cell_norm and cell_norm == target_norm) or (cell_raw.upper() == clean_target):
                            matched = True
                            break
                    except Exception:
                        pass
                
                if matched:
                    self.add_audit_log(
                        action_type="INVOICE_LOCATED",
                        status="INFO",
                        message=f"Documento {clean_target} (norm: {target_norm}) localizado de forma exacta en la página {current_page_num} de Facture.",
                        doc_number=clean_target
                    )
                    # Click prioritario en celda de documento o celda de detalle
                    doc_cell = row.locator(f"td:has-text('{clean_target}'), mat-cell:has-text('{clean_target}')").first
                    detail_cell = row.locator("td:has-text('Se recibe'), mat-cell:has-text('Se recibe')").first
                    
                    clicked = False
                    if await doc_cell.count() > 0 and await doc_cell.is_visible():
                        await doc_cell.click()
                        clicked = True
                    elif await detail_cell.count() > 0 and await detail_cell.is_visible():
                        await detail_cell.click()
                        clicked = True
                    else:
                        cells_all = await row.locator("td").all()
                        if len(cells_all) > 3 and await cells_all[3].is_visible():
                            await cells_all[3].click()
                            clicked = True
                        else:
                            clickable = row.locator("a, button, [role='button'], mat-cell").first
                            if await clickable.count() > 0 and await clickable.is_visible():
                                await clickable.click()
                                clicked = True
                            else:
                                await row.click()
                                clicked = True

                    await page.wait_for_timeout(2500)
                    # Si aún no aparece el visor o no cambió la URL a /viewer/
                    if "/viewer/" not in (page.url or "") and await page.locator('.nbx-viewer, mat-card-title:has-text("Visor de documentos")').count() == 0:
                        if await doc_cell.count() > 0:
                            await doc_cell.dblclick()
                        elif await detail_cell.count() > 0:
                            await detail_cell.dblclick()
                        else:
                            await row.dblclick()
                        await page.wait_for_timeout(3000)

                    return True

            # 2. Si no se encuentra en la página actual, verificar botón de página siguiente
            next_page_btn = page.locator('button.mat-mdc-paginator-navigation-next, button[aria-label="Next page"], button[aria-label="Página siguiente"], button.mat-paginator-navigation-next').first
            
            if await next_page_btn.count() > 0:
                is_disabled = await next_page_btn.is_disabled()
                if is_disabled:
                    break
                
                # Avanzar a la siguiente página
                await next_page_btn.click()
                current_page_num += 1
                await page.wait_for_timeout(2500)
            else:
                break

        return False
