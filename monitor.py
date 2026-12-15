"""通用 YouTube 视频更新、评论区置顶监控与 AI 总结推送工具（支持公开视频免 Cookie / 会员视频 / 多博主并发监控）。"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import yt_dlp

import notifier
import summarizer

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "config.json"
CONFIG_EXAMPLE_FILE = HERE / "config.example.json"
STATE_FILE = HERE / "state.json"
LOG_FILE = HERE / "monitor.log"
PID_FILE = HERE / "monitor.pid"
LOCK_FILE = HERE / "monitor.lock"

# 保持单实例锁引用，防止被 GC 回收释放
_MUTEX_HANDLE = None
_LOCK_FP = None


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("youtube_monitor")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(fmt)
        logger.addHandler(console_handler)

    return logger


LOGGER = setup_logger()


def log(msg: str) -> None:
    LOGGER.info(msg)


def disable_windows_quick_edit() -> None:
    """禁用 Windows CMD 快速编辑模式，防止鼠标误点窗口导致进程挂起冻结。"""
    if os.name != "nt" or sys.stdout is None:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-10)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            new_mode = (mode.value & ~0x0040) | 0x0080
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def ensure_config_file() -> Path:
    """若 config.json 尚未创建且存在 config.example.json，自动复制一份供用户修改。"""
    if not CONFIG_FILE.exists() and CONFIG_EXAMPLE_FILE.exists():
        shutil.copyfile(CONFIG_EXAMPLE_FILE, CONFIG_FILE)
        log("已根据 config.example.json 自动生成初始 config.json，请按需修改频道与推送配置。")
    return CONFIG_FILE


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        raise RuntimeError(
            f"配置文件不存在: {CONFIG_FILE}（请将 config.example.json 复制为 config.json 后填写配置）"
        )
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def normalize_channels_config(config: dict) -> list[dict]:
    """
    将配置统一标准化为频道列表，同时向后兼容单频道简写字段 (channel_id / channel)。
    每项结构:
      {
        "channel": str,              # UC... / @handle / 频道主页 URL
        "name": str,                 # 可选显示名称
        "scope": "public"|"member"|"both",
        "summary_preset": str,       # general / finance / tech
        "summary_prompt": str,
        "check_pinned_videos": int,
        "monitor_pinned_replies": bool,
      }
    """
    raw_list = config.get("channels")
    result: list[dict] = []

    if isinstance(raw_list, list) and raw_list:
        for item in raw_list:
            if isinstance(item, str) and item.strip():
                result.append(
                    {
                        "channel": item.strip(),
                        "name": "",
                        "scope": (config.get("video_scope") or "public").strip().lower(),
                        "summary_preset": config.get("summary_preset", "general"),
                        "summary_prompt": config.get("summary_prompt", ""),
                        "check_pinned_videos": int(config.get("check_pinned_videos", 1)),
                        "monitor_pinned_replies": bool(config.get("monitor_pinned_replies", True)),
                    }
                )
            elif isinstance(item, dict) and str(item.get("channel") or item.get("channel_id") or "").strip():
                spec = str(item.get("channel") or item.get("channel_id")).strip()
                result.append(
                    {
                        "channel": spec,
                        "name": str(item.get("name") or "").strip(),
                        "scope": str(item.get("scope") or config.get("video_scope") or "public").strip().lower(),
                        "summary_preset": str(item.get("summary_preset") or config.get("summary_preset") or "general"),
                        "summary_prompt": str(item.get("summary_prompt") or ""),
                        "check_pinned_videos": int(item.get("check_pinned_videos", config.get("check_pinned_videos", 1))),
                        "monitor_pinned_replies": bool(
                            item.get("monitor_pinned_replies", config.get("monitor_pinned_replies", True))
                        ),
                    }
                )

    # 兼容旧版单频道字段 channel_id
    if not result and str(config.get("channel_id") or config.get("channel") or "").strip():
        spec = str(config.get("channel_id") or config.get("channel")).strip()
        # 旧版默认监控会员视频，除非显式指定了 video_scope
        default_scope = "member" if "channel_id" in config and "video_scope" not in config else "public"
        result.append(
            {
                "channel": spec,
                "name": str(config.get("channel_name") or "").strip(),
                "scope": str(config.get("video_scope") or default_scope).strip().lower(),
                "summary_preset": str(config.get("summary_preset") or "general"),
                "summary_prompt": str(config.get("summary_prompt") or ""),
                "check_pinned_videos": int(config.get("check_pinned_videos", 1)),
                "monitor_pinned_replies": bool(config.get("monitor_pinned_replies", True)),
            }
        )

    return result


def mutex_name(config: dict) -> str:
    # 若存在旧版单 channel_id，保持原有互斥体名称以便无缝接管旧进程；否则基于工作目录哈希命名
    legacy_cid = str(config.get("channel_id") or "").strip()
    if legacy_cid:
        return f"Local\\YouTubeMemberPinnedMonitor_{legacy_cid}"
    dir_hash = hashlib.md5(str(HERE).lower().encode("utf-8")).hexdigest()[:12]
    return f"Local\\YouTubeSentinelMonitor_{dir_hash}"


def _pid_is_alive_python(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                encoding="mbcs",
                errors="ignore",
            )
            return "python" in res.stdout.lower()
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_single_instance(config: dict) -> bool:
    """获取跨平台单实例锁（Windows Kernel Mutex / Unix flock），防止重复启动。"""
    global _MUTEX_HANDLE, _LOCK_FP
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, mutex_name(config))
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            if handle:
                kernel32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
    else:
        import fcntl

        fp = open(LOCK_FILE, "w", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fp.close()
            return False
        _LOCK_FP = fp

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def is_already_running(config: dict) -> tuple[bool, int | None]:
    """检测监控进程是否正在后台运行。"""
    pid = None
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        except Exception:
            pid = None

    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, mutex_name(config))
        if handle:
            kernel32.CloseHandle(handle)
            return True, pid
        if _pid_is_alive_python(pid):
            return True, pid
        return False, None

    if _pid_is_alive_python(pid):
        return True, pid
    return False, None


def get_cookie_path(config: dict, *, required: bool) -> Path | None:
    """
    获取并校验 cookies.txt。
    - 监控会员专属视频 (required=True) 时：必须存在有效的 YouTube 登录 Cookie；
    - 仅监控公开视频 (required=False) 时：若存在有效 Cookie 则复用，不存在则免 Cookie 直连。
    """
    cookie_name = (config.get("cookies_file") or "cookies.txt").strip()
    if not cookie_name:
        if required:
            raise RuntimeError("监控会员专属视频需配置 cookies_file 并放入有效的 cookies.txt")
        return None

    cookie_path = HERE / cookie_name
    if not cookie_path.exists():
        if required:
            raise RuntimeError(
                f"未找到 {cookie_path.name}！监控会员视频需导出 YouTube 会员账号 Cookie（详见 README.md）；若只监控公开视频可将 scope 改为 \"public\""
            )
        return None

    text = cookie_path.read_text(encoding="utf-8", errors="ignore")
    has_yt_auth = any(
        token in text
        for token in ("SAPISID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO")
    )
    if not has_yt_auth:
        if required:
            raise RuntimeError(
                f"{cookie_path.name} 中未检测到有效的 YouTube 登录凭据，请确认是在登录状态下导出的"
            )
        return None
    return cookie_path


def ydl_opts(config: dict, *, require_cookies: bool = False, **extra) -> dict:
    cookie_path = get_cookie_path(config, required=require_cookies)
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
        "socket_timeout": 25,
        "retries": 3,
        "extractor_retries": 3,
    }
    if cookie_path is not None:
        opts["cookiefile"] = str(cookie_path)
    if config.get("proxy"):
        opts["proxy"] = config["proxy"]
    opts.update(extra)
    return opts


def resolve_channel_spec(
    config: dict, state: dict, raw_spec: str
) -> tuple[str, str]:
    """
    将 UC... / @handle / YouTube 频道主页 URL 解析为标准 (channel_id, detected_name)。
    解析结果自动缓存在 state['resolved_channels'] 中，避免每轮重复请求。
    """
    spec = raw_spec.strip()
    if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", spec):
        return spec, ""

    m = re.search(r"youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})", spec)
    if m:
        return m.group(1), ""

    cache: dict = state.setdefault("resolved_channels", {})
    cached = cache.get(spec)
    if isinstance(cached, dict) and str(cached.get("channel_id", "")).startswith("UC"):
        return cached["channel_id"], str(cached.get("name") or "")

    if spec.startswith("http://") or spec.startswith("https://"):
        url = spec.rstrip("/")
        if "/@" in url and url.count("/") <= 3:
            url = url + "/videos"
    elif spec.startswith("@"):
        url = f"https://www.youtube.com/{spec}/videos"
    else:
        url = f"https://www.youtube.com/@{spec}/videos"

    log(f"正在首次解析博主频道标识: {spec} -> {url}")
    with yt_dlp.YoutubeDL(ydl_opts(config, require_cookies=False, extract_flat=True, playlistend=1)) as ydl:
        info = ydl.extract_info(url, download=False)

    cid = str(info.get("channel_id") or info.get("uploader_id") or "").strip()
    if not cid.startswith("UC"):
        # 从首个视频条目回查 channel_id
        entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
        if entries and str(entries[0].get("channel_id") or "").startswith("UC"):
            cid = str(entries[0]["channel_id"])
        elif entries:
            with yt_dlp.YoutubeDL(ydl_opts(config, require_cookies=False)) as ydl2:
                vinfo = ydl2.extract_info(
                    f"https://www.youtube.com/watch?v={entries[0]['id']}", download=False
                )
            cid = str(vinfo.get("channel_id") or "").strip()

    if not cid.startswith("UC"):
        raise RuntimeError(f"无法将 '{spec}' 解析为有效的 UC 频道 ID，请直接填写 UC 开头的频道 ID")

    detected_name = str(info.get("channel") or info.get("uploader") or info.get("title") or "").strip()
    detected_name = re.sub(r"\s*-\s*Videos$", "", detected_name, flags=re.IGNORECASE)
    cache[spec] = {"channel_id": cid, "name": detected_name}
    log(f"频道解析成功: {spec} -> {cid} ({detected_name or '未命名'})")
    return cid, detected_name


def _fetch_playlist_entries(
    config: dict, playlist_id: str, *, require_cookies: bool, limit: int = 3
) -> list[tuple[str, str]]:
    url = f"https://www.youtube.com/playlist?list={playlist_id}"
    with yt_dlp.YoutubeDL(
        ydl_opts(config, require_cookies=require_cookies, extract_flat=True, playlistend=limit)
    ) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
    return [(e["id"], e.get("title") or e["id"]) for e in entries]


def fetch_recent_videos(
    config: dict, channel_id: str, scope: str = "public", limit: int = 3
) -> list[tuple[str, str, str]]:
    """
    获取频道最近几期视频 [(video_id, title, badge), ...]（最新在前）。
    - scope == 'public': 公开上传播放列表 UU...（免 Cookie）
    - scope == 'member': 会员专属播放列表 UUMO...（需会员 Cookie）
    - scope == 'both'  : 同时拉取会员视频与公开视频并去重
    """
    suffix = channel_id[2:]
    scope = (scope or "public").strip().lower()

    if scope == "member":
        items = _fetch_playlist_entries(
            config, "UUMO" + suffix, require_cookies=True, limit=limit
        )
        if not items:
            raise RuntimeError(
                f"[{channel_id}] 未获取到会员视频列表，请检查 cookies.txt 是否过期或该账号是否开通了会员"
            )
        return [(vid, title, "会员视频") for vid, title in items]

    if scope == "public":
        items = _fetch_playlist_entries(
            config, "UU" + suffix, require_cookies=False, limit=limit
        )
        if not items:
            raise RuntimeError(f"[{channel_id}] 未获取到公开视频列表，请检查频道 ID 或代理网络")
        return [(vid, title, "公开视频") for vid, title in items]

    if scope == "both":
        combined: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        try:
            member_items = _fetch_playlist_entries(
                config, "UUMO" + suffix, require_cookies=True, limit=limit
            )
            for vid, title in member_items:
                if vid not in seen:
                    combined.append((vid, title, "会员视频"))
                    seen.add(vid)
        except Exception as e:
            log(f"[{channel_id}] 拉取会员播放列表失败，继续检查公开视频: {e}")

        pub_items = _fetch_playlist_entries(
            config, "UU" + suffix, require_cookies=False, limit=limit
        )
        for vid, title in pub_items:
            if vid not in seen:
                combined.append((vid, title, "公开视频"))
                seen.add(vid)

        if not combined:
            raise RuntimeError(f"[{channel_id}] 未能获取到任何公开或会员视频")
        return combined

    raise RuntimeError(f"不支持的监控范围 scope='{scope}'（可选值: public / member / both）")


def fetch_pinned_and_author_replies(
    config: dict,
    video_id: str,
    channel_id: str,
    *,
    require_cookies: bool,
    want_replies: bool = True,
) -> tuple[dict | None, list[dict]]:
    """获取指定视频的置顶评论及博主本人在该置顶评论下的追加回复。"""
    max_comments = ["25", "3", "20", "20"] if want_replies else ["5", "5", "0", "0"]
    opts = ydl_opts(
        config,
        require_cookies=require_cookies,
        getcomments=True,
        extractor_args={
            "youtube": {
                "max_comments": max_comments,
                "comment_sort": ["top"],
            }
        },
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)

    comments = info.get("comments") or []
    pinned = next((c for c in comments if c.get("is_pinned")), None)
    if pinned is None or not want_replies:
        return pinned, []

    pinned_id = pinned.get("id")
    author_replies = [
        c
        for c in comments
        if c.get("parent") == pinned_id
        and (c.get("author_is_uploader") or (channel_id and c.get("author_id") == channel_id))
    ]
    return pinned, author_replies


def has_any_push_channel(config: dict) -> bool:
    return notifier.has_any_push_channel(config)


def push(
    config: dict,
    title: str,
    body: str,
    url: str | None = None,
    *,
    mention_all: bool = False,
) -> int:
    return notifier.push_all(config, title, body, url, mention_all=mention_all, log_fn=log)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    else:
        state = {}

    state.setdefault("known_videos_by_channel", {})
    state.setdefault("pinned_by_video", {})
    state.setdefault("resolved_channels", {})
    return state


def save_state(state: dict) -> None:
    by_ch: dict = state.get("known_videos_by_channel") or {}
    keep_videos: set[str] = set()
    for cid, vids in list(by_ch.items()):
        if isinstance(vids, list) and len(vids) > 50:
            by_ch[cid] = vids[-50:]
        keep_videos.update(by_ch.get(cid) or [])

    if "known_videos" in state and isinstance(state["known_videos"], list):
        if len(state["known_videos"]) > 50:
            state["known_videos"] = state["known_videos"][-50:]
        keep_videos.update(state["known_videos"])

    if keep_videos:
        pinned_map = state.get("pinned_by_video") or {}
        state["pinned_by_video"] = {k: v for k, v in pinned_map.items() if k in keep_videos}

    tmp_file = STATE_FILE.with_suffix(".tmp")
    tmp_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_file.replace(STATE_FILE)


def normalize_error(msg: str) -> str:
    msg = re.sub(r"0x[0-9a-fA-F]+", "0x...", msg)
    return msg.strip()[:250]


def build_new_video_body(
    config: dict,
    channel_cfg: dict,
    video_id: str,
    title: str,
    *,
    require_cookies: bool,
) -> str:
    """组装新视频通知正文；若开启 AI 总结且已填大模型 Key，则自动附加总结（失败自动兜底）。"""
    base_body = f"标题: {title}"
    if not config.get("enable_video_summary", True):
        return base_body
    ok, _ = summarizer.has_any_ai_key(config)
    if not ok:
        log(f"[{video_id}] 未配置大模型 API Key，跳过 AI 总结，直接推送新视频提醒")
        return base_body
    try:
        cookie_path = get_cookie_path(config, required=require_cookies)
        summary = summarizer.summarize_youtube_video(
            config,
            cookie_path,
            video_id,
            video_title=title,
            channel_cfg=channel_cfg,
            log_fn=log,
        )
        return f"{base_body}\n\n📝 AI 视频核心总结：\n{summary}"
    except Exception as e:
        log(f"[{video_id}] AI 视频总结生成失败，自动兜底照常推送视频通知: {e}")
        return base_body


def check_channel_once(
    config: dict, state: dict, ch_cfg: dict, *, multi_channel: bool
) -> None:
    channel_id, detected_name = resolve_channel_spec(config, state, ch_cfg["channel"])
    display_name = ch_cfg.get("name") or detected_name
    ch_prefix = f"[{display_name}] " if (display_name and multi_channel) else ""
    scope = ch_cfg.get("scope", "public")

    recent_videos = fetch_recent_videos(config, channel_id, scope=scope, limit=3)

    by_channel: dict = state.setdefault("known_videos_by_channel", {})
    # 兼容旧版单频道 state.json["known_videos"] 平滑迁移，避免升级后重推旧视频
    if channel_id not in by_channel:
        legacy_known = state.get("known_videos")
        if isinstance(legacy_known, list) and legacy_known and not multi_channel:
            by_channel[channel_id] = list(legacy_known)
        else:
            by_channel[channel_id] = []

    known_videos: list[str] = by_channel[channel_id]
    pinned_by_video: dict = state.setdefault("pinned_by_video", {})
    is_first_boot = len(known_videos) == 0

    if is_first_boot:
        latest_id, latest_title, badge = recent_videos[0]
        need_cookie = badge == "会员视频"
        log(f"首次监控频道 {display_name or channel_id}，当前最新{badge}: {latest_title} ({latest_id})")
        body = build_new_video_body(
            config, ch_cfg, latest_id, latest_title, require_cookies=need_cookie
        )
        push(
            config,
            f"🎬 {ch_prefix}新{badge}（首次启动确认）",
            body,
            f"https://www.youtube.com/watch?v={latest_id}",
            mention_all=True,
        )
        for vid, _, _ in reversed(recent_videos):
            if vid not in known_videos:
                known_videos.append(vid)
    else:
        new_items = [
            (vid, title, badge)
            for vid, title, badge in reversed(recent_videos)
            if vid not in known_videos
        ]
        for vid, title, badge in new_items:
            need_cookie = badge == "会员视频"
            log(f"发现新{badge}: {title} ({vid})")
            body = build_new_video_body(
                config, ch_cfg, vid, title, require_cookies=need_cookie
            )
            push(
                config,
                f"🎬 {ch_prefix}博主发布了新{badge}",
                body,
                f"https://www.youtube.com/watch?v={vid}",
                mention_all=True,
            )
            known_videos.append(vid)

    # 同步维护旧字段以便向下兼容
    if not multi_channel:
        state["known_videos"] = list(known_videos)

    check_count = max(0, int(ch_cfg.get("check_pinned_videos", 1)))
    want_replies = bool(ch_cfg.get("monitor_pinned_replies", True))

    for vid, title, badge in recent_videos[:check_count]:
        need_cookie = badge == "会员视频"
        pinned, author_replies = fetch_pinned_and_author_replies(
            config,
            vid,
            channel_id,
            require_cookies=need_cookie,
            want_replies=want_replies,
        )
        prev_record = pinned_by_video.get(vid)

        if pinned is None:
            log(f"[{vid}] 《{title[:25]}》暂无置顶评论")
            continue

        cid = pinned.get("id", "")
        ctext = (pinned.get("text") or "").strip()
        author = pinned.get("author") or display_name or "博主"
        comment_url = f"https://www.youtube.com/watch?v={vid}&lc={cid}"

        if prev_record is None or prev_record.get("comment_id") != cid or prev_record.get("text") != ctext:
            action = "置顶评论已更新" if prev_record else "新置顶评论"
            log(f"[{vid}] {action}: {ctext[:60]}")
            push(
                config,
                f"📌 {ch_prefix}{action}｜{title[:28]}",
                f"{author}:\n{ctext}",
                comment_url,
                mention_all=True,
            )
            prev_replies = (
                prev_record.get("author_replies", {})
                if (prev_record and prev_record.get("comment_id") == cid)
                else {}
            )
            prev_record = {
                "comment_id": cid,
                "text": ctext,
                "author_replies": prev_replies,
            }
            pinned_by_video[vid] = prev_record
        else:
            log(f"[{vid}] 置顶评论无变化")

        known_replies: dict = prev_record.setdefault("author_replies", {})
        for rep in author_replies:
            rid = rep.get("id", "")
            rtext = (rep.get("text") or "").strip()
            if not rid or not rtext:
                continue
            if is_first_boot:
                known_replies[rid] = rtext
                continue
            if known_replies.get(rid) != rtext:
                is_edit = rid in known_replies
                rep_action = "博主修改了置顶下回复" if is_edit else "博主在置顶评论下追加回复"
                log(f"[{vid}] {rep_action}: {rtext[:60]}")
                push(
                    config,
                    f"💬 {ch_prefix}{rep_action}｜{title[:24]}",
                    f"{rep.get('author') or author}:\n{rtext}",
                    f"https://www.youtube.com/watch?v={vid}&lc={rid}",
                    mention_all=True,
                )
                known_replies[rid] = rtext


def check_once(config: dict, state: dict) -> None:
    channels = normalize_channels_config(config)
    if not channels:
        raise RuntimeError("未配置任何要监控的 YouTube 频道！请在 config.json 的 channels 中添加博主。")

    multi = len(channels) > 1
    errors: list[str] = []
    for ch_cfg in channels:
        try:
            check_channel_once(config, state, ch_cfg, multi_channel=multi)
        except Exception as e:
            if not multi:
                raise
            err_msg = f"[{ch_cfg['channel']}] {e}"
            log(f"频道检查出错: {err_msg}")
            errors.append(err_msg)

    if errors and len(errors) == len(channels):
        raise RuntimeError("; ".join(errors))


def run_test_push() -> int:
    ensure_config_file()
    config = load_config()
    if not has_any_push_channel(config):
        log("❌ 尚未配置任何推送渠道！请先打开 config.json 配置企业微信 / 钉钉 / 飞书 / Telegram / Bark / ntfy 等任一渠道。")
        return 1
    log("正在向所有已配置渠道发送测试消息...")
    sent = push(
        config,
        "✅ YouTube 监控推送测试成功",
        "如果你在手机或群聊中看到这条消息，说明实时推送通道已完全打通！",
        "https://www.youtube.com",
        mention_all=False,
    )
    if sent > 0:
        log(f"✅ 测试消息发送成功（共送达 {sent} 个推送目标）！")
        return 0
    log("❌ 测试消息发送失败，请检查 config.json 中的推送地址或密钥是否正确。")
    return 1


def run_status() -> int:
    ensure_config_file()
    config = load_config()
    running, pid = is_already_running(config)
    channels = normalize_channels_config(config)
    needs_cookie = any(ch.get("scope") in ("member", "both") for ch in channels)
    cookie_file = HERE / (config.get("cookies_file") or "cookies.txt")
    _, ai_desc = summarizer.has_any_ai_key(config)

    print("========================================")
    if running:
        print(f"当前运行状态: 🟢 正在后台运行中 (PID: {pid or '未知'})")
    else:
        print("当前运行状态: ⚪ 未运行")
    print(f"监控频道数量: {len(channels)} 个 ({', '.join(c['channel'] for c in channels) or '未配置'})")
    print(f"推送配置状态: {'✅ 已配置' if has_any_push_channel(config) else '⚠️ 未配置任何推送渠道'}")
    if cookie_file.exists():
        cookie_desc = f"✅ 已就绪 ({cookie_file.name})"
    elif needs_cookie:
        cookie_desc = f"⚠️ 未找到 {cookie_file.name}（会员视频监控必需）"
    else:
        cookie_desc = "⚪ 免 Cookie 模式（仅公开视频）"
    print(f"Cookie 状态 : {cookie_desc}")
    print(f"AI 视频总结 : {ai_desc}")
    print("========================================")
    if LOG_FILE.exists():
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        print("最近 15 条运行日志:")
        for line in lines[-15:]:
            print("  " + line)
    else:
        print("暂无运行日志 (monitor.log 尚未生成)")
    return 0


def run_once_test() -> int:
    ensure_config_file()
    config = load_config()
    if not has_any_push_channel(config):
        log("⚠️ 提示：config.json 中尚未配置推送渠道，本次仅测试 YouTube 抓取，不发送手机推送。")
    state = load_state()
    log("开始执行单次 YouTube 视频与置顶评论抓取测试...")
    check_once(config, state)
    save_state(state)
    log("✅ 单次抓取测试完成！")
    return 0


def run_test_summary(push_to_group: bool = False) -> int:
    ensure_config_file()
    config = load_config()
    ok, reason = summarizer.has_any_ai_key(config)
    if not ok:
        log(f"❌ 无法测试 AI 总结：{reason}")
        return 1

    channels = normalize_channels_config(config)
    if not channels:
        log("❌ 尚未在 config.json 中配置任何 YouTube 频道。")
        return 1

    state = load_state()
    ch_cfg = channels[0]
    channel_id, detected_name = resolve_channel_spec(config, state, ch_cfg["channel"])
    save_state(state)

    scope = ch_cfg.get("scope", "public")
    log(f"正在获取频道 {ch_cfg.get('name') or detected_name or channel_id} 的最新一期视频...")
    latest_id, latest_title, badge = fetch_recent_videos(config, channel_id, scope=scope, limit=1)[0]
    log(f"最新{badge}: {latest_title} ({latest_id})")

    cookie_path = get_cookie_path(config, required=(badge == "会员视频"))
    summary = summarizer.summarize_youtube_video(
        config,
        cookie_path,
        latest_id,
        video_title=latest_title,
        channel_cfg=ch_cfg,
        log_fn=log,
    )
    print("\n================ AI 视频总结预览 ================")
    print(f"标题: {latest_title}\n")
    print(summary)
    print("=================================================\n")
    if push_to_group:
        if not has_any_push_channel(config):
            log("⚠️ 未配置推送渠道，跳过推送。")
            return 0
        sent = push(
            config,
            f"📝 最新{badge} AI 总结（测试）",
            f"标题: {latest_title}\n\n📝 AI 视频核心总结：\n{summary}",
            f"https://www.youtube.com/watch?v={latest_id}",
            mention_all=False,
        )
        log(f"✅ 已将总结推送至通知渠道（未 @所有人，共送达 {sent} 个目标）。")
    return 0


def main() -> int:
    global CONFIG_FILE
    parser = argparse.ArgumentParser(
        description="通用 YouTube 视频更新、置顶评论监控与 AI 总结推送工具"
    )
    parser.add_argument("--config", type=str, default="", help="指定自定义 config.json 路径")
    parser.add_argument("--test-push", action="store_true", help="发送一条测试推送")
    parser.add_argument("--test-summary", action="store_true", help="提取最新一期视频测试 AI 总结")
    parser.add_argument("--push", action="store_true", help="配合 --test-summary 将测试总结发送到推送渠道（不 @所有人）")
    parser.add_argument("--once", action="store_true", help="仅执行一次检查并退出")
    parser.add_argument("--status", action="store_true", help="查看运行状态与最新日志")
    args = parser.parse_args()

    if args.config:
        CONFIG_FILE = Path(args.config).resolve()

    if args.test_push:
        return run_test_push()
    if args.test_summary:
        return run_test_summary(push_to_group=args.push)
    if args.status:
        return run_status()
    if args.once:
        return run_once_test()

    disable_windows_quick_edit()
    ensure_config_file()
    config = load_config()
    if not acquire_single_instance(config):
        log("⚠️ 监控程序已经在后台运行中，无需重复启动！（如需重启请先运行停止命令）")
        return 0

    log("🚀 YouTube 视频更新与置顶评论监控已启动")
    if not has_any_push_channel(config):
        log("⚠️ 警告：config.json 中尚未填写任何推送渠道，请配置后保存（支持热更新）！")

    state = load_state()
    while True:
        try:
            config = load_config()
        except Exception as cfg_err:
            log(f"读取 config.json 失败，继续沿用上一轮配置: {cfg_err}")
        threshold = max(1, int(config.get("error_notify_threshold", 12)))
        notify_errors = bool(config.get("notify_errors", False))
        try:
            check_once(config, state)
            prev_errors = int(state.get("consecutive_errors", 0))
            if prev_errors > 0:
                log(f"监控连接已恢复正常（此前连续失败 {prev_errors} 次）")
            if notify_errors and state.get("error_notified"):
                push(
                    config,
                    "✅ YouTube 监控已恢复正常",
                    "网络连接与视频置顶检查已恢复。",
                    mention_all=False,
                )
            state["consecutive_errors"] = 0
            state["error_notified"] = False
            state.pop("last_error_norm", None)
        except Exception as e:
            raw_msg = str(e)
            norm_msg = normalize_error(raw_msg)
            err_count = int(state.get("consecutive_errors", 0)) + 1
            state["consecutive_errors"] = err_count
            log(f"检查出错 (连续第 {err_count} 次): {raw_msg}")

            if notify_errors:
                is_cookie_missing = "未找到" in raw_msg or "未检测到有效的 YouTube 登录凭据" in raw_msg
                if (is_cookie_missing or err_count >= threshold) and not state.get("error_notified"):
                    push(
                        config,
                        "⚠️ YouTube 监控异常提醒",
                        f"已连续失败 {err_count} 次，可能是 cookies.txt 过期或代理网络断开：\n{raw_msg[:300]}",
                        mention_all=False,
                    )
                    state["error_notified"] = True
                    state["last_error_norm"] = norm_msg

        save_state(state)
        base_interval = max(45, int(config.get("interval_seconds", 600)))
        sleep_seconds = base_interval * random.uniform(0.92, 1.08)
        time.sleep(sleep_seconds)


if __name__ == "__main__":
    sys.exit(main())
