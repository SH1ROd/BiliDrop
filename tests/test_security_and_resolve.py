"""Offline unit tests for SSRF protection, Bilibili share-text resolution, WBI & RSA correspondPath."""

from __future__ import annotations

import pytest

from bili_drop.readers.base import ReaderError
from bili_drop.readers.bilibili.auth import compute_correspond_path, extract_refresh_csrf
from bili_drop.readers.bilibili.client import wbi_sign
from bili_drop.readers.bilibili.resolve import is_bilibili_input, resolve_bilibili_input
from bili_drop.security import SecurityError, redact_secrets, validate_public_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost:8000/admin",
        "http://127.0.0.1:3000/api",
        "http://192.168.1.100:3000/",
        "http://10.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "https://user:pass@www.bilibili.com/video/BV1xx411c7mD",
        "http://nas.local:5000/",
    ],
)
def test_ssrf_blocks_private_and_unsafe_urls(bad_url: str):
    with pytest.raises(SecurityError):
        validate_public_url(bad_url, resolve_dns=False)


def test_validate_public_ip_allowed():
    assert validate_public_url("https://1.1.1.1/test", resolve_dns=False) == "https://1.1.1.1/test"


def test_resolve_mobile_share_text_shortlink_and_part():
    share_text = "【深度评测：2026最新家庭NAS方案】 https://b23.tv/AbCdEfG 真的太强了！"
    assert is_bilibili_input(share_text)

    def fake_redirect(url: str) -> str:
        assert url == "https://b23.tv/AbCdEfG"
        return "https://www.bilibili.com/video/BV1xgmDzsEz6/?p=3&spm_id_from=333.337"

    target = resolve_bilibili_input(share_text, redirect_resolver=fake_redirect)
    assert target.platform == "bilibili"
    assert target.canonical_id == "BV1xgmDzsEz6"
    assert target.part == 3
    assert target.canonical_url == "https://www.bilibili.com/video/BV1xgmDzsEz6?p=3"
    assert target.cache_key == "bilibili:BV1xgmDzsEz6:p3"


def test_resolve_bare_bvid_and_avid():
    t1 = resolve_bilibili_input("帮我看看这个视频 BV1xx411c7mD 讲了啥")
    assert t1.canonical_id == "BV1xx411c7mD"
    assert t1.part == 1

    t2 = resolve_bilibili_input("av170001", aid_to_bvid=lambda aid: "BV17x411w7KC")
    assert t2.canonical_id == "BV17x411w7KC"


def test_resolve_rejects_live_and_bangumi():
    with pytest.raises(ReaderError, match="直播间"):
        resolve_bilibili_input("https://live.bilibili.com/12345")
    with pytest.raises(ReaderError, match="番剧"):
        resolve_bilibili_input("https://www.bilibili.com/bangumi/play/ep12345")


def test_wbi_sign_deterministic():
    img_k = "7cd084941338484aae1ad9425b84077c"
    sub_k = "4932caff0ff746eab6f01bf08b70ac45"
    signed = wbi_sign({"bvid": "BV1xx411c7mD", "cid": 12345}, img_k, sub_k, wts=1700000000)
    assert signed["wts"] == "1700000000"
    assert len(signed["w_rid"]) == 32
    assert signed == wbi_sign({"bvid": "BV1xx411c7mD", "cid": 12345}, img_k, sub_k, wts=1700000000)


def test_correspond_path_and_csrf_extraction():
    hex_path = compute_correspond_path(1734700000000)
    assert len(hex_path) == 256  # 1024-bit RSA key -> 128 bytes -> 256 hex chars
    int(hex_path, 16)
    html = '<html><body><div id="1-name">abc123csrf_token</div></body></html>'
    assert extract_refresh_csrf(html) == "abc123csrf_token"


def test_redact_secrets():
    msg = "Failed calling with sk-secret-999999 and pwd=my-smtp-secret"
    out = redact_secrets(msg, ["sk-secret-999999", "my-smtp-secret"])
    assert "sk-secret-999999" not in out
    assert "my-smtp-secret" not in out
    assert out.count("[REDACTED]") == 2
