# 本 fork 的构建与更新源说明

本仓库是 `github.com/zh8416/xiaomi-nas-plugin` 的独立维护分支，原上游
`daixu0502/xiaomi-nas-plugin` 已停止更新。仓库内所有插件（含新增的 WebDAV
控制 `webdav` 与 iSCSI 存储 `iscsi`）的在线更新地址都已切到本仓库。

## 一、插件清单

统一引擎现维护十个插件：

| 插件 | ID | 说明 | 提权模块 |
| --- | --- | --- | --- |
| dockermanager | dockermanager | Docker 容器管理 | 是 |
| mihomo | mihomo | 代理订阅与节点切换 | 是 |
| taskcenter | taskcenter | 定时任务与开机任务 | 是 |
| nascenter | nascenter | 系统状态监控 | 是 |
| sshrecovery | sshrecovery | SSH 恢复与应急材料 | 是 |
| mediaeditor | mediaeditor | 影视资料整理 | 是 |
| quickshare | quickshare | 文件快传 | 否 |
| downloadcenter | downloadcenter | 下载中心 | 否 |
| webdav | webdav | WebDAV 总开关、端口、账号路径与访问日志 | 否（CGI-only） |
| iscsi | iscsi | iSCSI Target、LUN、CHAP、ACL 与会话 | 否（CGI-only） |

`webdav` 与 `iscsi` 是 CGI-only 插件：插件页面只做只读检查、写入用户自有
的期望状态，真正的系统改动由各自 `installer/deploy.sh` 安装的 root 代理
（`/data/minas/webdav-sysauth/`、`/data/minas/iscsi-target/`）通过 cron 与
开机钩子执行。它们**不申请任何 sudo 授权**，也不占用统一引擎的提权模块，
因此统一引擎的 `PRIVILEGED` 集合明确排除了这两个插件。

## 二、更新源切换（已完成）

以下位置的 `daixu0502/xiaomi-nas-plugin` 已全部替换为 `zh8416/xiaomi-nas-plugin`：

- `plugins/common/updater/updater.py` 的 `REPOSITORY` 与插件白名单
- `workspace-tools/build/publish-plugin-release.py` 的 `REPOSITORY`
- `README.md`、`AGENTS.md`、`scripts/README.md`、`docs/scripts/advanced-usage.md`
- `workspace-tools/nas/docker-bridge/README.md` 的脚本下载链接
- 各插件 `INFO` 的 `developer` 字段

在线更新的下载白名单、清单仓库字段校验、发布上传接口都随 `REPOSITORY`
一起切换，因此**从这里发布的更新包只能被认新仓库的更新组件接受**。

## 三、签名密钥

在线更新包与完整离线套件都带签名：发布时用私钥签名 `plugin-updates.json`
和 `suite.json`，NAS 上用仓库内的 `release-public-key.txt` 验签。私钥按设计
不进 Git、不进安装包。

- 本 fork 已生成新的 RSA 密钥对。
- 公钥写入 `plugins/common/updater/release-public-key.txt` 与
  `plugins/common/manager/release-public-key.txt`。
- 私钥保存在本地 `workspace-tools/private/signing/private.pem`（被 `.gitignore`
  忽略），并需作为仓库 Secret `SIGNING_PRIVATE_KEY` 上传，供 GitHub Actions 使用。

更换密钥意味着：**实机上仍信任旧公钥的旧更新组件，无法直接校验本仓库发布的
包**。旧插件是否切换、何时切换由使用者决定；本仓库默认不改动实机。

## 四、GitHub Actions 工作流

- `.github/workflows/ci.yml`：push / PR / 手动触发，检查生成文件同步、
  Python 语法、插件与套件完整性归属。不下载内核、不需要私钥。
- `.github/workflows/release.yml`：推送 `v*` 标签或手动带 `tag` 触发。
  从 Secret `SIGNING_PRIVATE_KEY` 注入私钥，运行
  `publish-plugin-release.py --publish`，构建完整套件、十个插件精简更新包
  与公共组件，签名后发布为 GitHub Release。使用 `GITHUB_TOKEN` 上传附件。

### 首次发布前必做

1. 在仓库 Settings → Secrets and variables → Actions 新建 Secret
   `SIGNING_PRIVATE_KEY`，内容为 `workspace-tools/private/signing/private.pem`
   的完整文本（含 `BEGIN/END PRIVATE KEY` 行）。
2. 确认源码处于同步状态：CI 的三个 `--check` 命令全部通过。
3. 检查第三方内核固定摘要。`workspace-tools/build/build_suite.py` 会按
   `fetch_qb.py` / `fetch_core.py` 的固定 SHA-256 下载四类内核。若上游资产
   被替换导致摘要不符，需先核实上游来源再更新仓库中的固定摘要，否则发布
   工作流会在下载内核阶段失败。这一步与插件合并无关，是上游历史遗留约束。

### 发布步骤

方式一（推荐）：本地确认后推送标签

```sh
git tag v1.0.0-zh8416
git push origin v1.0.0-zh8416
```

方式二：在 Actions 页手动运行“构建并发布套件”，填写标签。

发布产物在 Release 附件：`xiaomi-nas-suite-<tag>-arm64.tar.gz`、
`<plugin>-v<version>.tar.gz`、`minas-<component>-v<version>.tar.gz`、
`plugin-updates.json`、`plugin-updates.sig`、`SHA256SUMS`。

## 五、实机更新源（按需，脚本待写）

实机当前状态：八个原插件仍从原仓库检查更新，WebDAV 与 iSCSI 通过各自的
`installer/deploy.sh` 手动部署，未接入统一在线更新。

由于统一更新 broker 与安装引擎、公共组件、sudoers 强耦合，为了让
“只让 webdav/iscsi 走新源、旧插件保持原样”，实机迁移脚本会单独提供：
独立 broker、独立状态目录、仅这两个插件的 sudoers 授权、独立公钥，
并默认以 dry-run 运行、可回滚。该脚本在未发布首个 Release 前不影响实机。
