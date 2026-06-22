"""AWS Bedrock VLM client (Converse API).

Wraps boto3 with the small set of features VetDoc needs:
  - PIL.Image input → PNG bytes → Converse multimodal message
  - Token usage + cost extraction
  - Boilerplate preamble stripping ("Звичайно. Ось опис..." / "Here's a...")

Converse API is used instead of invoke_model — single shape across providers
(Anthropic Claude, Amazon Nova, Google Gemma) and Bedrock-recommended default.
"""

from __future__ import annotations

import io
import json
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from botocore.config import Config
from botocore.exceptions import ClientError, NoCredentialsError

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage

logger = logging.getLogger(__name__)


# Approximate Bedrock on-demand pricing (USD per 1M tokens, input/output).
# Used for IngestionRun cost reporting; bills against actual usage.
_PRICES: dict[str, tuple[float, float]] = {
    "google.gemma-3-27b-it":                       (0.20, 0.60),
    "google.gemma-3-12b-it":                       (0.10, 0.30),
    "google.gemma-3-4b-it":                        (0.05, 0.15),
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": (1.00, 5.00),
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0":(3.00, 15.00),
    "amazon.nova-lite-v1:0":                       (0.06, 0.24),
    "amazon.nova-pro-v1:0":                        (0.80, 3.20),
    "us.amazon.nova-2-lite-v1:0":                  (0.06, 0.24),
    "qwen.qwen3-vl-235b-a22b":                     (0.30, 1.20),
}


# Strip language-model preambles from the description text. Gemma starts with
# "Звичайно. Ось опис..." / "Here's a description...", Qwen with "На зображенні —".
# Trailing punctuation varies (`.`, `:`, sometimes `,\n`), so we accept any of
# them. These add no medical value and clutter retrieval. Pattern matches a
# single preamble sentence (or one Markdown heading) at the very top.
_PREAMBLE_RE = re.compile(
    r"^\s*("
    r"(?:Звичайно|Конечно|Certainly|Sure|Here'?s|Below|Of course)"
    r"[^.\n:]*[.:]\s*\n*"
    r"|"
    r"#+\s+[^\n]+\n+"
    r")",
    re.IGNORECASE,
)


@dataclass
class VLMResult:
    """Output of a single VLM call.

    For narrative-only calls (existing describe_image path), `description`
    holds the plain text and `structure` is None.

    For structured calls (describe_structured), `description` holds the
    narrative field of the VLM JSON, and `structure` holds the parsed
    kind+data dict — or None if the VLM emitted invalid JSON or admitted
    the image did not match the requested kind (soft fallback per Q-SC4).
    """
    description: str
    model_id: str
    input_tokens: int
    output_tokens: int
    stop_reason: str
    latency_seconds: float
    cost_usd: float
    # None on narrative-only calls and on structured calls that fell back.
    # Otherwise: {"kind": "...", "data": {...}} validated by
    # domain.structured_content.parse_structured_content.
    structure: dict | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict:
        return {
            "description": self.description,
            "model_id": self.model_id,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "stop_reason": self.stop_reason,
            "latency_seconds": round(self.latency_seconds, 2),
            "cost_usd": round(self.cost_usd, 6),
            "structure": self.structure,
        }


class VLMDisabledError(RuntimeError):
    """VLM_ENABLED=false — call rejected at the boundary."""


class VLMClientError(RuntimeError):
    """AWS Bedrock returned an error (access denied, throttled, validation, ...)."""


class BedrockVLMClient:
    """Thin wrapper over `bedrock-runtime.Converse`.

    Authentication is delegated entirely to boto3's default chain:
    `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` env vars work, as do
    `AWS_BEARER_TOKEN_BEDROCK` (newer 2025 auth) and IAM instance profiles.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        model_id: str,
        region: str,
        max_tokens: int,
        timeout_seconds: int,
    ):
        self.enabled = enabled
        self.model_id = model_id
        self.region = region
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self._client = None

    def _get_client(self):
        """Lazy boto3 init — don't pay the import cost at module load time and
        don't fail at startup when VLM is disabled."""
        if self._client is None:
            import boto3
            self._client = boto3.client(
                "bedrock-runtime",
                region_name=self.region,
                config=Config(
                    read_timeout=self.timeout_seconds,
                    retries={"max_attempts": 2, "mode": "adaptive"},
                ),
            )
        return self._client

    def describe_image(
        self,
        image: PILImage,
        prompt: str,
        system_prompt: str | None = None,
    ) -> VLMResult:
        """Send a PIL image + prompt to the configured Bedrock model.

        Returns a VLMResult with stripped description + usage + cost. Raises
        VLMDisabledError if VLM_ENABLED=false, VLMClientError on any AWS error.
        """
        import time

        if not self.enabled:
            raise VLMDisabledError(
                "VLM is disabled. Set VLM_ENABLED=true and configure AWS credentials."
            )

        # PIL → PNG bytes (Converse accepts raw bytes; Claude/Gemma both like PNG).
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        img_bytes = buf.getvalue()

        message = {
            "role": "user",
            "content": [
                {"text": prompt},
                {"image": {"format": "png", "source": {"bytes": img_bytes}}},
            ],
        }

        kwargs: dict = {
            "modelId": self.model_id,
            "messages": [message],
            "inferenceConfig": {
                "maxTokens": self.max_tokens,
                # Low temperature: we want faithful description, not creative writing.
                "temperature": 0.1,
            },
        }
        if system_prompt:
            kwargs["system"] = [{"text": system_prompt}]

        t0 = time.time()
        try:
            client = self._get_client()
            response = client.converse(**kwargs)
        except NoCredentialsError as exc:
            raise VLMClientError(
                "AWS credentials not found. Set AWS_ACCESS_KEY_ID + "
                "AWS_SECRET_ACCESS_KEY (or AWS_BEARER_TOKEN_BEDROCK) in .env."
            ) from exc
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "Unknown")
            msg = exc.response.get("Error", {}).get("Message", str(exc))
            logger.error("Bedrock %s: %s — %s", self.model_id, code, msg[:200])
            raise VLMClientError(f"Bedrock {code}: {msg[:200]}") from exc
        latency = time.time() - t0

        # Extract text content; Converse may return multiple blocks (e.g. with
        # tool-use models), we take only text blocks.
        out_msg = response.get("output", {}).get("message", {})
        text_parts = [b["text"] for b in out_msg.get("content", []) if "text" in b]
        raw_text = "\n".join(text_parts).strip()
        text = _PREAMBLE_RE.sub("", raw_text, count=1).strip()

        usage = response.get("usage", {})
        in_tok = int(usage.get("inputTokens", 0))
        out_tok = int(usage.get("outputTokens", 0))
        pin, pout = _PRICES.get(self.model_id, (0.0, 0.0))
        cost = in_tok / 1_000_000 * pin + out_tok / 1_000_000 * pout

        return VLMResult(
            description=text,
            model_id=self.model_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            stop_reason=response.get("stopReason", "unknown"),
            latency_seconds=latency,
            cost_usd=cost,
        )

    def describe_structured(
        self,
        image: PILImage,
        kind: str,
        system_prompt: str | None = None,
    ) -> VLMResult:
        """Send an image with a kind-specific structured prompt and parse the
        VLM's JSON output into {narrative, structure}.

        Validation is **soft** (Q-SC4): if the VLM emits invalid JSON or the
        inner schema does not validate, we return a VLMResult with
        `description = <raw text>` and `structure = None` — never raise.
        Strict validation lives in unit tests via
        `domain.structured_content.parse_structured_content`.

        The VLM is also allowed to set `structure: null` when it judges the
        image does not match the requested kind — same fallback path.
        """
        from vetdoc.infrastructure.vlm.prompts import get_structured_prompt_for_kind
        from vetdoc.domain.structured_content import parse_structured_content
        from pydantic import ValidationError

        prompt = get_structured_prompt_for_kind(kind)
        # Re-use the existing image-call path for tokens/cost/latency tracking.
        result = self.describe_image(image, prompt, system_prompt=system_prompt)

        # `result.description` is the preamble-stripped text. Try to extract a
        # JSON object from it; the prompt asks for raw JSON, but Gemma/Claude
        # occasionally wrap in ```json fences or add stray text.
        parsed_json = _extract_json_object(result.description)
        if parsed_json is None:
            logger.warning(
                "VLM (%s) returned non-JSON for kind=%s — falling back to "
                "narrative-only chunk.", self.model_id, kind,
            )
            return result  # structure stays None

        narrative = str(parsed_json.get("narrative") or "").strip()
        structure = parsed_json.get("structure")

        # VLM explicitly said "this isn't a {kind}" → narrative-only path.
        if structure is None:
            return VLMResult(
                description=narrative or result.description,
                structure=None,
                model_id=result.model_id,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                stop_reason=result.stop_reason,
                latency_seconds=result.latency_seconds,
                cost_usd=result.cost_usd,
            )

        # Validate the structure shape soft-fallback style.
        try:
            parse_structured_content(structure)
        except ValidationError as exc:
            logger.warning(
                "VLM (%s) returned invalid structure for kind=%s "
                "(%d errors) — falling back to narrative-only.",
                self.model_id, kind, len(exc.errors()),
            )
            return VLMResult(
                description=narrative or result.description,
                structure=None,
                model_id=result.model_id,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                stop_reason=result.stop_reason,
                latency_seconds=result.latency_seconds,
                cost_usd=result.cost_usd,
            )

        return VLMResult(
            description=narrative or result.description,
            structure=structure,
            model_id=result.model_id,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            stop_reason=result.stop_reason,
            latency_seconds=result.latency_seconds,
            cost_usd=result.cost_usd,
        )

    def classify_region(
        self,
        image: PILImage,
        system_prompt: str | None = None,
    ) -> dict:
        """Step 1 of the auto-detect flow (specs/phase-1-structured-content).

        Ask the VLM to classify what KIND of content the image contains. Returns
        a dict {kind, confidence, reason, _meta} where _meta carries VLM usage
        (tokens, cost, latency) so the worker can log it alongside the Step 2
        extraction cost.

        Soft fallback: if the VLM returns invalid JSON or an unknown kind, the
        method returns {"kind": "unknown", "confidence": "low", ...} — caller
        should treat that as "default to picture (narrative-only)".
        """
        from vetdoc.infrastructure.vlm.prompts import CLASSIFICATION_PROMPT

        result = self.describe_image(
            image, CLASSIFICATION_PROMPT, system_prompt=system_prompt,
        )
        meta = {
            "model_id": result.model_id,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": result.cost_usd,
            "latency_seconds": result.latency_seconds,
        }

        parsed = _extract_json_object(result.description)
        if not parsed or not isinstance(parsed.get("kind"), str):
            logger.warning(
                "classify_region: VLM returned non-JSON or no `kind` — "
                "falling back to unknown. Raw: %s",
                (result.description or "")[:200],
            )
            return {
                "kind": "unknown", "confidence": "low",
                "reason": "VLM output not parseable", "_meta": meta,
            }

        kind = parsed["kind"].strip().lower()
        confidence = str(parsed.get("confidence", "low")).strip().lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = "low"
        valid_kinds = {
            "paragraph", "table", "section_header", "document_index",
            "flowchart", "chart", "picture",
            "procedure", "matrix", "conditional_dosing", "differential",
            "correlation", "life_cycle", "geographic_distribution",
            "unknown",
        }
        if kind not in valid_kinds:
            logger.warning(
                "classify_region: VLM returned unknown kind %r — falling back",
                kind,
            )
            return {
                "kind": "unknown", "confidence": "low",
                "reason": f"VLM returned unrecognized kind: {kind}",
                "_meta": meta,
            }

        return {
            "kind": kind,
            "confidence": confidence,
            "reason": str(parsed.get("reason", "") or "").strip(),
            "_meta": meta,
        }

    def health_check(self) -> tuple[bool, str]:
        """Ping the model with a tiny text-only message to verify access.

        Returns (ok, detail). Used by GET /api/vlm/health.
        """
        if not self.enabled:
            return False, "VLM disabled (VLM_ENABLED=false)"
        try:
            client = self._get_client()
            client.converse(
                modelId=self.model_id,
                messages=[{"role": "user", "content": [{"text": "ping"}]}],
                inferenceConfig={"maxTokens": 5},
            )
            return True, f"{self.model_id} responsive in {self.region}"
        except (ClientError, NoCredentialsError) as exc:
            return False, f"{type(exc).__name__}: {str(exc)[:200]}"


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json_object(text: str) -> dict | None:
    """Try increasingly forgiving strategies to pull a JSON object from
    raw VLM output. Returns None if no usable object is found.

    Order of attempts:
      1. Plain json.loads on the trimmed text (best case — prompt was respected).
      2. Content between ```json ... ``` fences (Gemma habit).
      3. The first balanced {...} block (last resort).
    """
    s = (text or "").strip()
    if not s:
        return None

    # 1. Plain parse
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass

    # 2. Fenced block
    m = _JSON_FENCE_RE.search(s)
    if m:
        try:
            obj = json.loads(m.group(1))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            pass

    # 3. First balanced {...} — naive but handles "blah blah {...} blah"
    start = s.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                snippet = s[start : i + 1]
                try:
                    obj = json.loads(snippet)
                    return obj if isinstance(obj, dict) else None
                except json.JSONDecodeError:
                    return None
    return None


def build_client_from_settings(settings) -> BedrockVLMClient:
    """Factory that pulls all knobs from Settings — keeps API layer thin."""
    return BedrockVLMClient(
        enabled=settings.vlm_enabled,
        model_id=settings.vlm_model_id,
        region=settings.aws_region,
        max_tokens=settings.vlm_max_tokens,
        timeout_seconds=settings.vlm_timeout_seconds,
    )


__all__ = [
    "BedrockVLMClient",
    "VLMClientError",
    "VLMDisabledError",
    "VLMResult",
    "build_client_from_settings",
]
