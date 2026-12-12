#!/bin/sh
# =============================================================================
# WebDAV 控制插件：真机部署 / 卸载（root 执行）
#
#   sh deploy.sh [--user u184989831] [--pool pool0] [--source <插件源码目录>]
#   sh deploy.sh uninstall [--user u184989831] [--pool pool0]
#
# 这是「手动部署」路径：本仓库缺少发布签名私钥与离线内核缓存，无法生成
# manage.sh 所需的完整签名套件。源码已按九插件契约维护，取得私钥后可直接
# 用 `sh manage.sh install --plugins webdav ...` 正式安装。
#
# 安装内容严格遵循仓库运行布局：
#   入口 /home/<u>/plugin/webdav/{INFO,scripts,src→,etc→,var→,tmp→}
#   源码 /nas/<pool>/<u>/plugin/pluginsrc/webdav/
#   状态 /data/minas/plugins/data/<u>/webdav/{etc,var}/
#   缓存 /nas/<pool>/<u>/plugin/plugintmp/webdav/
#   www  /data/plugin/www/<u>/webdav → 入口 src/ui
#   图标 /data/plugin/www/icon/webdav.icon
#   注册 /data/plugin/<u>.list
# root 应用代理：/data/minas/webdav-sysauth/webdav-agent.py（不授予插件任何 sudo）
# =============================================================================
set -eu
umask 077

ACTION=install
USER_NAME=
POOL=pool0
SOURCE=
while [ "$#" -gt 0 ]; do
    case "$1" in
        uninstall) ACTION=uninstall; shift ;;
        --user) USER_NAME="$2"; shift 2 ;;
        --pool) POOL="$2"; shift 2 ;;
        --source) SOURCE="$2"; shift 2 ;;
        *) echo "未知参数：$1" >&2; exit 2 ;;
    esac
done

[ "$(id -u)" = 0 ] || { echo "ERROR: 必须以 root 执行"; exit 1; }
if [ -z "$USER_NAME" ]; then
    USER_NAME=$(awk -F: '/^u[0-9]+:/{print $1; exit}' /etc/passwd)
fi
case "$USER_NAME" in u[0-9]*) ;; *) echo "ERROR: 账号格式无效：$USER_NAME"; exit 1 ;; esac
id "$USER_NAME" >/dev/null 2>&1 || { echo "ERROR: 账号不存在：$USER_NAME"; exit 1; }
GID=$(id -g "$USER_NAME")

BASE=/data/minas/webdav-sysauth
HOME_DIR=/home/$USER_NAME/plugin/webdav
SRC_DIR=/nas/$POOL/$USER_NAME/plugin/pluginsrc/webdav
DATA_DIR=/data/minas/plugins/data/$USER_NAME/webdav
CACHE_DIR=/nas/$POOL/$USER_NAME/plugin/plugintmp/webdav
WWW_LINK=/data/plugin/www/$USER_NAME/webdav
ICON=/data/plugin/www/icon/webdav.icon
LIST=/data/plugin/$USER_NAME.list
CONF_DIR=/etc/webdav/nginx/conf.d/webdav
CRON=/etc/cron.d/webdav-sysauth
BOOT=/etc/systemd/system/minas.boot_check.service.d/90-webdav-sysauth.conf

if [ -z "$SOURCE" ]; then
    SOURCE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
fi
[ -f "$SOURCE/INFO" ] && [ -d "$SOURCE/src/ui" ] || {
    echo "ERROR: 插件源码目录不完整：$SOURCE"; exit 1; }

uninstall() {
    echo "== 卸载 WebDAV 控制插件 =="
    rm -f "$CRON" "$BOOT"
    systemctl daemon-reload 2>/dev/null || true
    if [ -f "$LIST" ]; then
        python3 -B - "$LIST" <<'PY' || true
import json, sys, tempfile, os
p = sys.argv[1]
d = json.load(open(p))
d.pop('webdav', None)
fd, t = tempfile.mkstemp(prefix='.list-', dir=os.path.dirname(p))
with os.fdopen(fd, 'w') as f:
    json.dump(d, f, ensure_ascii=False, indent=1); f.write('\n')
os.replace(t, p)
PY
    fi
    rm -f "$WWW_LINK" "$ICON"
    # Keep the plugin source/state directories: an uninstall must not remove
    # user data recursively. Print the exact paths for a conscious manual cleanup.
    echo "保留的目录（如需彻底清理请自行确认后删除）："
    echo "  $HOME_DIR"
    echo "  $SRC_DIR"
    echo "  $CACHE_DIR"
    echo "  $DATA_DIR"
    if [ -f "$BASE/webdav.conf.orig" ]; then
        cp -a "$BASE/webdav.conf.orig" "$CONF_DIR/webdav.conf"
    fi
    rm -f "$CONF_DIR/scope.conf"
    rm -f "$BASE/registration.json"
    nginx -t -c /etc/webdav/nginx/nginx.conf -p /etc/webdav/nginx >/dev/null 2>&1 && \
        systemctl restart webdav.service 2>/dev/null || true
    echo "已卸载。root 应用代理与状态文件保留在 $BASE（如需彻底清理请手动删除）。"
    exit 0
}
[ "$ACTION" = uninstall ] && uninstall

echo "== 0. 前置检查 =="
[ -f /usr/lib/systemd/system/webdav.service ] || { echo "ERROR: 该机型没有固件自带 webdav.service"; exit 1; }
[ -f "$CONF_DIR/webdav.conf" ] || { echo "ERROR: 缺少 $CONF_DIR/webdav.conf"; exit 1; }
command -v python3 >/dev/null || { echo "ERROR: 缺少 python3"; exit 1; }
echo "  账号=$USER_NAME 存储池=$POOL 源码=$SOURCE"

echo "== 1. 目录与源码 =="
mkdir -p "$SRC_DIR" "$HOME_DIR/scripts" "$DATA_DIR/etc" "$DATA_DIR/var" "$CACHE_DIR/runtime" "$BASE"
cp -a "$SOURCE/src/." "$SRC_DIR/"
cp -a "$SOURCE/scripts/control" "$HOME_DIR/scripts/control"
chmod 755 "$HOME_DIR/scripts/control"
ln -sfn "$SRC_DIR" "$HOME_DIR/src"
ln -sfn "$DATA_DIR/etc" "$HOME_DIR/etc"
ln -sfn "$DATA_DIR/var" "$HOME_DIR/var"
ln -sfn "$CACHE_DIR" "$HOME_DIR/tmp"
ln -sfn "$HOME_DIR/INFO" "$SRC_DIR/INFO"

echo "== 2. root 应用代理 =="
cp -a "$SOURCE/src/files/webdav_agent.py" "$BASE/webdav-agent.py"
chmod 755 "$BASE/webdav-agent.py"
chown root:root "$BASE/webdav-agent.py"
[ -f "$BASE/webdav.conf.orig" ] || cp -a "$CONF_DIR/webdav.conf" "$BASE/webdav.conf.orig"
rm -f "$BASE/sync-webdav-passwd.sh" "$BASE/system.passwd"

echo "== 3. 注册条目与图标 =="
ABSTRACT=$(python3 -B - "$SRC_DIR" <<'PY'
import hashlib, os, stat, sys
from pathlib import Path
base = Path(sys.argv[1]); files = []
for parent, dirs, names in os.walk(base, followlinks=False):
    for name in names:
        p = Path(parent) / name
        if stat.S_ISREG(p.lstat().st_mode):
            files.append(p)
result = hashlib.sha256()
for p in sorted(files, key=lambda p: os.fsencode(str(p))):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    result.update((h.hexdigest() + '\n').encode())
print(result.hexdigest())
PY
)
SIZE=$(python3 -B - "$SRC_DIR" <<'PY'
import os, sys
from pathlib import Path
print(sum(p.stat().st_size for p in Path(sys.argv[1]).rglob('*') if p.is_file() and not p.is_symlink()))
PY
)
python3 -B - "$SOURCE/INFO" "$HOME_DIR/INFO" "$SOURCE/src/ui/config" "$BASE/registration.json" \
    "$ABSTRACT" "$SIZE" "$USER_NAME" "$LIST" <<'PY'
import json, os, sys, tempfile, time
(info_src, info_dst, config_src, reg_dst, abstract, size, user, list_path) = sys.argv[1:]
info = json.load(open(info_src))
info.update(abstract=abstract, size=int(size), timestamp=int(time.time()),
            port='', hotplug=[], system=False, type='standard', ext={})
config = json.load(open(config_src))
def atomic(path, data, mode=0o644):
    fd, t = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '-', dir=os.path.dirname(path))
    with os.fdopen(fd, 'w') as f:
        f.write(data); f.flush(); os.fchmod(f.fileno(), mode)
    os.replace(t, path)
atomic(info_dst, json.dumps(info, ensure_ascii=False, indent=2) + '\n')
os.chmod(info_dst, 0o644)
home = '/home/%s/plugin/webdav' % user
entry = dict(resource=dict(mpk=home + '/INFO', icon='/icon/webdav.icon', preview=[]),
             info=info, frontend=config, install=True, upgrade=False, enable=True,
             status='running', progress='100', icon='/icon/webdav.icon',
             changetime=int(time.time()))
data = json.load(open(list_path)) if os.path.isfile(list_path) else {}
data['webdav'] = entry
atomic(list_path, json.dumps(data, ensure_ascii=False, indent=1) + '\n')
atomic(reg_dst, json.dumps(dict(user=user, pool='pool0', entry=entry), ensure_ascii=False, indent=1) + '\n', 0o600)
PY
mkdir -p "$(dirname "$WWW_LINK")" "$(dirname "$ICON")"
ln -sfn "$HOME_DIR/src/ui" "$WWW_LINK"
cp -a "$SOURCE/src/ui/icon.png" "$ICON"

echo "== 4. 属主 =="
chown -R "$USER_NAME:$GID" "$SRC_DIR" "$HOME_DIR" "$DATA_DIR" "$CACHE_DIR"
chown "$USER_NAME:$GID" "$ICON" 2>/dev/null || true
chown root:root "$BASE"/webdav.conf.orig "$BASE"/registration.json "$BASE"/webdav-agent.py 2>/dev/null || true
chmod 600 "$BASE/registration.json"

echo "== 5. 定时应用 + 开机钩子 =="
cat > "$CRON" <<'EOF'
SHELL=/bin/sh
PATH=/usr/sbin:/usr/bin:/sbin:/bin
MAILTO=""

# WebDAV 控制插件：校验并应用期望配置（约每 15 秒），同时自愈注册条目。
@reboot root /usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
* * * * * root /usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
* * * * * root sleep 15; /usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
* * * * * root sleep 30; /usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
* * * * * root sleep 45; /usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
EOF
chmod 644 "$CRON"
mkdir -p "$(dirname "$BOOT")"
cat > "$BOOT" <<'EOF'
[Service]
# Refresh WebDAV system config after Xiaomi's boot check.
ExecStartPost=-/usr/bin/python3 -B /data/minas/webdav-sysauth/webdav-agent.py apply
EOF
chmod 644 "$BOOT"
systemctl daemon-reload

echo "== 6. 立即应用一次 =="
/usr/bin/python3 -B "$BASE/webdav-agent.py" apply || true

echo "== 7. 验证 =="
echo "--- 注册 ---"
plugincenter -u "$USER_NAME" list 2>/dev/null | grep -m1 '"webdav"' || echo "WARN: 未在列表中发现 webdav"
echo "--- www 软链 ---"
readlink "$WWW_LINK"
echo "--- 图标 ---"
ls -l "$ICON"
echo "--- 原厂源码校验 ---"
runuser -u "$USER_NAME" -- /usr/bin/env LC_ALL=C LC_COLLATE=C LANG=C \
    PLUG_USER="$USER_NAME" PLUG_NAME=webdav PLUG_HOME_DIR="$HOME_DIR" \
    PLUG_SRC_DIR="$SRC_DIR" PLUG_TMP_DIR="$HOME_DIR/tmp" \
    /usr/bin/plugin.sh verify 2>&1 | tail -3 || true
echo "--- 状态 ---"
/usr/bin/python3 -B "$BASE/webdav-agent.py" status | head -25
echo
echo "DEPLOY DONE：在米家 App 应用市场（必要时杀 App 重进）打开「WebDAV 控制」。"
