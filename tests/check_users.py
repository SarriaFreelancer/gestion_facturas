import os, sys; sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import _testdb  # noqa: F401  (base de datos de pruebas)
from backend.repositories.user_repository import UserRepositoryMixin
from backend.repositories.base_repository import BaseRepository
class R(UserRepositoryMixin, BaseRepository): pass
r = R(); bad = 0
def check(n, c):
    global bad; print(("OK  " if c else "FAIL"), n); bad += (not c)
d = {"id": "n1", "username": "nuevo", "name": "N", "email": "", "password": "", "role": "viewer", "area": "General", "status": "Activo"}
r.save_user(d); tmp = d["_temporaryPassword"]
check("nuevo sin contraseña -> temporal aleatoria", tmp and tmp != "123456" and len(tmp) >= 10)
check("login con temporal", r.authenticate_user("nuevo", tmp) is not None)
check("123456 ya no sirve", r.authenticate_user("nuevo", "123456") is None)
d2 = dict(d, name="N2"); d2.pop("_temporaryPassword"); r.save_user(d2)
check("editar sin contraseña no genera temporal ni la cambia", d2["_temporaryPassword"] is None and r.authenticate_user("nuevo", tmp) is not None)
d3 = dict(d, password="ClaveNueva123"); r.save_user(d3)
check("con contraseña explícita no hay temporal", d3["_temporaryPassword"] is None and r.authenticate_user("nuevo", "ClaveNueva123") is not None)
d4 = {k: v for k, v in d2.items() if k != "_temporaryPassword"}; r.save_user(d4)
check("guardar sin cambios no muestra temporal falsa", d4["_temporaryPassword"] is None)
sys.exit(bad)
