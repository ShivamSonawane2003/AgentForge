#!/bin/bash
# ===========================================
# Prepare build - Copy cached models to service folders
# ===========================================
# Run this before docker-compose build to use cached models

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
MODELS_SOURCE="$SCRIPT_DIR/spacy-models"
MODELS_TARGET="$ROOT_DIR/AF_service/spacy-models"

echo "Preparing build with cached dependencies..."

# Create target directory
mkdir -p "$MODELS_TARGET"

# Check if source models exist
if ls "$MODELS_SOURCE"/*.whl 1>/dev/null 2>&1; then
    echo "Found cached spaCy models. Copying to AF_service..."
    cp "$MODELS_SOURCE"/*.whl "$MODELS_TARGET/"
    echo "Models copied successfully!"
else
    echo "No cached models found in ext-dep/spacy-models/"
    echo "Docker will download models during build."
    echo ""
    echo "To cache models locally, run:"
    echo "  ./download_models.sh"
fi

echo ""
echo "Ready to build! Run:"
echo "  DOCKER_BUILDKIT=1 docker-compose build"


