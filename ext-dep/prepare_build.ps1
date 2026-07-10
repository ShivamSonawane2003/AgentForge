# ===========================================
# Prepare build - Copy cached models to service folders
# ===========================================
# Run this before docker-compose build to use cached models

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$modelsSource = Join-Path $scriptDir "spacy-models"
$modelsTarget = Join-Path $rootDir "AF_service\spacy-models"

Write-Host "Preparing build with cached dependencies..." -ForegroundColor Cyan

# Create target directory
New-Item -ItemType Directory -Force -Path $modelsTarget | Out-Null

# Check if source models exist
$sourceModels = Get-ChildItem -Path $modelsSource -Filter "*.whl" -ErrorAction SilentlyContinue

if ($sourceModels) {
    Write-Host "Found cached spaCy models. Copying to AF_service..." -ForegroundColor Green
    foreach ($model in $sourceModels) {
        Copy-Item -Path $model.FullName -Destination $modelsTarget -Force
        Write-Host "  Copied: $($model.Name)" -ForegroundColor Gray
    }
    Write-Host "Models copied successfully!" -ForegroundColor Green
} else {
    Write-Host "No cached models found in ext-dep/spacy-models/" -ForegroundColor Yellow
    Write-Host "Docker will download models during build." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "To cache models locally, run:" -ForegroundColor Cyan
    Write-Host "  .\download_models.ps1" -ForegroundColor White
}

Write-Host ""
Write-Host "Ready to build! Run:" -ForegroundColor Cyan
Write-Host '  $env:DOCKER_BUILDKIT=1; docker-compose build' -ForegroundColor White


