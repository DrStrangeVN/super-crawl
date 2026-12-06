"""Zero-login X thread, long-form Note Tweet, and X Article reconstruction.

Adapted from `nyanshiba/muse-tan` (`custom.x_thread`, MIT) and `nyanshiba/harness-bonsai` (`x-thread`, MIT).
"""

from __future__ import annotations

import html as html_mod
import json
import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ProviderError,
    ScrapeResult,
)

if TYPE_CHECKING:
    from super_crawl.adapters.base import AdapterContext

_STATUS_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.|m\.)?(?:x|twitter)\.com/([^/]+)/status(?:es)?/(\d+)"
)
_MIRROR_HOST_RE = re.compile(r"^(?:api\.)?(?:fxtwitter|vxtwitter|fixupx)\.com$")
_MIRROR_PATH_RE = re.compile(r"^/(?:i/web/|i/|(?P<user>[^/]+)/)status(?:es)?/(?P<id>\d+)")
_BARE_ID_RE = re.compile(r"^\d{15,22}$")

_REST_ID_RE = re.compile(r'\\?"rest_id\\?":\\?"(\d{19})\\?"')
_CONVERSATION_RE = re.compile(r"conversationthread-(\d{19})")
_FALLBACK_ID_RE = re.compile(r"\b2\d{18}\b")
_TEXT_RE = re.compile(r'"text":"((?:[^"\\]|\\.)*)"')
_EXPANDED_RE = re.compile(
    r'"expanded_url":"((?:[^"\\]|\\.)*)"[^{}]{0,240}?"url":"((?:[^"\\]|\\.)*)"'
)
_WS_RE = re.compile(r"\s+")
_TCO_RE = re.compile(r"https://t\.co/[A-Za-z0-9]+")


def _syndication_token(tweet_id: str) -> str:
    """Compute the base36 token expected by cdn.syndication.twimg.com/tweet-result."""
    val = (int(tweet_id) / 1e15) * math.pi
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    integer = int(val)
    frac = val - integer
    digits: list[str] = []
    while integer:
        digits.append(chars[integer % 36])
        integer //= 36
    out = "".join(reversed(digits)) or "0"
    for _ in range(10):
        frac *= 36
        d = int(frac)
        out += chars[d]
        frac -= d
    return out.replace("0", "")[:12] or "1"


def id_cmp_key(post_id: str) -> tuple[int, str]:
    """Snowflake ID comparison key matching length-then-lexicographic order."""
    return (len(post_id), post_id)


def parse_x_status_target(url_or_id: str) -> tuple[str, str] | None:
    """Resolve (author_or_i, status_id) from x.com, mirrors, oembed URLs, or bare IDs."""
    raw = url_or_id.strip()
    if not raw:
        return None
    if _BARE_ID_RE.fullmatch(raw):
        return ("i", raw)
    if m := _STATUS_URL_RE.search(raw):
        return (m.group(1), m.group(2))
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host and _MIRROR_HOST_RE.match(host):
        if m := _MIRROR_PATH_RE.match(parsed.path):
            return (m.group("user") or "i", m.group("id"))
        return None
    if host == "publish.twitter.com":
        inner = parse_qs(parsed.query).get("url", [None])[0]
        if inner:
            return parse_x_status_target(inner)
    return None


def extract_candidate_ids(html: str, known: set[str], min_id: str) -> list[str]:
    """Extract sorted candidate snowflake status IDs newer than `min_id` from status HTML."""
    min_key = id_cmp_key(min_id)
    primary = list(dict.fromkeys(_REST_ID_RE.findall(html) + _CONVERSATION_RE.findall(html)))
    pool = primary if primary else list(dict.fromkeys(_FALLBACK_ID_RE.findall(html)))
    return sorted(
        (cid for cid in pool if cid not in known and id_cmp_key(cid) > min_key),
        key=id_cmp_key,
    )


def _norm_ws(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _decode_json_string(raw: str) -> str | None:
    try:
        val = json.loads(f'"{raw}"')
        return val if isinstance(val, str) else None
    except Exception:
        return None


def _decode_json_strings(html: str) -> list[str]:
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    out: list[str] = []
    for m in _TEXT_RE.finditer(unescaped):
        val = _decode_json_string(m.group(1))
        if val is not None:
            out.append(val)
    return out


def _note_prefix_key(text: str) -> str:
    normalized = _norm_ws(text)
    normalized = re.sub(r"\s*https?://t\.co/\w+\s*$", "", normalized, flags=re.I)
    normalized = re.sub(r"…\s*$", "", normalized).strip()
    return normalized[:120]


def extract_note_full_text(html: str, truncated: str) -> str | None:
    """Recover untruncated Note Tweet text embedded in public X status page HTML."""
    texts = [t for t in _decode_json_strings(html) if len(t) > len(truncated) + 20]
    if not texts:
        return None
    key = _note_prefix_key(truncated)
    if not key:
        return None
    matches = [t for t in texts if _norm_ws(t).startswith(key)]
    if not matches:
        return None
    return max(matches, key=len)


def extract_links_from_syndication(payload: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Extract (tco_url, expanded_url) pairs from syndication entities."""
    out: list[tuple[str, str]] = []
    entities = (payload or {}).get("entities") or {}
    for ent in list(entities.get("urls") or []) + list(entities.get("media") or []):
        if not isinstance(ent, dict):
            continue
        tco = ent.get("url")
        expanded = ent.get("expanded_url") or ent.get("media_url_https")
        if isinstance(tco, str) and isinstance(expanded, str) and tco and expanded:
            out.append((tco, expanded))
    return out


def extract_links_from_html(html: str) -> list[tuple[str, str]]:
    """Extract (tco_url, expanded_url) pairs from unescaped X status page HTML."""
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in _EXPANDED_RE.finditer(unescaped):
        expanded = _decode_json_string(m.group(1))
        tco = _decode_json_string(m.group(2))
        if not expanded or not tco or not tco.startswith("https://t.co/"):
            continue
        if tco in seen:
            continue
        seen.add(tco)
        out.append((tco, expanded))
    return out


def expand_tco_links(text: str, links: list[tuple[str, str]]) -> str:
    """Replace short `https://t.co/...` links in text with expanded URLs."""
    out = text
    for tco, expanded in sorted(links, key=lambda pair: -len(pair[0])):
        if tco and tco in out:
            out = out.replace(tco, expanded)
    return out


def _extract_json_array(text: str, start: int) -> list[Any] | None:
    """Bracket-matched JSON array parser starting at `text[start] == '['`."""
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(text[start : idx + 1])
                    return parsed if isinstance(parsed, list) else None
                except Exception:
                    return None
    return None


def _tolerant_unescape(raw: str) -> str:
    """Unescape one JSON-string layer while preserving JS-only escapes (e.g. \\x3C)."""
    out: list[str] = []
    simple = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
                continue
            if nxt == "u":
                hp = raw[i + 2 : i + 6]
                if len(hp) == 4 and all(c in "0123456789abcdefABCDEF" for c in hp):
                    out.append(chr(int(hp, 16)))
                    i += 6
                    continue
            out.append("\\\\")
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _article_blocks_escaped(page_html: str) -> list[Any] | None:
    """Fallback blocks extraction on raw escaped HTML when JS-only escapes break naive unescaping."""
    match = re.search(r'\\"blocks\\":\[', page_html)
    if not match:
        return None
    start = match.end() - 1
    depth = 0
    in_str = False
    i = start
    while i < len(page_html):
        ch = page_html[i]
        if ch == "\\":
            if i + 1 < len(page_html) and page_html[i + 1] == '"':
                in_str = not in_str
            i += 2
            continue
        if not in_str:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(_tolerant_unescape(page_html[start : i + 1]))
                        return parsed if isinstance(parsed, list) else None
                    except Exception:
                        return None
        i += 1
    return None


def extract_article_code_blocks(page_html: str) -> list[str]:
    """Extract plain-text code blocks rendered inside `<div class="x-article-code group...">`."""
    unescaped = page_html.replace('\\"', '"').replace("\\\\", "\\")
    codes: list[str] = []
    for m in re.finditer(r'class="x-article-code group', unescaped):
        pre_start = unescaped.find("<pre", m.start())
        if pre_start < 0:
            continue
        pre_end = unescaped.find("</pre>", pre_start)
        if pre_end < 0:
            continue
        text = html_mod.unescape(re.sub(r"<[^>]+>", "", unescaped[pre_start:pre_end])).strip()
        if text and text not in codes:
            codes.append(text)
    return codes


def extract_article_full_text(
    html: str,
    title: str | None = None,
    preview: str | None = None,
) -> str | None:
    """Rebuild long-form X Article Markdown from embedded Draft.js `content_state` blocks."""
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    idx = unescaped.find('"content_state"')
    if idx < 0:
        return None
    bidx = unescaped.find('"blocks":', idx)
    if bidx < 0:
        return None
    start = unescaped.find("[", bidx)
    if start < 0:
        return None
    blocks = _extract_json_array(unescaped, start)
    if not blocks:
        blocks = _article_blocks_escaped(html)
    if not blocks:
        return None

    parts: list[tuple[str, str | None]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "unstyled")
        text = str(block.get("text") or "")
        if btype == "atomic":
            parts.append(("atomic", None))
            continue
        if not text.strip():
            continue
        parts.append(("text", f"## {text}" if btype.startswith("header") else text))

    texts = [val for kind, val in parts if kind == "text" and val is not None]
    if not texts:
        return None
    if preview:
        plain = re.sub(r"^## ", "", "\n\n".join(texts), flags=re.M)
        if not _norm_ws(plain).startswith(_norm_ws(preview)[:40]):
            return None

    codes = extract_article_code_blocks(html)
    atomic_indices = [i for i, (kind, _) in enumerate(parts) if kind == "atomic"]
    if len(codes) == 1 and atomic_indices:
        parts[atomic_indices[-1]] = ("text", f"```\n{codes[0]}\n```")
    elif codes:
        for code in codes:
            parts.append(("text", f"```\n{code}\n```"))

    body = "\n\n".join(val for kind, val in parts if kind == "text" and val is not None)
    if title and _norm_ws(title) not in _norm_ws(body):
        body = f"# {title}\n\n{body}"
    return body


@dataclass
class _ThreadPost:
    id: str
    author: str
    author_name: str | None
    avatar_url: str | None
    verified: bool
    created_at: str | None
    favorite_count: int | None
    replies_count: int | None
    text: str
    is_note: bool
    is_article: bool
    article_title: str | None
    article_preview: str | None
    parent: str | None
    links: list[tuple[str, str]]
    media: list[MediaItem]
    quotes: list[dict[str, Any]]
    full_text: str | None = None
    quote_of: str | None = None


@dataclass
class _ThreadState:
    start_id: str
    posts: list[_ThreadPost] = field(default_factory=list)
    ancestors: list[_ThreadPost] = field(default_factory=list)
    replies: list[_ThreadPost] = field(default_factory=list)
    quoted: list[_ThreadPost] = field(default_factory=list)
    excluded: int = 0
    start_page_ok: bool = True
    uncompleted_longform: int = 0


def _media_from_syndication(payload: dict[str, Any] | None) -> list[MediaItem]:
    media: list[MediaItem] = []
    seen: set[str] = set()
    for photo in (payload or {}).get("photos") or []:
        if isinstance(photo, dict) and photo.get("url"):
            u = str(photo["url"])
            if u not in seen:
                seen.add(u)
                media.append(MediaItem(kind="image", url=u))
    for md in (payload or {}).get("mediaDetails") or []:
        if isinstance(md, dict) and md.get("media_url_https"):
            u = str(md["media_url_https"])
            if u not in seen:
                seen.add(u)
                media.append(MediaItem(kind=str(md.get("type") or "image"), url=u))
    return media


def _to_thread_post(payload: dict[str, Any], *, quote_of: str | None = None) -> _ThreadPost:
    user = payload.get("user") or {}
    article = payload.get("article") or {}
    note = payload.get("note_tweet") or {}
    quoted = payload.get("quoted_tweet") or {}
    quotes = [quoted] if isinstance(quoted, dict) and quoted.get("id_str") else []
    raw_text = str(note.get("text") or payload.get("text") or "")
    fav = payload.get("favorite_count")
    conv = payload.get("conversation_count")
    return _ThreadPost(
        id=str(payload.get("id_str") or payload.get("id") or ""),
        author=str(user.get("screen_name") or "i"),
        author_name=user.get("name"),
        avatar_url=user.get("profile_image_url_https"),
        verified=bool(user.get("verified") or user.get("is_blue_verified")),
        created_at=payload.get("created_at"),
        favorite_count=fav if isinstance(fav, int) else None,
        replies_count=conv if isinstance(conv, int) else None,
        text=raw_text,
        is_note="note_tweet" in payload or len(raw_text) > 270,
        is_article=bool(article),
        article_title=article.get("title") if isinstance(article, dict) else None,
        article_preview=article.get("preview_text") if isinstance(article, dict) else None,
        parent=str(payload["in_reply_to_status_id_str"])
        if payload.get("in_reply_to_status_id_str")
        else None,
        links=extract_links_from_syndication(payload),
        media=_media_from_syndication(payload),
        quotes=quotes,
        quote_of=quote_of,
    )


async def fetch_x_thread(
    ctx: AdapterContext,
    url_or_id: str,
    *,
    max_hops: int = 12,
    include_replies: bool = False,
    limit: int = 50,
) -> ScrapeResult:
    """Fetch and reconstruct an X thread, Note Tweet, or X Article without login."""
    resolved = parse_x_status_target(url_or_id)
    if not resolved:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=url_or_id,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="URL hoặc ID bài X không hợp lệ cho thread reconstruction.",
            hint="Truyền URL dạng https://x.com/<user>/status/<id> hoặc ID số bài viết.",
        )

    _, start_id = resolved
    synd_cache: dict[str, dict[str, Any] | None] = {}
    page_cache: dict[str, str] = {}
    errors: list[ProviderError] = []

    async def get_synd(post_id: str) -> dict[str, Any] | None:
        if post_id in synd_cache:
            return synd_cache[post_id]
        try:
            resp = await ctx.http.get(
                "https://cdn.syndication.twimg.com/tweet-result",
                params={"id": post_id, "lang": "en", "token": _syndication_token(post_id)},
                impersonate="chrome",
                retries=0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("__typename") == "TweetTombstone":
                    tomb_text = ((data.get("tombstone") or {}).get("text") or {}).get("text")
                    errors.append(
                        ProviderError(
                            provider="cdn_syndication",
                            code=ErrorCode.NOT_FOUND,
                            message=f"tombstone for {post_id}: {tomb_text or 'no reason given'}",
                        )
                    )
                    synd_cache[post_id] = None
                    return None
                if isinstance(data, dict) and (data.get("id_str") or data.get("text") is not None):
                    synd_cache[post_id] = data
                    return data
            errors.append(
                ProviderError(
                    provider="cdn_syndication",
                    code=ErrorCode.NOT_FOUND
                    if resp.status_code == 404
                    else ErrorCode.UPSTREAM_UNAVAILABLE,
                    message=f"HTTP {resp.status_code} for {post_id}",
                )
            )
        except Exception as exc:
            errors.append(
                ProviderError(
                    provider="cdn_syndication", code=ErrorCode.NETWORK_ERROR, message=str(exc)
                )
            )
        synd_cache[post_id] = None
        return None

    async def get_page(post_id: str, author: str) -> str:
        cache_key = f"{author}/{post_id}"
        if cache_key in page_cache:
            return page_cache[cache_key]
        try:
            resp = await ctx.http.get(
                f"https://x.com/{author}/status/{post_id}",
                impersonate="chrome",
                retries=1,
            )
            if resp.status_code == 200 and resp.text:
                page_cache[cache_key] = resp.text
                return resp.text
        except Exception:
            pass
        page_cache[cache_key] = ""
        return ""

    thread = _ThreadState(start_id=start_id)
    known: set[str] = set()

    # 1. Up-walk to root
    cur: str | None = start_id
    while cur and cur not in known and len(thread.posts) < 100:
        known.add(cur)
        payload = await get_synd(cur)
        if not payload:
            thread.excluded += 1
            break
        post = _to_thread_post(payload)
        thread.posts.append(post)
        cur = post.parent

    if not thread.posts:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=url_or_id,
            error_code=ErrorCode.NOT_FOUND,
            error_message=f"Không lấy được bài gốc {start_id} qua CDN Syndication.",
            provider_errors=errors,
        )

    thread.posts.sort(key=lambda p: id_cmp_key(p.id))
    # Split off ancestor posts before the thread's true root (by the start post's author, or root_author).
    start_entry = next((p for p in thread.posts if p.id == start_id), None)
    thread_author = start_entry.author if start_entry else thread.posts[0].author
    author_indices = [i for i, p in enumerate(thread.posts) if p.author == thread_author]
    if author_indices:
        # Walk contiguous self-chain belonging to `thread_author` containing start_id
        first_author_idx = author_indices[0]
        thread.ancestors = thread.posts[:first_author_idx]
        thread.posts = [p for p in thread.posts[first_author_idx:] if p.author == thread_author]
    root_author = thread_author

    start_post = next((p for p in thread.posts if p.id == start_id), None) or next(
        (p for p in thread.ancestors if p.id == start_id), None
    )
    start_html = await get_page(start_id, start_post.author) if start_post else ""
    thread.start_page_ok = bool(start_html)

    def _adopt(candidate: _ThreadPost) -> bool:
        if candidate.author == root_author:
            if candidate.parent and any(p.id == candidate.parent for p in thread.posts):
                thread.posts.append(candidate)
                known.add(candidate.id)
                return True
        elif candidate.parent and candidate.parent in known:
            thread.replies.append(candidate)
            known.add(candidate.id)
            return False
        thread.excluded += 1
        known.add(candidate.id)
        return False

    async def _probe(cands: list[str]) -> int:
        added = 0
        for cid in cands:
            if cid in known:
                continue
            payload = await get_synd(cid)
            if not payload:
                thread.excluded += 1
                known.add(cid)
                continue
            if _adopt(_to_thread_post(payload)):
                added += 1
        return added

    # 2. Down-walk author self-reply chain & visible replies across loaded pages
    for _ in range(max(0, min(max_hops, 25))):
        if not thread.posts:
            break
        newest = max(thread.posts, key=lambda p: id_cmp_key(p.id)).id
        html = await get_page(newest, root_author)
        cands = extract_candidate_ids(html, known, newest)
        if not cands:
            break
        if await _probe(cands) == 0:
            break

    # 3. Replies on start page and thread leaf page when requested
    if include_replies:
        for html_src in (
            start_html,
            *(page_cache.get(f"{root_author}/{p.id}", "") for p in thread.posts),
        ):
            if html_src:
                extra = extract_candidate_ids(html_src, known, "0")
                if extra:
                    await _probe(extra)

    # Pre-check start_html replies count for diagnostics even when include_replies=False
    elif start_html:
        extra = extract_candidate_ids(start_html, known, "0")
        if extra:
            await _probe(extra)

    # 4. Long-form completion (X Articles + Note Tweets)
    notes_completed = 0
    for p in thread.posts + thread.ancestors:
        if p.is_article:
            page_html = await get_page(p.id, p.author)
            full_article = extract_article_full_text(page_html, p.article_title, p.article_preview)
            if full_article:
                p.full_text = full_article
                notes_completed += 1
            else:
                thread.uncompleted_longform += 1
            continue
        if p.is_note:
            page_html = await get_page(p.id, p.author)
            full_note = extract_note_full_text(page_html, p.text)
            if full_note and len(full_note) > len(p.text):
                p.full_text = full_note
                seen_tco = {tco for tco, _ in p.links}
                for link in extract_links_from_html(page_html):
                    if link[0] not in seen_tco:
                        p.links.append(link)
                        seen_tco.add(link[0])
                notes_completed += 1
            elif len(p.text) <= 280:
                thread.uncompleted_longform += 1

    thread.posts.sort(key=lambda p: id_cmp_key(p.id))
    thread.replies.sort(key=lambda p: id_cmp_key(p.id))

    # 5. Quoted tweets (bounded 2-hop enrichment)
    post_ids = {p.id for p in thread.posts}
    quote_queue: list[tuple[dict[str, Any], str]] = []
    seen_qids: set[str] = set()
    for p in thread.posts:
        for q in p.quotes:
            qid = str(q.get("id_str") or "")
            if qid and qid not in post_ids and qid not in seen_qids:
                seen_qids.add(qid)
                quote_queue.append((q, p.id))

    idx = 0
    while idx < len(quote_queue) and idx < 20:
        q_raw, parent_id = quote_queue[idx]
        idx += 1
        qid = str(q_raw.get("id_str") or "")
        q_payload = await get_synd(qid) or q_raw
        q_post = _to_thread_post(q_payload, quote_of=parent_id)
        if q_post.id and q_post.id not in post_ids:
            thread.quoted.append(q_post)
        nested = (q_payload.get("quoted_tweet") or {}) if isinstance(q_payload, dict) else {}
        nid = str(nested.get("id_str") or "")
        if nid and nid not in post_ids and nid not in seen_qids and idx < 15:
            seen_qids.add(nid)
            quote_queue.append((nested, qid))

    root_id = thread.posts[0].id if thread.posts else start_id
    chain_ok = all(p.parent == thread.posts[i - 1].id for i, p in enumerate(thread.posts) if i > 0)
    start_included = any(p.id == start_id for p in thread.posts) or any(
        p.id == start_id for p in thread.ancestors
    )

    def _to_item(p: _ThreadPost, role: str, idx_num: int) -> IntelItem:
        raw_body = p.full_text or p.text
        expanded = expand_tco_links(raw_body, p.links)
        tco_remaining = len(_TCO_RE.findall(expanded))
        extra: dict[str, Any] = {
            "thread_role": role,
            "thread_root_id": root_id,
            "thread_start_id": start_id,
            "thread_index": idx_num,
            "is_note": p.is_note,
            "is_article": p.is_article,
            "tco_remaining": tco_remaining,
        }
        if p.parent:
            extra["replying_to_status"] = p.parent
        if p.quote_of:
            extra["quote_of"] = p.quote_of
        return IntelItem(
            platform=Platform.X,
            kind="article" if p.is_article else "post",
            id=p.id or None,
            url=f"https://x.com/{p.author}/status/{p.id}",
            title=p.article_title,
            text=expanded,
            author=AuthorInfo(
                name=p.author_name,
                handle=p.author,
                url=f"https://x.com/{p.author}",
                avatar_url=p.avatar_url,
                verified=p.verified,
            ),
            published_at=p.created_at,
            metrics=MetricsInfo(likes=p.favorite_count, replies=p.replies_count),
            media=p.media,
            strategy_used="x_thread_syndication",
            extra=extra,
        )

    items: list[IntelItem] = []
    for i, a in enumerate(thread.ancestors, start=1):
        items.append(_to_item(a, "ancestor", i))
    for i, p in enumerate(thread.posts, start=1):
        items.append(_to_item(p, "thread", i))
    for i, q in enumerate(thread.quoted, start=1):
        items.append(_to_item(q, "quoted", i))
    if include_replies:
        for i, r in enumerate(thread.replies, start=1):
            items.append(_to_item(r, "reply", i))

    items = items[:limit]
    if items:
        items[0].extra["thread_diagnostics"] = {
            "chain_ok": chain_ok,
            "start_included": start_included,
            "start_page_ok": thread.start_page_ok,
            "notes_completed": notes_completed,
            "uncompleted_longform": thread.uncompleted_longform,
            "posts_count": len(thread.posts),
            "ancestors_count": len(thread.ancestors),
            "quoted_count": len(thread.quoted),
            "replies_count": len(thread.replies),
            "excluded_count": thread.excluded,
        }

    target_url = f"https://x.com/{root_author}/status/{start_id}"
    return ScrapeResult(
        ok=True,
        platform=Platform.X,
        query_or_url=target_url,
        items=items,
        strategy_used="x_thread_syndication",
        coverage="direct",
        provider_errors=errors,
        degraded=not thread.start_page_ok or thread.uncompleted_longform > 0,
    )
