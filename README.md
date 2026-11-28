# 润记 (RunNote)

一款圆润温润、便携安全的 Windows 本地加密视觉笔记本，集 **图文笔记、涂鸦画板、思维导图、网络拓扑、多端加密同步、历史版本与托盘速记** 于一体。

## 核心功能

- **四合一创作空间**：
  - **图文笔记**：富文本 / Markdown 快捷编辑、选中悬浮格式条、`Ctrl+V` 本地贴图、插入画板/导图/拓扑快照卡片。
  - **涂鸦画板**：高分平滑画笔、荧光笔、矢量整笔橡皮擦、圆角图形与箭头、PNG/SVG 导出。
  - **思维导图**：有机贝塞尔曲线分支、`Tab`/`Enter`/方向键快速录入、拖拽重挂父节点、左右均衡 / 向右树自动排版、PNG/SVG/Markdown 导出。
  - **网络拓扑**：11 种圆角设备图标、子网分组框、倒角折线/曲线连线、IP/VLAN/带宽标注、**局域网自动扫描生成拓扑**、PNG/SVG/Markdown 导出。
- **本地便携加密 (`RunNoteData/`)**：
  - 全部数据、配置、历史版本与同步凭据均加密保存在程序同级 `RunNoteData/` 目录内（不写入 `%AppData%`），整夹拷贝即可随身使用。
  - 支持首次引导设密或暂不设密、随时修改密码、`Ctrl+L` 一键锁屏、空闲自动锁屏及 `.rnbak` 加密备份与恢复。
- **多端加密同步（集成 [synctool](https://github.com/yellowdking/synctool)）**：
  - 支持配置中继服务器、扫码 / 配对码配对设备、发送与接收单篇笔记及单次码分享。
- **历史版本时间线**：
  - 编辑自动留存加密快照，支持手动「存为版本」、预览与一键恢复（恢复前自动保留当前状态）。
- **系统托盘与全局速记**：
  - 支持关闭时最小化到系统托盘，全局快捷键（默认 `Ctrl+Alt+N`）随时唤起速记浮窗。

## 便携目录结构

```text
RunNote/
├── RunNote.exe            # Windows 独立便携程序
├── bin/
│   └── synctool.exe       # 多端同步组件（自动打包）
├── _internal/             # 运行时依赖
└── RunNoteData/           # 同级加密数据目录（首次运行自动创建）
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

### 3. 打包便携版 `RunNote.exe`
```powershell
python scripts/build_portable.py
```
构建脚本会自动从 `yellowdking/synctool` 最新 Release 拉取 `synctool.exe`（若本地 `vendor/synctool.exe` 不存在）并输出完整的便携目录 `dist/RunNote/`。
