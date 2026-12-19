#!/usr/bin/env python3
"""ai-proxy-audit — Zero-dependency CLI to audit AI API proxies for hidden token inflation,
TTFT latency, streaming TPS, /v1/v1 pitfalls, and Anthropic Prompt Caching preservation.

License: MIT
Homepage: https://github.com/shiquanliao/ai-proxy-audit
Web UI:   https://chipperai.com/en/tools/inflation-checker/
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
import json
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

__version__ = "0.2.0"

# Official reference list prices (USD per 1M input / output tokens) for offline auditing.
# Run with `--sync-feed https://chipperai.com/zh/pricing-feed.json` to load 450+ live models.
OFFICIAL_PRICES_USD_1M: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (3.00, 15.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-3-7-sonnet-20250219": (3.00, 15.00),
    "claude-3-5-sonnet-20241022": (3.00, 15.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6-luna": (0.80, 4.00),
    "gpt-5.5": (2.00, 10.00),
    "gpt-5.4": (1.25, 10.00),
    "gpt-5": (1.25, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "o3": (2.00, 8.00),
    "o4-mini": (1.10, 4.40),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-carbon": (1.25, 10.00),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "deepseek-v4-pro": (3.00, 6.00),
    "deepseek-r1": (0.55, 2.19),
    "deepseek-reasoner": (0.55, 2.19),
    "deepseek-chat": (1.00, 4.00),
    "grok-4.5": (2.00, 6.00),
    "grok-4.2": (2.00, 6.00),
    "grok-3": (3.00, 15.00),
    "qwen3-235b-a22b": (0.70, 2.80),
    "kimi-k2-0711-preview": (0.60, 2.50),
}

DEFAULT_PRICING_FEED_URL = "https://chipperai.com/zh/pricing-feed.json"


@dataclass
class BillAuditResult:
    model: str
    prompt_tokens: int
    completion_tokens: int
    official_in_usd_1m: float
    official_out_usd_1m: float
    official_cost_usd: float
    charged_usd: float
    effective_multiplier: float
    claimed_multiplier: float | None
    inflation_pct_vs_claimed: float | None
    verdict: str
    implied_completion_ratio: float | None
    official_completion_ratio: float


@dataclass
class ProbeResult:
    target: str
    protocol: str
    model: str
    ok: bool
    http_status: int
    ttft_ms: float | None
    total_ms: float
    prompt_tokens: int
    completion_tokens: int
    tps: float | None
    prompt_caching_preserved: bool | None
    cache_creation_tokens: int
    cache_read_tokens: int
    warnings: list[str]
    error: str = ""


def fetch_pricing_feed(url: str = DEFAULT_PRICING_FEED_URL, timeout: float = 8.0) -> dict[str, tuple[float, float]]:
    """Fetch live machine-auditable official USD/1M token prices from a pricing JSON feed."""
    merged = dict(OFFICIAL_PRICES_USD_1M)
    req = urllib.request.Request(url, headers={"User-Agent": f"ai-proxy-audit/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    for item in payload.get("models", []):
        if item.get("billing_mode") != "token":
            continue
        mid = str(item.get("id") or "").strip()
        in_p = item.get("nominal_in_usd_1m")
        out_p = item.get("nominal_out_usd_1m")
        if mid and isinstance(in_p, (int, float)) and isinstance(out_p, (int, float)) and in_p > 0:
            merged[mid] = (float(in_p), float(out_p))
    return merged


def resolve_model_price(model: str, catalog: dict[str, tuple[float, float]]) -> tuple[str, float, float]:
    key = model.strip()
    if key in catalog:
        return key, catalog[key][0], catalog[key][1]
    low = key.lower()
    for k, (pin, pout) in catalog.items():
        if k.lower() == low:
            return k, pin, pout
    for k, (pin, pout) in catalog.items():
        if low in k.lower() or k.lower() in low:
            return k, pin, pout
    raise KeyError(
        f"Model '{model}' not found in built-in catalog ({len(catalog)} models). "
        "Pass --official-in and --official-out, or pass --sync-feed."
    )


def audit_bill(
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    charged_usd: float,
    claimed_multiplier: float | None = None,
    official_in_usd_1m: float | None = None,
    official_out_usd_1m: float | None = None,
    catalog: dict[str, tuple[float, float]] | None = None,
) -> BillAuditResult:
    """Compute exact effective multiplier and detect hidden CompletionRatio or FX markups."""
    if prompt_tokens < 0 or completion_tokens < 0 or (prompt_tokens == 0 and completion_tokens == 0):
        raise ValueError("prompt_tokens and completion_tokens must be non-negative and not both zero")
    if charged_usd <= 0:
        raise ValueError("charged_usd must be positive")

    cat = catalog or OFFICIAL_PRICES_USD_1M
    if official_in_usd_1m is not None and official_out_usd_1m is not None:
        resolved_model = model
        pin, pout = float(official_in_usd_1m), float(official_out_usd_1m)
    else:
        resolved_model, pin, pout = resolve_model_price(model, cat)

    off_in = (prompt_tokens / 1_000_000.0) * pin
    off_out = (completion_tokens / 1_000_000.0) * pout
    off_total = off_in + off_out
    eff_mult = charged_usd / off_total if off_total > 0 else 0.0
    off_cr = (pout / pin) if pin > 0 else 1.0

    infl_pct: float | None = None
    implied_cr: float | None = None
    if claimed_multiplier is not None and claimed_multiplier > 0:
        infl_pct = ((eff_mult / claimed_multiplier) - 1.0) * 100.0
        if completion_tokens > 0 and pin > 0:
            # Assuming prompt tokens were billed honestly at claimed_multiplier, what CompletionRatio explains the charge?
            expected_prompt_charge = off_in * claimed_multiplier
            rem_charge = charged_usd - expected_prompt_charge
            unit_in_at_claimed = (pin / 1_000_000.0) * claimed_multiplier
            if rem_charge > 0 and unit_in_at_claimed > 0:
                implied_cr = rem_charge / (completion_tokens * unit_in_at_claimed)

    if eff_mult > 1.05:
        verdict = "SEVERE OVERCHARGE (> Official Direct Price)"
    elif infl_pct is not None and infl_pct >= 20.0:
        verdict = f"HIDDEN INFLATION DETECTED (+{infl_pct:.1f}% above claimed {claimed_multiplier:.2f}x)"
    elif infl_pct is not None and infl_pct >= 8.0:
        verdict = f"MILD MARKUP (+{infl_pct:.1f}% above claimed {claimed_multiplier:.2f}x)"
    else:
        verdict = "TRANSPARENT (Matches Official Ratio)"

    return BillAuditResult(
        model=resolved_model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        official_in_usd_1m=pin,
        official_out_usd_1m=pout,
        official_cost_usd=off_total,
        charged_usd=charged_usd,
        effective_multiplier=eff_mult,
        claimed_multiplier=claimed_multiplier,
        inflation_pct_vs_claimed=infl_pct,
        verdict=verdict,
        implied_completion_ratio=implied_cr,
        official_completion_ratio=off_cr,
    )


def detect_base_url_warnings(base_url: str, protocol: str) -> list[str]:
    """Catch the #1 Claude Code / OpenAI / Gemini Base URL misconfiguration pitfalls."""
    warnings: list[str] = []
    u = base_url.rstrip("/")
    if protocol == "anthropic" and re.search(r"/v1$", u, re.I):
        warnings.append(
            "Anthropic SDK / Claude Code auto-appends '/v1/messages'. "
            f"Using '{base_url}' will cause HTTP 404 '/v1/v1/messages' errors; strip '/v1'."
        )
    if protocol == "openai" and not re.search(r"/v1$", u, re.I):
        warnings.append(
            f"OpenAI SDK / Cursor / Cline normally expect a '/v1' suffix (e.g. '{u}/v1')."
        )
    if protocol == "gemini" and not re.search(r"/v1beta$", u, re.I):
        warnings.append(
            f"Google Gemini native SDK expects '/v1beta' (e.g. '{u}/v1beta')."
        )
    return warnings


def probe_endpoint(
    *,
    base_url: str,
    api_key: str,
    model: str,
    protocol: str = "openai",
    check_cache: bool = False,
    timeout: float = 30.0,
) -> ProbeResult:
    """Run a live streaming request measuring TTFT, TPS, and Anthropic Prompt Caching preservation."""
    warnings = detect_base_url_warnings(base_url, protocol)
    clean_base = base_url.rstrip("/")
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "User-Agent": f"ai-proxy-audit/{__version__}",
    }

    if protocol == "anthropic":
        root = re.sub(r"/v1$", "", clean_base, flags=re.I)
        url = f"{root}/v1/messages"
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
        system_blocks: list[dict[str, Any]] = []
        if check_cache:
            # >1024-token deterministic block to verify whether proxy preserves Anthropic prompt caching fields
            pad = "Audit instruction block for Anthropic prompt caching preservation check. " * 140
            system_blocks = [{"type": "text", "text": pad, "cache_control": {"type": "ephemeral"}}]
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "Count from 1 to 10 separated by commas."}],
        }
        if system_blocks:
            body["system"] = system_blocks
    elif protocol == "gemini":
        root = clean_base if re.search(r"/v1beta$", clean_base, re.I) else f"{clean_base}/v1beta"
        url = f"{root}/models/{model}:generateContent"
        headers["x-goog-api-key"] = api_key
        body = {
            "contents": [{"role": "user", "parts": [{"text": "Count from 1 to 10 separated by commas."}]}],
            "generationConfig": {"maxOutputTokens": 64},
        }
    else:
        root = clean_base if re.search(r"/v1$", clean_base, re.I) else f"{clean_base}/v1"
        url = f"{root}/chat/completions"
        headers["Authorization"] = f"Bearer {api_key}"
        body = {
            "model": model,
            "max_tokens": 64,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": "Count from 1 to 10 separated by commas."}],
        }

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    t0 = time.perf_counter()
    ttft_ms: float | None = None
    prompt_tokens = 0
    completion_tokens = 0
    cache_creation = 0
    cache_read = 0
    text_chunks = 0
    http_status = 0

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            http_status = int(resp.status)
            if protocol == "gemini":
                raw = resp.read().decode("utf-8", errors="replace")
                ttft_ms = (time.perf_counter() - t0) * 1000.0
                data = json.loads(raw)
                um = data.get("usageMetadata") or {}
                prompt_tokens = int(um.get("promptTokenCount") or 0)
                completion_tokens = int(um.get("candidatesTokenCount") or 0)
            else:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        evt = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if protocol == "anthropic":
                        etype = evt.get("type", "")
                        if etype == "content_block_delta":
                            delta = evt.get("delta") or {}
                            if delta.get("text"):
                                if ttft_ms is None:
                                    ttft_ms = (time.perf_counter() - t0) * 1000.0
                                text_chunks += 1
                        elif etype == "message_start":
                            u = (evt.get("message") or {}).get("usage") or {}
                            prompt_tokens = int(u.get("input_tokens") or prompt_tokens)
                            cache_creation = int(u.get("cache_creation_input_tokens") or cache_creation)
                            cache_read = int(u.get("cache_read_input_tokens") or cache_read)
                        elif etype == "message_delta":
                            u = evt.get("usage") or {}
                            completion_tokens = int(u.get("output_tokens") or completion_tokens)
                            cache_creation = int(u.get("cache_creation_input_tokens") or cache_creation)
                            cache_read = int(u.get("cache_read_input_tokens") or cache_read)
                    else:
                        choices = evt.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if delta.get("content") or delta.get("reasoning_content"):
                                if ttft_ms is None:
                                    ttft_ms = (time.perf_counter() - t0) * 1000.0
                                text_chunks += 1
                        u = evt.get("usage") or {}
                        if u:
                            prompt_tokens = int(u.get("prompt_tokens") or prompt_tokens)
                            completion_tokens = int(u.get("completion_tokens") or completion_tokens)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:260]
        return ProbeResult(
            target=clean_base,
            protocol=protocol,
            model=model,
            ok=False,
            http_status=int(exc.code),
            ttft_ms=None,
            total_ms=(time.perf_counter() - t0) * 1000.0,
            prompt_tokens=0,
            completion_tokens=0,
            tps=None,
            prompt_caching_preserved=False if check_cache else None,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            warnings=warnings,
            error=f"HTTP {exc.code}: {err_body}",
        )
    except Exception as exc:
        return ProbeResult(
            target=clean_base,
            protocol=protocol,
            model=model,
            ok=False,
            http_status=http_status,
            ttft_ms=None,
            total_ms=(time.perf_counter() - t0) * 1000.0,
            prompt_tokens=0,
            completion_tokens=0,
            tps=None,
            prompt_caching_preserved=False if check_cache else None,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            warnings=warnings,
            error=str(exc)[:260],
        )

    total_ms = (time.perf_counter() - t0) * 1000.0
    gen_tokens = completion_tokens if completion_tokens > 0 else text_chunks
    gen_window_s = max(0.05, (total_ms - (ttft_ms or 0.0)) / 1000.0)
    tps = round(gen_tokens / gen_window_s, 1) if gen_tokens > 0 else None
    cache_ok: bool | None = None
    if protocol == "anthropic" and check_cache:
        cache_ok = (cache_creation > 0) or (cache_read > 0)
        if not cache_ok:
            warnings.append(
                "No cache_creation_input_tokens / cache_read_input_tokens returned. "
                "This proxy may be transcoding Anthropic requests via OpenAI format, disabling Prompt Caching."
            )

    return ProbeResult(
        target=clean_base,
        protocol=protocol,
        model=model,
        ok=True,
        http_status=http_status,
        ttft_ms=round(ttft_ms, 1) if ttft_ms is not None else None,
        total_ms=round(total_ms, 1),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        tps=tps,
        prompt_caching_preserved=cache_ok,
        cache_creation_tokens=cache_creation,
        cache_read_tokens=cache_read,
        warnings=warnings,
    )


def format_bill_markdown(res: BillAuditResult) -> str:
    lines = [
        f"### AI Proxy Bill Audit — `{res.model}`",
        "",
        f"- **Verdict**: **{res.verdict}**",
        f"- **Tokens**: `{res.prompt_tokens:,}` prompt + `{res.completion_tokens:,}` completion",
        f"- **Official Benchmark**: `${res.official_cost_usd:.6f}` (`${res.official_in_usd_1m:g}` in / `${res.official_out_usd_1m:g}` out per 1M, official CR `{res.official_completion_ratio:.2f}x`)",
        f"- **Actual Charged**: `${res.charged_usd:.6f}` → Effective Rate **`{res.effective_multiplier:.3f}x`**",
    ]
    if res.claimed_multiplier is not None and res.inflation_pct_vs_claimed is not None:
        lines.append(
            f"- **Claimed vs Actual**: Claimed `{res.claimed_multiplier:.2f}x`, Actual `{res.effective_multiplier:.3f}x` (`{res.inflation_pct_vs_claimed:+.1f}%`)"
        )
    if res.implied_completion_ratio is not None:
        lines.append(
            f"- **Implied CompletionRatio**: `{res.implied_completion_ratio:.2f}x` (Official: `{res.official_completion_ratio:.2f}x`)"
        )
    return "\n".join(lines)


def format_probe_markdown(results: list[ProbeResult]) -> str:
    lines = [
        "| Target | Protocol | Model | Status | TTFT | Total | TPS | Cache Preserved |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        st = f"OK ({r.http_status})" if r.ok else f"FAIL ({r.http_status or 'ERR'})"
        ttft = f"{r.ttft_ms:.0f} ms" if r.ttft_ms is not None else "—"
        tps = f"{r.tps:.1f} tok/s" if r.tps is not None else "—"
        cache = "YES" if r.prompt_caching_preserved is True else ("NO" if r.prompt_caching_preserved is False else "—")
        lines.append(f"| `{r.target}` | `{r.protocol}` | `{r.model}` | {st} | {ttft} | {r.total_ms:.0f} ms | {tps} | {cache} |")
    for r in results:
        for w in r.warnings:
            lines.append(f"\n> **Warning ({r.target})**: {w}")
        if r.error:
            lines.append(f"\n> **Error ({r.target})**: {r.error}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ai-proxy-audit",
        description="Audit any OpenAI / Anthropic / Gemini AI API proxy for hidden token inflation, TTFT latency, TPS & Prompt Caching preservation.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    # 1. audit-bill
    ab = sub.add_parser("audit-bill", help="Offline math audit of a proxy charge vs official model ratios")
    ab.add_argument("--model", required=True, help="Model ID (e.g. claude-sonnet-4-6, gpt-5.4, deepseek-v4-pro)")
    ab.add_argument("--prompt-tokens", type=int, required=True, help="Input prompt_tokens from response/log")
    ab.add_argument("--completion-tokens", type=int, required=True, help="Output completion_tokens from response/log")
    ab.add_argument("--charged-usd", type=float, help="Actual USD amount deducted by proxy")
    ab.add_argument("--charged-rmb", type=float, help="Actual CNY/RMB amount deducted (converted via --fx-rate)")
    ab.add_argument("--fx-rate", type=float, default=6.7, help="USD/CNY exchange rate when using --charged-rmb (default: 6.7)")
    ab.add_argument("--claimed-ratio", type=float, default=None, help="Discount ratio claimed by proxy (e.g. 0.25 for 75%% off)")
    ab.add_argument("--official-in", type=float, default=None, help="Override official USD per 1M input tokens")
    ab.add_argument("--official-out", type=float, default=None, help="Override official USD per 1M output tokens")
    ab.add_argument("--sync-feed", nargs="?", const=DEFAULT_PRICING_FEED_URL, default=None, help="Fetch live 450+ model reference prices")
    ab.add_argument("--json", action="store_true", help="Output JSON")

    # 2. probe
    pr = sub.add_parser("probe", help="Live streaming benchmark for TTFT, TPS, /v1/v1 pitfalls & Anthropic caching")
    pr.add_argument("--base-url", required=True, help="Proxy Base URL (e.g. https://chipperai.com/v1 or https://chipperai.com)")
    pr.add_argument("--api-key", required=True, help="Temporary low-quota API key (never commit keys!)")
    pr.add_argument("--model", required=True, help="Model ID to probe")
    pr.add_argument("--protocol", choices=("openai", "anthropic", "gemini"), default="openai")
    pr.add_argument("--check-cache", action="store_true", help="Send ephemeral cache_control block (Anthropic only)")
    pr.add_argument("--timeout", type=float, default=30.0)
    pr.add_argument("--json", action="store_true")

    # 3. compare
    cp = sub.add_parser("compare", help="Benchmark multiple models concurrently on a gateway and output Markdown")
    cp.add_argument("--base-url", required=True)
    cp.add_argument("--api-key", required=True)
    cp.add_argument("--models", required=True, help="Comma-separated model IDs (e.g. claude-sonnet-4-6,gpt-5.4,deepseek-v4-pro)")
    cp.add_argument("--protocol", choices=("openai", "anthropic", "gemini"), default="openai")
    cp.add_argument("--timeout", type=float, default=30.0)
    cp.add_argument("--json", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "audit-bill":
        charged_usd = args.charged_usd
        if charged_usd is None and args.charged_rmb is not None:
            charged_usd = args.charged_rmb / args.fx_rate
        if charged_usd is None:
            print("Error: supply --charged-usd or --charged-rmb", file=sys.stderr)
            return 2
        catalog = fetch_pricing_feed(args.sync_feed) if args.sync_feed else OFFICIAL_PRICES_USD_1M
        res = audit_bill(
            model=args.model,
            prompt_tokens=args.prompt_tokens,
            completion_tokens=args.completion_tokens,
            charged_usd=charged_usd,
            claimed_multiplier=args.claimed_ratio,
            official_in_usd_1m=args.official_in,
            official_out_usd_1m=args.official_out,
            catalog=catalog,
        )
        if args.json:
            print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        else:
            print(format_bill_markdown(res))
        return 0

    if args.cmd == "probe":
        res = probe_endpoint(
            base_url=args.base_url,
            api_key=args.api_key,
            model=args.model,
            protocol=args.protocol,
            check_cache=args.check_cache,
            timeout=args.timeout,
        )
        if args.json:
            print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        else:
            print(format_probe_markdown([res]))
        return 0 if res.ok else 1

    if args.cmd == "compare":
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        results: list[ProbeResult] = []
        with ThreadPoolExecutor(max_workers=min(5, max(1, len(models)))) as ex:
            futs = {
                ex.submit(
                    probe_endpoint,
                    base_url=args.base_url,
                    api_key=args.api_key,
                    model=m,
                    protocol=args.protocol,
                    timeout=args.timeout,
                ): m
                for m in models
            }
            for fut in as_completed(futs):
                results.append(fut.result())
        order = {m: i for i, m in enumerate(models)}
        results.sort(key=lambda r: order.get(r.model, 999))
        if args.json:
            print(json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2))
        else:
            print(format_probe_markdown(results))
        return 0 if all(r.ok for r in results) else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
