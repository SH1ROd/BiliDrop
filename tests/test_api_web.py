"""Offline FastAPI integration tests: public submit API, PWA manifest, admin auth & member setup."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bili_drop.config import Settings
from bili_drop.main import create_app


def _make_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        data_dir=tmp_path / "data",
        public_base_url="https://drop.example.com:18443",
        admin_password="super-secret-admin-pass",
    )
    app = create_app(settings=settings, start_worker=False)
    return TestClient(app)


def test_public_pages_and_pwa_manifest(tmp_path: Path):
    client = _make_client(tmp_path)
    assert client.get("/health").json()["status"] == "ok"

    mf = client.get("/manifest.json")
    assert mf.status_code == 200
    body = mf.json()
    assert body["share_target"]["action"] == "/share"

    assert client.get("/sw.js").status_code == 200
    assert "BiliDrop" in client.get("/share").text
    assert "管理后台" in client.get("/admin").text


def test_admin_auth_members_and_member_submission_flow(tmp_path: Path):
    client = _make_client(tmp_path)

    # Unauthenticated admin API rejected
    assert client.get("/api/admin/members").status_code == 401
    assert client.post("/api/admin/login", json={"password": "wrong"}).status_code == 401

    # Admin login succeeds and sets HttpOnly cookie
    login = client.post("/api/admin/login", json={"password": "super-secret-admin-pass"})
    assert login.status_code == 200
    assert client.get("/api/admin/me").json()["authenticated"] is True

    # Create two members
    r1 = client.post("/api/admin/members", json={"name": "Alice", "email": "alice@example.com"})
    assert r1.status_code == 201
    dad_token = r1.json()["setup"]["token"]
    dad_id = r1.json()["member"]["id"]
    assert "drop.example.com:18443/share#token=" in r1.json()["setup"]["pwa_bind_url"]
    assert r1.json()["setup"]["http_shortcuts_json"]["categories"][0]["name"] == "BiliDrop"

    r2 = client.post("/api/admin/members", json={"name": "Bob", "email": "bob@example.com"})
    sis_token = r2.json()["setup"]["token"]

    # Retrieve setup again (verifies Fernet encrypt/decrypt roundtrip + dual-platform guide texts)
    setup_again = client.get(f"/api/admin/members/{dad_id}/setup")
    assert setup_again.status_code == 200
    s_json = setup_again.json()
    assert s_json["token"] == dad_token
    assert dad_token in s_json["ios_guide_text"]
    assert dad_token in s_json["android_guide_text"]
    assert "/downloads/bilidrop.apk" in s_json["android_guide_text"]
    assert "/share#token=" not in s_json["android_guide_text"]

    # Update both Android & iOS guides live (persists in kv_state without redeploy)
    upd = client.put(
        "/api/admin/onboarding-guides",
        json={
            "platform": "all",
            "ios_shortcut_url": "https://www.icloud.com/shortcuts/custom123",
            "ios_template": "iOS：{shortcut_url}\n令牌：{token}",
            "android_apk_url": "https://drop.example.com:18443/downloads/v2.apk",
            "android_template": "APK：{apk_url}\n令牌：{token}",
        },
    )
    assert upd.status_code == 200
    setup_updated = client.get(f"/api/admin/members/{dad_id}/setup").json()
    assert setup_updated["ios_guide_text"] == f"iOS：https://www.icloud.com/shortcuts/custom123\n令牌：{dad_token}"
    assert setup_updated["android_guide_text"] == f"APK：https://drop.example.com:18443/downloads/v2.apk\n令牌：{dad_token}"

    # Invalid member token rejected (returns both detail and message for iOS Shortcuts)
    bad_sub = client.post("/api/v1/submit", json={"text": "https://b23.tv/abc"}, headers={"Authorization": "Bearer bad"})
    assert bad_sub.status_code == 401
    assert bad_sub.json()["message"] == bad_sub.json()["detail"]

    # Unsupported platform link rejected synchronously with 400
    unsup = client.post(
        "/api/v1/submit",
        json={"text": "https://example.com/not-bilibili"},
        headers={"Authorization": f"Bearer {dad_token}"},
    )
    assert unsup.status_code == 400
    assert unsup.json()["message"] == unsup.json()["detail"]

    # Valid Bilibili share text accepted immediately (202)
    ok_sub = client.post(
        "/api/v1/submit",
        json={"text": "【超棒教程】 https://b23.tv/xyz123"},
        headers={"Authorization": f"Bearer {dad_token}"},
    )
    assert ok_sub.status_code == 202
    task_id = ok_sub.json()["task_id"]
    assert "alice@example.com" in ok_sub.json()["message"]

    # Submitting member can query own task; other member cannot
    t_own = client.get(f"/api/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {dad_token}"})
    assert t_own.status_code == 200
    t_body = t_own.json()
    assert t_body["status"] == "queued"
    assert t_body["progress_pct"] == 5
    assert t_body["eta_seconds"] > 0
    assert "stage_label" in t_body

    t_other = client.get(f"/api/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {sis_token}"})
    assert t_other.status_code == 404

    # Admin sees task and stats
    tasks = client.get("/api/admin/tasks").json()["tasks"]
    assert len(tasks) == 1 and tasks[0]["id"] == task_id
    assert tasks[0]["eta_seconds"] > 0
    stats = client.get("/api/admin/stats").json()
    assert stats["queued"] == 1

    # Resetting token invalidates old token immediately
    reset = client.post(f"/api/admin/members/{dad_id}/reset-token")
    assert reset.status_code == 200
    new_token = reset.json()["setup"]["token"]
    assert new_token != dad_token
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {dad_token}"}).status_code == 401
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200


def test_estimate_task_progress_stages():
    from bili_drop.models import TaskRecord
    from bili_drop.web.progress import estimate_task_progress

    t_agent = TaskRecord(
        id="t1",
        member_id=1,
        raw_input="https://b23.tv/x",
        status="agent_running",
        started_at=1000.0,
        progress=[{"stage": "agent_running", "detail": "Agent 第 2/6 步思考与工具调度"}],
    )
    est = estimate_task_progress(t_agent, now=1035.0)
    assert est["phase_index"] == 1
    assert 40 <= est["progress_pct"] <= 85
    assert est["eta_seconds"] >= 16
    assert est["elapsed_seconds"] == 35
    assert "第 2/6 步" in est["stage_label"]

    t_done = TaskRecord(
        id="t2",
        member_id=1,
        raw_input="https://b23.tv/x",
        status="done",
        cache_hit=True,
        started_at=1000.0,
        finished_at=1004.0,
    )
    est_done = estimate_task_progress(t_done, now=1010.0)
    assert est_done["progress_pct"] == 100
    assert est_done["eta_seconds"] == 0
    assert est_done["elapsed_seconds"] == 4
    assert "缓存" in est_done["stage_label"]


def test_deepseek_billing_peak_offpeak_and_db_aggregation(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    from bili_drop.ai.billing import estimate_usage_cost_cny, is_deepseek_peak_time
    from bili_drop.db import Database

    bjt = timezone(timedelta(hours=8))
    # Monday 10:00 BJT -> Peak (2x); Monday 22:00 BJT -> Off-peak (1x)
    peak_ts = datetime(2026, 12, 21, 10, 0, tzinfo=bjt).timestamp()
    offpeak_ts = datetime(2026, 12, 21, 22, 0, tzinfo=bjt).timestamp()
    assert is_deepseek_peak_time(peak_ts) is True
    assert is_deepseek_peak_time(offpeak_ts) is False

    # 1M miss + 1M hit + 1M output on deepseek-flash off-peak = 1.00 + 0.02 + 4.00 = 5.02 CNY
    c_off = estimate_usage_cost_cny(
        stage="agent_step_1",
        model="deepseek-flash",
        prompt_tokens=2_000_000,
        cache_hit_tokens=1_000_000,
        completion_tokens=1_000_000,
        ts=offpeak_ts,
    )
    assert abs(c_off - 5.02) < 1e-5

    c_peak = estimate_usage_cost_cny(
        stage="agent_step_1",
        model="deepseek-flash",
        prompt_tokens=2_000_000,
        cache_hit_tokens=1_000_000,
        completion_tokens=1_000_000,
        ts=peak_ts,
    )
    assert abs(c_peak - 10.04) < 1e-5

    # Search = 0.005 CNY/call; ASR 3600s = 0.39 CNY
    assert abs(estimate_usage_cost_cny(stage="web_search_1", model="tools/search") - 0.005) < 1e-6
    assert abs(estimate_usage_cost_cny(stage="asr", model="asr", audio_seconds=3600.0) - 0.39) < 1e-6

    db = Database(tmp_path / "billing.db", tmp_path / "secrets")
    db.record_usage(
        task_id="task_a",
        stage="agent_step_1",
        provider="api.deepseek.com",
        model="deepseek-flash",
        prompt_tokens=100_000,
        cache_hit_tokens=50_000,
        completion_tokens=10_000,
    )
    db.record_usage(
        task_id="task_a",
        stage="web_search_1",
        provider="deepseek-search",
        model="tools/search",
    )
    summary = db.usage_summary(days=30)
    assert summary["period_cost_cny"] > 0
    assert summary["today_cost_cny"] > 0
    assert summary["search_calls"] == 1
    assert summary["search_cost_cny"] == 0.005
    costs = db.task_costs_by_ids(["task_a"])
    assert costs["task_a"] == summary["period_cost_cny"]


def test_admin_analytics_csv_trace_and_cache_clean(tmp_path: Path):
    import json
    import time

    from bili_drop.models import BriefSummary

    client = _make_client(tmp_path)
    assert client.post("/api/admin/login", json={"password": "super-secret-admin-pass"}).status_code == 200

    # Create two members and tasks
    m1 = client.post("/api/admin/members", json={"name": "UserA", "email": "usera@example.com"}).json()["member"]
    m2 = client.post("/api/admin/members", json={"name": "UserB", "email": "userb@example.com"}).json()["member"]
    db = client.app.state.db
    settings = client.app.state.settings

    t1 = db.create_task(member_id=m1["id"], raw_input="https://b23.tv/one", platform="bilibili", canonical_id="BV1TestOne")
    db.update_task(
        t1.id,
        status="done",
        title="测试视频一",
        finished_at=time.time(),
        progress_step={"stage": "extracting", "detail": "命中官方字幕"},
    )
    t2 = db.create_task(member_id=m2["id"], raw_input="https://b23.tv/one", platform="bilibili", canonical_id="BV1TestOne")
    db.update_task(t2.id, status="done", title="测试视频一", cache_hit=True, finished_at=time.time())

    db.record_usage(
        task_id=t1.id,
        stage="agent_step_1",
        provider="api.deepseek.com",
        model="deepseek-flash",
        prompt_tokens=80_000,
        cache_hit_tokens=30_000,
        completion_tokens=8_000,
    )
    db.record_usage(
        task_id=t1.id,
        stage="web_search_1",
        provider="deepseek-search",
        model="tools/search",
    )

    # Write a realistic agent_trace.jsonl file for t1
    work_dir = settings.cache_dir / "bilibili_BV1TestOne_p1"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "agent_trace.jsonl").write_text(
        json.dumps({"event": "llm_turn", "step": 1, "tool_calls": ["web_search"], "prompt_tokens": 80000, "cache_hit_tokens": 30000, "completion_tokens": 8000, "ts": time.time()}) + "\n"
        + json.dumps({"event": "tool_call", "tool": "web_search", "ok": True, "summary": "返回 5 条结果", "ts": time.time()}) + "\n",
        encoding="utf-8",
    )
    (work_dir / "dummy.bin").write_bytes(b"x" * 4096)

    # Members endpoint includes 30d report & cost stats
    members_res = client.get("/api/admin/members").json()["members"]
    m1_row = next(m for m in members_res if m["id"] == m1["id"])
    assert m1_row["reports_30d"] == 1
    assert m1_row["cost_30d"] > 0

    # Analytics endpoint supports member & category filters
    ana_all = client.get("/api/admin/analytics?days=7").json()
    assert len(ana_all["daily_series"]) == 7
    assert ana_all["summary"]["total_reports"] == 2
    assert ana_all["summary"]["cache_hits"] == 1
    assert ana_all["summary"]["total_cost_cny"] > 0
    assert ana_all["low_balance_threshold_cny"] == 20.0

    ana_search = client.get(f"/api/admin/analytics?days=7&member_id={m1['id']}&category=search").json()
    assert abs(ana_search["summary"]["total_cost_cny"] - 0.005) < 1e-6

    # CSV export includes UTF-8 BOM and rows
    csv_res = client.get("/api/admin/usage/export.csv?days=7")
    assert csv_res.status_code == 200
    assert csv_res.text.startswith("\ufeff")
    assert "BV1TestOne" in csv_res.text

    # Trace endpoint returns parsed agent_trace.jsonl events
    tr_res = client.get(f"/api/admin/tasks/{t1.id}/trace")
    assert tr_res.status_code == 200
    tr_body = tr_res.json()
    assert len(tr_body["agent_events"]) == 2
    assert "web_search" in tr_body["agent_events"][0]["detail"]

    # Cache status & clean
    db.save_cache(
        cache_key="bilibili:BV1TestOne:p1",
        platform="bilibili",
        canonical_id="BV1TestOne",
        part=1,
        title="测试视频一",
        author="UP",
        canonical_url="https://www.bilibili.com/video/BV1TestOne",
        brief=BriefSummary(one_liner="结论"),
        deep_markdown="## 一、核心",
        html_path=str(work_dir / "report.html"),
        archive_zip_path=str(work_dir / "raw.zip"),
        keyframes=[],
        meta={},
        ttl_days=7,
    )
    cs_before = client.get("/api/admin/cache/status").json()
    assert cs_before["item_count"] == 1
    assert cs_before["total_bytes"] >= 4096

    clean_all = client.post("/api/admin/cache/clean", json={"mode": "all"}).json()
    assert clean_all["ok"] is True
    assert clean_all["removed_rows"] == 1
    assert clean_all["cache"]["item_count"] == 0
    assert not work_dir.exists()


def test_member_credits_guardrails_maintenance_and_web_guide(tmp_path):
    settings = Settings(
        data_dir=tmp_path / "data",
        admin_password="secret-admin-password",
        public_base_url="https://drop.example.com",
        max_active_tasks_per_member=2,
    )
    app = create_app(settings, start_worker=False)
    client = TestClient(app)
    db = app.state.db

    assert client.post("/api/admin/login", json={"password": "secret-admin-password"}).status_code == 200

    # Create hosted credit-pack member (2 credits, daily limit 2, force_refresh disabled)
    c_res = client.post(
        "/api/admin/members",
        json={
            "name": "体验用户",
            "email": "trial@example.com",
            "credits_remaining": 2,
            "daily_limit": 2,
            "allow_force_refresh": False,
            "note": "闲鱼-体验包",
        },
    )
    assert c_res.status_code == 201
    c_body = c_res.json()
    mid = c_body["member"]["id"]
    token = c_body["setup"]["token"]
    assert c_body["member"]["credits_remaining"] == 2
    assert c_body["member"]["daily_limit"] == 2
    assert c_body["member"]["allow_force_refresh"] is False
    assert c_body["member"]["note"] == "闲鱼-体验包"
    assert "/share#token=" in c_body["setup"]["web_guide_text"]

    # Update web guide template live
    ug = client.put(
        "/api/admin/onboarding-guides",
        json={"platform": "web", "web_template": "网页直达：{bind_url}\n成员：{member_name}"},
    )
    assert ug.status_code == 200
    s_web = client.get(f"/api/admin/members/{mid}/setup").json()
    assert s_web["web_guide_text"].startswith("网页直达：https://drop.example.com/share#token=")

    # /api/v1/me exposes quota & purified flags
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["credits_remaining"] == 2
    assert me["is_unlimited"] is False
    assert me["daily_limit"] == 2
    assert me["allow_force_refresh"] is False

    # Submit #1 with force_refresh=True -> silently downgraded to False
    r1 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h1", "force_refresh": True},
    )
    assert r1.status_code == 202
    t1_id = r1.json()["task_id"]
    assert db.get_task(t1_id).force_refresh is False

    # Submit #2 succeeds (2 in-flight == 2 credits == max_active_tasks_per_member)
    r2 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h2"},
    )
    assert r2.status_code == 202
    t2_id = r2.json()["task_id"]

    # Submit #3 blocked by active queue cap (429) with message field for iOS/APK
    r3 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h3"},
    )
    assert r3.status_code == 429
    assert "正在排队" in r3.json()["message"]

    # Fail task #1 -> NO credit charged and does NOT count against daily limit
    db.update_task(t1_id, status="failed", error_message="boom")
    assert db.get_member(mid).credits_remaining == 2

    # Finish task #2 -> atomically charges 1 credit (idempotent!)
    charged, rem = db.finalize_task_done_and_charge(t2_id, progress_detail="done")
    assert charged is True and rem == 1
    charged_again, rem_again = db.finalize_task_done_and_charge(t2_id, progress_detail="done again")
    assert charged_again is False and rem_again == 1
    assert db.get_member(mid).credits_remaining == 1

    # Submit #4 succeeds (1 credit left, today_used=1 < 2), finish -> credits drop to 0
    r4 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h4"},
    )
    assert r4.status_code == 202
    db.finalize_task_done_and_charge(r4.json()["task_id"], progress_detail="done")
    assert db.get_member(mid).credits_remaining == 0

    # Submit #5 blocked by 0 credits (403)
    r5 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h5"},
    )
    assert r5.status_code == 403
    assert "点数已用完" in r5.json()["message"]

    # Top up +20 via admin API -> now blocked by daily_limit (today_used=2 >= 2 -> 429)
    top = client.post(f"/api/admin/members/{mid}/credits", json={"delta": 20})
    assert top.status_code == 200
    assert top.json()["member"]["credits_remaining"] == 20

    r6 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h6"},
    )
    assert r6.status_code == 429
    assert "今日投递已达上限" in r6.json()["message"]

    # Enable global maintenance mode -> 503 with custom message
    m_res = client.put(
        "/api/admin/maintenance",
        json={"enabled": True, "message": "B 站凭证例行维护，10 分钟后恢复"},
    )
    assert m_res.status_code == 200
    r7 = client.post(
        "/api/v1/submit",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "https://www.bilibili.com/video/BV1Aa411x7h7"},
    )
    assert r7.status_code == 503
    assert "例行维护" in r7.json()["message"]
