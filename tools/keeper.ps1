# Malwarebytes license keeper - roda como SYSTEM a cada 15 min.
# Se o LicenseConfig voltar a free (update do app, backend check, etc), reaplica o plano.
# Usa malwarebytes_assistant.exe --StopService (processo assinado) para parar o servico protegido.
param()

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$planFile = Join-Path $dir "plan.txt"
$plan = "total"
if (Test-Path $planFile) { $plan = (Get-Content $planFile -Raw).Trim() }
$log = Join-Path $dir "keeper.log"
$assistant = "C:\Program Files\Malwarebytes\Anti-Malware\malwarebytes_assistant.exe"

function Log($s) {
    try { ("[" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "] " + $s) | Add-Content -Path $log -Encoding UTF8 } catch {}
}

$cfg = "C:\ProgramData\Malwarebytes\MBAMService\config\LicenseConfig.json"
if (-not (Test-Path $cfg)) { Log "config nao existe, aguardando"; exit 0 }

$py = "python"
$pyFile = Join-Path $dir "python_path.txt"
$cands = @()
if (Test-Path $pyFile) { $cands += (Get-Content $pyFile -Raw -ErrorAction SilentlyContinue).Trim() }
$cands += (Get-ChildItem "C:\Users\*\AppData\Local\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $_.FullName })
$cands += (Get-ChildItem "C:\Program Files\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
$valid = $cands | Where-Object { $_ -and ($_ -notmatch "WindowsApps") -and (Test-Path $_) } | Select-Object -First 1
if ($valid) { $py = $valid }
$patch = Join-Path $dir "patch_license.py"

try {
    $hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
    $hostList = @(
        "keystone.mwbsys.com",
        "holocron.mwbsys.com",
        "my-device.malwarebytes.com",
        "myaccount-device-stg.malwarebytes.com"
    )
    $cur = Get-Content $hosts -ErrorAction SilentlyContinue
    $unblock = @("vos.mwbsys.com")
    $filtered = @($cur | Where-Object {
        $line = $_
        -not ($unblock | Where-Object { $line -match ("^\s*127\.0\.0\.1\s+" + [regex]::Escape($_) + "\s*$") })
    })
    if ($filtered.Count -ne $cur.Count) {
        $hw = $false
        for ($hi = 0; $hi -lt 8 -and -not $hw; $hi++) {
            try { [System.IO.File]::WriteAllLines($hosts, [string[]]$filtered, [System.Text.Encoding]::ASCII); $hw = $true }
            catch { Start-Sleep -Milliseconds 400 }
        }
        if ($hw) {
            ipconfig /flushdns | Out-Null
            Log ("hosts: removidos " + ($cur.Count - $filtered.Count) + " bloqueios de vos/holocron")
            $cur = $filtered
        } else { Log "hosts: nao foi possivel regravar (em uso)" }
    }
    $toAdd = @()
    foreach ($h in $hostList) {
        $present = $cur | Where-Object { $_ -match ("(^|\s)" + [regex]::Escape($h) + "(\s|$)") }
        if (-not $present) { $toAdd += ("127.0.0.1 " + $h) }
    }
    if ($toAdd.Count -gt 0) {
        Add-Content -Path $hosts -Value ("`r`n# mb-license-block`r`n" + ($toAdd -join "`r`n")) -Encoding ASCII
        ipconfig /flushdns | Out-Null
        Log ("hosts re-adicionado: " + $toAdd.Count + " entradas")
    }
} catch { Log ("hosts erro: " + $_.Exception.Message) }

$brandScript = Join-Path $dir "branding_apply.ps1"
if (Test-Path $brandScript) {
    try {
        $brandOut = & $brandScript -Plan $plan -Quiet 2>&1 | Out-String
        if ($brandOut -and $brandOut.Trim()) { Log ("branding: " + ($brandOut -replace "\s+", " ").Trim()) }
    } catch { Log ("branding erro: " + $_.Exception.Message) }
}

$verifyOut = & $py $patch --verify-plan --plan $plan 2>&1 | Out-String
if ($LASTEXITCODE -eq 0) { exit 0 }

Log ("estado fora do plano '" + $plan + "', reaplicando. " + ($verifyOut -replace "\s+", " ").Trim())
try {
    $svc = Get-Service MBAMService -ErrorAction SilentlyContinue
    if ($svc -and $svc.Status -ne "Stopped") {
        if (Test-Path $assistant) {
            $aOut = & $assistant --StopService 2>&1 | Out-String
            Log ("assistant --StopService exit=" + $LASTEXITCODE + " " + ($aOut -replace "\s+", " ").Trim())
        }
        for ($i = 0; $i -lt 180; $i++) {
            Start-Sleep -Milliseconds 500
            if ((Get-Service MBAMService).Status -eq "Stopped") { break }
        }
        if ((Get-Service MBAMService).Status -ne "Stopped") {
            try {
                Stop-Service MBAMService -Force -ErrorAction Stop
                $svc.WaitForStatus("Stopped", [TimeSpan]::FromSeconds(20))
            } catch { Log ("stop fallback erro: " + $_.Exception.Message) }
        }
    }
    # espera o config ficar gravavel apos o servico parar
    $writable = $false
    for ($i = 0; $i -lt 40; $i++) {
        try {
            $fs = [IO.File]::Open($cfg, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
            $fs.Close(); $fs.Dispose()
            $writable = $true
            break
        } catch { Start-Sleep -Milliseconds 400 }
    }
    Log ("config gravavel=" + $writable)
    $out = & $py $patch --write --plan $plan 2>&1 | Out-String
    Log ("patch exit=" + $LASTEXITCODE + " " + ($out -replace "\r?\n", " | ").Trim())
    if ($svc) {
        try {
            for ($i = 0; $i -lt 60; $i++) {
                $cur = (Get-Service MBAMService).Status
                if ($cur -eq "Running" -or $cur -eq "Stopped") { break }
                Start-Sleep -Milliseconds 500
            }
            Start-Service MBAMService -ErrorAction Stop
            $svc.WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
        } catch { Log ("start erro: " + $_.Exception.Message) }
    }
    Start-Sleep -Seconds 6
    $ver2 = & $py $patch --verify-plan --plan $plan 2>&1 | Out-String
    Log ("verificacao final ok=" + ($LASTEXITCODE -eq 0) + " " + ($ver2 -replace "\s+", " ").Trim())
} catch {
    Log ("falha ao reaplicar: " + $_.Exception.Message)
}

