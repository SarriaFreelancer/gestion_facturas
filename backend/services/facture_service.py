"""
Servicio de Facture.co.

La lógica está dividida por temas en estos módulos (sin cambios de comportamiento):
- facture_common.py     constantes, candado de Playwright y utilidades
- facture_data.py       credenciales, bandeja, auditoría y estado de PDFs en MySQL
- facture_matching.py   proveedor/concepto, importación, aprobación IA y facturas recurrentes
- facture_browser.py    login, navegación, búsqueda y sincronización en Facture.co
- facture_workflows.py  lectura inteligente, eventos DIAN y descargas de PDF

Este archivo reexporta los nombres de antes para que los imports existentes sigan funcionando.
"""
from backend.services.facture_common import *  # noqa: F401,F403
from backend.services.facture_common import (  # noqa: F401
    PLAYWRIGHT_SESSION_LOCK,
    PLAYWRIGHT_CHROMIUM_ARGS,
    LEGACY_FACTURE_HOST_RULES,
    LOGIN_URL,
    UPLOADS_DIR,
    _build_chromium_args,
    begin_user_playwright_op,
    end_user_playwright_op,
    ensure_extracted_pdf,
    has_active_user_playwright_op,
)
from backend.services.facture_data import FactureDataMixin
from backend.services.facture_matching import FactureMatchingMixin
from backend.services.facture_browser import FactureBrowserMixin
from backend.services.facture_workflows import FactureWorkflowMixin


class FactureService(FactureDataMixin, FactureMatchingMixin, FactureBrowserMixin, FactureWorkflowMixin):
    def __init__(self):
        self.repo = MySQLRepository()
        os.makedirs(UPLOADS_DIR, exist_ok=True)
