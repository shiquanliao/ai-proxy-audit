"""Unit & local-SSE integration tests for ai-proxy-audit."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import pytest

from ai_proxy_audit import (
    audit_bill,
    detect_base_url_warnings,
    format_bill_markdown,
    format_probe_markdown,
    main,
    probe_endpoint,
)


def test_audit_bill_transparent_vs_hidden_inflation() -> None:
    # claude-sonnet-4-6 official: $3/1M in, $15/1M out (CR=5x)
    # 10,000 prompt ($0.03) + 2,000 completion ($0.03) = $0.06 official
    # Honest 0.25x charge = $0.015
    ok = audit_bill(
        model="claude-sonnet-4-6",
        prompt_tokens=10_000,
        completion_tokens=2_000,
        charged_usd=0.015,
        claimed_multiplier=0.25,
    )
    assert ok.verdict.startswith("TRANSPARENT")
    assert ok.effective_multiplier == pytest.approx(0.25, rel=1e-3)
    assert ok.implied_completion_ratio == pytest.approx(5.0, rel=1e-2)

    # Shady proxy claiming 0.25x but quietly inflating CompletionRatio from 5x -> 10x:
    # Prompt charged $0.0075 + completion charged $0.015 = $0.0225 (+50% hidden inflation)
    shady = audit_bill(
        model="claude-sonnet-4-6",
        prompt_tokens=10_000,
        completion_tokens=2_000,
        charged_usd=0.0225,
        claimed_multiplier=0.25,
    )
    assert "HIDDEN INFLATION" in shady.verdict
    assert shady.inflation_pct_vs_claimed == pytest.approx(50.0, rel=1e-2)
    assert shady.implied_completion_ratio == pytest.approx(10.0, rel=1e-2)
    assert "HIDDEN INFLATION" in format_bill_markdown(shady)


def test_base_url_pitfall_detector() -> None:
    w_anth = detect_base_url_warnings("https://proxy.example.com/v1", "anthropic")
    assert len(w_anth) == 1 and "/v1/v1/messages" in w_anth[0]
    assert detect_base_url_warnings("https://proxy.example.com", "anthropic") == []

    w_oai = detect_base_url_warnings("https://proxy.example.com", "openai")
    assert len(w_oai) == 1 and "/v1" in w_oai[0]
    assert detect_base_url_warnings("https://proxy.example.com/v1", "openai") == []


def test_live_sse_probe_openai_and_anthropic_prompt_caching() -> None:
    class _MockProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw)

            if self.path == "/v1/chat/completions":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"content": "1, 2, 3"}}]},
                    {"choices": [{"delta": {"content": ", 4, 5"}}]},
                    {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 12}},
                ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                return

            if self.path == "/v1/messages":
                has_cache_ctl = isinstance(payload.get("system"), list) and any(
                    isinstance(b, dict) and "cache_control" in b for b in payload["system"]
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                evts = [
                    {
                        "type": "message_start",
                        "message": {
                            "usage": {
                                "input_tokens": 120,
                                "cache_creation_input_tokens": 1200 if has_cache_ctl else 0,
                                "cache_read_input_tokens": 0,
                            }
                        },
                    },
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "1, 2, 3"}},
                    {"type": "message_delta", "usage": {"output_tokens": 15}},
                ]
                for e in evts:
                    self.wfile.write(f"data: {json.dumps(e)}\n\n".encode("utf-8"))
                return

            self.send_response(404)
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), _MockProxyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        r_oai = probe_endpoint(
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="sk-test",
            model="gpt-5.4",
            protocol="openai",
        )
        assert r_oai.ok is True
        assert r_oai.ttft_ms is not None and r_oai.ttft_ms >= 0
        assert r_oai.prompt_tokens == 20 and r_oai.completion_tokens == 12
        assert r_oai.tps is not None and r_oai.tps > 0

        r_anth = probe_endpoint(
            base_url=f"http://127.0.0.1:{port}",
            api_key="sk-test",
            model="claude-sonnet-4-6",
            protocol="anthropic",
            check_cache=True,
        )
        assert r_anth.ok is True
        assert r_anth.prompt_caching_preserved is True
        assert r_anth.cache_creation_tokens == 1200
        md = format_probe_markdown([r_oai, r_anth])
        assert "| `gpt-5.4` |" in md and "| YES |" in md
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_audit_bill_json_exit_zero(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main([
        "audit-bill",
        "--model", "gpt-5.4",
        "--prompt-tokens", "100000",
        "--completion-tokens", "20000",
        "--charged-usd", "0.08125",
        "--claimed-ratio", "0.25",
        "--json",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["effective_multiplier"] == pytest.approx(0.25, rel=1e-2)
    assert out["verdict"].startswith("TRANSPARENT")
