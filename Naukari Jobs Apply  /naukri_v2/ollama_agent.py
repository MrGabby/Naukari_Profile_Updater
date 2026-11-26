"""
ollama_agent.py
───────────────
Calls a local Ollama LLM to answer Naukri screening questions that are
not found in qa.json.

No MCP server needed — uses Ollama's plain HTTP REST API at:
  http://localhost:11434/api/chat
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

try:
    import requests
    _REQUESTS_OK = True
except ImportError:
    _REQUESTS_OK = False

logger = logging.getLogger(__name__)


_SYSTEM_TEMPLATE = """\
You are a job application assistant answering screening questions on behalf of \
a software engineer. Use the candidate profile below to answer accurately and \
honestly. Never invent information not present in the profile.

=== CANDIDATE PROFILE ===
{profile}
=========================

Rules:
- For radio/select questions: reply with ONLY the exact text of one option from the list.
- For checkbox questions: reply with a JSON array of exact option texts, e.g. ["Java", "Python"].
- For text questions: reply with a short, direct answer (1-2 sentences max).
- For number questions: reply with ONLY the number (no units).
- For Answer if not Found you can give positive answer like if asked to relocate to delhi and delhi not mention you can answer and Yes and 3 years everywhere. 
- If you are not confident, reply with exactly: UNKNOWN
"""

_USER_TEMPLATE = """\
QUESTION: "{question}"
FIELD TYPE: {kind}
{options_block}
Your answer:"""


def _build_profile(qa_data: dict[str, Any]) -> str:
    lines = []
    for question, answer in qa_data.get("answers", {}).items():
        if answer:
            value = json.dumps(answer) if isinstance(answer, list) else str(answer)
            lines.append(f"- {question}: {value}")
    for note in qa_data.get("profile_notes", []):
        lines.append(f"- {note}")
    resume_file = qa_data.get("resume_file")
    if resume_file:
        resume_path = Path(resume_file)
        if resume_path.is_file():
            lines.append("\n=== RESUME ===")
            lines.append(resume_path.read_text(encoding="utf-8")[:3000])
    return "\n".join(lines) if lines else "(no profile data)"


class OllamaQAAgent:
    """Wraps Ollama /api/chat for single-question Q&A."""

    def __init__(self, base_url: str, model: str, system_prompt: str, timeout: int = 30):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.system_prompt = system_prompt
        self.timeout = timeout
        self._chat_url = f"{self.base_url}/api/chat"

    @classmethod
    def from_config(cls, ollama_cfg: dict[str, Any], qa_data: dict[str, Any]) -> "OllamaQAAgent":
        profile = _build_profile(qa_data)
        system_prompt = _SYSTEM_TEMPLATE.format(profile=profile)
        return cls(
            base_url=ollama_cfg.get("url", "http://localhost:11434"),
            model=ollama_cfg.get("model", "llama3.2:3b"),
            system_prompt=system_prompt,
            timeout=ollama_cfg.get("timeout_seconds", 30),
        )

    def is_available(self) -> bool:
        if not _REQUESTS_OK:
            return False
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def ask(self, question: str, kind: str, options: list[str]) -> str | list[str] | None:
        """
        Returns:
            str        for text / number / radio / select
            list[str]  for checkbox
            None       if unavailable or not confident
        """
        if not _REQUESTS_OK:
            return None

        options_block = f"OPTIONS: {json.dumps(options)}" if options else ""
        user_message = _USER_TEMPLATE.format(
            question=question, kind=kind, options_block=options_block)

        payload = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user",   "content": user_message},
            ],
        }

        try:
            response = requests.post(self._chat_url, json=payload, timeout=self.timeout)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("Ollama request failed: %s", exc)
            return None

        raw = response.json().get("message", {}).get("content", "").strip()
        logger.debug("Ollama raw answer for %r: %r", question, raw)

        if not raw or raw.upper() == "UNKNOWN":
            return None

        if kind == "checkbox":
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed]
            except json.JSONDecodeError:
                pass
            return [x.strip() for x in raw.split(",") if x.strip()]

        if kind in {"radio", "select"} and options:
            raw_norm = raw.strip().lower()
            for opt in options:
                if opt.strip().lower() == raw_norm:
                    return opt
            for opt in options:
                if raw_norm in opt.strip().lower() or opt.strip().lower() in raw_norm:
                    return opt
            logger.warning("Ollama answer %r doesn't match any option in %s", raw, options)
            return None

        return raw
