#!/usr/bin/env python3
# BEGIN SHARED ONLINE UPDATE CGI
import sys as _update_sys
from pathlib import Path as _UpdatePath
_update_sys.dont_write_bytecode = True
_update_sys.path.insert(0, str(_UpdatePath(__file__).resolve().parent.parent / 'files'))
from online_update_cgi import intercept as _online_update_intercept
_online_update_intercept('iscsi')
# END SHARED ONLINE UPDATE CGI
"""iSCSI Target control plugin: read-only inspection + user-owned desired state.

Runs entirely as the NAS account. Never calls sudo, never changes /etc, never
starts a service. System changes are performed by the root apply agent after
it re-validates the desired state written here.
"""
import json
import os
import pwd
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs
sys.dont_write_bytecode = True

UI = Path(__file__).resolve().parent
STATE = Path('/nas/pool0/cache/iscsi/state.json')
USER_RE = re.compile(r'^u[0-9]+$')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')
POOL_RE = re.compile(r'^pool[0-9]+$')
IQN_RE = re.compile(r'^iqn\.[0-9]{4}-[0-9]{2}\.[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?:[A-Za-z0-9:.-]+$')
DIR_RE = re.compile(r'^[^/\x00][^\x00]{0,254}$')
DEFAULT_LUN_DIR = 'data/ISCSI'
CHAP_USER_RE = re.compile(r'^[A-Za-z0-9]{1,32}$')
CHAP_SECRET_RE = re.compile(r'^[A-Za-z0-9]{12,16}$')


def iqn_prefix():
    """Derive the IQN authority from this device's hostname (fresh-install safe).

    Never hardcode a specific NAS hostname: a plugin packaged for one machine
    must produce a valid, machine-specific IQN after a clean install elsewhere.
    """
    try:
        host = Path('/proc/sys/kernel/hostname').read_text(encoding='utf-8').strip().lower()
    except OSError:
        host = ''
    host = re.sub(r'[^a-z0-9-]', '-', host).strip('-') or 'nas'
    return 'iqn.%s.local.%s' % (datetime.now().strftime('%Y-%m'), host)
TID_MIN, TID_MAX = 1, 64
LUN_MIN, LUN_MAX = 0, 255
SIZE_MIN_GB, SIZE_MAX_GB = 1, 16384
DEFAULTS = {'revision': 0, 'global': {'enabled': True, 'ioThreads': 4}, 'targets': []}


def output(data, mime='application/json; charset=utf-8'):
    print('Content-Type: ' + mime + '\r\nCache-Control: no-store\r\n'
          'X-Content-Type-Options: nosniff\r\n\r\n', end='')
    if isinstance(data, bytes):
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
    elif isinstance(data, str) and mime.startswith('text/'):
        print(data, end='')
    else:
        print(json.dumps(data, ensure_ascii=False))


def identity():
    path = str(UI)
    match = re.fullmatch(r'/nas/(pool[0-9]+)/(u[0-9]+)/plugin/pluginsrc/iscsi/ui', path)
    direct = re.fullmatch(r'/home/(u[0-9]+)/plugin/iscsi/src/ui', path)
    user = match[2] if match else (direct[1] if direct else '')
    if not user or pwd.getpwuid(os.geteuid()).pw_name != user:
        raise ValueError('身份验证失败，请用本账号在米家 App 中打开插件')
    if match and not os.path.ismount('/nas/' + match[1]):
        raise ValueError('存储池未就绪')
    return user, (match[1] if match else 'pool0')


def safe_lun_dir(pool, user, directory, allow_root=False, allow_system_owned=False):
    """Resolve a relative LUN directory inside the user's own pool tree.

    Returns (root, resolved_path, normalized_relative) or None. Rejects any
    absolute path, traversal and symlink escape.

    Xiaomi NAS keeps a user's data root and its ``data`` folder owned by
    ``nassys`` with the user's own group (uid=900, gid=<user gid>), while
    folders the user creates are owned by the user.  For the online picker we
    must be able to browse/create inside those system-owned ancestors, so
    ``allow_system_owned`` accepts either the user or nassys as owner as long
    as the owning group is the user's.  For the final LUN backing directory
    this stays strict (user-owned) so new LUN files get the right owner.
    """
    if not isinstance(directory, str):
        return None
    directory = directory.strip('/')
    if not directory:
        if not allow_root:
            return None
        parts = []
    else:
        if not DIR_RE.fullmatch(directory):
            return None
        parts = directory.split('/')
        if any(part in ('', '.', '..') for part in parts):
            return None
    root = Path('/nas') / pool / user
    try:
        resolved_root = root.resolve(strict=True)
        resolved = (root / directory).resolve(strict=True)
    except OSError:
        return None
    if resolved != resolved_root and resolved_root not in resolved.parents:
        return None
    try:
        st = resolved.stat()
        euid, egid = os.geteuid(), os.getegid()
        if st.st_uid != euid:
            if not (allow_system_owned and st.st_gid == egid):
                return None
    except OSError:
        return None
    return root, resolved, '/'.join(parts)


def valid_lun_dir(pool, user, directory):
    """Check a user-chosen LUN directory: relative, existing, owned, in-tree."""
    return safe_lun_dir(pool, user, directory) is not None


def browse_lun_dirs(pool, user, directory):
    """List sub-directories of one LUN directory for the online picker."""
    found = safe_lun_dir(pool, user, directory, allow_root=True, allow_system_owned=True)
    if found is None:
        raise ValueError('目录不存在、无权访问或超出你的数据范围')
    root, resolved, relative = found
    entries = []
    euid, egid = os.geteuid(), os.getegid()
    for child in resolved.iterdir():
        try:
            # Symlinks are excluded: a picker must never offer an escape hatch.
            # Accept folders owned by the user or by nassys with the user's
            # group (Xiaomi's data root / data folder use the latter).
            if child.is_symlink() or not child.is_dir():
                continue
            cst = child.stat()
            if cst.st_uid != euid and not (cst.st_gid == egid):
                continue
            name = child.name
            if not isinstance(name, str) or '/' in name or '\x00' in name:
                continue
            entries.append({'name': name, 'path': (relative + '/' if relative else '') + name})
        except OSError:
            continue
    entries.sort(key=lambda item: item['name'])
    parent = relative.rsplit('/', 1)[0] if '/' in relative else ''
    return {'ok': True, 'path': relative, 'parent': parent, 'entries': entries,
            'hint': '仅列出你自己拥有、真实存在的文件夹；符号链接不可选。'}


def mkdir_lun_dir(pool, user, directory, name):
    """Create a sub-directory inside the user's own LUN directory tree."""
    if not isinstance(name, str) or not name or len(name) > 255 or name in ('.', '..') \
       or '/' in name or '\x00' in name or name.strip() != name:
        raise ValueError('文件夹名称无效（1-255 字符，不能含 / 或首尾空格）')
    found = safe_lun_dir(pool, user, directory, allow_root=True, allow_system_owned=True)
    if found is None:
        raise ValueError('上级目录不存在、无权访问或超出你的数据范围')
    root, resolved, relative = found
    target = resolved / name
    if target.exists() or target.is_symlink():
        raise ValueError('同名文件夹已存在')
    try:
        target.mkdir(mode=0o775)
        # Inherit the parent's group (nassys:<user group> on Xiaomi NAS) so the
        # new folder stays browsable and usable by this account.
        os.chown(str(target), os.geteuid(), resolved.stat().st_gid)
    except OSError as exc:
        raise ValueError('创建失败：' + str(exc)[:120])
    return {'ok': True, 'path': (relative + '/' if relative else '') + name,
            'message': '已创建文件夹 ' + name}


def home(user):
    return Path('/home') / user / 'plugin' / 'iscsi'


def owned(path, user):
    path = Path(path)
    expected = Path('/data/minas/plugins/data') / user / 'iscsi'
    real = path.resolve(strict=True)
    if real != expected and expected not in real.parents:
        raise ValueError('插件数据目录不安全')
    if path.stat().st_uid != os.geteuid():
        raise ValueError('插件数据目录属主不正确')
    return path


def state_dirs(user):
    root = home(user)
    etc, var = root / 'etc', root / 'var'
    for directory in (etc, var):
        directory.mkdir(parents=True, exist_ok=True)
        owned(directory, user)
    return etc, var


def read_config(etc):
    path = etc / 'config.json'
    if path.is_symlink() or not path.is_file():
        return json.loads(json.dumps(DEFAULTS))
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('bad config')
        result = json.loads(json.dumps(DEFAULTS))
        glob = data.get('global', {})
        if isinstance(glob, dict):
            for key in ('enabled', 'ioThreads'):
                if key in glob:
                    result['global'][key] = glob[key]
        targets = data.get('targets', [])
        if isinstance(targets, list):
            result['targets'] = targets
        result['revision'] = data.get('revision', 0) if isinstance(data.get('revision'), int) else 0
        return result
    except (OSError, ValueError):
        raise ValueError('已保存的配置损坏，请重置为默认值后重新保存')


def write_config(etc, config):
    path = etc / 'config.json'
    fd, temporary = tempfile.mkstemp(prefix='.config-', dir=str(etc))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(config, stream, ensure_ascii=False, indent=1)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def audit(var, user, action, summary, result):
    path = var / 'audit.log'
    entry = {'at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
             'user': user, 'action': action, 'summary': summary, 'result': result}
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + '\n')


def read_state():
    try:
        if not STATE.is_file():
            return None
        return json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError, PermissionError):
        return None


def validate_config(payload, user, pool):
    """Validate the incoming desired config. Mirrors agent-side rules."""
    problems = []
    glob = payload.get('global', {})
    if not isinstance(glob, dict):
        raise ValueError('global 字段无效')
    enabled = glob.get('enabled', True)
    threads = glob.get('ioThreads', 4)
    if not isinstance(enabled, bool):
        problems.append('总开关必须为布尔值')
    if isinstance(threads, bool) or not isinstance(threads, int) or not (1 <= threads <= 16):
        problems.append('IO 线程数须为 1-16 的整数')
    targets = payload.get('targets', [])
    if not isinstance(targets, list) or len(targets) > TID_MAX:
        raise ValueError('targets 字段无效或数量超限')
    seen_tid, seen_iqn, clean = set(), set(), []
    for item in targets:
        if not isinstance(item, dict):
            problems.append('存在无效的 target')
            continue
        tid = item.get('tid')
        if isinstance(tid, bool) or not isinstance(tid, int) or not (TID_MIN <= tid <= TID_MAX) or tid in seen_tid:
            problems.append('TID 无效或重复')
            continue
        seen_tid.add(tid)
        name = item.get('name', '')
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            problems.append('TID %d 名称无效（字母数字开头，1-32 位）' % tid)
            continue
        iqn = item.get('iqn', '')
        if not isinstance(iqn, str) or not IQN_RE.fullmatch(iqn):
            problems.append('TID %d 的 IQN 格式无效' % tid)
            continue
        if iqn in seen_iqn:
            problems.append('IQN 不能重复')
            continue
        seen_iqn.add(iqn)
        chap_enabled = item.get('chapEnabled', False)
        chap_user = item.get('chapUser', '')
        chap_secret = item.get('chapSecret', '')
        if not isinstance(chap_enabled, bool):
            problems.append('TID %d 的 CHAP 开关无效' % tid)
            continue
        if chap_enabled:
            if not isinstance(chap_user, str) or not CHAP_USER_RE.fullmatch(chap_user):
                problems.append('TID %d 的 CHAP 用户名无效（1-32 位字母数字）' % tid)
                continue
            if not isinstance(chap_secret, str) or not CHAP_SECRET_RE.fullmatch(chap_secret):
                problems.append('TID %d 的 CHAP 密码无效（12-16 位字母数字）' % tid)
                continue
        acl_mode = item.get('aclMode', 'all')
        if acl_mode not in ('all', 'custom'):
            problems.append('TID %d 的 ACL 模式无效' % tid)
            continue
        acl = item.get('acl', [])
        if not isinstance(acl, list):
            problems.append('TID %d 的 ACL 列表无效' % tid)
            continue
        if any(not isinstance(x, str) or not IQN_RE.fullmatch(x) for x in acl):
            problems.append('TID %d 存在无效 initiator IQN' % tid)
            continue
        luns = item.get('luns', [])
        if not isinstance(luns, list) or len(luns) > 16:
            problems.append('TID %d 的 LUN 数量无效或超限（最多 16）' % tid)
            continue
        seen_lun, lun_ok, clean_luns = set(), True, []
        for lun_item in luns:
            if not isinstance(lun_item, dict):
                problems.append('TID %d 的 LUN 项无效' % tid)
                lun_ok = False
                break
            lun = lun_item.get('lun')
            if isinstance(lun, bool) or not isinstance(lun, int) or not (LUN_MIN <= lun <= LUN_MAX) or lun in seen_lun:
                problems.append('TID %d 的 LUN 编号无效或重复' % tid)
                lun_ok = False
                break
            seen_lun.add(lun)
            size = lun_item.get('sizeGB')
            if isinstance(size, bool) or not isinstance(size, int) or not (SIZE_MIN_GB <= size <= SIZE_MAX_GB):
                problems.append('LUN %d 容量无效（1-16384 GB）' % lun)
                lun_ok = False
                break
            lp = lun_item.get('pool', pool)
            lname = lun_item.get('name', '')
            ldir = lun_item.get('dir', DEFAULT_LUN_DIR)
            if not isinstance(lp, str) or not POOL_RE.fullmatch(lp) or not isinstance(lname, str) or not NAME_RE.fullmatch(lname):
                problems.append('LUN %d 的磁盘名称或存储池无效' % lun)
                lun_ok = False
                break
            if not valid_lun_dir(lp, user, ldir):
                problems.append('LUN %d 的磁盘目录无效：须为自己数据目录内已建好的文件夹' % lun)
                lun_ok = False
                break
            clean_luns.append({'lun': lun, 'sizeGB': size, 'pool': lp, 'name': lname, 'dir': ldir})
        if not lun_ok:
            continue
        clean.append({
            'tid': tid, 'name': name, 'iqn': iqn,
            'enabled': bool(item.get('enabled', True)),
            'chapEnabled': chap_enabled,
            'chapUser': chap_user if chap_enabled else '',
            'chapSecret': chap_secret if chap_enabled else '',
            'aclMode': acl_mode, 'acl': acl if acl_mode == 'custom' else [],
            'luns': clean_luns,
        })
    if problems:
        raise ValueError('；'.join(problems))
    return {'enabled': bool(enabled), 'ioThreads': threads, 'targets': clean}


def status(etc):
    state = read_state()
    config = read_config(etc)
    # Never expose CHAP secrets through the UI.
    if state:
        for t in state.get('targets', []):
            t.pop('chapSecret', None)
    safe_config = json.loads(json.dumps(config))
    for t in safe_config.get('targets', []):
        if 'chapSecret' in t and t['chapSecret']:
            t['chapSecret'] = '***'
    return {
        'ok': True, 'pluginVersion': '1.0.0', 'account': pwd.getpwuid(os.geteuid()).pw_name,
        'desired': safe_config, 'state': state,
        'hasState': state is not None,
        'pending': bool(state and state.get('pending')),
        'errors': (state or {}).get('errors') or [],
        'limits': (state or {}).get('limits', {
            'port': 3260, 'portFixed': True, 'ioThreadsRange': [1, 16],
            'tidRange': [TID_MIN, TID_MAX], 'sizeRangeGB': [SIZE_MIN_GB, SIZE_MAX_GB],
            'kernelLio': False, 'applyIntervalSeconds': 15,
        }),
    }


def capabilities(state):
    limits = (state or {}).get('limits', {})
    return {
        'ok': True, 'limits': limits,
        'note': ('本机内核未提供 LIO target，插件使用用户态 tgtd 提供标准 iSCSI target；'
                 '服务端口固定 3260；LUN 以稀疏文件（Thin Provisioning）形式按需占用空间；'
                 '支持 CHAP 单向认证、按 initiator IQN 的访问控制与在线会话查看。'),
    }


def main():
    action = parse_qs(os.environ.get('QUERY_STRING', '')).get('action', [''])[0]
    if not action:
        name = os.environ.get('REQUEST_URI', '/index.html').split('?')[0].split('/')[-1]
        allowed = {'app.js': ('application/javascript', True),
                   'client-bridge.js': ('application/javascript', True),
                   'style.css': ('text/css', True), 'palette.css': ('text/css', True),
                   'icon.png': ('image/png', False), 'icon.svg': ('image/svg+xml', True)}
        mime, is_text = allowed.get(name, ('text/html', True))
        content = (UI / (name if name in allowed else 'index.html')).read_bytes()
        output(content, mime + '; charset=utf-8' if is_text else mime)
        return
    user, pool = identity()
    etc, var = state_dirs(user)
    if os.environ.get('REQUEST_METHOD') != 'POST' or \
       not os.environ.get('CONTENT_TYPE', '').startswith('application/json'):
        raise ValueError('仅允许 JSON POST 请求')
    length = int(os.environ.get('CONTENT_LENGTH', '0'))
    if not 0 < length <= 262144:
        raise ValueError('请求大小无效')
    data = json.loads(sys.stdin.buffer.read(length))
    if not isinstance(data, dict):
        raise ValueError('无效请求')
    if action == 'status':
        output(status(etc))
    elif action == 'get_config':
        output({'ok': True, 'config': read_config(etc),
                'suggestIqn': '%s:%s' % (iqn_prefix(), user), 'defaultPool': pool})
    elif action == 'save_config':
        checked = validate_config(data, user, pool)
        config = {'revision': int(time.time()), 'global': {
            'enabled': checked['enabled'], 'ioThreads': checked['ioThreads']},
            'targets': checked['targets']}
        write_config(etc, config)
        audit(var, user, '保存配置',
              '总开关=%s 线程=%d Target数=%d' %
              (checked['enabled'], checked['ioThreads'], len(checked['targets'])), '已提交')
        output({'ok': True, 'revision': config['revision'], 'saved': True,
                'message': '已保存 %d 个 Target 配置；最长约 15 秒生效。' % len(checked['targets'])})
    elif action == 'reset_config':
        config = {'revision': int(time.time()),
                  'global': {'enabled': True, 'ioThreads': 4}, 'targets': []}
        write_config(etc, config)
        audit(var, user, '恢复默认', '关闭全部 Target、线程 4', '已提交')
        output({'ok': True, 'revision': config['revision'], 'saved': True,
                'message': '已恢复默认配置（无 Target），等待生效。'})
    elif action == 'browse_dir':
        output(browse_lun_dirs(pool, user, data.get('path', '')))
    elif action == 'mkdir_dir':
        result = mkdir_lun_dir(pool, user, data.get('path', ''), data.get('name', ''))
        audit(var, user, '新建文件夹', result['path'], '成功')
        output(result)
    elif action == 'disconnect_session':
        tid, sid = data.get('tid'), data.get('sid')
        if isinstance(tid, bool) or not isinstance(tid, int) or not (TID_MIN <= tid <= TID_MAX):
            raise ValueError('TID 无效')
        if isinstance(sid, bool) or not isinstance(sid, int) or not (1 <= sid <= 65535):
            raise ValueError('会话 ID 无效')
        rid = data.get('requestId')
        if not isinstance(rid, str) or not rid or len(rid) > 64 or not re.fullmatch(r'[A-Za-z0-9._-]+', rid):
            raise ValueError('请求编号无效')
        command = {'action': 'disconnect_session', 'tid': tid, 'sid': sid, 'requestId': rid}
        path = etc / 'command.json'
        fd, temporary = tempfile.mkstemp(prefix='.command-', dir=str(etc))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(command, stream, ensure_ascii=False)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        audit(var, user, '断开会话', 'TID=%d SID=%d' % (tid, sid), '已提交')
        output({'ok': True, 'requestId': rid,
                'message': '断开请求已提交，最长约 15 秒生效（断开后该 initiator 需重新连接）。'})
    elif action == 'audit':
        path = var / 'audit.log'
        items = []
        if path.is_file() and not path.is_symlink():
            for line in path.read_text(encoding='utf-8', errors='replace').splitlines()[-100:]:
                try:
                    items.append(json.loads(line))
                except ValueError:
                    continue
        output({'ok': True, 'entries': list(reversed(items))})
    elif action == 'capabilities':
        output(capabilities(read_state()))
    else:
        raise ValueError('未知操作')


try:
    main()
except Exception as exc:
    output({'ok': False, 'error': str(exc) if isinstance(exc, ValueError) else '请求失败，请稍后刷新重试'})
