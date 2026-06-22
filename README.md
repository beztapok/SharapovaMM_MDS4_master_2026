# VetDoc QA Pipeline

Agentic RAG-система для підтримки прийняття рішень у ветеринарній телемедицині: QA-контроль розпізнавання документів, гібридний пошук (вектор + граф знань) та LLM-агент із багаторівневим refusal-механізмом і grounding-валідацією.

## Стек

| Шар | Технології |
|---|---|
| Backend | Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Pydantic v2 · Celery |
| Парсинг | Docling (IBM) · Tesseract OCR (`eng+ukr`) · `pdftoppm` для PNG-preview |
| Чанкінг / Embedding | LangChain text splitters · sentence-transformers (`multilingual-e5-large`) |
| Сховища | PostgreSQL 16 · Redis 7 · ChromaDB |
| Frontend | React 19 · TypeScript · Vite · Tailwind v4 · shadcn/ui · TanStack Table/Query |
| Інфра | Docker Compose · macOS Apple Silicon |

## Quick start

```bash
cp .env.example .env
make setup              # up + wait healthy + migrate + download embedding model
```

Після `setup`:

| Сервіс | URL |
|---|---|
| Frontend (Vite dev) | http://localhost:5173 |
| Backend (FastAPI) | http://localhost:8000/docs |
| ChromaDB | http://localhost:8001/api/v2/heartbeat |
| Flower (Celery monitor) | http://localhost:5555 |

## Demo access (Basic Auth)

Розгорнуте demo тимчасово закрите через nginx HTTP Basic Auth — це **тимчасовий gatekeeper**, доки не буде побудовано повноцінний RBAC-модуль. Захист на рівні сервера (`auth_basic` у `apps/frontend/nginx.conf`) накриває SPA, `/api` та `/api/agent`, а також закриває прямий доступ до опублікованого порту 8080.

Облікові дані лежать у `apps/frontend/.htpasswd` (apr1-хеш, у `.gitignore`, монтується read-only у frontend-контейнер за шляхом `/etc/nginx/.htpasswd` через docker-compose). Файл має бути world-readable (`chmod 644`), щоб nginx worker міг його прочитати.

Щоб задати або змінити пароль (без перезбірки образу):

```bash
printf 'vetdoc:%s\n' "$(openssl passwd -apr1 'YOUR_PASSWORD')" > apps/frontend/.htpasswd
chmod 644 apps/frontend/.htpasswd
docker compose -f docker-compose.yml restart frontend
```

(для додаткових користувачів додавайте нові рядки `user:hash`).

> **Note:** Basic Auth — це єдиний спільний обліковий запис, а не рольовий доступ: будь-хто, хто залогінився, отримує повний доступ. Він лише тримає відкритий інтернет осторонь, доки не з'явиться RBAC.

## Команди

| Команда | Що робить |
|---|---|
| `make up` | Підняти стек (без download-моделі) |
| `make down` | Зупинити стек |
| `make logs` | Стрім логів усіх сервісів |
| `make migrate` | `alembic upgrade head` усередині backend |
| `make revision m="add foo"` | `alembic revision --autogenerate` |
| `make download-models` | Прогрів `multilingual-e5-large` (~1.2 ГБ, один раз) |
| `make shell-be` / `make shell-fe` | Bash у backend / sh у frontend |
| `make test-be` | Запустити pytest у backend |
| `make fmt` | `ruff format && ruff check --fix` |

> Frontend nginx віддає `index.html` з `Cache-Control: no-cache`, а хешовані `/assets/*` — як `immutable`, тож redeploy ніколи не лишає браузери на застарілому бандлі (один раз після першого введення заголовка зробіть hard refresh).

## Workflow обробки документа

```
Upload → Parse + Auto-QA → Manual Review → Approve Gate → Chunk → Enrich → Validate → Push to ChromaDB
                                              ▲                                            ▲
                                          ОБОВ'ЯЗКОВИЙ                              Тільки validation_status
                                          GATE (409)                                = "approved"
```

Деталі — у `docs/workflows.md`.

## Структура

```
apps/backend/   FastAPI + Celery workers
apps/frontend/  React 19 + Vite
docs/           Архітектура, конвенції
scripts/        Утиліти (wait-healthy, sync-taxonomy)
data/           Bind-mounted uploads + parsing artifacts (gitignored)
```

## Phase Roadmap

- **Phase 1: QA Pipeline** ✅ — підготовка та верифікація даних, content classifier, QA gate.
- **Phase 2: Agentic RAG** ✅ — LangGraph агент із багаторівневим refusal mechanism
  (clarify / no_data / no_species / grounded) + grounding validation + soft confidence
  warning поверх ChromaDB. Per-intent retrieval (factual/definitional/list/multi_hop),
  page coalescing, hierarchy re-rank, citation extraction `[Title, Section, p.X-Y]`.
- **Phase 3: GraphRAG + Eval** ✅ — Neo4j knowledge graph (565 → 56-condition consolidation
  after taxonomy retag), hybrid U-Retrieval (vector + graph parallel), RAGAS Faithfulness
  benchmark + multi-hop coverage Δ +23.8pp.
- **Phase 4: Corpus Lifecycle** ✅ — source versioning, bilateral conflict resolution UI,
  taxonomy auto-suggest (curator-driven self-tuning, AC-9 PASS end-to-end).

## License

Released under the [MIT License](LICENSE).
