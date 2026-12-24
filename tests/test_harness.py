"""Offline unit tests for the Python DeepSeek Agent Harness, budgeted web search, and Report Agent quality gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bili_drop.ai.harness import (
    AssistantTurn,
    DeepSeekHarnessAgent,
    HarnessLLMError,
    RetryPolicy,
    SessionTrace,
    ToolCall,
    ToolDefinition,
    ToolOutcome,
    ToolRunContext,
    prepare_deepseek_messages,
    validate_message_history,
)
from bili_drop.ai.web_search import BudgetedWebSearcher, SearchResponse, SearchResultItem
from bili_drop.config import Settings
from bili_drop.models import ContentBundle
from bili_drop.pipeline.report_agent import run_report_agent, validate_report_submission
from bili_drop.pipeline.summarizer import parse_brief_json


def _sample_bundle() -> ContentBundle:
    return ContentBundle(
        platform="bilibili",
        canonical_id="BV1harness01",
        part=1,
        canonical_url="https://www.bilibili.com/video/BV1harness01",
        title="REALITY 封禁排查与独享 IP 实战复盘",
        author="测试研究员",
        published_at="2026-12-20 12:00",
        duration_sec=960,
        stats={"view": 62000, "like": 4200, "coin": 1800, "favorite": 5100, "reply": 98},
        transcript_source="subtitle:ai-zh",
        transcript_segments=[
            {"start": 10.0, "timestamp": "00:10", "text": "大家好，今天聊聊 AI 风控和独享 IP。"},
            {"start": 95.0, "timestamp": "01:35", "text": "Claude 和 OpenAI 会严格检查出口 IP 共享人数。"},
            {"start": 240.0, "timestamp": "04:00", "text": "REALITY 协议本身安全，但机房 IP 和 SNI 不匹配会被打分风控。"},
            {"start": 510.0, "timestamp": "08:30", "text": "主力推荐 443 端口配自己的域名做伪装，Hysteria2 仅作备胎。"},
        ],
        comments=[
            {
                "author": "课代表A",
                "like": 320,
                "pinned": True,
                "content": "省流：独享静态 IP + 443 端口自建域名伪装 + 关闭明文面板。",
                "subreplies": [{"author": "网友B", "like": 45, "content": "补充：不要让微信支付宝走代理。"}],
            },
            {
                "author": "运维老王",
                "like": 88,
                "pinned": False,
                "content": "Scamalytics 分数高不代表一定不能用，更看重长期固定出口。",
                "subreplies": [],
            },
        ],
        danmaku_peaks=[
            {"seconds": 240, "timestamp": "04:00", "count": 28, "sample_texts": ["真实", "我的刚被封"]},
        ],
    )


def _valid_brief_dict() -> dict[str, Any]:
    return {
        "one_liner": "AI 平台严查共享与跳变 IP，自建独享出口配合 443 自伪装最稳。",
        "overview_branches": [
            {"label": "AI 出口风控", "items": ["按出口 IP 判定地区", "共享与跳变最易封号"]},
            {"label": "协议与打分机制", "items": ["协议隐身不等同连接隐身", "机房与 SNI 异常叠加扣分"]},
            {"label": "落地工程方案", "items": ["主力 443 自建域名伪装", "Hysteria2 仅作 UDP 备胎"]},
        ],
        "verdict": {
            "worth_watching": "看本邮件研报即可，核心原理与实操清单已完整提炼。",
            "audience": "自建节点用户与重度 AI 工具使用者",
            "pitfall_alert": "评论区提醒：Scamalytics 分数并非唯一标准，稳定独享更关键。",
        },
        "quick_takeaways": [
            {"title": "独享 IP 是底线", "detail": "共享机场多人共用且频繁跳节点，极易触发 AI 账号风控。", "timestamp": "01:35"},
            {"title": "行为画像叠加打分", "detail": "热门机房、明文面板与 SNI 不匹配会层层加分触发封锁。", "timestamp": "04:00"},
            {"title": "双路同出口方案", "detail": "443 端口 REALITY 伪装自有网站作主力，Hysteria2 作备胎。", "timestamp": "08:30"},
        ],
        "keywords": ["AI风控", "独享IP", "REALITY", "节点运维"],
    }


def _valid_deep_markdown() -> str:
    return """## 一、AI 时代为什么出口 IP 成为硬通货

```sectionmap
{"title":"本节导图：AI 平台风控逻辑","summary":"出口 IP 决定地区合规与账号信誉，共享跳变最易触发封禁。","points":[{"head":"地区合规闸门","desc":"Claude 与 OpenAI 入口先查出口地区"},{"head":"共享人数风控","desc":"机场节点多人混用导致信誉污染"},{"head":"独享固定出口","desc":"自建固定 IP 解决共享与跳变痛点"}]}
```

### 1. AI 平台入口严查出口 IP [01:35]

UP 主指出，AI 平台的风控核心已经从“能否连通”转向“出口 IP 是否长期独享且干净”。

- **地区合规拦截**：Claude 与 OpenAI 均在入口处校验出口 IP 归属地，不支持地区直接拒绝。
- **共享与跳变风险**：共享机场不仅人数密集，而且节点频繁切换，极易被识别为高危异常登录。

## 二、REALITY 封禁排查与工程落地

```mermaid
%% title: 本节导图：连接特征与风控判定链
flowchart TD
  A[客户端发起 443 连接] --> B{IP与SNI是否匹配}
  B -->|匹配自有域名| C[信誉分低正常放行]
  B -->|热门机房叠加明文面板| D[风险分超阈值封禁]
```

### 1. 协议隐身不等于连接隐身 [04:00]

UP 主引述社区排查思路认为，封禁往往是多维度特征叠加打分的结果。

| 风险维度 | 典型问题 | 规避建议 |
| --- | --- | --- |
| 伪装目标 | 套用热门大厂域名与机房不匹配 | 指向自己持有的合规网站 |
| 运维习惯 | 明文 HTTP 面板与境内直连 SSH | 面板走隧道并限制入口 |

### 2. 双路同出口实操方案 [08:30]

- **主力协议**：使用 443 端口配合最新 Xray 与 REALITY，伪装目标绑定自有域名。
- **备用链路**：同一台 VPS 上配置 Hysteria2 作为 UDP 备胎，避免单协议抖动失联。

## 评论区精华：课代表、补充与避坑

- **【课代表总结】** 核心方案可归纳为：独享静态 IP + 443 端口自建域名伪装 + 关闭明文面板。
- **【实测避坑】** 网友补充切勿让微信、支付宝等国内实名 App 走代理出口。

## 最值得带走的地方

1. AI 账号远离共享与高频跳变出口，固定独享 IP 比协议噱头更基础。
2. 封禁多为多维特征叠加打分，隐藏明文面板与匹配伪装域名至关重要。
3. 工程上采用 443 REALITY 主力 + Hysteria2 备胎同出口部署，兼顾隐蔽与可用性。
"""


def test_deepseek_message_history_and_reasoning_replay():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "thought step 1",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "search", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok":true}'},
    ]
    validate_message_history(messages)
    # Within same user turn, reasoning_content MUST be preserved!
    wire_same_turn = prepare_deepseek_messages(messages)
    assert wire_same_turn[2]["reasoning_content"] == "thought step 1"

    # Once a new user turn arrives, older assistant reasoning_content is stripped
    messages_next = [*messages, {"role": "user", "content": "wrap up"}]
    wire_next_turn = prepare_deepseek_messages(messages_next)
    assert "reasoning_content" not in wire_next_turn[2]

    # Missing tool result raises INVALID_REQUEST
    with pytest.raises(HarnessLLMError) as exc_info:
        validate_message_history(messages[:-1])
    assert exc_info.value.code == "INVALID_REQUEST"


def test_budgeted_web_searcher_enforces_hard_cap():
    calls: list[str] = []

    def fake_search(**kwargs: Any) -> SearchResponse:
        calls.append(kwargs["query"])
        return SearchResponse(
            query=kwargs["query"],
            results=[SearchResultItem(title="Result", url="https://example.com", snippet="ok")],
            duration_ms=42,
        )

    searcher = BudgetedWebSearcher(
        base_url="https://api.deepseek.com",
        api_key="sk-test-secret",
        enabled=True,
        max_calls=2,
        search_fn=fake_search,
    )
    r1, e1 = searcher.search("Xray REALITY")
    assert e1 is None and r1 is not None and searcher.remaining == 1
    r2, e2 = searcher.search("Scamalytics IP")
    assert e2 is None and r2 is not None and searcher.remaining == 0
    # 3rd call must be blocked without hitting fake_search!
    r3, e3 = searcher.search("Third blocked query")
    assert r3 is None and e3 is not None and "WEB_SEARCH_BUDGET_EXCEEDED" in e3
    assert len(calls) == 2


def test_harness_parallel_tools_retry_and_conclude_turn(tmp_path: Path):
    executed_order: list[str] = []
    attempts = 0

    def fake_step_caller(**kwargs: Any) -> AssistantTurn:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # First call simulates transient 429 rate limit -> RetryPolicy retries
            raise HarnessLLMError("rate limit", code="RATE_LIMIT", status_code=429)
        if attempts == 2:
            return AssistantTurn(
                content="",
                reasoning_content="need to check two sources then finish",
                tool_calls=[
                    ToolCall(id="call_1", name="read_a", arguments_raw='{"x": 1}'),
                    ToolCall(id="call_2", name="read_b", arguments_raw='{"x": 2}'),
                    ToolCall(id="call_3", name="finish", arguments_raw='{"ok": true}'),
                ],
                finish_reason="tool_calls",
                model="deepseek-flash",
                provider="api.deepseek.com",
                prompt_tokens=100,
                completion_tokens=40,
                duration_ms=200,
            )
        raise AssertionError("Loop should have concluded immediately after finish tool!")

    tools = [
        ToolDefinition(
            name="read_a",
            description="a",
            parameters={"type": "object"},
            handler=lambda args, ctx: (executed_order.append("a"), ToolOutcome(content="A"))[1],
            is_concurrency_safe=True,
        ),
        ToolDefinition(
            name="read_b",
            description="b",
            parameters={"type": "object"},
            handler=lambda args, ctx: (executed_order.append("b"), ToolOutcome(content="B"))[1],
            is_concurrency_safe=True,
        ),
        ToolDefinition(
            name="finish",
            description="finish",
            parameters={"type": "object"},
            handler=lambda args, ctx: (
                executed_order.append("finish"),
                ctx.conclude_turn(),
                ToolOutcome(content="DONE"),
            )[2],
            is_concurrency_safe=False,
        ),
    ]

    trace_path = tmp_path / "agent_trace.jsonl"
    agent = DeepSeekHarnessAgent(
        base_url="https://api.deepseek.com",
        api_key="sk-secret-key-999999",
        model="deepseek-flash",
        system_prompt="test",
        tools=tools,
        max_steps=6,
        retry_policy=RetryPolicy(max_retries=2, initial_delay_ms=10, max_delay_ms=20),
        step_caller=fake_step_caller,
        trace=SessionTrace(trace_path=trace_path, secrets=["sk-secret-key-999999"]),
    )
    res = agent.run("go")
    assert res.end_reason == "concluded"
    assert res.steps_taken == 1
    assert executed_order[-1] == "finish"
    assert set(executed_order[:2]) == {"a", "b"}
    assert trace_path.is_file()
    trace_raw = trace_path.read_text(encoding="utf-8")
    assert "sk-secret-key-999999" not in trace_raw
    assert '"type": "turn/end"' in trace_raw


def test_report_agent_quality_gate_rejects_bad_submission_and_self_repairs(tmp_path: Path):
    bundle = _sample_bundle()
    settings = Settings(
        llm_api_key="sk-dummy-test-key",
        agent_max_steps=6,
        agent_web_search_enabled=True,
        agent_max_web_searches=2,
    )

    step_num = 0
    seen_messages: list[list[dict[str, Any]]] = []

    def fake_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(
            query=kwargs["query"],
            results=[SearchResultItem(title="Project X REALITY", url="https://github.com/XTLS/REALITY", snippet="TLS camouflage")],
            duration_ms=35,
        )

    def fake_step_caller(**kwargs: Any) -> AssistantTurn:
        nonlocal step_num
        step_num += 1
        seen_messages.append(kwargs["messages"])

        if step_num == 1:
            # Step 1: Agent searches web + comments
            return AssistantTurn(
                content="",
                reasoning_content="Let me verify REALITY background and check comments",
                tool_calls=[
                    ToolCall(id="tc_ws", name="web_search", arguments_raw=json.dumps({"query": "XTLS REALITY"})),
                    ToolCall(id="tc_cm", name="search_comments", arguments_raw=json.dumps({"query": "Scamalytics"})),
                ],
                finish_reason="tool_calls",
                model="deepseek-flash",
                provider="api.deepseek.com",
                prompt_tokens=800,
                completion_tokens=120,
                duration_ms=300,
            )

        if step_num == 2:
            # Verify Step 1 reasoning_content was preserved in replay!
            assistant_msgs = [m for m in kwargs["messages"] if m.get("role") == "assistant"]
            assert assistant_msgs[0].get("reasoning_content") == "Let me verify REALITY background and check comments"

            # Step 2: Agent submits a FLAWED draft (raw JSON leak in one_liner + cluster timestamps)
            bad_brief = _valid_brief_dict()
            bad_brief["one_liner"] = '{ "one_liner": "raw json leak!" }'
            bad_md = _valid_deep_markdown().replace("[01:35]", "[01:35] [01:40] [01:45]")
            return AssistantTurn(
                content="",
                reasoning_content="Submitting initial draft",
                tool_calls=[
                    ToolCall(
                        id="tc_sub1",
                        name="submit_report",
                        arguments_raw=json.dumps({"brief": bad_brief, "deep_markdown": bad_md}, ensure_ascii=False),
                    )
                ],
                finish_reason="tool_calls",
                model="deepseek-flash",
                provider="api.deepseek.com",
                prompt_tokens=1200,
                completion_tokens=900,
                duration_ms=600,
            )

        if step_num == 3:
            # Verify the quality gate returned explicit rejection reasons!
            last_tool = [m for m in kwargs["messages"] if m.get("role") == "tool"][-1]
            payload = json.loads(last_tool["content"])
            assert payload["ok"] is False
            assert payload["status"] == "rejected"
            assert any("JSON" in item for item in payload["issues"])
            assert any("连续堆砌时间戳" in item for item in payload["issues"])

            # Step 3: Agent fixes both issues and resubmits!
            return AssistantTurn(
                content="",
                reasoning_content="Fixing brief one_liner and timestamp cluster",
                tool_calls=[
                    ToolCall(
                        id="tc_sub2",
                        name="submit_report",
                        arguments_raw=json.dumps(
                            {"brief": _valid_brief_dict(), "deep_markdown": _valid_deep_markdown()},
                            ensure_ascii=False,
                        ),
                    )
                ],
                finish_reason="tool_calls",
                model="deepseek-flash",
                provider="api.deepseek.com",
                prompt_tokens=1600,
                completion_tokens=950,
                duration_ms=620,
            )

        raise AssertionError(f"Unexpected step {step_num}; turn should have concluded at step 3")

    summary = run_report_agent(
        bundle,
        settings,
        work_dir=tmp_path,
        step_caller=fake_step_caller,
        search_fn=fake_search,
    )

    assert step_num == 3
    assert "{" not in summary.brief.one_liner
    assert len(summary.brief.overview_branches) == 3
    assert bundle.extra["agent_meta"]["steps_taken"] == 3
    assert bundle.extra["agent_meta"]["gate_attempts"] == 2
    assert bundle.extra["agent_meta"]["web_searches_used"] == 1
    assert (tmp_path / "agent_trace.jsonl").is_file()


def test_parse_brief_json_never_leaks_raw_json_on_broken_payload():
    # Exact broken pattern observed in V4 production email!
    broken_raw = '{\n  "one_liner": "AI 合规先查出口 IP，机场共享乱跳最吃亏；自建独享长期不变 IP 才稳。",\n  "verdict": {"worth_watching": "值得精读"},\n  "quick_takeaways": [broken'
    brief = parse_brief_json(broken_raw, fallback_title="测试标题")
    assert "{" not in brief.one_liner
    assert '"one_liner"' not in brief.one_liner
    assert "AI 合规先查出口 IP" in brief.one_liner
    assert brief.worth_watching == "值得精读"

    # Totally unparseable JSON garbage -> clean Chinese fallback, zero `{`
    garbage = '{ "broken": [1, 2,'
    brief2 = parse_brief_json(garbage, fallback_title="节点排查")
    assert "{" not in brief2.one_liner
    assert "节点排查" in brief2.one_liner


def test_validate_report_submission_catches_broken_mermaid_and_prose_wall():
    bundle = _sample_bundle()
    bad_md = """## 一、测试章节

```mermaid
flowchart TD
  only_one_node
```

""" + ("这是一段很长很长的散文式纯文本段落没有任何结构化拆分。" * 14) + "\n\n## 二、第二章节\n\n- **要点**：简短说明。\n"

    check = validate_report_submission(bundle, _valid_brief_dict(), bad_md)
    assert not check.ok
    assert any("mermaid" in e for e in check.hard_errors)
    assert any("超长纯文本段落" in e for e in check.style_errors)
    assert any("缺少标题下方的视觉导图" in e for e in check.style_errors)
