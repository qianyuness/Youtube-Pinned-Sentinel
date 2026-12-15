# YouTube Pinned & Video Sentinel 🎯

**简体中文** | [English Documentation](./README_EN.md)

一个轻量、通用的 **YouTube 视频更新 + 评论区置顶监控 + AI 自动总结** 实时推送工具。

不仅能监控普通**公开视频**（免登录、免 Cookie 开箱即用），还支持监控**频道会员专属视频**、**评论区新增/修改置顶消息**以及**博主本人在置顶评论下的追加回复**；检测到新视频时可自动提取字幕或音轨生成结构化 AI 干货总结，并通过**国内免代理直连通道**（企业微信 / 钉钉 / 飞书 / 个人微信）或海外通道（Telegram / Bark / ntfy / Discord / Slack）秒级推送到手机。

---

## ✨ 核心特性

- 🔔 **补齐官方通知盲区**：YouTube 官方推送从不提醒“评论区置顶消息”或“博主在置顶下追加更新”，本工具可精准捕获置顶新增、编辑与博主追评。
- 🔓 **公开 / 会员视频双支持**：
  - **公开视频 (`public`)**：无需登录账号、无需导出 `cookies.txt`，直接填 `@博主Handle` 即可监控。
  - **会员专属 (`member` / `both`)**：配合浏览器无痕导出的 `cookies.txt`，实时监控频道会员专属播放列表（`UUMO`）。
- 👥 **多博主并发 & `@Handle` 自动解析**：支持同时监控多个频道，直接填写 `@mkbhd`、频道主页链接或 `UC...` 频道 ID 均可自动解析并缓存。
- 🧠 **新视频 AI 结构化总结**：
  - **秒级字幕优先 + 音轨直传兜底**：优先提取视频内置/自动字幕（带 `[MM:SS]` 时间轴），无字幕时支持轻量音轨多模态听音总结。
  - **多模型兼容**：原生支持 **Google Gemini**（支持免费 API 额度及 `AIza` / `AQ.` 双格式密钥），同时兼容所有 **OpenAI 格式接口**（DeepSeek、硅基流动 SiliconFlow、通义千问、Kimi、OpenAI、本地 Ollama）。
  - **多行业提示词预设**：内置 `general`（通用干货）、`finance`（金融/美股/加密投研点位）、`tech`（科技数码评测）三套模板，也支持按频道自定义 Prompt；若 AI 接口偶发超时，**自动降级兜底照常推送视频通知，绝不漏推**。
- 🚀 **国内手机免开代理秒收通知（智能分流）**：
  - 抓取 YouTube 自动走系统/配置代理；向 **企业微信 / 钉钉 / 飞书 / PushPlus / Server酱** 推送时自动绕过代理走国内宽带直连——**手机完全不需要挂 VPN/代理、零额外后台耗电**，锁屏直接看完整总结与置顶全文。
  - 精准打扰控制：仅在新视频发布、置顶更新时触发群 `@所有人`，断线/恢复默认静默写入本地日志不打扰群成员。
- 🖥️ **全平台部署**：提供 Windows 一键交互式 `管理面板.bat`（支持 `pythonw` 无黑框静默运行与开机延迟自启）、Linux `systemd` 及 `Docker Compose` 部署支持。

---

## 🗺️ 工作流架构

```mermaid
flowchart LR
    YT["YouTube 频道<br/>公开视频 (UU) / 会员视频 (UUMO)"] -->|代理拉取| MON["monitor.py<br/>新视频 & 置顶评论 & 博主追评检测"]
    MON -->|发现新视频| SUM["summarizer.py<br/>秒提时间轴字幕 / 轻量音轨兜底"]
    SUM -->|Gemini / DeepSeek / OpenAI| MON
    MON -->|国内直连免代理| CN["企业微信 / 钉钉 / 飞书 / 微信"]
    MON -->|海外及通用通道| GL["Telegram / Bark / ntfy / Discord"]
```

---

## 🚀 快速开始

### 1. 环境准备

需要 **Python 3.10+**（若使用 Docker 部署可跳过本地安装）：

```bash
git clone https://github.com/qianyuness/Youtube-Pinned-Sentinel.git
cd Youtube-Pinned-Sentinel
pip install -U -r requirements.txt
```

> 💡 建议每隔一两个月运行一次 `pip install -U yt-dlp`，以保持对 YouTube 页面改版的兼容。

### 2. 初始化配置

首次运行交互式管理面板会自动从 `config.example.json` 生成本地 `config.json`（已被 `.gitignore` 保护，不会上传）：

- **Windows 用户**：直接双击 **`管理面板.bat`**，按数字菜单即可完成频道、推送渠道、AI 密钥配置、连通性测试、无黑框后台启动与开机自启。
- **Linux / macOS 用户**：
  ```bash
  cp config.example.json config.json
  python manage.py
  ```

### 3. 常用命令行参数

```bash
python monitor.py --test-push             # 发送一条测试推送（不 @所有人），验证手机能否收到
python monitor.py --test-summary          # 提取当前第一个频道的最新视频，在终端预览 AI 总结效果
python monitor.py --test-summary --push   # 生成最新视频 AI 总结并推送到群/手机预览（不 @所有人）
python monitor.py --once                  # 执行单轮完整抓取测试并退出
python monitor.py --status                # 查看后台运行状态与最近 15 条日志
python monitor.py                         # 前台持续运行监控
```

---

## ⚙️ 配置详解 (`config.json`)

支持**热更新**：修改 `config.json` 保存后，后台运行中的监控进程会在下一轮检查时自动加载新配置，无需重启。

### 1. 监控频道配置 (`channels`)

支持同时监控一个或多个博主，每个博主可独立指定监控范围与 AI 总结模板：

```json
{
  "channels": [
    {
      "channel": "@mkbhd",
      "name": "MKBHD",
      "scope": "public",
      "summary_preset": "tech",
      "check_pinned_videos": 1,
      "monitor_pinned_replies": true
    },
    {
      "channel": "UCxxxxxxxxxxxxxxxxxxxxxx",
      "name": "某投研博主",
      "scope": "member",
      "summary_preset": "finance",
      "check_pinned_videos": 1,
      "monitor_pinned_replies": true
    }
  ]
}
```

| 字段 | 可选值 / 默认值 | 说明 |
|---|---|---|
| `channel` | `@Handle` / 主页 URL / `UC...` | 博主标识；填 `@用户名` 或主页链接会在首次运行时自动解析为 `UC...` 并缓存 |
| `name` | `""` | 可选备注名；多频道监控时会自动在推送标题前加上 `[备注名]` |
| `scope` | `"public"` / `"member"` / `"both"` | `"public"` 仅公开视频（**免 Cookie**）；`"member"` 仅会员专属视频（需 `cookies.txt`）；`"both"` 两者同时监控 |
| `summary_preset` | `"general"` / `"finance"` / `"tech"` | AI 总结行业模板：`general` 通用干货、`finance` 金融/加密投研点位、`tech` 科技数码评测 |
| `summary_prompt` | `""` | 可选：为该频道单独指定自定义总结提示词（留空则使用 `summary_preset`） |
| `check_pinned_videos` | `1` | 每轮检查该博主最新几期视频的置顶评论（设为 `0` 则只监控新视频不查置顶） |
| `monitor_pinned_replies` | `true` | 是否同时监控博主本人在置顶评论下的追加或修改回复 |

### 2. 导出会员 `cookies.txt`（仅 `scope` 为 `member` 或 `both` 时需要）

> 如果你只监控普通公开视频（`"scope": "public"`），**完全不需要此步骤**！

1. 在电脑 Edge 或 Chrome 安装扩展 **Get cookies.txt LOCALLY**，并在扩展详情中勾选 **「允许在无痕 / InPrivate 模式下启用」**。
2. 打开一个 **无痕（InPrivate）窗口**，登录开通了该博主会员的 YouTube 账号。
3. 在**同一个无痕窗口**访问 `https://www.youtube.com/robots.txt`，点击扩展图标 → **Export**，保存为 `cookies.txt` 放入项目根目录。
4. **立即关闭该无痕窗口**（不要在该窗口继续刷视频或点退出登录，这样导出的 Cookie 可稳定维持数周至数月不失效）。

### 3. 推送渠道配置（可单选或多渠道同时推送）

- **企业微信群机器人（推荐国内安卓/iOS 免代理使用）**：
  - 在企业微信**内部群**（若无企业，个人可在企业微信免费「创建新企业/团队」30 秒建内部群）→ 右上角群设置 → 群机器人 → 添加机器人 → 复制 Webhook 地址填入 `"wecom_webhooks": ["https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."]`。
  - 手机端建议开启企业微信「通知显示消息详情」并关闭系统省电限制，无需开代理即可锁屏直看全文。
- **钉钉群机器人**：支持填 Webhook URL，或加签格式 `{"webhook": "https://oapi.dingtalk.com/...", "secret": "SEC..."}` 到 `dingtalk_webhooks`。
- **飞书群机器人**：支持填 Webhook URL，或加签格式 `{"webhook": "https://open.feishu.cn/...", "secret": "..."}` 到 `feishu_webhooks`。
- **个人微信（PushPlus / Server酱）**：将 Token 填入 `pushplus_tokens`（或群组格式 `{"token": "...", "topic": "..."}`）或 `serverchan_keys`。
- **海外及通用渠道**：
  - `telegram_bots`: `[{"bot_token": "123456:ABC...", "chat_id": "987654321"}]`（或简写 `"BOT_TOKEN|CHAT_ID"`）
  - `bark_keys`: `["你的BarkKey"]`（iOS 时间敏感通知）
  - `ntfy_topics`: `["你的ntfy私密主题名"]`
  - `custom_webhooks`: `["https://discord.com/api/webhooks/..."]`（自动兼容 Discord、Slack 及标准 JSON POST）

### 4. AI 视频总结配置

支持 **Google Gemini** 或任意 **OpenAI 兼容接口**：

- **方案 A：Google Gemini（推荐，免费额度充足，原生支持无字幕时听音频总结）**
  1. 确保代理节点位于非受限地区（如美国 / 新加坡 / 日本 / 台湾，避免香港节点）。
  2. 访问 [Google AI Studio](https://aistudio.google.com/apikey) 免费创建 API Key，填入 `"gemini_api_key"`。
- **方案 B：DeepSeek / 硅基流动 / 通义千问 / OpenAI / 本地 Ollama**
  - 国内大模型接口会自动直连免代理，示例：
    ```json
    "ai_provider": "openai",
    "openai_api_key": "sk-xxxxxxxxxxxxxxxx",
    "openai_base_url": "https://api.deepseek.com/v1",
    "openai_model": "deepseek-chat"
    ```

### 5. 全局运行参数速查

| 字段 | 默认值 | 说明 |
|---|---|---|
| `interval_seconds` | `600` | 检查间隔秒数（如 `600` = 10 分钟，`1800` = 30 分钟；实际运行自动附带 ±8% 随机抖动防风控） |
| `proxy` | `""` | 留空自动读取系统代理；若代理软件未开系统代理可填 `"http://127.0.0.1:7890"` |
| `enable_video_summary` | `true` | 是否在新视频通知中合并生成 AI 总结 |
| `wecom_mention_all` | `true` | 新视频发布、置顶更新时是否附带群 `@所有人`（测试和异常消息永远不会 `@所有人`） |
| `notify_errors` | `false` | 是否将电脑离线/网络报错推送到群里（默认 `false` 仅记录在 `monitor.log`，不打扰群成员） |

---

## 🐳 Docker 与 Linux 部署

### Docker Compose 一键启动

```bash
cp config.example.json config.json
# 编辑 config.json 填入频道与推送地址后：
docker compose up -d
docker compose logs -f
```

### Linux `systemd` 后台常驻

创建 `/etc/systemd/system/youtube-sentinel.service`：

```ini
[Unit]
Description=YouTube Pinned & Video Sentinel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/youtube-pinned-sentinel
ExecStart=/usr/bin/python3 /opt/youtube-pinned-sentinel/monitor.py
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now youtube-sentinel
```

---

## 🔒 开源安全提示

仓库已配置严格的 [`.gitignore`](./.gitignore)，自动排除 `config.json`、`cookies.txt`、`state.json` 及 `*.log`。切勿强制将含有个人 Webhook、API Key 或会员 Cookie 的文件 `git add -f` 提交到公开仓库。

## 📄 License

[MIT License](./LICENSE)
