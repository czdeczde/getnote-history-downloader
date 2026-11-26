#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Get 笔记历史音频补下器。

关键点：
1. 音频直链在 detail 的 attachments[].url（不是 audio.play_url，那个是空的）
2. 直链是 OSS 签名 URL，约 6 天过期 -> 必须现拉现下，不能预生成清单
3. 以文件存在为断点，先写 .part 再原子改名，中断不留半截文件
4. 音频统一存到 <out>/audio/YYYY-MM-DD/ 下

用法：
    python download_audio_all.py --out <输出目录>
    python download_audio_all.py --limit 10          # 试跑 10 条
    python download_audio_all.py --no-md-link        # 不往 md 里追加音频链接
"""
import os, sys, re, json, time, random, argparse, urllib.request
from datetime import datetime as _dt

BASE_URL = "https://openapi.biji.com"
DEFAULT_OUT = None
LOG_NAME = "audio_download.log"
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


def log(out_root, msg):
    line = f"[{_dt.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(out_root, LOG_NAME), 'a', encoding='utf-8') as f:
            f.write(line + "\n")
    except Exception:
        pass


def safe_filename(name):
    return re.sub(r'[\\/:*?"<>|]', '_', name)[:60].strip() or '未命名'


def fetch_detail(auth, cid, nid):
    url = f"{BASE_URL}/open/api/v1/resource/note/detail?id={nid}"
    req = urllib.request.Request(url, headers=headers(auth, cid))
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode())
            if not d.get('success'):
                err = d.get('error', {})
                if err.get('code') == 42900:
                    rl = err.get('rate_limit', {})
                    reset = (rl.get('read', {}) or {}).get('reset_at', 0)
                    wait = max(10, reset - int(time.time()) + 5) if reset else 60
                    log(os.devnull, f"  [429限流] 等 {wait}s (attempt {attempt})")
                    time.sleep(wait)
                    continue
                return None
            return d.get('data', {}).get('note', {})
        except Exception as e:
            if attempt == 4:
                return None
            time.sleep(2 + attempt * 2)
    return None


def get_audio_url(note):
    """从 attachments 里找 audio 直链（关键：不是 audio.play_url）

    返回 (url, duration_ms, ext)。ext 从 URL 路径解析，老笔记是 .mp3，新的是 .ogg。
    不能一律写 .ogg —— 后缀错了本地播放器可能识别不了。
    """
    for a in (note.get('attachments') or []):
        if a.get('type') == 'audio' and a.get('url'):
            raw = a['url'].split('?')[0]
            # URL 里路径被 %2F 编码，取最后一段文件名
            name = raw.split('%2F')[-1].split('/')[-1].lower()
            m = re.search(r'\.(mp3|ogg|m4a|wav|aac|flac)$', name)
            ext = m.group(1) if m else 'mp3'
            return a['url'], a.get('duration', 0), ext
    return None, 0, 'mp3'


def download_stream(url, dst_part, dst_final, timeout=180):
    """流式下载 + 原子改名。返回 (大小, 错误)"""
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, open(dst_part, 'wb') as f:
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
        size = os.path.getsize(dst_part)
        if size < 1024:
            os.remove(dst_part)
            return 0, f"文件过小({size}B)"
        os.replace(dst_part, dst_final)
        return size, None
    except Exception as e:
        try:
            if os.path.exists(dst_part):
                os.remove(dst_part)
        except Exception:
            pass
        return 0, str(e)[:120]


def write_md_link(md_path, rel_audio_path, duration_ms):
    """往 md 写音频链接（幂等：整行替换，可修正写错的后缀）"""
    try:
        txt = open(md_path, 'r', encoding='utf-8').read()
        lines = [l for l in txt.split('\n') if not l.startswith('**音频文件**:')]
        dur = f"{duration_ms/1000/60:.1f} 分钟" if duration_ms else "时长未知"
        lines.append(f"**音频文件**: [{os.path.basename(rel_audio_path)}]({rel_audio_path})（{dur}）")
        open(md_path, 'w', encoding='utf-8').write('\n'.join(lines))
        return True
    except Exception:
        return False


def fix_md_link(md_path, fname, date_str):
    """跳过下载时，若 md 里链接后缀与磁盘不符则修正"""
    try:
        txt = open(md_path, 'r', encoding='utf-8').read()
        m = re.search(r'\*\*音频文件\*\*: \[.*?\]\(audio/[^/]+/([^)]+)\)', txt)
        if m and m.group(1) != fname:
            return write_md_link(md_path, f"audio/{date_str}/{fname}", 0)
    except Exception:
        pass
    return False


def scan_audio_notes(out_root):
    """从本地 md 扫描录音类笔记，提取完整 ID"""
    items = []
    for d in os.listdir(out_root):
        p = os.path.join(out_root, d)
        if not (os.path.isdir(p) and re.match(r'^\d{4}-\d{2}-\d{2}$', d)):
            continue
        for fn in os.listdir(p):
            if not fn.endswith('.md'):
                continue
            fp = os.path.join(p, fn)
            try:
                txt = open(fp, 'r', encoding='utf-8', errors='ignore').read(800)
            except Exception:
                continue
            m_type = re.search(r'> 类型：(.+)', txt)
            m_id = re.search(r'www\.biji\.com/note/(\d+)', txt)
            note_type = m_type.group(1).strip() if m_type else ''
            if note_type not in AUDIO_TYPES or not m_id:
                continue
            items.append({
                'nid': m_id.group(1),
                'date': d,
                'md_path': fp,
                'title': fn[:-3].split('_', 1)[-1] if '_' in fn else fn[:-3],
            })
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=DEFAULT_OUT, required=True, help='笔记输出目录（必填）')
    ap.add_argument('--limit', type=int, default=0, help='只处理前 N 条（试跑用）')
    ap.add_argument('--no-md-link', action='store_true', help='不往 md 追加音频链接')
    ap.add_argument('--retry-failed', action='store_true', help='重试上次失败的条目')
    args = ap.parse_args()

    out_root = args.out
    audio_root = os.path.join(out_root, 'audio')
    os.makedirs(audio_root, exist_ok=True)
    auth, cid = load_cfg()

    fail_file = os.path.join(audio_root, '_failed.json')
    failed_prev = {}
    if args.retry_failed and os.path.isfile(fail_file):
        failed_prev = json.load(open(fail_file, 'r', encoding='utf-8'))

    items = scan_audio_notes(out_root)
    if args.retry_failed and failed_prev:
        items = [x for x in items if x['nid'] in failed_prev]
    log(out_root, f"=== 音频补下开始 | 录音笔记 {len(items)} 条 ===")

    ok = skipped = 0
    failed = {}
    total_bytes = 0
    for i, it in enumerate(items, 1):
        nid, date_str = it['nid'], it['date']
        short = nid[-8:]
        title_safe = safe_filename(it['title'])
        day_dir = os.path.join(audio_root, date_str)
        os.makedirs(day_dir, exist_ok=True)

        # 先查任一后缀的已下载文件（兼容之前试跑错写成 .ogg 的）
        existing = [p for p in os.listdir(day_dir)
                    if p.startswith(short + '_') and
                    re.search(r'\.(mp3|ogg|m4a|wav|aac|flac)$', p) and
                    os.path.getsize(os.path.join(day_dir, p)) > 1024]
        if existing:
            skipped += 1
            # 顺手修 md 里写错的后缀
            if not args.no_md_link:
                fix_md_link(it['md_path'], os.path.basename(existing[0]), date_str)
            continue

        note = fetch_detail(auth, cid, nid)
        url, dur, ext = get_audio_url(note or {})
        if not url:
            failed[nid] = {'reason': '无音频URL', 'date': date_str, 'title': it['title']}
            log(out_root, f"[{i}/{len(items)}] ⚠️ 无音频URL {date_str} {title_safe[:24]}")
            continue

        fname = f"{short}_{title_safe}.{ext}"
        final = os.path.join(day_dir, fname)
        part = final + '.part'
        size, err = download_stream(url, part, final)
        if err:
            failed[nid] = {'reason': err, 'date': date_str, 'title': it['title']}
            log(out_root, f"[{i}/{len(items)}] ❌ 下载失败 {date_str} {title_safe[:24]}: {err}")
        else:
            ok += 1
            total_bytes += size
            rel = f"audio/{date_str}/{fname}"
            if not args.no_md_link:
                write_md_link(it['md_path'], rel, dur)
            log(out_root, f"[{i}/{len(items)}] ✅ {date_str} {title_safe[:24]} "
                          f"{size/1024/1024:.1f}MB/{ext} "
                          f"({dur/1000/60:.0f}min)" if dur else
                          f"[{i}/{len(items)}] ✅ {date_str} {title_safe[:24]} {size/1024/1024:.1f}MB/{ext}")

            time.sleep(random.uniform(0.3, 0.7))
        if i % 25 == 0:
            time.sleep(random.uniform(3, 6))
        if args.limit and i >= args.limit:
            log(out_root, f"试跑上限 {args.limit} 条，停止")
            break

    json.dump(failed, open(fail_file, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    log(out_root, f"=== 完成 | 新增 {ok} | 跳过 {skipped} | 失败 {len(failed)} | "
                  f"本次下载 {total_bytes/1024/1024/1024:.2f}GB ===")
    if failed:
        log(out_root, f"失败清单: {fail_file}（加 --retry-failed 重试）")


if __name__ == '__main__':
    main()
