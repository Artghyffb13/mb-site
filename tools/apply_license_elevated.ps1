# Malwarebytes 5.x license apply (auto-elevates via UAC)
# Planos: standard | plus | total
param(
    [ValidateSet("standard", "plus", "total")]
    [string]$Plan = "total",
    [switch]$NoHosts,
    [switch]$NoTask,
    [switch]$Keeper,
    [int]$WaitSeconds = 35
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
$report = Join-Path $env:TEMP "mb_license_report.txt"
$out = New-Object System.Collections.Generic.List[string]
function Say($s) { $out.Add($s); Write-Host $s }

Say ("=== apply_license " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " plan=" + $Plan)
Say ("elevated: " + $isAdmin)

# 0. instala copia protegida dos scripts + plan + python path
try {
    New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    Copy-Item -Path $patchPy -Destination (Join-Path $installDir "patch_license.py") -Force
    if (Test-Path $keeperSrc) { Copy-Item -Path $keeperSrc -Destination (Join-Path $installDir "keeper.ps1") -Force }
    Copy-Item -Path $PSCommandPath -Destination (Join-Path $installDir "apply_license_elevated.ps1") -Force
    Set-Content -Path (Join-Path $installDir "plan.txt") -Value $Plan -Encoding ASCII
    $cands = @()
    try {
        $p3 = (& py -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
        if ($p3) { $cands += $p3.Trim() }
    } catch {}
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source) { $cands += $pyCmd.Source }
    $cands += (Get-ChildItem "$env:LOCALAPPDATA\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $_.FullName })
    $cands += (Get-ChildItem "C:\Users\*\AppData\Local\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | ForEach-Object { $_.FullName })
    $cands += (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $pyExe = $cands | Where-Object { $_ -and ($_ -notmatch "WindowsApps") -and (Test-Path $_) } | Select-Object -First 1
    if (-not $pyExe) { $pyExe = $cands | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1 }
    if ($pyExe) {
        Set-Content -Path (Join-Path $installDir "python_path.txt") -Value $pyExe -Encoding ASCII
    }
    Say ("installed keeper scripts at " + $installDir)
} catch { Say ("ERR install keeper: " + $_.Exception.Message) }

# 0b. modo keeper: se estado ja bate com o plano, sai sem mexer em nada
if ($Keeper) {
    $verify = & python $patchPy --verify-plan --plan $Plan 2>&1 | Out-String
    Say ("keeper verify: " + ($verify -replace "\s+", " ").Trim())
    if ($LASTEXITCODE -eq 0) { exit 0 }
}

# 1. stop service
try {
    $svc = Get-Service MBAMService -ErrorAction Stop
    if ($svc.Status -ne "Stopped") {
        Say "parando MBAMService..."
        Stop-Service MBAMService -Force -ErrorAction Stop
        $svc.WaitForStatus("Stopped", [TimeSpan]::FromSeconds(30))
    }
    Say ("MBAMService: " + (Get-Service MBAMService).Status)
} catch { Say ("ERR service stop: " + $_.Exception.Message) }

# 2. hosts blackhole for license backends (keeps update domains untouched)
if (-not $NoHosts) {
    $hostList = @(
        "keystone.mwbsys.com",
        "vos.mwbsys.com",
        "holocron.mwbsys.com",
        "my-device.malwarebytes.com",
        "myaccount-device-stg.malwarebytes.com"
    )
    try {
        $cur = Get-Content $hosts -ErrorAction SilentlyContinue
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

# 3. patch config
Say ("--- patch_license.py --write --plan " + $Plan)
$pyOut = & python $patchPy --write --plan $Plan 2>&1 | Out-String
Say $pyOut.Trim()

# 4. start service
try {
    Say "iniciando MBAMService..."
    Start-Service MBAMService -ErrorAction Stop
    (Get-Service MBAMService).WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
    Say ("MBAMService: " + (Get-Service MBAMService).Status)
} catch { Say ("ERR service start: " + $_.Exception.Message) }

# 4b. scheduled task keeper (re-aplica apos update/reset)
if (-not $NoTask) {
    try {
        $keeperPath = Join-Path $installDir "keeper.ps1"
        $tr = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$keeperPath`""
        $res = & schtasks.exe /Create /TN "MBLicenseKeeper" /TR $tr /SC MINUTE /MO 15 /RU SYSTEM /RL HIGHEST /F 2>&1 | Out-String
        Say ("task MBLicenseKeeper: " + ($res -replace "`r?`n", " ").Trim())
        $q = & schtasks.exe /Query /TN "MBLicenseKeeper" /FO LIST 2>&1 | Out-String
        Say ("task check: " + ($q -replace "`r?`n", " | ").Trim())
    } catch { Say ("ERR task: " + $_.Exception.Message) }
}

# 5. wait for startup Check attempt to fail and settle
Say ("aguardando " + $WaitSeconds + "s...")
Start-Sleep -Seconds $WaitSeconds

# 6. inspect config after settle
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
    Say ("  digest header now: " + $hdr.Substring(0, 16) + "...")
} catch { Say ("ERR reading config after: " + $_.Exception.Message) }

# 7. log lines since start
try {
    $lines = Get-Content $log -Tail 400 -ErrorAction Stop
    $hit = $lines | Where-Object { $_ -match "LicenseController|BackendAPIs|Keystone|licens|Check|Digest|config" }
    Say "--- log tail (filtered)"
    $hit | Select-Object -Last 40 | ForEach-Object { Say $_ }
} catch { Say ("ERR log: " + $_.Exception.Message) }

$out -join "`r`n" | Set-Content -Path $report -Encoding UTF8
Say ("report: " + $report)
