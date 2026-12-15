"""跨平台交互式管理面板：支持快速配置博主频道、推送渠道、AI 总结密钥、后台静默启停与开机自启。"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import monitor
import summarizer

HERE = Path(__file__).resolve().parent
STARTUP_DIR = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
)
STARTUP_VBS = STARTUP_DIR / "YouTubePinnedMonitor.vbs"


def get_python_bg_executable() -> Path:
    py_exe = Path(sys.executable).resolve()
    if os.name == "nt":
        pyw = py_exe.with_name("pythonw.exe")
        if pyw.exists():
            return pyw
    return py_exe


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    return STARTUP_VBS.exists()


def enable_autostart() -> None:
    if os.name != "nt":
        print("ℹ️ Linux / macOS 请使用 systemd 或 docker compose（详见 README.md 部署章节）。")
        return
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pyw = get_python_bg_executable()
    script = HERE / "monitor.py"
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\r\n'
        "WScript.Sleep 15000\r\n"
        f'WshShell.CurrentDirectory = "{HERE}"\r\n'
        f'WshShell.Run """{pyw}"" ""{script}""", 0, False\r\n'
    )
    STARTUP_VBS.write_text(vbs_content, encoding="mbcs")
    print(f"✅ 已开启 Windows 开机自动后台启动！（启动项: {STARTUP_VBS}）")
    print("   提示：开机登录后会自动等待 15 秒（等待代理软件就绪），随后无窗口静默运行。")


def disable_autostart() -> None:
    if os.name != "nt":
        print("ℹ️ Linux / macOS 请通过 systemctl 或 docker compose 管理自启。")
        return
    if STARTUP_VBS.exists():
        STARTUP_VBS.unlink()
        print("✅ 已取消 Windows 开机自动启动。")
    else:
        print("ℹ️ 当前未开启开机自启，无需取消。")


def start_background() -> int:
    monitor.ensure_config_file()
    config = monitor.load_config()
    running, pid = monitor.is_already_running(config)
    if running:
        print(f"🟢 监控程序已经在后台运行中 (PID: {pid or '未知'})，无需重复启动。")
        return 0

    if not monitor.has_any_push_channel(config):
        print("⚠️ 警告：config.json 中尚未配置任何推送渠道，建议先配置推送再启动。")

    channels = monitor.normalize_channels_config(config)
    needs_cookie = any(ch.get("scope") in ("member", "both") for ch in channels)
    cookie_path = HERE / (config.get("cookies_file") or "cookies.txt")
    if needs_cookie and not cookie_path.exists():
        print(f"⚠️ 警告：已启用会员视频监控但未找到 {cookie_path.name}，启动后将无法拉取会员列表。")

    py_bg = get_python_bg_executable()
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        subprocess.Popen(
            [str(py_bg), str(HERE / "monitor.py")],
            cwd=str(HERE),
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
            close_fds=True,
        )
    else:
        subprocess.Popen(
            [str(py_bg), str(HERE / "monitor.py")],
            cwd=str(HERE),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

    for _ in range(15):
        time.sleep(0.3)
        running, pid = monitor.is_already_running(config)
        if running:
            print(f"🟢 已在后台静默启动成功！(PID: {pid or '未知'})")
            print(f"   运行日志保存在: {monitor.LOG_FILE}")
            return 0

    print("❌ 后台启动未成功，请查看 monitor.log 或使用前台模式 (python monitor.py) 排查。")
    return 1


def stop_background() -> int:
    monitor.ensure_config_file()
    config = monitor.load_config()
    running, pid = monitor.is_already_running(config)
    if not running:
        print("⚪ 监控程序当前未在运行。")
        return 0

    if pid is None:
        print("⚠️ 检测到监控实例锁存在，但未找到 monitor.pid，请手动结束后台 python 进程。")
        return 1

    if os.name == "nt":
        check = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="ignore",
        )
        if "python" not in check.stdout.lower():
            print(f"⚠️ PID {pid} 不是 Python 进程，跳过终止。")
            return 1
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            print(f"⚠️ 停止进程 {pid} 失败: {e}")
            return 1

    for _ in range(15):
        time.sleep(0.2)
        still_running, _ = monitor.is_already_running(config)
        if not still_running:
            try:
                monitor.PID_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            print(f"✅ 已停止后台监控进程 (PID: {pid})。")
            return 0

    print("⚠️ 停止指令已发送，请稍后刷新状态确认。")
    return 1


def _save_config(config: dict) -> None:
    monitor.CONFIG_FILE.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def configure_channel_interactive() -> None:
    config = monitor.load_config()
    channels = monitor.normalize_channels_config(config)
    print("\n--- 配置要监控的 YouTube 博主频道 ---")
    if channels:
        print("当前监控列表:")
        for i, ch in enumerate(channels, 1):
            print(f"  {i}. {ch['channel']} (范围: {ch['scope']}, 总结模板: {ch['summary_preset']})")

    spec = input("\n请输入博主 @Handle（如 @mkbhd）、频道主页链接 或 UC 开头的频道 ID（直接回车取消）:\n> ").strip()
    if not spec:
        print("已取消修改。")
        return

    print("请选择监控视频范围: [1] 仅公开视频（默认，免 Cookie）  [2] 仅会员专属视频（需 cookies.txt）  [3] 公开+会员同时监控")
    sc_in = input("输入 1/2/3（默认 1）: ").strip()
    scope = {"2": "member", "3": "both"}.get(sc_in, "public")

    print("请选择 AI 总结行业模板: [1] 通用干货总结 (general)  [2] 金融/美股/加密投研 (finance)  [3] 科技数码评测 (tech)")
    pr_in = input("输入 1/2/3（默认 1）: ").strip()
    preset = {"2": "finance", "3": "tech"}.get(pr_in, "general")

    name = input("可选备注名称（如博主昵称，直接回车自动识别）: ").strip()
    mode = "r"
    if channels:
        mode = input("要 [r] 替换现有频道列表，还是 [a] 追加到多频道监控列表？（默认 r 替换）: ").strip().lower() or "r"

    new_item = {
        "channel": spec,
        "name": name,
        "scope": scope,
        "summary_preset": preset,
        "check_pinned_videos": 1,
        "monitor_pinned_replies": True,
    }
    if mode == "a":
        channels.append(new_item)
        config["channels"] = channels
    else:
        config["channels"] = [new_item]
    config.pop("channel_id", None)
    _save_config(config)
    print("✅ 频道配置已保存到 config.json！")


def configure_push_interactive() -> None:
    config = monitor.load_config()
    print("\n--- 快速配置消息推送渠道 ---")
    print("  [1] 企业微信群机器人 Webhook（国内安卓/iOS 免代理推荐）")
    print("  [2] 钉钉群机器人 Webhook")
    print("  [3] 飞书群机器人 Webhook")
    print("  [4] PushPlus 个人微信 Token")
    print("  [5] Telegram Bot (格式: BOT_TOKEN|CHAT_ID)")
    print("  [6] Bark Key (iOS)  /  [7] ntfy Topic (Android)")
    ch = input("请选择渠道编号 (1~7，直接回车取消): ").strip()
    field_map = {
        "1": ("wecom_webhooks", "请粘贴企业微信群机器人 Webhook 地址或 key"),
        "2": ("dingtalk_webhooks", "请粘贴钉钉群机器人 Webhook 地址"),
        "3": ("feishu_webhooks", "请粘贴飞书群机器人 Webhook 地址"),
        "4": ("pushplus_tokens", "请粘贴 PushPlus Token"),
        "5": ("telegram_bots", "请输入 BOT_TOKEN|CHAT_ID"),
        "6": ("bark_keys", "请粘贴 Bark Key"),
        "7": ("ntfy_topics", "请输入 ntfy 订阅主题名"),
    }
    if ch not in field_map:
        print("已取消修改。")
        return
    field, prompt_str = field_map[ch]
    val = input(f"{prompt_str}:\n> ").strip()
    if not val:
        print("已取消修改。")
        return
    config[field] = [val]
    _save_config(config)
    print("✅ 已保存到 config.json！正在发送测试推送...")
    monitor.run_test_push()


def configure_ai_interactive() -> None:
    config = monitor.load_config()
    print("\n--- 配置新视频 AI 自动总结 ---")
    print("  [1] Google Gemini API（支持免费额度，支持字幕+原生听音频总结）")
    print("  [2] OpenAI 兼容接口（DeepSeek / 硅基流动 / 通义千问 / OpenAI / Ollama）")
    print("  [3] 关闭 AI 视频总结（仅推送视频标题与链接）")
    ch = input("请选择 (1/2/3，直接回车取消): ").strip()
    if ch == "1":
        print("免费获取地址：https://aistudio.google.com/apikey")
        val = input("请粘贴 Gemini API Key:\n> ").strip()
        if not val:
            return
        config["enable_video_summary"] = True
        config["ai_provider"] = "gemini"
        config["gemini_api_key"] = val
        _save_config(config)
        print("✅ Gemini API Key 已保存！")
    elif ch == "2":
        base_url = input("请输入 API Base URL（直接回车默认 https://api.deepseek.com/v1）:\n> ").strip()
        model_name = input("请输入模型名称（直接回车默认 deepseek-chat）:\n> ").strip()
        val = input("请粘贴 API Key（本地 Ollama 可直接回车留空）:\n> ").strip()
        config["enable_video_summary"] = True
        config["ai_provider"] = "openai"
        config["openai_base_url"] = base_url or "https://api.deepseek.com/v1"
        config["openai_model"] = model_name or "deepseek-chat"
        config["openai_api_key"] = val
        _save_config(config)
        print("✅ OpenAI 兼容模型配置已保存！")
    elif ch == "3":
        config["enable_video_summary"] = False
        _save_config(config)
        print("✅ 已关闭 AI 视频总结。")
        return
    else:
        return

    ans = input("是否现在提取最新一期视频测试生成一份 AI 总结？(y/n，默认 y): ").strip().lower()
    if ans in ("", "y", "yes"):
        test_summary_interactive()


def test_summary_interactive() -> None:
    try:
        push_ans = input("生成总结后是否顺便发送到推送渠道预览（不会 @所有人）？(y/n，默认 n 仅屏幕查看): ").strip().lower()
        monitor.run_test_summary(push_to_group=(push_ans in ("y", "yes")))
    except Exception as e:
        print(f"❌ AI 总结测试失败: {e}")


def interactive_menu() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    monitor.ensure_config_file()
    while True:
        config = monitor.load_config()
        running, pid = monitor.is_already_running(config)
        channels = monitor.normalize_channels_config(config)
        has_push = monitor.has_any_push_channel(config)
        needs_cookie = any(ch.get("scope") in ("member", "both") for ch in channels)
        cookie_ok = (HERE / (config.get("cookies_file") or "cookies.txt")).exists()
        _, ai_desc = summarizer.has_any_ai_key(config)
        autostart = is_autostart_enabled()

        ch_summary = ", ".join(f"{c['channel']}({c['scope']})" for c in channels[:3])
        if len(channels) > 3:
            ch_summary += f" 等 {len(channels)} 个"

        if cookie_ok:
            cookie_status = "✅ cookies.txt 已就绪"
        elif needs_cookie:
            cookie_status = "❌ 未找到 cookies.txt（会员视频必需）"
        else:
            cookie_status = "⚪ 免 Cookie（公开视频模式）"

        print("\n========================================================")
        print("   YouTube 视频更新 · 置顶评论监控 · AI 总结推送工具")
        print("========================================================")
        print(f"  后台监控状态 : {'🟢 运行中 (PID: ' + str(pid) + ')' if running else '⚪ 未运行'}")
        print(f"  监控博主频道 : {ch_summary or '❌ 未配置（选 0 配置）'}")
        print(f"  消息推送渠道 : {'✅ 已配置' if has_push else '❌ 未配置（选 1 配置）'}")
        print(f"  Cookie 状态  : {cookie_status}")
        print(f"  AI 视频总结  : {ai_desc}")
        if os.name == "nt":
            print(f"  开机自动启动 : {'✅ 已开启' if autostart else '⚪ 未开启'}")
        print("--------------------------------------------------------")
        print("  [1] 配置消息推送渠道（企微/钉钉/飞书/微信/Telegram/Bark/ntfy）")
        print("  [2] 发送测试推送到手机")
        print("  [3] 单次抓取测试（验证频道解析 + 视频与置顶评论抓取）")
        print("  [4] 启动后台静默监控")
        print("  [5] 停止后台静默监控")
        print("  [6] 开启 / 关闭 Windows 开机自动后台启动")
        print("  [7] 查看最近运行日志")
        print("  [8] 配置 AI 视频总结密钥（Gemini / DeepSeek / OpenAI 等）")
        print("  [9] 测试 AI 视频总结（提取最新一期视频生成总结预览）")
        print("  [c] 修改要监控的 YouTube 博主频道与监控范围")
        print("  [q] 退出面板（不影响后台运行中的监控）")
        print("========================================================")

        choice = input("请输入编号并回车: ").strip().lower()
        print()
        if choice == "1":
            configure_push_interactive()
        elif choice == "2":
            monitor.run_test_push()
        elif choice == "3":
            try:
                monitor.run_once_test()
            except Exception as e:
                print(f"❌ 单次抓取失败: {e}")
        elif choice == "4":
            start_background()
        elif choice == "5":
            stop_background()
        elif choice == "6":
            if is_autostart_enabled():
                disable_autostart()
            else:
                enable_autostart()
        elif choice == "7":
            monitor.run_status()
        elif choice == "8":
            configure_ai_interactive()
        elif choice == "9":
            test_summary_interactive()
        elif choice in ("c", "0"):
            if choice == "0" and channels:
                # 兼容习惯按 0 退出的老用户
                return 0
            configure_channel_interactive()
        elif choice == "q":
            return 0
        else:
            print("请输入面板中的对应编号（按 q 退出）。")


def main() -> int:
    parser = argparse.ArgumentParser(description="YouTube 监控管理工具")
    parser.add_argument("--start-bg", action="store_true", help="启动后台静默监控")
    parser.add_argument("--stop-bg", action="store_true", help="停止后台静默监控")
    parser.add_argument("--enable-autostart", action="store_true", help="开启开机自启")
    parser.add_argument("--disable-autostart", action="store_true", help="关闭开机自启")
    args = parser.parse_args()

    if args.start_bg:
        return start_background()
    if args.stop_bg:
        return stop_background()
    if args.enable_autostart:
        enable_autostart()
        return 0
    if args.disable_autostart:
        disable_autostart()
        return 0
    return interactive_menu()


if __name__ == "__main__":
    sys.exit(main())
