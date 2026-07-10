# ===========================================
# Download spaCy models for offline Docker builds
# ===========================================
# Run this script once to cache models locally
# Models will be used during Docker build instead of downloading

$modelsDir = "$PSScriptRoot\spacy-models"

Write-Host "Downloading spaCy models to: $modelsDir" -ForegroundColor Cyan

# Create directory if not exists
New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null

# Download spaCy models (wheel files) - use full wheel filename
$models = @(
    @{
        name = "en_core_web_sm-3.8.0-py3-none-any"
        url = "https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
    },
    @{
        name = "en_core_web_lg-3.8.0-py3-none-any"
        url = "https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl"
    }
)

foreach ($model in $models) {
    $outputPath = Join-Path $modelsDir "$($model.name).whl"
    
    if (Test-Path $outputPath) {
        Write-Host "Model already exists: $($model.name).whl" -ForegroundColor Yellow
    } else {
        Write-Host "Downloading: $($model.name).whl..." -ForegroundColor Green
        try {
            Invoke-WebRequest -Uri $model.url -OutFile $outputPath -UseBasicParsing
            Write-Host "Downloaded: $($model.name).whl" -ForegroundColor Green
        } catch {
            Write-Host "Failed to download: $($model.name) - $_" -ForegroundColor Red
        }
    }
}

Write-Host "`nDone! Models are cached in: $modelsDir" -ForegroundColor Cyan
Write-Host "Run prepare_build.ps1 before docker-compose build." -ForegroundColor Cyan

