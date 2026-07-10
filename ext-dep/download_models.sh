#!/bin/bash
# ===========================================
# Download spaCy models for offline Docker builds
# ===========================================
# Run this script once to cache models locally
# Models will be used during Docker build instead of downloading

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODELS_DIR="$SCRIPT_DIR/spacy-models"

echo "Downloading spaCy models to: $MODELS_DIR"

# Create directory if not exists
mkdir -p "$MODELS_DIR"

# Download spaCy models (wheel files)
declare -A models=(
    ["en_core_web_sm-3.8.0"]="https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
    ["en_core_web_lg-3.8.0"]="https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl"
)

for model in "${!models[@]}"; do
    output_path="$MODELS_DIR/${model}.whl"
    
    if [ -f "$output_path" ]; then
        echo "Model already exists: $model"
    else
        echo "Downloading: $model..."
        curl -L -o "$output_path" "${models[$model]}"
        if [ $? -eq 0 ]; then
            echo "Downloaded: $model"
        else
            echo "Failed to download: $model"
        fi
    fi
done

echo ""
echo "Done! Models are cached in: $MODELS_DIR"
echo "These will be used during Docker build instead of downloading."


