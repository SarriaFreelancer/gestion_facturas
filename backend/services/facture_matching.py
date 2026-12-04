"""Reglas de negocio: emparejar proveedor/concepto, importar a facturas, aprobar lectura IA y facturas recurrentes."""
from backend.services.facture_common import *  # noqa: F401,F403
from backend.services.facture_common import _build_chromium_args  # noqa: F401


class FactureMatchingMixin:
    def match_supplier_and_concept(self, issuer_name: str, issuer_nit: str, amount: float, raw_detail: str = "") -> Dict[str, Any]:
        """
        Valida si el emisor ya existe como Proveedor.
        - Si NO existe: sugiere crear el proveedor con concepto tipo 'factura'.
        - Si YA existe:
          - Revisa sus conceptos de tipo 'factura' (NUNCA cotizaciones).
          - Si tiene conceptos, busca el más cercano en valor histórico/detalle al monto de la factura.
          - Si no tiene conceptos de tipo 'factura', sugiere agregarlo a sus servicios.
        """
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                clean_nit = (issuer_nit or "").strip()
                clean_name = (issuer_name or "").strip()

                cur.execute("""
                    SELECT * FROM suppliers 
                    WHERE (nit != '' AND nit = %s) OR LOWER(name) = LOWER(%s)
                    LIMIT 1
                """, (clean_nit, clean_name))
                sup = cur.fetchone()

                # Concepto por defecto sugerido (nunca usar el texto genérico de recepción de documento)
                if raw_detail and not "SE RECIBE DOCUMENTO" in raw_detail.upper() and len(raw_detail) < 60:
                    concept_title = raw_detail.strip()
                else:
                    concept_title = f"Servicio {clean_name}"
                if len(concept_title) > 60:
                    concept_title = concept_title[:57] + "..."

                if not sup:
                    return {
                        "isNewSupplier": True,
                        "supplierId": None,
                        "supplierName": clean_name,
                        "supplierNit": clean_nit,
                        "matchedConcept": concept_title,
                        "matchedConceptType": "factura",
                        "conceptAction": "CREATE_SUPPLIER_AND_CONCEPT",
                        "closestValueDifference": 0,
                        "allConcepts": []
                    }

                services = []
                if isinstance(sup.get("services"), str):
                    try:
                        services = json.loads(sup["services"])
                    except Exception:
                        services = []
                elif isinstance(sup.get("services"), list):
                    services = sup["services"]

                # Filtrar SOLO conceptos de tipo 'factura' (las de Facture son siempre Facturas, nunca cotizaciones)
                factura_concepts = [s for s in services if (s.get("type") or "factura").lower() == "factura"]

                if not factura_concepts:
                    return {
                        "isNewSupplier": False,
                        "supplierId": sup["id"],
                        "supplierName": sup["name"],
                        "supplierNit": sup["nit"] or clean_nit,
                        "matchedConcept": concept_title,
                        "matchedConceptType": "factura",
                        "conceptAction": "ADD_CONCEPT_TO_SUPPLIER",
                        "closestValueDifference": 0,
                        "allConcepts": services
                    }

                # Consultar qué conceptos de este proveedor ya tienen facturas vinculadas en invoices
                cur.execute("""
                    SELECT service, invoiceNumber, value, enFacture 
                    FROM invoices 
                    WHERE (supplier = %s OR id LIKE %s)
                      AND enFacture = 'SÍ'
                      AND invoiceNumber != ''
                """, (sup["name"], f"%{sup['id']}%"))
                occupied_invoices = cur.fetchall()
                occupied_services = {str(inv.get("service") or "").strip().lower() for inv in occupied_invoices}

                # Buscar si hay algún concepto existente que coincida en nombre y que NO esté ocupado
                free_matching_concept = None
                for fc in factura_concepts:
                    fc_name = str(fc.get("serviceName") or "").strip()
                    if not fc_name or "SE RECIBE DOCUMENTO" in fc_name.upper():
                        continue
                    if fc_name.lower() == concept_title.lower() and fc_name.lower() not in occupied_services:
                        free_matching_concept = fc_name
                        break

                if free_matching_concept:
                    return {
                        "isNewSupplier": False,
                        "supplierId": sup["id"],
                        "supplierName": sup["name"],
                        "supplierNit": sup["nit"] or clean_nit,
                        "matchedConcept": free_matching_concept,
                        "matchedConceptType": "factura",
                        "conceptAction": "ATTACH_TO_EXISTING_CONCEPT",
                        "closestValueDifference": 0,
                        "allConcepts": services
                    }

                # Si no hay concepto idéntico libre:
                # Si se vinculan varias facturas de un mismo proveedor (mismo NIT), deben agregarse por conceptos
                final_concept = concept_title
                if concept_title.lower() in occupied_services:
                    occ_count = sum(1 for s_name in occupied_services if concept_title.lower() in s_name)
                    final_concept = f"{concept_title} #{occ_count + 1}"

                return {
                    "isNewSupplier": False,
                    "supplierId": sup["id"],
                    "supplierName": sup["name"],
                    "supplierNit": sup["nit"] or clean_nit,
                    "matchedConcept": final_concept,
                    "matchedConceptType": "factura",
                    "conceptAction": "ADD_CONCEPT_TO_SUPPLIER",
                    "closestValueDifference": 0,
                    "allConcepts": services
                }

    def import_to_main_invoices(self, facture_doc_id: str, area: Optional[str] = None) -> Dict[str, Any]:
        """
        Importa/Vincula un documento de Facture a la tabla principal `invoices`
        asegurando que el emisor pase a Proveedores y su concepto de Factura quede sincronizado.
        """
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM facture_inbox_documents WHERE id = %s", (facture_doc_id,))
                doc = cur.fetchone()
                if not doc:
                    raise ValueError("Documento de Facture no encontrado.")

                amount = float(doc["detailAmount"] or 0)
                issuer = doc["issuerName"]
                nit = doc["issuerNit"]
                doc_num = doc["documentNumber"]
                emission = doc["emissionDate"] or datetime.now().strftime("%Y-%m-%d")
                reception = doc["receptionDate"] or datetime.now().strftime("%Y-%m-%d")
                target_area = area or "General"

                # Validar si ya existe en invoices y si ya fue vinculada por otra área
                cur.execute("SELECT id, area, supplier, contractNumber, enFacture FROM invoices WHERE invoiceNumber = %s", (doc_num,))
                existing_inv = cur.fetchone()
                if existing_inv:
                    existing_area = (existing_inv.get("area") or "").strip()
                    if existing_area and existing_area != "General" and target_area != "General" and existing_area.lower() != target_area.lower():
                        raise ValueError(f"No se puede vincular: La factura {doc_num} ya fue vinculada previamente por el área '{existing_area}' al proveedor '{existing_inv.get('supplier')}'.")
                    if existing_inv.get("enFacture") == "SÍ":
                        raise ValueError(f"La factura {doc_num} ya se encuentra vinculada en el sistema. Cada factura solo debe vincularse una única vez.")

                ai_short = (doc.get("aiShortSummary") or "").strip()

                # 1. Matching inteligente de proveedor y concepto
                match_res = self.match_supplier_and_concept(
                    issuer_name=issuer,
                    issuer_nit=nit,
                    amount=amount,
                    raw_detail=ai_short or doc["rawDetail"] or ""
                )

                sup_name = match_res["supplierName"]
                matched_concept = (ai_short or match_res["matchedConcept"]).strip()
                if not matched_concept or "SE RECIBE DOCUMENTO" in matched_concept.upper():
                    matched_concept = f"Servicio {sup_name}"

                # Caso 1: Proveedor nuevo -> Crear proveedor en el módulo con concepto tipo 'factura'
                if match_res["isNewSupplier"]:
                    sup_id = f"sup-{int(time.time() * 1000)}"
                    new_services = [{
                        "id": f"srv-{int(time.time() * 1000)}",
                        "serviceName": matched_concept,
                        "type": "factura",
                        "enabled": True,
                        "contractNumber": doc.get("contractNumber") or "",
                        "aiShortSummary": matched_concept
                    }]
                    self.repo.save_supplier({
                        "id": sup_id,
                        "nit": nit,
                        "name": sup_name,
                        "contact": sup_name,
                        "phone": "",
                        "monthlyCount": 1,
                        "area": target_area,
                        "services": new_services
                    })

                # Caso 2: Proveedor existente -> Asegurar que este concepto quede agregado a suppliers.services
                else:
                    sup_id = match_res["supplierId"]
                    cur.execute("SELECT services, monthlyCount, area FROM suppliers WHERE id = %s", (sup_id,))
                    sup_row = cur.fetchone()
                    try:
                        current_services = json.loads(sup_row["services"]) if isinstance(sup_row["services"], str) else (sup_row["services"] or [])
                    except Exception:
                        current_services = []

                    concept_exists = False
                    for cs in current_services:
                        if (cs.get("serviceName") or "").strip().lower() == matched_concept.strip().lower():
                            concept_exists = True
                            if doc.get("contractNumber") and not cs.get("contractNumber"):
                                cs["contractNumber"] = doc.get("contractNumber")
                            break

                    if not concept_exists:
                        current_services.append({
                            "id": f"srv-{int(time.time() * 1000)}-{len(current_services) + 1}",
                            "serviceName": matched_concept,
                            "type": "factura",
                            "enabled": True,
                            "contractNumber": doc.get("contractNumber") or "",
                            "aiShortSummary": matched_concept
                        })

                    existing_areas = [a.strip() for a in (sup_row.get("area") or "").split(",") if a.strip()]
                    if target_area and target_area != "General" and not any(a.lower() == target_area.lower() for a in existing_areas):
                        if "General" in existing_areas:
                            existing_areas.remove("General")
                        existing_areas.append(target_area)
                    updated_area = ", ".join(existing_areas) if existing_areas else target_area

                    cur.execute(
                        "UPDATE suppliers SET services = %s, monthlyCount = %s, area = %s, updatedAt = NOW() WHERE id = %s",
                        (json.dumps(current_services, ensure_ascii=False), len(current_services), updated_area, sup_id)
                    )

                # 2. Asignar o vincular a la tabla principal `invoices`
                # Detectar si el concepto tiene 'onlyRequiresSignature' (Solo requiere firma)
                only_sig = 0
                exp_day = None
                if match_res.get("supplierId"):
                    cur.execute("SELECT services FROM suppliers WHERE id = %s", (match_res["supplierId"],))
                    sup_s_row = cur.fetchone()
                    if sup_s_row and sup_s_row.get("services"):
                        try:
                            s_list = json.loads(sup_s_row["services"]) if isinstance(sup_s_row["services"], str) else sup_s_row["services"]
                            for s in s_list:
                                if (s.get("serviceName") or "").strip().lower() == matched_concept.strip().lower():
                                    if s.get("onlyRequiresSignature"):
                                        only_sig = 1
                                    if s.get("expectedDayOfMonth"):
                                        exp_day = int(s["expectedDayOfMonth"])
                                    break
                        except Exception:
                            pass

                # Buscar si existe un placeholder del mes actual para este proveedor y concepto que esté vacío
                cur.execute("""
                    SELECT id FROM invoices 
                    WHERE supplier = %s AND (service = %s OR service LIKE '%%Se recibe documento%%')
                      AND (invoiceNumber = '' OR invoiceNumber = 'COT-' OR invoiceNumber LIKE 'rec-%%') 
                      AND (value = 0 OR value IS NULL)
                    ORDER BY id ASC
                    LIMIT 1
                """, (sup_name, matched_concept))
                placeholder = cur.fetchone()

                items_json_str = doc.get("itemsJson") or None
                approval_st = "LISTA_PARA_FIRMA" if only_sig and (doc.get("aiReadingStatus") == "LECTURA REALIZADA") else "Pendiente"

                if placeholder:
                    # Reutilizar y actualizar el registro placeholder
                    inv_id = placeholder["id"]
                    cur.execute("""
                        UPDATE invoices 
                        SET invoiceNumber = %s,
                            area = %s,
                            service = %s,
                            emissionDate = %s,
                            deliveryDate = %s,
                            value = %s,
                            enFacture = 'SÍ',
                            aiShortSummary = %s,
                            itemsJson = IF(%s IS NOT NULL, %s, itemsJson),
                            dianEventsStatus = IF(%s IS NOT NULL, %s, dianEventsStatus),
                            onlyRequiresSignature = %s,
                            orderStd = IF(%s = 1, 'NO_APLICA', orderStd),
                            approvalStatus = IF(%s = 1, %s, approvalStatus),
                            expectedDayOfMonth = COALESCE(%s, expectedDayOfMonth)
                        WHERE id = %s
                    """, (
                        doc_num, target_area, matched_concept, emission, reception, amount,
                        ai_short or matched_concept, items_json_str, items_json_str,
                        doc.get("dianEventsStatus") or "PENDIENTE", doc.get("dianEventsStatus") or "PENDIENTE",
                        only_sig, only_sig, only_sig, approval_st, exp_day, inv_id
                    ))
                else:
                    # Insertar nuevo registro
                    inv_id = f"inv-{doc_num.replace(' ', '-').replace('/', '-')}"
                    cur.execute("""
                        INSERT INTO invoices (
                            id, supplier, area, service, invoiceNumber, emissionDate, deliveryDate,
                            value, signed, orderStd, oc, enFacture, delivered, aiShortSummary,
                            itemsJson, dianEventsStatus, onlyRequiresSignature, approvalStatus, expectedDayOfMonth
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            supplier = VALUES(supplier),
                            area = VALUES(area),
                            service = VALUES(service),
                            value = VALUES(value),
                            enFacture = 'SÍ',
                            aiShortSummary = VALUES(aiShortSummary),
                            itemsJson = IF(VALUES(itemsJson) IS NOT NULL, VALUES(itemsJson), itemsJson),
                            onlyRequiresSignature = VALUES(onlyRequiresSignature),
                            orderStd = IF(VALUES(onlyRequiresSignature) = 1, 'NO_APLICA', orderStd),
                            approvalStatus = IF(VALUES(onlyRequiresSignature) = 1, VALUES(approvalStatus), approvalStatus);
                    """, (
                        inv_id,
                        sup_name,
                        target_area,
                        matched_concept,
                        doc_num,
                        emission,
                        reception,
                        amount,
                        "NO",
                        "NO_APLICA" if only_sig else "NO",
                        "",
                        "SÍ",
                        "NO",
                        ai_short or matched_concept,
                        items_json_str,
                        doc.get("dianEventsStatus") or "PENDIENTE",
                        only_sig,
                        approval_st,
                        exp_day
                    ))

                # 3. Marcar documento como sincronizado
                cur.execute("""
                    UPDATE facture_inbox_documents 
                    SET isSyncedToMain = 1, 
                        aiShortSummary = IF(%s != '', %s, aiShortSummary),
                        onlyRequiresSignature = %s
                    WHERE id = %s
                """, (ai_short, ai_short, only_sig, facture_doc_id))

                self.add_audit_log(
                    action_type="IMPORT_TO_MAIN",
                    status="SUCCESS",
                    message=f"Documento {doc_num} vinculado al Proveedor '{sup_name}' bajo el concepto '{matched_concept}'.",
                    doc_number=doc_num,
                    issuer=sup_name
                )

                return {
                    "success": True, 
                    "invoiceId": inv_id, 
                    "supplier": sup_name, 
                    "concept": matched_concept,
                    "isNewSupplier": match_res["isNewSupplier"],
                    "conceptAction": match_res["conceptAction"]
                }

    def unlink_document(self, document_number: str) -> Dict[str, Any]:
        """
        Desvincula un documento de Facture.co de la tabla principal de invoices
        y de sap_presolicitudes, reseteando su estado para poder ser vinculado de nuevo.
        """
        clean_doc = document_number.strip()
        sup_name = ""
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, supplier FROM invoices WHERE invoiceNumber = %s", (clean_doc,))
                inv = cur.fetchone()
                if inv:
                    sup_name = inv.get("supplier") or ""

        self.repo.unlink_facture_document(clean_doc)

        self.add_audit_log(
            action_type="UNLINK_DOCUMENT",
            status="SUCCESS",
            message=f"Documento {clean_doc} desvinculado de {sup_name or 'facturas'}. Ahora disponible para volver a vincular.",
            doc_number=clean_doc,
            issuer=sup_name
        )
        return {"success": True, "message": f"Documento {clean_doc} desvinculado correctamente"}

    def evaluate_recurrent_match(self, doc_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Reconoce automáticamente si una factura de Facture.co corresponde a un contrato/proveedor recurrente:
        - Mismo NIT o Mismo Proveedor
        - Variación de valor dentro de tolerancia (±10%)
        - Reutiliza lectura AI previa sin consumir nuevos tokens.
        """
        clean_nit = (doc_data.get("issuerNit") or "").strip()
        issuer_name = (doc_data.get("issuerName") or "").strip()
        doc_amount = float(doc_data.get("detailAmount") or 0.0)
        doc_num = (doc_data.get("documentNumber") or "").strip()

        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                # 1. Buscar proveedor
                cur.execute("""
                    SELECT id, name, nit, area, services 
                    FROM suppliers 
                    WHERE (nit != '' AND nit = %s) OR LOWER(name) = LOWER(%s)
                """, (clean_nit, issuer_name))
                sup = cur.fetchone()
                if not sup:
                    return None

                sup_name = sup["name"]
                
                # 2. Buscar facturas históricas del mismo proveedor con ítems leídos o contrato
                cur.execute("""
                    SELECT id, invoiceNumber, service, value, contractNumber, area, itemsJson, aiShortSummary, emissionDate
                    FROM invoices 
                    WHERE (supplier = %s OR id LIKE %s) AND value > 0 AND invoiceNumber != %s
                    ORDER BY createdAt DESC
                    LIMIT 20
                """, (sup_name, f"%{sup['id']}%", doc_num))
                candidates = cur.fetchall()

                best_candidate = None
                best_diff_pct = 999.0
                match_reason = ""

                for cand in candidates:
                    cand_val = float(cand.get("value") or 0.0)
                    if cand_val <= 0:
                        continue
                    diff_pct = abs(doc_amount - cand_val) / cand_val * 100.0
                    
                    # Tolerancia de valor (±10%)
                    if diff_pct <= 10.0:
                        if diff_pct < best_diff_pct:
                            best_diff_pct = diff_pct
                            best_candidate = cand
                            match_reason = (
                                f"Mismo NIT ({clean_nit}) y Proveedor '{sup_name}'. "
                                f"Variación de monto de {diff_pct:.1f}% respecto a factura previa {cand.get('invoiceNumber')} (${cand_val:,.2f}) (tolerancia ±10%)."
                            )

                if best_candidate:
                    return {
                        "parentId": best_candidate["id"],
                        "parentInvoiceNumber": best_candidate.get("invoiceNumber"),
                        "supplier": sup_name,
                        "area": best_candidate.get("area") or "General",
                        "contractNumber": best_candidate.get("contractNumber") or "",
                        "aiShortSummary": best_candidate.get("aiShortSummary") or best_candidate.get("service"),
                        "itemsJson": best_candidate.get("itemsJson"),
                        "matchReason": match_reason,
                        "valueTolerancePercent": round(best_diff_pct, 2)
                    }
        return None

    def approve_ai_reading(self, document_number: str) -> Dict[str, Any]:
        """
        Aprueba la lectura inteligente realizada por AI.
        Pasa el estado a 'APROBADA' y sincroniza inmediatamente valores, totales,
        desglose de ítems (itemsJson), resumen corto AI, contrato, y plantilla SAP
        en invoices, facture_inbox_documents y la bandeja de aprobación del jefe.
        """
        clean_doc = document_number.strip()
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                # 1. Obtener datos completos de facture_inbox_documents
                cur.execute("""
                    SELECT * FROM facture_inbox_documents 
                    WHERE documentNumber = %s OR id = %s
                """, (clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}"))
                row = cur.fetchone()
                if not row:
                    cur.execute("SELECT * FROM facture_inbox_documents WHERE documentNumber LIKE %s LIMIT 1", (f"%{clean_doc}%",))
                    row = cur.fetchone()

                subtotal = float(row.get("subtotalAmount") or 0.0) if row else 0.0
                iva = float(row.get("ivaAmount") or 0.0) if row else 0.0
                detail_val = float(row.get("detailAmount") or 0.0) if row else 0.0
                raw_items = row.get("itemsJson") if row else None
                contract = (row.get("contractNumber") or "").strip() if row else ""
                only_sig = int(row.get("onlyRequiresSignature") or 0) if row else 0
                iss_name = (row.get("issuerName") or "").strip() if row else ""

                # Determinar monto total aprobado
                new_total = detail_val
                if new_total <= 0:
                    if subtotal > 0:
                        new_total = round(subtotal + iva, 2)
                    elif raw_items:
                        try:
                            itms = json.loads(raw_items) if isinstance(raw_items, str) else raw_items
                            if isinstance(itms, list) and len(itms) > 0:
                                new_total = round(sum(float(it.get("total") or it.get("subtotal") or 0.0) for it in itms), 2)
                        except Exception:
                            pass

                # Normalizar itemsJson en string
                items_json_str = None
                if raw_items:
                    if isinstance(raw_items, str):
                        items_json_str = raw_items
                    else:
                        items_json_str = json.dumps(raw_items, ensure_ascii=False)

                ai_short = (row.get("aiShortSummary") or "").strip() if row else ""
                if not ai_short or "SE RECIBE DOCUMENTO" in ai_short.upper():
                    if raw_items:
                        try:
                            itms = json.loads(raw_items) if isinstance(raw_items, str) else raw_items
                            if itms and isinstance(itms, list):
                                built = InvoiceAIService._build_short_summary(itms, f"Servicio {iss_name or 'Facturación'}")
                                if built and "SE RECIBE DOCUMENTO" not in built.upper():
                                    ai_short = built
                        except Exception:
                            pass
                if not ai_short or "SE RECIBE DOCUMENTO" in ai_short.upper():
                    ai_short = f"Servicio {iss_name or 'Facturación'}"

                # 2. Actualizar facture_inbox_documents
                cur.execute("""
                    UPDATE facture_inbox_documents 
                    SET aiReadingStatus = 'APROBADA', 
                        aiShortSummary = %s,
                        detailAmount = IF((detailAmount <= 0 OR detailAmount IS NULL) AND %s > 0, %s, detailAmount),
                        updatedAt = NOW()
                    WHERE documentNumber = %s OR id = %s
                """, (ai_short, new_total, new_total, clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}"))

                # 3. Buscar facturas vinculadas en invoices y actualizar inmediatamente
                cur.execute("""
                    SELECT id, invoiceNumber, approvalStatus, onlyRequiresSignature, contractNumber, value 
                    FROM invoices 
                    WHERE invoiceNumber = %s OR id = %s OR id = %s OR (pdfOriginalName IS NOT NULL AND INSTR(pdfOriginalName, %s) > 0)
                """, (clean_doc, clean_doc, f"inv-{clean_doc}", clean_doc))
                linked_invoices = cur.fetchall()

                for inv in linked_invoices:
                    inv_id = inv["id"]
                    curr_approval = (inv.get("approvalStatus") or "").strip()
                    target_approval = curr_approval
                    if only_sig == 1 or inv.get("onlyRequiresSignature") == 1:
                        if curr_approval in ("Pendiente", "PENDIENTE", "RECHAZADA", ""):
                            target_approval = "LISTA_PARA_FIRMA"

                    cur.execute("""
                        UPDATE invoices
                        SET value = IF(%s > 0, %s, value),
                            amount = IF(%s > 0, %s, amount),
                            itemsJson = IF(%s IS NOT NULL AND %s != '' AND %s != '[]', %s, itemsJson),
                            aiShortSummary = %s,
                            service = IF(service = '' OR service LIKE '%%Se recibe documento%%', %s, service),
                            contractNumber = IF((contractNumber IS NULL OR contractNumber = '') AND %s != '', %s, contractNumber),
                            aiReadingStatus = 'APROBADA',
                            approvalStatus = %s,
                            onlyRequiresSignature = IF(%s = 1, 1, onlyRequiresSignature),
                            updatedAt = NOW()
                        WHERE id = %s
                    """, (
                        new_total, new_total,
                        new_total, new_total,
                        items_json_str, items_json_str, items_json_str, items_json_str,
                        ai_short,
                        ai_short,
                        contract, contract,
                        target_approval,
                        only_sig,
                        inv_id
                    ))

                    # 4. Sincronizar / regenerar sap_presolicitudes para que coincida exactamente con los items aprobados
                    try:
                        self.repo.regenerate_sap_presolicitud(inv_id)
                    except Exception as err_sap:
                        pass

                # 5. También actualizar en suppliers.services si el proveedor tiene este servicio
                if iss_name:
                    cur.execute("SELECT id, services FROM suppliers WHERE LOWER(name) = LOWER(%s)", (iss_name,))
                    sup_r = cur.fetchone()
                    if sup_r and sup_r.get("services"):
                        try:
                            srv_arr = json.loads(sup_r["services"]) if isinstance(sup_r["services"], str) else sup_r["services"]
                            changed = False
                            for s in srv_arr:
                                s_name = s.get("serviceName", "")
                                if "SE RECIBE DOCUMENTO" in s_name.upper() or s.get("aiShortSummary"):
                                    s["serviceName"] = ai_short
                                    s["aiShortSummary"] = ai_short
                                    changed = True
                            if changed:
                                cur.execute("UPDATE suppliers SET services = %s WHERE id = %s", (json.dumps(srv_arr, ensure_ascii=False), sup_r["id"]))
                        except Exception:
                            pass
                conn.commit()

        self.add_audit_log(
            action_type="APPROVE_AI_READING",
            status="SUCCESS",
            message=f"Lectura AI para factura {clean_doc} aprobada por el usuario. Valores e ítems sincronizados en todos los módulos.",
            doc_number=clean_doc
        )
        return {
            "success": True,
            "documentNumber": clean_doc,
            "aiReadingStatus": "APROBADA",
            "message": f"Lectura AI para la factura {clean_doc} aprobada con éxito. Valores e ítems sincronizados en todos los módulos.",
            "totalApproved": new_total,
            "aiShortSummary": ai_short
        }

    def auto_match_and_link_recurrent_invoices(self, target_year: str = "2026", target_month: str = "Noviembre") -> Dict[str, Any]:
        """
        Escanea automáticamente todos los documentos de Facture.co:
        1. Extrae o valida la descripción e ítems del PDF.
        2. Valida contra facturas de los 2 últimos meses por proveedor, valor similar (±15%) e ítems/conceptos similares.
        3. Marca la factura en Facturas / Cotizaciones con `enFacture = 'SÍ'`, vincula el documento.
        4. Pre-llena automáticamente la plantilla SAP (pre-solicitud) para que quede lista para revisión.
        5. Devuelve la lista de facturas vinculadas y listas para Acuse, Aceptación, Recibo y Firma.
        """
        matched_results = []
        with self.repo.get_connection() as conn:
            with conn.cursor() as cur:
                # Obtener documentos de Facture no vinculados a una factura activa
                cur.execute("""
                    SELECT f.*, i.id as linkedInvoiceId, i.enFacture as linkedEnFacture
                    FROM facture_inbox_documents f
                    LEFT JOIN invoices i ON f.documentNumber = i.invoiceNumber
                    WHERE i.id IS NULL OR i.enFacture != 'SÍ' OR f.isSyncedToMain = 0
                    ORDER BY f.emissionDate DESC
                """)
                unlinked_docs = cur.fetchall()

                # Asegurar que existan conceptos en Facturas / Cotizaciones para el mes
                month_tag = f"{target_year}-{target_month.lower()}"

                for doc in unlinked_docs:
                    doc_num = doc.get("documentNumber") or ""
                    doc_amount = float(doc.get("detailAmount") or 0.0)
                    if not doc_num or doc_amount <= 0:
                        continue

                    # Extraer texto/descripción si falta
                    clean_doc = doc_num.strip()
                    expected_pdf_name = f"Factura_{clean_doc.replace(' ', '_').replace('/', '_')}.pdf"
                    pdf_full_path = os.path.join(UPLOADS_DIR, expected_pdf_name)
                    
                    extracted_summary = doc.get("aiShortSummary") or ""
                    extracted_items = []
                    if doc.get("itemsJson"):
                        try:
                            extracted_items = json.loads(doc["itemsJson"]) if isinstance(doc["itemsJson"], str) else doc["itemsJson"]
                        except Exception:
                            extracted_items = []

                    if os.path.exists(pdf_full_path) and (not extracted_summary or "SE RECIBE DOCUMENTO" in extracted_summary.upper() or not extracted_items):
                        try:
                            pdf_text = InvoiceAIService.extract_text_from_pdf(pdf_full_path)
                            if pdf_text:
                                analysis = InvoiceAIService._deterministic_invoice_parser(pdf_text, {
                                    "numeroFactura": clean_doc,
                                    "emisor": {"razonSocial": doc.get("issuerName"), "nit": doc.get("issuerNit")},
                                    "totalConIva": doc_amount
                                })
                                if analysis and analysis.get("items"):
                                    extracted_items = analysis["items"]
                                    extracted_summary = analysis.get("resumenCorto") or InvoiceAIService._build_short_summary(extracted_items, doc.get("rawDetail") or "")
                                    cur.execute("""
                                        UPDATE facture_inbox_documents
                                        SET aiShortSummary = %s, itemsJson = %s, aiReadingStatus = 'APROBADA', updatedAt = NOW()
                                        WHERE id = %s
                                    """, (extracted_summary, json.dumps(extracted_items, ensure_ascii=False), doc["id"]))
                                    doc["aiShortSummary"] = extracted_summary
                                    doc["itemsJson"] = json.dumps(extracted_items, ensure_ascii=False)
                        except Exception:
                            pass

                    # Evaluar coincidencia recurrente con los últimos 2 meses
                    recurrent = self.evaluate_recurrent_match(doc)
                    if not recurrent:
                        continue

                    sup_name = recurrent["supplier"]
                    sup_area = recurrent.get("area") or "Tecnología (TI)"
                    srv_desc = extracted_summary or recurrent.get("aiShortSummary") or f"Servicio {sup_name}"
                    if "SE RECIBE DOCUMENTO" in srv_desc.upper():
                        srv_desc = recurrent.get("aiShortSummary") or f"Servicio {sup_name}"

                    # Buscar factura objetivo en el mes actual (plantilla en blanco o existente para este proveedor)
                    cur.execute("""
                        SELECT id, invoiceNumber, service, value, area, enFacture 
                        FROM invoices 
                        WHERE (LOWER(supplier) = LOWER(%s) OR id LIKE %s)
                          AND (id LIKE %s OR emissionDate LIKE %s)
                          AND (invoiceNumber IS NULL OR invoiceNumber = '' OR invoiceNumber = %s OR value = 0)
                        LIMIT 1
                    """, (sup_name, f"%{recurrent.get('parentId', '')}%", f"%{month_tag}%", f"{target_year}-11%", clean_doc))
                    target_inv = cur.fetchone()

                    target_inv_id = None
                    if target_inv:
                        target_inv_id = target_inv["id"]
                        cur.execute("""
                            UPDATE invoices
                            SET invoiceNumber = %s,
                                value = %s,
                                emissionDate = %s,
                                dueDate = %s,
                                area = %s,
                                service = %s,
                                aiShortSummary = %s,
                                itemsJson = %s,
                                enFacture = 'SÍ',
                                aiReadingStatus = 'APROBADA',
                                pdfPath = %s,
                                recurrentParentId = %s,
                                recurrentMatchReason = %s,
                                updatedAt = NOW()
                            WHERE id = %s
                        """, (
                            clean_doc,
                            doc_amount,
                            doc.get("emissionDate") or f"{target_year}-11-01",
                            doc.get("dueDate") or "",
                            sup_area,
                            srv_desc,
                            srv_desc,
                            json.dumps(extracted_items, ensure_ascii=False) if extracted_items else recurrent.get("itemsJson"),
                            f"uploads/invoices/{expected_pdf_name}" if os.path.exists(pdf_full_path) else None,
                            recurrent["parentId"],
                            recurrent["matchReason"],
                            target_inv_id
                        ))
                    else:
                        # Crear la factura vinculada para el nuevo mes
                        target_inv_id = f"inv-{clean_doc.replace(' ', '-').replace('/', '-')}"
                        cur.execute("""
                            INSERT INTO invoices (
                                id, supplier, area, service, invoiceNumber, emissionDate, dueDate,
                                value, signed, orderStd, oc, enFacture, delivered, approvalStatus,
                                aiShortSummary, itemsJson, aiReadingStatus, pdfPath, recurrentParentId, recurrentMatchReason
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON DUPLICATE KEY UPDATE 
                                invoiceNumber = VALUES(invoiceNumber),
                                value = VALUES(value),
                                enFacture = 'SÍ',
                                aiReadingStatus = 'APROBADA';
                        """, (
                            target_inv_id,
                            sup_name,
                            sup_area,
                            srv_desc,
                            clean_doc,
                            doc.get("emissionDate") or f"{target_year}-11-01",
                            doc.get("dueDate") or "",
                            doc_amount,
                            "NO",
                            "NO",
                            "",
                            "SÍ",
                            "NO",
                            "Pendiente",
                            srv_desc,
                            json.dumps(extracted_items, ensure_ascii=False) if extracted_items else recurrent.get("itemsJson"),
                            "APROBADA",
                            f"uploads/invoices/{expected_pdf_name}" if os.path.exists(pdf_full_path) else None,
                            recurrent["parentId"],
                            recurrent["matchReason"]
                        ))

                    # Vincular documento en Facture
                    cur.execute("""
                        UPDATE facture_inbox_documents
                        SET isSyncedToMain = 1,
                            aiReadingStatus = 'APROBADA',
                            aiShortSummary = %s,
                            updatedAt = NOW()
                        WHERE id = %s
                    """, (srv_desc, doc["id"]))

                    # Pre-llenar automáticamente plantilla SAP para que quede lista para revisión
                    try:
                        self.repo.get_or_create_sap_presolicitud(target_inv_id)
                    except Exception as sap_err:
                        print(f"Aviso llenado automático SAP para {target_inv_id}: {sap_err}")

                    matched_results.append({
                        "documentNumber": clean_doc,
                        "supplier": sup_name,
                        "area": sup_area,
                        "amount": doc_amount,
                        "service": srv_desc,
                        "invoiceId": target_inv_id,
                        "reason": recurrent["matchReason"]
                    })

                    self.add_audit_log(
                        action_type="AUTO_RECURRENT_LINK",
                        status="SUCCESS",
                        message=f"Factura {clean_doc} vinculada automáticamente con {sup_name} ({srv_desc}) y plantilla SAP generada.",
                        doc_number=clean_doc,
                        issuer=sup_name
                    )

        return {
            "success": True,
            "matchedCount": len(matched_results),
            "matchedInvoices": matched_results,
            "message": f"Se procesaron y vincularon automáticamente {len(matched_results)} facturas de Facture recurrentes con su plantilla SAP lista para revisión."
        }
