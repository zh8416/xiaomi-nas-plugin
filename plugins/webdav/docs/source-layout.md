# 源码布局

插件 ID `webdav`，目录名、`INFO.plugin`、`installer/plugin.json.plugin`、`src/ui/config` 的 `<plugin>.cgi` 与 `data-minas-plugin` 全部一致。

```
plugins/webdav/
├── INFO                         # 版本唯一维护源
├── README.md
├── installer/
│   ├── plugin.json              # format=2, privileged=false, service=false, ports=[]
│   └── deploy.sh                # 手动部署/卸载（root），不属于签名套件内容
├── scripts/control              # 生命周期钩子，CGI-only：exit 0
├── src/files/
│   ├── online_update_cgi.py     # 共享同步生成
│   ├── webdav_agent.py          # root 应用代理源码（部署时复制到 /data/minas）
│   └── README.md
├── src/ui/
│   ├── config                   # url 必须带 #/，permission=["admin"]
│   ├── index.html               # data-minas-plugin="webdav" + .minas-plugin-body
│   ├── webdav.cgi               # 唯一 API 入口，?action=
│   ├── app.js / client-bridge.js
│   ├── style.css / palette.css  # 含 SHARED 生成块
│   ├── icon.png                 # 300x300
│   └── icon.svg
└── docs/                        # 本目录四篇
```

`src/` 不含运行数据；`etc/`、`var/`、`tmp/` 不在源码中预置，由部署脚本按当前布局建立。共享 UI 块与版本串由 `workspace-tools/sync/sync-ui-controls.py`、`sync_versions.py` 生成，不手改。
