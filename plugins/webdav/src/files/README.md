# WebDAV 控制插件后端边界

本插件是 **CGI-only**：没有本地 HTTP 服务、没有 systemd 单元、没有权限组件（`minas-helper`）模块，也不申请任何 sudo 授权。页面与 `webdav.cgi` 以插件账号 `u<uid>` 运行。

- 只读来源：`/etc/config/webdav_*`、`/etc/webdav/nginx/...`、`/var/log/nginx/webdav_access.log`、`/proc/net/tcp*`、root 代理写出的 `/data/minas/webdav-sysauth/state.json`。这些都是 0644 或全局可读，插件不提权即可查看。
- 可写位置：仅本插件 `etc/config.json`（期望配置）与 `var/audit.log`（配置操作记录），均由插件账号拥有、0600。
- 真正修改系统配置的是 `webdav_agent.py`：由 `installer/deploy.sh` 以 root 安装到 `/data/minas/webdav-sysauth/`，经 cron / 开机钩子调用。它**严格校验**期望配置后才写 UCI、端口、密码文件、nginx 配置并 reload 服务。插件账号无法直接调用它。
- 因此配置保存后最多约 15 秒生效；界面会明确显示「待生效 / 已生效」和生效版本号，不假装即时生效。

`online_update_cgi.py` 是仓库统一同步生成的共享在线更新入口。
