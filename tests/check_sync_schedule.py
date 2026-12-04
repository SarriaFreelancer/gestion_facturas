"""La sincronización automática lee lo más reciente cada pocos minutos y la bandeja completa cada hora."""
import os, sys, time
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import _testdb  # noqa: F401  (el pool de BD se crea al importar el repositorio)
import backend.services.auto_downloader as ad
from backend.services.auto_downloader import downloader

calls = []
async def fake_sync(max_pages_per_folder=None):
    calls.append(max_pages_per_folder)
    return {"success": True}
downloader.service.live_sync_inbox = fake_sync
ad.ops_alerts.record_result = lambda *a, **k: None

bad = 0
def check(name, cond):
    global bad; print(("OK  " if cond else "FAIL"), name); bad += (not cond)

downloader.last_sync_ts = 0.0; downloader.last_full_sync_ts = 0.0
downloader._sync_inbox_if_due()
check("primera vez -> completa", calls == [None])
downloader._sync_inbox_if_due()
check("antes del intervalo no repite", calls == [None])
downloader.last_sync_ts = time.time() - ad.SYNC_INTERVAL_MINUTES * 60 - 1
downloader._sync_inbox_if_due()
check("a los pocos minutos -> rápida", calls[-1] == ad.QUICK_SYNC_PAGES)
check("intervalo por defecto 5 min", ad.SYNC_INTERVAL_MINUTES == 5)
downloader.last_sync_ts = 0.0; downloader.last_full_sync_ts = time.time() - ad.FULL_SYNC_INTERVAL_MINUTES * 60 - 1
downloader._sync_inbox_if_due()
check("pasada la hora -> completa", calls[-1] is None)
check("candado liberado", ad.PLAYWRIGHT_SESSION_LOCK.acquire(blocking=False)); ad.PLAYWRIGHT_SESSION_LOCK.release()
sys.exit(bad)
