# 润记临时网页分享服务端 (`runnote-share`)

零依赖（仅需 Python 3.10+ 标准库）、低内存占用（约 20 MB RSS）的零信任密文暂存与只读网页阅读器服务端。

## 安全模型

- **端到端加密**：笔记正文与内嵌图片均在桌面端 / Android 端本地以 AES-256-GCM 加密后上传，服务端仅存储不透明密文。
- **密钥不经服务端**：256 位随机密钥仅放在分享链接 `#` 锚点之后（`https://<domain>/s/<id>#<key>`），浏览器不会将 `#` 后的内容发送给服务器或反向代理。
- **生命周期控制**：支持 `5 分钟`～`7 天` 自动过期定时清理、`阅后即焚`（首次读取后立即从磁盘删除）以及持有 `deleteToken` 一键撤销。

## 部署步骤（Linux + systemd + Nginx Proxy Manager）

### 1. 复制文件与初始化配置

```bash
mkdir -p /opt/runnote-share/data
chmod 700 /opt/runnote-share/data
cp server.py viewer.html /opt/runnote-share/
cp config.env.example /opt/runnote-share/config.env
chmod 600 /opt/runnote-share/config.env
```

编辑 `/opt/runnote-share/config.env`，设置域名 `SHARE_PUBLIC_BASE`、监听地址 `SHARE_BIND` 以及随机生成的 `SHARE_UPLOAD_TOKEN`：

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

1. 将域名 DNS `A` 记录指向服务器公网 IP。
2. 申请 Let's Encrypt 证书（示例，若使用 NPM 内置 certbot）：
   ```bash
   docker exec npm /opt/certbot/bin/certbot certonly --webroot \
     -w /data/letsencrypt-acme-challenge -d share.example.com --non-interactive --agree-tos
   ```
3. 参考 `nginx-npm-custom.conf.example` 配置反向代理并重载 Nginx：
   ```bash
   docker exec npm nginx -t && docker exec npm nginx -s reload
   ```
4. 验证健康检查：
   ```bash
   curl -fsS https://share.example.com/healthz
   ```

## HTTP 接口说明

| 方法与路径 | 说明 |
|---|---|
| `GET /healthz` | 健康检查，返回 `{"ok":true}` |
| `POST /api/v1/shares` | 上传密文（需 `Authorization: Bearer <SHARE_UPLOAD_TOKEN>`，请求头支持 `X-Share-TTL`、`X-Share-Max-Views`） |
| `POST /api/v1/shares/status` | 批量查询分享存活状态（需 `Authorization: Bearer <SHARE_UPLOAD_TOKEN>`，不消耗查看次数） |
| `GET /api/v1/shares/<id>` | 拉取密文二进制（若启用阅后即焚则在返回前删除磁盘文件） |
| `DELETE /api/v1/shares/<id>` | 立即撤销分享（需 `X-Delete-Token`） |
| `GET /s/<id>` | 返回自包含静态只读阅读页，前端通过 Web Crypto API 本地解密渲染 |
