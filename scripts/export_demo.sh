#!/usr/bin/env bash
# Export a full working VetDoc demo for laptop-to-laptop transfer.
#
# Produces ~/vetdoc-transfer/ containing everything needed to bring up the
# stack on another machine WITHOUT re-parsing: git history (bundle), secrets
# (.env), the parsed-corpus bind mount (data/), and at-rest copies of the
# postgres / chroma / neo4j docker volumes (the actual ingested state).
#
# Docker daemon must be RUNNING but the stack must be DOWN (volumes at rest =
# consistent copy, no pg_dump needed). Run `docker compose down` first if up.
#
# Usage:
#   bash scripts/export_demo.sh              # data + 3 DB volumes (~2.5-3.5 GB)
#   bash scripts/export_demo.sh --with-models # + hf_cache (e5-large+Docling, +~6 GB)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${HOME}/vetdoc-transfer"
PROJECT="vetdoc"
WITH_MODELS=0
[[ "${1:-}" == "--with-models" ]] && WITH_MODELS=1

echo "==> Preflight"
docker info >/dev/null 2>&1 || { echo "ERROR: Docker daemon not running. Start Docker Desktop."; exit 1; }
if docker compose -p "$PROJECT" ps -q 2>/dev/null | grep -q .; then
  echo "ERROR: stack '$PROJECT' is UP. Run 'docker compose down' first (volumes must be at rest)."; exit 1
fi

rm -rf "$OUT"; mkdir -p "$OUT/volumes"
echo "==> Output: $OUT"

echo "==> 1/4 git bundle (fresh, all branches)"
git -C "$REPO" bundle create "$OUT/vetdoc-diplom.bundle" --all

echo "==> 2/4 .env (secrets) + import script"
cp "$REPO/.env" "$OUT/.env"
cp "$REPO/scripts/import_demo.sh" "$OUT/import_demo.sh"

echo "==> 3/4 data/ (parsed corpus + source PDFs)"
tar czf "$OUT/data.tar.gz" -C "$REPO" data

echo "==> 4/4 docker volumes (at-rest copy)"
vols=(postgres_data chroma_data neo4j_data)
[[ $WITH_MODELS -eq 1 ]] && vols+=(hf_cache)
for v in "${vols[@]}"; do
  full="${PROJECT}_${v}"
  if docker volume inspect "$full" >/dev/null 2>&1; then
    echo "    - $full"
    docker run --rm -v "${full}:/v:ro" -v "$OUT/volumes:/backup" alpine \
      tar czf "/backup/${v}.tar.gz" -C /v . 2>/dev/null
  else
    echo "    - $full  (MISSING — skipped; stack may never have run)"
  fi
done

echo "==> Manifest + checksums"
( cd "$OUT" && find . -type f ! -name MANIFEST.sha256 -exec shasum -a 256 {} \; > MANIFEST.sha256 )

echo
echo "==> DONE. Package contents:"
du -ah "$OUT" | sort -rh | head -20
echo
echo "Total: $(du -sh "$OUT" | cut -f1)"
echo
echo "Next: AirDrop the whole folder  $OUT  to the target Mac,"
echo "then run scripts/import_demo.sh there (it's inside the bundle)."
