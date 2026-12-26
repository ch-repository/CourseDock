from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from downloader.coursedock_dl import bilibili, cli, config as dl_config, downloader, manifest, media, naming, uploader, ytdlp
from downloader.coursedock_dl.errors import (
    ApiError,
    ConfigError,
    DomainError,
    DownloadError,
    QualityError,
    VerifyError,
)
from tests.util import ffmpeg_bins, make_app, make_sample_video

BVID = "BV1TESTVID01"


# --------------------------------------------------------------------------- helpers


def make_view(bvid=BVID, title="测试课程", pages=None, desc="课程简介"):
    if pages is None:
        pages = [{"page": 1, "cid": "101", "part": "第一节", "duration": 6}]
    return {
        "code": 0,
        "data": {
            "bvid": bvid,
            "title": title,
            "desc": desc,
            "duration": sum(p["duration"] for p in pages),
            "owner": {"name": "UP主"},
            "pages": pages,
        },
    }


def make_formats(*, heights=(360,), vcodec="avc1.64001e", audio=True):
    formats = []
    for height in heights:
        formats.append(
            {
                "format_id": f"v{height}",
                "height": height,
                "width": int(height * 16 / 9),
                "fps": 30,
                "tbr": 800 + height,
                "vcodec": vcodec,
                "acodec": "none",
            }
        )
    if audio:
        formats.append({"format_id": "a-low", "vcodec": "none", "acodec": "mp4a.40.5", "abr": 64, "height": None, "width": None})
        formats.append({"format_id": "a-hi", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 192, "height": None, "width": None})
    return formats


class FakeApi:
    def __init__(self, views=None):
        self.views = views or {}
        self.calls = []

    def get_view(self, bvid):
        self.calls.append(bvid)
        raw = self.views[bvid]
        if isinstance(raw, dict) and "data" in raw and "code" in raw:
            return bilibili._normalize_view(raw["data"], bvid)
        return raw


def fake_inspect(selector_height=360, duration=6.0, formats=None, calls=None):
    def _inspect(config, url, timeout=180):
        if calls is not None:
            calls.append(url)
        return {"formats": formats if formats is not None else make_formats(heights=(selector_height,)), "duration": duration}

    return _inspect


def fake_downloader(source: Path, calls: list | None = None, *, fail_first=0, fail_exc=None, bad_content=False, progress=True):
    state = {"count": 0}

    def _download(config, url, selector, tmp_dir, ffmpeg_dir, progress=None):
        state["count"] += 1
        if calls is not None:
            calls.append({"url": url, "selector": selector, "tmp_dir": Path(tmp_dir), "ffmpeg_dir": Path(ffmpeg_dir)})
        if fail_exc is not None and state["count"] <= fail_first:
            raise fail_exc
        tmp_dir = Path(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        target = tmp_dir / "media.mp4"
        if bad_content:
            target.write_bytes(b"this is not a video file at all")
        else:
            shutil.copyfile(source, target)
        if progress:
            progress(0.0)
            progress(55.5)
            progress(100.0)
        return target

    return _download


# --------------------------------------------------------------------------- URL parsing


def test_parse_video_urls_and_short_links():
    parsed = bilibili.parse_bilibili_url("https://www.bilibili.com/video/BV1bK411W797/?spm_id_from=333.337&vd_source=abc")
    assert parsed.kind == "video" and parsed.bvid == "BV1bK411W797" and parsed.page is None
    assert parsed.canonical_url == "https://www.bilibili.com/video/BV1bK411W797"
    assert parsed.series_key == "bilibili:video:BV1bK411W797"

    with_p = bilibili.parse_bilibili_url("https://www.bilibili.com/video/BV1bK411W797?p=3&t=10")
    assert with_p.page == 3 and with_p.canonical_url.endswith("?p=3")
    assert with_p.series_key == "bilibili:video:BV1bK411W797"

    mobile = bilibili.parse_bilibili_url("m.bilibili.com/video/BV1bK411W797?p=2")
    assert mobile.page == 2 and mobile.bvid == "BV1bK411W797"

    bare = bilibili.parse_bilibili_url("bv1bK411W797")
    assert bare.bvid == "BV1bK411W797" and bare.canonical_url == "https://www.bilibili.com/video/BV1bK411W797"

    no_scheme = bilibili.parse_bilibili_url("www.bilibili.com/video/BV1bK411W797")
    assert no_scheme.bvid == "BV1bK411W797"

    for bad in (
        "https://www.bilibili.com/video/BV1bK411W797?p=0",
        "https://www.bilibili.com/video/BV1bK411W797?p=abc",
        "",
        "https://www.youtube.com/watch?v=abc",
        "https://www.bilibili.com/bangumi/play/ep12345",
        "https://www.bilibili.com/cheese/play/ss123",
        "https://www.bilibili.com/video/not-a-bvid",
        "https://space.bilibili.com/12345",
        "https://example.com/video/BV1bK411W797",
    ):
        with pytest.raises(DomainError):
            bilibili.parse_bilibili_url(bad)


def test_parse_collection_urls_and_canonicalization():
    p = bilibili.parse_bilibili_url("https://www.bilibili.com/list/2142762?sid=3662502&spm_id_from=x")
    assert p.kind == "collection" and p.list_kind == "season"
    assert p.series_key == "bilibili:season:2142762:3662502"
    assert p.canonical_url == "https://space.bilibili.com/2142762/lists/3662502?type=season"

    p_series = bilibili.parse_bilibili_url("https://www.bilibili.com/list/2142762?sid=3662502&type=series")
    assert p_series.list_kind == "series" and p_series.series_key == "bilibili:series:2142762:3662502"
    assert p_series.canonical_url.endswith("?type=series")

    space = bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/lists/3662502?type=season")
    assert space.series_key == "bilibili:season:2142762:3662502"
    assert bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/lists/3662502").list_kind == "season"
    assert bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/lists/3662502?type=series").list_kind == "series"

    ch = bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/channel/collectiondetail?sid=3662502")
    assert ch.list_kind == "season" and ch.canonical_url == "https://space.bilibili.com/2142762/lists/3662502?type=season"
    ch2 = bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/channel/seriesdetail?sid=777")
    assert ch2.list_kind == "series" and ch2.series_key == "bilibili:series:2142762:777"

    fav = bilibili.parse_bilibili_url("https://space.bilibili.com/2142762/favlist?fid=998877&type=create")
    assert fav.kind == "collection" and fav.list_kind == "fav"
    assert fav.canonical_url == "https://space.bilibili.com/2142762/favlist?fid=998877"
    assert fav.series_key == "bilibili:fav:2142762:998877"

    ml = bilibili.parse_bilibili_url("https://www.bilibili.com/medialist/play/ml12345?business=space")
    assert ml.canonical_url == "https://www.bilibili.com/medialist/detail/ml12345"
    assert ml.series_key == "bilibili:medialist:ml12345"
    assert bilibili.parse_bilibili_url("https://www.bilibili.com/medialist/detail/ml12345").series_key == ml.series_key

    for bad in (
        "https://www.bilibili.com/list/2142762",
        "https://www.bilibili.com/list/2142762?sid=abc",
        "https://space.bilibili.com/2142762/lists/3662502?type=unknown",
        "https://space.bilibili.com/2142762/favlist",
        "https://space.bilibili.com/2142762/channel/collectiondetail",
    ):
        with pytest.raises(DomainError):
            bilibili.parse_bilibili_url(bad)


def test_short_link_resolution_uses_resolver():
    calls = []

    def resolver(url):
        calls.append(url)
        return "https://www.bilibili.com/video/BV1bK411W797?p=2&share_source=copy"

    parsed = bilibili.parse_bilibili_url("https://b23.tv/AbCdEf", resolver=resolver)
    assert calls == ["https://b23.tv/AbCdEf"]
    assert parsed.bvid == "BV1bK411W797" and parsed.page == 2

    def stuck(url):
        return url

    with pytest.raises(DomainError):
        bilibili.parse_bilibili_url("b23.tv/AbCdEf", resolver=stuck)


# --------------------------------------------------------------------------- metadata


def test_api_view_normalization_cache_and_errors():
    calls = []

    def fetch(url):
        calls.append(url)
        return {
            "code": 0,
            "data": {
                "bvid": BVID,
                "title": "  多 P 课程  ",
                "desc": "简介\n换行",
                "pages": [
                    {"page": 2, "cid": 202, "part": "第二节", "duration": "7"},
                    {"page": 1, "cid": 101, "part": "第一节", "duration": 6},
                ],
            },
        }

    api = bilibili.BilibiliApi(fetch_json=fetch)
    view = api.get_view("bv1TESTVID01")
    assert view["bvid"] == BVID and view["title"] == "多 P 课程"
    assert [p["page"] for p in view["pages"]] == [1, 2]
    assert view["pages"][0]["cid"] == "101" and view["pages"][0]["duration"] == 6.0
    assert view["desc"] == "简介 换行"
    # cached: second call does not hit the API again
    api.get_view(BVID)
    assert len(calls) == 1
    assert f"bvid={BVID}" in calls[0]

    def failing(code, message=""):
        return bilibili.BilibiliApi(fetch_json=lambda url: {"code": code, "message": message})

    with pytest.raises(DomainError) as exc:
        failing(-404).get_view(BVID)
    assert "不存在" in str(exc.value) and "-404" in str(exc.value)
    with pytest.raises(DomainError) as exc:
        failing(62002).get_view(BVID)
    assert "稿件不可见" in str(exc.value)
    with pytest.raises(DomainError):
        bilibili.BilibiliApi(fetch_json=lambda url: {"code": 0, "data": {"bvid": BVID, "title": "x", "pages": []}}).get_view(BVID)
    with pytest.raises(DomainError):
        bilibili.BilibiliApi(fetch_json=lambda url: {"code": 0, "data": {"bvid": BVID, "title": "x", "pages": [{"page": "a"}]}}).get_view(BVID)


def test_build_video_series_multi_part_and_single_part():
    view = make_view(
        title="Python 入门",
        pages=[
            {"page": 1, "cid": "101", "part": "绪论", "duration": 100},
            {"page": 2, "cid": "102", "part": "安装", "duration": 200},
            {"page": 3, "cid": "103", "part": "实战", "duration": 300},
        ],
    )
    view = bilibili._normalize_view(view["data"], BVID)
    parsed = bilibili.ParsedUrl("video", None, "orig", f"https://www.bilibili.com/video/{BVID}", f"bilibili:video:{BVID}", bvid=BVID)
    series = bilibili.build_video_series(parsed, view)
    assert series.title == "Python 入门" and series.kind == "video"
    assert [(e.order, e.bvid, e.cid, e.part, e.title) for e in series.episodes] == [
        (1, BVID, "101", 1, "绪论"),
        (2, BVID, "102", 2, "安装"),
        (3, BVID, "103", 3, "实战"),
    ]
    assert [e.url for e in series.episodes] == [
        f"https://www.bilibili.com/video/{BVID}?p=1",
        f"https://www.bilibili.com/video/{BVID}?p=2",
        f"https://www.bilibili.com/video/{BVID}?p=3",
    ]
    assert series.episodes[1].key == f"{BVID}:102"

    single = bilibili.build_video_series(parsed, view, only_page=2)
    assert len(single.episodes) == 1
    ep = single.episodes[0]
    assert ep.part == 2 and ep.cid == "102" and ep.title == "安装" and ep.order == 1
    assert ep.url == f"https://www.bilibili.com/video/{BVID}?p=2"

    with pytest.raises(DomainError) as exc:
        bilibili.build_video_series(parsed, view, only_page=9)
    assert "共有 3 P" in str(exc.value)

    # empty part names fall back to P numbers; single-page videos use the video title without ?p
    unnamed = make_view(title="单集视频", pages=[{"page": 1, "cid": "501", "part": "", "duration": 30}])
    unnamed = bilibili._normalize_view(unnamed["data"], BVID)
    only = bilibili.build_video_series(parsed, unnamed)
    assert only.episodes[0].title == "单集视频"
    assert only.episodes[0].url == f"https://www.bilibili.com/video/{BVID}"

    multi_unnamed = make_view(pages=[{"page": 1, "cid": "1", "part": "", "duration": 1}, {"page": 2, "cid": "2", "part": "正片", "duration": 1}])
    multi_unnamed = bilibili._normalize_view(multi_unnamed["data"], BVID)
    s2 = bilibili.build_video_series(parsed, multi_unnamed)
    assert [e.title for e in s2.episodes] == ["P1", "正片"]


def test_build_collection_series_keeps_playlist_order_and_expands_multi_part():
    flat = {
        "title": "合集·测试",
        "description": "合集简介",
        "entries": [
            {"id": "BV1THIRDVID3", "url": "https://www.bilibili.com/video/BV1THIRDVID3"},
            {"id": "BV1FIRSTVID1", "url": "https://www.bilibili.com/video/BV1FIRSTVID1"},
            {"title": "已失效视频"},
            {"id": "BV1SECONDVI2", "url": "https://www.bilibili.com/video/BV1SECONDVI2"},
        ],
    }
    views = {
        "BV1THIRDVID3": make_view("BV1THIRDVID3", "视频三", [{"page": 1, "cid": "31", "part": "上", "duration": 10}, {"page": 2, "cid": "32", "part": "下", "duration": 20}]),
        "BV1FIRSTVID1": make_view("BV1FIRSTVID1", "视频一", [{"page": 1, "cid": "11", "part": "视频一", "duration": 30}]),
        "BV1SECONDVI2": make_view("BV1SECONDVI2", "视频二", [{"page": 1, "cid": "21", "part": "", "duration": 40}]),
    }
    api = FakeApi(views)
    parsed = bilibili.ParsedUrl(
        "collection", "season", "https://www.bilibili.com/list/1?sid=2",
        "https://space.bilibili.com/1/lists/2?type=season", "bilibili:season:1:2",
    )
    series = bilibili.build_collection_series(parsed, flat, api)
    assert series.title == "合集·测试" and series.kind == "collection" and series.description == "合集简介"
    assert len(series.episodes) == 4
    assert [(e.order, e.bvid, e.cid, e.title) for e in series.episodes] == [
        (1, "BV1THIRDVID3", "31", "视频三 · 上"),  # multi-part collection entry: video title + part
        (2, "BV1THIRDVID3", "32", "视频三 · 下"),
        (3, "BV1FIRSTVID1", "11", "视频一"),  # part == video title -> no duplication
        (4, "BV1SECONDVI2", "21", "视频二"),  # single-part entry uses the video title
    ]
    assert [e.url for e in series.episodes] == [
        "https://www.bilibili.com/video/BV1THIRDVID3?p=1",
        "https://www.bilibili.com/video/BV1THIRDVID3?p=2",
        "https://www.bilibili.com/video/BV1FIRSTVID1",
        "https://www.bilibili.com/video/BV1SECONDVI2",
    ]
    assert series.warnings and "第 3 项" in series.warnings[0]
    # all views fetched once, in parallel but ordered results
    assert sorted(api.calls) == ["BV1FIRSTVID1", "BV1SECONDVI2", "BV1THIRDVID3"]

    # an entry URL that points at a specific part only keeps that part
    flat_page = {"title": "指定分 P", "entries": [{"id": "BV1THIRDVID3", "url": "https://www.bilibili.com/video/BV1THIRDVID3?p=2"}]}
    series_page = bilibili.build_collection_series(parsed, flat_page, FakeApi(views))
    assert len(series_page.episodes) == 1 and series_page.episodes[0].part == 2 and series_page.episodes[0].cid == "32"

    with pytest.raises(DomainError) as exc:
        bilibili.build_collection_series(parsed, {"title": "空", "entries": [{"title": "x"}]}, FakeApi(views))
    assert "没有识别到任何视频" in str(exc.value)

    # a metadata failure on any video aborts with a clear error
    class FailingApi(FakeApi):
        def get_view(self, bvid):
            if bvid == "BV1FIRSTVID1":
                raise DomainError("视频不存在或已被删除（code=-404）")
            return super().get_view(bvid)

    with pytest.raises(DomainError) as exc:
        bilibili.build_collection_series(parsed, flat, FailingApi(views))
    assert "已被删除" in str(exc.value)


# --------------------------------------------------------------------------- format selection


def test_format_selection_prefers_avc_and_best_mp4_audio():
    formats = [
        {"format_id": "16", "height": 360, "width": 640, "fps": 30, "tbr": 300, "vcodec": "avc1.64001e", "acodec": "none"},
        {"format_id": "64", "height": 720, "width": 1280, "fps": 30, "tbr": 900, "vcodec": "avc1.64001f", "acodec": "none"},
        {"format_id": "80", "height": 1080, "width": 1920, "fps": 30, "tbr": 1800, "vcodec": "avc1.640028", "acodec": "none"},
        {"format_id": "80a", "height": 1080, "width": 1920, "fps": 30, "tbr": 1500, "vcodec": "avc1.640028", "acodec": "none"},
        {"format_id": "80a60", "height": 1080, "width": 1920, "fps": 60, "tbr": 2500, "vcodec": "avc1.64002a", "acodec": "none"},
        {"format_id": "80h", "height": 1080, "width": 1920, "fps": 30, "tbr": 1400, "vcodec": "hev1.1.6.L150.90", "acodec": "none"},
        {"format_id": "80v", "height": 1080, "width": 1920, "fps": 30, "tbr": 1300, "vcodec": "av01.0.08M.08", "acodec": "none"},
        {"format_id": "120", "height": 2160, "width": 3840, "fps": 30, "tbr": 6000, "vcodec": "avc1.640033", "acodec": "none"},
        {"format_id": "30216", "vcodec": "none", "acodec": "mp4a.40.5", "abr": 64, "height": None},
        {"format_id": "30232", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 132, "height": None},
        {"format_id": "30280", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 192, "height": None},
        {"format_id": "30250", "vcodec": "none", "acodec": "ec-3", "abr": 448, "height": None},
    ]
    info = {"formats": formats}
    sel = ytdlp.select_formats(info, max_height=1080, min_height=720)
    assert sel.height == 1080 and sel.selector == "80a60+30280"
    assert sel.vcodec == "avc1" and sel.acodec == "mp4a"
    assert sel.fps == 60 and sel.width == 1920
    assert "1080p" in sel.label and "60fps" in sel.label and "avc1" in sel.label and "mp4a" in sel.label

    sel720 = ytdlp.select_formats(info, max_height=720, min_height=720)
    assert sel720.height == 720 and sel720.selector == "64+30280"

    sel_low = ytdlp.select_formats(info, max_height=480, min_height=0)
    assert sel_low.height == 360 and sel_low.selector == "16+30280"

    # 4K is excluded by the 1080 ceiling
    sel4k = ytdlp.select_formats(info, max_height=2160, min_height=720)
    assert sel4k.height == 2160 and sel4k.selector == "120+30280"


def test_format_selection_does_not_silently_downgrade():
    info_480 = {"formats": make_formats(heights=(360, 480))}
    with pytest.raises(QualityError) as exc:
        ytdlp.select_formats(info_480, max_height=1080, min_height=720)
    message = str(exc.value)
    assert "480p" in message and "720p" in message
    assert "Cookie" in message and "--allow-low-quality" in message

    # explicit consent allows the low quality
    sel = ytdlp.select_formats(info_480, max_height=1080, min_height=0)
    assert sel.height == 480 and sel.selector == "v480+a-hi"

    sel_explicit = ytdlp.select_formats(info_480, max_height=1080, min_height=480)
    assert sel_explicit.height == 480

    with pytest.raises(QualityError) as exc:
        ytdlp.select_formats({"formats": make_formats(heights=(1080,))}, max_height=720, min_height=0)
    assert "720p" in str(exc.value)

    with pytest.raises(QualityError):
        ytdlp.select_formats({"formats": []}, max_height=1080, min_height=0)
    with pytest.raises(QualityError):
        ytdlp.select_formats({"formats": [{"format_id": "a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128}]}, max_height=1080, min_height=0)


def test_format_selection_handles_codec_fallback_portrait_and_muxed():
    # At the highest available height only HEVC exists: quality beats codec preference, server will transcode.
    formats = [
        {"format_id": "v720avc", "height": 720, "width": 1280, "fps": 30, "tbr": 900, "vcodec": "avc1.64001f", "acodec": "none"},
        {"format_id": "v1080hevc", "height": 1080, "width": 1920, "fps": 30, "tbr": 1500, "vcodec": "hev1.1.6.L150.90", "acodec": "none"},
        {"format_id": "a1", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 132, "height": None, "width": None},
    ]
    sel = ytdlp.select_formats({"formats": formats}, max_height=1080, min_height=720)
    assert sel.height == 1080 and sel.selector == "v1080hevc+a1" and sel.vcodec == "hev1"

    # AVC preferred over AV1 at the same height even when AV1 has higher bitrate
    formats_same = [
        {"format_id": "avc", "height": 1080, "width": 1920, "fps": 30, "tbr": 1500, "vcodec": "avc1.640028", "acodec": "none"},
        {"format_id": "av1", "height": 1080, "width": 1920, "fps": 30, "tbr": 2200, "vcodec": "av01.0.08M.08", "acodec": "none"},
        {"format_id": "a1", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 132, "height": None, "width": None},
    ]
    sel2 = ytdlp.select_formats({"formats": formats_same}, max_height=1080, min_height=720)
    assert sel2.selector == "avc+a1"

    # Muxed format only (no separate audio stream)
    muxed = [{"format_id": "mux1", "height": 720, "width": 1280, "fps": 25, "tbr": 1200, "vcodec": "avc1.64001f", "acodec": "mp4a.40.2"}]
    sel3 = ytdlp.select_formats({"formats": muxed}, max_height=1080, min_height=720)
    assert sel3.selector == "mux1" and sel3.acodec == "mp4a" and sel3.height == 720

    # Silent video only (no audio anywhere)
    silent = [{"format_id": "s1", "height": 720, "width": 1280, "fps": 30, "tbr": 900, "vcodec": "avc1.64001f", "acodec": "none"}]
    sel4 = ytdlp.select_formats({"formats": silent}, max_height=1080, min_height=720)
    assert sel4.selector == "s1" and sel4.acodec == "" and "无音频" in sel4.label

    # Portrait videos: 1080x1920 counts as 1080p (short side), 2160x3840 is above the 1080 ceiling
    portrait = [
        {"format_id": "p1080", "height": 1920, "width": 1080, "fps": 30, "tbr": 1600, "vcodec": "avc1.640028", "acodec": "none"},
        {"format_id": "p4k", "height": 3840, "width": 2160, "fps": 30, "tbr": 5000, "vcodec": "avc1.640033", "acodec": "none"},
        {"format_id": "a1", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 132, "height": None, "width": None},
    ]
    assert ytdlp.format_quality_height(portrait[0]) == 1080
    assert ytdlp.format_quality_height(portrait[1]) == 2160
    sel5 = ytdlp.select_formats({"formats": portrait}, max_height=1080, min_height=720)
    assert sel5.selector == "p1080+a1" and sel5.height == 1080
    assert "1080x1920" in sel5.label


def test_error_classification():
    cases = [
        ("ERROR: [BiliBili] 1: Requested format is not available. Use --list-formats", False, "格式不可用"),
        ("ERROR: [BiliBili] BV1xx: Video unavailable", False, "不存在"),
        ("ERROR: [BiliBili] BV1xx: HTTP Error 404: Not Found", False, "不存在"),
        ("ERROR: Unable to download JSON metadata: HTTP Error 403: Forbidden", True, "403"),
        ("ERROR: [BiliBili] BV1xx: Sign in to confirm you're not a bot", False, "登录"),
        ("ERROR: [BiliBili] BV1xx: This video requires a premium account", False, "登录"),
        ("ERROR: Unable to download webpage: <urlopen error timed out>", True, "网络"),
        ("ERROR: HTTP Error 429: Too Many Requests", True, "限流"),
        ("ERROR: [BiliBili] BV1xx: HTTP Error 412: Precondition Failed (risk control)", True, "风控"),
        ("ERROR: Unsupported URL: https://example.com", False, "不支持"),
        ("ERROR: [download] Got error: Remote end closed connection without response", True, "网络"),
        ("ERROR: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>".replace("Unable to download", "unable to download"), True, "网络"),
        ("ERROR: Something totally unexpected happened", False, "yt-dlp 下载失败"),
    ]
    for text, retryable, expected in cases:
        err = ytdlp.classify_ytdlp_error(text)
        assert isinstance(err, DownloadError)
        assert err.retryable is retryable, text
        assert expected in err.message, (text, err.message)

    err = ytdlp.classify_ytdlp_error("WARNING: blah\nERROR: first problem\nERROR: final problem happened")
    assert "final problem happened" in err.message
    assert len(ytdlp.extract_error_line("ERROR: " + "x" * 1000)) <= 320


def test_cookie_and_ytdlp_command_construction(tmp_path):
    ffmpeg = ffmpeg_bins()[0]
    cfg = dl_config.load_config(overrides={"ffmpeg_dir": str(Path(ffmpeg).parent)})
    assert ytdlp.cookie_args(cfg) == []

    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    cfg_file = dl_config.load_config(overrides={"cookies_file": str(cookie)})
    assert ytdlp.cookie_args(cfg_file) == ["--cookies", str(cookie)]
    cfg_browser = dl_config.load_config(overrides={"cookies_from_browser": "edge"})
    assert ytdlp.cookie_args(cfg_browser) == ["--cookies-from-browser", "edge"]
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"cookies_file": str(cookie), "cookies_from_browser": "edge"})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"cookies_file": str(tmp_path / "missing.txt")})
    prefix = ytdlp.command_prefix(cfg)
    assert prefix  # sys.executable -m yt_dlp or yt-dlp binary


# --------------------------------------------------------------------------- naming / config


def test_naming_windows_safe_and_ordered():
    assert naming.sanitize_title('a<b>c:d"e/f\\g|h?i*j') == "a＜b＞c：d＂e／f＼g｜h？i＊j"
    assert naming.sanitize_title("  line1\nline2\t\x01end  ") == "line1 line2 end"
    assert naming.sanitize_title("trailing dots...  ") == "trailing dots"
    assert naming.sanitize_title("") == "未命名"
    assert naming.sanitize_title("CON") == "_CON"
    assert naming.sanitize_title("nul.txt") == "_nul.txt"
    assert naming.sanitize_title("x" * 200, max_len=20) == "x" * 20
    assert naming.sanitize_title("名字." + "y" * 100, max_len=20) == "名字." + "y" * 17

    assert naming.episode_filename(1, "开场 / 介绍", total=8) == "001 - 开场 ／ 介绍.mp4"
    assert naming.episode_filename(12, "第十二讲", total=12) == "012 - 第十二讲.mp4"
    assert naming.episode_filename(7, "第七讲", total=1200) == "0007 - 第七讲.mp4"
    assert naming.episode_filename(1000, "第一千讲", total=1000) == "1000 - 第一千讲.mp4"
    assert naming.episode_filename(3, "标题", total=10, ext="mkv") == "003 - 标题.mkv"
    assert naming.episode_filename(3, "CON", total=10) == "003 - _CON.mp4"
    # ordering is preserved lexicographically for 1000+ episode courses
    names = [naming.episode_filename(i, "x", total=1000) for i in (1, 9, 10, 99, 100, 999, 1000)]
    assert names == sorted(names)

    tag = naming.key_tag("bilibili:season:2142762:3662502")
    assert tag == "bilibili_season_2142762_3662502"
    assert naming.course_folder_name("老戴《黑神话悟空》", "bilibili:season:2142762:3662502") == "老戴《黑神话悟空》 [bilibili_season_2142762_3662502]"
    long_tag = naming.key_tag("bilibili:video:" + "A" * 100)
    assert len(long_tag) <= 48 and long_tag == naming.key_tag("bilibili:video:" + "A" * 100)
    folder = naming.course_folder_name("课" * 100, "bilibili:video:BV1bK411W797", max_len=20)
    assert folder.endswith(" [bilibili_video_BV1bK411W797]") and len(folder.split(" [")[0]) <= 20


def test_config_loading_and_validation(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# cookies\n", encoding="utf-8")
    cfg_file.write_text(
        f"""
[server]
url = "https://study.example.com/"
token = "cdl_file_token"

[download]
output_dir = '{tmp_path / 'dl'}'
max_height = 720
min_height = 360
retries = 4
cookies_file = '{cookie}'
concurrent_fragments = 2

[upload]
wait_timeout = 60
""",
        encoding="utf-8",
    )
    for env_name in ("COURSEDOCK_URL", "COURSEDOCK_TOKEN", "COURSEDOCK_OUTPUT_DIR", "COURSEDOCK_COOKIES", "COURSEDOCK_COOKIES_FROM_BROWSER", "COURSEDOCK_MAX_HEIGHT", "COURSEDOCK_MIN_HEIGHT"):
        monkeypatch.delenv(env_name, raising=False)
    cfg = dl_config.load_config(cfg_file)
    assert cfg.server_url == "https://study.example.com" and cfg.token == "cdl_file_token"
    assert cfg.max_height == 720 and cfg.min_height == 360 and cfg.retries == 4
    assert cfg.cookies_file == str(cookie) and cfg.wait_timeout == 60 and cfg.concurrent_fragments == 2

    monkeypatch.setenv("COURSEDOCK_URL", "https://env.example.com/")
    monkeypatch.setenv("COURSEDOCK_TOKEN", "cdl_env_token")
    monkeypatch.setenv("COURSEDOCK_MAX_HEIGHT", "1080")
    cfg2 = dl_config.load_config(cfg_file, {"max_height": 480, "min_height": 480})
    assert cfg2.server_url == "https://env.example.com" and cfg2.token == "cdl_env_token"
    assert cfg2.max_height == 480 and cfg2.min_height == 480  # CLI overrides env

    with pytest.raises(ConfigError):
        dl_config.load_config(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("[server\nurl=", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        dl_config.load_config(bad)
    assert "TOML" in str(exc.value)

    with pytest.raises(ConfigError) as exc:
        dl_config.load_config(overrides={"max_height": 480})  # default min_height 720
    assert "min_height" in str(exc.value) and "--allow-low-quality" in str(exc.value)
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"min_height": 2000})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"retries": 0})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"concurrent_fragments": 99})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"server_url": "ftp://x"})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"ffmpeg_dir": str(tmp_path / "no-ffmpeg")})
    with pytest.raises(ConfigError):
        dl_config.load_config(overrides={"unknown_key": 1})
    cfg3 = dl_config.load_config(overrides={"min_height": 0, "max_height": 480})
    assert cfg3.min_height == 0 and cfg3.max_height == 480
    default = dl_config.load_config()
    assert default.max_height == 1080 and default.min_height == 720 and default.retries == 3


# --------------------------------------------------------------------------- orchestration (mocked yt-dlp, real ffprobe)
@pytest.fixture
def sample_video(tmp_path_factory):
    return make_sample_video(tmp_path_factory.mktemp("dl-video") / "sample.mp4")


@pytest.fixture
def base_env(tmp_path, sample_video, monkeypatch):
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    cfg = dl_config.load_config(
        overrides={
            "output_dir": str(tmp_path / "downloads"),
            "ffmpeg_dir": str(ffmpeg_dir),
            "max_height": 1080,
            "min_height": 240,
            "retries": 1,
        }
    )
    view = make_view(
        title="示例课程",
        desc="用于测试",
        pages=[
            {"page": 1, "cid": "101", "part": "第一节", "duration": 6},
            {"page": 2, "cid": "102", "part": "第二节", "duration": 6},
            {"page": 3, "cid": "103", "part": "第三节", "duration": 6},
        ],
    )

    def fake_fetch(url):
        return view

    api = bilibili.BilibiliApi(fetch_json=fake_fetch)
    logs: list[str] = []
    calls = {"inspect": [], "download": [], "sleep": []}
    monkeypatch.setattr(ytdlp, "inspect_video", fake_inspect(360, 6.0, calls=calls["inspect"]))
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(sample_video, calls=calls["download"]))
    return {
        "cfg": cfg,
        "api": api,
        "logs": logs,
        "calls": calls,
        "sample": sample_video,
        "tmp": tmp_path,
        "ffmpeg_dir": ffmpeg_dir,
    }


def run_dl(env, monkeypatch_download=None, **kwargs):
    logs = env["logs"]
    calls = env["calls"]
    sleep_calls = []

    def fake_sleep(seconds):
        sleep_calls.append(seconds)
        calls["sleep"].append(seconds)

    dl = downloader.Downloader(env["cfg"], api=env["api"], log=logs.append, sleep=fake_sleep)
    report = dl.download(kwargs.pop("url", f"https://www.bilibili.com/video/{BVID}"), **kwargs)
    return report, logs


def test_download_multi_part_creates_numbered_files_and_manifest(base_env):
    env = base_env
    report, logs = run_dl(env)
    assert report.ok and not report.dry_run
    assert [o.status for o in report.outcomes] == ["downloaded"] * 3
    assert [o.filename for o in report.outcomes] == ["001 - 第一节.mp4", "002 - 第二节.mp4", "003 - 第三节.mp4"]
    course_dir = report.course_dir
    assert course_dir == env["tmp"] / "downloads" / f"示例课程 [bilibili_video_{BVID}]"
    for name in ("001 - 第一节.mp4", "002 - 第二节.mp4", "003 - 第三节.mp4"):
        assert (course_dir / name).is_file()
    assert (course_dir / ".coursedock" / "manifest.json").is_file()
    assert not list((course_dir / ".coursedock" / "tmp").iterdir())  # tmp cleaned after success

    data = json.loads((course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))
    assert data["version"] == 1 and data["series_key"] == f"bilibili:video:{BVID}"
    assert data["title"] == "示例课程" and len(data["episodes"]) == 3
    rec1 = data["episodes"][f"{BVID}:101"]
    assert rec1["status"] == "downloaded" and rec1["order"] == 1 and rec1["part"] == 1
    assert rec1["filename"] == "001 - 第一节.mp4" and rec1["title"] == "第一节"
    assert rec1["width"] == 640 and rec1["height"] == 360 and abs(rec1["duration"] - 6.0) < 0.5
    assert rec1["size"] == (course_dir / rec1["filename"]).stat().st_size
    assert len(rec1["sha256"]) == 64 and rec1["verified_at"] and rec1["downloaded_at"]
    assert "360p" in rec1["quality"] and rec1["requested_height"] == 360
    assert "已保存并校验通过：001 - 第一节.mp4" in "\n".join(logs)
    assert any("下载进度" in line for line in logs)

    # inspect / download called per episode with explicit part URLs and the selected format
    assert env["calls"]["inspect"] == [
        f"https://www.bilibili.com/video/{BVID}?p=1",
        f"https://www.bilibili.com/video/{BVID}?p=2",
        f"https://www.bilibili.com/video/{BVID}?p=3",
    ]
    assert [c["selector"] for c in env["calls"]["download"]] == ["v360+a-hi"] * 3
    assert len({str(c["tmp_dir"]) for c in env["calls"]["download"]}) == 3
    assert all(c["ffmpeg_dir"] == env["ffmpeg_dir"] for c in env["calls"]["download"])
    assert env["calls"]["sleep"] == []


def test_download_skips_existing_and_dry_run_previews(base_env, monkeypatch):
    env = base_env
    # dry-run on a fresh folder creates nothing
    dry, logs = run_dl(env, dry_run=True)
    assert dry.ok and dry.dry_run
    assert [o.status for o in dry.outcomes] == ["planned_download"] * 3
    assert env["calls"]["download"] == [] and env["calls"]["inspect"] == []
    assert not env["tmp"].joinpath("downloads").exists()
    assert any("dry-run" in line for line in logs) is False  # the report text is printed by the CLI

    first, _ = run_dl(env)
    assert first.ok
    env["calls"]["inspect"].clear()
    env["calls"]["download"].clear()
    second, logs2 = run_dl(env)
    assert second.ok and [o.status for o in second.outcomes] == ["skipped"] * 3
    assert env["calls"]["inspect"] == [] and env["calls"]["download"] == []
    assert "已存在且校验通过，跳过：001 - 第一节.mp4" in "\n".join(logs2)

    dry2, _ = run_dl(env, dry_run=True)
    assert [o.status for o in dry2.outcomes] == ["planned_skip"] * 3
    dry3, _ = run_dl(env, dry_run=True, force=True)
    assert [o.status for o in dry3.outcomes] == ["planned_redownload"] * 3

    # force re-downloads everything, preserving upload markers
    manifest_file = first.course_dir / ".coursedock" / "manifest.json"
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    data["episodes"][f"{BVID}:101"]["uploaded_at"] = "2026-01-01T00:00:00.000000Z"
    data["episodes"][f"{BVID}:101"]["uploaded_episode_id"] = 42
    manifest.save_manifest(first.course_dir, data)
    forced, _ = run_dl(env, force=True)
    assert forced.ok and [o.status for o in forced.outcomes] == ["downloaded"] * 3
    assert len(env["calls"]["download"]) == 3
    data_after = json.loads(manifest_file.read_text(encoding="utf-8"))
    rec = data_after["episodes"][f"{BVID}:101"]
    assert rec["uploaded_at"] == "2026-01-01T00:00:00.000000Z" and rec["uploaded_episode_id"] == 42
    assert rec["status"] == "downloaded"


def test_download_recovers_missing_corrupt_and_untracked_files(base_env):
    env = base_env
    first, _ = run_dl(env)
    course_dir = first.course_dir
    manifest_file = course_dir / ".coursedock" / "manifest.json"
    env["calls"]["inspect"].clear()
    env["calls"]["download"].clear()

    # 1) missing file is re-downloaded, others skip
    (course_dir / "002 - 第二节.mp4").unlink()
    r2, _ = run_dl(env)
    assert [o.status for o in r2.outcomes] == ["skipped", "downloaded", "skipped"]
    assert len(env["calls"]["download"]) == 1

    # 2) untracked file from a crash (file exists, manifest record lost) is verified and adopted
    env["calls"]["download"].clear()
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    del data["episodes"][f"{BVID}:103"]
    manifest.save_manifest(course_dir, data)
    r3, logs3 = run_dl(env)
    assert [o.status for o in r3.outcomes] == ["skipped", "skipped", "skipped"]
    assert env["calls"]["download"] == []
    assert "补登记" in "\n".join(logs3)
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert data["episodes"][f"{BVID}:103"]["status"] == "downloaded"
    assert len(data["episodes"][f"{BVID}:103"]["sha256"]) == 64

    # 3) untracked file with invalid content is quarantined and re-downloaded
    env["calls"]["download"].clear()
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    del data["episodes"][f"{BVID}:103"]
    manifest.save_manifest(course_dir, data)
    (course_dir / "003 - 第三节.mp4").write_bytes(b"garbage, not a video")
    r4, logs4 = run_dl(env)
    assert [o.status for o in r4.outcomes] == ["skipped", "skipped", "downloaded"]
    assert len(env["calls"]["download"]) == 1
    quarantined = list((course_dir / ".coursedock" / "quarantine").rglob("*"))
    assert any(p.name == "003 - 第三节.mp4" and p.is_file() for p in quarantined)

    # 4) tracked file truncated -> quarantined and re-downloaded
    env["calls"]["download"].clear()
    (course_dir / "001 - 第一节.mp4").write_bytes(b"truncated")
    r5, logs5 = run_dl(env)
    assert [o.status for o in r5.outcomes] == ["downloaded", "skipped", "skipped"]
    assert "大小与清单不一致" in "\n".join(logs5)
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert data["episodes"][f"{BVID}:101"]["status"] == "downloaded"
    assert (course_dir / "001 - 第一节.mp4").stat().st_size == data["episodes"][f"{BVID}:101"]["size"]


def test_download_verification_failure_is_quarantined_then_retried(base_env, monkeypatch):
    env = base_env
    bad = fake_downloader(env["sample"], bad_content=True)
    monkeypatch.setattr(ytdlp, "download_video", bad)
    report, logs = run_dl(env)
    assert not report.ok
    assert [o.status for o in report.outcomes] == ["failed", "failed", "failed"]
    assert all("校验失败" in o.reason and "已隔离" in o.reason for o in report.outcomes)
    course_dir = report.course_dir
    assert not any(course_dir.glob("*.mp4"))
    quarantine = list((course_dir / ".coursedock" / "quarantine").rglob("media.mp4"))
    assert len(quarantine) == 3
    assert not list((course_dir / ".coursedock" / "tmp").iterdir())
    data = json.loads((course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))
    for cid in ("101", "102", "103"):
        rec = data["episodes"][f"{BVID}:{cid}"]
        assert rec["status"] == "quarantined" and rec["quarantine_reason"] and rec["filename"] == ""
    assert "隔离" in "\n".join(logs)

    # a later run with a healthy downloader picks up quarantined episodes again
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(env["sample"]))
    env["calls"]["download"].clear()
    r2, _ = run_dl(env)
    assert r2.ok and [o.status for o in r2.outcomes] == ["downloaded"] * 3
    data = json.loads((course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))
    assert all(data["episodes"][f"{BVID}:{cid}"]["status"] == "downloaded" for cid in ("101", "102", "103"))


def test_download_duration_mismatch_is_quarantined(base_env, monkeypatch):
    env = base_env
    # metadata claims each page is 60 seconds, sample is only 6 seconds -> verification must reject it
    long_view = make_view(
        title="时长不符",
        pages=[
            {"page": 1, "cid": "101", "part": "第一节", "duration": 60},
            {"page": 2, "cid": "102", "part": "第二节", "duration": 60},
            {"page": 3, "cid": "103", "part": "第三节", "duration": 60},
        ],
    )
    env["api"] = bilibili.BilibiliApi(fetch_json=lambda url: long_view)
    monkeypatch.setattr(ytdlp, "inspect_video", fake_inspect(360, 6.0))
    report, _ = run_dl(env)
    assert not report.ok and all("校验失败" in o.reason for o in report.outcomes)
    assert all("时长" in o.reason for o in report.outcomes)
    assert not any(report.course_dir.glob("*.mp4"))


def test_download_retries_transient_errors_with_backoff(base_env, monkeypatch):
    env = base_env
    cfg = dl_config.load_config(
        overrides={
            "output_dir": str(env["cfg"].output_dir),
            "ffmpeg_dir": str(env["ffmpeg_dir"]),
            "max_height": 1080,
            "min_height": 240,
            "retries": 3,
        }
    )
    env["cfg"] = cfg
    state = {"calls": 0}

    def flaky(config, url, selector, tmp_dir, ffmpeg_dir, progress=None):
        state["calls"] += 1
        if url.endswith("p=1") and state["calls"] <= 2:
            raise DownloadError("下载遇到网络或临时错误：timed out", retryable=True)
        if url.endswith("p=2"):
            raise DownloadError("视频不存在、已删除或当前不可见：404", retryable=False)
        tmp_dir = Path(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        target = tmp_dir / "media.mp4"
        shutil.copyfile(env["sample"], target)
        return target

    monkeypatch.setattr(ytdlp, "download_video", flaky)
    report, logs = run_dl(env)
    statuses = [o.status for o in report.outcomes]
    assert statuses == ["downloaded", "failed", "downloaded"]
    assert not report.ok
    # ep1: failed twice then succeeded on third attempt -> sleeps 2s, 4s
    assert env["calls"]["sleep"] == [2, 4]
    text = "\n".join(logs)
    assert "2 秒后重试" in text and "4 秒后重试" in text
    assert "视频不存在" in report.outcomes[1].reason
    data = json.loads((report.course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))
    assert data["episodes"][f"{BVID}:101"]["status"] == "downloaded"
    rec2 = data["episodes"][f"{BVID}:102"]
    assert rec2["status"] == "failed" and "不存在" in rec2["last_error"]
    assert data["episodes"][f"{BVID}:103"]["status"] == "downloaded"
    # rerun only retries the failed episode
    env["calls"]["sleep"].clear()
    env["calls"]["download"].clear()
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(env["sample"]))
    r2, _ = run_dl(env)
    assert r2.ok and [o.status for o in r2.outcomes] == ["skipped", "downloaded", "skipped"]


def test_download_retry_exhaustion_fails_explicitly(base_env, monkeypatch):
    env = base_env
    env["cfg"] = dl_config.load_config(
        overrides={
            "output_dir": str(env["cfg"].output_dir),
            "ffmpeg_dir": str(env["ffmpeg_dir"]),
            "max_height": 1080,
            "min_height": 240,
            "retries": 3,
        }
    )
    monkeypatch.setattr(
        ytdlp,
        "download_video",
        fake_downloader(env["sample"], calls=env["calls"]["download"], fail_first=99, fail_exc=DownloadError("网络错误", retryable=True)),
    )
    report, _ = run_dl(env, part=1)
    assert not report.ok and len(report.outcomes) == 1
    assert env["calls"]["sleep"] == [2, 4]
    assert env["calls"]["download"] and len(env["calls"]["download"]) == 3
    rec = json.loads((report.course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))["episodes"][f"{BVID}:101"]
    assert rec["status"] == "failed" and "网络错误" in rec["last_error"]


def test_download_quality_policy_failure_does_not_download(base_env, monkeypatch):
    env = base_env
    env["cfg"].min_height = 720
    monkeypatch.setattr(ytdlp, "inspect_video", fake_inspect(360, 6.0))
    report, _ = run_dl(env, part=1)
    assert not report.ok and len(report.outcomes) == 1
    assert report.outcomes[0].status == "failed"
    assert "360p" in report.outcomes[0].reason and "720p" in report.outcomes[0].reason and "Cookie" in report.outcomes[0].reason
    assert env["calls"]["download"] == []
    rec = json.loads((report.course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))["episodes"][f"{BVID}:101"]
    assert rec["status"] == "failed" and "最低要求" in rec["last_error"]


def test_download_single_part_and_force_failure_keeps_old_file(base_env, monkeypatch):
    env = base_env
    # explicit ?p=2 downloads only that part and names it 001
    report, _ = run_dl(env, url=f"https://www.bilibili.com/video/{BVID}?p=2")
    assert report.ok and len(report.outcomes) == 1
    assert [o.filename for o in report.outcomes] == ["001 - 第二节.mp4"]
    assert env["calls"]["inspect"] == [f"https://www.bilibili.com/video/{BVID}?p=2"]
    assert list(report.course_dir.glob("*.mp4")) == [report.course_dir / "001 - 第二节.mp4"]

    # --part conflicts with ?p= in the URL
    with pytest.raises(DomainError) as exc:
        run_dl(env, url=f"https://www.bilibili.com/video/{BVID}?p=2", part=3)
    assert "不一致" in str(exc.value)
    with pytest.raises(DomainError):
        run_dl(env, url="https://space.bilibili.com/1/lists/2?type=season", part=1)

    # force re-download fails: the previously verified file and manifest record must be preserved
    env["calls"]["download"].clear()
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(env["sample"], fail_first=99, fail_exc=DownloadError("网络错误", retryable=False)))
    r_fail, logs = run_dl(env, url=f"https://www.bilibili.com/video/{BVID}?p=2", force=True)
    assert not r_fail.ok and "保留旧文件" in r_fail.outcomes[0].reason
    assert (report.course_dir / "001 - 第二节.mp4").is_file()
    rec = json.loads((report.course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))["episodes"][f"{BVID}:102"]
    assert rec["status"] == "downloaded" and rec["filename"] == "001 - 第二节.mp4"
    assert "保留之前已校验通过的文件" in "\n".join(logs)


def test_download_collection_uses_playlist_order_and_shares_course(tmp_path, sample_video, monkeypatch):
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    cfg = dl_config.load_config(
        overrides={"output_dir": str(tmp_path / "downloads"), "ffmpeg_dir": str(ffmpeg_dir), "max_height": 1080, "min_height": 240, "retries": 1}
    )
    flat = {
        "title": "合集·入门",
        "description": "合集简介",
        "entries": [
            {"id": "BV1THIRDVID3", "url": "https://www.bilibili.com/video/BV1THIRDVID3"},
            {"id": "BV1FIRSTVID1", "url": "https://www.bilibili.com/video/BV1FIRSTVID1"},
        ],
    }
    views = {
        "BV1THIRDVID3": make_view("BV1THIRDVID3", "Z 开头的视频", [{"page": 1, "cid": "31", "part": "上", "duration": 6}, {"page": 2, "cid": "32", "part": "下", "duration": 6}]),
        "BV1FIRSTVID1": make_view("BV1FIRSTVID1", "A 开头的视频", [{"page": 1, "cid": "11", "part": "A 开头的视频", "duration": 6}]),
    }
    api = FakeApi(views)
    monkeypatch.setattr(ytdlp, "flat_playlist", lambda config, url, timeout=240: flat)
    monkeypatch.setattr(ytdlp, "inspect_video", fake_inspect(360, 6.0))
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(sample_video))
    logs = []
    dl = downloader.Downloader(cfg, api=api, log=logs.append, sleep=lambda s: None)
    report = dl.download("https://www.bilibili.com/list/2142762?sid=3662502")
    assert report.ok and len(report.outcomes) == 3
    # playlist order is preserved (Z video first), not alphabetical by title
    assert [o.filename for o in report.outcomes] == [
        "001 - Z 开头的视频 · 上.mp4",
        "002 - Z 开头的视频 · 下.mp4",
        "003 - A 开头的视频.mp4",
    ]
    assert report.course_dir.name == "合集·入门 [bilibili_season_2142762_3662502]"
    data = json.loads((report.course_dir / ".coursedock" / "manifest.json").read_text(encoding="utf-8"))
    assert data["series_key"] == "bilibili:season:2142762:3662502" and data["kind"] == "collection"
    assert [(r["order"], r["bvid"], r["cid"], r["part"]) for r in sorted(data["episodes"].values(), key=lambda r: r["order"])] == [
        (1, "BV1THIRDVID3", "31", 1),
        (2, "BV1THIRDVID3", "32", 2),
        (3, "BV1FIRSTVID1", "11", 1),
    ]

    # the same course can be resumed later with a different title without creating a second folder
    flat["title"] = "合集·改名了"
    report2 = dl.download("https://www.bilibili.com/list/2142762?sid=3662502")
    assert report2.ok and report2.course_dir == report.course_dir
    assert sorted(p.name for p in (tmp_path / "downloads").iterdir()) == ["合集·入门 [bilibili_season_2142762_3662502]"]


def test_download_protects_non_coursedock_directories(tmp_path, sample_video, monkeypatch):
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    cfg = dl_config.load_config(overrides={"output_dir": str(tmp_path / "downloads"), "ffmpeg_dir": str(ffmpeg_dir), "min_height": 240, "retries": 1})
    view = make_view(title="占用目录", pages=[{"page": 1, "cid": "1", "part": "x", "duration": 6}])
    api = FakeApi({BVID: bilibili._normalize_view(view["data"], BVID)})
    monkeypatch.setattr(ytdlp, "inspect_video", fake_inspect(360, 6.0))
    monkeypatch.setattr(ytdlp, "download_video", fake_downloader(sample_video))
    target = tmp_path / "downloads" / f"占用目录 [bilibili_video_{BVID}]"
    target.mkdir(parents=True)
    (target / "my-notes.txt").write_text("do not delete", encoding="utf-8")
    dl = downloader.Downloader(cfg, api=api, log=lambda *a: None, sleep=lambda s: None)
    with pytest.raises(DomainError) as exc:
        dl.download(f"https://www.bilibili.com/video/{BVID}")
    assert "已存在且不是 CourseDock 课程目录" in str(exc.value)
    assert (target / "my-notes.txt").read_text(encoding="utf-8") == "do not delete"
    assert not (target / ".coursedock").exists()


def test_manifest_corruption_and_series_mismatch(tmp_path, base_env):
    env = base_env
    report, _ = run_dl(env, part=1)
    course_dir = report.course_dir
    mpath = manifest.manifest_path(course_dir)

    original = mpath.read_text(encoding="utf-8")
    mpath.write_text("{ not valid json", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        manifest.load_manifest(course_dir)
    assert "损坏" in str(exc.value)
    mpath.write_text(original, encoding="utf-8")

    data = manifest.load_manifest(course_dir)
    data["series_key"] = "bilibili:video:BV1OTHERVID9"
    manifest.save_manifest(course_dir, data)
    series = report.series
    with pytest.raises(DomainError) as exc:
        manifest.ensure_manifest(course_dir, series)
    assert "另一个上游课程" in str(exc.value)

    # resolve_course_dir accepts the folder, the .coursedock folder and manifest.json; rejects others
    assert manifest.resolve_course_dir(course_dir) == course_dir
    assert manifest.resolve_course_dir(course_dir / ".coursedock") == course_dir
    assert manifest.resolve_course_dir(mpath) == course_dir
    with pytest.raises(DomainError):
        manifest.resolve_course_dir(env["tmp"])
    with pytest.raises(DomainError):
        manifest.resolve_course_dir(env["sample"])
    with pytest.raises(DomainError):
        manifest.resolve_course_dir(env["tmp"] / "does-not-exist")


# --------------------------------------------------------------------------- CLI smoke


def test_cli_list_download_errors_and_exit_codes(tmp_path, sample_video, monkeypatch, capsys):
    view = make_view(title="CLI 课程", pages=[{"page": 1, "cid": "1", "part": "第一讲", "duration": 65}])
    series = bilibili.build_video_series(
        bilibili.ParsedUrl("video", None, f"https://www.bilibili.com/video/{BVID}", f"https://www.bilibili.com/video/{BVID}", f"bilibili:video:{BVID}", bvid=BVID),
        bilibili._normalize_view(view["data"], BVID),
    )

    def fake_prepare(cfg, url, part=None, api=None):
        parsed = bilibili.parse_bilibili_url(url)
        return parsed, series

    monkeypatch.setattr(cli, "prepare_series", fake_prepare)
    assert cli.main(["list", f"https://www.bilibili.com/video/{BVID}"]) == 0
    out = capsys.readouterr().out
    assert "CLI 课程" in out and "01:05" in out and BVID in out

    assert cli.main(["list", f"https://www.bilibili.com/video/{BVID}", "--json"]) == 0
    parsed_json = json.loads(capsys.readouterr().out)
    assert parsed_json["series_key"] == f"bilibili:video:{BVID}"
    assert parsed_json["episodes"][0]["cid"] == "1" and parsed_json["episodes"][0]["duration"] == 65.0

    # bad URL -> user-facing error on stderr, exit code 2
    assert cli.main(["list", "https://example.com/nope"]) == 2
    captured = capsys.readouterr()
    assert "错误：" in captured.err and "不支持的链接域名" in captured.err

    # invalid quality combination -> exit code 2
    assert cli.main(["download", f"https://www.bilibili.com/video/{BVID}", "--max-height", "480", "--output-dir", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "min_height" in captured.err

    # dry-run through the CLI with a stubbed series resolution (no network)
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    cfg_file = tmp_path / "cfg.toml"
    cfg_file.write_text(
        f"[download]\noutput_dir = '{tmp_path / 'out'}'\nmin_height = 240\nretries = 1\n[media]\nffmpeg_dir = '{ffmpeg_dir}'\n",
        encoding="utf-8",
    )

    def fake_download_series(cfg, url, part=None, dry_run=False, force=False, log=print):
        assert dry_run is True and part is None and "?p=1" in url
        out_dir = Path(cfg.output_dir) / "CLI 课程 [bilibili_video_BV1TESTVID01]"
        return downloader.DownloadReport(
            series=series,
            course_dir=out_dir,
            dry_run=True,
            outcomes=[downloader.EpisodeOutcome(1, f"{BVID}:1", "第一讲", "planned_download", "001 - 第一讲.mp4", "待下载")],
        )

    monkeypatch.setattr(cli, "download_series", fake_download_series)
    assert cli.main(["--config", str(cfg_file), "download", f"https://www.bilibili.com/video/{BVID}?p=1", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "将下载 1 集" in out and "没有下载也没有修改任何文件" in out and "001 - 第一讲.mp4" in out
    assert not (tmp_path / "out").exists()

    # status on a missing path -> exit 2
    assert cli.main(["status", str(tmp_path / "nope")]) == 2
    assert "错误：" in capsys.readouterr().err

    # upload without server config -> helpful config error, exit code 2
    monkeypatch.delenv("COURSEDOCK_URL", raising=False)
    monkeypatch.delenv("COURSEDOCK_TOKEN", raising=False)
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("", encoding="utf-8")
    assert cli.main(["--config", str(empty_cfg), "upload", str(tmp_path)]) == 2
    assert "错误：" in capsys.readouterr().err


def test_ffmpeg_resolution_and_probe_errors(tmp_path, sample_video):
    ffmpeg_dir = Path(ffmpeg_bins()[0]).parent
    cfg = dl_config.load_config(overrides={"ffmpeg_dir": str(ffmpeg_dir)})
    assert media.resolve_ffmpeg_dir(cfg) == ffmpeg_dir
    with pytest.raises(ConfigError):
        media.resolve_ffmpeg_dir(dl_config.load_config(overrides={"ffmpeg_dir": str(tmp_path)}))

    info = media.verify_media_file(sample_video, ffmpeg_dir, expected_duration=6.0, min_height=240)
    assert info.width == 640 and info.height == 360 and info.short_side == 360
    assert info.vcodec == "h264" and info.acodec == "aac" and info.has_audio is True
    assert abs(info.duration - 6.0) < 0.5 and len(info.sha256) == 64
    assert info.size == sample_video.stat().st_size

    with pytest.raises(VerifyError) as exc:
        media.verify_media_file(sample_video, ffmpeg_dir, expected_duration=6.0, min_height=720)
    assert "360p" in str(exc.value) and "720p" in str(exc.value)
    with pytest.raises(VerifyError) as exc:
        media.verify_media_file(sample_video, ffmpeg_dir, expected_duration=120.0)
    assert "时长" in str(exc.value)

    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    with pytest.raises(VerifyError):
        media.verify_media_file(junk, ffmpeg_dir)
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(VerifyError) as exc:
        media.verify_media_file(empty, ffmpeg_dir)
    assert "为空" in str(exc.value)
    with pytest.raises(VerifyError):
        media.verify_media_file(tmp_path / "missing.mp4", ffmpeg_dir)
