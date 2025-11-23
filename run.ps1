# Jalankan Proscraw dengan ffmpeg di PATH lokal (tidak perlu set global).
$ffmpegBin = "C:\Tools\ffmpeg-8.0.1-essentials_build\bin"
if (Test-Path $ffmpegBin) {
    $env:Path = "$ffmpegBin;$env:Path"
} else {
    Write-Warning "Folder ffmpeg tidak ditemukan: $ffmpegBin"
}

cd $PSScriptRoot
.\.venv\Scripts\Activate.ps1
python app.py
