from celery import Celery
from kombu import Queue

from vetdoc.config import get_settings

settings = get_settings()

app = Celery(
    "vetdoc",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "vetdoc.workers.parsing_tasks",
        "vetdoc.workers.embedding_tasks",
        "vetdoc.workers.llm_curator_tasks",
    ],
)

# Дві черги — фізично розділяють важкий парсинг (Docling+OCR)
# і embedding (sentence-transformers). Воркер-сервіси у docker-compose.yml
# запускаються з -Q parsing або -Q embedding.
app.conf.task_queues = (
    Queue("parsing"),
    Queue("embedding"),
)

app.conf.task_default_queue = "parsing"
app.conf.task_acks_late = True
app.conf.worker_prefetch_multiplier = 1
app.conf.task_track_started = True

# Celery + Redis broker visibility_timeout — how long until broker
# considers an in-flight task lost and redelivers it. Default 1 hour
# is too short for our parse_pdf which can run ~2.5h on a 1500-page
# textbook (Small Animal IM). Without this bump:
#   1. parse_pdf runs > 1h
#   2. Redis re-adds task to queue (broker thinks worker died)
#   3. Worker finishes original task at e.g. 2.5h, acks, but the
#      duplicate is already queued
#   4. Worker immediately picks up the duplicate as a "new" task
#   5. parse_pdf restarts, FIRST action wipes parse_pages → loss
#
# Incident 2026-05-25: SAI lost 1608 parse_pages rows after task ran
# 9504 sec; recovered manually via scripts/recover_parsed_from_disk.py.
# 24h timeout covers any realistic per-document parse budget.
app.conf.broker_transport_options = {
    "visibility_timeout": 86400,  # 24 hours, was default 3600 (1h)
}
