# Malwarebytes license keeper - roda como SYSTEM a cada 15 min.
# Se o LicenseConfig voltar a free (update do app, backend check, etc), reaplica o plano.
param()

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$planFile = Join-Path $dir "plan.txt"
$plan = "total"
if (Test-Path $planFile) { $plan = (Get-Content $planFile -Raw).Trim() }
$log = Join-Path $dir "keeper.log"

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

$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$hostList = @(
    "keystone.mwbsys.com",
    "vos.mwbsys.com",
    "holocron.mwbsys.com",
    "my-device.malwarebytes.com",
    "myaccount-device-stg.malwarebytes.com"
)
$hostsChanged = $false
try {
    $cur = Get-Content $hosts -ErrorAction SilentlyContinue
    $toAdd = @()
    foreach ($h in $hostList) {
        $present = $cur | Where-Object { $_ -match ("(^|\s)" + [regex]::Escape($h) + "(\s|$)") }
        if (-not $present) { $toAdd += ("127.0.0.1 " + $h) }
    }
    if ($toAdd.Count -gt 0) {
        Add-Content -Path $hosts -Value ("`r`n# mb-license-block`r`n" + ($toAdd -join "`r`n")) -Encoding ASCII
        ipconfig /flushdns | Out-Null
        $hostsChanged = $true
        Log ("hosts re-adicionado: " + $toAdd.Count + " entradas")
    }
} catch { Log ("hosts erro: " + $_.Exception.Message) }

$verifyOut = & $py $patch --verify-plan --plan $plan 2>&1 | Out-String
$ok = ($LASTEXITCODE -eq 0)
if ($ok) { exit 0 }

Log ("estado fora do plano '" + $plan + "', reaplicando. " + ($verifyOut -replace "\s+", " ").Trim())
try {
    $svc = Get-Service MBAMService -ErrorAction SilentlyContinue
    if ($svc -and $svc.Status -ne "Stopped") {
        Stop-Service MBAMService -Force -ErrorAction SilentlyContinue
        $svc.WaitForStatus("Stopped", [TimeSpan]::FromSeconds(30))
    }
    $out = & $py $patch --write --plan $plan 2>&1 | Out-String
    Log ("patch: " + ($out -replace "\r?\n", " | ").Trim())
    if ($svc) {
        Start-Service MBAMService -ErrorAction SilentlyContinue
        $svc.WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
    }
    Log "reaplicado"
} catch {
    Log ("falha ao reaplicar: " + $_.Exception.Message)
}
