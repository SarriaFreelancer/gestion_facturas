"""
Permisos por rol para la API.

Roles del sistema (ver UsersModule.tsx):
- superadmin      Acceso total.
- admin           Admin de área: todo, excepto lo reservado al superadmin.
- aprobador_area  Jefe de área: consulta y aprueba/rechaza facturas de su área.
- viewer          Visualizador: solo consulta.
- supplier        Proveedor externo: solo el portal de radicación de facturas.
Un rol desconocido se trata como 'viewer' (solo lectura).
"""
import re
from typing import Iterable, Tuple

Rule = Tuple[str, str]  # (método o "*", expresión regular de la ruta)

# Solo el superadmin (en la app: "Usuarios & Roles", "Categorías TI", limpieza de BD).
SUPERADMIN_ONLY: Iterable[Rule] = (
    ("POST", r"^/api/users$"),
    ("DELETE", r"^/api/users/[^/]+$"),
    ("POST", r"^/api/auth/register$"),
    ("POST", r"^/api/inventory/categories$"),
    ("DELETE", r"^/api/inventory/categories/[^/]+$"),
    ("POST", r"^/api/clean-database$"),
)

# Escrituras permitidas al jefe de área (además de consultar).
APPROVER_WRITES: Iterable[Rule] = (
    ("POST", r"^/api/invoices/area-approval/(approve|reject)$"),
    ("POST", r"^/api/invoices/[^/]+/presolicitud$"),
)

# Lo único que puede usar un proveedor: el portal "Radicar Facturas".
SUPPLIER_ALLOWED: Iterable[Rule] = (
    ("GET", r"^/api/system/date-status$"),
    ("GET", r"^/api/internal-invoices$"),
    ("GET", r"^/api/internal-invoices/pdf/[^/]+$"),
    ("GET", r"^/api/internal-invoices/[^/]+$"),
    ("POST", r"^/api/internal-invoices$"),
    ("POST", r"^/api/internal-invoices/upload-and-analyze$"),
)

READ_METHODS = {"GET", "HEAD"}


def _matches(rules: Iterable[Rule], method: str, path: str) -> bool:
    for m, pattern in rules:
        if (m == "*" or m == method) and re.match(pattern, path):
            return True
    return False


def is_allowed(role: str, method: str, path: str) -> bool:
    role = (role or "").strip().lower()
    method = method.upper()
    path = path.rstrip("/") or "/"

    if role == "superadmin":
        return True
    if _matches(SUPERADMIN_ONLY, method, path):
        return False
    if role == "admin":
        return True
    if role == "supplier":
        return _matches(SUPPLIER_ALLOWED, method, path)
    # aprobador_area, viewer y roles desconocidos: solo lectura (+ aprobaciones para el jefe)
    if method in READ_METHODS:
        return True
    if role == "aprobador_area" and _matches(APPROVER_WRITES, method, path):
        return True
    return False
