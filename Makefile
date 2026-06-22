.PHONY: setup up down logs wait-healthy migrate revision download-models \
        shell-be shell-fe shell-agent test-be test-agent fmt build clean \
        agent-cleanup-sessions \
        graph-health graph-build graph-rebuild graph-stats neo4j-cypher \
        auto-tag-relations auto-tag-relations-dry \
        detect-conflicts curate-chroma-payload-sync \
        mine-taxonomy-suggestions flatten-dynamic-aliases \
        ragas-bench ragas-bench-smoke

# ─── Bootstrap ────────────────────────────────────────────────────────────────
setup:
	@test -f .env || cp .env.example .env
	docker compose up -d
	$(MAKE) wait-healthy
	$(MAKE) migrate
	$(MAKE) download-models
	@echo ""
	@echo "✓ Stack ready:"
	@echo "  Frontend:  http://localhost:5173"
	@echo "  Backend:   http://localhost:8000/docs"
	@echo "  Agent:     http://localhost:8002/api/agent/docs"
	@echo "  ChromaDB:  http://localhost:8001/api/v2/heartbeat"
	@echo "  Flower:    http://localhost:5555"

# ─── Daily ────────────────────────────────────────────────────────────────────
up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=200

wait-healthy:
	./scripts/wait-healthy.sh

build:
	docker compose build

clean:
	docker compose down -v

# ─── Database ─────────────────────────────────────────────────────────────────
migrate:
	docker compose exec backend uv run alembic upgrade head
	docker compose exec agent-api uv run alembic upgrade head

revision:
	@if [ -z "$(m)" ]; then echo "Usage: make revision m=\"description\""; exit 1; fi
	docker compose exec backend uv run alembic revision --autogenerate -m "$(m)"

migrate-agent:
	docker compose exec agent-api uv run alembic upgrade head

revision-agent:
	@if [ -z "$(m)" ]; then echo "Usage: make revision-agent m=\"description\""; exit 1; fi
	docker compose exec agent-api uv run alembic revision --autogenerate -m "$(m)"

# ─── Models ───────────────────────────────────────────────────────────────────
download-models:
	@echo "Downloading multilingual-e5-large (~1.2 GB, one-time)..."
	docker compose exec worker-embedding uv run python -c \
		"from sentence_transformers import SentenceTransformer; \
		 SentenceTransformer('intfloat/multilingual-e5-large'); \
		 print('Model cached.')"

# ─── Shells ───────────────────────────────────────────────────────────────────
shell-be:
	docker compose exec backend bash

shell-fe:
	docker compose exec frontend sh

shell-agent:
	docker compose exec agent-api bash

# ─── Quality ──────────────────────────────────────────────────────────────────
test-be:
	docker compose exec backend uv run pytest

test-agent:
	docker compose exec agent-api uv run pytest

# E2E tests run on the host (Playwright needs glibc-based browsers; the
# frontend image is alpine-based which Playwright doesn't support). The
# tests talk to the running stack at :5173 + :8000.
test-e2e:
	cd e2e && npm install --no-audit --no-fund && npx playwright install chromium && npx playwright test

test-e2e-headed:
	cd e2e && npx playwright test --headed

fmt:
	docker compose exec backend uv run ruff format
	docker compose exec backend uv run ruff check --fix

# ─── Operations ──────────────────────────────────────────────────────────────
# Prunes agent_sessions older than AGENT_SESSION_TTL_HOURS (default 24h)
# and cascade-deletes their agent_queries rows. Sprint 6 will also drop
# LangGraph checkpoint rows by thread_id=session_id.
#
# Run from cron daily (host crontab):
#   0 3 * * * cd /opt/vetdoc && make agent-cleanup-sessions >/var/log/vetdoc-cleanup.log 2>&1
agent-cleanup-sessions:
	docker compose exec -T agent-api uv run python -m vetdoc_agent.jobs.cleanup_sessions

# ─── Phase 3: Knowledge Graph ────────────────────────────────────────────────
# Curl the Phase 3 graph health endpoint. Returns nodes/edges count + status.
graph-health:
	@curl -s http://localhost:8002/api/agent/graph/health | python3 -m json.tool

# Sprint 2 — build the knowledge graph from Postgres chunk_metadata into Neo4j.
# Idempotent (MERGE-based). Multi-source edges preserved for Phase 4 history.
#
# Usage:
#   make graph-build           # incremental: MERGE everything
#   make graph-rebuild         # wipe Neo4j first, then full build
#   make graph-build dry=true  # count what would be written, no Neo4j changes
graph-build:
	docker compose exec -T agent-api uv run python /app/scripts/build_graph.py \
		$(if $(dry),--dry-run)

graph-rebuild:
	docker compose exec -T agent-api uv run python /app/scripts/build_graph.py --rebuild

graph-stats:
	@curl -s http://localhost:8002/api/agent/graph/health | python3 -m json.tool

# Drop into a cypher-shell session against the running Neo4j container.
neo4j-cypher:
	docker compose exec neo4j cypher-shell -u $${NEO4J_USER:-neo4j} -p $${NEO4J_PASSWORD:-vetdoc_neo4j_dev}

# Sprint 1 — bulk LLM extraction of chunk_metadata.{drugs,conditions,relations}
# for approved chunks. One-shot pass over the corpus (~$0.05 estimated).
# Idempotent: skips already-tagged chunks; use force=true to override.
#
# Usage:
#   make auto-tag-relations-dry            # project cost, no Bedrock call
#   make auto-tag-relations                # full corpus
#   make auto-tag-relations limit=20       # cap chunks
#   make auto-tag-relations document=<uuid>
#   make auto-tag-relations force=true
auto-tag-relations-dry:
	docker compose exec -T agent-api uv run python /app/scripts/auto_tag_relations.py --dry-run \
		$(if $(document),--document-id $(document)) \
		$(if $(limit),--limit $(limit))

auto-tag-relations:
	docker compose exec -T agent-api uv run python /app/scripts/auto_tag_relations.py \
		$(if $(document),--document-id $(document)) \
		$(if $(limit),--limit $(limit)) \
		$(if $(force),--force) \
		$(if $(max_cost),--max-cost-usd $(max_cost)) \
		$(if $(report),--report-path $(report))

# Sprint 2 — Run the conflict detector against the live graph + Postgres.
# Idempotent — re-runs don't duplicate rows (UNIQUE constraint).
# Usage:
#   make detect-conflicts                       # full corpus
#   make detect-conflicts document=<uuid>       # scope to one doc
detect-conflicts:
	docker compose exec -T agent-api uv run python /app/scripts/detect_conflicts.py \
		$(if $(document),--document-id $(document))

# Sprint 3 — Reconcile Chroma payload `is_deprecated` flag with the
# authoritative Postgres `chunks.deprecated_at` value. Use after
# transient Chroma sync failure from the resolve endpoint.
#   make curate-chroma-payload-sync                # apply drift fixes
#   make curate-chroma-payload-sync dry_run=true   # show drift only
curate-chroma-payload-sync:
	docker compose exec -T agent-api uv run python /app/scripts/curate_chroma_payload_sync.py \
		$(if $(dry_run),--dry-run) \
		$(if $(limit),--limit $(limit))

# Sprint 5 — Mine pending taxonomy_suggestions from approved chunk_metadata.
# Sweeps stale (>60d) pending rows first, then clusters unknown drug/condition
# values. Synchronous; uses the e5 encoder so the first call is ~10s warm-up.
#   make mine-taxonomy-suggestions
mine-taxonomy-suggestions:
	curl -fsSX POST "http://localhost:8002/api/agent/admin/mine-taxonomy-suggestions" \
		-H "Content-Type: application/json" -d '{}' | python3 -m json.tool

# Sprint 5 — Print PR-ready diff for promoting taxonomy_aliases_dynamic rows
# into the static DRUG_ALIASES / CONDITION_ALIASES dicts. Print-only.
#   make flatten-dynamic-aliases
#   make flatten-dynamic-aliases kind=condition since=2026-05-01
flatten-dynamic-aliases:
	docker compose exec -T agent-api uv run python /app/scripts/flatten_dynamic_aliases.py \
		$(if $(kind),--kind $(kind)) \
		$(if $(since),--since $(since))

# Sprint 5 — RAGAS Faithfulness benchmark across 3 retrieval modes.
# Writes scripts/ragas_summary_{tag}.md + scripts/ragas_results_{tag}.json.
# AC-5 verdict (hybrid ≥ 0.93 + multi-hop Δ ≥ 10pp) printed in the .md.
#
# Usage:
#   make ragas-bench tag=baseline
#   make ragas-bench tag=hybrid-tune modes=hybrid limit=10
#   make ragas-bench-smoke              # 2 queries × 3 modes ≈ $0.05
ragas-bench:
	@if [ -z "$(tag)" ]; then echo "Usage: make ragas-bench tag=NAME [modes=vector,graph,hybrid] [limit=N] [max_cost=2.0]"; exit 1; fi
	docker compose exec -T agent-api uv run python /app/scripts/ragas_benchmark.py \
		--tag $(tag) \
		$(if $(modes),--modes $(modes)) \
		$(if $(limit),--limit $(limit)) \
		$(if $(max_cost),--max-cost-usd $(max_cost))

ragas-bench-smoke:
	docker compose exec -T agent-api uv run python /app/scripts/ragas_benchmark.py \
		--tag smoke --limit 2 --max-cost-usd 0.10
