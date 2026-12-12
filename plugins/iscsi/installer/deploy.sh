#!/bin/sh
# =============================================================================
# iSCSI 存储控制插件：真机部署 / 卸载（root 执行）
#
#   sh deploy.sh [--user <用户账号>] [--pool pool0] [--source <插件源码目录>]
#   sh deploy.sh uninstall [--user <用户账号>] [--pool pool0]
#
# 手动部署路径（与 webdav 插件一致）：仓库缺少发布签名私钥，无法生成
# manage.sh 所需的完整签名套件，因此使用本脚本直接安装。
#
# 安装内容严格遵循仓库运行布局：
#   入口 /home/<u>/plugin/iscsi/{INFO,scripts,src→,etc→,var→,tmp→}
#   源码 /nas/<pool>/<u>/plugin/pluginsrc/iscsi/
#   状态 /data/minas/plugins/data/<u>/iscsi/{etc,var}/
#   缓存 /nas/<pool>/<u>/plugin/plugintmp/iscsi/
#   www  /data/plugin/www/<u>/iscsi → 入口 src/ui
#   图标 /data/plugin/www/icon/iscsi.icon
#   注册 /data/plugin/<u>.list
# root 应用代理：/data/minas/iscsi-target/（root:root，目录 0755）
#   - iscsi-agent.py：每 15 秒校验并应用期望配置
#   - bin/{tgtd,tgtadm,ld-musl-aarch64.so.1,tgtd-start.sh}：用户态 iSCSI target
#   - systemd 服务 iscsi-target.service 保持 tgtd 存活（崩溃自动重启）
# 不授予插件任何 sudo，不改动系统 LUN 之外的任何配置。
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

BASE=/data/minas/iscsi-target
BIN=$BASE/bin
# Runtime state / lock on the merged storage pool (real 15T cfs disk), not on
# the 306M root partition or the 1.9G /tmp tmpfs.
STATE_DIR=/nas/pool0/cache/iscsi
HOME_DIR=/home/$USER_NAME/plugin/iscsi
SRC_DIR=/nas/$POOL/$USER_NAME/plugin/pluginsrc/iscsi
DATA_DIR=/data/minas/plugins/data/$USER_NAME/iscsi
CACHE_DIR=/nas/$POOL/$USER_NAME/plugin/plugintmp/iscsi
WWW_LINK=/data/plugin/www/$USER_NAME/iscsi
ICON=/data/plugin/www/icon/iscsi.icon

# Replace a file via rename instead of overwriting a loaded ELF in place.
# A running tgtd keeps the old inode; cp -a onto it fails with "Text file busy".
replace_file() {
    _src=$1
    _dst=$2
    _tmp="$_dst.tmp.$$"
    rm -f "$_tmp"
    cp -a "$_src" "$_tmp"
    mv -f "$_tmp" "$_dst"
}
LIST=/data/plugin/$USER_NAME.list
CRON=/etc/cron.d/iscsi-target
BOOT=/etc/systemd/system/minas.boot_check.service.d/90-iscsi-target.conf
SERVICE=/etc/systemd/system/iscsi-target.service

if [ -z "$SOURCE" ]; then
    SOURCE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
fi
[ -f "$SOURCE/INFO" ] && [ -d "$SOURCE/src/ui" ] || {
    echo "ERROR: 插件源码目录不完整：$SOURCE"; exit 1; }

uninstall() {
    echo "== 卸载 iSCSI 存储控制插件 =="
    # Stop and disable the tgtd service first (detach all sessions).
    systemctl stop iscsi-target.service 2>/dev/null || true
    systemctl disable iscsi-target.service 2>/dev/null || true
    rm -f "$SERVICE" "$CRON" "$BOOT"
    systemctl daemon-reload 2>/dev/null || true
    if [ -f "$LIST" ]; then
        python3 -B - "$LIST" <<'PY' || true
import json, sys, tempfile, os
p = sys.argv[1]
d = json.load(open(p))
d.pop('iscsi', None)
fd, t = tempfile.mkstemp(prefix='.list-', dir=os.path.dirname(p))
with os.fdopen(fd, 'w') as f:
    json.dump(d, f, ensure_ascii=False, indent=1); f.write('\n')
os.replace(t, p)
PY
    fi
    rm -f "$WWW_LINK" "$ICON"
    echo "保留的目录（含 LUN 数据，卸载不会删除）："
    echo "  $HOME_DIR"
    echo "  $SRC_DIR"
    echo "  $CACHE_DIR"
    echo "  $DATA_DIR"
    echo "  LUN 数据目录：/nas/$POOL/$USER_NAME/data/ISCSI"
    echo "已卸载。root 代理保留在 $BASE，运行状态保留在 $STATE_DIR（如需彻底清理请手动删除）。"
    echo "注意：卸载后 3260 端口将不再提供 iSCSI 服务。"
    exit 0
}
[ "$ACTION" = uninstall ] && uninstall

echo "== 0. 前置检查 =="
command -v python3 >/dev/null || { echo "ERROR: 缺少 python3"; exit 1; }
# Every runtime file must be present in a clean source tree; a partial package
# would install but leave the service unable to start on a fresh machine.
for required in \
    INFO src/ui/config src/ui/index.html src/ui/iscsi.cgi src/ui/app.js \
    src/ui/style.css src/ui/palette.css src/ui/client-bridge.js src/ui/icon.png \
    src/files/iscsi_agent.py src/files/tgtd src/files/tgtadm \
    src/files/ld-musl-aarch64.so.1 src/files/tgtd-start.sh src/files/tgtd-stop.sh \
    src/files/iscsi-target.service scripts/control; do
    [ -f "$SOURCE/$required" ] || { echo "ERROR: 源码缺少必需文件：$required"; exit 1; }
done
# LUN backing root must be a real directory inside this account's own pool tree.
[ -d "/nas/$POOL/$USER_NAME" ] || {
    echo "ERROR: 存储池账号目录不存在：/nas/$POOL/$USER_NAME"; exit 1; }
echo "  账号=$USER_NAME 存储池=$POOL 源码=$SOURCE"

echo "== 1. 目录与源码 =="
mkdir -p "$SRC_DIR" "$HOME_DIR/scripts" "$DATA_DIR/etc" "$DATA_DIR/var" "$CACHE_DIR/runtime"
# LUN backing directory: the root agent resolves this path strictly before
# creating sparse image files, so it must exist with correct ownership.
mkdir -p "/nas/$POOL/$USER_NAME/data/ISCSI"
cp -a "$SOURCE/src/." "$SRC_DIR/"
cp -a "$SOURCE/scripts/control" "$HOME_DIR/scripts/control"
chmod 755 "$HOME_DIR/scripts/control"
ln -sfn "$SRC_DIR" "$HOME_DIR/src"
ln -sfn "$DATA_DIR/etc" "$HOME_DIR/etc"
ln -sfn "$DATA_DIR/var" "$HOME_DIR/var"
ln -sfn "$CACHE_DIR" "$HOME_DIR/tmp"
ln -sfn "$HOME_DIR/INFO" "$SRC_DIR/INFO"

echo "== 2. root 应用代理与 tgtd 运行文件 =="
mkdir -p "$BIN"
# State/lock dir on merged storage: root-owned, world-traversable so the
# plugin account can read the public state.json (same model as the old BASE).
mkdir -p "$STATE_DIR"
chown root:root "$STATE_DIR"
chmod 755 "$STATE_DIR"
# Migrate state from the old on-device location on first upgrade, so an
# existing target/CHAP config is not lost when moving to merged storage.
for f in state.json effective.json registration.json; do
    if [ ! -e "$STATE_DIR/$f" ] && [ -f "$BASE/$f" ]; then
        cp -a "$BASE/$f" "$STATE_DIR/$f"
        echo "  迁移旧状态：$f"
    fi
done
chown root:root "$STATE_DIR"/*.json 2>/dev/null || true
chmod 600 "$STATE_DIR/registration.json" 2>/dev/null || true
chmod 644 "$STATE_DIR/state.json" "$STATE_DIR/effective.json" 2>/dev/null || true
# Stop the running target before overwriting binaries: a loaded ELF cannot be
# replaced ("Text file busy"). The service is restarted in step 7.
systemctl stop iscsi-target.service 2>/dev/null || true
# Use the reliable stop routine from the source tree.  busybox pkill -f cannot
# match the musl-loader process name, so ss-only cleanup left :3260 occupied
# and the next tgtd failed with "Address in use" on fresh installs.
sh "$SOURCE/src/files/tgtd-stop.sh" 2>/dev/null || true
replace_file "$SOURCE/src/files/iscsi_agent.py" "$BASE/iscsi-agent.py"
replace_file "$SOURCE/src/files/tgtd" "$BIN/tgtd"
replace_file "$SOURCE/src/files/tgtadm" "$BIN/tgtadm"
replace_file "$SOURCE/src/files/ld-musl-aarch64.so.1" "$BIN/ld-musl-aarch64.so.1"
replace_file "$SOURCE/src/files/tgtd-start.sh" "$BIN/tgtd-start.sh"
replace_file "$SOURCE/src/files/tgtd-stop.sh" "$BIN/tgtd-stop.sh"
chmod 755 "$BASE/iscsi-agent.py" "$BIN/tgtd" "$BIN/tgtadm" "$BIN/ld-musl-aarch64.so.1" "$BIN/tgtd-start.sh" "$BIN/tgtd-stop.sh"
chown -R root:root "$BASE"
# Public status dir must be traversable by the plugin account (read state.json).
chmod 755 "$BASE" "$BIN"

echo "== 3. systemd 服务（保持 tgtd 存活）=="
cp -a "$SOURCE/src/files/iscsi-target.service" "$SERVICE"
chmod 644 "$SERVICE"
systemctl daemon-reload
systemctl enable iscsi-target.service 2>/dev/null || true

echo "== 4. 注册条目与图标 =="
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
python3 -B - "$SOURCE/INFO" "$HOME_DIR/INFO" "$SOURCE/src/ui/config" "$STATE_DIR/registration.json" \
    "$ABSTRACT" "$SIZE" "$USER_NAME" "$LIST" "$POOL" <<'PY'
import json, os, sys, tempfile, time
(info_src, info_dst, config_src, reg_dst, abstract, size, user, list_path, pool) = sys.argv[1:]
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
home = '/home/%s/plugin/iscsi' % user
entry = dict(resource=dict(mpk=home + '/INFO', icon='/icon/iscsi.icon', preview=[]),
             info=info, frontend=config, install=True, upgrade=False, enable=True,
             status='running', progress='100', icon='/icon/iscsi.icon',
             changetime=int(time.time()))
data = json.load(open(list_path)) if os.path.isfile(list_path) else {}
data['iscsi'] = entry
atomic(list_path, json.dumps(data, ensure_ascii=False, indent=1) + '\n')
atomic(reg_dst, json.dumps(dict(user=user, pool=pool, entry=entry), ensure_ascii=False, indent=1) + '\n', 0o600)
PY
mkdir -p "$(dirname "$WWW_LINK")" "$(dirname "$ICON")"
ln -sfn "$HOME_DIR/src/ui" "$WWW_LINK"
cp -a "$SOURCE/src/ui/icon.png" "$ICON"

echo "== 5. 属主 =="
chown -R "$USER_NAME:$GID" "$SRC_DIR" "$HOME_DIR" "$DATA_DIR" "$CACHE_DIR"
chown "$USER_NAME:$GID" "/nas/$POOL/$USER_NAME/data/ISCSI"
chown "$USER_NAME:$GID" "$ICON" 2>/dev/null || true
chown root:root "$STATE_DIR/registration.json" "$BASE/iscsi-agent.py" 2>/dev/null || true
chmod 600 "$STATE_DIR/registration.json"

echo "== 6. 定时应用 + 开机钩子 =="
cat > "$CRON" <<'EOF'
SHELL=/bin/sh
PATH=/usr/sbin:/usr/bin:/sbin:/bin
MAILTO=""

# iSCSI 存储控制插件：保持 tgtd 存活并校验应用期望配置（约每 15 秒）。
@reboot root /usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
* * * * * root /usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
* * * * * root sleep 15; /usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
* * * * * root sleep 30; /usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
* * * * * root sleep 45; /usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
EOF
chmod 644 "$CRON"
mkdir -p "$(dirname "$BOOT")"
cat > "$BOOT" <<'EOF'
[Service]
# Ensure iSCSI target service survives Xiaomi's boot check.
ExecStartPost=-/bin/sh -c '/usr/bin/systemctl enable iscsi-target.service >/dev/null 2>&1; /usr/bin/systemctl start iscsi-target.service >/dev/null 2>&1'
ExecStartPost=-/usr/bin/python3 -B /data/minas/iscsi-target/iscsi-agent.py apply
EOF
chmod 644 "$BOOT"
systemctl daemon-reload

echo "== 7. 接管现有 PoC 状态 =="
# A single restart is enough: systemd runs ExecStop (tgtd-stop.sh), which now
# reliably kills the musl-loader process and waits for :3260 to be released
# before start.  Do NOT call tgtd-stop.sh manually here as well — a second
# kill -9 racing with Restart=always made tgtd crash (SEGV) on fresh installs.
systemctl restart iscsi-target.service 2>/dev/null || true
sleep 3

echo "== 8. 立即应用一次 =="
/usr/bin/python3 -B "$BASE/iscsi-agent.py" apply || true

echo "== 9. 验证 =="
echo "--- 注册 ---"
plugincenter -u "$USER_NAME" list 2>/dev/null | grep -m1 '"iscsi"' || echo "WARN: 未在列表中发现 iscsi"
echo "--- www 软链 ---"
readlink "$WWW_LINK"
echo "--- 图标 ---"
ls -l "$ICON"
echo "--- 原厂源码校验 ---"
runuser -u "$USER_NAME" -- /usr/bin/env LC_ALL=C LC_COLLATE=C LANG=C \
    PLUG_USER="$USER_NAME" PLUG_NAME=iscsi PLUG_HOME_DIR="$HOME_DIR" \
    PLUG_SRC_DIR="$SRC_DIR" PLUG_TMP_DIR="$HOME_DIR/tmp" \
    /usr/bin/plugin.sh verify 2>&1 | tail -3 || true
echo "--- 服务 ---"
systemctl is-active iscsi-target.service 2>&1 || true
ss -tlnp 2>/dev/null | grep ':3260' || echo "WARN: 3260 未监听（将在首个配置保存后启动 target）"
echo "--- 状态 ---"
/usr/bin/python3 -B "$BASE/iscsi-agent.py" status | head -30
echo
echo "DEPLOY DONE：在米家 App 应用市场（必要时杀 App 重进）打开「iSCSI 存储」。"
