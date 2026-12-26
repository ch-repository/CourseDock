from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .errors import DomainError

VIEW_API = "https://api.bilibili.com/x/web-interface/view"
SHORT_HOSTS = {"b23.tv", "bili2233.cn", "bili22.cn", "bili23.cn"}
VIDEO_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
SPACE_HOSTS = {"space.bilibili.com"}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_BVID_RE = re.compile(r"[Bb][Vv][0-9A-Za-z]{10}")
_BVID_FULL_RE = re.compile(r"^[Bb][Vv][0-9A-Za-z]{10}$")
_VIDEO_PATH_RE = re.compile(r"^/video/(?P<bvid>[Bb][Vv][0-9A-Za-z]{10})(?:/|$)")
_SPACE_LISTS_RE = re.compile(r"^/(?P<mid>\d+)/lists/(?P<sid>\d+)/?$")
_SPACE_CHANNEL_RE = re.compile(r"^/(?P<mid>\d+)/channel/(?P<kind>collectiondetail|seriesdetail)/?$")
_SPACE_FAV_RE = re.compile(r"^/(?P<mid>\d+)/favlist/?$")
_LIST_RE = re.compile(r"^/list/(?P<mid>\d+)/?$")
_MEDIALIST_RE = re.compile(r"^/medialist/(?:detail|play)/(?P<ml>ml\d+)")

VIEW_ERROR_HINTS = {
    -400: "请求错误",
    -403: "访问权限不足",
    -404: "视频不存在或已被删除",
    62002: "稿件不可见",
    62004: "稿件正在审核中",
    62012: "稿件仅 UP 主自己可见",
}


@dataclass(frozen=True)
class ParsedUrl:
    kind: str  # "video" | "collection"
    list_kind: str | None  # "season" | "series" | "fav"
    original_url: str
    canonical_url: str
    series_key: str
    bvid: str | None = None
    page: int | None = None
    mid: str | None = None
    sid: str | None = None

    @property
    def is_collection(self) -> bool:
        return self.kind == "collection"


@dataclass
class EpisodeMeta:
    order: int
    bvid: str
    cid: str
    part: int
    title: str
    duration: float
    url: str
    video_title: str = ""
    key: str = ""

    def __post_init__(self) -> None:
        if not self.key:
            self.key = episode_key(self.bvid, self.cid)


@dataclass
class SeriesMeta:
    series_key: str
    title: str
    description: str
    kind: str
    list_kind: str | None
    source_url: str
    episodes: list[EpisodeMeta] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def episode_key(bvid: str, cid: str) -> str:
    return f"{bvid}:{cid}"


def normalize_bvid(value: str) -> str:
    value = (value or "").strip()
    if not _BVID_FULL_RE.fullmatch(value):
        raise DomainError(f"BV 号格式无效：{value}")
    return "BV" + value[2:]


def extract_bvid(entry: dict) -> str | None:
    for key in ("id", "url", "webpage_url"):
        value = entry.get(key)
        if not value:
            continue
        match = _BVID_RE.search(str(value))
        if match:
            return "BV" + match.group(0)[2:]
    return None


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    value = str(values[0]).strip()
    return value or None


def resolve_short_url(url: str, timeout: float = 15.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final = response.geturl()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DomainError(f"解析短链接失败：{exc.__class__.__name__}。请直接粘贴浏览器地址栏里的完整链接。")
    host = (urllib.parse.urlsplit(final).hostname or "").lower()
    if host in SHORT_HOSTS:
        raise DomainError("短链接没有跳转到 B 站视频/合集地址，请粘贴完整链接。")
    return final


def parse_bilibili_url(raw: str, resolver=None) -> ParsedUrl:
    text = (raw or "").strip()
    if not text:
        raise DomainError("请输入 B 站视频、合集、系列或收藏夹链接。")
    if _BVID_FULL_RE.fullmatch(text):
        text = f"https://www.bilibili.com/video/{normalize_bvid(text)}"
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host = (parts.hostname or "").lower()
    if host in SHORT_HOSTS:
        final = (resolver or resolve_short_url)(text)
        final = (final or "").strip()
        final_host = (urllib.parse.urlsplit(final if "://" in final else "https://" + final).hostname or "").lower()
        if not final or final_host in SHORT_HOSTS:
            raise DomainError("短链接没有跳转到 B 站视频/合集地址，请粘贴浏览器地址栏里的完整链接。")
        return parse_bilibili_url(final, resolver=resolver)
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    path = parts.path or "/"

    if host in VIDEO_HOSTS:
        if path.startswith("/bangumi/") or path.startswith("/cheese/"):
            raise DomainError("暂不支持番剧或付费课程页面，请使用普通投稿视频、合集或系列链接。")
        match = _VIDEO_PATH_RE.match(path)
        if match:
            bvid = "BV" + match.group("bvid")[2:]
            page = None
            raw_p = _first(query, "p")
            if raw_p is not None:
                try:
                    page = int(raw_p)
                except ValueError:
                    raise DomainError(f"链接中的分 P 参数无效：{raw_p}")
                if page < 1:
                    raise DomainError("链接中的分 P 参数必须大于等于 1。")
            canonical = f"https://www.bilibili.com/video/{bvid}" + (f"?p={page}" if page else "")
            return ParsedUrl(
                kind="video",
                list_kind=None,
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:video:{bvid}",
                bvid=bvid,
                page=page,
            )
        match = _LIST_RE.match(path)
        if match:
            sid = _first(query, "sid")
            if not sid or not sid.isdigit():
                raise DomainError("列表链接缺少有效的 sid 参数，请复制完整链接。")
            list_type = _first(query, "type") or "season"
            if list_type not in ("season", "series"):
                raise DomainError("不支持的列表类型，仅支持合集（season）和系列（series）。")
            mid = match.group("mid")
            canonical = f"https://space.bilibili.com/{mid}/lists/{sid}?type={list_type}"
            return ParsedUrl(
                kind="collection",
                list_kind=list_type,
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:{list_type}:{mid}:{sid}",
                mid=mid,
                sid=sid,
            )
        match = _MEDIALIST_RE.match(path)
        if match:
            ml = match.group("ml")
            canonical = f"https://www.bilibili.com/medialist/detail/{ml}"
            return ParsedUrl(
                kind="collection",
                list_kind="fav",
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:medialist:{ml}",
            )
        raise DomainError(
            "无法识别这个 B 站链接。支持：视频/多 P 视频（bilibili.com/video/BV...）、"
            "合集/系列（space.bilibili.com/.../lists/... 或 bilibili.com/list/...?sid=...）、收藏夹。"
        )

    if host in SPACE_HOSTS:
        match = _SPACE_LISTS_RE.match(path)
        if match:
            mid, sid = match.group("mid"), match.group("sid")
            list_type = _first(query, "type") or "season"
            if list_type not in ("season", "series"):
                raise DomainError("列表链接的 type 参数只能是 season（合集）或 series（系列）。")
            canonical = f"https://space.bilibili.com/{mid}/lists/{sid}?type={list_type}"
            return ParsedUrl(
                kind="collection",
                list_kind=list_type,
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:{list_type}:{mid}:{sid}",
                mid=mid,
                sid=sid,
            )
        match = _SPACE_CHANNEL_RE.match(path)
        if match:
            mid = match.group("mid")
            kind = "season" if match.group("kind") == "collectiondetail" else "series"
            sid = _first(query, "sid")
            if not sid or not sid.isdigit():
                raise DomainError("合集/系列链接缺少有效的 sid 参数，请复制完整链接。")
            canonical = f"https://space.bilibili.com/{mid}/lists/{sid}?type={kind}"
            return ParsedUrl(
                kind="collection",
                list_kind=kind,
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:{kind}:{mid}:{sid}",
                mid=mid,
                sid=sid,
            )
        match = _SPACE_FAV_RE.match(path)
        if match:
            mid = match.group("mid")
            fid = _first(query, "fid")
            if not fid or not fid.isdigit():
                raise DomainError("收藏夹链接缺少有效的 fid 参数，请复制完整链接。")
            canonical = f"https://space.bilibili.com/{mid}/favlist?fid={fid}"
            return ParsedUrl(
                kind="collection",
                list_kind="fav",
                original_url=text,
                canonical_url=canonical,
                series_key=f"bilibili:fav:{mid}:{fid}",
                mid=mid,
                sid=fid,
            )
        raise DomainError(
            "无法识别这个空间链接。支持 space.bilibili.com/<mid>/lists/<sid>（合集/系列）"
            "、/channel/collectiondetail?sid=...、/channel/seriesdetail?sid=... 和 /favlist?fid=...。"
        )

    raise DomainError(
        f"不支持的链接域名：{host or '(空)'}。这个脚本只处理 B 站（bilibili.com / b23.tv）的视频、合集、系列和收藏夹。"
    )


def _clean_text(value, limit: int = 1000) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


class BilibiliApi:
    def __init__(self, timeout: float = 20.0, fetch_json=None):
        self.timeout = timeout
        self._fetch_json = fetch_json or self._default_fetch_json
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _default_fetch_json(self, url: str) -> dict:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Referer": "https://www.bilibili.com/",
                "Accept": "application/json, text/plain, */*",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise DomainError(f"读取 B 站视频信息失败：HTTP {exc.code}")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DomainError(f"无法访问 B 站视频信息接口：{exc.__class__.__name__}，请检查网络后重试。")
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise DomainError("B 站视频信息接口返回了无法解析的内容。")

    def get_view(self, bvid: str) -> dict:
        bvid = normalize_bvid(bvid)
        with self._lock:
            cached = self._cache.get(bvid)
        if cached is not None:
            return cached
        data = self._fetch_json(f"{VIEW_API}?bvid={urllib.parse.quote(bvid)}")
        if not isinstance(data, dict):
            raise DomainError("B 站视频信息接口返回了无法解析的内容。")
        code = data.get("code")
        if code != 0:
            hint = VIEW_ERROR_HINTS.get(code, "读取视频信息失败")
            message = data.get("message") or data.get("msg") or ""
            raise DomainError(f"{hint}（code={code}{('，' + message) if message else ''}）")
        view = data.get("data")
        if not isinstance(view, dict):
            raise DomainError("B 站视频信息缺少 data 字段。")
        normalized = _normalize_view(view, bvid)
        with self._lock:
            self._cache[bvid] = normalized
        return normalized


def _normalize_view(view: dict, requested_bvid: str) -> dict:
    bvid = "BV" + (str(view.get("bvid") or requested_bvid))[2:]
    title = _clean_text(view.get("title"), 300) or bvid
    pages_raw = view.get("pages")
    if not isinstance(pages_raw, list) or not pages_raw:
        raise DomainError(f"视频 {bvid} 没有可用的分 P 信息。")
    pages = []
    for raw in pages_raw:
        try:
            number = int(raw.get("page"))
            cid = int(raw.get("cid"))
        except (TypeError, ValueError, AttributeError):
            raise DomainError(f"视频 {bvid} 的分 P 信息格式异常。")
        try:
            duration = float(raw.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        pages.append(
            {
                "page": number,
                "cid": str(cid),
                "part": _clean_text(raw.get("part"), 200),
                "duration": duration,
            }
        )
    pages.sort(key=lambda p: p["page"])
    return {
        "bvid": bvid,
        "title": title,
        "desc": _clean_text(view.get("desc"), 1000),
        "duration": float(view.get("duration") or 0),
        "owner": _clean_text((view.get("owner") or {}).get("name"), 100),
        "pages": pages,
    }


def episodes_from_view(
    view: dict,
    *,
    standalone_multi: bool,
    start_order: int = 1,
    only_page: int | None = None,
) -> list[EpisodeMeta]:
    pages = view["pages"]
    bvid = view["bvid"]
    title = view["title"]
    multi = len(pages) > 1
    if only_page is not None:
        selected = [p for p in pages if p["page"] == only_page]
        if not selected:
            numbers = "、".join(str(p["page"]) for p in pages[:5])
            suffix = " 等" if len(pages) > 5 else ""
            raise DomainError(
                f"分 P {only_page} 不存在：视频 {bvid} 共有 {len(pages)} P（{numbers}{suffix}）。"
            )
    else:
        selected = pages

    episodes: list[EpisodeMeta] = []
    for offset, page in enumerate(selected):
        number = page["page"]
        part = page["part"].strip()
        if not multi:
            ep_title = title
        elif standalone_multi:
            ep_title = part or f"P{number}"
        else:
            ep_title = f"{title} · {part or f'P{number}'}" if part != title else f"{title} · P{number}"
        url = f"https://www.bilibili.com/video/{bvid}" + (f"?p={number}" if multi else "")
        episodes.append(
            EpisodeMeta(
                order=start_order + offset,
                bvid=bvid,
                cid=page["cid"],
                part=number,
                title=ep_title,
                duration=page["duration"],
                url=url,
                video_title=title,
            )
        )
    return episodes


def build_video_series(parsed: ParsedUrl, view: dict, only_page: int | None = None) -> SeriesMeta:
    episodes = episodes_from_view(view, standalone_multi=True, start_order=1, only_page=only_page)
    return SeriesMeta(
        series_key=parsed.series_key,
        title=view["title"],
        description=view.get("desc") or "",
        kind="video",
        list_kind=None,
        source_url=parsed.original_url,
        episodes=episodes,
    )


def _fetch_views_ordered(api: BilibiliApi, items: list[tuple[int, str, int | None]], workers: int = 4) -> list[dict]:
    results: list[dict | None] = [None] * len(items)
    errors: list[str] = []

    def worker(index: int, bvid: str):
        return index, api.get_view(bvid)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        futures = [pool.submit(worker, index, bvid) for index, (_pos, bvid, _page) in enumerate(items)]
        for future in futures:
            try:
                index, view = future.result()
                results[index] = view
            except DomainError as exc:
                errors.append(str(exc))
    if errors:
        raise DomainError(errors[0])
    return [view for view in results if view is not None]


def build_collection_series(
    parsed: ParsedUrl,
    flat: dict,
    api: BilibiliApi,
    workers: int = 4,
) -> SeriesMeta:
    entries = flat.get("entries")
    if not isinstance(entries, list):
        raise DomainError("播放列表内容为空或格式异常，无法解析合集/系列/收藏夹。")
    warnings: list[str] = []
    items: list[tuple[int, str, int | None]] = []
    for position, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            warnings.append(f"第 {position} 项格式异常，已跳过")
            continue
        bvid = extract_bvid(entry)
        if not bvid:
            warnings.append(f"第 {position} 项缺少 BV 号，已跳过")
            continue
        page = None
        raw_url = str(entry.get("url") or entry.get("webpage_url") or "")
        if raw_url:
            try:
                page = int(_first(urllib.parse.parse_qs(urllib.parse.urlsplit(raw_url).query), "p") or "")
                if page is not None and page < 1:
                    page = None
            except ValueError:
                page = None
        items.append((position, bvid, page))
    if not items:
        raise DomainError("播放列表中没有识别到任何视频（BV 号）。")

    views = _fetch_views_ordered(api, items, workers=workers)
    episodes: list[EpisodeMeta] = []
    order = 1
    for (position, bvid, page), view in zip(items, views):
        try:
            part_episodes = episodes_from_view(view, standalone_multi=False, start_order=order, only_page=page)
        except DomainError as exc:
            raise DomainError(f"第 {position} 个视频 {bvid}：{exc}")
        episodes.extend(part_episodes)
        order += len(part_episodes)

    default_title = {"season": "B站合集", "series": "B站系列", "fav": "B站收藏夹"}.get(parsed.list_kind or "", "B站列表")
    title = _clean_text(flat.get("title"), 200) or default_title
    description = _clean_text(flat.get("description"), 1000)
    return SeriesMeta(
        series_key=parsed.series_key,
        title=title,
        description=description,
        kind="collection",
        list_kind=parsed.list_kind,
        source_url=parsed.original_url,
        episodes=episodes,
        warnings=warnings,
    )


def series_to_dict(series: SeriesMeta) -> dict:
    return {
        "series_key": series.series_key,
        "title": series.title,
        "description": series.description,
        "kind": series.kind,
        "list_kind": series.list_kind,
        "source_url": series.source_url,
        "warnings": list(series.warnings),
        "episodes": [
            {
                "order": ep.order,
                "bvid": ep.bvid,
                "cid": ep.cid,
                "part": ep.part,
                "title": ep.title,
                "duration": ep.duration,
                "url": ep.url,
                "key": ep.key,
            }
            for ep in series.episodes
        ],
    }
