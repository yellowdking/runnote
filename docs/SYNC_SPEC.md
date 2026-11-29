# 润记 (RunNote) 跨端双向同步与免密 OCR 协议规范 (`SYNC_SPEC.md`)

> 适用范围：润记 Windows 端 (`v1.2+`) 与后续 Android 端（Kotlin / Jetpack Compose）之间的**指定笔记双向加密同步**及**免密防滥用 OCR 接入**。

---

## 1. 传输底座：`yellowdking/synctool`

- **应用命名空间 (`app_id`)**：`com.yellowdking.runnote`
- **同步包裹 Schema (`schema`)**：`runnote.note.v2`（同时向后兼容 `runnote.note.v1` 读取）
- **端侧接入方式**：
  - **Windows 端**：内嵌单文件 `bin/synctool.exe`（`--json --quiet`），密钥库以 `RunNoteConfig/sync_state.enc` 加密落盘，解锁后释放至 `0700` 临时目录，锁屏/退出即覆写清理。
  - **内置官方默认中继与自定义中继切换**：Windows 端已内置加密封装的官方默认中继，首次触发同步操作（测速、配对、发送、刷新收件箱）时自动静默初始化，开箱即用；同时保留「自定义中继」选项（输入自建中继链接覆盖）与「恢复默认」一键回切，中继模式随加密状态一并持久化，界面仅呈现「官方默认中继」「自定义中继」与连通延迟，不暴露底层地址或密钥。
  - **Android 端（Kotlin）**：直接集成 `yellowdking/synctool` 仓库中的纯 JVM/Android `sdk/kotlin`，密钥库存放于 `EncryptedFile` / Android Keystore 保护的应用私有目录。
- **1-Scan 零门槛配对**：
  - Windows 发起「匹配新设备」时调用 `synctool pair offer --mode qr --include-relay`，二维码中已内嵌中继配置；Android 端一次扫码即可同时完成中继接入、设备配对与首篇待发笔记接收。

---

## 2. 跨端包裹结构 (`runnote.note.v2`)

每个同步包裹由 1 份加密 `inline_payload` + 1 份 `note.json`（role=`note`）+ `0..N` 份二进制资源文件（role=`asset`）组成。

### 2.1 `inline_payload`（Manifest 轻量元数据）

```json
{
  "schemaVersion": 2,
  "format": 2,
  "noteId": "uuid-v4",
  "title": "笔记标题（<=120 字符）",
  "noteType": "text | sketch | mindmap | topology",
  "rev": 3,
  "contentHash": "<sha256-hex>",
  "baseHash": "<sha256-hex-or-empty>",
  "sortOrder": 1000.0,
  "originDeviceId": "<synctool-device-id>",
  "originPlatform": "windows | android",
  "updatedAt": "2026-11-29T08:00:00Z",
  "assetCount": 1,
  "assets": [
    {
      "assetId": "<sha256-hex>",
      "sha256": "<sha256-hex>",
      "mime": "image/png",
      "fileName": "asset_0_abcd1234ef56.png"
    }
  ],
  "ocrText": "已索引的识别文字（<=4000 字符）",
  "ocrAssetIds": ["<sha256-hex>"]
}
```

- **`ocrAssetIds` 去重约定**：发送端已对某张图片完成 OCR 索引后，将其 `assetId` 写入 `ocrAssetIds` 并随 `ocrText` 一并同步；对端接收后直接复用该 `ocrText` 建立本地加密检索，无需重复请求 OCR 服务。

### 2.2 `note.json`（平台无关文档信封）

```json
{
  "schemaVersion": 2,
  "id": "uuid-v4",
  "type": "text | sketch | mindmap | topology",
  "title": "笔记标题",
  "notebookId": "nb-inbox",
  "tags": ["标签1"],
  "pinned": false,
  "favorite": false,
  "trashed": false,
  "createdAt": "2026-11-29T08:00:00Z",
  "updatedAt": "2026-11-29T08:00:00Z",
  "sortOrder": 1000.0,
  "content": { }
}
```

- **各模式跨端渲染规范**：
  1. **`text`**：同时携带 `html`（桌面端富文本）与规范化 `markdown`（Android Compose 原生渲染/编辑）。图片引用统一使用 `asset://<sha256>`（Markdown）与 `data-asset-id="<sha256>"`（HTML）。若 Android 端仅回传 `markdown`，Windows 端会自动转换为干净 HTML 展示。
  2. **`sketch`**：逻辑坐标空间（与屏幕 DPI 无关），矢量 `strokes[]` 与 `shapes[]`。
  3. **`mindmap`**：`layout`（`balanced` / `right`）、`rootId` 与 `nodes` 字典。
  4. **`topology`**：`16px` 逻辑网格对齐、`groups[]`、`nodes[]`（11 种设备类型枚举：`router/switch/firewall/server/nas/pc/ap/modem/cloud/iot/printer`）、`links[]`。
- **8 色莫兰迪玉色盘语义键**（浅色「羊脂青瓷」与深色「墨玉微光」双端一致映射）：
  - `ink` (`#2B3530` / `#E7EFEA`), `jade` (`#4B8B78`), `blue` (`#4E7FA8`), `amber` (`#C88A52`), `rose` (`#C4686D`), `plum` (`#8772A8`), `bamboo` (`#6C9A5E`), `stone` (`#8F9994`)。

---

## 3. 确定性三路合并与冲突保护算法

### 3.1 `contentHash` 规范算法

两端必须按完全一致的字段与规范化 JSON 计算 `SHA-256`（UTF-8、键按字典序排序、紧凑分隔符 `","` 与 `":"`）：

```json
{"content":<note.content>,"tags":[<sorted trimmed non-empty tags>],"title":"<trimmed title>","type":"<note.type>"}
```

### 3.2 每篇笔记的本地 `syncMeta`

```json
{
  "rev": 3,
  "contentHash": "<current-sha256>",
  "baseHash": "<last-synced-ancestor-sha256>",
  "lastModifiedBy": "<device-id>",
  "ocrAssetIds": ["<sha256>"],
  "peers": {
    "<peerDeviceId>": {
      "label": "Pixel 9",
      "platform": "android",
      "lastSyncedRev": 3,
      "lastSyncedHash": "<sha256>",
      "lastSyncedAt": "2026-11-29T08:00:00Z",
      "autoPush": false
    }
  }
}
```

- **本地同步徽标推导**：
  - `peers` 为空 → `"none"`
  - 所有 peer 的 `lastSyncedHash == contentHash` → `"synced"`
  - 存在任一 peer 的 `lastSyncedHash != contentHash` → `"dirty"`

### 3.3 接收端 4 分支确定性决策（Windows 与 Android 必须一致）

设本地笔记当前哈希为 `L`、与发送方的上次同步哈希为 `S`、远端来稿哈希为 `R`、远端祖先哈希为 `B`：

1. **新笔记（本地不存在 `noteId`）** → `action = "created"`：直接落盘，写入 `baseHash = contentHash = R`，登记发送方为 `peers[sender]`。
2. **内容一致（`R == L`）** → `action = "unchanged"`：幂等刷新 `peers[sender]` 时间戳、合并 `ocrText` / `ocrAssetIds`。
3. **干净快进（`B == L` 或 `S == L` 或双方均无基线）** → `action = "updated"`：
   - 先自动留存一条本地加密历史快照（标签 `同步前`）；
   - 应用远端标题/标签/正文/OCR 索引，更新 `rev = max(local.rev, incoming.rev)`、`baseHash = contentHash = R`、`peers[sender].lastSyncedHash = R`。
4. **双端并发冲突（`R != L` 且 `B != L` 且 `S != L`）** → `action = "conflict"`：
   - **绝不静默丢稿、绝不弹窗打断**：先留存本地加密历史快照（标签 `冲突前`）；
   - 比较 `incoming.updatedAt` 与 `local.updatedAt`：较新版本保留在主笔记 `noteId` 上，较旧版本以 `（冲突副本）` 后缀保存为相邻副本笔记（携带 `conflictOf = noteId`，`sortOrder = main.sortOrder + 1.0`），并轻提示 `已保留冲突副本`。

---

## 4. 列表排位 (`sortOrder`) 约定

- 置顶区（`pinned = true`）与普通区（`pinned = false`）各自独立排序。
- 排序键：`(pinned desc, sortOrder asc, updatedAt desc)`；新建笔记默认 `min(sortOrder) - 1000.0` 置顶于同区顶部。
- 拖拽调整位置时取新相邻两项的中值 `(before + after) / 2.0`，仅更新单篇笔记；当相邻间距 `< 1e-4` 时自动对该区重排为 `0.0, 1000.0, 2000.0, ...`。

---

## 5. Android Kotlin 端接入 `synctool` 简要步骤

1. 引入 `yellowdking/synctool` 的 `sdk/kotlin` 模块，设置 `appId = "com.yellowdking.runnote"`。
2. 首次扫码 Windows 侧「匹配新设备」生成的二维码（含 `--include-relay`），调用 `pairAccept(uri)` 自动保存中继与配对卡。
3. 后台或前台通过 `listInbox()` / `watchInbox()` 监听 `runnote.note.v2` 包裹，拉取后按第 3 节三路合并规则写入本地加密库。
4. 用户在 Android 编辑指定同步笔记后，封装 `runnote.note.v2`（附带 `baseHash`、`contentHash`、`markdown`、`ocrText`、`ocrAssetIds` 及关联图片）调用 `send(to = windowsDeviceId)` 推回。

---

## 6. 免密防滥用远程 OCR 协议 (`OHP-v1`)

> 润记 Windows 与未来 Android 端均通过同一套内置协议直连自建 `ocr-hub` (`v0.4.0+`)，用户仅需填写 `IP 地址` 与 `端口`（默认 `18620`），无需配置或保管任何外置 API Key。

- **内置协议种子（UTF-8 52 字节）**：
  `OHP_PROTOCOL_KEY = "ocr-hub-protocol-v1:9f4c2e7a1b8d3065e4a9c7d2f1803b56"`
- **阶段 1 — 无状态握手 (`POST /v1/handshake`)**：
  - 请求体 JSON：`{"client_nonce": "<32-hex>", "ts": <unix_sec>, "client": "<app/ver>"}`
  - 请求头 `X-OCR-Proof`：`HMAC-SHA256-hex(OHP_PROTOCOL_KEY, "OHP-v1|handshake|{ts}|{client_nonce}|{client}")`
  - 时钟纠偏：若本地时间偏差超过 `300s`，服务端返回 `HTTP 409 {"detail": "时钟偏差", "server_time": <int>}`；客户端计算 `clock_offset = server_time - local_now` 并自动重试一次。
  - `200 OK` 返回：`{"protocol": "OHP-v1", "ticket": "v1.<exp>.<client_nonce>.<server_nonce>.<ip_bound_mac>", "server_nonce": "<32-hex>", "server_time": <int>, "expires_in": 600}`（客户端按 `(scheme, host, port)` 内存缓存 10 分钟，剩余 `<60s` 或遇 `401` 自动透明重握手）。
- **阶段 2 — 请求体绑定签名调用（`/v1/ocr`、`/v1/models`、`/v1/chat/completions`）**：
  - `session_key = HMAC-SHA256-hex(OHP_PROTOCOL_KEY, "OHP-v1|session|{client_nonce}|{server_nonce}")`（64 位小写 ASCII Hex 字符串，作为 UTF-8 HMAC 密钥）
  - `canonical = "{ts}\n{nonce}\n{METHOD}\n{path_with_query}\n{sha256_hex(raw_body)}"`
  - 请求头：`X-OCR-Ticket`、`X-OCR-Timestamp`、`X-OCR-Nonce`（24 位 Hex）、`X-OCR-Signature = HMAC-SHA256-hex(session_key, canonical)`。
- **黄金测试向量（供 Android Kotlin `javax.crypto.Mac("HmacSHA256")` 字节级校验）**：

```json
{
  "protocol": "OHP-v1",
  "protocol_key_utf8": "ocr-hub-protocol-v1:9f4c2e7a1b8d3065e4a9c7d2f1803b56",
  "client_nonce": "00112233445566778899aabbccddeeff",
  "server_nonce": "ffeeddccbbaa99887766554433221100",
  "handshake_ts": 1700000000,
  "client_name": "runnote/1.2",
  "handshake_proof_hex": "dac6f787c5f5e89430c86b37b1aa21587bea7ea9e36a5cbf444691f29291971c",
  "session_key_hex": "e2c8201d893267a686deba9d7ae260b91a47402c1c4627f11af724749067a76e",
  "req_ts": "1700000005",
  "req_nonce": "0123456789abcdef01234567",
  "req_method": "POST",
  "req_path_with_query": "/v1/ocr?format=text",
  "req_body_ascii": "OHP-v1-test-body",
  "req_signature_hex": "fed7b88e2e291e3bcac8ab25d05159afb9b931805c927091dafe5607dd97a8b7"
}
```
