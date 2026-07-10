# Docker Commands & Setup Guide

## Table of Contents
- [Quick Start](#quick-start)
- [First Time Setup](#first-time-setup)
- [SpaCy Models Caching](#spacy-models-caching)
- [Docker Commands](#docker-commands)
- [Database Management](#database-management)
- [Troubleshooting](#troubleshooting)

---

## Quick Start

```powershell
# Start all services (data persists)
docker-compose up -d

# View running containers
docker-compose ps

# Stop all services (data preserved)
docker-compose down

# View logs
docker-compose logs -f bot-builder-service
```

---

## First Time Setup

### 1. Cache SpaCy Models (Optional but Recommended)

This saves ~570MB download on each build.

```powershell
# Download models to cache folder (one-time)
cd ext-dep
.\download_models.ps1

# Copy to build context before building
.\prepare_build.ps1
```

**Linux/Mac:**
```bash
cd ext-dep
chmod +x download_models.sh prepare_build.sh
./download_models.sh
./prepare_build.sh
```

### 2. Build All Services

```powershell
# Enable BuildKit for faster builds with caching
$env:DOCKER_BUILDKIT=1

# Build all services
docker-compose build

# Or build specific service
docker-compose build bot-builder-service
```

### 3. Start Services

```powershell
docker-compose up -d
```

### 4. Load Seed Data (First Time Only)

The seed file is located at: `BBC/seed_data.sql`

```powershell
# Load base data (LLM models, plans, roles)
Get-Content seed_data.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

**Linux/Mac:**
```bash
cat seed_data.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

---

## SpaCy Models Caching

### Folder Structure
```
BBC/
├── ext-dep/
│   ├── spacy-models/           # Cached model files (~570 MB)
│   │   ├── en_core_web_sm-3.8.0-py3-none-any.whl
│   │   └── en_core_web_lg-3.8.0-py3-none-any.whl
│   ├── download_models.ps1     # Downloads models
│   ├── download_models.sh      # Downloads models (Linux/Mac)
│   ├── prepare_build.ps1       # Copies to AF_service before build
│   ├── prepare_build.sh        # Copies to AF_service (Linux/Mac)
│   └── README.md
├── AF_service/
│   └── spacy-models/           # Build context (copied from ext-dep)
└── seed_data.sql               # Database seed file
```

### With Caching (Faster Builds)

```powershell
# 1. Download models once
cd ext-dep
.\download_models.ps1

# 2. Before each build, copy to service folder
.\prepare_build.ps1

# 3. Build (will use local models)
cd ..
$env:DOCKER_BUILDKIT=1
docker-compose build bot-builder-service
```

### Without Caching (Downloads Each Build)

```powershell
# Just build - Docker will download from GitHub
$env:DOCKER_BUILDKIT=1
docker-compose build bot-builder-service
```

---

## Docker Commands

### Starting Services

```powershell
# Start all services in background
docker-compose up -d

# Start specific service
docker-compose up -d bot-builder-service

# Start with logs visible
docker-compose up

# Rebuild and start
docker-compose up -d --build
```

### Stopping Services

```powershell
# Stop all (KEEP data)
docker-compose down

# Stop all (DELETE data - fresh start)
docker-compose down -v

# Stop specific service
docker-compose stop bot-builder-service
```

### Building

```powershell
# Enable BuildKit (faster, with caching)
$env:DOCKER_BUILDKIT=1

# Build all services
docker-compose build

# Build without cache (full rebuild)
docker-compose build --no-cache

# Build specific service
docker-compose build bot-builder-service

# Build specific service without cache
docker-compose build --no-cache bot-builder-service
```

### Viewing Logs

```powershell
# All services
docker-compose logs

# Follow logs (real-time)
docker-compose logs -f

# Specific service
docker-compose logs -f bot-builder-service

# Last 100 lines
docker-compose logs --tail 100 bot-builder-service
```

### Container Management

```powershell
# List running containers
docker-compose ps

# Execute command in container
docker exec -it bba-bot-builder bash

# Execute Python command
docker exec bba-bot-builder python -c "print('Hello')"

# Restart specific service
docker-compose restart bot-builder-service
```

---

## Database Management

### Check Tables

```powershell
# Count tables
docker exec bba-postgres psql -U postgres -d db_botbuilder -c "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public';"

# List all tables
docker exec bba-postgres psql -U postgres -d db_botbuilder -c "\dt"
```

### Load Seed Data

```powershell
# Windows PowerShell
Get-Content seed_data.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

```bash
# Linux/Mac
cat seed_data.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

### Reset Database (Fresh Start)

```powershell
# Stop and remove volumes
docker-compose down -v

# Start fresh
docker-compose up -d

# Wait for healthy status
Start-Sleep -Seconds 30

# Load seed data
Get-Content seed_data.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

### Backup Database

```powershell
# Backup
docker exec bba-postgres pg_dump -U postgres db_botbuilder > backup.sql

# Restore
Get-Content backup.sql | docker exec -i bba-postgres psql -U postgres -d db_botbuilder
```

---

## Environment Variables

### Required Variables (in .env files or docker-compose.yml)

| Variable | Service | Description |
|----------|---------|-------------|
| `SECRET_KEY` | bot-builder | Flask secret key |
| `JWT_SECRET_KEY` | bot-builder | JWT token signing |
| `OPENAI_API_KEY` | all | OpenAI API key |
| `ANTHROPIC_API_KEY` | all | Anthropic API key |

### Service URLs (Auto-configured in Docker)

| Variable | Value |
|----------|-------|
| `SQLALCHEMY_DATABASE_URI` | `postgresql://postgres:postgres123@postgres:5432/db_botbuilder` |
| `REDIS_URL` | `redis://redis:6379/0` |
| `QDRANT_URL` | `http://qdrant:6333` |

---

## Troubleshooting

### Tables Not Created

```powershell
# Check logs for errors
docker logs bba-bot-builder 2>&1 | Select-String "error|exception"

# Manually trigger table creation
docker exec bba-bot-builder python -c "from app import create_app; from app.models import db; app = create_app(); app.app_context().push(); db.create_all(); print('Tables created!')"
```

### Container Not Healthy

```powershell
# Check container status
docker-compose ps

# View detailed logs
docker logs bba-bot-builder

# Restart service
docker-compose restart bot-builder-service
```

### Network Issues During Build

```powershell
# Retry build
docker-compose build bot-builder-service

# Or build with no cache
docker-compose build --no-cache bot-builder-service
```

### Clear Everything and Start Fresh

```powershell
# Nuclear option - removes everything
docker-compose down -v
docker system prune -f

# Rebuild from scratch
$env:DOCKER_BUILDKIT=1
docker-compose build --no-cache
docker-compose up -d
```

---

## Service Ports

| Service | Port | URL |
|---------|------|-----|
| Frontend | 80, 443 | http://localhost |
| Bot Builder API | 5000 | http://localhost:5000 |
| LangGraph Service | 8003 | http://localhost:8003 |
| MCP Service | 5006 | http://localhost:5006 |
| PostgreSQL | 5432 | localhost:5432 |
| Redis | 6379 | localhost:6379 |
| Qdrant | 6333, 6334 | http://localhost:6333 |

---

## Build Time Optimization Summary

| Optimization | Savings |
|--------------|---------|
| SpaCy models cached locally | ~570 MB |
| PyTorch CPU-only version | ~600 MB |
| Removed unused dependencies | ~70 MB |
| BuildKit pip caching | Faster rebuilds |

**Total savings per build: ~1.2 GB**


