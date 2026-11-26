# Get 笔记本地化工具

把 Get 笔记（biji.com）账号里的笔记与录音音频批量搬到本地：按创建日期建文件夹、逐条保存为 Markdown，音频存入 `audio/` 子目录并回写链接。

> 这是一个 [WorkBuddy](https://www.workbuddy.cn/) Skill 包，可直接放进技能的 `skills/` 目录使用。

**本仓库不包含任何凭证**，需用户自行提供。

## 三个脚本

| 脚本 | 用途 |
|------|------|
| `download_getnote_history.py` | 全量笔记 Markdown 归档（断点续传） |
| `download_audio_all.py` | 历史录音笔记的音频补下（按本地 md 扫描） |
| `sync_getnote_daily.py` | 每日增量同步新笔记 + 新音频（适合挂定时任务） |

三者共用同一套凭证和输出目录，音频统一放 `<输出目录>/audio/YYYY-MM-DD/`，均带断点续传与防风控限流。

## 凭证配置（必须先做）

二选一：

**方式 A：环境变量（推荐）**

```bash
export GETNOTE_AUTH="你的 Authorization 值"
export GETNOTE_CLIENT_ID="你的 Client ID"
```

Windows PowerShell：

```powershell
$env:GETNOTE_AUTH="你的 Authorization 值"
$env:GETNOTE_CLIENT_ID="你的 Client ID"
```

**方式 B：本地配置文件**

在用户主目录创建 `~/.getnote-daily/config.json`：

```json
{
  "getnote_auth": "你的 Authorization 值",
  "getnote_client_id": "你的 Client ID"
}
```

脚本优先读环境变量，再回退到配置文件。凭证只留本机，不随包分发、不提交版本库。

## 用法

以下命令中的 `<真Python路径>` 用 `where.exe python` 确认；Windows 上系统自带的 `python` 常是 Windows Store 占位符（返回 9009 静默失败）。

**一、全量笔记归档**

```powershell
& "<真Python路径>" ".\scripts\download_getnote_history.py" --out "<输出目录>" --resume
```

参数：`--out`（必填）、`--resume` / `--no-resume`、`--dry-run`（只预览不写盘）。

流程：`note/list` 拿总数 → `since_id` 游标从新到旧翻页 → 按创建日期存 `YYYY-MM-DD/{笔记ID后8位}_{标题}.md` → ID + 文件双去重。每页存状态；只有真下载了新笔记的页才短歇 0.8–1.5 秒，每 5 个下载页长歇 8–15 秒，整页重复则零等待直接翻页。429 按 `reset_at` 退避。

**二、历史音频补下**

```powershell
& "<真Python路径>" ".\scripts\download_audio_all.py" --out "<输出目录>" --limit 10
```

参数：`--out`（必填）、`--limit N`（试跑 N 条）、`--no-md-link`（不往 md 写音频链接）、`--retry-failed`（重试失败清单）。

关键实现点：

- 音频直链**不在** `audio.play_url`（该字段为空），在 `data.note.attachments[]` 里 `type=="audio"` 的 `url`
- 直链是带签名的 CDN URL，约 6 天过期 → 必须现拉现下，不能预生成清单缓存
- 后缀按 URL 实际类型解析：老笔记 `.mp3`、新笔记 `.ogg`，不能写死
- 先写 `.part` 再原子改名，中断不留半截文件；以文件存在为断点

**三、每日增量同步**

```powershell
& "<真Python路径>" ".\scripts\sync_getnote_daily.py" --out "<输出目录>"
```

参数：`--out`（必填）、`--max-pages`（默认 60，防跑飞）、`--idle-stop`（默认 5，连续 N 页无新增即停）。

以磁盘已有文件 ID 为已下载集合，从最新往老翻页，只下新增；录音类笔记自动带音频。新笔记都在最前几页，连续 5 页无新增即停。

## 输出结构

```
<输出目录>/
├── .download_state.json
├── sync_daily.log / audio_download.log
├── 2026-11-25/
│   └── {笔记ID后8位}_{标题}.md
└── audio/
    └── 2026-11-25/{笔记ID后8位}_{标题}.mp3 | .ogg
```

每条 Markdown 含：标题、创建时间、类型、标签、原文链接、正文、导出时间；录音笔记额外含音频链接。

## 安装为 WorkBuddy Skill

把本仓库目录整个复制到 WorkBuddy 的 `skills/` 目录下（目录名保持 `getnote-history-downloader`），重启会话后说「下载 Get 笔记」即可触发。

## 环境要求

Python 3.x，无需第三方依赖（全部使用标准库）。

## 许可证

MIT
