# 润记 (RunNote)

一款圆润温润、便携安全的 Windows 本地加密视觉笔记本，集 **图文笔记、涂鸦画板、思维导图、网络拓扑、多端双向加密同步、历史版本、托盘速记与本地离线识别** 于一体。

## 核心功能

- **四合一创作空间**：
  - **图文笔记**：富文本 / Markdown 快捷编辑、选中悬浮格式条、`Ctrl+V` / 拖拽贴图、图片预览与识图、插入画板/导图/拓扑快照卡片，支持直接拖入 `.md` 导入。
  - **涂鸦画板**：高分平滑画笔、荧光笔、矢量整笔橡皮擦、圆角图形与箭头、手写识字、PNG/SVG 导出。
  - **思维导图**：有机贝塞尔曲线分支、`Tab`/`Enter`/方向键快速录入、拖拽重挂父节点、左右均衡 / 向右树自动排版、PNG/SVG/Markdown 导出。
  - **网络拓扑**：11 种圆角设备图标、子网分组框、倒角折线/曲线连线、IP/VLAN/带宽标注、**局域网自动扫描生成拓扑**、PNG/SVG/Markdown 导出。
- **拖拽排位与右侧「分享给其他设备」感应舱**：
  - 左侧栏拖拽笔记卡片自由调整顺序（置顶与普通分区独立持久化）。
  - 拖起笔记即在右侧滑出「分享给其他设备」感应区：拖入已配对设备先匹配校验再发送，拖入「匹配新设备」扫码/配对码完成匹配后自动续发该笔记。
- **面向 Windows ↔ Android 的指定笔记双向同步（内置 [synctool](https://github.com/yellowdking/synctool)）**：
  - 采用 `runnote.note.v2` 跨端同步规范（详见 [docs/SYNC_SPEC.md](docs/SYNC_SPEC.md)），记录每篇笔记的修订版本、内容哈希与已同步设备，支持三路快进合并、并发冲突副本保护、单篇一键再同步与编辑后自动同步。
- **免密远程文字识别（兼容 [ocr-hub](https://github.com/yellowdking/ocr-hub) v0.4.0+）**：
  - 在设置中仅需填入 `IP 地址` 与 `端口`（无需手工管理密钥），即可使用图片/手写识字、贴图自动索引与速记贴图识字。
- **目录便携与本地加密 (`RunNoteConfig/`)**：
  - 绿色便携目录（`RunNote.exe` + `_internal/`），启动即在同级目录自动创建 `RunNoteConfig/`（兼容旧版 `RunNoteData/` 自动迁移，不写入 `%AppData%`）。
  - 支持首次引导设密或暂不设密、随时修改密码、`Ctrl+L` 一键锁屏、空闲自动锁屏、历史版本时间线及 `.rnbak` 加密备份与恢复。
- **系统托盘与全局速记**：
  - 支持关闭时最小化到系统托盘，全局快捷键（默认 `Ctrl+Alt+N`）随时唤起速记浮窗。

## 便携目录结构

```text
任意目录/
├── RunNote.exe            # 启动程序
├── _internal/             # 运行依赖与内置组件
└── RunNoteConfig/         # 同级加密配置与数据目录（启动自动创建）
    ├── vault.json
    ├── config.enc
    ├── index.enc
    ├── sync_state.enc
    ├── notes/<uuid>.rn
    ├── history/<uuid>/*.rnh
    ├── assets/<sha256>.rna
    └── backups/
```

## 运行与打包

### 1. 源码运行
```powershell
pip install -r requirements.txt
python -m runnote.app
```
或双击 `RunNote.bat`。

### 2. 运行测试
```powershell
python -m unittest discover -s tests -v
```

### 3. 打包便携版 `RunNote`
```powershell
python scripts/build_portable.py
```
构建脚本会自动拉取 `synctool.exe` 与离线模型并生成 `dist/RunNote/RunNote.exe`（同时生成便携压缩包 `dist/RunNote-windows-x64.zip` 与安装包 `dist/RunNote-windows-x64-setup.exe`）。
