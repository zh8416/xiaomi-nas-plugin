# WebDAV 控制

在米家 App 的应用市场里管理这台小米智能存储**固件自带**的 WebDAV 服务（`webdav.service` / nginx + dav-ext），不需要 Lucky，也不需要另装 WebDAV 服务器。

## 功能

| 能力 | 说明 |
| --- | --- |
| 全局总开关 | 关闭时停止 `webdav.service`，5000/5005/5006 全部不再监听；插件本身仍可打开 |
| 自定义端口 | 把原 5005(HTTP) / 5006(HTTPS) 改成 **5001–60000** 内任意两个不同端口；系统 5000 固定不可改 |
| 检测端口冲突 | 端口输入下方一键检测，读取内核监听表与其它插件预留端口，区分「空闲 / 当前 WebDAV 端口 / 已被 nginx 等占用 / 插件预留 / 无效」，保存时也会二次拦截冲突端口 |
| 按账号启停 | 对每个 `u<数字>` 系统账号单独启用/禁用；禁用后该账号无法登录 WebDAV |
| 精细根路径 | 为每个账号指定 `/pool0/data/某个子目录/` 作为 WebDAV 根；可不写首尾 `/`，保存时自动规范化；超出范围返回 403 |
| 局域网兼容 | 服务器按标准返回 `401 + WWW-Authenticate` 挑战，客户端路径留空会自动映射到该账号根路径，群晖 / 飞牛等可正常连接 |
| 访问日志 | 查阅/筛选/导出连接与文件访问记录：时间、账号、来源 IP、方法、路径、结果、耗时；支持「仅已认证 / 仅未认证探测」筛选 |
| 操作记录 | 本插件保存配置变更的时间、账号、动作与结果（含根路径明细） |
| 状态与校验 | 显示服务状态、实际监听端口、生效版本、待生效提示、代理错误；端口/路径/账号/端口占用四重校验 |
| 保存结果反馈 | 保存 / 恢复默认后在两个配置页显示持久化的成功或失败横幅，并回显已保存的根路径；未保存的编辑不会被刷新覆盖 |
| 自愈 | root 应用代理每约 15 秒校验并应用一次，固件刷新导致注册条目丢失时自动补回 |

密码始终取自系统 `/etc/shadow`（系统账号密码），插件不保存明文密码，也不创建第二套账号。root 不参与 WebDAV。

## 安装

本插件源码已纳入本仓库十插件契约（`layout.PLUGINS`、`version_catalog.PLUGINS`、`audit-plugin-integrity.NAMES`），并作为非提权 CGI-only 插件接入统一引擎。发布签名私钥由维护者保存在本地并通过 GitHub Actions Secret 注入，详见 [本 fork 的构建与更新源说明](../../docs/fork-update-guide.md)。

已由统一套件安装的可直接用管理引擎升级；仍在用独立 root 代理的老安装可继续走手动部署路径（见 `docs/plugin-development.md`）：

```sh
# 1) 把 plugins/webdav 整个目录传到 NAS（例如 /tmp/webdav-payload/plugins/webdav）
# 2) root SSH 登录 NAS 后执行
sh /tmp/webdav-payload/plugins/webdav/installer/deploy.sh --user u184989831 --pool pool0
```

取得发布私钥后，可直接用统一安装器正式安装：

```sh
python3 -B workspace-tools/build/build_suite.py --release <发布标识>
sh manage.sh install --ip <NAS_IP> --users <u账号> --plugins webdav
```

通用安装教程见[根 README](../../README.md) 与[安装机制](../../docs/plugin-installation.md)。

## 使用

1. 在米家 App 应用市场打开「WebDAV 控制」（桌面端需重启 App 重新拉取插件列表）。
2. 「开关与端口」设置总开关与端口，可先点「检测端口冲突」；「账号与路径」设置每个账号的启用状态和根路径，点保存。
3. 页面会显示持久化的「已保存 / 保存失败」横幅；状态页显示「待生效」→ 最多约 15 秒后变回已生效。
4. 客户端用系统 u 账号密码连接；路径可留空或填插件显示的地址。HTTPS 是设备自签证书，客户端需信任；不想处理证书就用 HTTP 端口。

> 配置由 root 应用代理落地，不是即时生效。界面会明确显示等待状态，不会假装成功。

## 权限与数据

- 插件页面与 `webdav.cgi` 以 `u<uid>` 运行，**无 sudo、无权限组件模块、无 systemd 单元、无本地端口**。
- 只读：`/etc/config/webdav_*`、nginx 配置、`/proc/net/tcp*`、`/var/log/nginx/webdav_access.log`、root 代理写出的 `state.json` / `port-owners.json`。
- 可写：仅插件自己的 `etc/config.json`（期望配置）、`var/audit.log`（操作记录），0600 归插件账号。
- 真正修改系统的是 root 应用代理 `/data/minas/webdav-sysauth/webdav-agent.py`，它**再次校验**期望配置后才写 UCI、密码文件、nginx 配置并 reload 服务；插件账号无法直接调用它。
- 卸载：`sh installer/deploy.sh uninstall --user <u账号>`（不递归删除用户目录，会打印保留路径）。

## 注意

- HTTPS 5000 由固件 `webdav_server` 硬编码监听，插件不修改；自定义端口只作用于 5005/5006。
- 端口范围 5001–60000，但不能与其它服务已占用端口冲突；5000 是固件固定端口，不能配置。
- 根路径守卫是 URL 前缀检查；不要在共享目录里放指向其它账号目录的软链。
- 访问日志来自原厂 nginx 日志，按 20 MiB 轮转且只保留 1 份；「(未认证)」是客户端首次探测收到 401 挑战，属于标准握手，可用筛选器单独查看或排除。
- 本插件不使用公共权限组件，因此不支持应用商店签名在线更新；请通过部署脚本升级。
