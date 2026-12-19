# ai-proxy-audit

**Zero-dependency CLI to audit any OpenAI / Anthropic / Gemini AI API proxy for hidden token inflation, `CompletionRatio` markups, TTFT latency, streaming TPS, `/v1/v1` misconfigurations, and native Anthropic Prompt Caching preservation.**

[![CI](https://github.com/shiquanliao/ai-proxy-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/shiquanliao/ai-proxy-audit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-green.svg)](https://www.python.org/)

[简体中文 README](README.zh-CN.md) · [Zero-Signup Web Calculator](https://chipperai.com/en/tools/inflation-checker/)

---

## Why This Exists

Developers using **Claude Code CLI, Cursor, Cline, Roo Code, or Cherry Studio** with third-party AI API relays routinely run into three silent billing traps:

1. **Hidden `CompletionRatio` Inflation** — A proxy advertises "75% off (`0.25x`)", while quietly inflating the output token multiplier from `5x` to `8x–10x`. In coding sessions where output tokens dominate, your actual bill quietly doubles.
2. **Broken Anthropic Prompt Caching** — Many relays transcode Anthropic `/v1/messages` through an OpenAI-format upstream, silently stripping `cache_control` and multiplying long-context Claude Code costs by 5x–10x.
3. **Double `/v1/v1/messages` 404s** — Adding `/v1` to `ANTHROPIC_BASE_URL` breaks Claude Code immediately because Anthropic's SDK automatically appends `/v1/messages`.

`ai-proxy-audit` checks all three in seconds using **only Python's standard library** (zero `pip` dependencies).

---

## Quick Start

### Option 1 — Run directly without installing
```bash
curl -fsSL https://raw.githubusercontent.com/shiquanliao/ai-proxy-audit/main/ai_proxy_audit.py -o ai_proxy_audit.py
python3 ai_proxy_audit.py --help
```

### Option 2 — Install via pip / pipx
```bash
pip install git+https://github.com/shiquanliao/ai-proxy-audit.git
```

---

## Usage Examples

### 1. Offline Bill Audit — Catch Hidden Token/Ratio Inflation (No API Key Needed)

Take any single request from your current proxy's usage log (`prompt_tokens`, `completion_tokens`, and actual USD or CNY charged):

```bash
python3 ai_proxy_audit.py audit-bill \
  --model claude-sonnet-4-6 \
  --prompt-tokens 10000 \
  --completion-tokens 2000 \
  --charged-usd 0.0225 \
  --claimed-ratio 0.25
```

Example output:
```markdown
### AI Proxy Bill Audit — `claude-sonnet-4-6`

- **Verdict**: **HIDDEN INFLATION DETECTED (+50.0% above claimed 0.25x)**
- **Tokens**: `10,000` prompt + `2,000` completion
- **Official Benchmark**: `$0.060000` (`$3` in / `$15` out per 1M, official CR `5.00x`)
- **Actual Charged**: `$0.022500` → Effective Rate **`0.375x`**
- **Claimed vs Actual**: Claimed `0.25x`, Actual `0.375x` (`+50.0%`)
- **Implied CompletionRatio**: `10.00x` (Official: `5.00x`)
```

Need prices beyond the 35 built-in flagship models? Pass `--sync-feed` to pull 450+ live audited official prices on the fly:
```bash
python3 ai_proxy_audit.py audit-bill --sync-feed \
  --model deepseek-v4-pro --prompt-tokens 50000 --completion-tokens 10000 \
  --charged-rmb 0.45 --fx-rate 6.7 --claimed-ratio 0.25
```

### 2. Live Anthropic Prompt Caching + TTFT/TPS Probe (Claude Code Ready Check)

> **Security tip**: Always use a temporary low-quota key for probing; never commit keys to Git.

```bash
python3 ai_proxy_audit.py probe \
  --base-url https://your-proxy.example.com \
  --api-key sk-temp-key \
  --model claude-sonnet-4-6 \
  --protocol anthropic \
  --check-cache
```

Detects:
- Real streaming **TTFT (ms)** & **TPS (tokens/s)**
- Whether `cache_creation_input_tokens` / `cache_read_input_tokens` are preserved (flags OpenAI-transcoded fake Claude proxies!)
- Base URL `/v1/v1` configuration traps

### 3. Compare Multiple Models Side-by-Side (Markdown Table Output)

```bash
python3 ai_proxy_audit.py compare \
  --base-url https://your-proxy.example.com/v1 \
  --api-key sk-temp-key \
  --models claude-sonnet-4-6,gpt-5.4,deepseek-v4-pro
```

---

## Web Tools & Reference Benchmark

Prefer a visual browser UI with zero CLI setup?
- **Interactive Proxy Inflation Checker (No Signup)**: https://chipperai.com/en/tools/inflation-checker/
- **Claude Code / Cursor / Cline Config Generator**: https://chipperai.com/en/tools/config-generator/
- **Open 451-Model Machine-Auditable Pricing JSON**: https://chipperai.com/zh/pricing-feed.json
- **Reference Zero-Inflation Gateway (ChipperAI)**: Native Anthropic `/v1/messages`, transparent 75%–80% off official rates, GitHub 1-click sign-in with **`$0.50` free welcome credit** to run your own live benchmark → https://chipperai.com/en/

---

## Contributing

PRs for additional official model prices, Gemini streaming SSE metrics, and provider-specific header checks are welcome! Run tests locally via:

```bash
pytest -v
```
