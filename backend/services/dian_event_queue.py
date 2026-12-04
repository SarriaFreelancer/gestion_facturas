"""
Cola persistente de eventos DIAN (030 Acuse, 032 Recibo del bien, 033 Aceptación expresa).

Al aprobar la lectura inteligente de una factura se inserta un trabajo en esta cola.
El hilo en segundo plano (auto_downloader) toma los trabajos pendientes y ejecuta
los tres eventos en Facture.co con Playwright, con reintentos y espera creciente.
"""
import json
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from backend.repositories.base_repository import BaseRepository

EVENT_CODES = ("030", "032", "033")
MAX_ATTEMPTS = 3
RETRY_DELAY_MINUTES = 5  # espera = intento * 5 min

STATUS_PENDING = "PENDIENTE"
STATUS_RUNNING = "EN_PROCESO"
STATUS_DONE = "COMPLETADO"
STATUS_ERROR = "ERROR"


def ensure_table() -> None:
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS facture_event_queue (
                    documentNumber VARCHAR(100) NOT NULL PRIMARY KEY,
                    status VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE',
                    attempts INT NOT NULL DEFAULT 0,
                    lastError TEXT NULL,
                    eventsJson TEXT NULL,
                    requestedBy VARCHAR(150) NULL,
                    nextAttemptAt DATETIME NULL,
                    createdAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updatedAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    completedAt DATETIME NULL
                ) DEFAULT CHARSET=utf8mb4
            """)
            # Si el backend se cayó en medio de un trabajo, devolverlo a la cola.
            cur.execute(
                "UPDATE facture_event_queue SET status = %s WHERE status = %s",
                (STATUS_PENDING, STATUS_RUNNING),
            )


def _row_to_dict(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    out = dict(row)
    try:
        out["events"] = json.loads(out.pop("eventsJson") or "{}")
    except Exception:
        out["events"] = {}
    for k in ("nextAttemptAt", "createdAt", "updatedAt", "completedAt"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].strftime("%Y-%m-%d %H:%M:%S")
    out["maxAttempts"] = MAX_ATTEMPTS
    return out


def get_status(document_number: str) -> Optional[Dict[str, Any]]:
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM facture_event_queue WHERE documentNumber = %s",
                (document_number.strip(),),
            )
            return _row_to_dict(cur.fetchone())


def _events_already_done(cur, document_number: str) -> bool:
    cur.execute(
        "SELECT dianStatus FROM facture_inbox_documents WHERE documentNumber = %s LIMIT 1",
        (document_number,),
    )
    row = cur.fetchone()
    return bool(row) and (row.get("dianStatus") or "").upper() == "ACEPTADO"


def enqueue(document_number: str, requested_by: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """
    Agrega la factura a la cola. No la vuelve a encolar si ya se completó
    (salvo force=True) o si la bandeja ya la tiene como ACEPTADO.
    """
    doc = document_number.strip()
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            if not force and _events_already_done(cur, doc):
                return {"documentNumber": doc, "status": STATUS_DONE, "alreadyDone": True}

            cur.execute("SELECT status FROM facture_event_queue WHERE documentNumber = %s", (doc,))
            existing = cur.fetchone()
            if existing:
                if existing["status"] in (STATUS_PENDING, STATUS_RUNNING):
                    pass  # ya está en cola o en proceso
                elif existing["status"] == STATUS_DONE and not force:
                    pass
                else:
                    cur.execute("""
                        UPDATE facture_event_queue
                        SET status = %s, attempts = 0, lastError = NULL, nextAttemptAt = NULL,
                            requestedBy = %s, completedAt = NULL
                        WHERE documentNumber = %s
                    """, (STATUS_PENDING, requested_by, doc))
            else:
                cur.execute("""
                    INSERT INTO facture_event_queue (documentNumber, status, requestedBy)
                    VALUES (%s, %s, %s)
                """, (doc, STATUS_PENDING, requested_by))
    return get_status(doc) or {"documentNumber": doc, "status": STATUS_PENDING}


def claim_next() -> Optional[str]:
    """Toma el siguiente trabajo listo para ejecutarse y lo marca EN_PROCESO."""
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT documentNumber FROM facture_event_queue
                WHERE status = %s AND (nextAttemptAt IS NULL OR nextAttemptAt <= NOW())
                ORDER BY createdAt ASC
                LIMIT 1
            """, (STATUS_PENDING,))
            row = cur.fetchone()
            if not row:
                return None
            cur.execute(
                "UPDATE facture_event_queue SET status = %s, attempts = attempts + 1 WHERE documentNumber = %s AND status = %s",
                (STATUS_RUNNING, row["documentNumber"], STATUS_PENDING),
            )
            if cur.rowcount == 0:
                return None
            return row["documentNumber"]


def release_unrun(document_number: str) -> None:
    """Devuelve a la cola un trabajo que no se llegó a ejecutar (p. ej. navegador ocupado)."""
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE facture_event_queue SET status = %s, attempts = GREATEST(attempts - 1, 0) WHERE documentNumber = %s",
                (STATUS_PENDING, document_number),
            )


def mark_done(document_number: str, events: Dict[str, Any]) -> None:
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE facture_event_queue
                SET status = %s, lastError = NULL, eventsJson = %s, completedAt = NOW(), nextAttemptAt = NULL
                WHERE documentNumber = %s
            """, (STATUS_DONE, json.dumps(events, ensure_ascii=False), document_number))


def mark_failed(document_number: str, error: str, events: Optional[Dict[str, Any]] = None) -> str:
    """Registra el fallo. Reprograma si quedan intentos; si no, queda en ERROR."""
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT attempts FROM facture_event_queue WHERE documentNumber = %s", (document_number,))
            row = cur.fetchone() or {"attempts": MAX_ATTEMPTS}
            attempts = int(row.get("attempts") or 0)
            if attempts < MAX_ATTEMPTS:
                new_status = STATUS_PENDING
                next_at = datetime.now() + timedelta(minutes=RETRY_DELAY_MINUTES * attempts)
            else:
                new_status = STATUS_ERROR
                next_at = None
            cur.execute("""
                UPDATE facture_event_queue
                SET status = %s, lastError = %s, eventsJson = %s, nextAttemptAt = %s
                WHERE documentNumber = %s
            """, (new_status, (error or "")[:2000], json.dumps(events or {}, ensure_ascii=False), next_at, document_number))
            return new_status


def has_pending() -> bool:
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) AS c FROM facture_event_queue
                WHERE status = %s AND (nextAttemptAt IS NULL OR nextAttemptAt <= NOW())
            """, (STATUS_PENDING,))
            row = cur.fetchone() or {}
            return int(row.get("c") or 0) > 0
