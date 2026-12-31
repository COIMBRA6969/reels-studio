$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$ocrType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$fileType = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$streamType = [Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$readMode = [Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime]::Read

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1
} | Select-Object -First 1

function Wait-WinRt($Operation, [Type]$ResultType) {
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait(-1) | Out-Null
    return $task.Result
}

$engine = $ocrType::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'No local Windows OCR language is available.' }
$framesOcr = @(
    foreach ($image in (Get-ChildItem -LiteralPath $env:REELS_CAPTION_OCR_DIRECTORY -Filter 'ocr_*.png' -File | Sort-Object Name)) {
        $file = Wait-WinRt ($fileType::GetFileFromPathAsync($image.FullName)) $fileType
        $stream = Wait-WinRt ($file.OpenReadAsync()) $streamType
        try {
            $decoder = Wait-WinRt ($decoderType::CreateAsync($stream)) $decoderType
            $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) $bitmapType
            try {
                $ocr = Wait-WinRt ($engine.RecognizeAsync($bitmap)) $resultType
                $lines = @(
                    foreach ($line in $ocr.Lines) {
                        $boxes = @($line.Words | ForEach-Object { $_.BoundingRect })
                        if (-not $boxes.Count) { continue }
                        @{ text = $line.Text
                           x = ($boxes.X | Measure-Object -Minimum).Minimum
                           y = ($boxes.Y | Measure-Object -Minimum).Minimum
                           right = ($boxes | ForEach-Object { $_.X + $_.Width } | Measure-Object -Maximum).Maximum
                           bottom = ($boxes | ForEach-Object { $_.Y + $_.Height } | Measure-Object -Maximum).Maximum }
                    }
                )
                @{name = $image.Name; lines = $lines}
            } finally { $bitmap.Dispose() }
        } finally { $stream.Dispose() }
    }
)
ConvertTo-Json -InputObject $framesOcr -Depth 5 -Compress
