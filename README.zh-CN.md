# ai-proxy-audit（AI 中转站防注水 & 延迟/缓存实测工具）

**零第三方依赖的开源命令行工具**：10 秒检测任意 OpenAI / Anthropic Claude / Google Gemini API 中转站是否存在**暗改补全倍率（CompletionRatio）、隐性汇率溢价、破坏 Anthropic Prompt Caching**，并一键输出真实 TTFT 首字延迟与吞吐 TPS 对比表。

[English README](README.md) · [免安装网页版反注水自测器](https://chipperai.com/tools/inflation-checker/)

---

## 解决什么痛点？

重度使用 **Claude Code CLI、Cursor、Cline、Cherry Studio** 接第三方中转站时，最常见的三个暗坑：
1. **暗调输出补全倍率**：宣传 2.5～3 折，却把 `CompletionRatio` 从官方 `5x` 暗调成 `8x～10x`，写代码输出占比高时实际账单直接翻倍；
2. **伪原生 Claude 丢失 Prompt Caching**：把 `/v1/messages` 转译成 OpenAI 格式转发，导致 Claude Code 长对话无法命中提示词缓存，费用暴涨 5～10 倍；
3. **双 `/v1/v1/messages` 404 报错**：配置 Claude Code 时多写了 `/v1` 后缀导致直接报错。

## 快速使用（零外部依赖，Python 3.9+ 即开即用）

```bash
curl -fsSL https://raw.githubusercontent.com/shiquanliao/ai-proxy-audit/main/ai_proxy_audit.py -o ai_proxy_audit.py

# 1. 免 Key 离线验真：查任意中转站一笔账单有没有暗改倍率
python3 ai_proxy_audit.py audit-bill \
  --model claude-sonnet-4-6 \
  --prompt-tokens 10000 --completion-tokens 2000 \
  --charged-usd 0.0225 --claimed-ratio 0.25

# 2. 实测中转站是否真正保留 Anthropic Prompt Caching + 首字延迟 TTFT
python3 ai_proxy_audit.py probe \
  --base-url https://your-proxy.example.com \
  --api-key sk-temp-low-quota-key \
  --model claude-sonnet-4-6 \
  --protocol anthropic --check-cache

# 3. 多模型并发测速并输出 Markdown 表格
python3 ai_proxy_audit.py compare \
  --base-url https://your-proxy.example.com/v1 \
  --api-key sk-temp-low-quota-key \
  --models claude-sonnet-4-6,gpt-5.4,deepseek-v4-pro
```

## 在线免安装工具与透明基准参考

- **免注册网页版反注水自测器**：https://chipperai.com/tools/inflation-checker/
- **Claude Code / Cursor / Cline 一键配置生成器**：https://chipperai.com/tools/config-generator/
- **全量 451 模型公开机读价格表（JSON）**：https://chipperai.com/zh/pricing-feed.json
- **透明 1:6.7 零注水参考网关（ChipperAI）**：原生保留 `/v1/messages` Prompt Caching，支持 **GitHub 一键登录**，新注册即赠 **`$0.50` 免费体验金** 用于实测延迟与核验账单 → https://chipperai.com/zh/
