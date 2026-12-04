import sys
import io
import asyncio

if sys.platform == 'win32':
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    except Exception:
        pass
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass

import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from backend.routers.invoices_router import router as invoices_router
from backend.routers.facture_router import router as facture_router
from backend.routers.internal_invoices_router import router as internal_invoices_router

app = FastAPI(
    title="Alimentos Enriko - Facturas & Cotizaciones API",
    version="2.0.0",
    description="Backend FastAPI Service-Repository Pattern con persistencia en MySQL"
)

from fastapi import Request
from fastapi.responses import JSONResponse
from backend.utils.security import decode_access_token

# Rutas que se pueden usar sin sesión iniciada.
PUBLIC_API_PATHS = {
    "/api/auth/login",
    "/api/auth/verify",
    "/api/auth/logout",
}

import time as _time
from starlette.concurrency import run_in_threadpool

# Caché corta del estado de cada usuario para no consultar MySQL en cada petición.
_USER_STATUS_TTL_SECONDS = 60
_user_status_cache = {}

def _fetch_user_active(user_id: str) -> bool:
    from backend.repositories.base_repository import BaseRepository
    with BaseRepository.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
    return bool(row) and row.get("status") == "Activo"

async def _is_user_active_async(user_id: str) -> bool:
    now = _time.monotonic()
    cached = _user_status_cache.get(user_id)
    if cached and now - cached[1] < _USER_STATUS_TTL_SECONDS:
        return cached[0]
    try:
        active = await run_in_threadpool(_fetch_user_active, user_id)
    except Exception as e:
        # Si la BD no responde, no bloquear a todos los usuarios: se confía en el token.
        print(f"[auth] No se pudo verificar el estado del usuario {user_id}: {e}")
        return True
    _user_status_cache[user_id] = (active, now)
    return active

@app.middleware("http")
async def require_authentication(request: Request, call_next):
    """
    Exige un token JWT válido en todas las rutas /api/* y /uploads/*,
    excepto las de inicio de sesión. El token se acepta en la cabecera
    'Authorization: Bearer <token>' o, para enlaces directos a PDF/Excel
    (iframes, pestañas nuevas), en el parámetro de consulta '?token='.
    """
    path = request.url.path.rstrip("/") or "/"
    protected = path.startswith("/api/") or path.startswith("/uploads/")
    if request.method == "OPTIONS" or not protected or path in PUBLIC_API_PATHS:
        return await call_next(request)

    token = None
    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.startswith("Bearer "):
        token = auth_hdr[len("Bearer "):].strip()
    if not token:
        token = request.query_params.get("token")

    payload = decode_access_token(token) if token else None
    if not payload or not payload.get("sub"):
        return JSONResponse(status_code=401, content={"detail": "Sesión requerida o expirada. Inicia sesión nuevamente."})

    if not await _is_user_active_async(payload.get("sub")):
        return JSONResponse(status_code=401, content={"detail": "Usuario inactivo o eliminado. Inicia sesión nuevamente."})

    request.state.user = payload
    return await call_next(request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

uploads_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "uploads"))
os.makedirs(uploads_dir, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")

app.include_router(invoices_router, prefix="/api")
app.include_router(facture_router, prefix="/api")
app.include_router(internal_invoices_router, prefix="/api")

from backend.services.auto_downloader import downloader

@app.on_event("startup")
def startup_db_migrations():
    try:
        from backend.migrate_v6 import run_migration
        run_migration()
    except Exception as e:
        print(f"Aviso en migración v6: {e}")
    try:
        from backend.migrate_v7 import run_migration as run_migration_v7
        run_migration_v7()
    except Exception as e:
        print(f"Aviso en migración v7: {e}")
    try:
        from backend.services.dian_event_queue import ensure_table as ensure_dian_queue_table
        ensure_dian_queue_table()
    except Exception as e:
        print(f"Aviso creando cola de eventos DIAN: {e}")
    try:
        downloader.start_worker()
    except Exception as e:
        print(f"Aviso iniciando auto_downloader: {e}")

@app.on_event("shutdown")
def shutdown_worker():
    try:
        downloader.stop_worker()
    except Exception:
        pass

@app.get("/")
def root():
    return {
        "system": "Alimentos Enriko API",
        "version": "2.0.0",
        "status": "online",
        "docs": "/docs"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=True)
