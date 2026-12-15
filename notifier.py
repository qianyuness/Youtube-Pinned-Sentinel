"""多渠道消息推送模块：自动实现国内通道直连分流（免代理秒达）与海外通道代理转发。

支持渠道：
- 国内免代理直连：企业微信群机器人、钉钉群机器人（支持加签）、飞书群机器人（支持加签）、PushPlus、Server酱
- 海外及通用通道：Telegram Bot、Bark (iOS)、ntfy (Android/Desktop)、自定义 Webhook（自动兼容 Discord / Slack）
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
import urllib.parse
from datetime import datetime

import requests

PUSH_CHANNEL_FIELDS = (
    "wecom_webhooks",
    "dingtalk_webhooks",
    "feishu_webhooks",
    "pushplus_tokens",
    "serverchan_keys",
    "telegram_bots",
    "bark_keys",
    "ntfy_topics",
    "custom_webhooks",
)


def has_any_push_channel(config: dict) -> bool:
    for field in PUSH_CHANNEL_FIELDS:
        items = config.get(field) or []
        for item in items:
            if isinstance(item, str) and item.strip():
                return True
            if isinstance(item, dict) and any(str(v).strip() for v in item.values()):
                return True
    return False


def _proxy_dict(config: dict) -> dict | None:
    proxy = (config.get("proxy") or "").strip()
    return {"http": proxy, "https": proxy} if proxy else None


def _post_domestic(url: str, *, json_body: dict, config: dict, timeout: int = 15) -> requests.Response:
    """
    国内推送接口优先绕过系统代理直连（速度快，且本机代理掉线时仍能正常发出告警）；
    若直连失败（如处于需代理才能出网的企业内网），再自动回退尝试系统/配置代理。
    """
    direct_session = requests.Session()
    direct_session.trust_env = False
    try:
        return direct_session.post(url, json=json_body, timeout=timeout)
    except requests.RequestException:
        return requests.post(url, json=json_body, proxies=_proxy_dict(config), timeout=timeout)


def split_utf8_chunks(text: str, max_bytes: int = 1750) -> list[str]:
    """按 UTF-8 字节长度安全切分长文本，确保不超过企业微信等接口的 2048 字节上限。"""
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for ch in text:
        ch_bytes = len(ch.encode("utf-8"))
        if current_bytes + ch_bytes > max_bytes:
            chunks.append("".join(current))
            current = [ch]
            current_bytes = ch_bytes
        else:
            current.append(ch)
            current_bytes += ch_bytes
    if current:
        chunks.append("".join(current))
    return chunks


def normalize_wecom_url(entry: str) -> str:
    entry = entry.strip()
    if entry.startswith("http://") or entry.startswith("https://"):
        return entry
    return f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={entry}"


def normalize_dingtalk_url(item) -> str:
    if isinstance(item, str):
        url = item.strip()
        secret = ""
    elif isinstance(item, dict):
        url = str(item.get("webhook", "")).strip()
        secret = str(item.get("secret", "")).strip()
    else:
        return ""
    if not url:
        return ""
    if not url.startswith("http"):
        url = f"https://oapi.dingtalk.com/robot/send?access_token={url}"
    if secret:
        timestamp = str(round(time.time() * 1000))
        string_to_sign = f"{timestamp}\n{secret}"
        hmac_code = hmac.new(
            secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
        ).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={timestamp}&sign={sign}"
    return url


def _parse_feishu_item(item) -> tuple[str, str]:
    if isinstance(item, str):
        url = item.strip()
        secret = ""
    elif isinstance(item, dict):
        url = str(item.get("webhook", "")).strip()
        secret = str(item.get("secret", "")).strip()
    else:
        return "", ""
    if not url:
        return "", ""
    if not url.startswith("http"):
        url = f"https://open.feishu.cn/open-apis/bot/v2/hook/{url}"
    return url, secret


def _feishu_sign(secret: str) -> tuple[str, str]:
    timestamp = str(int(time.time()))
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(
        string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    sign = base64.b64encode(hmac_code).decode("utf-8")
    return timestamp, sign


def push_all(
    config: dict,
    title: str,
    body: str,
    url: str | None = None,
    *,
    mention_all: bool = False,
    log_fn=print,
) -> int:
    """向所有已配置的渠道发送通知，返回成功送达的渠道数量。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    full_lines = [title, "━━━━━━━━━━━━━━", body.strip()]
    if url:
        full_lines.append(f"\n直达链接: {url}")
    full_lines.append(f"时间: {now_str}")
    full_text = "\n".join(full_lines)

    sent_count = 0
    do_mention = bool(mention_all and config.get("wecom_mention_all", True))
    proxies = _proxy_dict(config)

    # 1. 企业微信群机器人（国内直连，支持超长文本分段 + 按需 @所有人）
    for raw_wh in config.get("wecom_webhooks") or []:
        if not isinstance(raw_wh, str) or not raw_wh.strip():
            continue
        wh_url = normalize_wecom_url(raw_wh)
        chunks = split_utf8_chunks(full_text, max_bytes=1750)
        total = len(chunks)
        try:
            for idx, chunk in enumerate(chunks, start=1):
                prefix = f"({idx}/{total}) " if total > 1 else ""
                payload = {
                    "msgtype": "text",
                    "text": {
                        "content": prefix + chunk,
                        "mentioned_list": ["@all"] if (do_mention and idx == 1) else [],
                    },
                }
                resp = _post_domestic(wh_url, json_body=payload, config=config)
                resp.raise_for_status()
                data = resp.json()
                if data.get("errcode", 0) != 0:
                    raise RuntimeError(f"errcode={data.get('errcode')} errmsg={data.get('errmsg')}")
            sent_count += 1
        except Exception as e:
            log_fn(f"企业微信推送失败: {e}")

    # 2. 钉钉群机器人（国内直连，支持加签与 @所有人）
    for item in config.get("dingtalk_webhooks") or []:
        dt_url = normalize_dingtalk_url(item)
        if not dt_url:
            continue
        try:
            payload = {
                "msgtype": "text",
                "text": {"content": full_text},
                "at": {"isAtAll": do_mention},
            }
            resp = _post_domestic(dt_url, json_body=payload, config=config)
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode", 0) != 0:
                raise RuntimeError(f"errcode={data.get('errcode')} errmsg={data.get('errmsg')}")
            sent_count += 1
        except Exception as e:
            log_fn(f"钉钉推送失败: {e}")

    # 3. 飞书 / Lark 群机器人（支持加签与 @所有人）
    for item in config.get("feishu_webhooks") or []:
        fs_url, fs_secret = _parse_feishu_item(item)
        if not fs_url:
            continue
        try:
            at_prefix = '<at user_id="all">所有人</at>\n' if do_mention else ""
            payload: dict = {
                "msg_type": "text",
                "content": {"text": at_prefix + full_text},
            }
            if fs_secret:
                ts, sign = _feishu_sign(fs_secret)
                payload["timestamp"] = ts
                payload["sign"] = sign
            if "larksuite.com" in fs_url:
                resp = requests.post(fs_url, json=payload, proxies=proxies, timeout=15)
            else:
                resp = _post_domestic(fs_url, json_body=payload, config=config)
            resp.raise_for_status()
            data = resp.json()
            if data.get("code", 0) != 0:
                raise RuntimeError(f"code={data.get('code')} msg={data.get('msg')}")
            sent_count += 1
        except Exception as e:
            log_fn(f"飞书推送失败: {e}")

    # 4. PushPlus 个人微信推送（支持单人 token 或 {"token": "...", "topic": "群组编码"}）
    for item in config.get("pushplus_tokens") or []:
        if isinstance(item, str):
            token, topic = item.strip(), ""
        elif isinstance(item, dict):
            token = str(item.get("token", "")).strip()
            topic = str(item.get("topic", "")).strip()
        else:
            continue
        if not token:
            continue
        try:
            content = body + (f"\n\n直达链接: {url}" if url else "")
            payload = {
                "token": token,
                "title": title[:80],
                "content": content,
                "template": "txt",
            }
            if topic:
                payload["topic"] = topic
            resp = _post_domestic(
                "https://www.pushplus.plus/send", json_body=payload, config=config
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code", 200) != 200:
                raise RuntimeError(f"code={data.get('code')} msg={data.get('msg')}")
            sent_count += 1
        except Exception as e:
            log_fn(f"PushPlus 推送失败: {e}")

    # 5. Server酱 个人微信推送
    for sendkey in config.get("serverchan_keys") or []:
        if not isinstance(sendkey, str) or not sendkey.strip():
            continue
        try:
            desp = body + (f"\n\n[点击打开视频/评论]({url})" if url else "")
            resp = _post_domestic(
                f"https://sctapi.ftqq.com/{sendkey.strip()}.send",
                json_body={"title": title[:32], "desp": desp},
                config=config,
            )
            resp.raise_for_status()
            sent_count += 1
        except Exception as e:
            log_fn(f"Server酱推送失败: {e}")

    # 6. Telegram Bot（走代理，自动超长分段）
    for item in config.get("telegram_bots") or []:
        if isinstance(item, str) and "|" in item:
            bot_token, chat_id = [p.strip() for p in item.split("|", 1)]
        elif isinstance(item, dict):
            bot_token = str(item.get("bot_token", "")).strip()
            chat_id = str(item.get("chat_id", "")).strip()
        else:
            continue
        if not bot_token or not chat_id:
            continue
        try:
            tg_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            for i in range(0, len(full_text), 3800):
                resp = requests.post(
                    tg_url,
                    json={
                        "chat_id": chat_id,
                        "text": full_text[i : i + 3800],
                        "disable_web_page_preview": False,
                    },
                    proxies=proxies,
                    timeout=20,
                )
                resp.raise_for_status()
            sent_count += 1
        except Exception as e:
            log_fn(f"Telegram 推送失败: {e}")

    # 7. Bark (iOS)
    for key in config.get("bark_keys") or []:
        if not isinstance(key, str) or not key.strip():
            continue
        try:
            requests.post(
                f"{config.get('bark_server', 'https://api.day.app')}/{key.strip()}",
                json={
                    "title": title,
                    "body": body,
                    "url": url,
                    "level": "timeSensitive",
                    "group": "YouTubeMonitor",
                },
                proxies=proxies,
                timeout=15,
            ).raise_for_status()
            sent_count += 1
        except Exception as e:
            log_fn(f"Bark 推送失败: {e}")

    # 8. ntfy (Android / Desktop)
    for topic in config.get("ntfy_topics") or []:
        if not isinstance(topic, str) or not topic.strip():
            continue
        try:
            requests.post(
                config.get("ntfy_server", "https://ntfy.sh"),
                json={
                    "topic": topic.strip(),
                    "title": title,
                    "message": body,
                    "click": url,
                    "priority": 5,
                },
                proxies=proxies,
                timeout=15,
            ).raise_for_status()
            sent_count += 1
        except Exception as e:
            log_fn(f"ntfy 推送失败: {e}")

    # 9. 自定义通用 Webhook（自动兼容 Discord / Slack / 标准 JSON）
    for wh in config.get("custom_webhooks") or []:
        if not isinstance(wh, str) or not wh.strip():
            continue
        wh = wh.strip()
        try:
            if "discord.com/api/webhooks" in wh or "discordapp.com/api/webhooks" in wh:
                payload = {"content": full_text[:1950]}
            elif "hooks.slack.com/" in wh:
                payload = {"text": full_text}
            else:
                payload = {
                    "title": title,
                    "body": body,
                    "text": full_text,
                    "url": url,
                    "mention_all": do_mention,
                    "timestamp": now_str,
                }
            requests.post(wh, json=payload, proxies=proxies, timeout=15).raise_for_status()
            sent_count += 1
        except Exception as e:
            log_fn(f"自定义 Webhook 推送失败: {e}")

    return sent_count
