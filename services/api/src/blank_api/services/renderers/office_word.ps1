param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Output
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$before = @(Get-Process WINWORD -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$doc = $null
$word = $null
$ok = $false

try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    # wdAlertsNone = 0
    try { $word.DisplayAlerts = 0 } catch { }
    # msoAutomationSecurityForceDisable = 3
    try { $word.AutomationSecurity = 3 } catch { }

    # ConfirmConversions=false, ReadOnly=true, AddToRecentFiles=false
    $doc = $word.Documents.Open($Source, $false, $true, $false)
    if ($null -eq $doc) {
        throw "Word returned no document"
    }
    # wdFormatPDF = 17
    $doc.SaveAs2($Output, 17)
    if (-not (Test-Path -LiteralPath $Output)) {
        throw "Word did not produce a PDF"
    }
    $ok = $true
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
}
finally {
    if ($null -ne $doc) {
        try { $doc.Close(0) } catch { }
    }
    if ($null -ne $word) {
        try { $word.Quit() } catch { }
    }
    Start-Sleep -Milliseconds 250
    $after = @(Get-Process WINWORD -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    foreach ($procId in $after) {
        if ($before -notcontains $procId) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($ok) { exit 0 } else { exit 1 }
