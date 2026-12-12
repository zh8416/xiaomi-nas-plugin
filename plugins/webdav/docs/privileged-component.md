# 权限边界（无特权组件）

本插件 **不是** 提权插件：`installer/plugin.json` 为 `privileged: false`，`layout.PRIVILEGED` 显式排除 `webdav`，`installer/common/modules/` 不存在，`minas-helper` 的 `MODULES`/`PRIVATE_FILES`/`dispatch` 均不改动，也不创建 `/etc/sudoers.d/` 规则。这是刻意选择：WebDAV 管理只需要一个既有的 root 定时任务作为执行者，不应为插件新增 root 授权面。

```
app.js → webdav.cgi (u<uid>) → etc/config.json（用户自有，0600）
                                    ↓ 每约 15 秒
cron/@reboot/boot_check → webdav-agent.py (root) → 重新校验 → UCI / nginx / passwd / service
                                    ↓
                              state.json（0644，只读给 CGI）
```

- CGI 侧：只做身份校验（euid 与路径推导出的账号一致）、输入校验、只读系统信息、写自己的 `etc`/`var`。
- 代理侧：不信任 CGI 输入，重新校验账号存在、端口范围、路径真实存在且位于本账号存储池、字符白名单；失败时保留上一次生效配置并记录错误。
- 代理不做网络监听、不执行任意命令、不接收 shell 字符串；只调用固定的 `uci` / `nas call ... init_config` / `nginx -t` / `systemctl` 参数。
- 代理写出的 `state.json` 是 0644，CGI 只读；`system.passwd` 0644 供 nginx 读取，内容只有 `$6$` 哈希。
- 锁与原子写：所有生成文件用同目录临时文件 + `os.replace`，目录属主校验沿用仓库 `layout.atomic()` 的约束。
