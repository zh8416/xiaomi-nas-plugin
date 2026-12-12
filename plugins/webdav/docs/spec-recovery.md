# 注册恢复与自愈

安装引擎（`manage.sh`）负责正式套件安装的 INFO 摘要、注册、图标、链接与原厂校验。手动部署时由 `installer/deploy.sh` 完成等价步骤，并把注册快照写到 `/data/minas/webdav-sysauth/registration.json`。

`webdav-agent.py apply` 每约 15 秒执行 `ensure_registration()`：

- 从 `/home/<user>/plugin/webdav/INFO` 与 `src/ui/config` 重建 `.list` 的 `webdav` 条目（仅在内容变化时写，不会每轮刷 `changetime`）；
- 检查并重建 `/data/plugin/www/<user>/webdav` 软链与 `/data/plugin/www/icon/webdav.icon`；
- 不监听源码内容变化、不扫描用户数据、不做定时摘要计算；空闲时只写一次 `state.json`。

配置自愈与状态回退：

- `webdav.conf.orig` 保存原厂配置；每次从它重新生成，避免多轮叠加。
- `webdav.conf.applied` 保存上一次通过 `nginx -t` 的配置；新配置校验失败时自动回退并写入 `state.errors`。
- 期望配置校验失败时保留 `effective.json` 的上一次有效配置，服务不会被错误配置打挂。

固件升级 / 恢复出厂若清空 `/etc` overlay：`cron.d`、boot 钩子、`webdav.conf.orig` 可能丢失，需重新执行 `installer/deploy.sh`。`/data/minas` 中的代理与备份不受影响。
