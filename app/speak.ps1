# speak.ps1 - synthesize speech with Windows built-in SAPI.
# ASCII only on purpose: Japanese text arrives via a UTF-8 text file.
param(
    [Parameter(Mandatory = $true)][string]$TextFile,
    [Parameter(Mandatory = $true)][string]$OutFile
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$text = [System.IO.File]::ReadAllText($TextFile, [System.Text.Encoding]::UTF8)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
# Prefer a Japanese voice when one is installed; fall back to the default voice.
$ja = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like "ja-*" } | Select-Object -First 1
if ($ja) { $synth.SelectVoice($ja.VoiceInfo.Name) }
$synth.SetOutputToWaveFile($OutFile)
$synth.Speak($text)
$synth.Dispose()
