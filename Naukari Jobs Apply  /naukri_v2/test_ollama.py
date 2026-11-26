#!/usr/bin/env python3
"""
test_ollama.py
──────────────
Standalone testing utility to verify your local Ollama LLM integration.
Passes the exact candidate profile from qa.json and tests question answering.

Usage:
  ./test_ollama.sh                                          # Run standard test questions
  ./test_ollama.sh "What is your notice period?" text       # Ask a custom question
  ./test_ollama.sh "Do you know AWS?" radio "Yes,No"        # Ask a single-choice question
  ./test_ollama.sh -i                                       # Interactive prompt mode
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

from core import ROOT, load_config, read_json
from ollama_agent import OllamaQAAgent, _build_profile


def check_ollama_status(base_url: str, target_model: str) -> tuple[bool, list[str]]:
    """Check if Ollama is running and whether target_model is installed."""
    try:
        res = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
        if res.status_code == 200:
            models_data = res.json().get("models", [])
            names = [m.get("name", "") for m in models_data]
            return True, names
        return False, []
    except Exception:
        return False, []


def ask_and_print(agent: OllamaQAAgent, question: str, kind: str = "text", options: list[str] | None = None) -> None:
    options = options or []
    print(f"\n{'─' * 60}")
    print(f"❓ Question: {question}")
    print(f"📋 Kind:     {kind}")
    if options:
        print(f"🔘 Options:  {options}")

    start = time.monotonic()
    answer = agent.ask(question, kind, options)
    elapsed = time.monotonic() - start

    if answer is not None:
        print(f"✅ Answer:   \033[1;32m{answer}\033[0m")
    else:
        print(f"⚠️  Answer:   \033[1;33mNone / UNKNOWN\033[0m (model was not confident or question outside profile)")
    print(f"⏱️  Time:     {elapsed:.2f}s")


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    config = load_config(ROOT / "config.json")
    ollama_cfg = config.get("ollama", {})

    url = ollama_cfg.get("url", "http://localhost:11434")
    model = ollama_cfg.get("model", "llama3.2:3b")

    print(f"\n{'=' * 60}")
    print("🤖 NAUKRI OLLAMA AGENT TESTER")
    print(f"{'=' * 60}")
    print(f"Endpoint: {url}")
    print(f"Model:    {model}")

    # 1. Check connectivity
    print("\n🔍 Checking Ollama server connection...")
    online, installed_models = check_ollama_status(url, model)

    if not online:
        print(f"\n❌ Error: Could not connect to Ollama at {url}")
        print("💡 Solution:")
        print("   1. Make sure Ollama is running on your Mac.")
        print("   2. Run `ollama serve` in a terminal, or open the Ollama application.")
        return 1

    print(f"✅ Ollama is running!")
    print(f"📦 Installed models: {', '.join(installed_models) if installed_models else '(none found)'}")

    # Check if target model is present
    model_found = any(model in m for m in installed_models)
    if not model_found:
        print(f"\n⚠️  Warning: Configured model '{model}' was not found in installed models!")
        print(f"💡 Run this command to download it:")
        print(f"   ollama pull {model}\n")

    # 2. Load Profile
    qa_path = ROOT / "qa.json"
    qa_data = read_json(qa_path) if qa_path.exists() else {}
    profile_preview = _build_profile(qa_data)

    print(f"\n📄 Profile Context ({len(profile_preview.splitlines())} entries loaded from qa.json):")
    sample_lines = profile_preview.splitlines()[:6]
    for line in sample_lines:
        print(f"   {line}")
    if len(profile_preview.splitlines()) > 6:
        print(f"   ... ({len(profile_preview.splitlines()) - 6} more profile facts)")

    agent = OllamaQAAgent.from_config(ollama_cfg, qa_data)

    # 3. Handle arguments / modes
    args = sys.argv[1:]

    # Mode A: Interactive mode
    if args and args[0] in ("-i", "--interactive"):
        print(f"\n{'=' * 60}")
        print("💬 Interactive Mode (Type 'exit' or 'quit' to stop)")
        print(f"{'=' * 60}")
        while True:
            try:
                q = input("\nEnter screening question: ").strip()
                if not q or q.lower() in ("exit", "quit"):
                    break
                k = input("Field type [text/radio/select/checkbox/number] (default: radio): ").strip() or "radio"
                opts_raw = input("Options (comma-separated, or empty for none): ").strip()
                opts = [o.strip() for o in opts_raw.split(",") if o.strip()] if opts_raw else []
                ask_and_print(agent, q, k, opts)
            except (KeyboardInterrupt, EOFError):
                break
        print("\nExiting interactive mode.")
        return 0

    # Mode B: Single custom question passed via CLI
    if args:
        question = args[0]
        kind = args[1] if len(args) > 1 else "text"
        options = [o.strip() for o in args[2].split(",") if o.strip()] if len(args) > 2 else []
        ask_and_print(agent, question, kind, options)
        print(f"\n{'─' * 60}")
        return 0

    # Mode C: Default battery of test questions
    print(f"\n🚀 Running battery of test screening questions...")

    sample_questions = [
        (
            "What is your total years of work experience?",
            "number",
            []
        ),
        (
            "What is your current notice period?",
            "text",
            []
        ),
        (
            "Are you comfortable working in a hybrid model (3 days in office, 2 days remote)?",
            "radio",
            ["Yes", "No", "Depends on project"]
        ),
        (
            "Select all technologies you have hands-on experience with:",
            "checkbox",
            ["Java", "Spring Boot", "Docker", "Kubernetes", "Flutter", "Solidity"]
        ),
        (
            "Do you have 5+ years of experience in Cobol programming?",
            "radio",
            ["Yes", "No"]
        ),
    ]

    for q, k, opts in sample_questions:
        ask_and_print(agent, q, k, opts)

    print(f"\n{'=' * 60}")
    print("✨ Test battery complete!")
    print("💡 You can also ask custom questions anytime using:")
    print('   ./test_ollama.sh "Your question here" radio "Option1,Option2"')
    print("   ./test_ollama.sh -i   # (Interactive mode)")
    print(f"{'=' * 60}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
