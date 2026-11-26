#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Get 笔记（biji.com）历史笔记批量下载器

功能：
1. 逐条拉取 OpenAPI 的笔记，按创建日期建文件夹，保存为 Markdown
2. 用「笔记 ID 后 8 位」做文件名前缀，彻底避免重名 / 重复下载
3. 状态文件 .download_state.json 支持断点续传
4. 防风控：分页间歇 + 每 5 页长间歇 + 429 限流自动退避
5. 可选尝试下载录音音频（受 API 权限限制，多数情况 play_url 为空）

凭证（重要）：
    本脚本不含任何硬编码凭证。运行时按以下顺序读取：
      1) 环境变量 GETNOTE_AUTH 和 GETNOTE_CLIENT_ID
      2) 用户主目录下的 ~/.getnote-daily/config.json
         （键名 getnote_auth / getnote_client_id）
    请勿把 config.json 或凭证值放进 Skill 包。

用法：
    python download_getnote_history.py --out <输出目录> --resume
    python download_getnote_history.py --out <输出目录> --dry-run     # 只预览不写盘
    python download_getnote_history.py --out <输出目录> --no-resume   # 忽略状态全量重下
"""

import urllib.request
import urllib.error
import json
import time
import os
import re
import sys
import random
from datetime import datetime as _dt
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_URL = "https://openapi.biji.com"
LIMIT = 20
AUDIO_TYPES = {
    "audio", "meeting", "local_audio", "internal_record",
    "class_audio", "recorder_audio", "recorder_flash_audio",
}
STATE_FILE = ".download_state.json"


# ----------------------------- 凭证 -----------------------------

def _load_cfg():
    """从环境变量或用户本地配置读取凭证，绝不硬编码。"""
    auth = os.environ.get("GETNOTE_AUTH")
    cid = os.environ.get("GETNOTE_CLIENT_ID")
    if auth and cid:
        return auth, cid
    candidates = [
        os.path.join(os.path.expanduser("~"), ".getnote-daily", "config.json"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    c = json.load(f)
                a, c2 = c.get("getnote_auth"), c.get("getnote_client_id")
                if a and c2:
                    return a, c2
            except Exception:
                pass
    return None, None


def _headers(auth, cid):
    return {
        "Authorization": auth,
        "X-Client-ID": cid,
        "Content-Type": "application/json",
        "User-Agent": "GetNoteDownloader/2.1",
    }


# ----------------------------- 状态 -----------------------------

def load_state(out_root):
    state_file = os.path.join(out_root, STATE_FILE)
    if os.path.isfile(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("downloaded_ids"), list):
                data["downloaded_ids"] = set(data["downloaded_ids"])
            return data
        except Exception:
            pass
    return {"downloaded_ids": set(), "page_num": 0, "total_notes": 0, "day_count": {}}


def save_state(out_root, state):
    state_file = os.path.join(out_root, STATE_FILE)
    snapshot = dict(state)
    snapshot["downloaded_ids"] = list(state.get("downloaded_ids", set()))
    try:
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  [警告] 无法保存状态: {e}")


# ----------------------------- API -----------------------------

def fetch_list(auth, cid, since_id, limit=LIMIT):
    """拉取笔记列表；429/网络异常用循环退避，避免递归深栈。"""
    url = f"{BASE_URL}/open/api/v1/resource/note/list?since_id={since_id}&limit={limit}"
    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url, headers=_headers(auth, cid))
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 10:
                wait = 30 * attempt
                print(f"  [429 限流] 第{attempt}次，等待 {wait}s 后重试...")
                time.sleep(wait)
                continue
            print(f"  [API 错误] HTTP {e.code}: {e.reason}")
            return None
        except Exception as e:
            if attempt < 10:
                wait = 5 * attempt
                print(f"  [网络错误] {e}，{wait}s 后重试")
                time.sleep(wait)
                continue
            print(f"  [网络错误] 重试 10 次失败: {e}")
            return None

        if not data.get("success"):
            err = data.get("error", {})
            code = err.get("code")
            if code == 42900:
                rl = err.get("rate_limit", {})
                reset_ts = (rl.get("read", {}) or {}).get("reset_at", 0)
                wait = max(10, reset_ts - int(time.time()) + 5) if reset_ts else 60
                if attempt < 10:
                    print(f"  [429 限流] reason={err.get('reason','')}，等待 {wait}s 后重试...")
                    time.sleep(wait)
                    continue
            print(f"  [API 错误] code={code} msg={err.get('message','')}")
            return None
        return data


def fetch_detail(auth, cid, note_id):
    url = f"{BASE_URL}/open/api/v1/resource/note/detail?id={note_id}"
    req = urllib.request.Request(url, headers=_headers(auth, cid))
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
    except Exception:
        return None
    return data.get("data") if data.get("success") else None


def download_audio(play_url, save_path, retries=3):
    for i in range(retries):
        try:
            req = urllib.request.Request(play_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
                ct = resp.headers.get("Content-Type", "")
            if "mpeg" in ct or "mp3" in ct:
                ext = ".mp3"
            elif "ogg" in ct:
                ext = ".ogg"
            elif "webm" in ct:
                ext = ".webm"
            else:
                ext = ".m4a"
            final_path = save_path + ext
            with open(final_path, "wb") as f:
                f.write(data)
            print(f"    [ok] {os.path.basename(final_path)} ({len(data)/1024:.0f}KB)")
            return final_path
        except Exception as e:
            if i < retries - 1:
                wait = 5 * (i + 1)
                print(f"    [retry {i+1}/{retries}] {e}, {wait}s 后重试")
                time.sleep(wait)
            else:
                print(f"    [fail] {e}")
    return None


# ----------------------------- 字段 -----------------------------

def get_created(n):
    ts = n.get("timestamps") or {}
    return ts.get("created_at") or ts.get("edited_at") or n.get("created_at") or ""


def get_date_str(created):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(created))
    return m.group(1) if m else "unknown"


def get_content(n):
    return n.get("content") or n.get("ref_content") or ""


def get_title(n):
    return n.get("title") or n.get("display_title") or ""


def safe_filename(title):
    s = re.sub(r'[\\/:*?"<>|]', "_", title)
    return s[:60].strip() or "未命名"


def clean_content(text):
    return re.sub(r"\n{3,}", "\n\n", text.strip()) if text else ""


# ----------------------------- 主流程 -----------------------------

def download_all(auth, cid, out_root, resume=True, dry_run=False):
    out_path = Path(out_root)
    out_path.mkdir(parents=True, exist_ok=True)

    state = load_state(out_root)
    downloaded_ids = state.get("downloaded_ids", set())
    page_num = state.get("page_num", 0)
    total_notes = state.get("total_notes", 0)
    day_count = state.get("day_count", {})
    pages_with_new = 0  # 只统计"真下载了新笔记"的页，用于长间歇计数

    print(f"目标目录: {out_root}")
    print(f"断点续传: {'开启' if resume else '关闭'}")
    print(f"已下载: {len(downloaded_ids)} 条\n")

    first_page = fetch_list(auth, cid, 0)
    if first_page is None:
        print("[错误] 无法获取第一页数据")
        return
    total = first_page.get("data", {}).get("total", 0)
    total_scope = first_page.get("data", {}).get("total_scope", "unknown")
    print(f"API 返回总数: {total} (scope={total_scope})\n")

    since_id = 0
    while True:
        data = fetch_list(auth, cid, since_id)
        if data is None:
            print("  [跳过本页，等待限流恢复]")
            time.sleep(30)
            continue

        notes = data.get("data", {}).get("notes", [])
        if not notes:
            break

        page_num += 1
        # API 返回顺序是"新→老"，since_id 必须取原始顺序末条（最老）
        # 不可用排序后的 notes[-1]（那是最新那条），否则翻页原地打转、永远翻不完
        next_since_id = notes[-1].get("id", since_id)
        notes.sort(key=get_created)
        page_new = page_skip = page_audio = 0

        for n in notes:
            nid = n.get("id")
            if nid in downloaded_ids:
                page_skip += 1
                continue

            created = get_created(n)
            date_str = get_date_str(created)
            note_type = n.get("note_type", "plain_text")
            title = get_title(n)
            content = clean_content(get_content(n))
            tags = n.get("tags") or []
            tag_names = [t.get("name", "") if isinstance(t, dict) else str(t) for t in tags]

            day_dir = out_path / date_str
            day_dir.mkdir(parents=True, exist_ok=True)
            nid_short = str(nid)[-8:]
            title_safe = safe_filename(title)
            fpath = day_dir / f"{nid_short}_{title_safe}.md"

            if resume and fpath.exists():
                downloaded_ids.add(nid)
                page_skip += 1
                continue

            md = f"# {title or '(无标题)'}\n\n"
            if created:
                md += f"> 创建时间：{created}\n"
            if note_type:
                md += f"> 类型：{note_type}\n"
            if tag_names:
                md += f"> 标签：{'、'.join(tag_names)}\n"
            md += f"\n来源：https://www.biji.com/note/{nid}\n\n"
            md += content if content else "（无正文）"
            md += f"\n\n---\n\n> 导出时间：{_dt.now().strftime('%Y-%m-%d %H:%M:%S')}\n"

            if not dry_run:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(md)
                day_count[date_str] = day_count.get(date_str, 0) + 1
                downloaded_ids.add(nid)
                page_new += 1
                total_notes += 1

            if note_type in AUDIO_TYPES and not dry_run:
                print(f"  [录音卡] [{date_str}] {title_safe[:30]}...")
                detail = fetch_detail(auth, cid, nid)
                if detail and detail.get("audio", {}).get("play_url"):
                    audio_url = detail["audio"]["play_url"]
                    audio_path = download_audio(audio_url, str(day_dir / f"{nid_short}_audio"))
                    if audio_path:
                        page_audio += 1
                        with open(fpath, "a", encoding="utf-8") as f:
                            f.write(f"\n\n**音频文件**: [{os.path.basename(audio_path)}]({audio_path})\n")
                else:
                    print("     [无音频 URL，受 API 权限限制]")

        skip_msg = f"，跳过 {page_skip} 条（已存在）" if page_skip else ""
        audio_msg = f"，{page_audio} 条含音频" if page_audio else ""
        print(f"page {page_num}: +{page_new} 条新下载{audio_msg}{skip_msg}"
              f"，累计 {total_notes}/{total} 条")

        if total_notes >= total:
            print("\n  [完成] 已下载全部笔记")
            break
        has_more = data.get("data", {}).get("has_more", False)
        if not has_more or len(notes) < LIMIT:
            print("\n  [完成] 无更多笔记")
            break

        since_id = next_since_id  # 用未排序前的原始末条 id 翻页
        save_state(out_root, {
            "downloaded_ids": downloaded_ids,
            "page_num": page_num,
            "total_notes": total_notes,
            "day_count": day_count,
        })
        # 防风控间歇：若有实际下载则短歇；整页全是重复则零等待一路翻页
        if page_new > 0:
            pages_with_new += 1
            time.sleep(random.uniform(0.8, 1.5))
            if pages_with_new % 5 == 0:
                pause = random.uniform(8, 15)
                print(f"  [每 5 个下载页长间歇 {pause:.0f}s]")
                time.sleep(pause)
        # page_new == 0（整页重复）：不间歇，直接进入下一页

    save_state(out_root, {
        "downloaded_ids": downloaded_ids,
        "page_num": page_num,
        "total_notes": total_notes,
        "day_count": day_count,
    })
    print("\n" + "=" * 50)
    print(f"完成！总计 {total_notes} 条（预期 {total} 条），目录: {out_root}")
    if day_count:
        dates = sorted(day_count.keys())
        print(f"日期范围: {dates[0]} ~ {dates[-1]}，共 {len(day_count)} 个日期文件夹")
    print("=" * 50)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Get 笔记历史全量下载器")
    ap.add_argument("--out", type=str, required=True, help="输出目录（必填）")
    ap.add_argument("--resume", action="store_true", default=True, help="断点续传（默认）")
    ap.add_argument("--no-resume", action="store_false", dest="resume", help="忽略状态全量重下")
    ap.add_argument("--dry-run", action="store_true", help="只预览不写盘")
    args = ap.parse_args()

    auth, cid = _load_cfg()
    if not auth or not cid:
        print("缺少凭证：请设置环境变量 GETNOTE_AUTH / GETNOTE_CLIENT_ID，")
        print("或在用户主目录创建 ~/.getnote-daily/config.json（含 getnote_auth / getnote_client_id）。")
        sys.exit(1)

    download_all(auth, cid, os.path.abspath(args.out),
                 resume=args.resume, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
