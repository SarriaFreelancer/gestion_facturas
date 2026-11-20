@echo off
title Gestion de Facturas - Alimentos Enriko
echo =======================================================
echo Iniciando Sistema Gestion de Facturas - Alimentos Enriko
echo =======================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Desarrollos\Gestion de Facturas\.automation\service_manager.ps1"
echo.
echo Sistema verificado exitosamente.
echo Backend: http://localhost:8000
echo Frontend: http://localhost:3000
echo =======================================================
timeout /t 5
