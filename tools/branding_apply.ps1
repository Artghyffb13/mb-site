# Malwarebytes branding by plan (auto-elevates via UAC)
# - selo do plano + icone M colorido no app via startup hook .NET (Malwarebytes.runtimeconfig.json)
# - atalhos com o icone M na cor do plano
# - nao modifica Malwarebytes.dll nem Malwarebytes.exe/MBAM.exe: o servico verifica a assinatura
#   desses binarios e recusa a conexao da UI se forem alterados
# - usa C:\ProgramData\MBKeeper\{branding,icons,backup}
param(
    [ValidateSet("", "free", "standard", "plus", "total")]
    [string]$Plan = "",
    [switch]$SkipService,
    [switch]$Quiet
)
$ErrorActionPreference = "Stop"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$pr = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    if ($Plan) { $argList += @("-Plan", $Plan) }
    if ($SkipService) { $argList += "-SkipService" }
    if ($Quiet) { $argList += "-Quiet" }
    try {
        Start-Process -FilePath "powershell.exe" -Verb RunAs -WindowStyle Hidden -ArgumentList $argList | Out-Null
    } catch {
        Write-Output ("UAC negado: " + $_.Exception.Message)
        exit 1
    }
    exit 0
}

$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$planFile = Join-Path $base "plan.txt"
$log = Join-Path $base "branding.log"
$brandDir = Join-Path $base "branding"
$icoDir = Join-Path $base "icons"
$backupDir = Join-Path $base "backup"
$hookDll = Join-Path $brandDir "MbamUI.PlanHook.dll"
$installDir = "C:\Program Files\Malwarebytes\Anti-Malware"
$assistant = Join-Path $installDir "malwarebytes_assistant.exe"
$runtimeCfg = Join-Path $installDir "Malwarebytes.runtimeconfig.json"
$hookPath = Join-Path $brandDir "MbamUI.PlanHook.dll"

function Log($s) {
    $line = "[" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "] " + $s
    try { $line | Add-Content -Path $log -Encoding UTF8 } catch { }
    Write-Output $line
}
function Sha256($p) {
    try { return (Get-FileHash -Path $p -Algorithm SHA256).Hash } catch { return "" }
}

if (-not $Plan) {
    if (Test-Path $planFile) { $Plan = (Get-Content $planFile -Raw).Trim().ToLowerInvariant() }
}
if (@("free", "standard", "plus", "total") -notcontains $Plan) { $Plan = "free" }
$icoPath = Join-Path $icoDir ("icon_" + $Plan + ".ico")
if (-not (Test-Path $icoPath)) { $icoPath = Join-Path $icoDir "icon_plus.ico" }

$dll = Join-Path $installDir "Malwarebytes.dll"
if (-not (Test-Path $dll)) { if (-not $Quiet) { Log "Malwarebytes nao instalado, saindo" }; exit 0 }

# --- checagens de estado (fast path) ---
$runtimeNeeds = $false
try {
    if (Test-Path $runtimeCfg) {
        $cj = Get-Content $runtimeCfg -Raw | ConvertFrom-Json
        $cp = $cj.runtimeOptions.configProperties
        $h = ""
        $s = ""
        if ($cp) {
            $h = [string]$cp.STARTUP_HOOKS
            $s = [string]$cp.'System.StartupHookProvider.IsSupported'
        }
        if ($h -ne $hookPath -or $s -ne "True") { $runtimeNeeds = $true }
    } else { $runtimeNeeds = $true }
} catch { $runtimeNeeds = $true }

$sh = New-Object -ComObject WScript.Shell
$links = @(
    "C:\Users\Public\Desktop\Malwarebytes.lnk",
    "C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Malwarebytes.lnk",
    "C:\Users\ThuthuProGamer\Desktop\Malwarebytes.lnk",
    "C:\Users\ThuthuProGamer\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Malwarebytes.lnk"
)
$wantIcon = ($icoPath + ",0")
$shortcutNeeds = @()
foreach ($lnk in $links) {
    if (-not (Test-Path $lnk)) { continue }
    try {
        $sc = $sh.CreateShortcut($lnk)
        if (([string]$sc.IconLocation).Trim().ToLowerInvariant() -ne $wantIcon.ToLowerInvariant()) { $shortcutNeeds += $lnk }
    } catch { $shortcutNeeds += $lnk }
}

$bkDll = Join-Path $backupDir "Malwarebytes.dll.orig"
$dllNeeds = $false
try {
    $dllText = [System.Text.Encoding]::ASCII.GetString([System.IO.File]::ReadAllBytes($dll))
    if ($dllText.Contains("MbamUI.PlanBadge") -and (Test-Path $bkDll)) { $dllNeeds = $true }
} catch { }

$exeRestore = @()
foreach ($exeName in @("Malwarebytes.exe", "MBAM.exe")) {
    $dest = Join-Path $installDir $exeName
    $bk = Join-Path $backupDir ($exeName + ".orig")
    if ((Test-Path $dest) -and (Test-Path $bk)) {
        try {
            $destVer = (Get-Item $dest).VersionInfo.FileVersion
            $bkVer = (Get-Item $bk).VersionInfo.FileVersion
            if ($destVer -eq $bkVer -and (Sha256 $dest) -ne (Sha256 $bk)) { $exeRestore += $exeName }
        } catch { }
    }
}

if (-not $runtimeNeeds -and $shortcutNeeds.Count -eq 0 -and -not $dllNeeds -and $exeRestore.Count -eq 0) {
    if (-not $Quiet) { Log ("branding ok (plan=" + $Plan + ")") }
    exit 0
}

Log ("=== branding_apply plan=" + $Plan + " admin=" + $isAdmin)
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
if (-not (Test-Path $hookDll)) { Log ("aviso: hook ausente: " + $hookDll) }

# --- C# helper: refresh do shell ---
$cs = @'
using System;
using System.Runtime.InteropServices;
public static class MbShell
{
    [DllImport("shell32.dll")]
    static extern void SHChangeNotify(int wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);
    public static void Refresh() { SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero); }
}
'@
try { Add-Type -TypeDefinition $cs -Language CSharp -ErrorAction Stop } catch { Log ("Add-Type erro: " + $_.Exception.Message) }

$needStop = ($runtimeNeeds -or $dllNeeds -or $exeRestore.Count -gt 0) -and (-not $SkipService)
if ($needStop) {
    $svc = Get-Service MBAMService -ErrorAction SilentlyContinue
    if ($svc -and $svc.Status -ne "Stopped") {
        if (Test-Path $assistant) {
            try { $aOut = & $assistant --StopService 2>&1 | Out-String; Log ("assistant --StopService exit=" + $LASTEXITCODE + " " + ($aOut -replace "\s+", " ").Trim()) } catch { Log ("assistant erro: " + $_.Exception.Message) }
        }
        for ($i = 0; $i -lt 180; $i++) {
            Start-Sleep -Milliseconds 500
            if ((Get-Service MBAMService).Status -eq "Stopped") { break }
        }
        if ((Get-Service MBAMService).Status -ne "Stopped") {
            try { Stop-Service MBAMService -Force -ErrorAction Stop; (Get-Service MBAMService).WaitForStatus("Stopped", [TimeSpan]::FromSeconds(20)) } catch { Log ("stop fallback erro: " + $_.Exception.Message) }
        }
        Log ("MBAMService parado=" + ((Get-Service MBAMService).Status -eq "Stopped"))
    }
    try { Get-Process -Name "Malwarebytes" -ErrorAction SilentlyContinue | ForEach-Object { Log ("fechando Malwarebytes.exe pid=" + $_.Id); try { $_.Kill() } catch { } }; Start-Sleep -Milliseconds 1000 } catch { }
}

# --- garante binarios originais ---
if ($dllNeeds) {
    try { Copy-Item $bkDll $dll -Force; Log "Malwarebytes.dll restaurada do backup (patch antigo removido)" } catch { Log ("dll restore erro: " + $_.Exception.Message) }
}
foreach ($exeName in $exeRestore) {
    $dest = Join-Path $installDir $exeName
    $bk = Join-Path $backupDir ($exeName + ".orig")
    try { Copy-Item $bk $dest -Force; Log ($exeName + ": original restaurado (arquivo estava modificado)") } catch { Log ($exeName + " restore erro: " + $_.Exception.Message) }
}

# --- startup hook no runtimeconfig ---
if ($runtimeNeeds) {
    try {
        if (Test-Path $runtimeCfg) {
            $bkRc = Join-Path $backupDir "Malwarebytes.runtimeconfig.json.orig"
            if (-not (Test-Path $bkRc)) { Copy-Item $runtimeCfg $bkRc -Force }
            $j = Get-Content $runtimeCfg -Raw | ConvertFrom-Json
            if ($null -eq $j.runtimeOptions) { $j | Add-Member NoteProperty runtimeOptions ([pscustomobject]@{}) }
            if ($null -eq $j.runtimeOptions.configProperties) { $j.runtimeOptions | Add-Member NoteProperty configProperties ([pscustomobject]@{}) }
            $props = $j.runtimeOptions.configProperties
            $props | Add-Member NoteProperty "System.StartupHookProvider.IsSupported" $true -Force
            $props | Add-Member NoteProperty "STARTUP_HOOKS" $hookPath -Force
            $out = $j | ConvertTo-Json -Depth 12
            Set-Content -Path $runtimeCfg -Value $out -Encoding UTF8
            Log ("runtimeconfig hook configurado: " + $hookPath)
        } else { Log "runtimeconfig ausente" }
    } catch { Log ("runtimeconfig erro: " + $_.Exception.Message) }
}

# --- atalhos com o icone do plano ---
if ($shortcutNeeds.Count -gt 0) {
    foreach ($lnk in $shortcutNeeds) {
        $bkLnk = Join-Path $backupDir ((Split-Path $lnk -Leaf) + ".orig")
        if (-not (Test-Path $bkLnk)) { Copy-Item $lnk $bkLnk -Force }
        try {
            $sc = $sh.CreateShortcut($lnk)
            $sc.IconLocation = $wantIcon
            $sc.Save()
            Log ("atalho atualizado: " + $lnk + " icon=" + $sc.IconLocation)
        } catch { Log ("atalho erro " + $lnk + ": " + $_.Exception.Message) }
    }
    try { [MbShell]::Refresh() } catch { }
}

# --- religa servico ---
if ($needStop) {
    $svc = Get-Service MBAMService -ErrorAction SilentlyContinue
    if ($svc -and (Get-Service MBAMService).Status -ne "Running") {
        try {
            Start-Service MBAMService -ErrorAction Stop
            (Get-Service MBAMService).WaitForStatus("Running", [TimeSpan]::FromSeconds(30))
            Log ("MBAMService: " + (Get-Service MBAMService).Status)
        } catch { Log ("start servico erro: " + $_.Exception.Message) }
    }
}

# --- verificacao ---
try {
    $j2 = Get-Content $runtimeCfg -Raw | ConvertFrom-Json
    Log ("final check hook=" + $j2.runtimeOptions.configProperties.STARTUP_HOOKS + " supported=" + $j2.runtimeOptions.configProperties.'System.StartupHookProvider.IsSupported')
} catch { Log ("final check erro: " + $_.Exception.Message) }
Log ("=== fim branding_apply plan=" + $Plan)
