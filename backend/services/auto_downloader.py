import asyncio
import os
import time
import threading
from typing import Dict, Any
from datetime import datetime
from backend.services.facture_service import (
    FactureService,
    UPLOADS_DIR,
    PLAYWRIGHT_SESSION_LOCK,
    has_active_user_playwright_op,
)
from backend.services import dian_event_queue
from backend.services import ops_alerts

# Cada cuántos minutos se sincroniza la bandeja de Facture.co para traer facturas nuevas.
SYNC_INTERVAL_MINUTES = max(5, int(os.getenv("FACTURE_SYNC_MINUTES", "15") or 15))

class FactureAutoDownloader:
    """
    Servicio en segundo plano para Facture.co, activo mientras el backend esté corriendo:
    1. Ejecuta los eventos DIAN (030, 032, 033) de las facturas cuya lectura se aprobó (cola).
    2. Sincroniza la bandeja cada FACTURE_SYNC_MINUTES para traer facturas nuevas.
    3. Descarga los PDF pendientes (solo descarga: aquí nunca se ejecutan eventos).
    4. Pre-lee con IA las facturas descargadas.
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(FactureAutoDownloader, cls).__new__(cls)
            cls._instance.service = FactureService()
            cls._instance.is_running = False
            cls._instance.is_paused = False
            cls._instance.last_run = None
            cls._instance.last_status = "Inactivo"
            cls._instance.last_downloaded = 0
            cls._instance.total_downloaded_session = 0
            cls._instance.thread = None
            cls._instance.stop_event = threading.Event()
            cls._instance.wake_event = threading.Event()
            cls._instance.last_sync_ts = 0.0
            cls._instance.last_sync_at = None
        return cls._instance

    def wake(self):
        """Despierta el hilo para que procese de inmediato (p. ej. al aprobar una factura)."""
        self.wake_event.set()

    def _sleep(self, seconds: int):
        self.wake_event.wait(timeout=seconds)
        self.wake_event.clear()

    def _run_async(self, coro_fn, *args, **kwargs):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro_fn(*args, **kwargs))
        finally:
            loop.close()

    def _process_event_queue(self, max_jobs: int = 5) -> int:
        """Ejecuta los eventos DIAN de las facturas aprobadas que están en cola."""
        processed = 0
        while processed < max_jobs and not self.stop_event.is_set():
            if has_active_user_playwright_op():
                break
            doc_num = dian_event_queue.claim_next()
            if not doc_num:
                break
            if not PLAYWRIGHT_SESSION_LOCK.acquire(timeout=120):
                dian_event_queue.release_unrun(doc_num)
                break
            self.last_status = f"Ejecutando eventos DIAN (030, 032, 033) para {doc_num}..."
            try:
                res = self._run_async(
                    self.service.process_single_invoice_workflow,
                    target_doc_number=doc_num,
                    execute_events=True,
                    download_pdf=False,
                )
            except Exception as e:
                res = {"success": False, "error": str(e) or repr(e)}
            finally:
                try:
                    PLAYWRIGHT_SESSION_LOCK.release()
                except RuntimeError:
                    pass

            # Unir con lo ejecutado en intentos anteriores: un evento cuenta si se ejecutó en cualquier intento.
            prev = (dian_event_queue.get_status(doc_num) or {}).get("events") or {}
            new_events = res.get("dianEvents") or {}
            events = {
                code: ("EJECUTADO" if "EJECUTADO" in (prev.get(code), new_events.get(code)) else (new_events.get(code) or prev.get(code) or "NO_ENCONTRADO"))
                for code in dian_event_queue.EVENT_CODES
            }
            missing = [code for code in dian_event_queue.EVENT_CODES if events[code] != "EJECUTADO"]
            if res.get("success") and not missing:
                dian_event_queue.mark_done(doc_num, events)
                ops_alerts.record_result("facture-event-buttons", True, "", "")
                self.service.mark_dian_events_completed(doc_num)
                self.service.add_audit_log(
                    action_type="DIAN_QUEUE_DONE",
                    status="SUCCESS",
                    message=f"Eventos DIAN ejecutados automáticamente tras aprobar la lectura: {events}",
                    doc_number=doc_num,
                )
            else:
                if res.get("success"):
                    err = (f"No se encontró en Facture.co el botón de: {', '.join(missing)}. "
                           "Puede que ese evento ya esté registrado; revísalo en el portal.")
                else:
                    err = res.get("error") or "Error desconocido ejecutando los eventos."
                new_status = dian_event_queue.mark_failed(doc_num, err, events)
                if new_status == dian_event_queue.STATUS_ERROR:
                    ops_alerts.alert(
                        f"dian-error-{doc_num}",
                        f"No se pudieron completar los eventos DIAN de la factura {doc_num}",
                        f"Se intentó {dian_event_queue.MAX_ATTEMPTS} veces. Último error: {err} "
                        "Revisa la factura en Facture.co y usa 'Reintentar' en la app.",
                    )
                if res.get("success") and new_events and "EJECUTADO" not in new_events.values():
                    ops_alerts.record_result(
                        "facture-event-buttons", False,
                        "Facture.co no muestra los botones de eventos",
                        "El robot abrió facturas pero no encontró los botones de Acuse, Recibo ni Aceptación. "
                        "Es posible que Facture haya cambiado su pantalla.",
                    )
                self.service.add_audit_log(
                    action_type="DIAN_QUEUE_ERROR",
                    status="ERROR" if new_status == dian_event_queue.STATUS_ERROR else "WARNING",
                    message=f"Eventos DIAN no completados ({new_status}): {err}",
                    doc_number=doc_num,
                )
            processed += 1
        return processed

    def _sync_inbox_if_due(self) -> None:
        """Sincroniza la bandeja de Facture.co cada SYNC_INTERVAL_MINUTES."""
        if time.time() - self.last_sync_ts < SYNC_INTERVAL_MINUTES * 60:
            return
        if has_active_user_playwright_op() or not PLAYWRIGHT_SESSION_LOCK.acquire(blocking=False):
            return
        self.last_status = "Sincronizando bandeja de Facture.co para traer facturas nuevas..."
        ok, detail = False, ""
        try:
            res = self._run_async(self.service.live_sync_inbox) or {}
            ok = bool(res.get("success", True)) or bool(res.get("alreadyRunning"))
            detail = str(res.get("error") or res.get("message") or "")
            self.last_sync_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        except Exception as e:
            detail = str(e)
            print(f"[AutoDownloader] Error sincronizando bandeja: {e}")
        finally:
            self.last_sync_ts = time.time()
            try:
                PLAYWRIGHT_SESSION_LOCK.release()
            except RuntimeError:
                pass
        ops_alerts.record_result(
            "facture-sync", ok,
            "La sincronización con Facture.co está fallando",
            f"No se pudieron traer facturas nuevas de Facture.co. Detalle: {detail or 'sin detalle'}",
        )

    def get_status(self) -> Dict[str, Any]:
        with self.service.repo.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) as total, SUM(pdfDownloaded) as downloaded FROM facture_inbox_documents")
                row = cur.fetchone() or {"total": 0, "downloaded": 0}
                total = int(row.get("total") or 0)
                downloaded = int(row.get("downloaded") or 0)
                pending = max(0, total - downloaded)
                events_pending = 0
                events_error = 0
                try:
                    cur.execute("SELECT status, COUNT(*) AS c FROM facture_event_queue GROUP BY status")
                    for r in cur.fetchall():
                        if r["status"] in (dian_event_queue.STATUS_PENDING, dian_event_queue.STATUS_RUNNING):
                            events_pending += int(r["c"])
                        elif r["status"] == dian_event_queue.STATUS_ERROR:
                            events_error += int(r["c"])
                except Exception:
                    pass

        return {
            "isRunning": self.is_running,
            "isPaused": self.is_paused,
            "lastRun": self.last_run,
            "lastStatus": self.last_status,
            "pendingCount": pending,
            "downloadedCount": downloaded,
            "totalCount": total,
            "sessionDownloaded": self.total_downloaded_session,
            "lastSyncAt": self.last_sync_at,
            "syncIntervalMinutes": SYNC_INTERVAL_MINUTES,
            "dianEventsPending": events_pending,
            "dianEventsError": events_error
        }

    def start_worker(self):
        if self.is_running:
            return
        self.is_running = True
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        print("[AutoDownloader] Servicio de descarga automática iniciado en segundo plano.")

    def stop_worker(self):
        self.stop_event.set()
        self.wake_event.set()
        self.is_running = False
        print("[AutoDownloader] Servicio de descarga automática detenido.")

    def _run_loop(self):
        """Bucle en hilo dedicado con ProactorEventLoop de Windows."""
        import sys
        if sys.platform == 'win32':
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

        # Pequeña espera inicial para permitir que FastAPI y la BD inicien completamente
        time.sleep(10)

        # Si el backend se cerró en medio de una sincronización, liberar la marca para no bloquear descargas.
        try:
            with self.service.repo.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE facture_credentials SET isSyncing = 0 WHERE id = 'default'")
        except Exception as e:
            print(f"[AutoDownloader] Aviso reiniciando isSyncing: {e}")

        # 1. Sincronizar PDFs ya existentes en disco
        try:
            self.service.sync_local_pdfs_with_db()
        except Exception as e:
            print(f"[AutoDownloader] Error en sincronización inicial de PDFs locales: {e}")

        while not self.stop_event.is_set():
            try:
                # 0. Prioridad: eventos DIAN de facturas aprobadas
                try:
                    self._process_event_queue()
                except Exception as q_err:
                    print(f"[AutoDownloader] Error en cola de eventos DIAN: {q_err}")

                # 0.1 Traer facturas nuevas de Facture.co periódicamente
                if not self.is_paused:
                    self._sync_inbox_if_due()

                # Comprobar si hay facturas pendientes de descarga por carpeta
                with self.service.repo.get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""
                            SELECT folderType, COUNT(*) as cnt 
                            FROM facture_inbox_documents 
                            WHERE pdfDownloaded = 0 
                            GROUP BY folderType 
                            ORDER BY cnt DESC
                        """)
                        pending_folders = cur.fetchall()
                        cur.execute("SELECT COUNT(*) as pending FROM facture_inbox_documents WHERE pdfDownloaded = 0")
                        row = cur.fetchone()
                        pending = int(row["pending"] if row else 0)

                target_folder = "Recibidos"
                if pending_folders:
                    target_folder = pending_folders[0].get("folderType") or "Recibidos"

                # Comprobar si hay sincronización manual de Facture en curso
                creds = self.service.get_credentials()
                is_syncing = int(creds.get("isSyncing") or 0)

                if pending > 0 and not is_syncing and not self.is_paused:
                    self.last_status = f"Descargando lote de facturas de '{target_folder}' (Pendientes totales: {pending})..."
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        # Descargar un lote de hasta 30 documentos de la carpeta que tiene pendientes
                        res = loop.run_until_complete(
                            self.service.batch_download_inbox_pdfs(max_docs=30, folder=target_folder)
                        )
                        if not res.get("deferred"):
                            # Cuenta como fallo si Facture no abrió, o si ninguna factura del lote
                            # se pudo descargar aunque la sesión sí abrió.
                            download_ok = bool(res.get("success")) and not (
                                res.get("errors") and not res.get("downloaded")
                            )
                            ops_alerts.record_result(
                                "facture-download", download_ok,
                                "La descarga de facturas desde Facture.co está fallando",
                                f"Detalle: {res.get('error') or (res.get('errors') or ['sin detalle'])[0]}",
                            )
                        dl = res.get("downloaded", 0)
                        self.last_downloaded = dl
                        self.total_downloaded_session += dl
                        self.last_run = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self.last_status = f"Lote completado: {dl} descargados de '{target_folder}'. Pendientes: {max(0, pending - dl)}."
                        print(f"[AutoDownloader] Lote procesado: {dl} facturas descargadas de '{target_folder}'.")
                    finally:
                        loop.close()

                # Pre-lectura inteligente y validación de consenso multi-lectura (mínimo 2 veces) en segundo plano
                with self.service.repo.get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""
                            SELECT documentNumber FROM facture_inbox_documents 
                            WHERE pdfDownloaded = 1 
                              AND (consensusConfirmed = 0 OR consensusConfirmed IS NULL OR itemsJson IS NULL OR itemsJson = '[]')
                            ORDER BY emissionDate DESC
                            LIMIT 5
                        """)
                        unparsed_docs = [r["documentNumber"] for r in cur.fetchall()]

                if unparsed_docs and not is_syncing and not self.is_paused:
                    self.last_status = f"Pre-leyendo y validando con IA (doble pasada) {len(unparsed_docs)} facturas..."
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        for doc_num in unparsed_docs:
                            if self.stop_event.is_set():
                                break
                            try:
                                loop.run_until_complete(
                                    self.service.inspect_and_analyze_invoice(doc_num, force_download=False, force_reanalysis=True)
                                )
                            except Exception as parse_err:
                                print(f"[AutoDownloader] Error en lectura IA 2x de {doc_num}: {parse_err}")
                    finally:
                        loop.close()

                # Chequeo periódico de alertas de fechas estimadas y seguimiento a Jefes
                try:
                    from backend.services.invoice_alert_service import alert_service
                    alert_service.check_and_dispatch_alerts()
                except Exception as alert_err:
                    pass

                if pending > 0:
                    # Esperar brevemente (10s) entre lotes para avanzar rápido en segundo plano
                    self._sleep(10)
                else:
                    self.last_status = "Al día (todos los PDFs descargados y pre-lecturas con consenso al 100%)."
                    # Esperar hasta 60 s antes del siguiente escaneo (o menos si se aprueba una factura)
                    self._sleep(60)

            except Exception as loop_err:
                self.last_status = f"Aviso en bucle de descarga: {str(loop_err)}"
                print(f"[AutoDownloader] Excepción: {loop_err}")
                time.sleep(30)

        self.is_running = False

downloader = FactureAutoDownloader()
