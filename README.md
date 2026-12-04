# Gestión de Facturas — Alimentos Enriko

Sistema interno para gestionar facturas y cotizaciones de proveedores: bandeja de Facture.co con descarga automática, lectura de facturas con IA (Gemini), eventos DIAN (030, 032, 033), aprobaciones por área, presolicitud de compra SAP, portal de proveedores e inventario de TI.

## Tecnologías

| Capa | Tecnología |
| --- | --- |
| Backend | Python 3.13 + FastAPI (puerto 8000) |
| Frontend | Next.js 16 + React 19 + Tailwind 4 (puerto 3000) |
| Base de datos | MySQL 8 (`GESTION_FACTURAS`) |
| Automatización Facture.co | Playwright (Chromium) |
| Lectura de facturas | Google Gemini + pypdf |

## Instalación (Windows, PowerShell)

```powershell
cd "C:\Desarrollos\Gestion de Facturas"
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
Copy-Item .env.example .env   # y completar los valores

# Solo en una instalación nueva: crear la base de datos con el esquema incluido.
# (Las migraciones v6/v7 y la cola de eventos se aplican solas al arrancar el backend.)
mysql -u root -p < GESTION_FACTURAS.sql

cd frontend
npm install
npm run build
```

## Variables de entorno (`.env` en la raíz)

| Variable | Para qué |
| --- | --- |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` | Conexión a MySQL |
| `JWT_SECRET` | Firma de las sesiones. Texto largo y aleatorio: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `FACTURE_USERNAME`, `FACTURE_PASSWORD`, `FACTURE_NIT` | Acceso a Facture.co (también se pueden guardar desde Configuración) |
| `FACTURE_RESPONSIBLE_NAME`, `FACTURE_RESPONSIBLE_LAST_NAME`, `FACTURE_RESPONSIBLE_ID` | Responsable que firma los eventos DIAN |
| `GEMINI_API_KEY` | Lectura de facturas con IA |
| `FACTURE_SYNC_MINUTES`, `FACTURE_FULL_SYNC_MINUTES` | Cada cuántos minutos se revisan las facturas más recientes (5) y la bandeja completa (60) |
| `FACTURE_ALERT_EMAIL`, `FACTURE_ALERT_HOURS` | Correos que reciben avisos si la automatización falla |
| `FACTURE_HOST_RULES`, `FACTURE_IGNORE_CERT_ERRORS` | Solo para redes con problemas de DNS o proxy (normalmente vacías) |

## Ejecución

Todo junto (lo usa el inicio automático del servidor):

```powershell
.\iniciar_sistema.bat
```

`iniciar_sistema.bat` ejecuta `.automation\service_manager.ps1`, que **descarga los cambios nuevos de la rama `main` de GitHub**, instala dependencias si cambiaron y levanta el backend y el frontend.

Manual, en dos ventanas:

```powershell
# Backend: http://localhost:8000 (documentación en /docs)
cd "C:\Desarrollos\Gestion de Facturas"
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000

# Frontend: http://localhost:3000
cd "C:\Desarrollos\Gestion de Facturas\frontend"
npm run start -- -H 0.0.0.0 -p 3000
```

Para desarrollo: `--reload` en el backend y `npm run dev` en el frontend.

## Procesos en segundo plano

Mientras el backend esté corriendo, un hilo (`backend/services/auto_downloader.py`):

1. Ejecuta los eventos DIAN 030 → 032 → 033 de las facturas cuya lectura se aprobó (cola `facture_event_queue`, hasta 3 intentos).
2. Revisa las primeras páginas de Facture.co cada `FACTURE_SYNC_MINUTES` (5) y la bandeja completa cada `FACTURE_FULL_SYNC_MINUTES` (60).
3. Descarga los PDF pendientes (solo descarga, sin eventos).
4. Pre-lee con IA las facturas descargadas.

## Roles

| Rol | Puede |
| --- | --- |
| `superadmin` | Todo |
| `admin` | Todo, excepto usuarios, categorías TI y limpiar la base de datos |
| `aprobador_area` | Consultar y aprobar/rechazar facturas de su área |
| `viewer` | Solo consultar |
| `supplier` | Solo el portal "Radicar Facturas", con sus propias facturas |

## Pruebas

Las pruebas usan una base de datos **de pruebas** (nunca `GESTION_FACTURAS`):

```powershell
mysql -u root -p -e "CREATE DATABASE gf_test"
mysql -u root -p gf_test < tests\schema.sql
$env:TEST_DB_NAME="gf_test"; $env:TEST_DB_USER="root"; $env:TEST_DB_PASSWORD="..."
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\python.exe -m pytest -q tests
```

GitHub Actions (`.github/workflows/ci.yml`) corre estas pruebas y compila el frontend en cada pull request.

## Estructura

```
backend/
  main.py            # App FastAPI, autenticación y permisos
  routers/           # Rutas de la API
  services/          # Facture.co (Playwright), IA, cola DIAN, correo, avisos
  repositories/      # Acceso a MySQL
  utils/             # Seguridad, permisos, carpetas
frontend/            # Next.js (app/, components/, lib/api.ts)
tests/               # Pruebas automáticas
.automation/         # Inicio automático en Windows
```
