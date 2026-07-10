# External Dependencies Cache

This folder caches large dependencies (like spaCy models) to speed up Docker builds.

## Setup (One-time)

### Windows (PowerShell)
```powershell
.\download_models.ps1
```

### Linux/Mac
```bash
chmod +x download_models.sh
./download_models.sh
```

## Before Docker Build

Copy cached models to the service folder:

### Windows (PowerShell)
```powershell
.\prepare_build.ps1
```

### Linux/Mac
```bash
./prepare_build.sh
```

## How it works

1. **download_models.ps1/sh** - Downloads spaCy model wheels to `ext-dep/spacy-models/`
2. **prepare_build.ps1/sh** - Copies models to `AF_service/spacy-models/` before Docker build
3. **Dockerfile** - Checks for local models, uses them if found, otherwise downloads from GitHub

## Cached Models

- `en_core_web_sm-3.8.0.whl` (~12 MB)
- `en_core_web_lg-3.8.0.whl` (~560 MB)

Total savings per build: **~570 MB** when models are cached locally.


