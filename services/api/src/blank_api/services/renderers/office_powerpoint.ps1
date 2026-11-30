param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Output
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$pres = $null
$ppt = $null
$ok = $false

try {
    $ppt = New-Object -ComObject PowerPoint.Application
    # ppAlertsNone: do not show save/overwrite/external-link dialogs.
    try { $ppt.DisplayAlerts = 1 } catch { }
    # msoAutomationSecurityForceDisable: never run macros from the document.
    try { $ppt.AutomationSecurity = 3 } catch { }

    # ReadOnly=true, Untitled=false, WithWindow=false: read-only, no window.
    $pres = $ppt.Presentations.Open($Source, $true, $false, $false)
    if ($null -eq $pres) {
        throw "PowerPoint returned no presentation"
    }
    # ppSaveAsPDF = 32
    $pres.SaveAs($Output, 32)
    if (-not (Test-Path -LiteralPath $Output)) {
        throw "PowerPoint did not produce a PDF"
    }
    $ok = $true
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
}
finally {
    if ($null -ne $pres) {
        try { $pres.Close() } catch { }
    }
    if ($null -ne $ppt) {
        try { $ppt.Quit() } catch { }
    }
}

if ($ok) { exit 0 } else { exit 1 }
