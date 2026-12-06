"""Unit and integration tests for features ported from nyanshiba/muse-tan & upstream watch."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.instagram import (
    extract_instagram_embed_media,
    fetch_instagram_url,
    parse_instagram_embed_html,
)
from super_crawl.adapters.x_thread import (
    expand_tco_links,
    extract_article_code_blocks,
    extract_article_full_text,
    extract_links_from_html,
    extract_note_full_text,
    fetch_x_thread,
    parse_x_status_target,
)
from super_crawl.cli import app
from super_crawl.config import OmniConfig
from super_crawl.http_client import HttpResponse
from super_crawl.mcp_server import mcp
from super_crawl.models import Platform
from super_crawl.router import detect_platform

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class _StubThreadHttp:
    routes: dict[str, HttpResponse]
    calls: list[str] = field(default_factory=list)

    async def get(self, url: str, **kwargs: object) -> HttpResponse:
        params = kwargs.get("params") or {}
        key = f"{url}?id={params['id']}" if isinstance(params, dict) and "id" in params else url
        self.calls.append(key)
        if key in self.routes:
            return self.routes[key]
        return HttpResponse(status_code=404, url=url, text="", headers={})


def _make_ctx(tmp_path: Path, routes: dict[str, HttpResponse]) -> AdapterContext:
    http = _StubThreadHttp(routes=routes)
    cfg = OmniConfig(home_dir=tmp_path)
    return AdapterContext(config=cfg, http=http)  # type: ignore[arg-type]


def test_parse_x_status_target_variants() -> None:
    assert parse_x_status_target("https://x.com/alice/status/2000000000000000001") == (
        "alice",
        "2000000000000000001",
    )
    assert parse_x_status_target("https://m.twitter.com/bob/statuses/2000000000000000002") == (
        "bob",
        "2000000000000000002",
    )
    assert parse_x_status_target("https://api.fxtwitter.com/carol/status/2000000000000000003") == (
        "carol",
        "2000000000000000003",
    )
    assert parse_x_status_target(
        "https://publish.twitter.com/oembed?url=https%3A%2F%2Fx.com%2Fdave%2Fstatus%2F2000000000000000004"
    ) == ("dave", "2000000000000000004")
    assert parse_x_status_target("2000000000000000005") == ("i", "2000000000000000005")
    assert (
        detect_platform("https://publish.twitter.com/oembed?url=https://x.com/a/status/1")
        == Platform.X
    )


def test_extract_note_full_text_and_tco_expansion() -> None:
    truncated = "Deep dive on zero-login scraping and resilient HTTP parsing https://t.co/abc123…"
    full_note = (
        "Deep dive on zero-login scraping and resilient HTTP parsing "
        "https://t.co/abc123 across 26 platforms with offline FTS5 archiving and thread reconstruction."
    )
    escaped_note = json.dumps(full_note)[1:-1].replace('"', '\\"')
    html = (
        f'<script>{{"text":"{escaped_note}","expanded_url":"https://example.com/spec",'
        f'"url":"https://t.co/abc123"}}</script>'
    )
    recovered = extract_note_full_text(html, truncated)
    assert recovered == full_note
    links = extract_links_from_html(html)
    assert ("https://t.co/abc123", "https://example.com/spec") in links
    expanded = expand_tco_links(recovered or "", links)
    assert "https://example.com/spec" in expanded
    assert "https://t.co/abc123" not in expanded


def test_extract_article_draftjs_and_code_blocks() -> None:
    blocks = [
        {"type": "header-two", "text": "Architecture"},
        {"type": "unstyled", "text": "Intro paragraph explaining the Draft.js article layout."},
        {"type": "atomic", "text": ""},
        {"type": "unstyled", "text": "Closing notes."},
    ]
    raw_state = json.dumps({"content_state": {"blocks": blocks}})
    page_html = (
        f"<script>{raw_state}</script>"
        '<div class="x-article-code group"><pre><code>print("hello x-article")</code></pre></div>'
    )
    assert extract_article_code_blocks(page_html) == ['print("hello x-article")']
    article_md = extract_article_full_text(
        page_html,
        title="Full Article Title",
        preview="Architecture",
    )
    assert article_md is not None
    assert "# Full Article Title" in article_md
    assert "## Architecture" in article_md
    assert '```\nprint("hello x-article")\n```' in article_md


async def test_fetch_x_thread_up_down_quote_replies_and_article(tmp_path: Path) -> None:
    synd_url = "https://cdn.syndication.twimg.com/tweet-result"
    anc_id = "2000000000000000001"
    root_id = "2000000000000000010"
    mid_id = "2000000000000000020"
    leaf_id = "2000000000000000030"
    reply_id = "2000000000000000040"
    quote_id = "2000000000000000099"

    def _synd_json(payload: dict[str, Any]) -> HttpResponse:
        return HttpResponse(status_code=200, url=synd_url, text=json.dumps(payload), headers={})

    article_blocks = json.dumps(
        {
            "content_state": {
                "blocks": [
                    {"type": "header-two", "text": "Key Findings"},
                    {"type": "unstyled", "text": "Full article content reconstructed from page."},
                ]
            }
        }
    )

    routes: dict[str, HttpResponse] = {
        f"{synd_url}?id={anc_id}": _synd_json(
            {
                "id_str": anc_id,
                "text": "Original question from another user",
                "user": {"screen_name": "other_user", "name": "Other"},
                "favorite_count": 3,
            }
        ),
        f"{synd_url}?id={root_id}": _synd_json(
            {
                "id_str": root_id,
                "in_reply_to_status_id_str": anc_id,
                "text": "1/ Here is the thread breakdown https://t.co/doc1",
                "entities": {
                    "urls": [
                        {"url": "https://t.co/doc1", "expanded_url": "https://docs.example.com"}
                    ]
                },
                "user": {"screen_name": "author_a", "name": "Author A"},
                "quoted_tweet": {
                    "id_str": quote_id,
                    "text": "Quoted context snippet",
                    "user": {"screen_name": "quoted_u"},
                },
                "favorite_count": 50,
            }
        ),
        f"{synd_url}?id={mid_id}": _synd_json(
            {
                "id_str": mid_id,
                "in_reply_to_status_id_str": root_id,
                "text": "2/ Second part of the thread",
                "user": {"screen_name": "author_a", "name": "Author A"},
                "favorite_count": 25,
            }
        ),
        f"{synd_url}?id={leaf_id}": _synd_json(
            {
                "id_str": leaf_id,
                "in_reply_to_status_id_str": mid_id,
                "text": "3/ Attached full article",
                "article": {"title": "Deep Spec", "preview_text": "Key Findings"},
                "user": {"screen_name": "author_a", "name": "Author A"},
                "favorite_count": 40,
            }
        ),
        f"{synd_url}?id={reply_id}": _synd_json(
            {
                "id_str": reply_id,
                "in_reply_to_status_id_str": mid_id,
                "text": "Great thread thanks!",
                "user": {"screen_name": "reader_b", "name": "Reader B"},
                "favorite_count": 2,
            }
        ),
        f"{synd_url}?id={quote_id}": _synd_json(
            {
                "id_str": quote_id,
                "text": "Full quoted post text hydrated",
                "user": {"screen_name": "quoted_u", "name": "Quoted User"},
                "favorite_count": 90,
            }
        ),
        f"https://x.com/author_a/status/{mid_id}": HttpResponse(
            status_code=200,
            url=f"https://x.com/author_a/status/{mid_id}",
            text=f'"rest_id":"{leaf_id}" conversationthread-{reply_id}',
            headers={},
        ),
        f"https://x.com/author_a/status/{leaf_id}": HttpResponse(
            status_code=200,
            url=f"https://x.com/author_a/status/{leaf_id}",
            text=f"<html><script>{article_blocks}</script></html>",
            headers={},
        ),
    }

    ctx = _make_ctx(tmp_path, routes)
    res_no_replies = await fetch_x_thread(
        ctx, f"https://x.com/author_a/status/{mid_id}", include_replies=False
    )
    assert res_no_replies.ok is True
    roles = [it.extra["thread_role"] for it in res_no_replies.items]
    assert roles == ["ancestor", "thread", "thread", "thread", "quoted"]
    assert "https://docs.example.com" in res_no_replies.items[1].text
    assert "## Key Findings" in res_no_replies.items[3].text
    assert res_no_replies.items[4].text == "Full quoted post text hydrated"
    diag = res_no_replies.items[0].extra["thread_diagnostics"]
    assert diag["posts_count"] == 3
    assert diag["ancestors_count"] == 1
    assert diag["quoted_count"] == 1
    assert diag["replies_count"] == 1
    assert diag["chain_ok"] is True

    res_with_replies = await fetch_x_thread(
        ctx, f"https://x.com/author_a/status/{mid_id}", include_replies=True
    )
    assert any(
        it.extra["thread_role"] == "reply" and it.id == reply_id for it in res_with_replies.items
    )


async def test_instagram_carousel_and_og_image_fallback(tmp_path: Path) -> None:
    carousel_html = (
        '<html><body><a class="Username">studio_tri</a>'
        '<div class="Caption"><a class="CaptionUsername">studio_tri</a>Carousel showcase</div>'
        '<script>{"edge_sidecar_to_children":{"edges":['
        '{"node":{"id":"101","shortcode":"Cslide1","is_video":false,'
        '"display_url":"https:\\/\\/cdn.example.com\\/slide1.jpg?a=1\\u0026b=2"}},'
        '{"node":{"id":"102","shortcode":"Cslide2","is_video":true,'
        '"display_url":"https:\\/\\/cdn.example.com\\/slide2.mp4?c=3&amp;d=4"}}'
        "]}}</script></body></html>"
    )
    media = extract_instagram_embed_media(carousel_html)
    assert len(media) == 2
    assert media[0]["url"] == "https://cdn.example.com/slide1.jpg?a=1&b=2"
    assert media[0]["child_shortcode"] == "Cslide1"
    assert media[1]["is_video"] is True

    parsed = parse_instagram_embed_html(
        carousel_html, "https://www.instagram.com/p/Ccar1/embed/captioned/"
    )
    assert parsed is not None
    assert len(parsed.media) == 2
    assert parsed.extra["carousel_count"] == 2
    assert parsed.extra["child_shortcodes"] == ["Cslide1", "Cslide2"]

    # Empty embed -> post page og:image fallback
    ctx = _make_ctx(
        tmp_path,
        {
            "https://www.instagram.com/p/Cog1/embed/captioned/": HttpResponse(
                status_code=200,
                url="https://www.instagram.com/p/Cog1/embed/captioned/",
                text="<html><body>App shell</body></html>",
                headers={},
            ),
            "https://www.instagram.com/p/Cog1/": HttpResponse(
                status_code=200,
                url="https://www.instagram.com/p/Cog1/",
                text=(
                    '<html><head><meta property="og:title" content="Brand Post" />'
                    '<meta property="og:image" content="https://cdn.example.com/og.jpg?w=640&amp;h=640" />'
                    "</head><body></body></html>"
                ),
                headers={},
            ),
        },
    )
    og_res = await fetch_instagram_url(ctx, "https://www.instagram.com/p/Cog1/")
    assert og_res.ok is True
    assert og_res.strategy_used == "instagram_og_meta"
    assert og_res.items[0].media[0].url == "https://cdn.example.com/og.jpg?w=640&h=640"
    assert og_res.items[0].extra["og_fallback"] is True


async def test_cli_thread_help_and_mcp_registration() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["thread", "--help"], env={"NO_COLOR": "1", "TERM": "dumb"})
    assert res.exit_code == 0
    plain = re.sub(r"\x1b\[[0-9;]*m", "", res.stdout)
    assert "--include-replies" in plain

    tools = await mcp.list_tools()
    assert "super_crawl_thread" in {t.name for t in tools}


def test_sync_upstreams_validate() -> None:
    val = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "sync_upstreams.py"), "--validate"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val.returncode == 0, val.stderr


def test_x_article_js_escape_fallback() -> None:
    raw_html = (
        '\\"content_state\\":{\\"blocks\\":[{\\"type\\":\\"header-one\\",'
        '\\"text\\":\\"Escape \\x3CTest\\x3E\\"},'
        '{\\"type\\":\\"unstyled\\",\\"text\\":\\"Body line\\"}]}'
    )
    text = extract_article_full_text(raw_html)
    assert text is not None
    assert "Escape" in text and "Body line" in text


async def test_x_thread_tombstone_reason_recorded(tmp_path: Path) -> None:
    ctx = _make_ctx(
        tmp_path,
        {
            "https://cdn.syndication.twimg.com/tweet-result?id=2000000000000000099": HttpResponse(
                status_code=200,
                url="https://cdn.syndication.twimg.com/tweet-result?id=2000000000000000099",
                text=json.dumps(
                    {
                        "__typename": "TweetTombstone",
                        "tombstone": {"text": {"text": "This Post is from a suspended account."}},
                    }
                ),
                headers={"content-type": "application/json"},
            )
        },
    )
    res = await fetch_x_thread(ctx, "https://x.com/user/status/2000000000000000099")
    assert res.ok is False
    assert any(
        "tombstone" in pe.message and "suspended account" in pe.message
        for pe in res.provider_errors
    )
