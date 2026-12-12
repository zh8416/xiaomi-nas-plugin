# iSCSI 存储（iSCSI Target 控制插件）

把这台小米智能存储变成标准 iSCSI Target，让电脑 / 群晖 / 飞牛通过 iSCSI 发起程序挂载成一块本地磁盘。功能参照群晖 SAN Manager、飞牛等主流 NAS 的 iSCSI 管理界面。

## 功能

- **全局开关**：一键启用/停用整个 iSCSI Target 服务（停用后 3260 端口不再监听，配置保留）。
- **IO 线程数**：1-16 可调，默认 4（实测较单线程吞吐翻倍）。改动会重启服务。
- **Target 管理**：新增/删除/启用/停用多个 Target，自定义名称、TID（1-64）与 IQN。新建 Target 的默认 IQN 会自动附加 8 位十六进制随机后缀（如 `iqn.2026-12.local.nas:u12345:target1-a1b2c3d4`），避免同名或跨设备重名冲突；已有 Target 的 IQN 保持不变，手动填写的 IQN 也不受影响。
- **LUN 管理**：每个 Target 可挂多个 LUN（薄配置稀疏文件），设置名称、容量（1-16384 GB）；存储池固定为本机唯一存储池（只读显示）。**磁盘目录用在线选择器**：点击「浏览…」在自己数据目录内逐层进入/返回上层、选中已有文件夹，也可以直接新建文件夹，无需打开 App 客户端手工建目录；后端仍严格校验目录存在、属主正确且不越权。
- **CHAP 认证**：单向 CHAP（用户名 + 12-16 位字母数字密码），密码只保存在本账号数据目录，界面不回显。
- **访问控制**：允许所有主机，或按 initiator IQN 白名单限定。
- **在线会话**：查看当前已连接的 Initiator IQN 与来源 IP，并可一键断开指定会话（root 代理校验该会话确实属于本账号、且仍在线后执行 tgtadm 删除；对方需重新连接）。
- **操作记录**：保存配置等操作的时间与摘要。

## 权限模型（与 webdav 插件一致）

- 页面 CGI 以登录的 `u` 账号运行：不申请 sudo、不使用权限组件、不直接改 `/etc`、不启停服务。
- 它只把「期望配置」写到本账号的 `/data/minas/plugins/data/<u>/iscsi/etc/config.json`。
- root 应用代理 `/data/minas/iscsi-target/iscsi-agent.py` 每约 15 秒读取、重新严格校验后，通过 `tgtadm` 应用到用户态 `tgtd`，并维护 `iscsi-target.service` 保证进程存活。
- CHAP 密码存于本账号 0600 数据文件；root 代理把它写进 root 专用 `effective.json`（0600），公开状态文件 `state.json`（0644）中已脱敏。

## 技术限制（必读）

| 项 | 说明 |
| --- | --- |
| 内核 LIO | 设备内核未编译 `CONFIG_TARGET_CORE`，无法用 targetcli/LIO。本插件使用用户态 **tgt 1.0.98**，标准 iSCSI 协议，Windows 实机已验证。 |
| 端口 | 固定 **3260**，不可修改（与主流 NAS 一致）。 |
| LUN 类型 | 稀疏文件（Thin Provisioning），按需占用空间；删除 LUN 不会自动删除数据文件，避免误删。 |
| 速度 | 实测约 100 MB/s 级别，受用户态转发 + 存储池 FUSE 层限制；这是该硬件/内核条件下的合理水平。 |
| CHAP | 仅单向 CHAP；群晖/飞牛的双向 CHAP、CRC 校验、多会话共享集群文件系统等高级项不在本版本范围。 |
| 多主机同写 | 切勿让多台主机同时写同一未做集群文件系统的 LUN，否则数据损坏风险自负。 |
| 数据持久 | LUN 文件在用户自选目录（默认 `/nas/<pool>/<u>/data/ISCSI`），配置在 `/data/minas/plugins/data`，卸载插件不会删除。 |
| 缓存位置 | 运行状态、锁与注册信息落在合并存储 `/nas/pool0/cache/iscsi/`（真实 15T 磁盘），不使用 306M 根分区或 1.9G `/tmp` tmpfs。tgtd 的 Unix socket 因其二进制编译限制固定在 `/var/run/tgtd/`（0 字节、重启自动重建）。 |

## 安装 / 卸载 / 修复

本插件已纳入本仓库十插件契约，作为非提权 CGI-only 插件接入统一引擎；发布签名私钥由维护者保管并通过 GitHub Actions Secret 注入，详见 [本 fork 的构建与更新源说明](../../docs/fork-update-guide.md)。

已由统一套件安装的可直接用管理引擎升级；仍在用独立 root 代理的老安装可继续走手动部署（需 root）：

```sh
# 安装（会自动接管已在 3260 手动运行的 tgtd）
sh installer/deploy.sh --user <用户账号> --pool pool0 --source <插件源码目录>

# 重新部署 = 修复（保留 LUN 与配置）
sh installer/deploy.sh --user <用户账号> --pool pool0 --source <插件源码目录>

# 卸载（保留 LUN 数据与配置目录）
sh installer/deploy.sh uninstall --user <用户账号> --pool pool0
```

安装后到米家 App 应用市场（必要时杀 App 重进）打开「iSCSI 存储」。

## 客户端连接

Windows：控制面板 → 管理工具 → iSCSI 发起程序 → 目标服务器填设备 IP → 快速连接/发现 → 连接对应 IQN（若启用 CHAP，在「高级」里填用户名密码）→ 磁盘管理初始化新磁盘。群晖/飞牛类似。

## 目录布局

- 入口：`/home/<u>/plugin/iscsi/`
- 源码：`/nas/<pool>/<u>/plugin/pluginsrc/iscsi/`
- 用户配置：`/data/minas/plugins/data/<u>/iscsi/{etc,var}/`
- root 代理（程序文件）：`/data/minas/iscsi-target/`（tgtd 二进制与 systemd 服务）
- 运行状态/锁/注册：`/nas/pool0/cache/iscsi/`（合并存储，非 tmpfs）
- LUN 数据：`/nas/<pool>/<u>/<自选目录>/*.img`（默认 `data/ISCSI`）

通用安装教程见仓库根 README。
