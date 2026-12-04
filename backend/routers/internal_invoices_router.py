import os
import time
import shutil
from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from backend.repositories.mysql_repository import MySQLRepository
from backend.services.invoice_ai_service import InvoiceAIService
from backend.utils.security import is_safe_path
from backend.utils.storage_hierarchy import ensure_invoice_target_dir, find_invoice_pdf_in_uploads

router = APIRouter(prefix="/internal-invoices", tags=["Facturas Internas / Proveedores"])
repo = MySQLRepository()

UPLOADS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "uploads"))
os.makedirs(UPLOADS_DIR, exist_ok=True)

class InternalInvoicePayload(BaseModel):
    id: Optional[str] = None
    documentNumber: str
    docType: Optional[str] = "FACTURA DE VENTA"
    paymentType: Optional[str] = "Crédito"
    referenceNumber: Optional[str] = ""
    issuerName: str
    issuerNit: str
    clientName: Optional[str] = "ALIMENTOS ENRIKO SAS"
    clientNit: Optional[str] = "890330035"
    emissionDate: Optional[str] = ""
    dueDate: Optional[str] = ""
    paymentCondition: Optional[str] = "CREDITO 30 DIAS"
    paymentMethod: Optional[str] = "TRANSFERENCIA"
    subtotalAmount: Optional[float] = 0.0
    ivaAmount: Optional[float] = 0.0
    totalAmount: Optional[float] = 0.0
    retentionAmount: Optional[float] = 0.0
    netPayableAmount: Optional[float] = 0.0
    hasIva: Optional[int] = 0
    itemsCount: Optional[int] = 1
    itemsWithIvaCount: Optional[int] = 0
    itemsWithoutIvaCount: Optional[int] = 1
    rawDetail: Optional[str] = ""
    itemsJson: Optional[Any] = []
    pdfPath: Optional[str] = None
    pdfOriginalName: Optional[str] = None
    status: Optional[str] = "Radicada"
    folderType: Optional[str] = "Recibidos"
    uploadedBy: Optional[str] = "Proveedor"

class ImportInternalPayload(BaseModel):
    id: str

class InternalEventPayload(BaseModel):
    eventType: str

def _supplier_nit_of(request: Request) -> Optional[str]:
    """NIT del proveedor que hace la petición, o None si no es un proveedor."""
    user = getattr(request.state, "user", None) or {}
    if (user.get("role") or "").lower() != "supplier":
        return None
    return (user.get("supplierNit") or "").strip() or "__sin_nit__"

def _nit_matches(invoice: dict, supplier_nit: str) -> bool:
    inv_nit = str(invoice.get("issuerNit") or "").replace(".", "").split("-")[0].strip()
    own = supplier_nit.replace(".", "").split("-")[0].strip()
    return bool(inv_nit) and inv_nit == own

@router.get("")
def get_internal_invoices(request: Request, folder: Optional[str] = "Todos", search: Optional[str] = None, supplier_nit: Optional[str] = None, limit: Optional[int] = 1000):
    # Un proveedor solo ve sus propias facturas, sin importar el filtro que envíe.
    own_nit = _supplier_nit_of(request)
    if own_nit:
        supplier_nit = own_nit
    try:
        return repo.fetch_internal_invoices(folder_type=folder, search=search, supplier_nit=supplier_nit, limit=limit or 1000)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/{invoice_id}")
def get_single_internal_invoice(invoice_id: str, request: Request):
    try:
        inv = repo.fetch_internal_invoice_by_id(invoice_id)
        own_nit = _supplier_nit_of(request)
        if not inv or (own_nit and not _nit_matches(inv, own_nit)):
            raise HTTPException(status_code=404, detail="Factura interna no encontrada")
        return inv
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("")
def save_internal_invoice(payload: InternalInvoicePayload):
    try:
        saved_id = repo.save_internal_invoice(payload.model_dump())
        return {"success": True, "id": saved_id, "message": "Factura radicada exitosamente"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error guardando factura: {str(e)}")

@router.post("/{invoice_id}/event")
def execute_internal_invoice_event(invoice_id: str, payload: InternalEventPayload):
    try:
        res = repo.update_internal_invoice_event(invoice_id, payload.eventType)
        return res
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/upload-and-analyze")
async def upload_and_analyze_pdf(file: UploadFile = File(...)):
    try:
        if not file.filename:
            raise HTTPException(status_code=400, detail="Archivo no válido")
        
        orig_name = file.filename
        clean_name = f"Internal_{int(time.time() * 1000)}_{orig_name.replace(' ', '_')}"
        dest_path = os.path.join(UPLOADS_DIR, clean_name)

        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        file_size = os.path.getsize(dest_path) if os.path.exists(dest_path) else 0
        if file_size < 100:
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            raise HTTPException(status_code=400, detail="El archivo está vacío o no es un PDF válido. Se canceló la lectura IA para evitar gasto de tokens.")

        # Analizar con IA Multimodal (solo con PDF válido)
        analysis = InvoiceAIService.analyze_invoice_pdf(dest_path)

        # Si el análisis detecta el emisor/proveedor o fecha, organizar en la jerarquía: uploads/<Área>/<Proveedor>/<Año>/<Mes>
        final_pdf_path = dest_path
        try:
            emisor_data = analysis.get("emisor") or {}
            issuer_name = emisor_data.get("razonSocial") or ""
            emission_date = analysis.get("fechaEmision") or ""

            # Determinar área del proveedor si ya está registrado en la base de datos
            sup_area = "General"
            if issuer_name:
                with repo.get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT area FROM suppliers WHERE LOWER(name) = LOWER(%s) OR nit = %s LIMIT 1", (issuer_name, emisor_data.get("nit") or ""))
                        s_row = cur.fetchone()
                        if s_row and s_row.get("area"):
                            sup_area = s_row["area"]

            target_folder = ensure_invoice_target_dir(
                area_name=sup_area,
                supplier_name=issuer_name or "Proveedores_Varios",
                date_str=emission_date
            )
            hierarchical_path = os.path.join(target_folder, clean_name)
            shutil.copyfile(dest_path, hierarchical_path)
            final_pdf_path = hierarchical_path
        except Exception as hier_err:
            print(f"Aviso organizando PDF en jerarquía de carpetas: {hier_err}")

        return {
            "success": True,
            "filename": clean_name,
            "originalName": orig_name,
            "pdfPath": final_pdf_path,
            "pdfAvailable": True,
            "analysis": analysis
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error analizando archivo con IA: {str(e)}")

@router.post("/import-to-invoices")
def import_internal_invoice(payload: ImportInternalPayload):
    try:
        res = repo.import_internal_to_main(payload.id)
        return res
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/{invoice_id}")
def delete_internal_invoice(invoice_id: str):
    try:
        success = repo.delete_internal_invoice(invoice_id)
        if not success:
            raise HTTPException(status_code=404, detail="Factura no encontrada o ya eliminada")
        return {"success": True, "message": "Factura eliminada correctamente"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/pdf/{document_number}")
def get_internal_pdf(document_number: str, request: Request):
    clean_doc = os.path.basename(document_number.strip())

    # Un proveedor solo puede abrir el PDF de sus propias facturas.
    own_nit = _supplier_nit_of(request)
    if own_nit:
        try:
            own_inv = repo.fetch_internal_invoice_by_id(clean_doc)
        except Exception:
            own_inv = None
        if not own_inv or not _nit_matches(own_inv, own_nit):
            raise HTTPException(status_code=404, detail="Archivo PDF no encontrado.")
    
    # 1. Buscar en BD primero por ID o por documentNumber para obtener el pdfPath exacto
    target_path = None
    try:
        inv = repo.fetch_internal_invoice_by_id(clean_doc)
        if inv and inv.get("pdfPath") and os.path.exists(inv["pdfPath"]):
            target_path = inv["pdfPath"]
    except Exception:
        pass

    # 2. Si no se encontró por BD, buscar de forma inteligente recursiva en uploads/
    if not target_path or not os.path.exists(target_path):
        found_hierarchical = find_invoice_pdf_in_uploads(clean_doc, base_dir=UPLOADS_DIR)
        if found_hierarchical and os.path.exists(found_hierarchical):
            target_path = found_hierarchical
        else:
            direct_path = os.path.join(UPLOADS_DIR, clean_doc)
            if os.path.exists(direct_path):
                target_path = direct_path
            else:
                normalized_target = f"{clean_doc.replace(' ', '_').replace('/', '_')}".lower()
                for root, _, files in os.walk(UPLOADS_DIR):
                    for fname in files:
                        f_norm = fname.lower()
                        if (f_norm == f"factura_{normalized_target}.pdf" or 
                            f_norm == f"{normalized_target}.pdf" or 
                            f_norm == f"internal_{normalized_target}.pdf" or
                            f_norm == f"factura_{normalized_target}.zip" or
                            f_norm == f"{normalized_target}.zip"):
                            target_path = os.path.join(root, fname)
                            break
                    if target_path:
                        break

    if not target_path or not os.path.exists(target_path) or not is_safe_path(UPLOADS_DIR, target_path):
        raise HTTPException(status_code=404, detail="Archivo PDF no encontrado para este documento.")

    from backend.services.facture_service import ensure_extracted_pdf
    ensure_extracted_pdf(target_path)

    return FileResponse(
        path=target_path,
        media_type="application/pdf",
        filename=os.path.basename(target_path),
        headers={"Content-Disposition": f"inline; filename={os.path.basename(target_path)}"}
    )
