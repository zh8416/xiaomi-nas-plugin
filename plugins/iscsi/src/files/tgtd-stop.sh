#!/bin/sh
# Stop tgtd reliably under systemd (ExecStop + KillMode=none means this script
# is solely responsible for killing the process; systemd will not do it).
#
# The running process is named after the musl loader (ld-musl-aarch64.so.1),
# NOT "tgtd", so busybox `pkill -f '... tgtd'` does not match.  Verified to
# work on the device: scan `ps w` for the full command line, fall back to the
# :3260 socket owner from `ss -tlnp`, then wait for the port to be released so
# the new tgtd does not fail with "Address in use".

find_loader_pids() {
    ps w 2>/dev/null \
        | grep 'ld-musl-aarch64.so.1' \
        | grep '/data/minas/iscsi-target/bin/tgtd' \
        | grep -v grep \
        | awk '{print $1}'
}

find_port_pids() {
    ss -tlnp 2>/dev/null \
        | grep ':3260' \
        | grep -o 'pid=[0-9]*' \
        | cut -d= -f2
}

for pid in $(find_loader_pids); do
    kill -9 "$pid" 2>/dev/null || true
done
for pid in $(find_port_pids); do
    kill -9 "$pid" 2>/dev/null || true
done

rm -f /var/run/tgtd/socket.0.lock /var/run/tgtd/socket.0 2>/dev/null || true

# Wait until :3260 has no listener left.  A SIGKILL can leave the socket in a
# brief lingering state; starting tgtd too early yields "Address in use".
i=0
while [ "$i" -lt 20 ]; do
    [ -z "$(find_port_pids)" ] && break
    for pid in $(find_port_pids); do
        kill -9 "$pid" 2>/dev/null || true
    done
    sleep 1
    i=$((i + 1))
done
# Extra settling time for the kernel to release any lingering TCP socket.
sleep 2
exit 0
