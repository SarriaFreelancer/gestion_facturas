import os, sys, socket; sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import _testdb  # noqa: F401  (base de datos de pruebas)
bad=0
def check(n,c):
    global bad; print(("OK  " if c else "FAIL"), n); bad+= (not c)
from backend.services import ops_alerts as o
sent=[]; o._send=lambda s,m: sent.append(s) or True
o.record_result("k",False,"S","m"); o.record_result("k",False,"S","m"); check("2 fallos no avisan", sent==[])
o.record_result("k",False,"S","m"); check("3er fallo avisa", sent==["S"])
o.record_result("k",False,"S","m"); check("throttle: no repite", sent==["S"])
o.record_result("k2",False,"T","m"); o.record_result("k2",True,"T","m"); o.record_result("k2",False,"T","m"); o.record_result("k2",False,"T","m")
check("éxito reinicia cuenta", "T" not in sent)
import backend.services.facture_service as fs
real=socket.gethostbyname
socket.gethostbyname=lambda h: "1.2.3.4"
a=fs._build_chromium_args(); check("DNS ok: sin IP fija ni ignorar certificado", not any("host-resolver" in x or "ignore-certificate" in x or "disable-web-security" in x for x in a))
def boom(h): raise OSError("no dns")
socket.gethostbyname=boom
a=fs._build_chromium_args(); check("DNS falla: usa IPs de respaldo, valida certificado", any("20.119.128.21" in x for x in a) and not any("ignore-certificate" in x for x in a))
os.environ["FACTURE_IGNORE_CERT_ERRORS"]="1"; socket.gethostbyname=lambda h:"1.2.3.4"
check("opción explícita ignora certificados", "--ignore-certificate-errors" in fs._build_chromium_args())
sys.exit(bad)
