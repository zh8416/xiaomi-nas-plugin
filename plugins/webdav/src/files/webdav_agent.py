#!/usr/bin/env python3
"""Root-side apply agent for the WebDAV control plugin (Xiaomi Smart Storage).

This file is the ONLY component that changes system state. It is installed by
installer/deploy.sh into /data/minas/webdav-sysauth/ (root:root, 0755) and is
invoked by cron every ~15s, by @reboot and by the Xiaomi boot-check hook.

It NEVER trusts the plugin account: the desired configuration written by the
non-privileged CGI is validated here again before anything is applied.
No network listener, no arbitrary command API, no plugin-provided shell.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

BASE = Path('/data/minas/webdav-sysauth')
DATA_ROOT = Path('/data/minas/plugins/data')
CONF_DIR = Path('/etc/webdav/nginx/conf.d/webdav')
WEBDAV_CONF = CONF_DIR / 'webdav.conf'
SCOPE_CONF = CONF_DIR / 'scope.conf'
ORIG_CONF = BASE / 'webdav.conf.orig'
APPLIED_CONF = BASE / 'webdav.conf.applied'
SHARED_PASSWD = BASE / 'system.passwd'
STATE_FILE = BASE / 'state.json'
PORT_OWNERS_FILE = BASE / 'port-owners.json'
REGISTRATION = BASE / 'registration.json'
WWW_ROOT = Path('/data/plugin/www')
LIST_DIR = Path('/data/plugin')
NGINX_OPTS = ['-c', '/etc/webdav/nginx/nginx.conf', '-p', '/etc/webdav/nginx']
SERVICE = 'webdav.service'
SYSTEM_PORT = 5000  # firmware-fixed HTTPS port, not configurable
PORT_MIN, PORT_MAX = 5001, 60000

# Characters that would break an nginx quoted regex or a shell command.
FORBIDDEN = set('\\"\'${}[]()*+?|;!#%<>\r\n\t') | {chr(c) for c in range(32)}
USER_RE = re.compile(r'^u[0-9]+$')
ROOT_RE = re.compile(r'^/(pool[0-9]+|usb[A-Za-z0-9_-]*)/[^/]+(?:/[^/]+)*/$')

DEFAULTS = {
    'revision': 0,
    'global': {'enabled': True, 'httpPort': 5005, 'httpsPort': 5006},
    'users': {},
}


def log(message):
    try:
        subprocess.run(['logger', '-t', 'webdav-agent', message], timeout=5, check=False)
    except Exception:
        pass


def run(args, timeout=40):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout or '').strip(), (proc.stderr or '').strip()
    except Exception as exc:
        return 1, '', str(exc)


def atomic(path, text, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(text.encode('utf-8'))
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), 0, 0)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def system_users():
    users = {}
    for line in Path('/etc/passwd').read_text(encoding='utf-8').splitlines():
        parts = line.split(':')
        if len(parts) >= 3 and USER_RE.fullmatch(parts[0]):
            users[parts[0]] = int(parts[2])
    return users


def shadow_hash(user):
    try:
        for line in Path('/etc/shadow').read_text(encoding='utf-8').splitlines():
            parts = line.split(':')
            if parts[0] == user and len(parts) > 1:
                value = parts[1]
                if not value or value.startswith(('!', '*')):
                    return None
                return value
    except OSError:
        pass
    return None


def load_desired():
    """Pick the newest valid desired-state file owned by its own NAS account."""
    candidates = []
    for path in sorted(DATA_ROOT.glob('u[0-9]*/webdav/etc/config.json')):
        user = path.parent.parent.parent.name
        if not USER_RE.fullmatch(user):
            continue
        try:
            info = path.stat()
            if info.st_uid != system_users().get(user, -1):
                log('desired config ownership mismatch: ' + str(path))
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('revision'), int):
                candidates.append((data['revision'], user, data, str(path)))
        except (OSError, ValueError) as exc:
            log('invalid desired config ' + str(path) + ': ' + str(exc))
    if not candidates:
        return dict(DEFAULTS), None, None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, user, data, path = candidates[-1]
    return data, user, path


def nginx_regex(prefix):
    """Backslash-free PCRE literal: only '.' needs a character class."""
    return ''.join('[.]' if char == '.' else char for char in prefix)


def all_listen_ports():
    """Ports in LISTEN state, from the kernel table (root, no shell)."""
    result = set()
    for source in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            for line in Path(source).read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and fields[3] == '0A':
                    result.add(int(fields[1].rsplit(':', 1)[1], 16))
        except (OSError, ValueError):
            continue
    return result


def current_webdav_ports():
    """Ports the WebDAV service itself currently owns (never a conflict)."""
    result = {SYSTEM_PORT}
    for key in ('http_port', 'https_port'):
        code, value, _ = run(['uci', '-q', 'get', 'webdav_share.global.' + key], timeout=10)
        if code == 0 and value.isdigit():
            result.add(int(value))
    return result


def validate(desired, users):
    errors = []
    if not isinstance(desired, dict):
        return None, ['期望配置格式无效']
    revision = desired.get('revision', 0)
    if not isinstance(revision, int) or revision < 0 or revision > 2 ** 31:
        errors.append('版本号无效')
    glob = desired.get('global', {})
    if not isinstance(glob, dict):
        return None, ['全局配置格式无效']
    enabled = glob.get('enabled', True)
    if not isinstance(enabled, bool):
        errors.append('总开关必须为布尔值')
    ports = {}
    for key, default in (('httpPort', 5005), ('httpsPort', 5006)):
        value = glob.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or not (PORT_MIN <= value <= PORT_MAX):
            errors.append('%s 必须是 %d~%d 的整数' % (key, PORT_MIN, PORT_MAX))
        elif value == SYSTEM_PORT:
            errors.append('%s 不能占用系统固定的 %d 端口' % (key, SYSTEM_PORT))
        else:
            ports[key] = value
    if len(ports) == 2 and ports['httpPort'] == ports['httpsPort']:
        errors.append('HTTP 与 HTTPS 端口不能相同')
    if len(ports) == 2 and ports['httpPort'] != ports['httpsPort']:
        occupied = all_listen_ports()
        self_ports = current_webdav_ports()
        for label, value in (('HTTP', ports['httpPort']), ('HTTPS', ports['httpsPort'])):
            if value in occupied and value not in self_ports:
                errors.append('%s 端口 %d 已被其它服务占用，请更换或在插件中点击「检测端口冲突」'
                              % (label, value))
    raw_users = desired.get('users', {})
    if not isinstance(raw_users, dict) or len(raw_users) > 64:
        return None, ['账号配置格式无效或数量超限']
    clean_users = {}
    for name, setting in raw_users.items():
        if not USER_RE.fullmatch(name) or name not in users:
            errors.append('账号不存在或格式无效：' + str(name)[:40])
            continue
        if not isinstance(setting, dict):
            errors.append('账号配置格式无效：' + name)
            continue
        user_enabled = setting.get('enabled', True)
        if not isinstance(user_enabled, bool):
            errors.append('账号开关必须为布尔值：' + name)
            continue
        root = setting.get('root', '/pool0/data/')
        # Mirror the CGI normalization so older saved configs stay valid.
        if isinstance(root, str):
            root = root.strip()
            if not root.startswith('/'):
                root = '/' + root
            while '//' in root:
                root = root.replace('//', '/')
            if not root.endswith('/'):
                root += '/'
        if not isinstance(root, str) or len(root) > 256 or not ROOT_RE.fullmatch(root):
            errors.append('根路径格式无效（需以 /pool0/.../ 开头并以 / 结尾）：' + name)
            continue
        if '..' in root or any(char in FORBIDDEN for char in root):
            errors.append('根路径包含不允许的字符：' + name)
            continue
        prefix = root[:-1]
        if user_enabled:
            resolved = Path('/home/' + name + prefix)
            try:
                real = resolved.resolve(strict=True)
            except (OSError, RuntimeError):
                errors.append('根路径目录不存在：' + name + ' ' + root)
                continue
            real_text = str(real)
            if not real_text.startswith('/nas/pool') and not real_text.startswith('/mnt/usb'):
                errors.append('根路径必须位于本账号存储池内：' + name)
                continue
            if '/%s/' % name not in real_text and not real_text.startswith('/mnt/usb'):
                errors.append('根路径不能指向其他账号的数据：' + name)
                continue
        clean_users[name] = {'enabled': user_enabled, 'root': root, 'prefix': prefix}
    if errors:
        return None, errors
    return {
        'revision': revision,
        'global': {'enabled': enabled, 'httpPort': ports.get('httpPort', 5005),
                   'httpsPort': ports.get('httpsPort', 5006)},
        'users': clean_users,
    }, []


def effective_users(config, users):
    result = {}
    for name in sorted(users):
        setting = config['users'].get(name, {})
        enabled = setting.get('enabled', True)
        root = setting.get('root', '/pool0/data/')
        prefix = setting.get('prefix', root[:-1])
        result[name] = {
            'enabled': enabled,
            'root': root,
            'prefix': prefix,
            'hasPassword': shadow_hash(name) is not None,
        }
    return result


def write_password_files(config, users):
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, item in users.items():
        value = shadow_hash(name)
        if not item['enabled'] or not value:
            target = CONF_DIR / (name + '.passwd')
            if target.exists():
                target.unlink()
            continue
        lines.append('%s:%s' % (name, value))
        atomic(CONF_DIR / (name + '.passwd'), '%s:%s\n' % (name, value), 0o644)
    for path in CONF_DIR.glob('u[0-9]*.passwd'):
        if path.stem not in users or not users[path.stem]['enabled']:
            path.unlink()
    text = '\n'.join(lines) + ('\n' if lines else '')
    if not SHARED_PASSWD.exists() or SHARED_PASSWD.read_text(encoding='utf-8') != text:
        atomic(SHARED_PASSWD, text, 0o644)
        return True
    return False


def write_scope_conf(users, enabled):
    """Per-user URL scope guard + mapping of the empty/root path to that root.

    The firmware's original webdav.conf short-circuited unauthenticated requests
    with `return 451` in the rewrite phase, so auth_basic never ran and clients
    never received a WWW-Authenticate challenge. Our generated location always
    reaches auth_basic; this include only restricts *which paths* an
    authenticated account may use.
    """
    rules = ['# Generated by the WebDAV control plugin. Do not edit by hand.',
             'set $dav_key "$remote_user:$uri";',
             'set $dav_ok 0;',
             # No credentials: fall through to auth_basic -> 401 + WWW-Authenticate
             # so standard NAS clients (Synology / fnOS ...) retry with a password.
             'if ($remote_user = "") { set $dav_ok 1; }']
    if enabled:
        for name, item in users.items():
            if not item['enabled'] or not item['hasPassword']:
                continue
            prefix = item['prefix']
            root = item['root']
            exact = '%s:%s' % (name, prefix)
            pattern = '^%s:%s/' % (name, nginx_regex(prefix))
            # A client that leaves the path blank still probes "/". Rewrite it
            # internally to this account's configured root; no 3xx redirect.
            rules.append('if ($dav_key = "%s:/") { set $dav_ok 1; rewrite ^ "%s" break; }'
                         % (name, root))
            rules.append('if ($dav_key = "%s") { set $dav_ok 1; }' % exact)
            rules.append('if ($dav_key ~ "%s") { set $dav_ok 1; }' % pattern)
    rules.append('if ($dav_ok = 0) { return 403; }')
    text = '\n'.join(rules) + '\n'
    if not SCOPE_CONF.exists() or SCOPE_CONF.read_text(encoding='utf-8') != text:
        atomic(SCOPE_CONF, text, 0o644)
        return True
    return False


DAV_LOCATION_TEMPLATE = '''# Generated by the WebDAV control plugin. Do not edit by hand.
# Firmware original: /data/minas/webdav-sysauth/webdav.conf.orig
# The original config returned 451 in the rewrite phase, before auth_basic,
# which prevented mainstream WebDAV clients from ever receiving a 401
# challenge. This location always reaches auth_basic.
location / {
    include __SCOPE__;

    add_header 'DAV' '1,2' always;
    add_header 'Allow' 'GET,HEAD,PUT,DELETE,MKCOL,COPY,MOVE,PROPFIND,OPTIONS,LOCK,UNLOCK' always;
    add_header 'Cache-Control' 'no-cache' always;
    add_header 'X-Content-Type-Options' 'nosniff' always;

    auth_basic "Xiaomi NAS WebDAV";
    auth_basic_user_file __PASSWD__;

    root /home/$remote_user/;
    client_body_buffer_size 10M;

    types { application/vnd.apple.mpegurl m3u8; video/mp2t ts; }

    set $dest $http_destination;
    if (-d $request_filename) { rewrite ^(.*[^/])$ $1/; set $dest $dest/; }
    if ($request_method ~ MKCOL) { rewrite ^(.*[^/])$ $1/ break; }
    if ($request_method ~ (MOVE|COPY)) { more_set_input_headers 'Destination: $dest'; }

    error_page 404 = @transcode_404;
}
location @transcode_404 { return 404; }
'''


def write_webdav_conf(enabled):
    if not ORIG_CONF.is_file():
        if WEBDAV_CONF.is_file():
            shutil.copy2(WEBDAV_CONF, ORIG_CONF)
        else:
            raise ValueError('原厂 webdav.conf 备份缺失，无法生成配置')
    if not enabled:
        text = ('# Generated by the WebDAV control plugin: service disabled.\n'
                'location / { return 503 "WebDAV disabled by administrator\\n"; }\n'
                'location @transcode_404 { return 404; }\n')
    else:
        text = (DAV_LOCATION_TEMPLATE.replace('__SCOPE__', str(SCOPE_CONF))
                .replace('__PASSWD__', str(SHARED_PASSWD)))
    if not WEBDAV_CONF.exists() or WEBDAV_CONF.read_text(encoding='utf-8') != text:
        atomic(WEBDAV_CONF, text, 0o644)
        return True
    return False


def apply_uci(config):
    glob = config['global']
    wanted = {'enabled': '1' if glob['enabled'] else '0', 'http_enabled': '1',
              'http_port': str(glob['httpPort']), 'https_enabled': '1',
              'https_port': str(glob['httpsPort'])}
    current = {}
    for key in wanted:
        code, value, _ = run(['uci', '-q', 'get', 'webdav_share.global.' + key], timeout=10)
        current[key] = value if code == 0 else None
    server = Path('/etc/webdav/nginx/sites-available/webdav_share_server')
    text = server.read_text(encoding='utf-8') if server.is_file() else ''
    server_ok = ('listen %d;' % glob['httpPort'] in text and
                 'listen %d ssl' % glob['httpsPort'] in text)
    share_link = Path('/etc/webdav/nginx/sites-enabled/webdav_share_server')
    system_link = Path('/etc/webdav/nginx/sites-enabled/webdav_server')
    links_ok = (share_link.is_symlink() == bool(glob['enabled'])) and \
               (not glob['enabled'] or system_link.is_symlink())
    code, core, _ = run(['uci', '-q', 'get', 'webdav_system.core.enabled'], timeout=10)
    core_ok = code == 0 and core == wanted['enabled']
    if all(current[key] == wanted[key] for key in wanted) and server_ok and links_ok and core_ok:
        return False  # Idle cycle: nothing to write.
    commands = [
        ['uci', 'set', 'webdav_share.global.enabled=%s' % ('1' if glob['enabled'] else '0')],
        ['uci', 'set', 'webdav_share.global.http_enabled=1'],
        ['uci', 'set', 'webdav_share.global.http_port=%d' % glob['httpPort']],
        ['uci', 'set', 'webdav_share.global.https_enabled=1'],
        ['uci', 'set', 'webdav_share.global.https_port=%d' % glob['httpsPort']],
        ['uci', 'set', 'webdav_system.core.enabled=%s' % ('1' if glob['enabled'] else '0')],
        ['uci', 'commit', 'webdav_share'],
        ['uci', 'commit', 'webdav_system'],
    ]
    for command in commands:
        code, _, error = run(command, timeout=15)
        if code:
            raise ValueError('UCI 写入失败：' + ' '.join(command) + ' ' + error[:120])
    code, out, error = run(['nas', 'call', 'webdav_mgr.sh', 'init_config'], timeout=40)
    if code:
        raise ValueError('端口模板生成失败：' + (error or out)[:160])
    # The 5000 HTTPS server is firmware-managed; make sure its link survives.
    if glob['enabled']:
        link = Path('/etc/webdav/nginx/sites-enabled/webdav_server')
        target = Path('/etc/webdav/nginx/sites-available/webdav_server')
        if not link.exists() and target.is_file():
            link.symlink_to(target)
    return True


def write_port_owners():
    """Publish LISTEN port -> process name for the CGI conflict checker.

    The CGI runs as a normal u account and cannot inspect root-owned sockets;
    this root-side map (0644, read-only) gives it a useful process name.
    Written only when it actually changes, so idle cycles stay quiet.
    """
    inodes = {}
    for source in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            for line in Path(source).read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and fields[3] == '0A':
                    port = int(fields[1].rsplit(':', 1)[1], 16)
                    if 1024 <= port <= 65535:
                        inodes.setdefault(port, fields[9])
        except (OSError, ValueError):
            continue
    by_inode = {}
    try:
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / 'comm').read_text(encoding='utf-8', errors='replace').strip()[:40]
            except OSError:
                comm = ''
            try:
                links = list((entry / 'fd').iterdir())
            except OSError:
                continue
            for link in links:
                try:
                    target = link.readlink().as_posix()
                    if target.startswith('socket:[') and target.endswith(']'):
                        by_inode[target[8:-1]] = comm
                except OSError:
                    continue
    except OSError:
        pass
    result = {str(port): by_inode.get(inode, '') for port, inode in sorted(inodes.items())}
    text = json.dumps(result, ensure_ascii=False, sort_keys=True) + '\n'
    if not PORT_OWNERS_FILE.is_file() or PORT_OWNERS_FILE.read_text(encoding='utf-8') != text:
        atomic(PORT_OWNERS_FILE, text, 0o644)


def ensure_registration():
    """Self-heal the App entry after a firmware / app-market refresh."""
    if not REGISTRATION.is_file():
        return None
    try:
        record = json.loads(REGISTRATION.read_text(encoding='utf-8'))
        user = record['user']
        if not USER_RE.fullmatch(user):
            return None
        home = Path('/home/%s/plugin/webdav' % user)
        info = json.loads((home / 'INFO').read_text(encoding='utf-8'))
        frontend = json.loads((home / 'src/ui/config').read_text(encoding='utf-8'))
        registry = LIST_DIR / (user + '.list')
        data = json.loads(registry.read_text(encoding='utf-8')) if registry.is_file() else {}
        previous = data.get('webdav') or {}
        entry = dict(previous or record.get('entry', {}),
                     resource=dict(mpk=str(home / 'INFO'), icon='/icon/webdav.icon', preview=[]),
                     info=info, frontend=frontend, install=True, upgrade=False,
                     progress='100', icon='/icon/webdav.icon')
        keys = ('resource', 'info', 'frontend', 'install', 'upgrade', 'progress', 'icon')
        if not previous or any(previous.get(key) != entry.get(key) for key in keys):
            entry['changetime'] = int(time.time())
            data['webdav'] = entry
            atomic(registry, json.dumps(data, ensure_ascii=False, indent=1) + '\n', 0o644)
        link = WWW_ROOT / user / 'webdav'
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            if link.exists():
                shutil.rmtree(link)
            link.symlink_to(home / 'src/ui')
        icon = WWW_ROOT / 'icon' / 'webdav.icon'
        if not icon.is_file() and (home / 'src/ui/icon.png').is_file():
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(home / 'src/ui/icon.png', icon)
        return 'registration refreshed'
    except Exception as exc:
        log('registration self-heal failed: ' + str(exc))
        return None


def service_state():
    code, out, _ = run(['systemctl', 'is-active', SERVICE], timeout=10)
    return out.strip() == 'active' if code == 0 else False


def listening_ports(config):
    """Only report the ports this plugin manages; avoid stale/foreign ports."""
    glob = config['global']
    wanted = {SYSTEM_PORT, glob['httpPort'], glob['httpsPort']}
    result = set()
    for source in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            for line in Path(source).read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 3 and fields[3] == '0A':
                    port = int(fields[1].rsplit(':', 1)[1], 16)
                    if port in wanted:
                        result.add(port)
        except OSError:
            continue
    return sorted(result)


def apply():
    errors = []
    desired, owner, source = load_desired()
    users = system_users()
    config, problems = validate(desired, users)
    if config is None or problems:
        errors = problems or ['期望配置校验失败']
        config = json.loads((BASE / 'effective.json').read_text(encoding='utf-8')) \
            if (BASE / 'effective.json').is_file() else dict(DEFAULTS)
        log('invalid desired config, keeping last effective: ' + '; '.join(errors))
    effective = effective_users(config, users)
    previous = {}
    if STATE_FILE.is_file():
        try:
            previous = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            previous = {}
    changed = False
    try:
        changed |= write_password_files(config, effective)
        changed |= write_scope_conf(effective, config['global']['enabled'])
        changed |= write_webdav_conf(config['global']['enabled'])
        code, out, error = run(['/usr/sbin/nginx', '-t'] + NGINX_OPTS, timeout=25)
        if code:
            # Roll back to the last configuration that passed nginx -t.
            if APPLIED_CONF.is_file():
                atomic(WEBDAV_CONF, APPLIED_CONF.read_text(encoding='utf-8'), 0o644)
            raise ValueError('nginx 配置校验失败，已回退：' + (error or out)[:200])
        current_conf = WEBDAV_CONF.read_text(encoding='utf-8')
        if not APPLIED_CONF.is_file() or APPLIED_CONF.read_text(encoding='utf-8') != current_conf:
            atomic(APPLIED_CONF, current_conf, 0o644)
        uci_changed = apply_uci(config)
        if uci_changed:
            # init_config rewrote the share server block; re-validate the full
            # config before any reload so a bad port template can never stop
            # the WebDAV service (the previous applied config is restored).
            code, out, error = run(['/usr/sbin/nginx', '-t'] + NGINX_OPTS, timeout=25)
            if code:
                if APPLIED_CONF.is_file():
                    atomic(WEBDAV_CONF, APPLIED_CONF.read_text(encoding='utf-8'), 0o644)
                raise ValueError('端口模板生成后 nginx 校验失败，已回退：' + (error or out)[:200])
        previous_service = previous.get('service', {}) if isinstance(previous, dict) else {}
        ports_changed = (previous_service.get('httpPort') != config['global']['httpPort'] or
                         previous_service.get('httpsPort') != config['global']['httpsPort'])
        if ports_changed:
            changed = True
        if config['global']['enabled']:
            if service_state():
                # A port-only change rewrites the share server template but
                # must still reload nginx to drop the old listening sockets.
                if changed:
                    run(['systemctl', 'reload', SERVICE], timeout=25)
            else:
                code, _, error = run(['systemctl', 'start', SERVICE], timeout=40)
                if code:
                    raise ValueError('WebDAV 服务启动失败：' + error[:160])
        else:
            run(['systemctl', 'stop', SERVICE], timeout=25)
        effective_path = BASE / 'effective.json'
        effective_text = json.dumps(config, ensure_ascii=False, indent=1) + '\n'
        if not effective_path.is_file() or effective_path.read_text(encoding='utf-8') != effective_text:
            atomic(effective_path, effective_text, 0o644)
    except Exception as exc:
        errors.append(str(exc))
        log('apply failed: ' + str(exc))

    healed = ensure_registration()
    try:
        write_port_owners()
    except Exception as exc:
        log('port owner map failed: ' + str(exc))
    ports = listening_ports(config)
    glob = config['global']
    applied_at = (datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                  if changed or errors or not previous else previous.get('appliedAt', '—'))
    state = {
        'ok': not errors,
        'appliedAt': applied_at,
        'appliedRevision': config.get('revision', 0),
        'desiredRevision': desired.get('revision', 0) if isinstance(desired, dict) else 0,
        'pending': desired.get('revision', 0) != config.get('revision', 0),
        'configOwner': owner,
        'configSource': source,
        'effective': config,
        'users': {
            name: {
                'enabled': item['enabled'],
                'root': item['root'],
                'hasPassword': item['hasPassword'],
                'url': 'https://<NAS_IP>:%d%s' % (glob['httpsPort'], item['root']),
                'httpUrl': 'http://<NAS_IP>:%d%s' % (glob['httpPort'], item['root']),
            } for name, item in effective.items()
        },
        'service': {'active': service_state(), 'fixedHttpsPort': SYSTEM_PORT,
                    'httpPort': glob['httpPort'], 'httpsPort': glob['httpsPort'],
                    'listening': ports},
        'errors': errors,
        'limits': {
            'fixedPort': SYSTEM_PORT,
            'portRange': [PORT_MIN, PORT_MAX],
            'rootPrefix': '/pool0/data/（或同账号其它 pool/usb 一级目录）',
            'applyIntervalSeconds': 15,
            'logSource': '/var/log/nginx/webdav_access.log',
            'logRotation': '20 MiB，保留 1 份（原厂 logrotate）',
        },
        'registrationHealed': healed,
    }
    # Idle cycles do not rewrite persistent storage.
    if state != previous:
        atomic(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=1) + '\n', 0o644)
    return state


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ('apply', 'status'):
        raise SystemExit('usage: webdav_agent.py apply|status')
    BASE.mkdir(parents=True, exist_ok=True)
    if sys.argv[1] == 'status':
        print(STATE_FILE.read_text(encoding='utf-8') if STATE_FILE.is_file() else '{}')
        return
    import fcntl
    lock_fd = os.open('/run/webdav-agent.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        print('WEBDAV_AGENT_SKIP: another apply cycle is running')
        return
    try:
        state = apply()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    if state['errors']:
        print('WEBDAV_AGENT_ERROR: ' + '; '.join(state['errors']))
    else:
        print('WEBDAV_AGENT_OK revision=%d ports=%s' %
              (state['appliedRevision'], state['service']['listening']))


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as error:
        log('agent crashed: ' + str(error))
        print('WEBDAV_AGENT_CRASH: ' + str(error))
        raise SystemExit(1)
