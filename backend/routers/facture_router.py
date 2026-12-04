import sys
import asyncio
import concurrent.futures
import os
import re
from fastapi import APIRouter, HTTPException, BackgroundTasks, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from backend.services.facture_service import (
    FactureService,
    UPLOADS_DIR,
    PLAYWRIGHT_SESSION_LOCK,
    begin_user_playwright_op,
    end_user_playwright_op,
)
from backend.utils.storage_hierarchy import find_invoice_pdf_in_uploads
from backend.services import dian_event_queue
from backend.services.auto_downloader import downloader

router = APIRouter(prefix="/facture", tags=["Facture.co"])
service = FactureService()

def run_in_proactor_thread(coro_fn, *args, **kwargs):
    def target():
        if sys.platform == 'win32':
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro_fn(*args, **kwargs))
        finally:
            loop.close()

    begin_user_playwright_op()
    try:
        with PLAYWRIGHT_SESSION_LOCK:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(target)
                return future.result()
    finally:
        end_user_playwright_op()

class CredentialsPayload(BaseModel):
    username: str
    password: str
    nit: str
    companyName: Optional[str] = "ALIMENTOS ENRIKO S.A.S"
    responsibleName: Optional[str] = ""
    responsibleLastName: Optional[str] = ""
    responsibleIdNumber: Optional[str] = ""
    autoSync: Optional[int] = 0

class ImportPayload(BaseModel):
    factureDocId: str
    area: Optional[str] = None

@router.get("/status")
def get_facture_status():
    try:
        creds = service.get_credentials()
        # Ocultar contraseña por seguridad en la API
        safe_creds = {**creds}
        if "password" in safe_creds and safe_creds["password"]:
            safe_creds["password"] = "••••••••••••"
        return safe_creds
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/credentials")
def update_facture_credentials(payload: CredentialsPayload):
    try:
        service.save_credentials(payload.model_dump())
        return {"success": True, "message": "Credenciales de Facture.co actualizadas correctamente."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/sync")
def trigger_inbox_sync():
    try:
        res = run_in_proactor_thread(service.live_sync_inbox)
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error durante la sincronización: {str(e)}")

@router.get("/inbox")
def get_inbox_documents(folder: Optional[str] = "Todos", search: Optional[str] = None, limit: Optional[int] = 10000):
    try:
        return service.get_inbox_documents(folder=folder, search=search, limit=limit or 10000)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/logs")
def get_facture_logs(limit: Optional[int] = 50):
    try:
        return service.get_audit_logs(limit=limit or 50)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/import-to-invoices")
def import_to_main_invoices(payload: ImportPayload):
    try:
        return service.import_to_main_invoices(payload.factureDocId, area=payload.area)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class UnlinkPayload(BaseModel):
    documentNumber: str

@router.post("/unlink")
def unlink_facture_document(payload: UnlinkPayload):
    try:
        return service.unlink_document(payload.documentNumber)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class InspectPayload(BaseModel):
    documentNumber: str
    forceDownload: Optional[bool] = False
    forceReanalysis: Optional[bool] = False

@router.post("/inspect-and-read")
def inspect_and_read_invoice(payload: InspectPayload):
    try:
        res = run_in_proactor_thread(
            service.inspect_and_analyze_invoice,
            target_doc_number=payload.documentNumber,
            force_download=bool(payload.forceDownload),
            force_reanalysis=bool(payload.forceReanalysis)
        )
        return res
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

class ApproveAiReadingPayload(BaseModel):
    documentNumber: str

@router.post("/approve-ai-reading")
def approve_ai_reading(payload: ApproveAiReadingPayload, request: Request):
    try:
        res = service.approve_ai_reading(payload.documentNumber)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # Al aprobar la lectura, los eventos DIAN (030, 032, 033) quedan en cola y
    # el proceso en segundo plano los ejecuta en Facture.co.
    user = getattr(request.state, "user", None) or {}
    try:
        queue_status = dian_event_queue.enqueue(payload.documentNumber, requested_by=user.get("username"))
        downloader.wake()
    except Exception as qe:
        queue_status = {"status": "ERROR_ENCOLANDO", "lastError": str(qe)}
    if isinstance(res, dict):
        res["dianEventsQueue"] = queue_status
    return res

@router.get("/dian-events/{document_number}")
def get_dian_events_status(document_number: str):
    try:
        return dian_event_queue.get_status(document_number) or {"documentNumber": document_number, "status": "SIN_COLA"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/dian-events/{document_number}/retry")
def retry_dian_events(document_number: str, request: Request):
    user = getattr(request.state, "user", None) or {}
    try:
        st = dian_event_queue.enqueue(document_number, requested_by=user.get("username"), force=True)
        downloader.wake()
        return st
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class AutoMatchRecurrentPayload(BaseModel):
    targetYear: Optional[str] = "2026"
    targetMonth: Optional[str] = "Noviembre"

@router.post("/auto-match-recurrent")
def auto_match_recurrent(payload: Optional[AutoMatchRecurrentPayload] = None):
    try:
        y = payload.targetYear if payload and payload.targetYear else "2026"
        m = payload.targetMonth if payload and payload.targetMonth else "Noviembre"
        return service.auto_match_and_link_recurrent_invoices(target_year=y, target_month=m)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/match-supplier")
def match_supplier_concept(issuerName: str, issuerNit: str, amount: float, rawDetail: Optional[str] = ""):
    try:
        return service.match_supplier_and_concept(
            issuer_name=issuerName,
            issuer_nit=issuerNit,
            amount=amount,
            raw_detail=rawDetail or ""
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class WorkflowPayload(BaseModel):
    documentNumber: str
    executeEvents: Optional[bool] = False
    downloadPdf: Optional[bool] = True
    responsibleName: Optional[str] = None
    responsibleLastName: Optional[str] = None
    responsibleIdNumber: Optional[str] = None

@router.post("/process-workflow")
def process_invoice_workflow(payload: WorkflowPayload):
    try:
        override = {}
        if payload.responsibleName:
            override["name"] = payload.responsibleName
        if payload.responsibleLastName:
            override["lastName"] = payload.responsibleLastName
        if payload.responsibleIdNumber:
            override["idNumber"] = payload.responsibleIdNumber

        res = run_in_proactor_thread(
            service.process_single_invoice_workflow,
            target_doc_number=payload.documentNumber,
            execute_events=bool(payload.executeEvents),
            download_pdf=bool(payload.downloadPdf),
            override_responsible=override if override else None
        )
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

from backend.utils.security import is_safe_path
from backend.services.facture_service import ensure_extracted_pdf

class BatchDownloadPayload(BaseModel):
    limit: Optional[int] = 50
    folder: Optional[str] = "Recibidos"

@router.post("/batch-download-pdfs")
def batch_download_pdfs(payload: BatchDownloadPayload):
    try:
        res = run_in_proactor_thread(
            service.batch_download_inbox_pdfs,
            max_docs=int(payload.limit or 50),
            folder=payload.folder or "Recibidos"
        )
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/downloader/status")
def get_downloader_status():
    try:
        return downloader.get_status()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/downloader/start")
def start_auto_downloader():
    try:
        downloader.start_worker()
        return {"success": True, "message": "Descargador automático iniciado en segundo plano."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/downloader/stop")
def stop_auto_downloader():
    try:
        downloader.stop_worker()
        return {"success": True, "message": "Descargador automático detenido."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/sync-local-pdfs")
def sync_local_pdfs():
    try:
        res = service.sync_local_pdfs_with_db()
        return {"success": True, "result": res}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/pdf/{document_number}")
def get_invoice_pdf(document_number: str):
    clean_doc = os.path.basename(document_number.strip())
    clean_fname = f"Factura_{clean_doc.replace(' ', '_').replace('/', '_')}.pdf"
    file_path = os.path.join(UPLOADS_DIR, clean_fname)

    # 1. Buscar en BD si tiene pdfPath registrado específicamente para esta factura
    if not os.path.exists(file_path):
        try:
            with service.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT pdfPath FROM facture_inbox_documents WHERE documentNumber = %s OR id = %s",
                        (clean_doc, f"facture-{clean_doc.replace(' ', '-').replace('/', '-')}")
                    )
                    row = cur.fetchone()
                    if row and row.get("pdfPath"):
                        p = row["pdfPath"]
                        cand = p if os.path.isabs(p) else os.path.abspath(p)
                        if os.path.exists(cand):
                            file_path = cand
                        else:
                            cand2 = os.path.join(UPLOADS_DIR, os.path.basename(p))
                            if os.path.exists(cand2):
                                file_path = cand2
        except Exception:
            pass

    # 2. Si no se encontró en BD, verificar búsqueda inteligente jerárquica y recursiva
    if not os.path.exists(file_path):
        found_in_tree = find_invoice_pdf_in_uploads(clean_doc, base_dir=UPLOADS_DIR)
        if found_in_tree and os.path.exists(found_in_tree):
            file_path = found_in_tree
        else:
            normalized_target = f"{clean_doc.replace(' ', '_').replace('/', '_')}".lower()
            clean_num_only = re.sub(r"^(FAC|FE|NC|ND|DE)[\-_]?", "", clean_doc, flags=re.I).strip().lower()
            for root, _, files in os.walk(UPLOADS_DIR):
                for fname in files:
                    f_norm = fname.lower()
                    if (f_norm == f"factura_{normalized_target}.pdf" or 
                        f_norm == f"{normalized_target}.pdf" or
                        f_norm == f"factura_{clean_num_only}.pdf" or
                        f_norm == f"{clean_num_only}.pdf" or
                        f_norm == f"factura_fac-{clean_num_only}.pdf" or
                        f_norm == f"factura_{normalized_target}.zip" or
                        f_norm == f"{normalized_target}.zip"):
                        file_path = os.path.join(root, fname)
                        break
                if os.path.exists(file_path):
                    break

    if not os.path.exists(file_path) or not is_safe_path(UPLOADS_DIR, file_path):
        try:
            live_path = run_in_proactor_thread(service.download_single_pdf_live, clean_doc)
            if live_path and os.path.exists(live_path):
                file_path = live_path
        except Exception as dl_err:
            print(f"[get_invoice_pdf] No se pudo descargar en vivo {clean_doc}: {dl_err}")

    if not os.path.exists(file_path) or not is_safe_path(UPLOADS_DIR, file_path):
        raise HTTPException(status_code=404, detail="Archivo PDF no encontrado para este documento.")

    # Asegurar que si el archivo es un ZIP contenedor, se sirva el PDF real
    ensure_extracted_pdf(file_path)

    return FileResponse(
        path=file_path,
        media_type="application/pdf",
        filename=os.path.basename(file_path),
        headers={"Content-Disposition": f"inline; filename={os.path.basename(file_path)}"}
    )

