<div align="center">

# opcsuperagent

**Talk to one "router". It hands every task to its own executor, running in parallel.**

An always-on agent that pushes many things forward at once — and stays quiet when there's nothing to say.<br>
An independent open-source implementation of DeepSeek's *Super-agent* architecture · pure Python stdlib · zero dependencies

[![test](https://github.com/AIJIUCHENG/opcsuperagent/actions/workflows/test.yml/badge.svg)](https://github.com/AIJIUCHENG/opcsuperagent/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-92%20passing-brightgreen)](tests)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[简体中文](README.md) · **English**

<img src="docs/assets/panel.png" alt="opcsuperagent panel" width="900">

</div>

---

## Why

Today, using an agent means **one session = one task**. Running several tasks means juggling several windows, and a person can realistically follow 3–5 live sessions at once:

> **Single-task capability is bounded by the model. Multi-task capability is bounded by human attention.**

opcsuperagent turns sessions into an implementation detail. You always face **one** agent: tell it things casually, and it opens tickets, works on them in parallel, and reports back in the original thread. When nothing needs you, it doesn't bother you.

## Features

- 🧠 **Two-layer architecture** — a lightweight, read-only Router understands, answers and dispatches; each task gets an isolated, continuous executor session.
- 🔀 **Threads are tickets** — results come back to the original thread; replying in that thread goes straight to the ticket, bypassing the router.
- ⚡ **Full duplex** — add input while a task runs (`deliver`), and stopping really stops it (`cancel`).
- 🧹 **Two-stage filtering** — a programmatic gate (allow-lists, bots) plus rule-based judgement for inferred candidates.
- 🔭 **Speculative execution** — work starts in the background and is delivered only if it turns out useful.
- 💾 **Storage/compute separation, BYOM** — the cloud side keeps state; executors run on your own machine with your own model account. No public IP needed; credentials and code stay local.
- 🐕 **Watchdog** — an external loop that nudges → restarts → escalates to you, adjustable with one sentence.
- 🛡️ **Instruction/data separation + hop limit** — only people on your allow-list give instructions; text from bots, outsiders and ticket hand-backs is wrapped as tagged *data* the model can't take orders from. Chains a ticket triggers count hops and stop at a limit (default 8) to ask you.
- 🙋 **Humans decide** — logins, CAPTCHAs and payments are always handed back to you, never bypassed.
- 📦 **Zero dependencies** — standard library only, tested on Windows / macOS / Linux.

## Quick start

Requires **Python 3.10+**. For real work, install and log in to [Claude Code](https://docs.claude.com/en/docs/claude-code); otherwise the mock executor runs the full flow.

```bash
git clone https://github.com/AIJIUCHENG/opcsuperagent.git
cd opcsuperagent
python -m opcsuperagent setup      # guided setup, every question has a default
python -m opcsuperagent start      # cloud + local executor
```

Open <http://127.0.0.1:8790/> and enter the token (`python -m opcsuperagent token --show`).

No setup, no model calls:

```bash
python -m opcsuperagent demo         # 14 scenarios in the terminal
python -m opcsuperagent panel-demo   # simulated panel at http://127.0.0.1:8797/
python -m opcsuperagent site         # design site at http://127.0.0.1:8796/
```

## Documentation

Design docs (in Chinese) live in [docs/](docs), one per chapter of the original article; deployment guide: [docs/08-setup.md](docs/08-setup.md); roadmap: [docs/roadmap.md](docs/roadmap.md).

## Acknowledgements

Architecture after DeepSeek, *Super-agent 设计探索：迈向更自主的 Agent 系统* (2026). Domain model inspired by [deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype) (MIT). This is an independent implementation, not affiliated with DeepSeek.

## Authors

**JIUCHENG** — product, scenarios, direction · **cc** (Claude, Anthropic) — architecture and implementation

## License

[MIT](LICENSE)
