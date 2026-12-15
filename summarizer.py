"""通用 YouTube 视频 AI 总结模块：支持内置字幕秒提 + 轻量音轨兜底，兼容 Google Gemini 与 OpenAI 兼容接口（DeepSeek / 硅基流动 / 通义千问 / OpenAI / Ollama）。"""
from __future__ import annotations

import base64
import json
import re
import shutil
import tempfile
import time
import urllib.parse
from pathlib import Path

import requests
import yt_dlp

COMMON_FORMAT_RULES = (
    "输出格式要求：\n"
    "1. 纯文本排版（即时通讯文本消息不支持 Markdown 渲染，请勿使用 **加粗**、### 标题或 Markdown 表格，统一使用【板块标题】和 • 列表符）。\n"
    "2. 直接输出核心干货，不要客套寒暄；篇幅控制在 300~650 字左右。\n"
    "3. 忠于原视频内容，准确保留视频中提到的具体数字、专有名词与关键时间点（如 [03:20]），严禁编造未提及的信息。"
)

SUMMARY_PRESETS: dict[str, str] = {
    "general": (
        "你是一位专业高效的视频内容总结助手。请根据以下 YouTube 视频的标题与内容，提炼一份结构清晰、重点突出的中文总结，方便读者在手机上快速掌握全片精华。\n\n"
        f"{COMMON_FORMAT_RULES}\n"
        "4. 请按以下结构组织（视频未涉及的板块可省略）：\n"
        "【核心主旨】一句话概括本期视频讨论的核心话题与最终结论。\n"
        "【关键要点】按逻辑顺序列出 3~6 条核心干货、关键论据或重要数据（附上对应时间戳如 [04:15]）。\n"
        "【总结与建议】博主给出的行动建议、启发或后续看点。"
    ),
    "finance": (
        "你是一位专业的金融市场与加密货币投研助手。请根据以下 YouTube 视频的标题与内容，提炼一份结构清晰、重点突出的中文投研总结，方便群成员在手机上快速阅读。\n\n"
        f"{COMMON_FORMAT_RULES}\n"
        "4. 请按以下结构组织（视频未提及的板块可省略）：\n"
        "【核心结论】一句话概括本期对大盘指数（如美股纳指/标普等）及 BTC/核心资产的整体多空判断。\n"
        "【大盘与核心资产点位】列出关键支撑位、压力位、变盘条件或时间窗口（附上关键时间点如 [03:20]）。\n"
        "【重点标的梳理】逐条列出视频分析的具体个股或代币的多空观点、买入/止盈/止损区间或关键价位。\n"
        "【策略与风险提示】博主强调的仓位管理、操作纪律或风险事件。"
    ),
    "tech": (
        "你是一位资深的科技数码与技术分析助手。请根据以下 YouTube 视频的标题与内容，提炼一份结构清晰、重点突出的中文技术/评测总结。\n\n"
        f"{COMMON_FORMAT_RULES}\n"
        "4. 请按以下结构组织（视频未涉及的板块可省略）：\n"
        "【核心看点】一句话概括本期视频评测的产品、模型或技术方案的核心定位与整体评价。\n"
        "【亮点与实测表现】关键规格参数、实测数据对比、核心原理或架构亮点（附上对应时间戳如 [05:10]）。\n"
        "【优缺点梳理】客观列出博主指出的主要优势与短板不足。\n"
        "【选购与实践建议】适合人群、版本选择或工程落地建议。"
    ),
}

SUBTITLE_LANG_PRIORITY = (
    "zh-Hans",
    "zh-CN",
    "zh",
    "zh-SG",
    "zh-Hant",
    "zh-TW",
    "zh-HK",
    "en",
    "en-US",
)

DOMESTIC_LLM_DOMAINS = (
    "127.0.0.1",
    "localhost",
    ".cn",
    "deepseek.com",
    "aliyuncs.com",
    "volces.com",
    "bigmodel.cn",
    "baidubce.com",
    "moonshot.cn",
    "minimax.chat",
)


def has_any_ai_key(config: dict) -> tuple[bool, str]:
    """返回 (是否已配置任意可用的大模型接口, 描述文本)。"""
    if not config.get("enable_video_summary", True):
        return False, "⚪ 已关闭"
    provider = (config.get("ai_provider") or "auto").strip().lower()
    has_gemini = bool((config.get("gemini_api_key") or "").strip())
    has_openai = bool((config.get("openai_api_key") or "").strip())
    base_url = (config.get("openai_base_url") or "").strip().lower()
    is_local_ollama = "127.0.0.1" in base_url or "localhost" in base_url

    if provider == "gemini":
        if has_gemini:
            return True, f"✅ Gemini ({config.get('gemini_model', 'gemini-3.8-flash')})"
        return False, "⚠️ 未填写 gemini_api_key"
    if provider == "openai":
        if has_openai or is_local_ollama:
            return True, f"✅ OpenAI兼容 ({config.get('openai_model', 'deepseek-chat')})"
        return False, "⚠️ 未填写 openai_api_key"

    # auto 模式
    if has_gemini:
        return True, f"✅ Gemini ({config.get('gemini_model', 'gemini-3.8-flash')})"
    if has_openai:
        return True, f"✅ OpenAI兼容 ({config.get('openai_model', 'deepseek-chat')})"
    return False, "⚪ 待配置 API Key（支持 Gemini / DeepSeek / OpenAI 等）"


def resolve_summary_prompt(config: dict, channel_cfg: dict | None = None) -> str:
    """按 频道自定义 prompt -> 全局自定义 prompt -> 频道 preset -> 全局 preset 优先级解析提示词。"""
    if channel_cfg:
        ch_prompt = (channel_cfg.get("summary_prompt") or "").strip()
        if ch_prompt:
            return ch_prompt
    global_prompt = (config.get("summary_prompt") or "").strip()
    if global_prompt:
        return global_prompt
    preset_key = (
        (channel_cfg or {}).get("summary_preset")
        or config.get("summary_preset")
        or "general"
    ).strip().lower()
    return SUMMARY_PRESETS.get(preset_key, SUMMARY_PRESETS["general"])


def _proxy_dict(config: dict) -> dict | None:
    proxy = (config.get("proxy") or "").strip()
    return {"http": proxy, "https": proxy} if proxy else None


def _format_mmss(ms: int) -> str:
    total_sec = max(0, int(ms // 1000))
    minutes, seconds = divmod(total_sec, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def parse_json3_subtitles(raw_text: str) -> str:
    """解析 YouTube json3 字幕，合并去重相邻重复句并每隔约 20 秒附带一次时间戳。"""
    data = json.loads(raw_text)
    events = data.get("events") or []
    lines: list[str] = []
    last_line = ""
    last_ts_ms = -30000

    for ev in events:
        segs = ev.get("segs")
        if not segs:
            continue
        text = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        if not text or text == last_line:
            continue
        last_line = text
        start_ms = int(ev.get("tStartMs") or 0)
        if start_ms - last_ts_ms >= 20000:
            lines.append(f"[{_format_mmss(start_ms)}] {text}")
            last_ts_ms = start_ms
        else:
            lines.append(text)

    return "\n".join(lines).strip()


def parse_vtt_or_srt(raw_text: str) -> str:
    """解析 VTT/SRT 文本字幕作为 json3 不可用时的兜底。"""
    lines: list[str] = []
    last_line = ""
    for raw_line in raw_text.splitlines():
        s = raw_line.strip()
        if not s or s.startswith("WEBVTT") or s.isdigit() or "-->" in s:
            continue
        s = re.sub(r"<[^>]+>", "", s).strip()
        if s and s != last_line:
            lines.append(s)
            last_line = s
    return "\n".join(lines).strip()


def _pick_best_subtitle_track(subs_dict: dict) -> list[dict] | None:
    if not subs_dict:
        return None
    for key in subs_dict:
        if key.endswith("-orig") and subs_dict[key]:
            return subs_dict[key]
    for lang in SUBTITLE_LANG_PRIORITY:
        if subs_dict.get(lang):
            return subs_dict[lang]
    for prefix in ("zh", "en"):
        for key, tracks in subs_dict.items():
            if key.lower().startswith(prefix) and tracks:
                return tracks
    for tracks in subs_dict.values():
        if tracks:
            return tracks
    return None


def extract_video_transcript(
    config: dict, cookie_path: Path | None, video_id: str, log_fn=print
) -> tuple[str | None, dict]:
    """
    优先直接提取 YouTube 字幕（秒级完成，公开视频无需 Cookie）。
    若刚发布的视频暂未刷出字幕，返回 (None, info) 供后续兜底处理。
    """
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

    url = f"https://www.youtube.com/watch?v={video_id}"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    tracks = _pick_best_subtitle_track(info.get("subtitles") or {})
    source_label = "内置字幕"
    if not tracks:
        tracks = _pick_best_subtitle_track(info.get("automatic_captions") or {})
        source_label = "自动生成字幕"

    if not tracks:
        return None, info

    chosen = next((t for t in tracks if t.get("ext") == "json3"), None)
    if chosen is None:
        chosen = next((t for t in tracks if t.get("ext") in ("vtt", "srt")), tracks[0])

    sub_url = chosen.get("url")
    if not sub_url:
        return None, info

    resp = requests.get(sub_url, proxies=_proxy_dict(config), timeout=25)
    resp.raise_for_status()

    ext = chosen.get("ext", "")
    transcript = (
        parse_json3_subtitles(resp.text) if ext == "json3" else parse_vtt_or_srt(resp.text)
    )
    if len(transcript) < 20:
        return None, info

    log_fn(f"[{video_id}] 已提取{source_label}（共 {len(transcript)} 字）")
    return transcript, info


def download_audio_for_gemini(
    config: dict, cookie_path: Path | None, video_id: str, temp_dir: Path, log_fn=print
) -> tuple[Path, str] | None:
    """当视频没有字幕时，尝试下载最小体积音轨供 Gemini 原生听音总结。"""
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "format": "worstaudio[ext=m4a]/bestaudio[ext=m4a][abr<=96]/worstaudio/worst[filesize<40M]",
        "outtmpl": str(temp_dir / f"{video_id}.%(ext)s"),
        "socket_timeout": 30,
        "retries": 2,
    }
    if cookie_path is not None:
        opts["cookiefile"] = str(cookie_path)
    if config.get("proxy"):
        opts["proxy"] = config["proxy"]
    if shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}
        opts["remote_components"] = {"ejs:github"}

    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as e:
        log_fn(f"[{video_id}] 音轨兜底下载未成功: {e}")
        return None

    files = list(temp_dir.glob(f"{video_id}.*"))
    if not files:
        return None
    audio_path = files[0]
    mime_map = {
        ".m4a": "audio/mp4",
        ".mp4": "video/mp4",
        ".webm": "audio/webm",
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".wav": "audio/wav",
    }
    mime_type = mime_map.get(audio_path.suffix.lower(), "audio/mp4")
    size_mb = audio_path.stat().st_size / (1024 * 1024)
    log_fn(f"[{video_id}] 已下载音轨用于语音总结 ({audio_path.name}, {size_mb:.1f} MB)")
    return audio_path, mime_type


def _upload_file_to_gemini(
    api_key: str, file_path: Path, mime_type: str, proxies: dict | None
) -> tuple[str, str]:
    num_bytes = file_path.stat().st_size
    init_url = f"https://generativelanguage.googleapis.com/upload/v1beta/files?key={api_key}"
    headers = {
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(num_bytes),
        "X-Goog-Upload-Header-Content-Type": mime_type,
        "Content-Type": "application/json",
    }
    resp = requests.post(
        init_url,
        headers=headers,
        json={"file": {"display_name": file_path.name}},
        proxies=proxies,
        timeout=30,
    )
    _check_gemini_http_error(resp)
    upload_url = resp.headers.get("X-Goog-Upload-URL") or resp.headers.get("x-goog-upload-url")
    if not upload_url:
        raise RuntimeError("Gemini Files API 未返回上传地址 X-Goog-Upload-URL")

    with file_path.open("rb") as f:
        up_resp = requests.post(
            upload_url,
            headers={
                "Content-Length": str(num_bytes),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            data=f,
            proxies=proxies,
            timeout=120,
        )
    _check_gemini_http_error(up_resp)
    file_obj = up_resp.json().get("file") or {}
    file_name = file_obj.get("name", "")
    file_uri = file_obj.get("uri", "")
    state = file_obj.get("state", "ACTIVE")

    for _ in range(20):
        if state == "ACTIVE":
            break
        if state == "FAILED":
            raise RuntimeError("Gemini 云端音频文件处理失败")
        time.sleep(1.5)
        st_resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/{file_name}?key={api_key}",
            proxies=proxies,
            timeout=20,
        )
        _check_gemini_http_error(st_resp)
        state = st_resp.json().get("state", "ACTIVE")

    return file_name, file_uri


def _delete_gemini_file(api_key: str, file_name: str, proxies: dict | None) -> None:
    if not file_name:
        return
    try:
        requests.delete(
            f"https://generativelanguage.googleapis.com/v1beta/{file_name}?key={api_key}",
            proxies=proxies,
            timeout=15,
        )
    except Exception:
        pass


def _check_gemini_http_error(resp: requests.Response) -> None:
    if resp.status_code < 400:
        return
    detail = resp.text[:400]
    if "User location is not supported" in detail:
        raise RuntimeError(
            "当前代理节点所在地区不支持 Gemini API（如香港节点会被限制），"
            "请切换到美国/新加坡/日本/台湾节点，或改用 DeepSeek 等国内模型"
        )
    if resp.status_code in (400, 401, 403) and (
        "API_KEY_INVALID" in detail or "API key not valid" in detail
    ):
        raise RuntimeError("Gemini API Key 无效，请检查 config.json 中的 gemini_api_key")
    raise RuntimeError(f"Gemini API 请求失败 (HTTP {resp.status_code}): {detail}")


def _clean_markdown_artifacts(text: str) -> str:
    """清理模型可能残留的 Markdown 星号或标题井号，使纯文本推送阅读更清爽。"""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"^#{1,4}\s*", "", text, flags=re.MULTILINE)
    return text.strip()


def _generate_with_gemini(
    api_key: str,
    primary_model: str,
    parts: list[dict],
    proxies: dict | None,
    log_fn=print,
) -> str:
    models_to_try: list[str] = []
    for m in (primary_model, "gemini-3.8-flash", "gemini-3-flash-preview"):
        m = (m or "").strip()
        if m and m not in models_to_try:
            models_to_try.append(m)

    is_aq_key = api_key.startswith("AQ.")
    backends = (
        ["vertex_express", "ai_studio"] if is_aq_key else ["ai_studio", "vertex_express"]
    )

    last_err: Exception | None = None
    for model_name in models_to_try:
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 8192,
            },
        }
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        for b_idx, backend in enumerate(backends):
            if backend == "vertex_express":
                endpoint = (
                    f"https://aiplatform.googleapis.com/v1/publishers/google/models/"
                    f"{model_name}:generateContent"
                )
            else:
                endpoint = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent"
                )
            try:
                resp = requests.post(
                    endpoint, headers=headers, json=payload, proxies=proxies, timeout=90
                )
                if resp.status_code in (400, 401, 403) and b_idx == 0:
                    continue
                if resp.status_code == 404:
                    suggested = re.search(r"models/([a-zA-Z0-9._-]+)", resp.text)
                    if suggested:
                        new_m = suggested.group(1)
                        if new_m not in models_to_try:
                            log_fn(f"检测到官方推荐新模型 {new_m}，自动切换重试...")
                            models_to_try.append(new_m)
                if resp.status_code in (404, 429, 503) and model_name != models_to_try[-1]:
                    log_fn(f"Gemini 模型 {model_name} 返回 HTTP {resp.status_code}，自动切换备用模型重试...")
                    break
                _check_gemini_http_error(resp)
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(
                        f"Gemini 未返回有效内容: {json.dumps(data, ensure_ascii=False)[:300]}"
                    )
                out_parts = (candidates[0].get("content") or {}).get("parts") or []
                summary = "".join(
                    p.get("text", "") for p in out_parts if not p.get("thought")
                ).strip()
                if not summary:
                    raise RuntimeError("Gemini 返回总结文本为空")
                return _clean_markdown_artifacts(summary)
            except Exception as e:
                last_err = e
                err_str = str(e)
                if "所在地区不支持" in err_str or "API Key 无效" in err_str:
                    raise
                if b_idx == 0:
                    continue
                if model_name != models_to_try[-1]:
                    log_fn(f"模型 {model_name} 调用异常 ({e})，尝试下一个备用模型...")
                    break
                raise

    raise RuntimeError(f"Gemini 总结失败: {last_err}")


def _is_domestic_or_local_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith(d) for d in DOMESTIC_LLM_DOMAINS)


def _generate_with_openai_compatible(
    config: dict, prompt_text: str, log_fn=print
) -> str:
    """调用任意 OpenAI 兼容接口（DeepSeek / 硅基流动 / 通义千问 / OpenAI / Ollama 等）。"""
    base_url = (config.get("openai_base_url") or "https://api.deepseek.com/v1").strip().rstrip("/")
    api_key = (config.get("openai_api_key") or "").strip()
    model_name = (config.get("openai_model") or "deepseek-chat").strip()

    if not api_key and not _is_domestic_or_local_url(base_url):
        raise RuntimeError("尚未在 config.json 中填写 openai_api_key")

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt_text}],
        "temperature": 0.2,
    }

    log_fn(f"正在调用 OpenAI 兼容接口 ({model_name}) 生成要点总结...")
    if _is_domestic_or_local_url(endpoint):
        session = requests.Session()
        session.trust_env = False
        try:
            resp = session.post(endpoint, headers=headers, json=payload, timeout=90)
        except requests.RequestException:
            resp = requests.post(
                endpoint, headers=headers, json=payload, proxies=_proxy_dict(config), timeout=90
            )
    else:
        resp = requests.post(
            endpoint, headers=headers, json=payload, proxies=_proxy_dict(config), timeout=90
        )

    if resp.status_code >= 400:
        raise RuntimeError(f"OpenAI 兼容接口请求失败 (HTTP {resp.status_code}): {resp.text[:350]}")

    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"大模型未返回 choices: {json.dumps(data, ensure_ascii=False)[:300]}")
    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    # 剥离部分推理模型可能附带的 <think>...</think> 标签
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    if not content:
        raise RuntimeError("大模型返回总结内容为空")
    return _clean_markdown_artifacts(content)


def summarize_youtube_video(
    config: dict,
    cookie_path: Path | None,
    video_id: str,
    video_title: str = "",
    channel_cfg: dict | None = None,
    log_fn=print,
) -> str:
    """
    提取指定 YouTube 视频的字幕（或轻量音轨）并生成中文总结。
    支持 Google Gemini 与 OpenAI 兼容接口，支持按频道选择总结行业预设。
    """
    ok, reason = has_any_ai_key(config)
    if not ok:
        raise RuntimeError(reason)

    provider = (config.get("ai_provider") or "auto").strip().lower()
    gemini_key = (config.get("gemini_api_key") or "").strip()
    openai_key = (config.get("openai_api_key") or "").strip()
    gemini_model = (config.get("gemini_model") or "gemini-3.8-flash").strip()
    custom_prompt = resolve_summary_prompt(config, channel_cfg)
    proxies = _proxy_dict(config)

    transcript, info = extract_video_transcript(config, cookie_path, video_id, log_fn=log_fn)
    if transcript is None:
        log_fn(f"[{video_id}] 首次未检出字幕，等待 8 秒重试获取字幕...")
        time.sleep(8)
        transcript, info = extract_video_transcript(config, cookie_path, video_id, log_fn=log_fn)

    real_title = video_title or info.get("title") or video_id
    duration_sec = int(info.get("duration") or 0)
    duration_str = _format_mmss(duration_sec * 1000) if duration_sec else "未知"
    description = (info.get("description") or "").strip()[:800]

    header_context = (
        f"{custom_prompt}\n\n"
        f"视频标题：{real_title}\n"
        f"视频时长：{duration_str}\n"
    )
    if description:
        header_context += f"视频简介：{description}\n"

    use_gemini = (provider == "gemini") or (provider == "auto" and bool(gemini_key))

    # 路径 1：字幕总结（最快最稳，Gemini 与 OpenAI 兼容模型均可处理）
    if transcript:
        full_prompt = f"{header_context}\n以下是带时间轴的视频完整字幕：\n{transcript[:120000]}"
        if use_gemini:
            log_fn(f"[{video_id}] 正在调用 Gemini ({gemini_model}) 生成字幕要点总结...")
            try:
                return _generate_with_gemini(
                    gemini_key, gemini_model, [{"text": full_prompt}], proxies, log_fn=log_fn
                )
            except Exception as gem_err:
                if provider == "auto" and openai_key:
                    log_fn(f"[{video_id}] Gemini 调用失败 ({gem_err})，自动回退至 OpenAI 兼容接口...")
                    return _generate_with_openai_compatible(config, full_prompt, log_fn=log_fn)
                raise
        return _generate_with_openai_compatible(config, full_prompt, log_fn=log_fn)

    # 路径 2：无字幕时，若配置了 Gemini，则下载轻量音轨交由 Gemini 原生多模态听音总结
    if not gemini_key:
        # 若仅有文本大模型且无字幕，回退用标题+详细简介做简要提炼（若简介足够长）
        if len(description) >= 80:
            log_fn(f"[{video_id}] 该视频暂无字幕，基于视频简介生成概要...")
            return _generate_with_openai_compatible(
                config, f"{header_context}\n（注：该视频暂无字幕，请基于以上标题与简介提炼核心要点）", log_fn=log_fn
            )
        raise RuntimeError("该视频暂无字幕，且未配置支持原生听音的 Gemini API Key")

    log_fn(f"[{video_id}] 该视频暂无字幕，尝试下载轻量音轨交由 Gemini 听音总结...")
    with tempfile.TemporaryDirectory(prefix="yt_gemini_") as tmp_dir_str:
        audio_res = download_audio_for_gemini(
            config, cookie_path, video_id, Path(tmp_dir_str), log_fn=log_fn
        )
        if audio_res is None:
            raise RuntimeError("该视频暂无字幕且无法提取音轨（可运行 pip install -U yt-dlp 更新提取器）")

        audio_path, mime_type = audio_res
        if gemini_key.startswith("AQ."):
            b64_audio = base64.b64encode(audio_path.read_bytes()).decode("ascii")
            parts = [
                {"inlineData": {"mimeType": mime_type, "data": b64_audio}},
                {"text": f"{header_context}\n请仔细聆听这段视频音频，按上述要求输出中文总结："},
            ]
            log_fn(f"[{video_id}] 正在调用 Gemini ({gemini_model}) 听音生成总结...")
            return _generate_with_gemini(
                gemini_key, gemini_model, parts, proxies, log_fn=log_fn
            )

        gemini_file_name = ""
        try:
            gemini_file_name, file_uri = _upload_file_to_gemini(
                gemini_key, audio_path, mime_type, proxies
            )
            parts = [
                {"file_data": {"mime_type": mime_type, "file_uri": file_uri}},
                {"text": f"{header_context}\n请仔细聆听这段视频音频，按上述要求输出中文总结："},
            ]
            log_fn(f"[{video_id}] 音轨已上传，正在调用 Gemini ({gemini_model}) 听音生成总结...")
            return _generate_with_gemini(
                gemini_key, gemini_model, parts, proxies, log_fn=log_fn
            )
        finally:
            _delete_gemini_file(gemini_key, gemini_file_name, proxies)
