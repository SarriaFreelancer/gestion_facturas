import os
import re
import unicodedata
from datetime import datetime
from typing import Optional, List, Dict, Any

UPLOADS_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "uploads"))

MONTHS_ES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
]

def sanitize_folder_name(name: str) -> str:
    """
    Limpia y normaliza un texto para usarlo de forma segura como nombre de carpeta en Windows / Linux.
    Reemplaza caracteres inválidos (\\ / : * ? " < > |) y normaliza espacios.
    """
    if not name:
        return "General"
    cleaned = str(name).strip()
    # Reemplazar caracteres prohibidos en rutas de Windows
    cleaned = re.sub(r'[\\/*?:"<>|]', '_', cleaned)
    # Evitar puntos suspensivos o espacios finales
    cleaned = re.sub(r'\s+', ' ', cleaned).strip('. ')
    return cleaned or "General"

def get_month_name_es(month_num: int) -> str:
    """Devuelve el nombre del mes en español en minúscula (1 -> enero, ..., 12 -> diciembre)."""
    if 1 <= month_num <= 12:
        return MONTHS_ES[month_num - 1]
    return "enero"

def parse_year_month_from_date(date_str: Optional[str] = None) -> tuple[str, str]:
    """
    Extrae el año ('2026') y mes ('noviembre') de un string de fecha (ej: '2026-11-13' o '13/11/2026').
    Si no se proporciona o no es parseable, usa la fecha actual del sistema.
    """
    now = datetime.now()
    default_year = str(now.year)
    default_month = get_month_name_es(now.month)

    if not date_str:
        return default_year, default_month

    clean = str(date_str).strip()
    # Buscar formato YYYY-MM
    match_iso = re.search(r'(\d{4})[-/](\d{1,2})', clean)
    if match_iso:
        y = match_iso.group(1)
        m = int(match_iso.group(2))
        return y, get_month_name_es(m)

    # Buscar formato DD-MM-YYYY o DD/MM/YYYY
    match_lat = re.search(r'(\d{1,2})[-/](\d{1,2})[-/](\d{4})', clean)
    if match_lat:
        y = match_lat.group(3)
        m = int(match_lat.group(2))
        return y, get_month_name_es(m)

    return default_year, default_month

def build_invoice_target_dir(
    area_name: Optional[str] = None,
    supplier_name: Optional[str] = None,
    year: Optional[str] = None,
    month: Optional[str] = None,
    date_str: Optional[str] = None,
    base_dir: Optional[str] = None
) -> str:
    """
    Construye la ruta absoluta del directorio siguiendo la jerarquía estricta:
    uploads/<area>/<proveedor>/<año>/<mes>/

    Ejemplo: uploads/Mantenimiento/INVERSIONES_ABC/2026/noviembre/
    """
    base = base_dir or UPLOADS_BASE_DIR
    clean_area = sanitize_folder_name(area_name or "General")
    clean_sup = sanitize_folder_name(supplier_name or "Varios")

    if not year or not month:
        parsed_y, parsed_m = parse_year_month_from_date(date_str)
        y = sanitize_folder_name(year or parsed_y)
        m = sanitize_folder_name(month or parsed_m).lower()
    else:
        y = sanitize_folder_name(str(year))
        m = sanitize_folder_name(str(month)).lower()

    target_dir = os.path.join(base, clean_area, clean_sup, y, m)
    return target_dir

def ensure_invoice_target_dir(
    area_name: Optional[str] = None,
    supplier_name: Optional[str] = None,
    year: Optional[str] = None,
    month: Optional[str] = None,
    date_str: Optional[str] = None,
    base_dir: Optional[str] = None
) -> str:
    """
    Crea automáticamente toda la jerarquía de carpetas requerida si no existe y devuelve la ruta absoluta:
    uploads/<area>/<proveedor>/<año>/<mes>/
    """
    target_dir = build_invoice_target_dir(
        area_name=area_name,
        supplier_name=supplier_name,
        year=year,
        month=month,
        date_str=date_str,
        base_dir=base_dir
    )
    os.makedirs(target_dir, exist_ok=True)
    return target_dir

def ensure_area_supplier_hierarchy(
    area_name: str,
    suppliers: Optional[List[str]] = None,
    years: Optional[List[int]] = None,
    current_month_only: bool = True,
    base_dir: Optional[str] = None
) -> None:
    """
    Al crear o actualizar un área:
    Crea la carpeta del Área, dentro de ella las carpetas de los proveedores asignados,
    dentro de cada uno los años (ej: 2026, 2027) y dentro de cada año las carpetas de meses.
    """
    base = base_dir or UPLOADS_BASE_DIR
    clean_area = sanitize_folder_name(area_name)
    area_path = os.path.join(base, clean_area)
    os.makedirs(area_path, exist_ok=True)

    now = datetime.now()
    target_years = years or [now.year, now.year + 1]
    sup_list = suppliers or []

    for sup in sup_list:
        clean_sup = sanitize_folder_name(sup)
        for y in target_years:
            if current_month_only:
                # Crea el mes actual y meses clave
                cur_m = get_month_name_es(now.month)
                dir_path = os.path.join(area_path, clean_sup, str(y), cur_m)
                os.makedirs(dir_path, exist_ok=True)
            else:
                for m in MONTHS_ES:
                    dir_path = os.path.join(area_path, clean_sup, str(y), m)
                    os.makedirs(dir_path, exist_ok=True)

def find_invoice_pdf_in_uploads(
    document_number: str,
    preferred_area: Optional[str] = None,
    preferred_supplier: Optional[str] = None,
    base_dir: Optional[str] = None
) -> Optional[str]:
    """
    Busca recursivamente un archivo PDF de factura tanto en la nueva estructura jerárquica
    uploads/<area>/<proveedor>/<año>/<mes>/ como en la raíz legacy uploads/ e uploads/invoices/.
    """
    base = base_dir or UPLOADS_BASE_DIR
    if not os.path.exists(base):
        return None

    clean_doc = os.path.basename(document_number.strip())
    doc_norm = clean_doc.replace(' ', '_').replace('/', '_').lower()
    clean_num_only = re.sub(r"^(fac|fe|nc|nd|de)[\-_]?", "", doc_norm, flags=re.I).strip().lower()

    valid_names = {
        f"factura_{doc_norm}.pdf",
        f"{doc_norm}.pdf",
        f"internal_{doc_norm}.pdf",
        f"factura_{clean_num_only}.pdf",
        f"{clean_num_only}.pdf",
        f"factura_fac-{clean_num_only}.pdf",
        f"factura_{doc_norm}.zip",
        f"{doc_norm}.zip"
    }

    # 1. Búsqueda directa si conocemos el área y proveedor
    if preferred_area and preferred_supplier:
        now = datetime.now()
        for y in [now.year, now.year - 1, now.year + 1]:
            for m in MONTHS_ES:
                candidate_dir = os.path.join(base, sanitize_folder_name(preferred_area), sanitize_folder_name(preferred_supplier), str(y), m)
                if os.path.exists(candidate_dir):
                    for fname in os.listdir(candidate_dir):
                        if fname.lower() in valid_names:
                            return os.path.join(candidate_dir, fname)

    # 2. Búsqueda recursiva en todo el árbol de uploads
    for root, _, files in os.walk(base):
        for fname in files:
            f_lower = fname.lower()
            if f_lower in valid_names:
                return os.path.join(root, fname)

    return None
