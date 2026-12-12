#!/usr/bin/env python3
# BEGIN SHARED ONLINE UPDATE CGI
import sys as _update_sys
from pathlib import Path as _UpdatePath
_update_sys.dont_write_bytecode = True
_update_sys.path.insert(0, str(_UpdatePath(__file__).resolve().parent.parent / 'files'))
from online_update_cgi import intercept as _online_update_intercept
_online_update_intercept('webdav')
# END SHARED ONLINE UPDATE CGI
"""WebDAV control plugin: read-only system inspection + user-owned desired state.

Runs entirely as the NAS account. Never calls sudo, never changes /etc, never
starts a service. System changes are performed by the root apply agent after
it validates the desired state written here.
"""
import gzip
import json
import os
import pwd
import re
import socket
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote
sys.dont_write_bytecode = True

UI = Path(__file__).resolve().parent
STATE = Path('/data/minas/webdav-sysauth/state.json')
ACCESS_LOG = Path('/var/log/nginx/webdav_access.log')
USER_RE = re.compile(r'^u[0-9]+$')
ROOT_RE = re.compile(r'^/(pool[0-9]+|usb[A-Za-z0-9_-]*)/[^/]+(?:/[^/]+)*/$')
FORBIDDEN = set('\\"\'${}[]()*+?|;!#%<>\r\n\t') | {chr(c) for c in range(32)}
LOG_RE = re.compile(
    r'^(?P<src>\S+) - (?P<user>\S+) \[(?P<time>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>\S+) (?P<proto>[^"]+)" '
    r'(?P<status>\d{3}) (?P<size>\S+) "(?P<agent>[^"]*)" '
    r'req_time=(?P<duration>\S+)')
PORT_MIN, PORT_MAX, FIXED_PORT = 5001, 60000, 5000
DEFAULTS = {'revision': 0,
            'global': {'enabled': True, 'httpPort': 5005, 'httpsPort': 5006},
            'users': {}}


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
    match = re.fullmatch(r'/nas/(pool[0-9]+)/(u[0-9]+)/plugin/pluginsrc/webdav/ui', path)
    direct = re.fullmatch(r'/home/(u[0-9]+)/plugin/webdav/src/ui', path)
    user = match[2] if match else (direct[1] if direct else '')
    if not user or pwd.getpwuid(os.geteuid()).pw_name != user:
        raise ValueError('身份验证失败，请用本账号在米家 App 中打开插件')
    if match and not os.path.ismount('/nas/' + match[1]):
        raise ValueError('存储池未就绪')
    return user


def home(user):
    return Path('/home') / user / 'plugin' / 'webdav'


def owned(path, user):
    """etc/var are canonical layout symlinks; anything else is a redirect."""
    path = Path(path)
    expected = Path('/data/minas/plugins/data') / user / 'webdav'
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
            result['global'].update({k: glob[k] for k in ('enabled', 'httpPort', 'httpsPort') if k in glob})
        if isinstance(data.get('users'), dict):
            result['users'] = data['users']
        result['revision'] = data.get('revision', 0) if isinstance(data.get('revision'), int) else 0
        return result
    except (OSError, ValueError):
        raise ValueError('已保存的配置损坏，请重置为默认值后重新保存')


def system_users():
    result = {}
    for line in Path('/etc/passwd').read_text(encoding='utf-8').splitlines():
        parts = line.split(':')
        if len(parts) > 2 and USER_RE.fullmatch(parts[0]):
            result[parts[0]] = {'uid': int(parts[2]), 'home': parts[5]}
    return result


def normalize_root(value, name):
    """Accept the paths people actually type (no leading/trailing slash)."""
    if not isinstance(value, str):
        raise ValueError('根路径格式无效：' + name)
    root = value.strip()
    if not root.startswith('/'):
        root = '/' + root
    while '//' in root:
        root = root.replace('//', '/')
    if not root.endswith('/'):
        root += '/'
    if len(root) > 256 or not ROOT_RE.fullmatch(root):
        raise ValueError('根路径格式无效（需形如 /pool0/data/ 或 /pool0/data/子目录/）：' + name)
    if '..' in root or any(char in FORBIDDEN for char in root):
        raise ValueError('根路径包含不允许的字符（.. 或特殊符号）：' + name)
    return root


def listen_map():
    """LISTEN port -> socket inode, from the kernel tables (no root needed)."""
    result = {}
    for source in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            for line in Path(source).read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and fields[3] == '0A':
                    port = int(fields[1].rsplit(':', 1)[1], 16)
                    result.setdefault(port, fields[9])
        except (OSError, ValueError):
            continue
    return result


def socket_owner(inode):
    """Best-effort process name for a listening socket."""
    if not inode or inode == '0':
        return ''
    needle = 'socket:[%s]' % inode
    try:
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            fds = entry / 'fd'
            try:
                for link in fds.iterdir():
                    try:
                        if link.readlink().as_posix() == needle:
                            return (entry / 'comm').read_text(encoding='utf-8', errors='replace').strip()[:40]
                    except OSError:
                        continue
            except OSError:
                continue
    except OSError:
        pass
    return ''


def reserved_plugin_ports():
    """Ports other plugins have persisted even if not listening right now."""
    result = {}
    root = Path('/data/minas/plugins/data')
    try:
        for path in list(root.glob('u[0-9]*/*/etc/ports.env')) + list(root.glob('u[0-9]*/*/var/*.port')):
            try:
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            plugin = path.parent.parent.name
            for value in re.findall(r'\b(\d{2,5})\b', text):
                number = int(value)
                if 1024 <= number <= 65535:
                    result.setdefault(number, plugin)
    except OSError:
        pass
    return result


def inspect_ports(http_port, https_port):
    state = read_state() or {}
    service = state.get('service', {}) if isinstance(state, dict) else {}
    self_ports = {FIXED_PORT, service.get('httpPort'), service.get('httpsPort')}
    listening = listen_map()
    reserved = reserved_plugin_ports()
    try:
        owners = json.loads(Path('/data/minas/webdav-sysauth/port-owners.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        owners = {}
    results = []
    for label, value in (('HTTP', http_port), ('HTTPS', https_port)):
        item = {'label': label, 'port': value}
        if isinstance(value, int) and value == FIXED_PORT:
            results.append(dict(item, state='invalid',
                                message='%s 端口 %d 是固件固定的系统端口，不能配置' % (label, FIXED_PORT)))
            continue
        if not isinstance(value, int) or isinstance(value, bool) or not (PORT_MIN <= value <= PORT_MAX):
            results.append(dict(item, state='invalid',
                                message='%s 端口 %s 超出允许范围 %d~%d' % (label, value, PORT_MIN, PORT_MAX)))
            continue
        if value in self_ports:
            results.append(dict(item, state='self',
                                message='%s 端口 %d 是当前 WebDAV 正在使用的端口，可以直接保留' % (label, value)))
            continue
        if value in listening:
            owner = (socket_owner(listening[value]) or owners.get(str(value)) or '其它服务/系统进程')
            results.append(dict(item, state='occupied', owner=owner,
                                message='%s 端口 %d 已被占用（%s），请换一个端口' % (label, value, owner)))
            continue
        if value in reserved:
            results.append(dict(item, state='reserved', owner=reserved[value],
                                message='%s 端口 %d 已被「%s」插件预留，建议避开' % (label, value, reserved[value])))
            continue
        results.append(dict(item, state='free',
                            message='%s 端口 %d 空闲，可以使用' % (label, value)))
    if http_port == https_port and isinstance(http_port, int):
        results.append({'label': '重复', 'port': http_port, 'state': 'invalid',
                        'message': 'HTTP 与 HTTPS 端口不能相同'})
    safe = all(item['state'] in ('free', 'self') for item in results)
    return {'ok': True, 'safe': safe, 'results': results,
            'portRange': [PORT_MIN, PORT_MAX], 'fixedPort': FIXED_PORT,
            'note': '检测依据：内核监听表 /proc/net/tcp* 与其它插件已保存的端口配置；'
                    '当前 WebDAV 自身端口不计为冲突。'}


def validate_config(payload):
    glob = payload.get('global', {})
    if not isinstance(glob, dict):
        raise ValueError('全局配置格式无效')
    enabled = glob.get('enabled', True)
    if not isinstance(enabled, bool):
        raise ValueError('总开关必须为开或关')
    ports = {}
    for key, label in (('httpPort', 'HTTP 端口'), ('httpsPort', 'HTTPS 端口')):
        value = glob.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or not (PORT_MIN <= value <= PORT_MAX):
            raise ValueError('%s 必须是 %d~%d 的整数' % (label, PORT_MIN, PORT_MAX))
        if value == FIXED_PORT:
            raise ValueError('%s 不能占用系统固定的 %d 端口' % (label, FIXED_PORT))
        ports[key] = value
    if ports['httpPort'] == ports['httpsPort']:
        raise ValueError('HTTP 与 HTTPS 端口不能相同')
    inspection = inspect_ports(ports['httpPort'], ports['httpsPort'])
    occupied = [row['message'] for row in inspection['results'] if row['state'] == 'occupied']
    if occupied:
        raise ValueError('端口已被占用，未保存：' + '；'.join(occupied) +
                         '。请点击「检测端口冲突」查看后更换端口。')
    users = system_users()
    current = pwd.getpwuid(os.geteuid()).pw_name
    raw = payload.get('users', {})
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ValueError('账号配置格式无效或数量超限')
    clean = {}
    for name, setting in raw.items():
        if not USER_RE.fullmatch(str(name)) or name not in users:
            raise ValueError('账号不存在或格式无效：%s' % str(name)[:40])
        if not isinstance(setting, dict) or not isinstance(setting.get('enabled', True), bool):
            raise ValueError('账号开关格式无效：' + name)
        root = normalize_root(setting.get('root', '/pool0/data/'), name)
        enabled_user = setting.get('enabled', True)
        # This CGI runs as one u account: it cannot stat another account's
        # private pool directory (EACCES). Only verify its own root here;
        # the root apply agent verifies every account's path afterwards.
        if enabled_user and name == current:
            try:
                exists = Path('/home/' + name + root[:-1]).is_dir()
            except OSError:
                raise ValueError('根路径目录不可访问：%s %s' % (name, root))
            if not exists:
                raise ValueError('根路径目录不存在：%s %s' % (name, root))
        clean[name] = {'enabled': enabled_user, 'root': root}
    return {'enabled': enabled, 'httpPort': ports['httpPort'],
            'httpsPort': ports['httpsPort'], 'users': clean}


def write_config(etc, config):
    path = etc / 'config.json'
    fd, temporary = tempfile.mkstemp(prefix='.config.json-', dir=str(etc))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write((json.dumps(config, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
            os.fchmod(stream.fileno(), 0o600)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def audit(var, user, action, summary, result):
    entry = {'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'account': user,
             'action': action, 'summary': summary, 'result': result}
    path = var / 'audit.log'
    lines = []
    if path.is_file() and not path.is_symlink():
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()[-199:]
    lines.append(json.dumps(entry, ensure_ascii=False))
    fd, temporary = tempfile.mkstemp(prefix='.audit.log-', dir=str(var))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(('\n'.join(lines) + '\n').encode('utf-8'))
            os.fchmod(stream.fileno(), 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_state():
    if not STATE.is_file():
        return None
    try:
        return json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def status(etc):
    state = read_state()
    return {
        'ok': True, 'pluginVersion': '1.0.0', 'account': pwd.getpwuid(os.geteuid()).pw_name,
        'desired': read_config(etc), 'state': state,
        'users': sorted(system_users()), 'hasState': state is not None,
        'pending': bool(state and state.get('pending')),
        'errors': (state or {}).get('errors') or [],
        'limits': {
            'fixedPort': FIXED_PORT, 'portRange': [PORT_MIN, PORT_MAX],
            'applyIntervalSeconds': 15, 'logSource': str(ACCESS_LOG),
            'permissionModel': 'CGI 以本账号运行，无 sudo / 无权限组件；系统变更由 root 应用代理校验后执行',
        },
    }


def log_files():
    files = [ACCESS_LOG] if ACCESS_LOG.is_file() else []
    for path in sorted(ACCESS_LOG.parent.glob(ACCESS_LOG.name + '-*'))[-3:]:
        if path.is_file():
            files.append(path)
    return files


def parse_logs(limit, account, keyword, result_filter, kind):
    entries = []
    for path in log_files():
        try:
            opener = gzip.open if path.suffix == '.gz' else open
            with opener(path, 'rt', encoding='utf-8', errors='replace') as stream:
                lines = stream.readlines()[-4000:]
        except (OSError, EOFError):
            continue
        for line in lines:
            match = LOG_RE.match(line.strip())
            if not match:
                continue
            item = match.groupdict()
            method = item['method']
            code = int(item['status'])
            try:
                decoded_path = unquote(item['path'])
            except Exception:
                decoded_path = item['path']
            anonymous = item['user'] == '-'
            if account == '__authenticated' and anonymous:
                continue
            if account == '__anonymous' and not anonymous:
                continue
            if account and account not in ('all', '__authenticated', '__anonymous') and item['user'] != account:
                continue
            if keyword and keyword.lower() not in decoded_path.lower():
                continue
            if result_filter == 'success' and not (200 <= code < 300):
                continue
            if result_filter == 'denied' and code not in (401, 403, 451):
                continue
            if result_filter == 'error' and code < 400:
                continue
            access_kind = 'connection' if method in ('PROPFIND', 'OPTIONS', 'HEAD', 'LOCK', 'UNLOCK') else 'file'
            if kind == 'connection' and access_kind != 'connection':
                continue
            if kind == 'file' and access_kind != 'file':
                continue
            try:
                stamp = datetime.strptime(item['time'], '%d/%b/%Y:%H:%M:%S %z').timestamp()
            except ValueError:
                stamp = 0
            entries.append({
                'time': item['time'], 'account': item['user'] if item['user'] != '-' else '(未认证)',
                'source': item['src'], 'method': method, 'path': decoded_path,
                'status': code,
                'result': '成功' if code < 300 else ('拒绝' if code in (401, 403, 451) else '失败'),
                'duration': item['duration'], 'kind': access_kind, '_stamp': stamp,
            })
    entries.sort(key=lambda row: row['_stamp'], reverse=True)
    for item in entries:
        item.pop('_stamp', None)
    try:
        limit = max(1, min(int(limit), 300))
    except (TypeError, ValueError):
        limit = 120
    return entries[:limit]


def logs_csv(entries):
    rows = ['时间,账号,来源,方法,访问路径,结果,状态码,耗时(秒),类型']
    for item in entries:
        values = [item['time'], item['account'], item['source'], item['method'],
                  item['path'], item['result'], str(item['status']), item['duration'],
                  '连接/浏览' if item['kind'] == 'connection' else '文件访问']
        rows.append(','.join('"' + str(value).replace('"', '""') + '"' for value in values))
    return '\ufeff' + '\r\n'.join(rows) + '\r\n'


def selftest(state):
    config = (state or {}).get('effective', {}) or {}
    glob = config.get('global', DEFAULTS['global'])
    result = {}
    for port in (FIXED_PORT, glob.get('httpPort', 5005), glob.get('httpsPort', 5006)):
        try:
            with socket.create_connection(('127.0.0.1', int(port)), timeout=2):
                result[str(port)] = '端口可达'
        except OSError as exc:
            result[str(port)] = '不可达：' + str(exc)[:60]
    return {'ok': True, 'ports': result,
            'note': '端口可达不等于鉴权通过；请用 WebDAV 客户端以系统账号密码实际登录验证。'}


def main():
    action = parse_qs(os.environ.get('QUERY_STRING', '')).get('action', [''])[0]
    if not action:
        name = os.environ.get('REQUEST_URI', '/index.html').split('?')[0].split('/')[-1]
        allowed = {'app.js': 'application/javascript', 'client-bridge.js': 'application/javascript',
                   'style.css': 'text/css', 'palette.css': 'text/css'}
        mime = allowed.get(name, 'text/html')
        output((UI / (name if name in allowed else 'index.html')).read_bytes(), mime + '; charset=utf-8')
        return
    user = identity()
    etc, var = state_dirs(user)
    if os.environ.get('REQUEST_METHOD') != 'POST' or \
       not os.environ.get('CONTENT_TYPE', '').startswith('application/json'):
        raise ValueError('仅允许 JSON POST 请求')
    length = int(os.environ.get('CONTENT_LENGTH', '0'))
    if not 0 < length <= 65536:
        raise ValueError('请求大小无效')
    data = json.loads(sys.stdin.buffer.read(length))
    if not isinstance(data, dict):
        raise ValueError('无效请求')
    if action == 'status':
        output(status(etc))
    elif action == 'get_config':
        output({'ok': True, 'config': read_config(etc), 'users': sorted(system_users())})
    elif action == 'save_config':
        checked = validate_config(data)
        config = {'revision': int(time.time()),
                  'global': {'enabled': checked['enabled'], 'httpPort': checked['httpPort'],
                             'httpsPort': checked['httpsPort']},
                  'users': checked['users']}
        write_config(etc, config)
        roots = ['%s→%s' % (name, setting['root']) for name, setting in checked['users'].items()]
        audit(var, user, '保存配置',
              '总开关=%s HTTP=%s HTTPS=%s 账号数=%s 路径=%s' %
              (checked['enabled'], checked['httpPort'], checked['httpsPort'],
               len(checked['users']), ' / '.join(roots) or '默认'),
              '已提交')
        output({'ok': True, 'revision': config['revision'],
                'saved': config,
                'message': '已保存 %d 个账号配置（端口 %d/%d）；最长约 15 秒生效。' %
                           (len(checked['users']), checked['httpPort'], checked['httpsPort'])})
    elif action == 'reset_config':
        config = {'revision': int(time.time()),
                  'global': {'enabled': True, 'httpPort': 5005, 'httpsPort': 5006}, 'users': {}}
        write_config(etc, config)
        audit(var, user, '恢复默认', '端口 5005/5006、全部账号启用、默认根路径', '已提交')
        output({'ok': True, 'revision': config['revision'], 'saved': config,
                'message': '已恢复默认配置（端口 5005/5006、默认根路径），等待生效。'})
    elif action == 'logs':
        entries = parse_logs(data.get('limit', 120), data.get('account', 'all'),
                             data.get('keyword', ''), data.get('result', 'all'),
                             data.get('kind', 'all'))
        if data.get('format') == 'csv':
            audit(var, user, '导出日志', '导出 %d 条访问记录' % len(entries), '成功')
            output(logs_csv(entries), 'text/csv; charset=utf-8')
        else:
            unauthenticated = sum(1 for e in entries if e['account'] == '(未认证)')
            output({'ok': True, 'entries': entries, 'total': len(entries),
                    'unauthenticated': unauthenticated,
                    'source': str(ACCESS_LOG),
                    'note': '原厂日志按 20 MiB 轮转并只保留 1 份。「(未认证)」是客户端首次探测时'
                            '服务器返回 401 要求凭据，属于标准握手；若持续出现说明客户端未带凭据。'})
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
    elif action == 'check_ports':
        output(inspect_ports(data.get('httpPort'), data.get('httpsPort')))
    elif action == 'selftest':
        output(selftest(read_state()))
    elif action == 'capabilities':
        output({'ok': True, 'limits': status(etc)['limits'],
                'note': '系统 HTTPS 5000 由固件固定；5005/5006 可改成 5001~%d 的端口。'
                        '物理目录映射由固件 /home/<u>/pool0 软链固定，插件只调整每个账号'
                        '可访问的 URL 根路径；留空路径会自动映射到该账号的根路径。' % PORT_MAX})
    else:
        raise ValueError('未知操作')


try:
    main()
except Exception as exc:
    output({'ok': False, 'error': str(exc) if isinstance(exc, ValueError) else '请求失败，请稍后刷新重试'})
