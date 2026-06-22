#!/usr/bin/env bash
# Поллінг docker compose ps доки всі сервіси не стануть healthy.
# Виходить з кодом 0 коли всі ОК, 1 при таймауті.
set -euo pipefail

TIMEOUT="${TIMEOUT:-120}"
INTERVAL=2
elapsed=0

# Сервіси з healthcheck (ті, що в docker-compose.yml мають healthcheck:)
SERVICES=(postgres redis chromadb backend)

echo "Waiting up to ${TIMEOUT}s for services to be healthy..."

while [ "$elapsed" -lt "$TIMEOUT" ]; do
    all_healthy=true
    for svc in "${SERVICES[@]}"; do
        # docker compose ps --format json повертає одну json-лінію на сервіс
        status=$(docker compose ps --format json "$svc" 2>/dev/null \
            | python3 -c "import json,sys; d=json.loads(sys.stdin.read() or '{}'); print(d.get('Health', d.get('State', 'unknown')))" \
            || echo "missing")
        if [ "$status" != "healthy" ]; then
            all_healthy=false
            echo "  ${svc}: ${status}"
            break
        fi
    done

    if [ "$all_healthy" = true ]; then
        echo "All services healthy after ${elapsed}s ✓"
        exit 0
    fi

    sleep "$INTERVAL"
    elapsed=$((elapsed + INTERVAL))
done

echo "Timeout after ${TIMEOUT}s waiting for services to be healthy" >&2
docker compose ps
exit 1
