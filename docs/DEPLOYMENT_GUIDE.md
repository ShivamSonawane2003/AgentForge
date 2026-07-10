# Bot Builder Platform — Complete Deployment Guide

> Covers: Docker Compose setup, Nginx reverse proxy, SSL, environment config, and production checklist for both `AF_master` (backend stack) and `jnanic` (legacy frontend).

---

## Table of Contents

1. [Architecture Overview](#1-architecture-overview)
2. [Prerequisites](#2-prerequisites)
3. [Directory Structure](#3-directory-structure)
4. [Environment Configuration](#4-environment-configuration)
5. [AF_master — Docker Deployment](#5-AF_master--docker-deployment)
6. [jnanic — Frontend Deployment](#6-jnanic--frontend-deployment)
7. [Nginx — Production Reverse Proxy](#7-nginx--production-reverse-proxy)
8. [SSL / HTTPS with Let's Encrypt](#8-ssl--https-with-lets-encrypt)
9. [Database Setup & Migration](#9-database-setup--migration)
10. [Service Health Checks](#10-service-health-checks)
11. [Logs & Monitoring](#11-logs--monitoring)
12. [Troubleshooting](#12-troubleshooting)
13. [Production Checklist](#13-production-checklist)

---

## 1. Architecture Overview

```
Internet (HTTPS 443)
        │
        ▼
[Nginx — Reverse Proxy]          Server port 80 / 443
        │
        ├──  /                → AF_frontend (React SPA)     container: bba-frontend   :80
        ├──  /api/            → AF_service (Flask)           container: bba-bot-builder :5000
        ├──  /langgraph/      → AF_langgraph_service (FastAPI) container: bba-langgraph  :8003
        ├──  /mcp/            → AF_mcp_service (FastAPI)     container: bba-mcp        :5006
        └──  /jnanic/         → jnanic (React CRA)          static or container        :3030

Internal Docker Network (bba-network):
  bba-postgres    :5432   — PostgreSQL 15
  bba-redis       :6379   — Redis 7
  bba-qdrant      :6333   — Qdrant vector DB
  bba-mongo       :27017  — MongoDB 7
  bba-monorepo    :5001   — Monorepo bridge
  bba-trigger-worker      — Background worker (no HTTP port)
```

### Production Domains

| Domain | Service |
|--------|---------|
| `jnanic.com` | AF_frontend (admin dashboard) |
| `api.jnanic.com` | AF_service Flask API |
| `langgraph.jnanic.com` | AF_langgraph_service |
| `mcp.jnanic.com` | AF_mcp_service |

> For single-domain deployment (`api.jnanic.com/langgraph`, `/mcp`), use the path-based proxy in `AF_frontend/nginx.conf` — already pre-configured in Docker Compose.

---

## 2. Prerequisites

### Server Requirements

| Component | Minimum | Recommended |
|-----------|---------|-------------|
| OS | Ubuntu 22.04 LTS | Ubuntu 22.04/24.04 LTS |
| CPU | 4 cores | 8 cores |
| RAM | 8 GB | 16 GB |
| Disk | 50 GB SSD | 100 GB SSD |
| Docker | 24.x | latest |
| Docker Compose | v2.x | latest |

### Install Docker & Docker Compose

```bash
# Update and install dependencies
sudo apt update && sudo apt upgrade -y
sudo apt install -y ca-certificates curl gnupg lsb-release

# Add Docker GPG key
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | \
  sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg

# Add Docker repository
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu \
  $(lsb_release -cs) stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

# Install Docker Engine
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin

# Add current user to docker group (avoids sudo)
sudo usermod -aG docker $USER
newgrp docker

# Verify
docker --version
docker compose version
```

### Install Nginx & Certbot

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
```

---

## 3. Directory Structure

```
/opt/botbuilder/               ← recommended deployment root
├── AF_master/
│   ├── docker-compose.yml
│   ├── env.example
│   ├── .env                   ← created from env.example (NOT committed)
│   ├── AF_frontend/
│   │   ├── Dockerfile
│   │   ├── nginx.conf
│   │   └── ...
│   ├── AF_service/
│   │   ├── Dockerfile
│   │   ├── .env               ← service-specific env
│   │   └── ...
│   ├── AF_langgraph_service/
│   │   ├── Dockerfile
│   │   ├── .env
│   │   └── ...
│   ├── AF_mcp_service/
│   │   ├── Dockerfile
│   │   ├── .env
│   │   └── ...
│   └── monorepo/
│       ├── Dockerfile
│       └── ...
└── jnanic/                    ← legacy frontend
    ├── build/                 ← CRA production build output
    └── ...
```

---

## 4. Environment Configuration

### 4.1 Root `.env` (AF_master level)

```bash
cd /opt/botbuilder/AF_master
cp env.example .env
nano .env
```

Fill in all values:

```env
# ── Database ──────────────────────────────────
POSTGRES_USER=postgres
POSTGRES_PASSWORD=CHANGE_ME_STRONG_PASSWORD
POSTGRES_DB=db_botbuilder

# ── Security ──────────────────────────────────
JWT_SECRET_KEY=CHANGE_ME_64_CHAR_RANDOM_STRING
SECRET_KEY=CHANGE_ME_64_CHAR_RANDOM_STRING

# ── LLM API Keys ──────────────────────────────
OPENAI_API_KEY=sk-your-openai-key
ANTHROPIC_API_KEY=your-anthropic-key

# ── LangSmith (optional, for tracing) ─────────
LANGSMITH_API_KEY=your-langsmith-key
LANGCHAIN_TRACING_V2=true
LANGCHAIN_PROJECT=bba-production

# ── MongoDB ───────────────────────────────────
MONGO_DB_NAME=banking_demo
MONGO_INITDB_ROOT_USERNAME=demo_admin
MONGO_INITDB_ROOT_PASSWORD=CHANGE_ME_MONGO_PASS

# ── Google OAuth ──────────────────────────────
GOOGLE_MAPS_API_KEY=your-google-maps-key
OAUTH_REDIRECT_URI=https://jnanic.com/Admin/Tools
OAUTH_CALLBACK_URI=https://api.jnanic.com/oauth2callback

# ── HubSpot ───────────────────────────────────
HUBSPOT_CLIENT_ID=your-hubspot-client-id
HUBSPOT_CLIENT_SECRET=your-hubspot-client-secret
HUBSPOT_REDIRECT_URI=https://jnanic.com/Admin/Tools

# ── CORS ──────────────────────────────────────
CORS_ORIGINS=https://jnanic.com,https://api.jnanic.com

# ── Service URLs (Docker internal) ────────────
BOT_BUILDER_SERVICE_URL=http://bot-builder-service:5000
LANGGRAPH_SERVICE_URL=http://langgraph-service:8003
MCP_SERVICE_URL=http://mcp-service:5006
```

Generate secure random keys:
```bash
# Generate JWT_SECRET_KEY and SECRET_KEY
openssl rand -hex 32
```

### 4.2 AF_service `.env`

```bash
cp /opt/botbuilder/AF_master/AF_service/.env.example \
   /opt/botbuilder/AF_master/AF_service/.env
```

The `docker-compose.yml` overrides key variables from the root `.env` automatically.

### 4.3 AF_langgraph_service `.env`

```bash
cp /opt/botbuilder/AF_master/AF_langgraph_service/env.production \
   /opt/botbuilder/AF_master/AF_langgraph_service/.env
# Then edit with real API keys
nano /opt/botbuilder/AF_master/AF_langgraph_service/.env
```

### 4.4 AF_mcp_service `.env`

```bash
cp /opt/botbuilder/AF_master/AF_mcp_service/env.production \
   /opt/botbuilder/AF_master/AF_mcp_service/.env
nano /opt/botbuilder/AF_master/AF_mcp_service/.env
```

### 4.5 AF_frontend `.env`

The frontend env vars are **baked into the build** via Docker build args. In `docker-compose.yml` the build args are already set:

```yaml
args:
  - VITE_APP_API_URL=https://api.jnanic.com
  - VITE_LANGGRAPH_URL=https://api.jnanic.com/langgraph
  - VITE_MCP_URL=https://api.jnanic.com/mcp
  - VITE_APP_EMBED_DOMAIN=jnanic.com
```

Update these in `docker-compose.yml` before building if your domain differs.

---

## 5. AF_master — Docker Deployment

### 5.1 Clone / Copy Code to Server

```bash
# Option A: Git clone
git clone https://github.com/your-org/botbuilder.git /opt/botbuilder

# Option B: SCP from local machine
scp -r ./AF_master user@your-server:/opt/botbuilder/
```

### 5.2 Place Secret Files

Several services require credential files that are NOT in the repo:

```bash
# Google OAuth client secret (for Gmail / Calendar)
cp client_secret.json /opt/botbuilder/AF_master/AF_service/client_secret.json
cp client_secret.json /opt/botbuilder/AF_master/AF_mcp_service/client_secret.json

# Google OAuth token (if pre-authorized)
cp token.json /opt/botbuilder/AF_master/AF_mcp_service/token.json

# HubSpot OAuth client config
cp hubspot_client.json /opt/botbuilder/AF_master/AF_mcp_service/hubspot_client.json
```

### 5.3 Build & Start All Services

```bash
cd /opt/botbuilder/AF_master

# Build images (first time or after code changes)
docker compose build

# Start all services in detached mode
docker compose up -d

# Watch logs (all services)
docker compose logs -f

# Watch specific service
docker compose logs -f bot-builder-service
```

### 5.4 Verify All Containers Are Running

```bash
docker compose ps
```

Expected output (all should be `Up` / `healthy`):

```
NAME                   STATUS          PORTS
bba-postgres           Up (healthy)    0.0.0.0:5432->5432/tcp
bba-redis              Up (healthy)    0.0.0.0:6379->6379/tcp
bba-qdrant             Up              0.0.0.0:6333->6333/tcp
bba-mongo              Up              0.0.0.0:27017->27017/tcp
bba-mongo-express      Up              0.0.0.0:8081->8081/tcp
bba-bot-builder        Up (healthy)    0.0.0.0:5000->5000/tcp
bba-trigger-worker     Up (healthy)
bba-langgraph          Up (healthy)    0.0.0.0:8003->8003/tcp
bba-mcp                Up (healthy)    0.0.0.0:5006->5006/tcp
bba-frontend           Up (healthy)    0.0.0.0:5173->80/tcp
bba-monorepo           Up              0.0.0.0:5002->5001/tcp
bba-pgadmin            Up              127.0.0.1:8080->80/tcp
```

### 5.5 Rebuild a Single Service

```bash
# After code changes to AF_service only
docker compose build bot-builder-service
docker compose up -d --no-deps bot-builder-service
```

### 5.6 Stop All Services

```bash
docker compose down

# Stop AND remove volumes (WARNING: deletes all data)
docker compose down -v
```

---

## 6. jnanic — Frontend Deployment

`jnanic` is the legacy React CRA frontend. It connects to `https://api.jnanic.com`.

### 6.1 Build Production Bundle

```bash
cd /opt/botbuilder/jnanic

# Set production API endpoint
echo "REACT_APP_HOST_API=https://api.jnanic.com" > .env.production

# Install dependencies
npm install --legacy-peer-deps

# Build
npm run build
# Output: jnanic/build/
```

### 6.2 Option A — Serve via Nginx (Recommended)

Copy the build to Nginx's web root:

```bash
sudo mkdir -p /var/www/jnanic
sudo cp -r /opt/botbuilder/jnanic/build/. /var/www/jnanic/
sudo chown -R www-data:www-data /var/www/jnanic
```

Then configure Nginx (see Section 7).

### 6.3 Option B — Serve via Docker

Create a `Dockerfile` in the `jnanic` directory:

```dockerfile
# jnanic/Dockerfile
FROM node:18-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm install --legacy-peer-deps
COPY . .
ARG REACT_APP_HOST_API=https://api.jnanic.com
ENV REACT_APP_HOST_API=$REACT_APP_HOST_API
RUN npm run build

FROM nginx:alpine
COPY --from=builder /app/build /usr/share/nginx/html
COPY nginx-jnanic.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
```

Create `jnanic/nginx-jnanic.conf`:

```nginx
server {
    listen 80;
    root /usr/share/nginx/html;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }

    location ~* \.(js|css|png|jpg|jpeg|gif|ico|svg|woff|woff2)$ {
        expires 1y;
        add_header Cache-Control "public, immutable";
    }
}
```

Build and run:

```bash
cd /opt/botbuilder/jnanic
docker build -t jnanic-frontend \
  --build-arg REACT_APP_HOST_API=https://api.jnanic.com .
docker run -d --name jnanic -p 3030:80 jnanic-frontend
```

---

## 7. Nginx — Production Reverse Proxy

This Nginx config on the **host machine** routes external HTTPS traffic to Docker containers.

### 7.1 Create Config Files

#### `/etc/nginx/sites-available/jnanic.com`

```nginx
# ─────────────────────────────────────────────────────────────────────────────
# jnanic.com — AF_frontend (admin dashboard React SPA)
# ─────────────────────────────────────────────────────────────────────────────
server {
    listen 80;
    server_name jnanic.com www.jnanic.com;
    # Redirect HTTP → HTTPS
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name jnanic.com www.jnanic.com;

    # SSL certificates (populated by Certbot)
    ssl_certificate     /etc/letsencrypt/live/jnanic.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/jnanic.com/privkey.pem;
    include             /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam         /etc/letsencrypt/ssl-dhparams.pem;

    # Security headers
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-XSS-Protection "1; mode=block" always;

    # Gzip
    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_types text/plain text/css application/json application/javascript
               text/xml application/xml application/xml+rss text/javascript;

    # Proxy to AF_frontend container (port 5173 on host → 80 in container)
    location / {
        proxy_pass         http://localhost:5173;
        proxy_http_version 1.1;
        proxy_set_header   Upgrade $http_upgrade;
        proxy_set_header   Connection 'upgrade';
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_cache_bypass $http_upgrade;

        # Increase timeouts for SSE / streaming
        proxy_read_timeout  3600s;
        proxy_send_timeout  3600s;
    }
}
```

#### `/etc/nginx/sites-available/api.jnanic.com`

```nginx
# ─────────────────────────────────────────────────────────────────────────────
# api.jnanic.com — AF_service (Flask), langgraph, mcp proxied under subpaths
# ─────────────────────────────────────────────────────────────────────────────
server {
    listen 80;
    server_name api.jnanic.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name api.jnanic.com;

    ssl_certificate     /etc/letsencrypt/live/api.jnanic.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.jnanic.com/privkey.pem;
    include             /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam         /etc/letsencrypt/ssl-dhparams.pem;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;

    client_max_body_size 50M;

    # ── LangGraph service (/langgraph/*) ──────────────────────────────────
    location /langgraph/ {
        proxy_pass         http://localhost:8003/;
        proxy_http_version 1.1;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        # SSE streaming support
        proxy_buffering    off;
        proxy_cache        off;
    }

    # ── MCP service (/mcp/*) ─────────────────────────────────────────────
    location /mcp/ {
        proxy_pass         http://localhost:5006/;
        proxy_http_version 1.1;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }

    # ── OAuth callback (/oauth2callback) ──────────────────────────────────
    location /oauth2callback {
        proxy_pass         http://localhost:5000/oauth2callback;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
    }

    # ── Main Flask API (everything else) ─────────────────────────────────
    location / {
        proxy_pass         http://localhost:5000/;
        proxy_http_version 1.1;
        proxy_set_header   Upgrade $http_upgrade;
        proxy_set_header   Connection 'upgrade';
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        proxy_cache_bypass $http_upgrade;
    }
}
```

#### `/etc/nginx/sites-available/qdrant.jnanic.com` (optional, internal access)

```nginx
server {
    listen 80;
    server_name qdrant.jnanic.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name qdrant.jnanic.com;

    ssl_certificate     /etc/letsencrypt/live/qdrant.jnanic.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/qdrant.jnanic.com/privkey.pem;
    include             /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam         /etc/letsencrypt/ssl-dhparams.pem;

    # Restrict to known IPs only
    allow 127.0.0.1;
    # allow YOUR_OFFICE_IP;
    deny all;

    location / {
        proxy_pass http://localhost:6333;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

### 7.2 Enable Sites

```bash
# Enable sites
sudo ln -s /etc/nginx/sites-available/jnanic.com \
           /etc/nginx/sites-enabled/jnanic.com
sudo ln -s /etc/nginx/sites-available/api.jnanic.com \
           /etc/nginx/sites-enabled/api.jnanic.com

# Remove default site
sudo rm -f /etc/nginx/sites-enabled/default

# Test config
sudo nginx -t

# Reload Nginx
sudo systemctl reload nginx
```

### 7.3 Nginx Global Tuning

Edit `/etc/nginx/nginx.conf` and set:

```nginx
worker_processes auto;
worker_rlimit_nofile 65535;

events {
    worker_connections 4096;
    use epoll;
    multi_accept on;
}

http {
    # Timeouts
    keepalive_timeout        65;
    client_header_timeout    60;
    client_body_timeout      60;
    send_timeout             60;

    # Buffer sizes
    client_body_buffer_size     128k;
    client_max_body_size        50m;
    client_header_buffer_size   1k;
    large_client_header_buffers 4 4k;

    # Logging
    access_log /var/log/nginx/access.log combined buffer=16k flush=5s;
    error_log  /var/log/nginx/error.log warn;
}
```

---

## 8. SSL / HTTPS with Let's Encrypt

```bash
# Issue certificates (run after DNS is pointed at your server)
sudo certbot --nginx -d jnanic.com -d www.jnanic.com
sudo certbot --nginx -d api.jnanic.com

# Optional subdomains
sudo certbot --nginx -d qdrant.jnanic.com

# Verify auto-renewal
sudo certbot renew --dry-run

# Cron for auto-renewal (already set by certbot, verify):
sudo systemctl status certbot.timer
```

---

## 9. Database Setup & Migration

### 9.1 First-Time Database Setup

After `docker compose up -d`, wait for postgres to be healthy, then:

```bash
cd /opt/botbuilder/AF_master

# Run seed data (creates tables + initial data)
docker compose exec postgres psql -U postgres -d db_botbuilder \
  -f /dev/stdin < seed_data.sql

# Or restore from backup dump
docker compose exec -T postgres psql -U postgres -d db_botbuilder \
  < db_botbuilder.dump
```

### 9.2 Restore from SQL Backup

```bash
# Copy dump file into container
docker cp db_botbuilder_backup.sql bba-postgres:/tmp/

# Restore
docker compose exec postgres psql \
  -U postgres -d db_botbuilder -f /tmp/db_botbuilder_backup.sql
```

### 9.3 Restore from pg_dump Binary Format

```bash
docker cp db_botbuilder.dump bba-postgres:/tmp/
docker compose exec postgres pg_restore \
  -U postgres -d db_botbuilder --no-owner --role=postgres \
  /tmp/db_botbuilder.dump
```

### 9.4 Run Flask Migrations (if using Alembic)

```bash
docker compose exec bot-builder-service flask db upgrade
```

### 9.5 Access pgAdmin

pgAdmin is available at `http://localhost:8080` (bound to localhost for security).

Use SSH tunnel to access remotely:
```bash
ssh -L 8080:localhost:8080 user@your-server
# Then open http://localhost:8080 in your browser
# Email: shubhamcombatsolution@gmail.com
# Password: admin@123 (change this!)
```

---

## 10. Service Health Checks

### Quick Health Check (all services)

```bash
cd /opt/botbuilder/AF_master

# Check container status
docker compose ps

# Flask API
curl http://localhost:5000/

# LangGraph
curl http://localhost:8003/health

# MCP (FastAPI docs)
curl http://localhost:5006/docs

# Frontend
curl -I http://localhost:5173/

# Qdrant
curl http://localhost:6333/collections

# Redis
docker compose exec redis redis-cli ping
# Expected: PONG

# PostgreSQL
docker compose exec postgres pg_isready -U postgres
```

### External Health Check (after Nginx + SSL)

```bash
curl https://jnanic.com/
curl https://api.jnanic.com/
curl https://api.jnanic.com/langgraph/health
curl https://api.jnanic.com/mcp/docs
```

---

## 11. Logs & Monitoring

### Container Logs

```bash
# All services
docker compose logs -f

# Specific service (last 100 lines)
docker compose logs --tail=100 bot-builder-service
docker compose logs --tail=100 langgraph-service
docker compose logs --tail=100 mcp-service
docker compose logs --tail=100 trigger-worker
```

### Application Log Files

Mapped to host via volumes:

| Service | Host Path |
|---------|-----------|
| AF_service | `./AF_service/logs/` |
| AF_langgraph_service | `./AF_langgraph_service/logs/` |
| AF_mcp_service | `./AF_mcp_service/logs/` |
| monorepo | `./monorepo/logs/` |

```bash
tail -f /opt/botbuilder/AF_master/AF_service/logs/app.log
tail -f /opt/botbuilder/AF_master/AF_langgraph_service/logs/app.log
```

### Nginx Logs

```bash
tail -f /var/log/nginx/access.log
tail -f /var/log/nginx/error.log
```

---

## 12. Troubleshooting

### Container Won't Start

```bash
# View detailed error
docker compose logs --tail=50 <service-name>

# Check if port is already in use
sudo ss -tlnp | grep :5000
```

### Database Connection Refused

```bash
# Check postgres is healthy
docker compose ps postgres
docker compose logs postgres

# Test connection
docker compose exec postgres psql -U postgres -d db_botbuilder -c "SELECT 1;"
```

### Frontend Shows Blank / API 404

1. Verify `VITE_APP_API_URL` build arg was set correctly
2. Check Nginx proxy is forwarding to the right container port
3. Check browser DevTools → Network for the failing request URL

### LangGraph Service OOM (Out of Memory)

```bash
# Check memory usage
docker stats bba-langgraph

# Reduce workers in docker-compose.yml:
# CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8003", "--workers", "1"]
```

### Redis Connection Error

```bash
docker compose exec bot-builder-service \
  python -c "import redis; r = redis.from_url('redis://redis:6379/0'); print(r.ping())"
```

### Trigger Worker Not Processing Jobs

```bash
docker compose logs trigger-worker
# Restart worker
docker compose restart trigger-worker
```

### Nginx 502 Bad Gateway

```bash
# Check the backend container is running
docker compose ps
# Check Nginx can reach the port
curl http://localhost:5000/   # Should respond
# Check Nginx error log
sudo tail -f /var/log/nginx/error.log
```

---

## 13. Production Checklist

### Before First Deploy

- [ ] All API keys filled in `.env` files (OpenAI, Anthropic, LangSmith)
- [ ] Strong passwords generated for `POSTGRES_PASSWORD`, `JWT_SECRET_KEY`, `SECRET_KEY`
- [ ] `client_secret.json` and `token.json` placed in `AF_service/` and `AF_mcp_service/`
- [ ] DNS A records pointing `jnanic.com` and `api.jnanic.com` at server IP
- [ ] SSL certificates issued via Certbot
- [ ] Nginx configs tested with `nginx -t`
- [ ] `pgadmin` default password changed
- [ ] Ports 5432, 6379, 8080, 8081 NOT exposed to public (firewall rules)
- [ ] Firewall allows only ports 80, 443 from public

### Firewall Setup (UFW)

```bash
sudo ufw allow 22/tcp     # SSH
sudo ufw allow 80/tcp     # HTTP
sudo ufw allow 443/tcp    # HTTPS
sudo ufw enable
sudo ufw status
```

### After Each Deployment

- [ ] `docker compose ps` — all containers healthy
- [ ] Health check all service endpoints
- [ ] Test login and bot creation in the frontend
- [ ] Check logs for errors in the first 5 minutes

### Backup Strategy

```bash
# Daily PostgreSQL backup (add to cron)
docker compose exec -T postgres pg_dump -U postgres db_botbuilder \
  | gzip > /opt/backups/db_$(date +%Y%m%d).sql.gz

# Keep last 7 days
find /opt/backups -name "db_*.sql.gz" -mtime +7 -delete

# Crontab entry (runs at 2am daily)
# 0 2 * * * cd /opt/botbuilder/AF_master && docker compose exec -T postgres pg_dump -U postgres db_botbuilder | gzip > /opt/backups/db_$(date +%Y%m%d).sql.gz
```

---

## Quick Reference — Common Commands

```bash
# Start everything
cd /opt/botbuilder/AF_master && docker compose up -d

# Stop everything
docker compose down

# Rebuild and restart one service
docker compose build <service> && docker compose up -d --no-deps <service>

# Tail all logs
docker compose logs -f

# Run a command in a container
docker compose exec bot-builder-service bash

# Check all container health
docker compose ps

# Nginx reload (after config change)
sudo nginx -t && sudo systemctl reload nginx

# Renew SSL
sudo certbot renew

# Backup DB
docker compose exec -T postgres pg_dump -U postgres db_botbuilder > backup.sql
```

---

*Documentation — Bot Builder Platform v1.0 | June 2026*

