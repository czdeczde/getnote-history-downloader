#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日增量同步：从 Get 笔记云端拉取新笔记到本地目录。

设计：
1. 以磁盘已有文件的 ID 后8位作为"已下载"集合（不依赖可能失真的 state）
2. 从最新往老翻页，游标用 API 原始顺序末条 ID（不是排序后的）
3. 连续 N 页无新增即停止（新笔记都在最前面，无需天天全量翻）
4. 新增笔记按创建日期存入 YYYY-MM-DD/ 文件夹
5. 全程写日志，便于定时任务追溯

用法：
    python sync_getnote_daily.py
    python sync_getnote_daily.py --out <输出目录>
    python sync_getnote_daily.py --max-pages 50 --idle-stop 5
"""
import os, sys, json, re, time, random, argparse, urllib.request
from datetime import datetime as _dt

BASE_URL = "https://openapi.biji.com"
DEFAULT_OUT = None
LOG_NAME = "sync_daily.log"
AUDIO_TYPES = {'audio', 'meeting', 'local_audio', 'internal_record',
               'class_audio', 'recorder_audio', 'recorder_flash_audio'}


def load_cfg():
    """凭证优先读环境变量，其次读用户主目录配置文件；不随包分发。"""
    auth = os.environ.get("GETNOTE_AUTH")
    cid = os.environ.get("GETNOTE_CLIENT_ID")
    if auth and cid:
        return auth, cid
    p = os.path.expanduser("~") + "/.getnote-daily/config.json"
    cfg = json.load(open(p, 'r', encoding='utf-8'))
    return cfg['getnote_auth'], cfg['getnote_client_id']


def headers(auth, cid):
    return {'Authorization': auth, 'X-Client-ID': cid,
            'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'}


def fetch_list(auth, cid, since_id, limit=20):
    url = f"{BASE_URL}/open/api/v1/resource/note/list?since_id={since_id}&limit={limit}"
    req = urllib.request.Request(url, headers=headers(auth, cid))
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode())
            if not d.get('success'):
                err = d.get('error', {})
                if err.get('code') == 42900:
                    rl = err.get('rate_limit', {})
                    reset = (rl.get('read', {}) or {}).get('reset_at', 0)
                    wait = max(10, reset - int(time.time()) + 5) if reset else 60
                    print(f"  [429限流] 等待 {wait}s", flush=True)
                    time.sleep(wait)
                    continue
            return d
        except Exception as e:
            print(f"  [retry {attempt}] {str(e)[:60]}", flush=True)
            time.sleep(3)
    return None


def fetch_detail(auth, cid, nid):
    url = f"{BASE_URL}/open/api/v1/resource/note/detail?id={nid}"
    req = urllib.request.Request(url, headers=headers(auth, cid))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
        return d.get('data', {}).get('note', {}) if d.get('success') else None
    except Exception:
        return None


def safe_filename(name):
    return re.sub(r'[\\/:*?"<>|]', '_', name)[:60].strip() or '未命名'


def created_of(n):
    return (n.get('timestamps') or {}).get('created_at', '')


def scan_disk(out_root):
    """扫描磁盘已有笔记的 ID 后8位集合"""
    ids = set()
    if not os.path.isdir(out_root):
        return ids
    for d in os.listdir(out_root):
        p = os.path.join(out_root, d)
        if os.path.isdir(p) and d[:4].isdigit():
            for f in os.listdir(p):
                if f.endswith('.md'):
                    ids.add(f.split('_')[0])
    return ids


def get_audio_url(note):
    """音频直链在 attachments[].url（不是 audio.play_url）"""
    for a in (note.get('attachments') or []):
        if a.get('type') == 'audio' and a.get('url'):
            raw = a['url'].split('?')[0]
            name = raw.split('%2F')[-1].split('/')[-1].lower()
            m = re.search(r'\.(mp3|ogg|m4a|wav|aac|flac)$', name)
            return a['url'], a.get('duration', 0), (m.group(1) if m else 'mp3')
    return None, 0, 'mp3'


def download_audio_for_note(auth, cid, nid, date_str, title_safe, out_root, md_path):
    """下载单条笔记音频到 audio/YYYY-MM-DD/，返回 (大小, 错误)"""
    audio_root = os.path.join(out_root, 'audio', date_str)
    os.makedirs(audio_root, exist_ok=True)
    # 防重：任一后缀存在即跳过
    for p in os.listdir(audio_root):
        if p.startswith(nid[-8:] + '_') and re.search(r'\.(mp3|ogg|m4a|wav|aac|flac)$', p):
            return 0, None
    note = fetch_detail(auth, cid, nid)
    url, duration, ext = get_audio_url(note or {})
    if not url:
        return 0, '无音频URL'
    final = os.path.join(audio_root, f"{nid[-8:]}_{title_safe}.{ext}")
    part = final + '.part'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=180) as r, open(part, 'wb') as f:
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
        size = os.path.getsize(part)
        if size < 1024:
            os.remove(part)
            return 0, '文件过小'
        os.replace(part, final)
        # 写回 md 链接
        rel = f"audio/{date_str}/{os.path.basename(final)}"
        lines = [l for l in open(md_path, encoding='utf-8').read().split('\n')
                 if not l.startswith('**音频文件**:')]
        dm = f"{duration/1000/60:.1f} 分钟" if duration else "时长未知"
        lines.append(f"**音频文件**: [{os.path.basename(final)}]({rel})（{dm}）")
        open(md_path, 'w', encoding='utf-8').write('\n'.join(lines))
        return size, None
    except Exception as e:
        try:
            if os.path.exists(part):
                os.remove(part)
        except Exception:
            pass
        return 0, str(e)[:100]


def log(out_root, msg):
    line = f"[{_dt.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(out_root, LOG_NAME), 'a', encoding='utf-8') as f:
            f.write(line + "\n")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=DEFAULT_OUT, required=True, help='笔记输出目录（必填）')
    ap.add_argument('--max-pages', type=int, default=60, help='最多翻多少页，防跑飞')
    ap.add_argument('--idle-stop', type=int, default=5, help='连续N页无新增即停')
    args = ap.parse_args()

    out_root = args.out
    os.makedirs(out_root, exist_ok=True)
    auth, cid = load_cfg()

    disk_ids = scan_disk(out_root)
    log(out_root, f"=== 每日增量同步开始 | 本地已有 {len(disk_ids)} 条 ===")

    since_id = 0
    new_count = 0
    idle_pages = 0
    pages = 0

    while pages < args.max_pages:
        data = fetch_list(auth, cid, since_id)
        if not data:
            log(out_root, "拉取失败，停止")
            break
        notes = data.get('data', {}).get('notes', [])
        if not notes:
            log(out_root, "无更多笔记，停止")
            break

        pages += 1
        page_new = 0

        for n in notes:
            nid = n.get('id')
            short = str(nid)[-8:]
            if short in disk_ids:
                continue

            c = created_of(n)
            m = re.match(r'(\d{4}-\d{2}-\d{2})', c)
            date_str = m.group(1) if m else 'unknown'
            note_type = n.get('note_type', 'plain_text')
            title = n.get('title') or n.get('display_title') or '(无标题)'
            content = n.get('content') or n.get('ref_content') or ''
            tags = n.get('tags') or []
            tag_names = [t.get('name', '') if isinstance(t, dict) else str(t) for t in tags]
            title_safe = safe_filename(title)
            day_dir = os.path.join(out_root, date_str)
            os.makedirs(day_dir, exist_ok=True)
            fpath = os.path.join(day_dir, f"{short}_{title_safe}.md")

            if os.path.exists(fpath):
                disk_ids.add(short)
                continue

            md = f"# {title}\n\n"
            if c:
                md += f"> 创建时间：{c}\n"
            if note_type:
                md += f"> 类型：{note_type}\n"
            if tag_names:
                md += f"> 标签：{'、'.join(tag_names)}\n"
            md += f"\n来源：https://www.biji.com/note/{nid}\n\n"
            md += content if content else "（无正文）"
            md += f"\n\n---\n\n> 导出时间：{_dt.now().strftime('%Y-%m-%d %H:%M:%S')}\n"

            with open(fpath, 'w', encoding='utf-8') as f:
                f.write(md)
            disk_ids.add(short)
            page_new += 1
            new_count += 1

            # 音频：直链在 attachments[].url，现拉现下（签名会过期）
            if note_type in AUDIO_TYPES:
                size, err = download_audio_for_note(
                    auth, cid, nid, date_str, title_safe, out_root, fpath)
                if err:
                    log(out_root, f"  [录音] {date_str} {title_safe[:24]} 失败: {err}")
                elif size:
                    log(out_root, f"  [录音] {date_str} {title_safe[:24]} "
                                  f"✅ {size/1024/1024:.1f}MB")

        # 游标必须是 API 原始顺序末条（最老那条）
        next_sid = notes[-1].get('id', since_id)
        if next_sid == since_id:
            log(out_root, "游标停滞，停止")
            break
        since_id = next_sid

        if page_new > 0:
            idle_pages = 0
            log(out_root, f"page {pages}: +{page_new} 新笔记, 累计 +{new_count}")
            time.sleep(random.uniform(0.5, 1.0))
        else:
            idle_pages += 1
            if idle_pages >= args.idle_stop:
                log(out_root, f"连续 {idle_pages} 页无新增，判定已追平，停止 (page {pages})")
                break

    log(out_root, f"=== 同步完成 | 新增 {new_count} 条 | 翻页 {pages} | 本地现有 {len(disk_ids)} 条 ===")


if __name__ == '__main__':
    main()
