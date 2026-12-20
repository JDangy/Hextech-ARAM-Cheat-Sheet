$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
try {
    $ocrType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
    $language = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN')
    $engine = $ocrType::TryCreateFromLanguage($language)
    [ordered]@{
        ready = ($null -ne $engine)
        languages = @($ocrType::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
    } | ConvertTo-Json -Compress
} catch {
    [ordered]@{ error = 'ocr-probe-failed' } | ConvertTo-Json -Compress
    exit 1
}
