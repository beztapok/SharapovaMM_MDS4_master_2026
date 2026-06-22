#!/usr/bin/env bash
# Restore a full working VetDoc demo on a target Mac from an AirDropped
# ~/vetdoc-transfer/ folder produced by export_demo.sh.
#
# Prereqs on target: Docker Desktop installed + running (>= 8 GiB VM), git,
# make, internet (first `docker compose build` pulls pip/npm deps).
#
# Usage:
#   bash import_demo.sh [/path/to/vetdoc-transfer] [/path/to/clone/Diplom]
set -euo pipefail

PKG="${1:-$HOME/vetdoc-transfer}"
DEST="${2:-$HOME/Diplom}"
PROJECT="vetdoc"

echo "==> Preflight"
docker info >/dev/null 2>&1 || { echo "ERROR: start Docker Desktop first."; exit 1; }
[[ -f "$PKG/vetdoc-diplom.bundle" ]] || { echo "ERROR: bundle not found in $PKG"; exit 1; }

echo "==> Verify checksums"
( cd "$PKG" && shasum -a 256 -c MANIFEST.sha256 >/dev/null ) && echo "    OK"

echo "==> 1/5 clone repo from bundle -> $DEST"
[[ -e "$DEST" ]] && { echo "ERROR: $DEST already exists"; exit 1; }
git clone "$PKG/vetdoc-diplom.bundle" "$DEST"
cd "$DEST"
git checkout main

echo "==> 2/5 restore .env + data/"
cp "$PKG/.env" "$DEST/.env"
tar xzf "$PKG/data.tar.gz" -C "$DEST"

echo "==> 3/5 build images (downloads deps; ~10-15 min, needs internet)"
docker compose -p "$PROJECT" build

echo "==> 4/5 restore docker volumes (BEFORE first up)"
for f in "$PKG"/volumes/*.tar.gz; do
  [[ -e "$f" ]] || continue
  v="$(basename "$f" .tar.gz)"; full="${PROJECT}_${v}"
  echo "    - $full"
  docker volume create "$full" >/dev/null
  docker run --rm -v "${full}:/v" -v "$PKG/volumes:/backup:ro" alpine \
    tar xzf "/backup/${v}.tar.gz" -C /v
done

echo "==> 5/5 bring up stack (NO migrations/setup — state already restored)"
docker compose -p "$PROJECT" up -d

echo
echo "==> DONE. Health checks (give it ~30-60s to settle):"
echo "    curl http://localhost:8000/api/health"
echo "    curl http://localhost:8002/api/agent/health"
echo "    open http://localhost:5173"
echo
echo "If hf_cache was NOT transferred, the agent/embedding containers will"
echo "download e5-large (~1.2 GB) from HuggingFace on first start — wait it out."
