param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Output
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$before = @(Get-Process EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$book = $null
$excel = $null
$ok = $false

try {
    $excel = New-Object -ComObject Excel.Application
    $excel.Visible = $false
    try { $excel.DisplayAlerts = $false } catch { }
    # msoAutomationSecurityForceDisable = 3
    try { $excel.AutomationSecurity = 3 } catch { }

    # UpdateLinks=0, ReadOnly=true
    $book = $excel.Workbooks.Open($Source, 0, $true)
    if ($null -eq $book) {
        throw "Excel returned no workbook"
    }
    # xlTypePDF = 0
    $book.ExportAsFixedFormat(0, $Output)
    if (-not (Test-Path -LiteralPath $Output)) {
        throw "Excel did not produce a PDF"
    }
    $ok = $true
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
}
finally {
    if ($null -ne $book) {
        try { $book.Close($false) } catch { }
    }
    if ($null -ne $excel) {
        try { $excel.Quit() } catch { }
    }
    Start-Sleep -Milliseconds 250
    $after = @(Get-Process EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    foreach ($procId in $after) {
        if ($before -notcontains $procId) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($ok) { exit 0 } else { exit 1 }
