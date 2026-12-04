import os, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import _testdb  # noqa: F401  (base de datos de pruebas)
from backend.services import dian_event_queue as q
from backend.services.auto_downloader import downloader
from backend.services.facture_service import PLAYWRIGHT_SESSION_LOCK
from backend.repositories.base_repository import BaseRepository
def sql(s, a=()):
    with BaseRepository.get_connection() as c:
        with c.cursor() as cur:
            cur.execute(s, a); return cur.fetchall()
sql("DROP TABLE IF EXISTS facture_event_queue"); q.ensure_table()
logs = []
results = {}
calls = []
async def fake_wf(target_doc_number, execute_events, download_pdf, **kw):
    calls.append((target_doc_number, execute_events, download_pdf))
    r = results[target_doc_number]
    if isinstance(r, Exception): raise r
    return r
downloader.service.process_single_invoice_workflow = fake_wf
downloader.service.add_audit_log = lambda **kw: logs.append(kw)
marked = []
downloader.service.mark_dian_events_completed = lambda d: marked.append(d)
results.update({
  "OK1": {"success": True, "dianEvents": {"030": "EJECUTADO", "032": "EJECUTADO", "033": "EJECUTADO"}},
  "NOBTN": {"success": True, "dianEvents": {"030": "NO_ENCONTRADO", "032": "NO_ENCONTRADO", "033": "NO_ENCONTRADO"}},
  "EXC": RuntimeError("login falló"),
  "PART": {"success": True, "dianEvents": {"030": "EJECUTADO", "032": "EJECUTADO", "033": "NO_ENCONTRADO"}},
})
for d in results: q.enqueue(d, "ana")
n = downloader._process_event_queue()
bad = 0
def check(name, cond):
    global bad; print(("OK  " if cond else "FAIL"), name); bad += (not cond)
check("procesó 4", n == 4)
check("siempre execute_events=True y sin descarga", all(c[1] is True and c[2] is False for c in calls))
check("OK1 completado y marcado ACEPTADO", q.get_status("OK1")["status"] == "COMPLETADO" and marked == ["OK1"])
s = q.get_status("PART"); check("parcial -> reintento, falta 033", s["status"] == "PENDIENTE" and "033" in s["lastError"] and s["events"]["030"] == "EJECUTADO")
# segundo intento: solo aparece 033 (030/032 ya registrados) -> completa uniendo intentos
sql("UPDATE facture_event_queue SET nextAttemptAt = NOW() - INTERVAL 1 MINUTE WHERE documentNumber='PART'")
results["PART"] = {"success": True, "dianEvents": {"030": "NO_ENCONTRADO", "032": "NO_ENCONTRADO", "033": "EJECUTADO"}}
sql("UPDATE facture_event_queue SET nextAttemptAt = NOW() + INTERVAL 1 HOUR WHERE documentNumber IN ('NOBTN','EXC')")
downloader._process_event_queue()
check("parcial + resto en 2º intento -> completado", q.get_status("PART")["status"] == "COMPLETADO" and "PART" in marked)
sql("UPDATE facture_event_queue SET nextAttemptAt = NULL WHERE documentNumber IN ('NOBTN','EXC')")
s = q.get_status("NOBTN"); check("sin botones -> reintento", s["status"] == "PENDIENTE" and "botón" in s["lastError"])
s = q.get_status("EXC"); check("excepción -> reintento con error", s["status"] == "PENDIENTE" and "login" in s["lastError"])
check("lock liberado", PLAYWRIGHT_SESSION_LOCK.acquire(blocking=False)); PLAYWRIGHT_SESSION_LOCK.release()
PLAYWRIGHT_SESSION_LOCK.acquire()
q.enqueue("OK2", "ana"); results["OK2"] = results["OK1"]
import backend.services.auto_downloader as ad
orig = PLAYWRIGHT_SESSION_LOCK.acquire
class L:
    def acquire(self, timeout=-1, blocking=True): return False
    def release(self): pass
ad.PLAYWRIGHT_SESSION_LOCK = L()
downloader._process_event_queue()
check("navegador ocupado -> vuelve a cola sin gastar intento", q.get_status("OK2")["status"] == "PENDIENTE" and q.get_status("OK2")["attempts"] == 0)
PLAYWRIGHT_SESSION_LOCK.release()
st = downloader.get_status() if sql("SHOW TABLES LIKE 'facture_inbox_documents'") else {}
check("status muestra cola", st.get("dianEventsPending", 0) >= 1)
sys.exit(bad)
