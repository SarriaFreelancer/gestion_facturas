import os, sys; sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from backend.utils.permissions import is_allowed as a
cases = [
 ("superadmin","POST","/api/users",True), ("admin","POST","/api/users",False), ("admin","DELETE","/api/users/x",False),
 ("admin","POST","/api/auth/register",False), ("admin","POST","/api/clean-database",False),
 ("admin","POST","/api/facture/credentials",True), ("admin","POST","/api/facture/approve-ai-reading",True),
 ("admin","POST","/api/invoices",True), ("admin","GET","/api/users",True),
 ("aprobador_area","GET","/api/invoices/area-approval",True), ("aprobador_area","POST","/api/invoices/area-approval/approve",True),
 ("aprobador_area","POST","/api/invoices/area-approval/reject",True), ("aprobador_area","POST","/api/invoices/abc/presolicitud",True),
 ("aprobador_area","POST","/api/facture/credentials",False), ("aprobador_area","DELETE","/api/invoices/x",False),
 ("viewer","GET","/api/invoices",True), ("viewer","POST","/api/invoices/area-approval/approve",False),
 ("supplier","GET","/api/internal-invoices",True), ("supplier","POST","/api/internal-invoices/upload-and-analyze",True),
 ("supplier","GET","/api/internal-invoices/pdf/FE1",True), ("supplier","POST","/api/internal-invoices",True),
 ("supplier","DELETE","/api/internal-invoices/x",False), ("supplier","POST","/api/internal-invoices/x/event",False),
 ("supplier","POST","/api/internal-invoices/import-to-invoices",False),
 ("supplier","GET","/api/invoices",False), ("supplier","GET","/api/users",False), ("supplier","GET","/uploads/a.pdf",False),
 ("supplier","GET","/api/system/date-status",True), (None,"GET","/api/invoices",True), (None,"POST","/api/invoices",False),
]
bad=0
for r,m,p,exp in cases:
    got=a(r,m,p)
    if got!=exp: print("FAIL",r,m,p,got); bad+=1
print(f"{len(cases)-bad}/{len(cases)} OK"); sys.exit(bad)
