"""LLM clients with tool calling: AWS Bedrock (Converse API) and any OpenAI-compatible chat-completions endpoint.

Both adapters speak one canonical message format (Bedrock-like content blocks) so the agent loop is provider independent:
  {"role": "user"|"assistant", "content": [{"text": ...} | {"toolUse": {"id","name","input"}} | {"toolResult": {"id","content","isError"}}]}
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from otflens.config import Settings, get_settings
from otflens.errors import OtfLensError
from otflens.secure import resolve_secret_ref, validate_outbound_url


class LlmError(OtfLensError):
    status_code = 502
    code = "llm_error"


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    extra: dict[str, Any] | None = None  # provider metadata that must be echoed back (Gemini 3 thought signatures)


@dataclass
class LlmTurn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: str = "end_turn"


class LlmClient(Protocol):
    provider: str
    model: str

    def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> LlmTurn: ...


def llm_configured(s: Settings | None = None) -> bool:
    s = s or get_settings()
    if not s.llm_model:
        return False
    if (s.llm_provider or "openai").lower() == "bedrock":
        return True
    return bool(s.llm_endpoint)


def normalize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Providers require the conversation to start with a user turn and alternate roles: merge neighbours, drop a leading assistant."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if not m["content"]:
            continue
        if out and out[-1]["role"] == m["role"]:
            out[-1] = {"role": m["role"], "content": [*out[-1]["content"], *m["content"]]}
        else:
            out.append({"role": m["role"], "content": list(m["content"])})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


# ------------------------------------------------------------------ AWS Bedrock (Converse API)
BEDROCK_HINTS = {
    "AccessDeniedException": "The AWS identity cannot invoke this model. Grant bedrock:InvokeModel on it and enable model access for your account in the Bedrock console (Model access).",
    "ResourceNotFoundException": "The model id was not found in this region, or that model version has reached end of life. Check OTFLENS_LLM_MODEL and OTFLENS_LLM_REGION and pick a current model.",
    "ValidationException": "Bedrock rejected the request. For newer models use an inference-profile id such as 'us.amazon.nova-lite-v1:0' instead of the bare model id, and pick a model that supports tool use.",
    "ThrottlingException": "Bedrock is throttling requests; retry in a moment or raise the account quota.",
    "ModelNotReadyException": "The model is not ready yet; retry shortly.",
    "ExpiredTokenException": "The AWS session token has expired; refresh the credentials.",
    "UnrecognizedClientException": "AWS rejected the access key; verify OTFLENS_LLM_ACCESS_KEY_ID_REF / the credential chain.",
}


class BedrockClient:
    provider = "bedrock"

    def __init__(self, model: str, *, region: str | None = None, profile: str | None = None, access_key: str | None = None, secret_key: str | None = None,
                 session_token: str | None = None, max_tokens: int = 1200, timeout: int = 60, client: Any = None):
        self.model = model
        self.max_tokens = max_tokens
        if client is not None:
            self.client = client
            return
        import boto3
        from botocore.config import Config

        session = boto3.session.Session(profile_name=profile) if profile else boto3.session.Session()
        kwargs: dict[str, Any] = {"region_name": region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1",
                                  "config": Config(read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 3, "mode": "standard"})}
        if access_key and secret_key:
            kwargs.update(aws_access_key_id=access_key, aws_secret_access_key=secret_key)
            if session_token:
                kwargs["aws_session_token"] = session_token
        self.client = session.client("bedrock-runtime", **kwargs)

    @staticmethod
    def _blocks(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for b in content:
            if "text" in b:
                if b["text"].strip():
                    out.append({"text": b["text"]})
            elif "toolUse" in b:
                t = b["toolUse"]
                out.append({"toolUse": {"toolUseId": t["id"], "name": t["name"], "input": t["input"]}})
            elif "toolResult" in b:
                r = b["toolResult"]
                out.append({"toolResult": {"toolUseId": r["id"], "content": [{"text": r["content"] or "(empty)"}], "status": "error" if r.get("isError") else "success"}})
        return out

    def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> LlmTurn:
        from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

        req: dict[str, Any] = {
            "modelId": self.model, "system": [{"text": system}],
            "messages": [{"role": m["role"], "content": self._blocks(m["content"])} for m in normalize_messages(messages)],
            "inferenceConfig": {"maxTokens": self.max_tokens, "temperature": 0.1},
        }
        if tools:
            req["toolConfig"] = {"tools": [{"toolSpec": {"name": t.name, "description": t.description, "inputSchema": {"json": t.schema}}} for t in tools]}
        try:
            resp = self.client.converse(**req)
        except NoCredentialsError as exc:
            raise LlmError("No AWS credentials are available for Bedrock", hint="Set AWS credentials for the server, or OTFLENS_LLM_ACCESS_KEY_ID_REF / OTFLENS_LLM_SECRET_ACCESS_KEY_REF, or use an IAM role.") from exc
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            raise LlmError(f"Bedrock request failed ({code or 'error'})", hint=BEDROCK_HINTS.get(code)) from exc
        except BotoCoreError as exc:
            raise LlmError(f"Cannot reach Bedrock ({type(exc).__name__})", hint="Check the region and network access to bedrock-runtime.") from exc
        content = resp.get("output", {}).get("message", {}).get("content", [])
        text = "".join(b["text"] for b in content if "text" in b).strip()
        calls = [ToolCall(b["toolUse"]["toolUseId"], b["toolUse"]["name"], b["toolUse"].get("input") or {}) for b in content if "toolUse" in b]
        return LlmTurn(text=text, tool_calls=calls, stop=resp.get("stopReason", "end_turn"))


# ------------------------------------------------------------------ OpenAI-compatible chat completions
class OpenAICompatClient:
    provider = "openai"

    def __init__(self, endpoint: str, model: str, *, api_key: str | None = None, max_tokens: int = 1200, timeout: int = 60, client: httpx.Client | None = None):
        validate_outbound_url(endpoint, purpose="LLM endpoint")
        self.url = endpoint if endpoint.rstrip("/").endswith("chat/completions") else endpoint.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.max_tokens = model, api_key, max_tokens
        self.http = client or httpx.Client(timeout=timeout, follow_redirects=False)

    @staticmethod
    def _convert(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in normalize_messages(messages):
            if m["role"] == "assistant":
                text = "".join(b["text"] for b in m["content"] if "text" in b)
                calls = []
                for b in m["content"]:
                    if "toolUse" in b:
                        call = {"id": b["toolUse"]["id"], "type": "function", "function": {"name": b["toolUse"]["name"], "arguments": json.dumps(b["toolUse"]["input"])}}
                        if b.get("extra"):
                            call["extra_content"] = b["extra"]
                        calls.append(call)
                msg: dict[str, Any] = {"role": "assistant", "content": text or None}
                if calls:
                    msg["tool_calls"] = calls
                out.append(msg)
            else:
                for b in m["content"]:
                    if "toolResult" in b:
                        out.append({"role": "tool", "tool_call_id": b["toolResult"]["id"], "content": b["toolResult"]["content"] or "(empty)"})
                text = "\n".join(b["text"] for b in m["content"] if "text" in b)
                if text:
                    out.append({"role": "user", "content": text})
        return out

    def chat(self, system: str, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> LlmTurn:
        body: dict[str, Any] = {"model": self.model, "messages": self._convert(system, messages), "temperature": 0.1, "max_tokens": self.max_tokens}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.schema}} for t in tools]
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = self.http.post(self.url, headers=headers, json=body)
            for delay in (1.5, 4.0):  # transient provider overload
                if r.status_code not in (502, 503, 504):
                    break
                time.sleep(delay)
                r = self.http.post(self.url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise LlmError(f"Cannot reach the LLM endpoint ({type(exc).__name__})", hint="Check OTFLENS_LLM_ENDPOINT and network access.") from exc
        if r.status_code in (401, 403):
            raise LlmError("The LLM endpoint rejected the credentials", hint="Check OTFLENS_LLM_API_KEY_REF.")
        if r.status_code >= 400:
            detail = ""
            try:
                data = r.json()
                err = (data[0] if isinstance(data, list) and data else data).get("error", {})  # Gemini wraps errors in a list
                detail = str(err.get("code") or err.get("type") or err.get("status") or "")[:60]
            except (ValueError, AttributeError, IndexError):
                pass
            if r.status_code == 429:
                quota = "credit" in detail or "quota" in detail
                raise LlmError("The LLM provider refused the request: " + ("no credits/quota left on the account" if quota else "rate limited"),
                               hint="Add credits or raise the quota in the provider's billing settings." if quota else "Retry shortly or lower the request rate.")
            raise LlmError(f"The LLM endpoint returned HTTP {r.status_code}" + (f" ({detail})" if detail else ""), hint="Check the model name and that the model supports tool calling.")
        try:
            msg = r.json()["choices"][0]["message"]
        except (KeyError, IndexError, ValueError) as exc:
            raise LlmError("Unexpected response from the LLM endpoint") from exc
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(c["id"], c["function"]["name"], args if isinstance(args, dict) else {}, c.get("extra_content") or None))
        return LlmTurn(text=(msg.get("content") or "").strip(), tool_calls=calls, stop="tool_use" if calls else "end_turn")


def make_client(resolve=None, settings: Settings | None = None) -> LlmClient:
    s = settings or get_settings()
    if not llm_configured(s):
        raise LlmError("No language model is configured", hint="Set OTFLENS_LLM_PROVIDER, OTFLENS_LLM_MODEL (and OTFLENS_LLM_ENDPOINT for OpenAI-compatible servers).")

    def ref(v: str | None) -> str | None:
        if not v:
            return None
        if resolve is None:
            return resolve_secret_ref(v)
        return resolve(v)

    if (s.llm_provider or "openai").lower() == "bedrock":
        return BedrockClient(s.llm_model or "", region=s.llm_region, profile=s.llm_aws_profile, access_key=ref(s.llm_access_key_id_ref),
                             secret_key=ref(s.llm_secret_access_key_ref), session_token=ref(s.llm_session_token_ref), max_tokens=s.llm_max_tokens,
                             timeout=s.llm_timeout_seconds)
    return OpenAICompatClient(s.llm_endpoint or "", s.llm_model or "", api_key=ref(s.llm_api_key_ref), max_tokens=s.llm_max_tokens, timeout=s.llm_timeout_seconds)
