from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .bilibili import series_to_dict
from .config import load_config
from .downloader import DownloadReport, download_series, prepare_series
from .errors import CourseDockError, DomainError
from .manifest import load_manifest, resolve_course_dir
from .naming import file_sha256
from .timefmt import format_duration, format_size
from .uploader import UploadReport, run_upload

STATUS_LABELS = {
    "downloaded": "已下载",
    "skipped": "已存在/跳过",
    "failed": "失败",
    "quarantined": "已隔离（校验失败）",
    "missing": "本地文件缺失",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coursedock_dl",
        description="CourseDock 的 B 站下载与上传脚本：在本机下载 B 站视频/合集/系列/收藏夹，校验后上传到你的学习站。",
    )
    parser.add_argument("--config", help="TOML 配置文件路径（默认使用 downloader/config.toml）")
    parser.add_argument("--version", action="version", version=f"coursedock_dl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="命令")

    def add_cookie_args(p):
        group = p.add_mutually_exclusive_group()
        group.add_argument("--cookies", metavar="FILE", help="Netscape 格式的 Cookie 文件（导出后请妥善保管，勿提交或上传）")
        group.add_argument(
            "--cookies-from-browser",
            metavar="BROWSER[:PROFILE]",
            help="从本机浏览器读取 Cookie，例如 edge、chrome、firefox; 可指定配置目录，如 chrome:Default",
        )

    p_list = sub.add_parser("list", help="解析链接并列出剧集（不下载）")
    p_list.add_argument("url", help="B 站视频、合集、系列或收藏夹链接")
    p_list.add_argument("--part", type=int, help="只查看多 P 视频的指定分 P")
    p_list.add_argument("--json", action="store_true", help="输出 JSON（适合脚本处理）")
    add_cookie_args(p_list)

    p_dl = sub.add_parser("download", help="下载视频到本地课程目录（按集编号命名、可断点续传、自动校验）")
    p_dl.add_argument("url", help="B 站视频、合集、系列或收藏夹链接")
    p_dl.add_argument("--part", type=int, help="只下载多 P 视频的指定分 P（链接中的 ?p= 也会被识别）")
    p_dl.add_argument("--output-dir", metavar="DIR", help="下载根目录（默认 ./downloads，按课程建立子目录）")
    p_dl.add_argument("--max-height", type=int, metavar="N", help="清晰度上限（默认 1080；只选择不超过该清晰度的最佳格式）")
    p_dl.add_argument("--min-height", type=int, metavar="N", help="最低可接受清晰度（默认 720；低于它会报错而不是静默降级）")
    p_dl.add_argument("--allow-low-quality", action="store_true", help="允许低清晰度（把最低要求设为 0，适用于本身只有低清的视频）")
    p_dl.add_argument("--retries", type=int, metavar="N", help="每集最多尝试次数（默认 3，含首次）")
    p_dl.add_argument("--dry-run", action="store_true", help="只预览计划（哪些会下载/跳过），不下载也不修改文件")
    p_dl.add_argument("--force", action="store_true", help="即使已下载且校验通过也重新下载")
    add_cookie_args(p_dl)

    p_up = sub.add_parser("upload", help="把已下载校验的课程上传到学习站（分块、可断点续传、按 BVID+CID 去重）")
    p_up.add_argument("path", help="download 生成的课程目录（包含 .coursedock/manifest.json）")
    p_up.add_argument("--url", metavar="URL", help="学习站地址，例如 https://study.example.com")
    p_up.add_argument("--token", metavar="TOKEN", help="上传 Token（推荐改用环境变量 COURSEDOCK_TOKEN 或配置文件）")
    p_up.add_argument("--no-wait", action="store_true", help="上传完成后不等待服务器转码/处理结束")
    p_up.add_argument("--wait-timeout", type=int, metavar="SECONDS", help="等待服务器处理的最长秒数（默认 300）")
    p_up.add_argument("--force", action="store_true", help="忽略清单里的已上传标记重新提交（服务器仍会按 BVID+CID 去重）")

    p_st = sub.add_parser("status", help="查看本地课程目录的下载/上传状态")
    p_st.add_argument("path", help="课程目录（包含 .coursedock/manifest.json）")
    return parser


def _load_cfg(args, *, upload=False, download=False):
    overrides = {}
    if download:
        if args.output_dir:
            overrides["output_dir"] = args.output_dir
        if args.max_height is not None:
            overrides["max_height"] = args.max_height
        if args.allow_low_quality and args.min_height is not None:
            raise CourseDockError("--min-height 与 --allow-low-quality 不能同时使用")
        if args.allow_low_quality:
            overrides["min_height"] = 0
        elif args.min_height is not None:
            overrides["min_height"] = args.min_height
        if args.retries is not None:
            overrides["retries"] = args.retries
    if getattr(args, "cookies", None):
        overrides["cookies_file"] = args.cookies
    if getattr(args, "cookies_from_browser", None):
        overrides["cookies_from_browser"] = args.cookies_from_browser
    if upload:
        if args.url:
            overrides["server_url"] = args.url
        if args.token:
            overrides["token"] = args.token
        if args.wait_timeout is not None:
            overrides["wait_timeout"] = args.wait_timeout
    return load_config(args.config, overrides)


def print_series_header(series) -> None:
    print(f"课程：{series.title}")
    print(f"上游标识：{series.series_key}")
    print(f"来源链接：{series.source_url}")
    print(f"共 {len(series.episodes)} 集" + ("（将合并为同一门课程）" if series.kind == "collection" else "（多 P 视频）" if len(series.episodes) > 1 else ""))
    for warning in series.warnings:
        print(f"提示：{warning}")


def print_listing(series) -> None:
    print_series_header(series)
    print("")
    width = max(3, len(str(max(ep.order for ep in series.episodes))))
    for ep in series.episodes:
        duration = format_duration(ep.duration)
        print(f"{ep.order:0{width}d}  {duration:>8}  P{ep.part:<3} {ep.bvid}  {ep.title}")
    print("")
    print("示例：把上面的链接交给 download 命令即可下载；下载完成后用 upload 命令上传到学习站。")


def print_download_report(report: DownloadReport) -> None:
    if report.dry_run:
        print_series_header(report.series)
        print(f"输出目录：{report.course_dir}")
        print("")
        width = max(3, len(str(max(ep.order for ep in report.series.episodes))))
        for outcome in report.outcomes:
            if outcome.status == "planned_skip":
                action = "跳过"
            elif outcome.status == "planned_redownload":
                action = "重新下载"
            else:
                action = "下载"
            print(f"{outcome.order:0{width}d}  [{action}]  {outcome.filename}  （{outcome.reason}）")
        print("")
        print(
            f"预览结果：将下载 {report.count('planned_download')} 集，"
            f"将跳过 {report.count('planned_skip')} 集，"
            f"强制重新下载 {report.count('planned_redownload')} 集。"
        )
        print("这是 dry-run 预览，没有下载也没有修改任何文件。")
        return

    print("")
    print(f"下载完成：新下载 {report.count('downloaded')} 集，已存在跳过 {report.count('skipped')} 集，失败 {len(report.failures)} 集。")
    print(f"课程目录：{report.course_dir}")
    print(f"本地清单：{report.course_dir / '.coursedock' / 'manifest.json'}")
    if report.failures:
        print("")
        print("失败列表（重新运行 download 会只重试未完成的部分）：")
        for outcome in report.failures:
            print(f"  第 {outcome.order} 集 {outcome.title}：{outcome.reason}")
    else:
        print("")
        print("下一步：运行 upload 命令把课程上传到学习站：")
        print(f'  python -m coursedock_dl upload "{report.course_dir}"')


def print_upload_report(report: UploadReport) -> None:
    print("")
    print(
        f"上传结束：新上传 {report.count('uploaded')} 集，服务器已存在 {report.count('exists')} 集，"
        f"跳过 {report.count('skipped')} 集，失败 {len(report.failures)} 集。"
    )
    print(f"学习站课程：{report.course_title}（ID {report.course_id}，{'新建' if report.course_created else '已有'}）")
    if report.failures:
        print("")
        print("失败列表：")
        for outcome in report.failures:
            print(f"  第 {outcome.order} 集 {outcome.title}：{outcome.reason}")


def cmd_list(args) -> int:
    cfg = _load_cfg(args)
    _parsed, series = prepare_series(cfg, args.url, part=args.part)
    if args.json:
        print(json.dumps(series_to_dict(series), ensure_ascii=False, indent=2))
    else:
        print_listing(series)
    return 0


def cmd_download(args) -> int:
    cfg = _load_cfg(args, download=True)
    report = download_series(cfg, args.url, part=args.part, dry_run=args.dry_run, force=args.force, log=print)
    print_download_report(report)
    return 0 if report.ok else 1


def cmd_upload(args) -> int:
    cfg = _load_cfg(args, upload=True)
    report = run_upload(cfg, args.path, force=args.force, wait=not args.no_wait, log=print)
    print_upload_report(report)
    return 0 if report.ok else 1


def cmd_status(args) -> int:
    course_dir = resolve_course_dir(args.path)
    manifest = load_manifest(course_dir)
    if manifest is None:
        raise DomainError(f"找不到课程清单：{course_dir}")
    records = sorted(manifest["episodes"].values(), key=lambda r: int(r.get("order") or 0))
    counts: dict[str, int] = {}
    for rec in records:
        counts[str(rec.get("status") or "unknown")] = counts.get(str(rec.get("status") or "unknown"), 0) + 1
    uploaded = sum(1 for rec in records if rec.get("uploaded_at"))
    print(f"课程：{manifest.get('title')}")
    print(f"上游标识：{manifest.get('series_key')}")
    print(f"目录：{course_dir}")
    print(f"更新时间：{manifest.get('updated_at') or ''}")
    print(f"共 {len(records)} 集；" + "，".join(f"{STATUS_LABELS.get(k, k)} {v}" for k, v in sorted(counts.items())) + f"；已上传 {uploaded}")
    if not records:
        return 0
    print("")
    for rec in records:
        status = STATUS_LABELS.get(str(rec.get("status") or ""), str(rec.get("status") or "未知"))
        uploaded_mark = "已上传" if rec.get("uploaded_at") else "未上传"
        filename = rec.get("filename") or "（无文件）"
        path = course_dir / filename if rec.get("filename") else None
        present = path is not None and path.is_file()
        local = ""
        if present:
            local = format_size(path.stat().st_size) + ("，校验一致" if int(rec.get("size") or 0) == path.stat().st_size else "，大小与清单不符")
        elif rec.get("filename"):
            local = "文件不存在"
        line = f"{int(rec.get('order') or 0):03d}  [{status}] [{uploaded_mark}] {filename}"
        if local:
            line += f"  ({local})"
        if rec.get("last_error"):
            line += f"  最近错误：{rec['last_error']}"
        print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            return cmd_list(args)
        if args.command == "download":
            return cmd_download(args)
        if args.command == "upload":
            return cmd_upload(args)
        if args.command == "status":
            return cmd_status(args)
        parser.print_help()
        return 2
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except CourseDockError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
