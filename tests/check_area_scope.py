"""Un aprobador_area solo ve y aprueba facturas de sus áreas (según la BD)."""
import os, sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testdb  # noqa: F401  (el pool de BD se crea al importar el repositorio)
from fastapi import FastAPI, Request, HTTPException
from fastapi.testclient import TestClient
import backend.routers.invoices_router as ir

INVOICES = [{"id": "A1", "area": "Compras"}, {"id": "B1", "area": "Sistemas"}]
calls = {}
class FakeRepo:
    def fetch_user_by_id(self, uid):
        return {"id": uid, "authorizedAreas": ["Compras"]} if uid == "ap1" else None
    def fetch_invoices_for_area_approval(self, area=None, status=None, user_role=None, authorized_areas=None):
        calls["list"] = (user_role, authorized_areas)
        if user_role == "aprobador_area":
            return [i for i in INVOICES if i["area"] in (authorized_areas or [])]
        return INVOICES
    def approve_invoices_by_area(self, ids, name):
        calls["approve"] = ids; return {"success": True, "count": len(ids)}
    def reject_invoices_by_area(self, ids, name, reason=""):
        calls["reject"] = ids; return {"success": True, "count": len(ids)}
ir.repo = FakeRepo()

app = FastAPI()
CURRENT = {}
@app.middleware("http")
async def fake_auth(request: Request, call_next):
    request.state.user = dict(CURRENT)
    return await call_next(request)
app.include_router(ir.router, prefix="/api")
c = TestClient(app)

bad = 0
def check(name, got, exp):
    global bad
    ok = got == exp
    bad += 0 if ok else 1
    print(("OK  " if ok else "FAIL"), name, got)

CURRENT.update(sub="ap1", role="aprobador_area")
r = c.get("/api/invoices/area-approval?userRole=admin&authorizedAreas=Sistemas")
check("aprobador ignora parámetros de URL", [i["id"] for i in r.json()], ["A1"])
check("aprobador usa áreas de la BD", calls["list"], ("aprobador_area", ["Compras"]))
check("aprobar otra área -> 403", c.post("/api/invoices/area-approval/approve", json={"invoiceIds": ["B1"]}).status_code, 403)
check("rechazar otra área -> 403", c.post("/api/invoices/area-approval/reject", json={"invoiceIds": ["A1", "B1"]}).status_code, 403)
calls.pop("approve", None)
check("aprobar su área -> 200", c.post("/api/invoices/area-approval/approve", json={"invoiceIds": ["A1"]}).status_code, 200)
check("aprobó solo A1", calls.get("approve"), ["A1"])

CURRENT.clear(); CURRENT.update(sub="ad1", role="admin")
check("admin aprueba cualquiera -> 200", c.post("/api/invoices/area-approval/approve", json={"invoiceIds": ["B1"]}).status_code, 200)
r = c.get("/api/invoices/area-approval")
check("admin ve todo", len(r.json()), 2)
sys.exit(bad)
