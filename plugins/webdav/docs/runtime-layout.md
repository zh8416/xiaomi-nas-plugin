# 运行布局

| 用途 | 真机路径 | 属主 |
| --- | --- | --- |
| 入口 | `/home/<user>/plugin/webdav/` | user 0700 |
| 入口软链 | `src → /nas/<pool>/<user>/plugin/pluginsrc/webdav/` | user |
| 源码（原厂校验） | `/nas/<pool>/<user>/plugin/pluginsrc/webdav/` | user 0700 |
| 持久状态 | `etc`/`var` → `/data/minas/plugins/data/<user>/webdav/{etc,var}/` | user 0700 |
| 缓存 | `tmp` → `/nas/<pool>/<user>/plugin/plugintmp/webdav/` | user 0700 |
| www | `/data/plugin/www/<user>/webdav → 入口 src/ui` | user |
| 图标 | `/data/plugin/www/icon/webdav.icon`（300×300） | user 0644 |
| 注册 | `/data/plugin/<user>.list` 的 `webdav` 键（含 info/frontend/resource.mpk） | 原厂 |
| root 应用代理 | `/data/minas/webdav-sysauth/webdav-agent.py` | root 0755 |
| 共享密码文件 | `/data/minas/webdav-sysauth/system.passwd` | root 0644 |
| 生效配置 / 状态 | `/data/minas/webdav-sysauth/{effective.json,state.json}` | root 0644 |
| 端口占用表 | `/data/minas/webdav-sysauth/port-owners.json`（监听端口 → 进程名，供冲突检测） | root 0644 |
| nginx 生成物 | `/etc/webdav/nginx/conf.d/webdav/{webdav.conf,scope.conf,<u>.passwd}` | root 0644 |
| 原厂配置备份 | `/data/minas/webdav-sysauth/{webdav.conf.orig,webdav.conf.applied}` | root 0644 |
| 定时应用 | `/etc/cron.d/webdav-sysauth`（0/15/30/45 秒 + @reboot） | root 0644 |
| 开机钩子 | `/etc/systemd/system/minas.boot_check.service.d/90-webdav-sysauth.conf` | root 0644 |

`INFO.abstract` 由 `src/` 全部普通文件按字节路径排序后逐个 SHA-256 再聚合，交由原厂 `/usr/bin/plugin.sh verify` 校验；`src/INFO` 是软链，不参与摘要。

`webdav.conf` 由代理按内建模板**整体生成**（不再逐行打补丁）：原厂配置在 rewrite 阶段用 `return 451` 截断请求，导致 `auth_basic` 永远不执行、客户端拿不到 `WWW-Authenticate`。新模板让所有请求都能走到鉴权阶段，`scope.conf` 只负责路径守卫与「空路径 → 每账号根路径」的内部重写。原厂配置保留在 `webdav.conf.orig`，`webdav.conf.applied` 保存上一次通过 `nginx -t` 的版本用于回退。
