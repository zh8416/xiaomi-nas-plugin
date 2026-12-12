#!/bin/sh
# Launch tgtd in the foreground under its musl loader (the device has glibc,
# the compiled tgtd is musl-linked). Kept alive by iscsi-target.service.
exec /data/minas/iscsi-target/bin/ld-musl-aarch64.so.1 \
     /data/minas/iscsi-target/bin/tgtd -f -d 0 --nr_iothreads 4
