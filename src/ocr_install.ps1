<# Only invoked after the user presses Install and accepts Windows elevation.
   Fixed Windows capabilities only; no external URLs, input paths or restart. #>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Test-ChineseOcr {
    $ocrType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
    $language = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN')
    return ($null -ne $ocrType::TryCreateFromLanguage($language))
}

try {
    # Read-only path also verifies this script without installing or elevating.
    $ready = Test-ChineseOcr
    if ($CheckOnly) {
        [ordered]@{ ready = $ready; checkOnly = $true } | ConvertTo-Json -Compress
        exit 0
    }
    if ($ready) { exit 0 }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 12 }
    Import-Module Dism -ErrorAction Stop
    $restart = $false
    foreach ($capabilityName in @('Language.Basic~~~zh-CN~0.0.1.0', 'Language.OCR~~~zh-CN~0.0.1.0')) {
        $capability = Get-WindowsCapability -Online -Name $capabilityName -ErrorAction Stop
        if ($capability.State -eq 'Installed') { continue }
        # The servicing API downloads from configured Windows sources / Windows
        # Update. Re-read state because some source failures do not throw.
        # DISM's native interface supports explicit /NoRestart. The PowerShell
        # Add-WindowsCapability cmdlet does not accept a -NoRestart parameter.
        $dism = Join-Path ([Environment]::GetFolderPath('System')) 'dism.exe'
        & $dism /Online /Add-Capability "/CapabilityName:$capabilityName" /NoRestart /Quiet | Out-Null
        $status = [long]$LASTEXITCODE
        if ($status -eq 3010) { $restart = $true }
        elseif ($status -ne 0) { throw ('Windows servicing failed: {0:X8}' -f ($status -band 4294967295)) }
        $after = Get-WindowsCapability -Online -Name $capabilityName -ErrorAction Stop
        if ($after.State -ne 'Installed') {
            if ($restart -or $after.State -match 'Pending') { exit 3010 }
            exit 20
        }
    }
    if (Test-ChineseOcr) { exit 0 }
    if ($restart) { exit 3010 }
    exit 20
} catch {
    # Only bounded outcome codes cross into the unelevated UI. DISM keeps its
    # own diagnostic log; no elevated arbitrary-path file writes are needed.
    $description = $_.Exception.ToString()
    if ($description -match '800f0954|800f0907|8024002e|800704ec') { exit 22 }
    if ($description -match '800f081f|800f0906|80072|8024|80070422|800704cf') { exit 21 }
    if ($description -match '80070005') { exit 12 }
    exit 20
}
