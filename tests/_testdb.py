"""
Configura una base de datos de PRUEBAS. Estas pruebas borran y crean tablas,
así que nunca deben apuntar a la base real GESTION_FACTURAS.
Variables: TEST_DB_HOST, TEST_DB_PORT, TEST_DB_USER, TEST_DB_PASSWORD, TEST_DB_NAME.
"""
import os
import sys

name = os.getenv("TEST_DB_NAME", "gf_test")
if name.upper() == "GESTION_FACTURAS":
    sys.exit("Las pruebas no se pueden ejecutar contra la base real GESTION_FACTURAS.")

os.environ.update(
    DB_HOST=os.getenv("TEST_DB_HOST", "127.0.0.1"),
    DB_PORT=os.getenv("TEST_DB_PORT", "3306"),
    DB_USER=os.getenv("TEST_DB_USER", "root"),
    DB_PASSWORD=os.getenv("TEST_DB_PASSWORD", "root"),
    DB_NAME=name,
    JWT_SECRET="test-secret",
)
