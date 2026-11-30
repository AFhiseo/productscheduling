#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""어바웃피싱 업무일지 자동 기록 (개인 맥에서 매일 정해진 시각에 자동 실행)

하는 일
  1. 지난번 보낸 뒤로 회사 폴더에서 한 일의 근거를 모은다.
     - git: 내 커밋, 푸시 전 커밋, 커밋 전 변경(그 기간에 바뀐 파일만)
     - Claude Code 작업 기록(~/.claude/projects), Codex(GPT) 작업 기록(~/.codex/sessions)
       단, 작업 위치가 회사 폴더 안인 세션만 쓴다. 회사 폴더 밖 세션은 읽지 않는다.
     - Cursor 작업은 git 변경으로 잡힌다.
  2. 제외 단어(개인 일)가 들어간 근거를 빼고, Claude Code·Codex·Cursor CLI 중 있는 것으로 요약한다.
     요약 결과에서도 제외 단어가 들어간 항목은 한 번 더 뺀다.
  3. 날짜별로 업무일지 서버에 보낸다. 확인을 묻지 않는다.

사용
  python3 af_worklog.py --run        지금 보내기(자동 실행이 쓰는 명령)
  python3 af_worklog.py --dry-run    보낼 내용만 보기(보내지 않음)
  python3 af_worklog.py --setup      키 확인·회사 폴더 고르기·요약 도구 찾기
  python3 af_worklog.py --status     설정과 마지막 실행 보기
"""
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

VERSION = '1.0'
HOME = os.path.expanduser('~')
D = os.path.join(HOME, '.config', 'af-worklog')
KEY = os.path.join(D, 'key')
CONF = os.path.join(D, 'config.json')
STATE = os.path.join(D, 'state.json')
LOG = os.path.join(D, 'log.txt')
API = os.environ.get('AFWL_API', 'https://af-worklog-api.sparkling-sound-d52d.workers.dev')
DEFAULT_EXCLUDE = ['이직', '포트폴리오', 'portfolio', '이력서', '자기소개서', '운세', '가계부', '코인']
SOURCES = {'claude', 'codex', 'git', 'files'}
MAX_EVID = 9000


def now():
    return dt.datetime.now().astimezone()


def log(msg):
    os.makedirs(D, exist_ok=True)
    line = now().strftime('%Y-%m-%d %H:%M:%S') + ' ' + msg
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
        if os.path.getsize(LOG) > 400000:
            with open(LOG, encoding='utf-8') as f:
                tail = f.readlines()[-800:]
            with open(LOG, 'w', encoding='utf-8') as f:
                f.writelines(tail)
    except Exception:
        pass
    print(msg)


def rj(p, d):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return d


def wj(p, o):
    os.makedirs(D, exist_ok=True)
    t = p + '.tmp'
    with open(t, 'w', encoding='utf-8') as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(t, p)


def notify(title, msg):
    if sys.platform != 'darwin' or os.environ.get('AFWL_QUIET'):
        return
    s = lambda x: x.replace('\\', ' ').replace('"', "'")
    try:
        subprocess.run(['osascript', '-e', 'display notification "%s" with title "%s"' % (s(msg)[:180], s(title))], timeout=10, capture_output=True)
    except Exception:
        pass


def sh(args, cwd=None, timeout=60, env=None, inp=None):
    try:
        r = subprocess.run(args, cwd=cwd, timeout=timeout, capture_output=True, text=True, env=env, input=inp)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return 1, '', str(e)


def norm(p):
    return os.path.realpath(os.path.expanduser(p)).rstrip('/')


def under(path, roots):
    if not path:
        return False
    p = norm(path)
    return any(p == r or p.startswith(r + '/') for r in roots)


def excluded(text, words):
    t = (text or '').lower()
    return any(w and w.lower() in t for w in words)


# ───────── 근거 모으기 ─────────
def git_evidence(repo, start, words):
    out = {}  # date -> list of lines
    meta = {}
    if not os.path.isdir(os.path.join(repo, '.git')) and sh(['git', 'rev-parse', '--git-dir'], cwd=repo)[0] != 0:
        return out, meta
    name = os.path.basename(repo)
    rc, url, _ = sh(['git', 'remote', 'get-url', 'origin'], cwd=repo)
    if rc == 0 and url.strip():
        name = re.sub(r'\.git$', '', url.strip().rstrip('/').split('/')[-1].split(':')[-1]) or name
    branch = sh(['git', 'branch', '--show-current'], cwd=repo)[1].strip()
    email = sh(['git', 'config', 'user.email'], cwd=repo)[1].strip()
    meta = {'repo': name, 'branch': branch}
    tag = '[%s%s]' % (name, '@' + branch if branch else '')
    if excluded(name + ' ' + repo, words):
        return {}, meta
    args = ['git', 'log', '--all', '--no-merges', '--since=' + start.isoformat(), '--date=iso-strict', '--pretty=format:%ad\x1f%s\x1f%D']
    if email:
        args.insert(2, '--author=' + email)
    rc, txt, _ = sh(args, cwd=repo)
    if rc == 0:
        for ln in txt.splitlines():
            parts = ln.split('\x1f')
            if len(parts) < 2:
                continue
            try:
                d = dt.datetime.fromisoformat(parts[0]).astimezone().date().isoformat()
            except Exception:
                continue
            if excluded(parts[1], words):
                continue
            out.setdefault(d, []).append('%s 커밋: %s' % (tag, parts[1][:160]))
    rc, n, _ = sh(['git', 'rev-list', '--count', '@{u}..HEAD'], cwd=repo)
    today = now().date().isoformat()
    if rc == 0 and n.strip().isdigit() and int(n) > 0:
        out.setdefault(today, []).append('%s 푸시 전 커밋 %s개' % (tag, n.strip()))
    rc, st, _ = sh(['git', 'status', '--porcelain'], cwd=repo)
    if rc == 0:
        changed = []
        t0 = start.timestamp()
        for ln in st.splitlines():
            f = ln[3:].split(' -> ')[-1].strip().strip('"')
            fp = os.path.join(repo, f)
            try:
                if os.path.getmtime(fp) >= t0:
                    changed.append(f)
            except Exception:
                pass
        if changed:
            out.setdefault(today, []).append('%s 커밋 전 변경 파일 %d개: %s' % (tag, len(changed), ', '.join(changed[:12])))
    return out, meta


def plain_evidence(folder, start, words):
    out = {}
    t0 = start.timestamp()
    hits = {}
    for root, dirs, files in os.walk(folder):
        dirs[:] = [x for x in dirs if not x.startswith('.') and x not in ('node_modules', 'dist', 'build', '__pycache__', '이력', 'versions')]
        if root[len(folder):].count(os.sep) > 4:
            dirs[:] = []
        for fn in files:
            if fn.startswith('.'):
                continue
            fp = os.path.join(root, fn)
            try:
                m = os.path.getmtime(fp)
            except Exception:
                continue
            if m >= t0:
                d = dt.datetime.fromtimestamp(m).astimezone().date().isoformat()
                rel = os.path.relpath(fp, folder)
                if not excluded(rel, words):
                    hits.setdefault(d, []).append(rel)
    tag = '[%s]' % os.path.basename(folder)
    for d, fs in hits.items():
        out.setdefault(d, []).append('%s 바뀐 파일 %d개: %s' % (tag, len(fs), ', '.join(sorted(fs)[:15])))
    return out


def _texts(content):
    if isinstance(content, str):
        return [content]
    res = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get('type') in ('text', 'input_text') and isinstance(c.get('text'), str):
                res.append(c['text'])
    return res


SKIP_PREFIX = ('<command-', '<local-command', 'Caveat:', '<environment_context', '<user_instructions', '<system-reminder', '[Request interrupted', '# AGENTS.md', '<turn_aborted')


def session_evidence(kind, start, roots, words):
    out = {}
    t0 = start.timestamp()
    if kind == 'claude':
        files = glob.glob(os.path.join(HOME, '.claude', 'projects', '*', '*.jsonl'))
    else:
        files = glob.glob(os.path.join(HOME, '.codex', 'sessions', '*', '*', '*', '*.jsonl'))
    label = 'Claude Code' if kind == 'claude' else 'Codex(GPT)'
    for fp in files:
        try:
            if os.path.getmtime(fp) < t0:
                continue
        except Exception:
            continue
        cwd = ''
        msgs = []
        try:
            with open(fp, encoding='utf-8', errors='ignore') as f:
                for ln in f:
                    try:
                        o = json.loads(ln)
                    except Exception:
                        continue
                    if kind == 'claude':
                        cwd = o.get('cwd') or cwd
                        if o.get('type') != 'user' or o.get('isMeta'):
                            continue
                        m = o.get('message') or {}
                        texts = _texts(m.get('content'))
                    else:
                        p = o.get('payload') or {}
                        if o.get('type') == 'session_meta' or p.get('cwd'):
                            cwd = p.get('cwd') or cwd
                        if o.get('type') == 'turn_context' and p.get('cwd'):
                            cwd = p['cwd']
                        if p.get('type') != 'message' or p.get('role') != 'user':
                            continue
                        texts = _texts(p.get('content'))
                    ts = o.get('timestamp')
                    try:
                        t = dt.datetime.fromisoformat(str(ts).replace('Z', '+00:00')).astimezone()
                    except Exception:
                        continue
                    if t.timestamp() < t0:
                        continue
                    for x in texts:
                        x = x.strip()
                        if not x or x.startswith(SKIP_PREFIX):
                            continue
                        msgs.append((t.date().isoformat(), ' '.join(x.split())[:220]))
        except Exception:
            continue
        # 회사 폴더 안에서 한 세션만. 밖이면 통째로 뺀다
        if not under(cwd, roots) or excluded(cwd, words):
            continue
        proj = os.path.basename(cwd.rstrip('/')) or cwd
        for d, x in msgs:
            if excluded(x, words):
                continue
            out.setdefault(d, []).append('[%s · %s] 요청: %s' % (label, proj, x))
    return out


def collect(conf, start):
    words = [w for w in conf.get('exclude', []) if w]
    roots = [norm(p) for p in conf.get('dirs', [])]
    by = {}
    metas = []

    def add(src):
        for d, ls in src.items():
            by.setdefault(d, []).extend(ls)
    for p in conf.get('dirs', []):
        p = norm(p)
        if not os.path.isdir(p):
            continue
        if sh(['git', 'rev-parse', '--show-toplevel'], cwd=p)[0] == 0:
            ev, meta = git_evidence(p, start, words)
            add(ev)
            if meta:
                metas.append(meta)
        else:
            add(plain_evidence(p, start, words))
    if conf.get('use_claude', True):
        add(session_evidence('claude', start, roots, words))
    if conf.get('use_codex', True):
        add(session_evidence('codex', start, roots, words))
    lim = (now().date() - dt.timedelta(days=6)).isoformat()
    return {d: v for d, v in by.items() if d >= lim and d <= now().date().isoformat()}, metas


# ───────── 요약 ─────────
def engine_env(conf):
    env = dict(os.environ)
    extra = [os.path.join(HOME, '.local', 'bin'), '/opt/homebrew/bin', '/usr/local/bin', os.path.join(HOME, '.claude', 'local'), '/usr/bin', '/bin']
    env['PATH'] = ':'.join([conf.get('path') or ''] + extra + [env.get('PATH', '')])
    return env


def summarize(conf, date, lines):
    words = conf.get('exclude', [])
    ev = '\n'.join('- ' + x for x in lines)[:MAX_EVID]
    prompt = (
        '아래는 %s님이 %s에 회사 폴더에서 한 작업의 근거다. 회사 업무일지 항목으로 정리해서 JSON 하나만 출력하라. 설명·코드블록 표시 없이 JSON만.\n'
        '형식: {"items":[{"text":"","detail":"","project":"","repo":"","branch":"","sources":[]}]}\n'
        '규칙:\n'
        '- 같은 일은 하나로 합쳐 1~8건. text는 무엇을 했는지 결과 중심 한 줄(60자 안팎, 최대 120자), 평이한 한국어.\n'
        '- detail은 근거 한 줄(커밋 수, 커밋 전인지, 바꾼 파일 수).\n'
        '- project는 근거에 P숫자 안건 번호가 있을 때만(예: P20), 없으면 빈 문자열.\n'
        '- repo, branch는 근거의 [저장소@브랜치]에서. sources는 claude-session, git-commit, git-unpushed, git-uncommitted, files 중 해당하는 것.\n'
        '- 개인 일은 넣지 않는다. 다음 단어와 관련된 일은 빼라: %s\n'
        '- 비밀번호·키·토큰·고객 개인정보·코드 원문은 넣지 않는다. 근거에 없는 일은 지어내지 않는다.\n'
        '- 회사 일이 없으면 {"items":[]}.\n\n근거:\n%s\n'
    ) % (conf.get('member') or '나', date, ', '.join(words), ev)
    env = engine_env(conf)
    order = [conf.get('engine')] if conf.get('engine') not in (None, '', 'auto') else ['claude', 'codex', 'cursor']
    for eng in order:
        exe = conf.get(eng + '_bin') or ''
        if not exe or not os.path.exists(exe):
            continue
        if eng == 'claude':
            args = [exe, '-p', prompt, '--output-format', 'text']
        elif eng == 'codex':
            lm = os.path.join(D, 'codex_last.txt')
            args = [exe, 'exec', '--skip-git-repo-check', '--sandbox', 'read-only', '--output-last-message', lm, prompt]
        else:
            args = [exe, '-p', prompt, '--output-format', 'text']
        rc, out, err = sh(args, cwd=HOME, timeout=300, env=env, inp='')
        if eng == 'codex':
            if rc != 0 and 'output-last-message' in (err or ''):
                rc, out, err = sh([a for a in args if a not in ('--output-last-message', lm)], cwd=HOME, timeout=300, env=env, inp='')
            try:
                with open(lm, encoding='utf-8') as f:
                    out = f.read() or out
                os.remove(lm)
            except Exception:
                pass
        items = parse_items(out)
        if items is not None:
            return items, eng
        log('요약 실패(%s): %s' % (eng, (err or out)[-200:].replace('\n', ' ')))
    return fallback(lines), 'none'


def parse_items(out):
    # 출력에 프롬프트가 함께 찍혀도 맨 마지막 JSON 결과를 쓴다
    if not out:
        return None
    dec, found, i = json.JSONDecoder(), None, out.find('{')
    while i != -1:
        try:
            o, n = dec.raw_decode(out, i)
            if isinstance(o, dict) and isinstance(o.get('items'), list):
                found = o['items']
                i = out.find('{', n)
                continue
        except Exception:
            pass
        i = out.find('{', i + 1)
    return found


def fallback(lines):
    groups = {}
    for x in lines:
        m = re.match(r'\[([^\]]+)\]\s*(.*)', x)
        k = m.group(1) if m else '기타'
        groups.setdefault(k, []).append(m.group(2) if m else x)
    items = []
    for k, v in list(groups.items())[:8]:
        repo, _, br = k.partition('@')
        commits = [y[4:].strip() for y in v if y.startswith('커밋:')]
        if commits:
            t = '%s: %s' % (repo, commits[0]) + (' 외 %d건' % (len(commits) - 1) if len(commits) > 1 else '')
            src = ['git-commit']
        elif ' · ' in k:
            t = '%s 작업 (%s 요청 %d건)' % (k.split(' · ')[-1], k.split(' · ')[0], len(v))
            src = ['claude-session']
        else:
            t = '%s 작업: %s' % (repo, v[0][:60])
            src = ['git-uncommitted' if '커밋 전' in v[0] else 'files']
        items.append({'text': t[:120], 'detail': ' / '.join(v)[:300], 'repo': repo if ' · ' not in k else '', 'branch': br, 'sources': src})
    return items


def clean(items, words):
    res = []
    for it in items[:10]:
        if not isinstance(it, dict):
            continue
        t = str(it.get('text') or '').strip()
        if not t or excluded(t + ' ' + str(it.get('detail') or ''), words):
            continue
        o = {'text': t[:200]}
        for k in ('detail', 'repo', 'branch'):
            if it.get(k):
                o[k] = str(it[k])[:300 if k == 'detail' else 120]
        p = str(it.get('project') or '').strip().upper()
        if re.match(r'^P\d{1,4}$', p):
            o['project'] = p
        srcs = [s for s in (it.get('sources') or []) if s in ('claude-session', 'git-uncommitted', 'git-unpushed', 'git-commit', 'files', 'manual', 'other')]
        if srcs:
            o['sources'] = srcs
        res.append(o)
    return res


# ───────── 보내기 ─────────
def api(method, path, body=None):
    if not os.path.exists(KEY):
        return None, '키 파일이 없습니다 (' + KEY + ')'
    with open(KEY, encoding='utf-8') as f:
        key = f.read().strip()
    tmpdir = tempfile.mkdtemp(prefix='afwl')
    try:
        hp = os.path.join(tmpdir, 'h')
        fd = os.open(hp, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, ('Authorization: Bearer ' + key + '\nContent-Type: application/json\n').encode())
        os.close(fd)
        args = ['curl', '-sS', '--max-time', '60', '-X', method, API + path, '-H', '@' + hp]
        if body is not None:
            bp = os.path.join(tmpdir, 'b.json')
            with open(bp, 'w', encoding='utf-8') as f:
                json.dump(body, f, ensure_ascii=False)
            args += ['--data-binary', '@' + bp]
        rc, out, err = sh(args, timeout=90)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        key = None
    if rc != 0:
        return None, (err or '연결 실패').strip()[:200]
    try:
        j = json.loads(out)
    except Exception:
        return None, out[:200]
    if not j.get('ok'):
        return None, j.get('message') or j.get('error') or out[:200]
    return j, None


def run(dry=False):
    conf = rj(CONF, None)
    if not conf:
        log('설정이 없습니다. 설치 명령을 다시 실행하세요.')
        return 2
    st = rj(STATE, {})
    t = now()
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight
    if st.get('last_run'):
        try:
            start = max(dt.datetime.fromisoformat(st['last_run']), midnight - dt.timedelta(days=6))
        except Exception:
            pass
    if os.environ.get('AFWL_SINCE'):
        start = dt.datetime.fromisoformat(os.environ['AFWL_SINCE']).astimezone()
    ev, _ = collect(conf, start)
    if not ev:
        log('보낼 회사 작업 근거가 없습니다 (%s 이후)' % start.strftime('%m/%d %H:%M'))
        if not dry:
            st['last_run'] = t.isoformat()
            st['last_result'] = '근거 없음'
            wj(STATE, st)
        return 0
    total, fails, sent = 0, [], []
    for d in sorted(ev):
        items, eng = summarize(conf, d, ev[d])
        items = clean(items, conf.get('exclude', []))
        if not items:
            log('%s: 정리된 회사 일이 없습니다' % d)
            continue
        body = {'date': d, 'client': 'af-worklog-mac/' + VERSION + '/' + eng, 'items': items}
        if dry:
            print(json.dumps(body, ensure_ascii=False, indent=1))
            continue
        j, err = api('POST', '/v1/worklog', body)
        if err:
            fails.append('%s: %s' % (d, err))
            log('보내기 실패 %s: %s' % (d, err))
        else:
            total += j.get('received', 0)
            sent += [x['text'] for x in items]
            log('%s: %d건 보냄 (%s) — %s' % (d, j.get('received', 0), eng, ' | '.join(x['text'] for x in items)))
    if dry:
        return 0
    if fails:
        notify('업무일지 자동 기록 실패', fails[0])
        st['last_result'] = '실패: ' + fails[0]
        wj(STATE, st)
        return 1
    st['last_run'] = t.isoformat()
    st['last_result'] = '%d건 보냄' % total
    wj(STATE, st)
    if total:
        notify('업무일지에 %d건 보냈습니다' % total, ' · '.join(sent[:3]))
    return 0


# ───────── 설치 ─────────
def tty_input(q):
    try:
        with open('/dev/tty', 'r+') as tty:
            tty.write(q)
            tty.flush()
            return tty.readline().strip()
    except Exception:
        return ''


def find_repos():
    skip = {'Library', 'Applications', 'Movies', 'Music', 'Pictures', '.Trash', 'node_modules', '.cache', '.npm', '.cargo', '.rustup', 'go', '.git', 'Pods', 'vendor'}
    found = []
    for root, dirs, files in os.walk(HOME):
        depth = root[len(HOME):].count(os.sep)
        if '.git' in dirs and root != HOME:
            found.append(root)
            dirs[:] = []
            continue
        dirs[:] = [x for x in dirs if x not in skip and not (x.startswith('.') and x not in ('.config',))]
        if depth >= 4:
            dirs[:] = []
    rec = []
    for r in found:
        rc, out, _ = sh(['git', 'log', '-1', '--format=%ct'], cwd=r, timeout=10)
        try:
            ts = int(out.strip())
        except Exception:
            ts = 0
        rec.append((ts, r))
    rec.sort(reverse=True)
    return [r for ts, r in rec]


def setup():
    os.makedirs(D, exist_ok=True)
    os.chmod(D, 0o700)
    conf = rj(CONF, {})
    j, err = api('GET', '/v1/ping')
    if err:
        print('연결 확인 실패: ' + err)
        return 1
    conf['member'] = j.get('member') or ''
    print('연결됨: %s' % conf['member'])
    # 요약 도구 찾기(로그인 셸의 PATH 기준)
    rc, p, _ = sh(['/bin/zsh', '-lc', 'echo $PATH'], timeout=20)
    conf['path'] = p.strip() if rc == 0 else ''
    env = engine_env(conf)
    for eng, name in (('claude', 'claude'), ('codex', 'codex'), ('cursor', 'cursor-agent')):
        exe = shutil.which(name, path=env['PATH'])
        if not exe and eng == 'claude' and os.path.exists(os.path.join(HOME, '.claude', 'local', 'claude')):
            exe = os.path.join(HOME, '.claude', 'local', 'claude')
        conf[eng + '_bin'] = exe or ''
    conf.setdefault('engine', 'auto')
    have = [n for n in ('claude', 'codex', 'cursor') if conf.get(n + '_bin')]
    print('요약 도구: ' + (', '.join({'claude': 'Claude Code', 'codex': 'Codex(GPT)', 'cursor': 'Cursor CLI'}[n] for n in have) if have else '없음 — 커밋 제목으로 간단히 정리합니다'))
    # 회사 폴더
    pre = [x for x in os.environ.get('AFWL_DIRS', '').split(':') if x]
    if pre:
        dirs = [norm(x) for x in pre if os.path.isdir(os.path.expanduser(x))]
    elif conf.get('dirs') and os.environ.get('AFWL_KEEP_DIRS'):
        dirs = conf['dirs']
    else:
        repos = find_repos()[:40]
        print('\n회사 일을 하는 폴더만 고릅니다. 고른 폴더 밖의 작업(개인 프로젝트, 개인 대화)은 읽지도 보내지도 않습니다.')
        for i, r in enumerate(repos, 1):
            print('  %2d. %s' % (i, r.replace(HOME, '~')))
        ans = tty_input('\n회사 폴더 번호를 쉼표로 적으세요 (예: 1,3). 목록에 없는 폴더는 경로로 적어도 됩니다: ')
        dirs = []
        for tok in [x.strip() for x in ans.split(',') if x.strip()]:
            if tok.isdigit() and 1 <= int(tok) <= len(repos):
                dirs.append(repos[int(tok) - 1])
            elif os.path.isdir(os.path.expanduser(tok)):
                dirs.append(norm(tok))
        if not dirs:
            print('고른 폴더가 없습니다. 설치를 멈춥니다. 다시 실행해서 회사 폴더를 고르세요.')
            return 1
    conf['dirs'] = sorted(set(dirs))
    ex = conf.get('exclude') or list(DEFAULT_EXCLUDE)
    add = os.environ.get('AFWL_EXCLUDE', '')
    if not add and not os.environ.get('AFWL_DIRS'):
        add = tty_input('개인 일이라 빼야 할 단어가 있으면 쉼표로 적으세요 (개인 프로젝트 이름 등, 없으면 Enter): ')
    for w in [x.strip() for x in add.split(',') if x.strip()]:
        if w not in ex:
            ex.append(w)
    conf['exclude'] = ex
    conf['version'] = VERSION
    wj(CONF, conf)
    print('\n회사 폴더 %d곳: %s' % (len(conf['dirs']), ', '.join(x.replace(HOME, '~') for x in conf['dirs'])))
    print('제외 단어: ' + ', '.join(ex))
    return 0


def status():
    conf, st = rj(CONF, {}), rj(STATE, {})
    print(json.dumps({'member': conf.get('member'), 'dirs': conf.get('dirs'), 'exclude': conf.get('exclude'), 'engine': conf.get('engine'),
                      'tools': {k: conf.get(k + '_bin') for k in ('claude', 'codex', 'cursor')}, 'last_run': st.get('last_run'), 'last_result': st.get('last_result')}, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    a = sys.argv[1:] or ['--run']
    if '--setup' in a:
        sys.exit(setup())
    if '--status' in a:
        sys.exit(status())
    if '--dry-run' in a:
        sys.exit(run(dry=True))
    sys.exit(run())
