# Malwarebytes 5.x license apply (auto-elevates via UAC)
# Planos: standard | plus | total
# Para o servico protegido: usa o malwarebytes_assistant.exe --StopService (processo assinado
# pela Malwarebytes, aceito pela autoproteccao) antes de gravar o LicenseConfig.json.
param(
    [ValidateSet("standard", "plus", "total")]
    [string]$Plan = "total",
    [switch]$NoHosts,
    [switch]$NoTask,
    [switch]$Keeper,
    [int]$WaitSeconds = 20
)
$ErrorActionPreference = "Stop"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$pr = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "Pedindo UAC..."
    $argList = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
        "-Plan", $Plan, "-WaitSeconds", $WaitSeconds
    )
    if ($NoHosts) { $argList += "-NoHosts" }
    if ($NoTask) { $argList += "-NoTask" }
    if ($Keeper) { $argList += "-Keeper" }
    Start-Process -FilePath "powershell.exe" -Verb RunAs -WindowStyle Hidden -ArgumentList $argList | Out-Null
    exit
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$patchPy = Join-Path $scriptDir "patch_license.py"
$keeperSrc = Join-Path $scriptDir "keeper.ps1"
$cfg = "C:\ProgramData\Malwarebytes\MBAMService\config\LicenseConfig.json"
$log = "C:\ProgramData\Malwarebytes\MBAMService\LOGS\mbamservice.log"
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$installDir = "C:\ProgramData\MBKeeper"
$assistant = "C:\Program Files\Malwarebytes\Anti-Malware\malwarebytes_assistant.exe"
$report = Join-Path $env:TEMP "mb_license_report.txt"
$out = New-Object System.Collections.Generic.List[string]
function Say($s) { $out.Add($s); Write-Host $s }

Say ("=== apply_license " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " plan=" + $Plan)
Say ("elevated: " + $isAdmin)

function Resolve-Python {
    $cands = @()
    $pyFile = Join-Path $installDir "python_path.txt"
    if (Test-Path $pyFile) { $cands += (Get-Content $pyFile -Raw -ErrorAction SilentlyContinue).Trim() }
    try {
        $p3 = (& py -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
        if ($p3) { $cands += $p3.Trim() }
    } catch {}
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source) { $cands += $pyCmd.Source }
    $cands += (Get-ChildItem "$env:LOCALAPPDATA\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $_.FullName })
    $cands += (Get-ChildItem "C:\Users\*\AppData\Local\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $_.FullName })
    $cands += (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $cands += (Get-ChildItem "C:\Program Files\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $valid = $cands | Where-Object { $_ -and ($_ -notmatch "WindowsApps") -and (Test-Path $_) } | Select-Object -First 1
    if (-not $valid) { $valid = $cands | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1 }
    if (-not $valid) { $valid = "python" }
    return $valid
}

$pyExe = Resolve-Python

function Stop-MbService {
    $svc = Get-Service MBAMService -ErrorAction SilentlyContinue
    if (-not $svc) { Say "MBAMService nao instalado"; return $false }
    if ($svc.Status -eq "Stopped") { Say "MBAMService ja parado"; return $true }
    if (Test-Path $assistant) {
        Say "parando MBAMService via malwarebytes_assistant --StopService..."
        try {
            $aOut = & $assistant --StopService 2>&1 | Out-String
            Say ("assistant exit=" + $LASTEXITCODE + " " + ($aOut -replace "\s+", " ").Trim())
        } catch { Say ("ERR assistant: " + $_.Exception.Message) }
    } else { Say "assistant nao encontrado; tentando Stop-Service" }
    for ($i = 0; $i -lt 180; $i++) {
        Start-Sleep -Milliseconds 500
        if ((Get-Service MBAMService).Status -eq "Stopped") { break }
    }
    if ((Get-Service MBAMService).Status -ne "Stopped") {
        try {
            Stop-Service MBAMService -Force -ErrorAction Stop
            (Get-Service MBAMService).WaitForStatus("Stopped", [TimeSpan]::FromSeconds(20))
        } catch { Say ("ERR stop fallback: " + $_.Exception.Message) }
    }
    $st = (Get-Service MBAMService).Status
    Say ("MBAMService: " + $st)
    return ($st -eq "Stopped")
}

function Wait-ConfigWritable([int]$sec = 15) {
    $deadline = (Get-Date).AddSeconds($sec)
    while ((Get-Date) -lt $deadline) {
        try {
            $fs = [IO.File]::Open($cfg, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
            $fs.Close(); $fs.Dispose()
            return $true
        } catch { Start-Sleep -Milliseconds 400 }
    }
    return $false
}

function Start-MbService {
    try {
        for ($i = 0; $i -lt 60; $i++) {
            $cur = (Get-Service MBAMService).Status
            if ($cur -eq "Running" -or $cur -eq "Stopped") { break }
            Start-Sleep -Milliseconds 500
        }
        Say "iniciando MBAMService..."
        Start-Service MBAMService -ErrorAction Stop
        (Get-Service MBAMService).WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
        Say ("MBAMService: " + (Get-Service MBAMService).Status)
    } catch { Say ("ERR service start: " + $_.Exception.Message) }
}

# 0. instala copia dos scripts + plan + python path + branding fora da pasta protegida
try {
    New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    Copy-Item -Path $patchPy -Destination (Join-Path $installDir "patch_license.py") -Force
    if (Test-Path $keeperSrc) { Copy-Item -Path $keeperSrc -Destination (Join-Path $installDir "keeper.ps1") -Force }
    Copy-Item -Path $PSCommandPath -Destination (Join-Path $installDir "apply_license_elevated.ps1") -Force
    $brandSrc = Join-Path $scriptDir "branding_apply.ps1"
    if (Test-Path $brandSrc) { Copy-Item -Path $brandSrc -Destination (Join-Path $installDir "branding_apply.ps1") -Force }
    $brandSub = Join-Path $scriptDir "branding"
    if (Test-Path $brandSub) {
        New-Item -ItemType Directory -Path (Join-Path $installDir "branding") -Force | Out-Null
        Copy-Item -Path (Join-Path $brandSub "*") -Destination (Join-Path $installDir "branding") -Force -Recurse
    }
    $iconsSub = Join-Path $scriptDir "icons"
    if (Test-Path $iconsSub) {
        New-Item -ItemType Directory -Path (Join-Path $installDir "icons") -Force | Out-Null
        Copy-Item -Path (Join-Path $iconsSub "*") -Destination (Join-Path $installDir "icons") -Force
    }
    Set-Content -Path (Join-Path $installDir "plan.txt") -Value $Plan -Encoding ASCII
    Set-Content -Path (Join-Path $installDir "python_path.txt") -Value $pyExe -Encoding ASCII
    Say ("installed keeper scripts at " + $installDir + " python=" + $pyExe)
} catch { Say ("ERR install keeper: " + $_.Exception.Message) }

# 0b. modo keeper: se estado ja bate com o plano, sai sem mexer em nada
if ($Keeper) {
    $verify = & $pyExe $patchPy --verify-plan --plan $Plan 2>&1 | Out-String
    Say ("keeper verify: " + ($verify -replace "\s+", " ").Trim())
    if ($LASTEXITCODE -eq 0) { exit 0 }
}

# 1. hosts blackhole for license backends (keeps update domains untouched)
if (-not $NoHosts) {
    # VOS (VPN server list/registration) fica acessivel; Holocron (backend check de licenca)
    # e Keystone/endpoints de device ficam bloqueados para nao reverter o plano.
    $hostList = @(
        "keystone.mwbsys.com",
        "holocron.mwbsys.com",
        "my-device.malwarebytes.com",
        "myaccount-device-stg.malwarebytes.com"
    )
    try {
        $cur = Get-Content $hosts -ErrorAction SilentlyContinue
        # auto-heal: remove blackholes antigos de VOS/Holocron (VPN/identidade precisam deles)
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
                Say ("hosts: removidos " + ($cur.Count - $filtered.Count) + " bloqueios de vos/holocron")
                $cur = $filtered
            } else { Say "ERR hosts: nao foi possivel regravar hosts (em uso)" }
        }
        $toAdd = @()
        foreach ($h in $hostList) {
            $present = $cur | Where-Object { $_ -match ("(^|\s)" + [regex]::Escape($h) + "(\s|$)") }
            if (-not $present) { $toAdd += ("127.0.0.1 " + $h) }
        }
        if ($toAdd.Count -gt 0) {
            Add-Content -Path $hosts -Value ("`r`n# mb-license-block`r`n" + ($toAdd -join "`r`n")) -Encoding ASCII
            Say ("hosts: adicionado " + $toAdd.Count + " entradas")
            ipconfig /flushdns | Out-Null
        } else { Say "hosts: entradas ja presentes" }
    } catch { Say ("ERR hosts: " + $_.Exception.Message) }
}

# 2. ciclo parar -> gravar -> iniciar -> verificar (2 tentativas)
$applied = $false
for ($attempt = 1; $attempt -le 2; $attempt++) {
    Say ("--- tentativa " + $attempt)
    $stopped = Stop-MbService
    if (-not $stopped) { Say "aviso: servico nao parou; tentando gravar mesmo assim" }
    $w = Wait-ConfigWritable 15
    Say ("config gravavel: " + $w)
    Say ("--- patch_license.py --write --plan " + $Plan)
    $pyOut = & $pyExe $patchPy --write --plan $Plan 2>&1 | Out-String
    Say $pyOut.Trim()
    $patchOk = ($LASTEXITCODE -eq 0)
    Say ("patch exit=" + $LASTEXITCODE + " ok=" + $patchOk)
    Start-MbService
    if ($WaitSeconds -gt 0) {
        Say ("aguardando " + $WaitSeconds + "s...")
        Start-Sleep -Seconds $WaitSeconds
    }
    $ver = & $pyExe $patchPy --verify-plan --plan $Plan 2>&1 | Out-String
    $verifyOk = ($LASTEXITCODE -eq 0)
    Say ("verify tentativa " + $attempt + ": " + ($ver -replace "\s+", " ").Trim())
    if ($verifyOk) { $applied = $true; break }
    Say "estado fora do plano apos start; reaplicando..."
}

# 2b. branding do app/atalhos (selo do plano + icone M colorido); fast-path quando ja esta ok
try {
    $brandScript = Join-Path $installDir "branding_apply.ps1"
    if (Test-Path $brandScript) {
        $bOut = & $brandScript -Plan $Plan 2>&1 | Out-String
        Say ("branding: " + ($bOut -replace "\s+", " ").Trim())
    } else { Say "branding: branding_apply.ps1 ausente" }
} catch { Say ("ERR branding: " + $_.Exception.Message) }

# 3. scheduled task keeper (reaplica apos update/reset)
if (-not $NoTask) {
    try {
        $keeperPath = Join-Path $installDir "keeper.ps1"
        $tr = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$keeperPath`""
        $res = & schtasks.exe /Create /TN "MBLicenseKeeper" /TR $tr /SC MINUTE /MO 15 /RU SYSTEM /RL HIGHEST /F 2>&1 | Out-String
        Say ("task MBLicenseKeeper: " + ($res -replace "`r?`n", " ").Trim())
    } catch { Say ("ERR task: " + $_.Exception.Message) }
}

# 4. inspeciona config final
try {
    $raw = [IO.File]::ReadAllBytes($cfg)
    $txt = [Text.Encoding]::UTF8.GetString($raw)
    $nl = $txt.IndexOf("`n")
    $body = $txt.Substring($nl + 1) | ConvertFrom-Json
    Say ("state after: root.licenseState=" + $body.licenseState + " entitlementStatus=" + $body.entitlementStatus + " lastContactDate=" + $body.lastContactDate)
    $pm = $body.premiumModule | ConvertFrom-Json
    $pv = $body.privacyModule | ConvertFrom-Json
    Say ("  premium=" + $pm.licenseState + " privacy=" + $pv.licenseState + " idtpStatus=" + $body.idtpStatus + " plan=" + $Plan)
    $hdr = $txt.Substring(0, $nl).Trim()
    Say ("  digest header: " + $hdr.Substring(0, 16) + "...")
} catch { Say ("ERR reading config after: " + $_.Exception.Message) }

Say ("RESULT plan=" + $Plan + " applied=" + $applied)
$out -join "`r`n" | Set-Content -Path $report -Encoding UTF8
Say ("report: " + $report)
if (-not $applied) { exit 1 }
exit 0

