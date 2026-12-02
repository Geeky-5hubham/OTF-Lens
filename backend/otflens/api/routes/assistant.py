from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from otflens.api.deps import audit, get_db, perm
from otflens.api.routes.tables import ct_dep
from otflens.db.models import User
from otflens.services import assistant, file_tree, resolver
from otflens.services.job_handlers import diagnostics_for

router = APIRouter(prefix="/api/v1/tables/{table_ref}", tags=["file tree & assistant"])


@router.get("/file-tree", summary="Physical lineage tree: metadata file -> manifest list -> manifests -> data/delete files (lazy, paginated)")
def get_file_tree(table_ref: str, node: str | None = None, snapshot_id: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                  ct=Depends(ct_dep)):
    return file_tree.children(ct.handle, node, snapshot_id, offset, limit)


@router.get("/file-tree/diagram", summary="Architecture diagram data: catalog -> metadata files (+snapshots) -> manifest lists -> manifests -> data-file stacks")
def get_layout_graph(table_ref: str, snapshots: int = Query(6, ge=1, le=12), metadata_versions: int = Query(3, ge=1, le=5), ct=Depends(ct_dep)):
    return file_tree.layout_graph(ct.handle, max_snapshots=snapshots, metadata_versions=metadata_versions)


class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=4000)


class AskIn(BaseModel):
    message: str = Field(min_length=1, max_length=assistant.MAX_QUESTION)
    snapshot_id: str | None = None
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)


@router.get("/assistant/status", summary="Assistant mode: rule-based (default) or language-model agent")
def assistant_status(table_ref: str, _: User = Depends(perm("tables:read"))):
    from otflens.config import get_settings

    s = get_settings()
    on = assistant.llm_enabled()
    return {"mode": "llm" if on else "rules", "provider": (s.llm_provider if on else None), "model": s.llm_model if on else None,
            "note": ("An AI model decides which read-only lookups to run on this table and phrases the answer. Table metadata (names, counts, paths) is sent to the model service."
                     if on else "Answers are computed from this table's metadata by rules; no data leaves OTF Lens.")}


@router.post("/assistant", summary="Ask a question about this table (answers are grounded in measured metadata)")
def ask(table_ref: str, body: AskIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("tables:read")), ct=Depends(ct_dep)) -> dict[str, Any]:
    def diag(include_storage: bool) -> dict[str, Any]:
        return diagnostics_for(db, user, table_ref, include_storage=include_storage)

    ctx = assistant.AssistantContext(
        handle=ct.handle, message=body.message, snapshot_id=body.snapshot_id, history=[m.model_dump() for m in body.history], diagnostics=diag,
        thresholds=resolver.thresholds(db), resolve=resolver.resolver_for(db))
    out = assistant.ask(ctx)
    audit(db, request, user, "assistant.ask", target_type="table", target=table_ref,
          details={"intent": out["intent"], "mode": out["mode"], "model": out.get("model"), "tools": [t["tool"] for t in out.get("tool_trace", [])], "question": body.message[:200]})
    return out


admin_router = APIRouter(prefix="/api/v1", tags=["admin"])


@admin_router.post("/admin/assistant/test", summary="Check the configured language model (credentials, model id, tool use) with a tiny request")
def test_llm(db: Session = Depends(get_db), user: User = Depends(perm("admin:settings"))):
    from otflens.services.llm import LlmError, ToolSpec, make_client

    if not assistant.llm_enabled():
        raise LlmError("No language model is configured", hint="Set OTFLENS_LLM_PROVIDER=bedrock and OTFLENS_LLM_MODEL (see API.md), then restart the API.")
    client = make_client(resolver.resolver_for(db))
    ping = ToolSpec("ping", "Call this tool with value 'pong'.", {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]})
    turn = client.chat("You are a connectivity test. Call the ping tool once.", [{"role": "user", "content": [{"text": "Call ping with value pong."}]}], [ping])
    return {"ok": True, "provider": client.provider, "model": client.model, "tool_use_supported": bool(turn.tool_calls), "reply": turn.text[:200]}
