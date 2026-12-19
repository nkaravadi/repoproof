"""Minimal SubQ API client (stdlib only).

Set SUBQ_API_KEY in the environment for live runs. The key is read from
the environment only and is never stored in this repo. Models: SubQ
Savant and SubQ Snap from Subquadratic (https://subq.ai).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

BASE = "https://api.subq.ai/v1"
SAVANT_MODEL = "subq-savant-1.4"
SNAP_MODEL = "subq-snap-1.3"


class SubQError(RuntimeError):
    pass


def live_available() -> bool:
    if os.environ.get("SUBQ_API_KEY"):
        return True
    if os.environ.get("SUBQ_VIA_CONNECTOR") == "1":
        try:
            import sys
            sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
            import dynamic_credentials  # noqa: F401
            return True
        except Exception:
            return False
    return False


def _post(path: str, payload: dict, timeout: int) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    key = os.environ.get("SUBQ_API_KEY")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    elif os.environ.get("SUBQ_VIA_CONNECTOR") == "1":
        import sys
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import add_surrogate_to_request
        add_surrogate_to_request(req, "custom.subq", allowed_hosts=["api.subq.ai"])
    else:
        raise SubQError("SUBQ_API_KEY is not set")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:500]
        raise SubQError(f"HTTP {e.code} on {path}: {body}") from e
    except urllib.error.URLError as e:
        raise SubQError(f"network error on {path}: {e}") from e


def savant_chat(prompt: str, timeout: int = 1800, max_tokens: int = 48000) -> tuple[str, dict]:
    """One long-context Savant request. Returns (content, usage).

    Streamed: a non-streamed
    request gets its connection closed by the gateway before the answer
    arrives (observed 2026-12-12 on a ~750K-token prompt). Streaming
    keeps bytes flowing and the connection alive.
    """
    payload = {
        "model": SAVANT_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
    }
    # Documented SubQ controls (docs.subq.ai, checked 2026-12-16):
    # reasoning_effort low|high|max (default high; low is unproven
    # for adjudication quality here, so opt-in only)
    # and prompt_cache_key for a shared prompt prefix. No numeric
    # thinking budget exists; temperature must be omitted or 1.
    effort = os.environ.get("REPOPROOF_REASONING_EFFORT", "").lower()
    if effort in ("low", "high", "max"):
        payload["reasoning_effort"] = effort
    if os.environ.get("REPOPROOF_PROMPT_CACHE_KEY"):
        payload["prompt_cache_key"] = os.environ[
            "REPOPROOF_PROMPT_CACHE_KEY"]
    req = urllib.request.Request(
        BASE + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    key = os.environ.get("SUBQ_API_KEY")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    elif os.environ.get("SUBQ_VIA_CONNECTOR") == "1":
        import sys
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import add_surrogate_to_request
        add_surrogate_to_request(req, "custom.subq", allowed_hosts=["api.subq.ai"])
    else:
        raise SubQError("SUBQ_API_KEY is not set")
    parts: list[str] = []
    usage: dict = {}
    finish_reason = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices", []):
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta", {}).get("content")
                    if delta:
                        parts.append(delta)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:500]
        raise SubQError(f"HTTP {e.code} on /chat/completions: {body}") from e
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise SubQError(f"network error on /chat/completions: {e}") from e
    # Recorded even when the API supplies none (None = not supplied, not
    # "stop"). Only "length" refuses: an unknown benign label must not
    # break live runs this client has never seen it on. Length is checked
    # before emptiness, and its message carries no token count and none
    # of the substrings callers retry on ("429", "rate", "concurrent",
    # "no content"), so a truncated answer is never silently re-rolled.
    usage = {**usage, "finish_reason": finish_reason}
    if finish_reason == "length":
        raise SubQError(
            "Savant stream stopped at the output limit "
            "(finish_reason=length); refusing the truncated answer, "
            "no automatic retry")
    if not parts:
        raise SubQError("Savant stream returned no content")
    return "".join(parts), usage


def snap_decide(state: str, questions: dict, timeout: int = 120) -> dict:
    """One Snap decision request. questions: name -> {type, instructions, criteria}.

    Types: "noul" (yes/no probability), "choice" (probability per option),
    "score" (weighted rating over ordered levels). Returns answers dict.
    """
    out = _post("/systemone", {
        "model": SNAP_MODEL,
        "state": state,
        "questions": questions,
    }, timeout=timeout)
    return out.get("answers", {})
