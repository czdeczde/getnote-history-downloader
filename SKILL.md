---
name: getnote-history-downloader
description: Download Get Notes (biji.com) notes and audio recordings to local storage, organized by creation date. Supports full archive, historical audio backfill, and daily incremental sync with resume and rate-limit protection.
description_zh: 把 Get 笔记（biji.com）账号里的笔记与录音音频批量下载到本地，按创建日期建文件夹、逐条保存为 Markdown，音频存入 audio/ 子目录并回写链接。支持全量归档、历史音频补下、每日增量同步三种模式，均带断点续传与防风控限流。当用户要求「备份/导出/下载 Get 笔记全部笔记或音频」「把 biji.com 笔记存到本地」「Get 笔记历史归档/增量同步」，或拿到 Get 笔记 OpenAPI 凭证需要批量拉取笔记时使用本技能。
description_en: Batch download notes and audio recordings from a Get Notes (biji.com) account to local storage, organized into date folders as Markdown with audio files in a dedicated audio/ subdirectory. Provides three modes — full archive, historical audio backfill, and daily incremental sync — all with checkpoint resume and anti-rate-limit throttling. Use when the user asks to back up, export, or download all Get Notes notes or audio, archive biji.com notes locally, set up daily incremental sync, or when working with Get Notes OpenAPI credentials for bulk retrieval.
version: 1.1.0
display_name: Get 笔记本地化工具
display_name_en: Get Notes Localizer
---

# Get 笔记本地化工具（笔记 + 音频 + 增量同步）

## 概述

通过 Get 笔记开放 API 把云端笔记完整搬到本地的三合一工具：

| 脚本 | 用途 |
|------|------|
| `download_getnote_history.py` | 全量笔记 Markdown 归档（断点续传） |
| `download_audio_all.py` | 历史录音笔记的音频补下（按本地 md 扫描） |
| `sync_getnote_daily.py` | 每日增量同步新笔记 + 新音频（适合挂定时任务） |

三者共用同一套凭证和输出目录，音频统一放 `<输出目录>/audio/YYYY-MM-DD/`。

## 凭证配置（必须先做）

本技能**不包含任何凭证**，需用户自行提供。二选一：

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

## 运行环境

Windows 上系统自带的 `python` 常是 Windows Store 占位符（返回 9009 静默失败）。先用 `where.exe python` 确认指向真实安装，再用 `& "<真Python路径>"` 调用。

## 用法一：全量笔记归档

```powershell
& "<真Python路径>" "<本技能目录>\scripts\download_getnote_history.py" --out "<输出目录>" --resume
```
参数：`--out`（必填）、`--resume`/`--no-resume`、`--dry-run`（只预览不写盘）。

流程：`note/list` 拿总数 → `since_id` 游标从新到旧翻页 → 按创建日期存 `YYYY-MM-DD/{笔记ID后8位}_{标题}.md` → ID + 文件双去重。每页存状态；只有真下载了新笔记的页才短歇 0.8–1.5 秒，每 5 个下载页长歇 8–15 秒，整页重复则零等待直接翻页。429 按 `reset_at` 退避。

## 用法二：历史音频补下

```powershell
& "<真Python路径>" "<本技能目录>\scripts\download_audio_all.py" --out "<输出目录>" --limit 10
```
参数：`--out`（必填）、`--limit N`（试跑 N 条）、`--no-md-link`（不往 md 写音频链接）、`--retry-failed`（重试失败清单）。

流程：扫描本地 md → 从 `来源：https://www.biji.com/note/{ID}` 提取完整笔记 ID → 调 `note/detail` → 从 **`data.note.attachments[]` 里 `type=="audio"` 的 `url`** 拿音频直链 → 流式下载到 `audio/YYYY-MM-DD/` → 在 md 末尾写回音频链接。

**关键（易踩坑）**：
- 音频直链**不在** `audio.play_url`（该字段为空），在 `attachments[].url`
- 直链是带签名的 CDN URL，约 6 天过期 → **必须现拉现下**，不能预生成清单缓存
- 后缀按 URL 实际类型解析：老笔记 `.mp3`、新笔记 `.ogg`，**不能写死 `.ogg`**（后缀错了播放器识别不了）
- 先写 `.part` 再原子改名，中断不留半截文件；以文件存在为断点
- 失败清单存 `audio/_failed.json`，用 `--retry-failed` 重试

## 用法三：每日增量同步（挂定时任务）

```powershell
& "<真Python路径>" "<本技能目录>\scripts\sync_getnote_daily.py" --out "<输出目录>"
```
参数：`--out`（必填）、`--max-pages`（默认 60，防跑飞）、`--idle-stop`（默认 5，连续 N 页无新增即停）。

以磁盘已有文件 ID 为已下载集合（不依赖可能失真的 state），从最新往老翻页，只下新增；录音类笔记自动带音频。新笔记都在最前几页，连续 5 页无新增即停，无需天天全量翻。

## 输出结构

```
<输出目录>/
├── .download_state.json          # 全量下载断点状态
├── sync_daily.log / audio_download.log
├── 2026-11-25/
│   ├── {笔记ID后8位}_{标题}.md   # 末尾含 **音频文件** 链接（如有）
│   └── ...
├── audio/
│   └── 2026-11-25/{笔记ID后8位}_{标题}.mp3 | .ogg
```

每条 Markdown 含：标题、创建时间、类型、标签、原文链接、正文、导出时间；录音笔记额外含音频链接。

## 已知限制

- **音频直链会过期**：签名 URL 约 6 天有效，历史音频必须在有效窗口内现拉现下；过期后重新调 `note/detail` 会拿到新链接。
- **部分笔记可能无音频**：极少数录音笔记 `attachments` 里没有 audio 条目，脚本会记入失败清单并跳过，md 正文（含转写文字）不受影响。
- **状态文件可能落后于磁盘**：中途强杀时靠「文件已存在」检测兜底，不会重复下载。
- **API 总数会微增**：`total` 随账号新增笔记变化，属正常现象。

## 故障排查

| 现象 | 原因 | 处理 |
|------|------|------|
| 命令无输出、exit 9009 | `python` 是 Windows Store 占位符 | `where.exe python` 找真路径，用 `& "路径"` 调用 |
| 反复 `>>` 不执行 | PowerShell 认为命令未输完 / 假 Python | 同上；确认引号闭合 |
| 429 限流 | 请求过快 | 脚本自动退避；仍失败则增大间歇 |
| 音频下成了 .ogg 但打不开 | 后缀写死 | 本版按 URL 解析后缀，老笔记自动用 `.mp3` |
| 翻页原地打转、下载不全 | 游标取了排序后的末条（最新） | 本版用 API 原始顺序末条（最老）作 `since_id` |
