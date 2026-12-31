param([string]$Arquivo)
# Le o texto de uma imagem com o leitor do proprio Windows. Devolve JSON: linhas com palavras e caixas em pixels.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
[void][Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$como = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Get-Ready($tarefa, $tipo) {
    $nova = $como.MakeGenericMethod($tipo).Invoke($null, @($tarefa)); $nova.Wait() | Out-Null; $nova.Result
}
$leitor = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $leitor) {
    $lingua = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | Select-Object -First 1
    if ($null -eq $lingua) { '{"erro":"sem leitor"}'; exit 0 }
    $leitor = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lingua)
}
$guardado = Get-Ready ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Arquivo)) ([Windows.Storage.StorageFile])
$aberto = Get-Ready ($guardado.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$foto = Get-Ready ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($aberto)) ([Windows.Graphics.Imaging.BitmapDecoder])
$pontos = Get-Ready ($foto.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$lido = Get-Ready ($leitor.RecognizeAsync($pontos)) ([Windows.Media.Ocr.OcrResult])
$linhas = @($lido.Lines | ForEach-Object { , @($_.Words | ForEach-Object {
    [ordered]@{ t = $_.Text; c = @($_.BoundingRect.X, $_.BoundingRect.Y, ($_.BoundingRect.X + $_.BoundingRect.Width), ($_.BoundingRect.Y + $_.BoundingRect.Height)) } }) })
ConvertTo-Json -Compress -Depth 6 @{ linhas = $linhas }
