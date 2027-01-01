# 润记临时网页分享服务端 (`runnote-share`)

零依赖（Python 3.10+ 标准库）、低内存占用的临时网页分享与流式附件服务端。

## 架构特点

- **正文内存秒开**：笔记正文与附件索引经客户端端到端加密后独立存放，热数据走 16 MB 有界 LRU 内存缓存。
- **附件自动分轨 + 64 KB 流式落盘**：
  - `≤ 15 MB` 附件（图片、小文档、语音）：独立二进制端到端加密落盘（无 Base64 膨胀），网页按需懒加载解密。
  - `> 15 MB` 大附件（视频、大文档等，单文件上限 200 MB / 单次分享 300 MB）：按 8 MB 分片上传，服务端 64 KB 流式落盘；网页端支持原生直链下载与 HTTP `Range` 拖动播放。
- **生命周期管理**：支持 `5 分钟`～`7 天` 自动过期、`阅后即焚`（首次打开作废链接，当前页面保留 10 分钟附件读取窗口后彻底销毁）以及一键撤销。

## 部署步骤（Linux + systemd + Nginx Proxy Manager）

### 1. 复制文件与初始化配置

```bash
mkdir -p /opt/runnote-share/data
chmod 700 /opt/runnote-share/data
cp server.py viewer.html /opt/runnote-share/
cp config.env.example /opt/runnote-share/config.env
chmod 600 /opt/runnote-share/config.env
```

编辑 `/opt/runnote-share/config.env`，设置 `SHARE_PUBLIC_BASE`、`SHARE_BIND` 及随机 `SHARE_UPLOAD_TOKEN`：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 2. 安装并启动 systemd 服务

```bash
cp runnote-share.service /etc/systemd/system/runnote-share.service
systemctl daemon-reload
systemctl enable --now runnote-share.service
systemctl status runnote-share.service
```

### 3. 配置 HTTPS 反向代理（Nginx Proxy Manager）

参考 `nginx-npm-custom.conf.example` 配置反代（因客户端按 8 MB 分片上传，反代 `client_max_body_size 25m` 即可支持 200 MB 大附件）。

验证健康检查：

```bash
curl -fsS https://share.example.com/healthz
```

## HTTP 接口说明

| 方法与路径 | 说明 |
|---|---|
| `GET /healthz` | 健康检查，返回 `{"ok":true,"v":2}` |
| `POST /api/v1/shares/init` | 初始化分享与附件清单，返回 `id`、`uploadId`、`deleteToken` |
| `PUT /api/v1/shares/<id>/blobs/<bid>?offset=<n>` | 8 MB 分片流式上传附件（64 KB 缓冲直写磁盘） |
| `POST /api/v1/shares/<id>/commit` | 上传加密正文并原子发布分享 |
| `POST /api/v1/shares/status` | 批量查询分享存活状态 |
| `GET /api/v1/shares/<id>` | 拉取加密正文（阅后即焚时签发一次性附件会话凭证） |
| `GET/HEAD /api/v1/shares/<id>/blobs/<bid>?bt=<token>` | 流式读取附件，支持 HTTP `Range` (`206`) 与原生下载 |
| `DELETE /api/v1/shares/<id>` | 撤销分享并彻底删除正文与全部关联附件 |
| `GET /s/<id>` | 自包含静态只读阅读页 |
