# Pipeline de análisis — Portoviejo EE 2026
# Uso: py -3 scripts/run_analysis.ps1  (o cada paso a mano)

$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

Write-Host "1/5 clean_comments"
py -3 src/analyze/clean_comments.py
if (-not $?) { exit 1 }

Write-Host "2/5 tag_candidates"
py -3 src/analyze/tag_candidates.py
if (-not $?) { exit 1 }

Write-Host "3/5 sentiment"
py -3 src/analyze/sentiment.py @args
if (-not $?) { exit 1 }

Write-Host "4/5 metrics"
py -3 src/analyze/metrics.py
if (-not $?) { exit 1 }

Write-Host "5/5 dashboard"
py -3 src/analyze/build_dashboard.py
if (-not $?) { exit 1 }

Write-Host "6/6 informe"
py -3 src/analyze/build_report.py
if (-not $?) { exit 1 }

Write-Host "Listo → dashboard/index.html + report/informe_clima_fb.md"
