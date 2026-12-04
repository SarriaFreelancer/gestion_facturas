import os
import sys, types, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from fastapi import APIRouter, Request
# Stub routers/services that need MySQL/Playwright
inv = APIRouter()
@inv.post("/auth/login")
def login(): return {"ok": "login"}
@inv.post("/users")
def mkuser(): return {"ok": 1}
@inv.post("/invoices")
def mkinv(): return {"ok": 1}
@inv.get("/invoices")
def invoices(request: Request): return {"user": request.state.user.get("username")}
for name, r in [("backend.routers.invoices_router", inv), ("backend.routers.facture_router", APIRouter()), ("backend.routers.internal_invoices_router", APIRouter())]:
    m = types.ModuleType(name); m.router = r; sys.modules[name] = m
dl = types.ModuleType("backend.services.auto_downloader")
class D:
    def start_worker(self): pass
    def stop_worker(self): pass
dl.downloader = D(); sys.modules["backend.services.auto_downloader"] = dl
os.environ["JWT_SECRET"] = "test-secret"
USERS = {"u1": ("Activo","admin"), "u2": ("Inactivo","admin"), "s1": ("Activo","supplier"), "v1": ("Activo","viewer")}
class Cur:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def execute(self, sql, args): self.uid = args[0]
    def fetchone(self): return {"status": USERS[self.uid][0], "role": USERS[self.uid][1], "supplierNit": "900"} if self.uid in USERS else None
class Conn:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def cursor(self): return Cur()
br = types.ModuleType("backend.repositories.base_repository")
class BaseRepository:
    @staticmethod
    def get_connection(): return Conn()
br.BaseRepository = BaseRepository; sys.modules["backend.repositories.base_repository"] = br
from backend.main import app
from backend.utils.security import create_access_token
from fastapi.testclient import TestClient
c = TestClient(app)
tok = create_access_token({"sub": "u1", "username": "ana"})
checks = [
  ("sin token -> 401", c.get("/api/invoices").status_code, 401),
  ("token falso -> 401", c.get("/api/invoices", headers={"Authorization": "Bearer xx"}).status_code, 401),
  ("header ok -> 200", c.get("/api/invoices", headers={"Authorization": f"Bearer {tok}"}).status_code, 200),
  ("query ok -> 200", c.get(f"/api/invoices?token={tok}").status_code, 200),
  ("login publico -> 200", c.post("/api/auth/login").status_code, 200),
  ("uploads sin token -> 401", c.get("/uploads/x.pdf").status_code, 401),
  ("raiz publica -> 200", c.get("/").status_code, 200),
  ("admin no crea usuarios -> 403", c.post("/api/users", headers={"Authorization": f"Bearer {tok}"}).status_code, 403),
  ("superadmin en token pero admin en BD -> 403", c.post("/api/users", headers={"Authorization": "Bearer " + create_access_token({"sub": "u1", "role": "superadmin"})}).status_code, 403),
  ("admin crea factura -> 200", c.post("/api/invoices", headers={"Authorization": f"Bearer {tok}"}).status_code, 200),
  ("proveedor no ve facturas -> 403", c.get("/api/invoices", headers={"Authorization": "Bearer " + create_access_token({"sub": "s1"})}).status_code, 403),
  ("viewer lee -> 200", c.get("/api/invoices", headers={"Authorization": "Bearer " + create_access_token({"sub": "v1"})}).status_code, 200),
  ("viewer no escribe -> 403", c.post("/api/invoices", headers={"Authorization": "Bearer " + create_access_token({"sub": "v1"})}).status_code, 403),
  ("usuario inactivo -> 401", c.get("/api/invoices", headers={"Authorization": "Bearer " + create_access_token({"sub": "u2"})}).status_code, 401),
  ("usuario eliminado -> 401", c.get("/api/invoices", headers={"Authorization": "Bearer " + create_access_token({"sub": "u9"})}).status_code, 401),
]
bad = 0
for n, got, exp in checks:
    print(("OK  " if got == exp else "FAIL"), n, got); bad += got != exp
sys.exit(bad)
