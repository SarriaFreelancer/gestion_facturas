# ==============================================================================
# Gestión de Facturas - Auto-Sync (main) & Auto-Start Watchdog
# ==============================================================================
$ErrorActionPreference = "Continue"

$RepoDir      = "C:\Desarrollos\Gestion de Facturas"
$FrontendDir  = Join-Path $RepoDir "frontend"
$AutoDir      = Join-Path $RepoDir ".automation"
$LogDir       = Join-Path $AutoDir "logs"
$LogFile      = Join-Path $LogDir "service_manager.log"

$GitExe       = "C:\Program Files\Git\cmd\git.exe"
$NodeDir      = "C:\Program Files\nodejs"
$NpmCmd       = Join-Path $NodeDir "npm.cmd"
$NodeExe      = Join-Path $NodeDir "node.exe"
$PythonExe    = Join-Path $RepoDir ".venv\Scripts\python.exe"

$env:PATH = "$NodeDir;C:\Program Files\Git\cmd;C:\Users\Administrador\AppData\Roaming\npm;C:\Users\Administrador\AppData\Local\Python\bin;$env:PATH"

if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

function Write-Log {
    param([string]$Message)
    $stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    $line = "[$stamp] $Message"
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    # Rotar log si supera 5 MB
    if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt 5MB)) {
        Move-Item -Path $LogFile -Destination "$LogFile.old" -Force -ErrorAction SilentlyContinue
    }
}

# Evitar ejecuciones simultáneas con un Mutex de sistema
$mutexName = "Global\GestionFacturasServiceManagerMutex"
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, $mutexName, [ref]$createdNew)
if (-not $createdNew) {
    exit 0
}

try {
    Set-Location $RepoDir

    # 1. Asegurar que exista .env
    if (-not (Test-Path (Join-Path $RepoDir ".env")) -and (Test-Path (Join-Path $RepoDir ".env.example"))) {
        Copy-Item (Join-Path $RepoDir ".env.example") (Join-Path $RepoDir ".env")
        Write-Log "Archivo .env creado a partir de .env.example"
    }

    # Función auxiliar para detener procesos por puerto TCP
    function Stop-PortProcess {
        param([int]$Port, [string]$ServiceName)
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($conns) {
            $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique
            foreach ($procId in $pids) {
                if ($procId -gt 4) {
                    Write-Log "Deteniendo $ServiceName (PID $procId en puerto $Port) para aplicar actualización..."
                    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
                }
            }
            Start-Sleep -Seconds 2
        }
    }

    # 2. Verificar cambios en la rama 'main' de GitHub (solo fast-forward seguro si no hay commits locales pendientes)
    $updated = $false
    if (Test-Path $GitExe) {
        & $GitExe fetch origin main --quiet 2>$null
        if ($LASTEXITCODE -eq 0) {
            $counts = (& $GitExe rev-list --left-right --count HEAD...origin/main 2>$null)
            $ahead = 0
            $behind = 0
            if ($counts) {
                $parts = $counts.Trim() -split '\s+'
                if ($parts.Length -ge 2) {
                    $ahead  = [int]$parts[0]
                    $behind = [int]$parts[1]
                }
            }

            if ($ahead -gt 0) {
                Write-Log "Aviso: Hay $ahead commit(s) local(es) pendientes por subir a GitHub. Omitiendo pull automático para proteger el código local."
            } elseif ($behind -gt 0) {
                $localHash  = (& $GitExe rev-parse HEAD 2>$null).Trim()
                $remoteHash = (& $GitExe rev-parse origin/main 2>$null).Trim()
                Write-Log "Nuevas actualizaciones en GitHub ($behind commits pendientes). Descargando ($localHash -> $remoteHash)..."
                $changedFiles = & $GitExe diff --name-only HEAD origin/main 2>$null

                & $GitExe pull --ff-only origin main 2>&1 | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    Write-Log "Repositorio actualizado exitosamente a $remoteHash."
                    $updated = $true

                    # Si cambió frontend/package.json, instalar nuevas dependencias
                    if ($changedFiles -match "frontend/package\.json") {
                        Write-Log "Detectados cambios en frontend/package.json. Ejecutando npm install..."
                        Push-Location $FrontendDir
                        & $NpmCmd install 2>&1 | Out-File -FilePath (Join-Path $LogDir "npm_install.log") -Encoding UTF8
                        Pop-Location
                    }

                    # Si cambió requirements.txt (en caso de existir), instalar dependencias Python
                    if (($changedFiles -match "requirements\.txt") -and (Test-Path (Join-Path $RepoDir "requirements.txt"))) {
                        Write-Log "Detectados cambios en requirements.txt. Actualizando paquetes Python..."
                        & $PythonExe -m pip install -r (Join-Path $RepoDir "requirements.txt") 2>&1 | Out-File -FilePath (Join-Path $LogDir "pip_install.log") -Encoding UTF8
                    }

                    # Si cambió el código del frontend, recompilarlo: "next start" sirve la
                    # compilación de .next, y sin recompilar seguiría mostrando la versión anterior.
                    # Si la compilación falla se restaura la anterior y el frontend no se reinicia.
                    $restartFrontend = $true
                    if ($changedFiles -match "^frontend/") {
                        Write-Log "Detectados cambios en el frontend. Recompilando (npm run build)..."
                        $buildDir  = Join-Path $FrontendDir ".next"
                        $backupDir = Join-Path $FrontendDir ".next_prev"
                        if (Test-Path $backupDir) { Remove-Item $backupDir -Recurse -Force -ErrorAction SilentlyContinue }
                        if (Test-Path $buildDir) { Copy-Item $buildDir $backupDir -Recurse -Force }
                        Push-Location $FrontendDir
                        & $NpmCmd run build 2>&1 | Out-File -FilePath (Join-Path $LogDir "npm_build.log") -Encoding UTF8
                        $buildExit = $LASTEXITCODE
                        Pop-Location
                        if ($buildExit -eq 0) {
                            Write-Log "Frontend recompilado correctamente."
                            if (Test-Path $backupDir) { Remove-Item $backupDir -Recurse -Force -ErrorAction SilentlyContinue }
                        } else {
                            Write-Log "AVISO: Falló la compilación del frontend (ver npm_build.log). Se restaura la compilación anterior y el frontend sigue con ella."
                            if (Test-Path $backupDir) {
                                if (Test-Path $buildDir) { Remove-Item $buildDir -Recurse -Force -ErrorAction SilentlyContinue }
                                Rename-Item $backupDir ".next"
                            }
                            $restartFrontend = $false
                        }
                    }

                    # Reiniciar servicios para cargar los nuevos cambios
                    Stop-PortProcess -Port 8000 -ServiceName "Backend FastAPI"
                    if ($restartFrontend) {
                        Stop-PortProcess -Port 3000 -ServiceName "Frontend Next.js"
                    }
                } else {
                    Write-Log "Aviso: No se pudo hacer pull --ff-only automáticamente. Se mantiene la versión actual para proteger la estabilidad."
                }
            }
        }
    }

    # 3. Verificar y arrancar Backend (FastAPI - Puerto 8000)
    $backendListening = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if (-not $backendListening) {
        $dbHost = "localhost"
        $dbPort = 3306
        $envPath = Join-Path $RepoDir ".env"
        if (Test-Path $envPath) {
            $hostMatch = Select-String -Path $envPath -Pattern "^DB_HOST=(.+)"
            if ($hostMatch) { $dbHost = $hostMatch.Matches[0].Groups[1].Value.Trim() }
            $portMatch = Select-String -Path $envPath -Pattern "^DB_PORT=(\d+)"
            if ($portMatch) { $dbPort = [int]$portMatch.Matches[0].Groups[1].Value }
        }
        $mysqlReachable = $false
        try {
            $tcp = New-Object System.Net.Sockets.TcpClient
            $iar = $tcp.BeginConnect($dbHost, $dbPort, $null, $null)
            if ($iar.AsyncWaitHandle.WaitOne(1500, $false) -and $tcp.Connected) {
                $mysqlReachable = $true
            }
            $tcp.Close()
        } catch {}

        if ($mysqlReachable) {
            Write-Log "Iniciando Backend (FastAPI en puerto 8000)..."
            $backendOut = Join-Path $LogDir "backend.out.log"
            $backendErr = Join-Path $LogDir "backend.err.log"
            Start-Process -FilePath $PythonExe `
                -ArgumentList "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000" `
                -WorkingDirectory $RepoDir `
                -WindowStyle Hidden `
                -RedirectStandardOutput $backendOut `
                -RedirectStandardError $backendErr
        } else {
            Write-Log "AVISO: MySQL ($dbHost`:$dbPort) aún no está disponible. El Backend (puerto 8000) arrancará automáticamente en cuanto MySQL esté activo."
        }
    }

    # 4. Verificar y arrancar Frontend (Next.js - Puerto 3000)
    $frontendListening = Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue
    if (-not $frontendListening) {
        $stampFile = Join-Path $LogDir "frontend_start.stamp"
        $recentlyStarted = (Test-Path $stampFile) -and (((Get-Date) - (Get-Item $stampFile).LastWriteTime).TotalSeconds -lt 45)
        if (-not $recentlyStarted) {
            Set-Content -Path $stampFile -Value (Get-Date).ToString("o")
            $nextBin = Join-Path $FrontendDir "node_modules\next\dist\bin\next"
            $buildDir = Join-Path $FrontendDir ".next"
            if (-not (Test-Path $buildDir)) {
                Write-Log "Compilando Frontend (npm run build)..."
                Push-Location $FrontendDir
                & $NpmCmd run build 2>&1 | Out-File -FilePath (Join-Path $LogDir "npm_build.log") -Encoding UTF8
                Pop-Location
            }
            Write-Log "Iniciando Frontend en modo produccion (Next.js start en puerto 3000)..."
            $frontendOut = Join-Path $LogDir "frontend.out.log"
            $frontendErr = Join-Path $LogDir "frontend.err.log"
            Start-Process -FilePath $NodeExe `
                -ArgumentList "node_modules/next/dist/bin/next", "start", "-H", "0.0.0.0", "-p", "3000" `
                -WorkingDirectory $FrontendDir `
                -WindowStyle Hidden `
                -RedirectStandardOutput $frontendOut `
                -RedirectStandardError $frontendErr
        }
    }

} catch {
    Write-Log "ERROR en service_manager: $($_.Exception.Message)"
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
