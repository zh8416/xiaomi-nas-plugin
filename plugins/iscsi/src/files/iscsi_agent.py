#!/usr/bin/env python3
"""Root-side apply agent for the iSCSI Target control plugin (Xiaomi Smart Storage).

This file is the ONLY component that changes system state. It is installed by
installer/deploy.sh into /data/minas/iscsi-target/ (root:root, 0755 dir) and is
invoked by cron every ~15s, by @reboot and by the Xiaomi boot-check hook.

It NEVER trusts the plugin account: the desired configuration written by the
non-privileged CGI is validated here again before anything is applied. It drives
the user-space `tgtd` binary via `tgtadm` (the device kernel has no LIO target
support), manages the systemd service that keeps tgtd alive, and publishes a
read-only status file for the CGI. No network listener, no arbitrary command
API, no plugin-provided shell.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

BASE = Path('/data/minas/iscsi-target')       # static program files only
BIN_DIR = BASE / 'bin'
DATA_ROOT = Path('/data/minas/plugins/data')
LOADER = BIN_DIR / 'ld-musl-aarch64.so.1'
TGTD = BIN_DIR / 'tgtd'
TGTADM = BIN_DIR / 'tgtadm'
# Runtime state/lock live on the merged storage pool (cfs), NOT on the small
# internal root/tmpfs partitions. /nas/pool0/cache is the NAS's own cache area
# backed by the 15T merged disk, so state survives reboots without consuming
# the 306M root or the 1.9G tmpfs.
STATE_DIR = Path('/nas/pool0/cache/iscsi')
STATE_FILE = STATE_DIR / 'state.json'
EFFECTIVE = STATE_DIR / 'effective.json'
REGISTRATION = STATE_DIR / 'registration.json'
LOCK_FILE = STATE_DIR / 'agent.lock'
WWW_ROOT = Path('/data/plugin/www')
LIST_DIR = Path('/data/plugin')
SERVICE = 'iscsi-target.service'
SERVICE_UNIT = Path('/etc/systemd/system/' + SERVICE)
BOOT_DIR = Path('/etc/systemd/system/minas.boot_check.service.d')
BOOT_CONF = BOOT_DIR / '90-iscsi-target.conf'
CRON = Path('/etc/cron.d/iscsi-target')

PORT = 3260                 # tgtd iSCSI listen port is compiled/default; fixed here.
IO_THREADS = 4              # validated 4-thread setting from field tuning.
TID_MIN, TID_MAX = 1, 64
LUN_MIN, LUN_MAX = 1, 255   # tgtd reserves LUN 0 for the controller; data LUNs start at 1
SIZE_MIN_GB, SIZE_MAX_GB = 1, 16384
USER_RE = re.compile(r'^u[0-9]+$')
IQN_RE = re.compile(r'^iqn\.[0-9]{4}-[0-9]{2}\.[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?:[A-Za-z0-9:.-]+$')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')
POOL_RE = re.compile(r'^pool[0-9]+$')
# A LUN directory is a relative path inside the user's own pool tree. Unicode
# (Chinese folder names) and multiple segments are allowed; the path must not
# start with '/' and must not contain NUL. Traversal is rejected separately.
DIR_RE = re.compile(r'^[^/\x00][^\x00]{0,254}$')
DEFAULT_LUN_DIR = 'data/ISCSI'
CHAP_USER_RE = re.compile(r'^[A-Za-z0-9]{1,32}$')
CHAP_SECRET_RE = re.compile(r'^[A-Za-z0-9]{12,16}$')

DEFAULTS = {
    'revision': 0,
    'global': {'enabled': True, 'ioThreads': IO_THREADS},
    'targets': [],
}


def log(message):
    try:
        subprocess.run(['logger', '-t', 'iscsi-agent', message], timeout=5, check=False)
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


def load_desired():
    """Pick the newest valid desired-state file owned by its own NAS account."""
    candidates = []
    users = system_users()
    for path in sorted(DATA_ROOT.glob('u[0-9]*/iscsi/etc/config.json')):
        user = path.parent.parent.parent.name
        if not USER_RE.fullmatch(user):
            continue
        try:
            info = path.stat()
            if info.st_uid != users.get(user, -1):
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


def load_commands(users):
    """Read one-shot UI requests (e.g. disconnect session) from user-owned etc.

    The plugin account may only place a request inside its own data tree. The
    agent verifies ownership and re-validates the command before execution, so
    the request file is a mailbox, never a command channel.
    """
    commands = []
    for path in sorted(DATA_ROOT.glob('u[0-9]*/iscsi/etc/command.json')):
        user = path.parent.parent.parent.name
        if not USER_RE.fullmatch(user):
            continue
        try:
            info = path.stat()
            if path.is_symlink() or info.st_uid != users.get(user, -1):
                log('command ownership mismatch: ' + str(path))
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            log('invalid command ' + str(path) + ': ' + str(exc))
            continue
        if isinstance(data, dict):
            commands.append((user, path, data))
    return commands


def process_commands(commands, nexus):
    """Apply validated one-shot commands. Returns the last result for the UI."""
    live = {(n.get('tid'), n.get('sid')) for n in nexus if n.get('sid') is not None}
    result = None
    for user, path, command in commands:
        action = command.get('action')
        rid = command.get('requestId')
        if not isinstance(rid, str) or not rid or len(rid) > 64:
            rid = '—'
        if action != 'disconnect_session':
            result = {'requestId': rid, 'ok': False, 'message': '未知请求'}
        else:
            tid, sid = command.get('tid'), command.get('sid')
            valid = (not isinstance(tid, bool) and isinstance(tid, int) and TID_MIN <= tid <= TID_MAX
                     and not isinstance(sid, bool) and isinstance(sid, int) and 1 <= sid <= 65535)
            # The target must belong to THIS account: read that account's own
            # desired config, never the global winner, so no cross-user kicks.
            own = {}
            if valid:
                try:
                    own = json.loads((DATA_ROOT / user / 'iscsi' / 'etc' / 'config.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    own = {}
            owned_tids = {t['tid'] for t in own.get('targets', [])
                          if isinstance(t, dict) and isinstance(t.get('tid'), int)}
            if valid and tid not in owned_tids:
                valid = False
            if valid and (tid, sid) not in live:
                valid = False
            if not valid:
                result = {'requestId': rid, 'ok': False, 'message': '会话不存在或已断开'}
            else:
                code, _, err = tgtadm('--op', 'delete', '--mode', 'session',
                                      '--tid', tid, '--sid', sid, timeout=20)
                if code == 0:
                    result = {'requestId': rid, 'ok': True,
                              'message': '已断开 TID %d 的会话 %d' % (tid, sid)}
                    log('disconnected sid=%d tid=%d for %s' % (sid, tid, user))
                else:
                    result = {'requestId': rid, 'ok': False,
                              'message': '断开失败：' + (err or 'tgtadm 报错')[:160]}
        try:
            path.unlink()
        except OSError:
            pass
    return result


def _backing_path(pool, name, user, directory=None):
    """Resolve the LUN image path from pool + user-chosen directory + name.

    The user may pick ANY EXISTING directory inside their own pool tree
    (e.g. "data/ISCSI" or "data/我的磁盘"). Security invariants, all enforced
    here against the untrusted plugin config:
      * directory is a RELATIVE path under /nas/<pool>/<user>/ only;
      * no absolute paths, no ".." traversal, no symlink escapes;
      * the directory must already exist and be owned by this account;
      * the image name is a simple token, never a path.
    Returns the absolute image Path, or None when any check fails.
    """
    if not isinstance(pool, str) or not POOL_RE.fullmatch(pool):
        return None
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return None
    if not USER_RE.fullmatch(user or ''):
        return None
    if directory is None or directory == '':
        directory = DEFAULT_LUN_DIR
    if not isinstance(directory, str) or not DIR_RE.fullmatch(directory):
        return None
    root = Path('/nas') / pool / user
    if not root.is_dir():
        return None
    directory = directory.strip('/')
    if any(part in ('', '.', '..') for part in directory.split('/')):
        return None
    parent = root / directory
    try:
        resolved_root = root.resolve(strict=True)
        resolved = parent.resolve(strict=True)   # must already exist (user pre-created it)
    except OSError:
        return None
    # Must stay strictly inside this account's pool tree.
    if resolved != resolved_root and resolved_root not in resolved.parents:
        return None
    # Ownership must be this account (uid/gid), never root or another user.
    try:
        stat = resolved.stat()
        expect_uid = system_users().get(user)
        if expect_uid is None or stat.st_uid != expect_uid:
            return None
    except OSError:
        return None
    return resolved / (name + '.img')


def validate(desired, users):
    """Strictly validate desired state. Returns (config, problems)."""
    problems = []
    config = {
        'revision': desired.get('revision', 0) if isinstance(desired.get('revision'), int) else 0,
        'global': {'enabled': True, 'ioThreads': IO_THREADS},
        'targets': [],
    }
    glob = desired.get('global', {})
    if not isinstance(glob, dict):
        problems.append('global 字段无效')
    else:
        enabled = glob.get('enabled', True)
        if not isinstance(enabled, bool):
            problems.append('总开关必须为布尔值')
        else:
            config['global']['enabled'] = enabled
        threads = glob.get('ioThreads', IO_THREADS)
        if isinstance(threads, bool) or not isinstance(threads, int) or not (1 <= threads <= 16):
            problems.append('IO 线程数须为 1-16 的整数')
        else:
            config['global']['ioThreads'] = threads

    targets = desired.get('targets', [])
    if not isinstance(targets, list) or len(targets) > TID_MAX:
        problems.append('targets 字段无效或数量超限')
        return None, problems
    seen_tid, seen_iqn = set(), set()
    for idx, item in enumerate(targets):
        if not isinstance(item, dict):
            problems.append('target #%d 无效' % (idx + 1))
            continue
        tid = item.get('tid')
        if isinstance(tid, bool) or not isinstance(tid, int) or not (TID_MIN <= tid <= TID_MAX):
            problems.append('target #%d 的 TID 无效' % (idx + 1))
            continue
        if tid in seen_tid:
            problems.append('TID %d 重复' % tid)
            continue
        seen_tid.add(tid)
        name = item.get('name', '')
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            problems.append('TID %d 名称无效' % tid)
            continue
        iqn = item.get('iqn', '')
        if not isinstance(iqn, str) or not IQN_RE.fullmatch(iqn):
            problems.append('TID %d 的 IQN 无效' % tid)
            continue
        if iqn in seen_iqn:
            problems.append('IQN 重复')
            continue
        seen_iqn.add(iqn)
        enabled = item.get('enabled', True)
        if not isinstance(enabled, bool):
            problems.append('TID %d 启用状态无效' % tid)
            continue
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
        clean_acl = []
        for initiator in acl:
            if not isinstance(initiator, str) or not IQN_RE.fullmatch(initiator):
                problems.append('TID %d 的 initiator IQN 无效' % tid)
                break
            clean_acl.append(initiator)
        else:
            luns = item.get('luns', [])
            if not isinstance(luns, list) or len(luns) > 16:
                problems.append('TID %d 的 LUN 列表无效或超限' % tid)
                continue
            seen_lun = set()
            clean_luns = []
            lun_ok = True
            for lun_item in luns:
                if not isinstance(lun_item, dict):
                    problems.append('TID %d 的 LUN 项无效' % tid)
                    lun_ok = False
                    break
                lun = lun_item.get('lun')
                if isinstance(lun, bool) or not isinstance(lun, int) or not (LUN_MIN <= lun <= LUN_MAX):
                    problems.append('TID %d 的 LUN 编号无效' % tid)
                    lun_ok = False
                    break
                if lun in seen_lun:
                    problems.append('TID %d 的 LUN 编号重复' % tid)
                    lun_ok = False
                    break
                seen_lun.add(lun)
                size = lun_item.get('sizeGB')
                if isinstance(size, bool) or not isinstance(size, int) or not (SIZE_MIN_GB <= size <= SIZE_MAX_GB):
                    problems.append('LUN %d 容量无效（1-16384 GB）' % lun)
                    lun_ok = False
                    break
                pool = lun_item.get('pool', 'pool0')
                name = lun_item.get('name', '')
                directory = lun_item.get('dir', DEFAULT_LUN_DIR)
                real = _backing_path(pool, name, desired.get('_owner', ''), directory)
                if not real:
                    problems.append('LUN %d 的磁盘目录无效或不属于该用户（目录须预先创建）' % lun)
                    lun_ok = False
                    break
                clean_luns.append({'lun': lun, 'sizeGB': size, 'pool': pool, 'name': name,
                                   'dir': directory, 'path': str(real), '_real': str(real)})
            if not lun_ok:
                continue
            config['targets'].append({
                'tid': tid, 'name': name, 'iqn': iqn, 'enabled': enabled,
                'chapEnabled': chap_enabled,
                'chapUser': chap_user if chap_enabled else '',
                'chapSecret': chap_secret if chap_enabled else '',
                'aclMode': acl_mode, 'acl': clean_acl if acl_mode == 'custom' else [],
                'luns': clean_luns,
            })
    return config, problems


def tgtadm(*args, timeout=30):
    return run([str(LOADER), str(TGTADM), '--lld', 'iscsi'] + [str(a) for a in args], timeout=timeout)


def show_targets():
    """Parse current target list from tgtadm into targets + nexus details."""
    code, out, _ = tgtadm('--op', 'show', '--mode', 'target')
    result = {}
    nexus = []
    if code:
        return result, nexus
    current = None
    last_lun = None
    section = ''
    pending_initiator = None
    for line in out.splitlines():
        match = re.match(r'^Target (\d+): (\S+)', line)
        if match:
            current = {'tid': int(match.group(1)), 'iqn': match.group(2),
                       'luns': set(), 'acl': set(), 'accounts': set(),
                       'sessions': 0, 'sids': set()}
            result[current['tid']] = current
            last_lun = None
            section = ''
            continue
        if current is None:
            continue
        if line.strip().startswith('I_T nexus information:'):
            section = 'nexus'; continue
        if line.strip().startswith('LUN information:'):
            section = 'lun'; continue
        if line.strip().startswith('Account information:'):
            section = 'account'; continue
        if line.strip().startswith('ACL information:'):
            section = 'acl'; continue
        if 'I_T nexus:' in line:
            sid_match = re.search(r'I_T nexus:\s*(\d+)\b', line)
            sid = int(sid_match.group(1)) if sid_match else 0
            current['sids'].add(sid)
            current['sessions'] += 1
            pending_initiator = {'tid': current['tid'], 'sid': sid,
                                 'target': current['iqn'], 'initiator': '', 'ip': ''}
            nexus.append(pending_initiator)
            continue
        im = re.match(r'^\s+Initiator:\s+(\S+)', line)
        if im and pending_initiator is not None:
            pending_initiator['initiator'] = im.group(1)
            continue
        ipm = re.match(r'^\s+IP Address:\s+(\S+)', line)
        if ipm and pending_initiator is not None:
            pending_initiator['ip'] = ipm.group(1)
            continue
        # A new LUN block resets the "last seen LUN" context. LUN 0 is the
        # controller stub and has Backing store path: None, so it is skipped.
        lm = re.match(r'^\s+LUN: (\d+)', line)
        if lm:
            last_lun = int(lm.group(1))
            continue
        pm = re.match(r'^\s+Backing store path: (\S+)', line)
        if pm:
            if last_lun not in (None, 0) and pm.group(1) != 'None':
                current['luns'].add(last_lun)
            continue
        stripped = line.strip()
        if section == 'acl' and (stripped.startswith('iqn.') or stripped == 'ALL'):
            current['acl'].add(stripped)
    return result, nexus


def ensure_service(enabled, io_threads):
    """Keep the tgtd systemd service in the desired state. Returns (ok, error)."""
    if not TGTD.is_file() or not LOADER.is_file() or not TGTADM.is_file():
        return False, 'tgt 运行文件缺失'
    if not SERVICE_UNIT.is_file():
        return False, 'systemd 服务单元缺失'
    active = run(['systemctl', 'is-active', SERVICE], timeout=15)[0] == 0
    if not enabled:
        if active:
            run(['systemctl', 'stop', SERVICE], timeout=25)
        if run(['systemctl', 'is-active', SERVICE], timeout=15)[0] == 0:
            return False, '服务仍在运行'
        return True, ''
    # Enabled: start if down; on-change thread count requires restart, handled
    # by comparing the applied ioThreads in effective state (see apply()).
    if not active:
        code, _, err = run(['systemctl', 'start', SERVICE], timeout=40)
        if code:
            return False, '服务启动失败：' + err[:160]
    if run(['systemctl', 'is-active', SERVICE], timeout=15)[0] != 0:
        return False, '服务未处于运行状态'
    return True, ''


def ensure_backing(path, size_gb):
    """Create a sparse backing file if missing; never truncate an existing one."""
    if not path:
        return False, 'LUN 路径无效'
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, '无法创建 LUN 目录：' + str(exc)[:120]
    if not target.exists():
        code, _, err = run(['truncate', '-s', '%dG' % size_gb, str(target)], timeout=30)
        if code:
            return False, '创建 LUN 文件失败：' + err[:120]
    return True, ''


def account_setup(name, secret, present):
    """Create/remove a CHAP account on tgt (idempotent by name)."""
    if present:
        tgtadm('--op', 'new', '--mode', 'account', '--user', name, '--password', secret)
    else:
        tgtadm('--op', 'delete', '--mode', 'account', '--user', name)


def sync_targets(config, previous):
    """Reconcile current tgt state with desired config. Returns list of errors."""
    errors = []
    current, _ = show_targets()
    desired_by_tid = {t['tid']: t for t in config['targets']}
    # Remove targets that are no longer desired (detach LUNs/ACL/accounts first).
    for tid in list(current):
        if tid in desired_by_tid:
            continue
        tgtadm('--op', 'delete', '--mode', 'target', '--tid', tid)
    prev_targets = {}
    if isinstance(previous, dict):
        prev_targets = {t.get('tid'): t for t in previous.get('effective', {}).get('targets', [])
                        if isinstance(t, dict)}
    for t in config['targets']:
        tid = t['tid']
        exists = tid in current
        prev = prev_targets.get(tid, {})
        if not exists:
            tgtadm('--op', 'new', '--mode', target_mode(), '--tid', tid, '-T', t['iqn'])
        # CHAP account: reconcile when enabled or when credentials changed.
        chap_key = (t['chapEnabled'], t['chapUser'], t['chapSecret'])
        prev_chap = (bool(prev.get('chapEnabled')), prev.get('chapUser', ''), prev.get('chapSecret', ''))
        if t['chapEnabled']:
            if not prev_chap[0] or prev_chap[1:] != chap_key[1:]:
                account_setup(t['chapUser'], t['chapSecret'], False)
                account_setup(t['chapUser'], t['chapSecret'], True)
                tgtadm('--op', 'bind', '--mode', 'account', '--tid', tid, '--user', t['chapUser'])
        elif prev_chap[0] and prev_chap[1]:
            tgtadm('--op', 'unbind', '--mode', 'account', '--tid', tid, '--user', prev_chap[1])
            account_setup(prev_chap[1], prev_chap[2], False)
        # LUNs: add new ones, remove those no longer present.
        cur_luns = current.get(tid, {}).get('luns', set())
        desired_luns = {l['lun'] for l in t['luns']}
        for lun in sorted(cur_luns - desired_luns):
            tgtadm('--op', 'delete', '--mode', 'logicalunit', '--tid', tid, '--lun', lun)
        for l in t['luns']:
            if l['lun'] not in cur_luns:
                ok, err = ensure_backing(l.get('_real'), l['sizeGB'])
                if not ok:
                    errors.append('TID %d LUN %d：%s' % (tid, l['lun'], err))
                    continue
                tgtadm('--op', 'new', '--mode', 'logicalunit', '--tid', tid, '--lun', l['lun'],
                       '-b', l.get('_real', ''))
        # ACL: bind ALL or per-initiator IQN.
        mode_changed = prev.get('aclMode') != t['aclMode']
        if mode_changed or not exists:
            if prev.get('aclMode') == 'all':
                tgtadm('--op', 'unbind', '--mode', 'target', '--tid', tid, '-I', 'ALL')
            for initiator in prev.get('acl', []):
                tgtadm('--op', 'unbind', '--mode', 'target', '--tid', tid, '-I', initiator)
            if t['aclMode'] == 'all':
                tgtadm('--op', 'bind', '--mode', 'target', '--tid', tid, '-I', 'ALL')
            else:
                for initiator in t['acl']:
                    tgtadm('--op', 'bind', '--mode', 'target', '--tid', tid, '-I', initiator)
        # Enable/disable: a disabled target is removed from tgt, but stays in
        # desired config so it can be re-created without losing its LUN file.
        if not t['enabled'] and exists:
            tgtadm('--op', 'delete', '--mode', 'target', '--tid', tid)
    return errors


def target_mode():
    return 'target'


def service_state():
    code, out, _ = run(['systemctl', 'is-active', SERVICE], timeout=15)
    return code == 0 and out == 'active'


def listening_ports():
    result = []
    try:
        for line in Path('/proc/net/tcp').read_text(encoding='utf-8').splitlines()[1:]:
            parts = line.split()
            local = parts[1]
            state = parts[3]
            port = int(local.split(':')[1], 16)
            if port == PORT and state == '0A':
                result.append('0.0.0.0:%d' % port)
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in Path('/proc/net/tcp6').read_text(encoding='utf-8').splitlines()[1:]:
            parts = line.split()
            if parts[3] == '0A' and int(parts[1].split(':')[1], 16) == PORT:
                result.append('[::]:%d' % PORT)
    except (OSError, ValueError, IndexError):
        pass
    return result


def ensure_registration():
    """Re-create the plugin registration entry if the user removed it."""
    try:
        reg = json.loads(REGISTRATION.read_text(encoding='utf-8'))
        user, entry = reg['user'], reg['entry']
        list_path = LIST_DIR / (user + '.list')
        if not list_path.is_file():
            return 'registration list missing'
        data = json.loads(list_path.read_text(encoding='utf-8'))
        if data.get('iscsi') != entry:
            data['iscsi'] = entry
            atomic(list_path, json.dumps(data, ensure_ascii=False, indent=1) + '\n', 0o644)
        www = WWW_ROOT / user / 'iscsi'
        if not www.is_symlink():
            www.parent.mkdir(parents=True, exist_ok=True)
            if www.exists():
                import shutil
                shutil.rmtree(www)
            home = Path('/home') / user / 'plugin' / 'iscsi'
            www.symlink_to(home / 'src' / 'ui')
        return ''
    except Exception as exc:
        return 'registration self-heal failed: ' + str(exc)


def apply():
    errors = []
    desired, owner, source = load_desired()
    # Inject the owning account so path validation is scoped to that user.
    desired['_owner'] = owner or ''
    users = system_users()
    config, problems = validate(desired, users)
    if config is None or problems:
        errors = problems or ['期望配置校验失败']
        config = json.loads(EFFECTIVE.read_text(encoding='utf-8')) \
            if EFFECTIVE.is_file() else dict(DEFAULTS)
        log('invalid desired config, keeping last effective: ' + '; '.join(errors))
    previous = {}
    if STATE_FILE.is_file():
        try:
            previous = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            previous = {}
    # Use the unmasked effective config (root-only) for reconciliation. The
    # public state.json masks CHAP secrets, so comparing against it would
    # rebuild accounts on every cycle.
    prev_effective = {}
    if EFFECTIVE.is_file():
        try:
            prev_effective = json.loads(EFFECTIVE.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            prev_effective = {}
    prev_effective_wrapped = {'effective': prev_effective}

    # Apply global enable + IO threads. Thread count change needs a restart.
    prev_glob = prev_effective.get('global', {})
    threads_changed = prev_glob.get('ioThreads') != config['global']['ioThreads']
    if config['global']['enabled'] and threads_changed and service_state():
        run(['systemctl', 'restart', SERVICE], timeout=40)
    ok, err = ensure_service(config['global']['enabled'], config['global']['ioThreads'])
    if not ok:
        errors.append(err)

    if config['global']['enabled']:
        for message in sync_targets(config, prev_effective_wrapped):
            errors.append(message)

    # One-shot UI requests (session disconnect) are validated and executed here
    # only after the target configuration has been reconciled.
    command_result = None
    try:
        command_result = process_commands(load_commands(users), show_targets()[1])
    except Exception as exc:
        log('command processing failed: ' + str(exc))

    effective_text = json.dumps(config, ensure_ascii=False, indent=1) + '\n'
    if not EFFECTIVE.is_file() or EFFECTIVE.read_text(encoding='utf-8') != effective_text:
        atomic(EFFECTIVE, effective_text, 0o600)

    healed = ensure_registration()
    applied_at = (datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                  if not previous or previous.get('appliedRevision') != config['revision']
                  else previous.get('appliedAt', '—'))
    targets_view = []
    current, nexus = show_targets()
    for t in config['targets']:
        live = current.get(t['tid'], {})
        targets_view.append({
            'tid': t['tid'], 'name': t['name'], 'iqn': t['iqn'],
            'enabled': t['enabled'] and t['tid'] in current,
            'chapEnabled': t['chapEnabled'], 'chapUser': t['chapUser'],
            'aclMode': t['aclMode'], 'acl': t['acl'],
            'luns': [{'lun': l['lun'], 'sizeGB': l['sizeGB'], 'dir': l.get('dir', DEFAULT_LUN_DIR),
                      'path': l['path']} for l in t['luns']],
            'sessions': live.get('sessions', 0),
        })
    state = {
        'ok': not errors,
        'appliedAt': applied_at,
        'appliedRevision': config['revision'],
        'desiredRevision': desired.get('revision', 0) if isinstance(desired, dict) else 0,
        'pending': desired.get('revision', 0) != config['revision'],
        'configOwner': owner,
        'configSource': source,
        'effective': config,
        'targets': targets_view,
        'nexus': nexus,
        'service': {'active': service_state(), 'port': PORT,
                    'ioThreads': config['global']['ioThreads'], 'listening': listening_ports()},
        'errors': errors,
        'commandResult': command_result,
        'limits': {
            'port': PORT, 'portFixed': True,
            'ioThreadsRange': [1, 16], 'tidRange': [TID_MIN, TID_MAX],
            'sizeRangeGB': [SIZE_MIN_GB, SIZE_MAX_GB],
            'applyIntervalSeconds': 15,
            'kernelLio': False,
            'note': '内核无 LIO target 支持，使用用户态 tgtd；端口固定 3260；LUN 为稀疏文件（Thin）。',
        },
        'registrationHealed': healed,
    }
    # Secrets must never leak into the read-only status file.
    for t in state['targets']:
        t.pop('chapSecret', None)
    if 'effective' in state:
        for t in state['effective'].get('targets', []):
            if 'chapSecret' in t:
                t['chapSecret'] = '***' if t['chapSecret'] else ''
    if state != previous:
        atomic(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=1) + '\n', 0o644)
    return state


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ('apply', 'status'):
        raise SystemExit('usage: iscsi_agent.py apply|status')
    BASE.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if sys.argv[1] == 'status':
        print(STATE_FILE.read_text(encoding='utf-8') if STATE_FILE.is_file() else '{}')
        return
    import fcntl
    lock_fd = os.open(str(LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        print('ISCSI_AGENT_SKIP: another apply cycle is running')
        return
    try:
        state = apply()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    if state['errors']:
        print('ISCSI_AGENT_ERROR: ' + '; '.join(state['errors']))
    else:
        print('ISCSI_AGENT_OK revision=%d targets=%d service=%s' %
              (state['appliedRevision'], len(state['targets']), state['service']['active']))


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as error:
        log('agent crashed: ' + str(error))
        print('ISCSI_AGENT_CRASH: ' + str(error))
        raise SystemExit(1)
