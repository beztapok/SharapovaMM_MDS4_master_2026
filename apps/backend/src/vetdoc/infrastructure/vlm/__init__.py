"""VLM (Vision Language Model) integration via AWS Bedrock.

Describes flowcharts, decision algorithms, microscopy and clinical photographs
that Docling extracts as images but doesn't understand. The description becomes
a searchable text chunk in the RAG corpus alongside the original caption.

See plan §VLM in /Users/e.sharapov/.claude/plans/vetdoc-qa-pipeline-...md
"""

from vetdoc.infrastructure.vlm.bedrock_client import (
    BedrockVLMClient,
    VLMClientError,
    VLMDisabledError,
    VLMResult,
)
from vetdoc.infrastructure.vlm.prompts import (
    SYSTEM_PROMPT,
    get_prompt_for_kind,
)

__all__ = [
    "BedrockVLMClient",
    "VLMClientError",
    "VLMDisabledError",
    "VLMResult",
    "SYSTEM_PROMPT",
    "get_prompt_for_kind",
]
