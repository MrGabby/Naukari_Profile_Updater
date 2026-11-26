# Ollama Agent Integration Guide
## Auto-answering Naukri Screening Questions with a Local LLM

---

## 1. What This Does

Currently, when Naukri shows a screening question (e.g. *"Do you have AWS experience?"*),
the bot looks it up in `qa.json`. If the question isn't there, it saves it to `pending`
and **stops applying** for that job.

After this integration, the fallback chain becomes:

```
Question arrives
      │
      ▼
1. Look up qa.json (exact / fuzzy match)   ──► Found → use it
      │ Not found
      ▼
2. Ask local Ollama LLM (with your JSON as context)  ──► Answer → save + use it
      │ Ollama unavailable / no confident answer
      ▼
3. Original behaviour: save to pending, skip that job
```

No internet, no cloud API key, no MCP server needed — Ollama runs entirely on your Mac.

---

## 2. What You Need

### Ollama URL
Your local Ollama server exposes a simple REST API:
```
Base URL : http://localhost:11434
Chat API : http://localhost:11434/api/chat
Models   : http://localhost:11434/api/tags
```

**Test it right now:**
```bash
curl http://localhost:11434/api/tags
```
You should see a JSON list of your installed models.

### Recommended Models (pick one)

| Model | Pull command | RAM needed |
|---|---|---|
| `llama3.2:3b` | `ollama pull llama3.2:3b` | ~4 GB |
| `llama3.1:8b` | `ollama pull llama3.1:8b` | ~8 GB |
| `mistral:7b`  | `ollama pull mistral:7b`  | ~8 GB |
| `phi3:mini`   | `ollama pull phi3:mini`   | ~2 GB |

> [!TIP]
> For pure Q&A with a fixed option list, `llama3.2:3b` or `phi3:mini` is fast enough and uses minimal RAM.

### Do You Need an MCP Server?
**No.** Ollama's HTTP API is simple enough to call directly with Python's `requests` library. An MCP server would add unnecessary complexity.

---

## 3. How You Provide Your Data to the Agent

The agent gets your knowledge in **two layers**:

### Layer 1 — System Prompt (always loaded)
The full content of `qa.json` answers section is serialised into the system prompt at startup. This gives the LLM your personal answers for experience, skills, location, notice period, etc.

### Layer 2 — Per-question User Prompt
For each unanswered question, the user prompt includes:
- The exact question text
- The available options (for radio/checkbox/select fields)
- The field type (`text`, `number`, `radio`, `select`, `checkbox`)

**Example of what the agent sees:**
```
SYSTEM:
  You are answering a job application screening question.
  Candidate profile:
  - total experience: 3.25
  - experience in java: 3 years
  - current ctc: 12 LPA
  - expected ctc: 18 LPA
  - notice period: 30 days
  ...

USER:
  QUESTION: "Are you comfortable working in a hybrid model (3 days office)?"
  FIELD TYPE: radio
  OPTIONS: ["Yes", "No", "Open to discussion"]
  Your answer:

AGENT:
  Yes
```

---

## 4. Files to Create / Modify

```
naukri_v2/
├── ollama_agent.py          ← NEW: Ollama HTTP client + prompt builder
├── core.py                  ← MODIFY: QAMaster.__init__ + resolve() fallback
├── workflows.py             ← MODIFY: wire agent into QAMaster construction
├── qa.json           ← your data (already exists, unchanged)
└── config.json              ← ADD: "ollama" section
```

---

## 5. Step-by-Step Implementation

### Step 1 — Install `requests`

```bash
cd "/Users/aman/Desktop/Naukari Jobs Apply  /naukri_v2"
source .venv/bin/activate
pip install requests
```

Add to `requirements.txt`:
```
playwright>=1.42.0,<2
requests>=2.31.0
```

---

### Step 2 — Add Ollama config to `config.json`

Add this block inside the existing JSON object in `config.json`:
```json
"ollama": {
    "enabled": true,
    "url": "http://localhost:11434",
    "model": "llama3.2:3b",
    "timeout_seconds": 30,
    "save_answers": true
}
```

- `enabled` — set `false` to disable without deleting config
- `model` — the exact model name from `ollama list`
- `save_answers` — if `true`, Ollama's answer is written to `qa.json` so it's reused next run

---

### Step 3 — Create `ollama_agent.py`

Create the file `/Users/aman/Desktop/Naukari Jobs Apply  /naukri_v2/ollama_agent.py`:

```python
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
    resume_path = Path(qa_data.get("resume_file", ""))
    if resume_path.exists():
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
```

---

### Step 4 — Modify `core.py`

**4a. Update `QAMaster.__init__` signature** (add `agent` parameter):

Find:
```python
    def __init__(self, path: Path, legacy: Path | None = None):
```
Replace with:
```python
    def __init__(self, path: Path, legacy: Path | None = None,
                 agent=None, save_ollama_answers: bool = True):
        self._agent = agent
        self._save_ollama_answers = save_ollama_answers
```

**4b. Add Ollama fallback inside `resolve()`**

Find the last 3 lines of the `resolve()` method:
```python
        self.data["pending"][question].update(default_answer=answer, answer_source=source)
        write_json(self.path, self.data)
        return answer, source
```

Replace with:
```python
        # ── Ollama fallback ───────────────────────────────────────────────
        if answer is None and self._agent is not None:
            ollama_answer = self._agent.ask(question, kind, options)
            if ollama_answer is not None:
                answer = ollama_answer
                source = "ollama-agent"
                if self._save_ollama_answers:
                    self.data["answers"][question] = answer
                    print(f"[Ollama] Answered and saved: {question!r} → {answer!r}")
        # ─────────────────────────────────────────────────────────────────

        self.data["pending"][question].update(default_answer=answer, answer_source=source)
        write_json(self.path, self.data)
        return answer, source
```

---

### Step 5 — Modify `workflows.py` `main()`

Find (around line 391–392):
```python
    journal = Journal(ROOT / "output")
    qa = QAMaster(ROOT / "qa.json", ROOT / "qa.json")
```

Replace with:
```python
    from ollama_agent import OllamaQAAgent

    journal = Journal(ROOT / "output")

    ollama_cfg = config.get("ollama", {})
    agent = None
    if ollama_cfg.get("enabled", False):
        qa_data = read_json(ROOT / "qa.json")
        agent = OllamaQAAgent.from_config(ollama_cfg, qa_data)
        if agent.is_available():
            print(f"[Ollama] Connected → model: {ollama_cfg.get('model', '?')}")
        else:
            print(f"[Ollama] WARNING: not reachable at {ollama_cfg.get('url')} — running without AI fallback")
            agent = None

    qa = QAMaster(
        ROOT / "qa.json",
        ROOT / "qa.json",
        agent=agent,
        save_ollama_answers=ollama_cfg.get("save_answers", True),
    )
```

---

## 6. How to Add More Context / Your Resume

### Option A — Add entries to `qa.json` answers
Every key-value in `"answers"` is included in the LLM's system prompt automatically:
```json
"answers": {
    "current location": "Pune",
    "preferred work mode": "Hybrid or Remote",
    "open to relocation": "Yes",
    "current ctc": "12 LPA",
    "expected ctc": "18 LPA",
    "notice period": "30 days"
}
```

### Option B — Add free-text profile notes
Add a `"profile_notes"` array to `qa.json`:
```json
"profile_notes": [
    "I am a Java backend developer with 3+ years of professional experience.",
    "I have worked with AWS (EC2, S3, Lambda), Docker, and Kubernetes.",
    "I am AWS certified and prefer backend/full-stack roles.",
    "I am available to join within 30 days of offer."
]
```

### Option C — Point to your resume `.txt` file
Add this to `qa.json` (the file content up to 3000 chars is embedded):
```json
"resume_file": "/Users/aman/Documents/resume.txt"
```

---

## 7. Test Ollama Before Running the Bot

```bash
# 1. Check Ollama is running
curl http://localhost:11434/api/tags

# 2. Manual Q&A test
curl http://localhost:11434/api/chat -d '{
  "model": "llama3.2:3b",
  "stream": false,
  "messages": [
    {"role": "system", "content": "Answer job screening questions. Reply with only the exact option text."},
    {"role": "user", "content": "QUESTION: \"What is your notice period?\"\nFIELD TYPE: radio\nOPTIONS: [\"Immediate\", \"15 days\", \"30 days\", \"60 days\", \"90 days\"]\nYour answer:"}
  ]
}'
# Expected output: {"message": {"content": "30 days"}}

# 3. Test with the bot in dry-run (no real applications)
cd "/Users/aman/Desktop/Naukari Jobs Apply  /naukri_v2"
source .venv/bin/activate
python recommended_jobs.py --dry-run
```

---

## 8. Full Data Flow

```
Naukri shows a screening question
        │
        ▼
  QAMaster.resolve(question, kind, options)
        │
   ┌────▼──────────────────────────────┐
   │  Exact / fuzzy match in           │──► FOUND → answer returned immediately
   │  qa.json "answers"         │
   └───────────────────────────────────┘
        │ NOT FOUND
        ▼
   ┌───────────────────────────────────┐
   │  Default rules / global defaults  │──► FOUND → answer returned
   └───────────────────────────────────┘
        │ NOT FOUND
        ▼
   ┌───────────────────────────────────┐
   │  OllamaQAAgent.ask()              │
   │                                   │
   │  POST http://localhost:11434/     │
   │       api/chat                    │
   │                                   │
   │  System context includes:         │
   │  • All qa.json answers     │
   │  • profile_notes (optional)       │
   │  • resume.txt content (optional)  │
   │                                   │
   │  Per-question context:            │
   │  • question text                  │
   │  • field type (radio/text/etc.)   │
   │  • available options              │
   └───────────────────────────────────┘
        │                 │
   CONFIDENT           UNKNOWN /
   ANSWER              UNAVAILABLE
        │                 │
        ▼                 ▼
  Save to             Original fallback:
  qa.json  →   save to "pending",
  (if enabled)        skip that job
  Apply & continue
```

---

## 9. Troubleshooting

| Problem | Solution |
|---|---|
| `Connection refused` on port 11434 | Run `ollama serve` in a terminal, or open the Ollama macOS app |
| `model not found` | Run `ollama pull llama3.2:3b` |
| Answer doesn't match any option | Switch to a smarter model (`mistral:7b`); partial matching is attempted automatically |
| Too slow (>15s per question) | Use `phi3:mini` — fastest model available |
| `ModuleNotFoundError: requests` | `source .venv/bin/activate && pip install requests` |
| Ollama saved a wrong answer | Delete that key from `qa.json "answers"` section or set `"save_answers": false` |
| Want to test Ollama without running the bot | Use the `curl` commands in Section 7 |

---

## 10. Quick-Start Checklist

- [ ] `ollama serve` is running (or Ollama.app is open)
- [ ] `ollama pull llama3.2:3b` downloaded
- [ ] `pip install requests` in `.venv`
- [ ] `"ollama": { "enabled": true, ... }` added to `config.json`
- [ ] `ollama_agent.py` created (Step 3)
- [ ] `QAMaster.__init__` updated with `agent` parameter (Step 4a)
- [ ] `resolve()` Ollama fallback block added (Step 4b)
- [ ] `workflows.py` `main()` updated to wire the agent (Step 5)
- [ ] `curl` test passes (Section 7)
- [ ] Dry-run passes: `./run_recommended.sh --dry-run`
