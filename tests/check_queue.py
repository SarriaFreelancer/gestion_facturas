import os, sys, time
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import _testdb  # noqa: F401  (base de datos de pruebas)
from backend.services import dian_event_queue as q
from backend.repositories.base_repository import BaseRepository
def sql(s, a=()):
    with BaseRepository.get_connection() as c:
        with c.cursor() as cur:
            cur.execute(s, a); return cur.fetchall()
sql("DROP TABLE IF EXISTS facture_event_queue")
q.ensure_table()
bad = 0
def check(name, cond):
    global bad; print(("OK  " if cond else "FAIL"), name); bad += (not cond)
r = q.enqueue("A1", "ana"); check("encola A1 PENDIENTE", r["status"] == "PENDIENTE")
r = q.enqueue("A1", "ana"); check("no duplica", len(sql("SELECT * FROM facture_event_queue")) == 1)
r = q.enqueue("B2", "ana"); check("B2 ya ACEPTADO no se encola", r.get("alreadyDone") and len(sql("SELECT * FROM facture_event_queue")) == 1)
check("has_pending", q.has_pending())
d = q.claim_next(); check("claim A1", d == "A1" and q.get_status("A1")["status"] == "EN_PROCESO" and q.get_status("A1")["attempts"] == 1)
check("claim vacio mientras corre", q.claim_next() is None)
st = q.mark_failed("A1", "boom", {"030": "NO_ENCONTRADO"}); s1 = q.get_status("A1")
check("fallo 1 -> reprogramado PENDIENTE con espera", st == "PENDIENTE" and s1["nextAttemptAt"] is not None and s1["lastError"] == "boom")
check("no se toma antes de la espera", q.claim_next() is None)
sql("UPDATE facture_event_queue SET nextAttemptAt = NOW() - INTERVAL 1 MINUTE")
q.claim_next(); q.mark_failed("A1", "boom2")
sql("UPDATE facture_event_queue SET nextAttemptAt = NOW() - INTERVAL 1 MINUTE")
q.claim_next(); st = q.mark_failed("A1", "boom3")
check("3 fallos -> ERROR", st == "ERROR" and q.get_status("A1")["attempts"] == 3)
check("ERROR no se toma", q.claim_next() is None)
r = q.enqueue("A1", "ana", force=True); check("reintento manual reinicia", r["status"] == "PENDIENTE" and r["attempts"] == 0)
d = q.claim_next(); q.release_unrun(d); check("release_unrun devuelve sin gastar intento", q.get_status("A1")["status"] == "PENDIENTE" and q.get_status("A1")["attempts"] == 0)
d = q.claim_next(); q.mark_done(d, {"030": "EJECUTADO"}); s2 = q.get_status("A1")
check("completado", s2["status"] == "COMPLETADO" and s2["events"] == {"030": "EJECUTADO"} and s2["completedAt"])
r = q.enqueue("A1", "ana"); check("completado no se re-encola sin force", r["status"] == "COMPLETADO")
sql("UPDATE facture_event_queue SET status='EN_PROCESO'"); q.ensure_table(); check("arranque devuelve EN_PROCESO a PENDIENTE", q.get_status("A1")["status"] == "PENDIENTE")
sys.exit(bad)
