"""Sprint 0 smoke tests — only verify the skeleton is importable and the
FastAPI app boots. Real agent logic lands in Sprint 1+.
"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_config_loads_with_defaults():
    """AgentSettings must instantiate with .env absent (uses defaults)."""
    from vetdoc_agent.config import get_settings

    # Clear cache so monkey-patched env vars later in suite don't pollute.
    get_settings.cache_clear()
    s = get_settings()

    assert s.agent_port == 8002
    assert s.chroma_collection == "vetdoc_staging"
    # FR-4 default output is UA (closed-set per spec)
    assert s.agent_default_output_language == "uk"
    # Q2 closed: Haiku 4.5 with inference profile prefix
    assert s.agent_llm_model_id.startswith("us.anthropic.claude-haiku-4-5")


def test_fastapi_app_imports_and_registers_health_route():
    """The app must boot without touching DB / Chroma / Bedrock at import time.
    Heavy init lives in lifespan, which TestClient skips unless explicitly
    entered.
    """
    from vetdoc_agent.main import app

    routes = {r.path for r in app.routes}
    assert "/api/agent/health" in routes
    assert "/api/agent/docs" in routes  # custom docs URL for namespace clarity


def test_openapi_schema_renders():
    """OpenAPI must generate — catches Pydantic schema errors early."""
    from vetdoc_agent.main import app

    client = TestClient(app)
    resp = client.get("/api/agent/openapi.json")
    assert resp.status_code == 200
    schema = resp.json()
    assert schema["info"]["title"] == "VetDoc Agent"
    assert "/api/agent/health" in schema["paths"]
