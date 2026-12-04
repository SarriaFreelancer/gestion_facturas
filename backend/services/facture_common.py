"""Constantes y utilidades compartidas por los módulos de Facture.co (antes al inicio de facture_service.py)."""
import asyncio
import os
import re
import json
import time
import zipfile
import threading
from typing import List, Dict, Any, Optional

PLAYWRIGHT_SESSION_LOCK = threading.Lock()
_user_ops_lock = threading.Lock()
_active_user_ops = 0

def begin_user_playwright_op() -> None:
    global _active_user_ops
    with _user_ops_lock:
        _active_user_ops += 1

def end_user_playwright_op() -> None:
    global _active_user_ops
    with _user_ops_lock:
        _active_user_ops = max(0, _active_user_ops - 1)

def has_active_user_playwright_op() -> bool:
    with _user_ops_lock:
        return _active_user_ops > 0
from datetime import datetime
from playwright.async_api import async_playwright
from backend.repositories.mysql_repository import MySQLRepository
from backend.config.settings import (
    FACTURE_USERNAME, FACTURE_PASSWORD, FACTURE_NIT, FACTURE_COMPANY_NAME,
    FACTURE_RESPONSIBLE_NAME, FACTURE_RESPONSIBLE_LAST_NAME, FACTURE_RESPONSIBLE_ID,
)
from backend.services.invoice_ai_service import InvoiceAIService
from backend.utils.storage_hierarchy import ensure_invoice_target_dir, find_invoice_pdf_in_uploads

LOGIN_URL = "https://plataforma.facture.co/plataforma/login"
UPLOADS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "uploads", "invoices"))
LEGACY_FACTURE_HOST_RULES = "MAP plataforma.facture.co 20.119.128.21, MAP api.facture.co 20.119.0.58"


def _build_chromium_args() -> List[str]:
    """
    Argumentos del navegador para entrar a Facture.co.

    Antes se forzaban IPs fijas y se ignoraban los errores de certificado, lo que deja
    entrar a un impostor en la red y deja de funcionar si Facture cambia de IP.
    Ahora se usa el DNS normal y se valida el certificado. Opciones en .env:
    - FACTURE_HOST_RULES: reglas de IP fijas (solo si el DNS de la red no resuelve facture.co).
      Si no está definida y el DNS no resuelve, se usan las IPs anteriores como respaldo.
    - FACTURE_IGNORE_CERT_ERRORS=1: ignorar certificados (solo si un proxy corporativo lo exige).
    """
    import socket
    args: List[str] = []
    host_rules = os.getenv("FACTURE_HOST_RULES", "").strip()
    if not host_rules:
        try:
            socket.gethostbyname("plataforma.facture.co")
        except OSError:
            host_rules = LEGACY_FACTURE_HOST_RULES
            print("[Facture] AVISO: el DNS no resuelve plataforma.facture.co; se usan las IPs fijas de respaldo.")
    if host_rules:
        args.append(f"--host-resolver-rules={host_rules}")
    if os.getenv("FACTURE_IGNORE_CERT_ERRORS", "0").strip() == "1":
        print("[Facture] AVISO: se están ignorando los errores de certificado (FACTURE_IGNORE_CERT_ERRORS=1).")
        args.append("--ignore-certificate-errors")
    return args + [
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
    ]


PLAYWRIGHT_CHROMIUM_ARGS = _build_chromium_args()

def ensure_extracted_pdf(file_path: str) -> None:
    """Si el archivo guardado es en realidad un ZIP de Facture con XML y PDF, extrae el PDF real."""
    if not os.path.exists(file_path) or not zipfile.is_zipfile(file_path):
        return
    try:
        with zipfile.ZipFile(file_path) as z:
            pdf_names = [n for n in z.namelist() if n.lower().endswith('.pdf')]
            if pdf_names:
                pdf_data = z.read(pdf_names[0])
                with open(file_path, 'wb') as f:
                    f.write(pdf_data)
    except Exception as e:
        print(f"Aviso extrayendo PDF de ZIP: {e}")
