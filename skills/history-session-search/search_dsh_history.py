#!/usr/bin/env python3
"""检索本机 DSH 会话，并为命中结果生成 Sidebar Agent 会话链接。用法见 --help。"""
import argparse
import base64
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from urllib.parse import quote, urlsplit, urlunsplit

DSH = os.path.expanduser(os.environ.get('DSH_HOME') or '~/.dsh')
SESSIONS = os.path.join(DSH, 'sessions')
PROJCACHE = os.path.join(DSH, 'storages', 'session_projcache', 'sessions')
INDEX = os.path.join(DSH, 'storages', 'dsh_history_index.jsonl')
META = os.path.join(DSH, 'storages', 'dsh_history_index.meta.json')
ROLE = {'U': '你', 'A': '助手', 'C': '压缩摘要', 'T': '标题', 'P': '轮次摘要'}


def zstd_bin():
    b = shutil.which('zstd') or shutil.which('unzstd')
    if not b:
        sys.exit('读取压缩的会话日志需要 zstd 或 unzstd，请安装后重试。')
    return b


def iter_lines(path):
    """流式读取 .jsonl / .jsonl.zstd，绝不把解压结果写盘。"""
    if path.endswith(('.zst', '.zstd')):
        p = subprocess.Popen([zstd_bin(), '-dc', path], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, errors='replace')
        fh = p.stdout
    else:
        p = None
        fh = open(path, encoding='utf-8', errors='replace')
    try:
        for line in fh:
            yield line
    finally:
        fh.close()
        if p:
            p.wait()


def session_files():
    return sorted(glob.glob(os.path.join(SESSIONS, '**', '*.zstd'), recursive=True) +
                  glob.glob(os.path.join(SESSIONS, '**', '*.jsonl'), recursive=True))


def sid_of(path):
    return os.path.basename(os.path.dirname(path))


def parent_of(sid):
    """侧边栏目录名形如 session-sb-<base64(父会话id)>.<uuid>，反解出父会话 id。"""
    if not sid.startswith('session-sb-'):
        return None
    b64, _, suffix = sid[len('session-sb-'):].partition('.')
    if not b64 or not suffix:
        return None
    try:
        data = base64.urlsafe_b64decode(b64 + '=' * (-len(b64) % 4))
        if base64.urlsafe_b64encode(data).decode('ascii').rstrip('=') == b64:
            parent = data.decode('utf-8')
            return parent if parent.startswith('session-') else None
    except (ValueError, UnicodeError):
        pass
    return None


def session_links(sid):
    """Browser links consumed by Sidebar Agent. Carry the ID only, never launch credentials."""
    try:
        base = urlsplit(os.environ.get('DSH_WEB_URL') or 'http://127.0.0.1:3080/')
    except ValueError:
        return ''
    if base.scheme not in ('http', 'https') or not base.hostname:
        return ''
    authority = base.netloc.rsplit('@', 1)[-1]

    def link(label, target):
        url = urlunsplit((base.scheme, authority, base.path or '/', '', 'dsh-session=' + quote(target, safe='')))
        return '[%s](%s)' % (label, url)

    parent = parent_of(sid)
    links = [link('打开侧边栏会话' if parent else '打开会话', sid)]
    if parent:
        links.append(link('打开所属主会话', parent))
    return ' · '.join(links)


def cluster_members(fragment):
    """给定任一侧的 id 片段，返回整个对话簇（主会话 + 挂在它下面的所有侧边栏）。"""
    sids = sorted({sid_of(f) for f in session_files()})
    targets = {s for s in sids if fragment in s}
    if not targets:
        return []
    for s in list(targets):          # 传进来的是侧边栏时，把父会话也纳入
        p = parent_of(s)
        if p:
            targets.add(p)
    return sorted(s for s in sids if s in targets or parent_of(s) in targets)


def show_cluster(fragment):
    members = cluster_members(fragment)
    if not members:
        print('未找到匹配会话：%s' % fragment)
        return members
    print('对话簇共 %d 个会话（触发片段：%s）\n' % (len(members), fragment))
    paths = {sid_of(f): f for f in session_files()}
    for sid in members:
        p = parent_of(sid)
        f = paths.get(sid, '')
        size = os.path.getsize(f) if f else 0
        try:
            mt = datetime.fromtimestamp(os.path.getmtime(f)).strftime('%Y-%m-%d %H:%M') if f else ''
        except Exception:
            mt = ''
        tag = '主会话' if not p else '侧边栏'
        parent = '' if not p else '  → 父 %s' % p
        print('%s%s  [%s]  %s' % (tag, parent, mt, title_of(sid) or '(无标题)'))
        print('     ' + session_links(sid))
        print('     %s  (%.1f KB)' % (f, size / 1024.0))
        hint = sid[-12:] if not p else sid.split('.')[-1][:8]
        print('     --dump %s' % hint)
    print()
    return members


def title_of(sid):
    p = os.path.join(PROJCACHE, sid + '.json')
    if not os.path.exists(p):
        return ''
    try:
        rows = json.load(open(p, encoding='utf-8')).get('record', {}).get('rows', {})
        return (rows.get('title') or {}).get('val') or ''
    except Exception:
        return ''


def projcache_records():
    """标题/轮次索引：几十 KB 级，最快。"""
    for p in sorted(glob.glob(os.path.join(PROJCACHE, '*.json'))):
        sid = os.path.basename(p)[:-5]
        try:
            d = json.load(open(p, encoding='utf-8'))
        except Exception:
            continue
        rows = d.get('record', {}).get('rows', {})
        title = (rows.get('title') or {}).get('val') or ''
        if title:
            yield sid, title, 'T', 0, title
        to = (rows.get('turnOutline') or {}).get('val') or {}
        for t in to.get('turns') or []:
            prompt = t.get('prompt') or ''
            if prompt:
                yield sid, title, 'P', t.get('seq', 0), prompt
        draft = to.get('draft') or ''
        if draft:
            yield sid, title, 'P', 0, draft


def transcript_records(path):
    sid = sid_of(path)
    cwd = ''
    for line in iter_lines(path):
        try:
            d = json.loads(line)
        except Exception:
            continue
        ty = d.get('type')
        data = d.get('data') or {}
        ts = d.get('time') or 0
        seq = d.get('seq') or 0
        if ty == 'session':
            cwd = data.get('cwd') or cwd
            continue
        if ty == 'user/message':
            if data.get('source', {}).get('kind') != 'user':
                continue  # 过滤权限变更等系统伪 user 消息
            blocks = data.get('content') or []
            role = 'U'
        elif ty == 'assistant/message':
            blocks = (data.get('message') or {}).get('content') or []
            role = 'A'
        elif ty == 'compaction/summary':
            sm = data.get('summary') or []
            blocks = sm if isinstance(sm, list) else []
            role = 'C'
        elif ty == 'session/title':
            blocks = [{'type': 'text', 'text': str(data.get('title') or '')}]
            role = 'T'
        else:
            continue
        txt = ''.join(c.get('text', '') for c in blocks
                      if isinstance(c, dict) and c.get('type') in ('text', 'output_text', 'input_text'))
        if not txt.strip():
            continue
        yield {'s': sid, 't': ts, 'q': seq, 'r': role,
               'x': txt[:40000], 'p': path, 'cwd': cwd, 'title': title_of(sid)}


# ---------------------------------------------------------------- 索引
def load_meta():
    if os.path.exists(META):
        try:
            return json.load(open(META, encoding='utf-8'))
        except Exception:
            pass
    return {'files': {}}


def auto_refresh(enabled=True):
    """查询前静默增量补索引：发现新的/变动的会话就只扫那几个文件。

    索引只是可丢弃的缓存，事实源永远是 ~/.dsh/sessions/*.zstd。
    没有索引时不自动全量重建（那要几分钟），只提示一次。
    """
    if not enabled:
        return
    if not os.path.exists(INDEX):
        return  # 交给 search() 给出明确提示
    meta = load_meta()
    sig = {f: [int(os.path.getmtime(f)), os.path.getsize(f)] for f in session_files()}
    changed = [f for f in sig if meta['files'].get(f) != sig[f]]
    if changed:
        build_index(update=True, quiet=True)


def build_index(rebuild=False, update=False, quiet=False):
    os.makedirs(os.path.dirname(INDEX), exist_ok=True)
    files = session_files()
    meta = load_meta() if (update and not rebuild) else {'files': {}}
    sig = {f: [int(os.path.getmtime(f)), os.path.getsize(f)] for f in files}
    changed = [f for f in files if meta['files'].get(f) != sig[f]]
    if not changed and os.path.exists(INDEX) and not rebuild:
        if not quiet:
            print('索引已是最新（%d 个会话）' % len(files))
        return
    tmp = INDEX + '.tmp'
    # 增量：保留未变化文件的旧记录
    if update and not rebuild and os.path.exists(INDEX):
        keep = set(files) - set(changed)
        with open(tmp, 'w', encoding='utf-8') as out:
            for line in open(INDEX, encoding='utf-8'):
                try:
                    if json.loads(line).get('p') in keep:
                        out.write(line)
                except Exception:
                    pass
    else:
        open(tmp, 'w', encoding='utf-8').close()
    n = 0
    with open(tmp, 'a', encoding='utf-8') as out:
        for i, f in enumerate(changed, 1):
            for rec in transcript_records(f):
                out.write(json.dumps(rec, ensure_ascii=False) + '\n')
                n += 1
            if not quiet and i % 25 == 0:
                print('  已扫描 %d/%d ...' % (i, len(changed)), file=sys.stderr)
    os.replace(tmp, INDEX)
    meta['files'] = sig
    meta['builtAt'] = int(time.time() * 1000)
    with open(META, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False)
    if not quiet:
        print('索引完成：%d 个会话，新增/更新 %d 条消息 → %s' % (len(files), n, INDEX))


# ---------------------------------------------------------------- 检索
def fmt_time(ts):
    try:
        return datetime.fromtimestamp(ts / 1000).strftime('%Y-%m-%d %H:%M')
    except Exception:
        return str(ts)


def matches(text, kws, mode):
    low = text.lower()
    hit = [k for k in kws if k.lower() in low]
    if mode == 'or':
        return bool(hit)
    return len(hit) == len(kws)


def snippet(text, kws, width=180):
    low = text.lower()
    pos = -1
    for k in kws:
        p = low.find(k.lower())
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        pos = 0
    start = max(0, pos - width // 3)
    frag = text[start:start + width].replace('\n', ' ')
    return ('…' if start else '') + frag + ('…' if start + width < len(text) else '')


def in_scope(sid, spec):
    if not spec:
        return True
    if isinstance(spec, (list, tuple, set)):
        return any(s in sid for s in spec)
    return spec in sid


def search(kws, mode='and', role=None, since=None, until=None, limit=40,
           session=None, quick=False, show_path=False, exclude_current=True,
           group=False, auto_update=True):
    cur = os.environ.get('DSH_SESSION_ID', '') if exclude_current else ''
    if not quick:
        auto_refresh(auto_update)
    candidates = []
    if quick:
        # projcache 按「会话」聚合后再匹配：标题和不同轮次的词可以跨行 AND
        bysid = {}
        for sid, title, r, seq, txt in projcache_records():
            bysid.setdefault(sid, {'title': title, 'items': []})['items'].append((r, seq, txt))
        for sid, g in bysid.items():
            if cur and cur in sid:
                continue
            if not in_scope(sid, session):
                continue
            for r, seq, txt in g['items']:
                candidates.append({'s': sid, 't': 0, 'q': seq, 'r': r, 'x': txt,
                                   'p': '', 'cwd': '', 'title': g['title']})
        group = True  # 轻量索引天然按会话聚合
    else:
        if not os.path.exists(INDEX):
            sys.exit('尚无索引，请先运行：python3 %s --update' % sys.argv[0])
        for line in open(INDEX, encoding='utf-8'):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if cur and cur in r['s']:
                continue
            if not in_scope(r['s'], session):
                continue
            if role and r['r'] not in role:
                continue
            if since and r['t'] and r['t'] < since:
                continue
            if until and r['t'] and r['t'] > until:
                continue
            candidates.append(r)
    if group:
        bysid = {}
        for r in candidates:
            bysid.setdefault(r['s'], []).append(r)
        rows = []
        for sid, group_rows in bysid.items():
            joined = '\n'.join(r['x'] for r in group_rows)
            if not matches(joined, kws, mode):
                continue
            evidence = [r for r in group_rows if matches(r['x'], kws, 'or')]
            rows.extend(evidence if evidence else group_rows[:1])
    else:
        rows = [r for r in candidates if matches(r['x'], kws, mode)]
    rows.sort(key=lambda r: (r['s'], r['q']))
    # 去重：同一 session 内完全相同的文本（fork / sidebar 引用）
    seen = set()
    uniq = []
    for r in rows:
        key = (r['s'], r['x'][:120])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    print('命中 %d 条（去重后），显示前 %d 条\n' % (len(uniq), min(limit, len(uniq))))
    last = None
    for r in uniq[:limit]:
        if r['s'] != last:
            print('=' * 96)
            print('会话 %s | %s' % (r['s'], r.get('title') or '(无标题)'))
            print(session_links(r['s']))
            last = r['s']
        print('[%s] %s | %s' % (fmt_time(r['t']) if r['t'] else 'projcache',
                                ROLE.get(r['r'], r['r']), snippet(r['x'], kws)))
        if show_path and r.get('p'):
            print('   ↳ %s' % r['p'])
    print()
    return uniq


def dump(sid, role=None):
    for f in session_files():
        if sid_of(f) == sid or sid in f:
            print('\n##### %s #####' % f)
            print(session_links(sid_of(f)))
            for rec in transcript_records(f):
                if role and rec['r'] not in role:
                    continue
                print('--- [%s] %s seq=%s ---' % (fmt_time(rec['t']), ROLE.get(rec['r'], rec['r']), rec['q']))
                print(rec['x'][:6000])
            return
    print('未找到会话：%s' % sid)


def parse_date(s):
    return int(datetime.strptime(s, '%Y-%m-%d').timestamp() * 1000) if s else None


def main():
    ap = argparse.ArgumentParser(description='快速检索 DSH 历史会话')
    ap.add_argument('keywords', nargs='*', help='关键词，默认 AND；中文直接写')
    ap.add_argument('--or', dest='mode', action='store_const', const='or', default='and', help='任一命中即可')
    ap.add_argument('--group', '--session-and', dest='group', action='store_true',
                    help='按会话聚合后 AND：允许关键词分散在标题/不同轮次/助手结论里（推荐）')
    ap.add_argument('--role', choices=['U', 'A', 'C', 'P', 'T'], help='U=你的消息 A=助手 C=压缩摘要 P=轮次摘要 T=标题')
    ap.add_argument('--since', help='起始日期 YYYY-MM-DD')
    ap.add_argument('--until', help='结束日期 YYYY-MM-DD')
    ap.add_argument('--session', help='限定 session id 片段')
    ap.add_argument('--cluster', metavar='SID',
                    help='对话簇：传主/侧边栏 id 片段，列出主会话+所有侧边栏；后面再跟关键词则只在该簇内检索')
    ap.add_argument('--limit', type=int, default=40)
    ap.add_argument('--quick', action='store_true', help='只查 projcache 标题/轮次索引（毫秒级，无需建索引）')
    ap.add_argument('--path', action='store_true', help='显示 transcript 绝对路径')
    ap.add_argument('--dump', help='打印某个会话的完整人话记录（传 session id 片段）')
    ap.add_argument('--update', action='store_true', help='增量更新索引（只扫新增/改动的会话）')
    ap.add_argument('--rebuild', action='store_true', help='全量重建索引')
    ap.add_argument('--titles', help='列出标题含该词的会话（走 projcache，最快）')
    ap.add_argument('--include-current', action='store_true',
                    help='默认排除当前会话（避免刚发的提问自命中），此开关可包含它')
    ap.add_argument('--no-update', action='store_true',
                    help='默认在查询前静默增量补索引；此开关关闭自动更新')
    a = ap.parse_args()

    if a.rebuild or a.update:
        build_index(rebuild=a.rebuild, update=a.update)
        if not a.keywords:
            return
    if a.titles is not None:
        cur = '' if a.include_current else os.environ.get('DSH_SESSION_ID', '')
        for sid, title, r, seq, txt in projcache_records():
            if cur and cur in sid:
                continue
            if r == 'T' and a.titles.lower() in title.lower():
                print(sid, '|', title, '|', session_links(sid))
        return
    if a.cluster:
        members = show_cluster(a.cluster)
        if not a.keywords or not members:
            return
        session = members
    else:
        session = a.session
    if a.dump:
        dump(a.dump, role=[a.role] if a.role else None)
        return
    if not a.keywords:
        ap.print_help()
        return
    search(a.keywords, mode=a.mode, role=[a.role] if a.role else None,
           since=parse_date(a.since), until=parse_date(a.until),
           limit=a.limit, session=session, quick=a.quick, show_path=a.path,
           exclude_current=not a.include_current, group=a.group,
           auto_update=not a.no_update)


if __name__ == '__main__':
    main()
