$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = 'utf-8'
$env:PERMITIR_FINALIZACAO = 'true'
$env:CILIA_MARCAR_CONFERIDAS = 'true'
$pythonRobo = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonRobo)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Não foi possível criar o ambiente Python.' }
}
@'
import importlib.util
import sys

modulos = ("playwright", "camoufox", "defusedxml", "tzdata", "pypdf")
sys.exit(any(importlib.util.find_spec(modulo) is None for modulo in modulos))
'@ | & $pythonRobo -
if ($LASTEXITCODE -ne 0) {
    & $pythonRobo -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Não foi possível instalar as dependências.' }
}
$arquivoTokenNbs = Join-Path $PSScriptRoot '.secrets\conference-nbs-token.txt'
if (Test-Path -LiteralPath $arquivoTokenNbs -PathType Leaf) {
    $env:CONFERENCE_NBS_TOKEN = (Get-Content -LiteralPath $arquivoTokenNbs -Raw).Trim()
}
$arquivoTokenConference = Join-Path $PSScriptRoot '.secrets\conference-api-token.txt'
if (Test-Path -LiteralPath $arquivoTokenConference -PathType Leaf) {
    $env:CONFERENCE_API_TOKEN = (Get-Content -LiteralPath $arquivoTokenConference -Raw).Trim()
}
& $pythonRobo -u robo_cilia.py --camoufox --finalizar-entrega --verificar-nota
exit $LASTEXITCODE
