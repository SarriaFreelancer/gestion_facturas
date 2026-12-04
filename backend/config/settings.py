import os
import secrets
from dotenv import load_dotenv

load_dotenv()

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", 3306))
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "GESTION_FACTURAS")

DATABASE_URL = f"mysql+pymysql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

# Secreto para firmar los tokens de sesión. Debe definirse en .env.
# Si falta, se genera uno aleatorio por proceso: el sistema funciona, pero
# todas las sesiones se cierran cada vez que se reinicia el backend.
JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
if not JWT_SECRET:
    print("[settings] AVISO: JWT_SECRET no está definido en .env. Se usará un secreto temporal; "
          "las sesiones se perderán al reiniciar el backend.")
    JWT_SECRET = secrets.token_urlsafe(48)
JWT_ALGORITHM = "HS256"

# Credenciales por defecto de Facture.co (solo se usan si no hay registro en la tabla facture_credentials).
FACTURE_USERNAME = os.getenv("FACTURE_USERNAME", "")
FACTURE_PASSWORD = os.getenv("FACTURE_PASSWORD", "")
FACTURE_NIT = os.getenv("FACTURE_NIT", "")
FACTURE_COMPANY_NAME = os.getenv("FACTURE_COMPANY_NAME", "ALIMENTOS ENRIKO S.A.S")
FACTURE_RESPONSIBLE_NAME = os.getenv("FACTURE_RESPONSIBLE_NAME", "")
FACTURE_RESPONSIBLE_LAST_NAME = os.getenv("FACTURE_RESPONSIBLE_LAST_NAME", "")
FACTURE_RESPONSIBLE_ID = os.getenv("FACTURE_RESPONSIBLE_ID", "")
