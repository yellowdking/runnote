# 润记 (RunNote)

一款圆润温润、便携安全的单文件 Windows 本地加密视觉笔记本，集 **图文笔记、涂鸦画板、思维导图、网络拓扑、多端加密同步、历史版本、托盘速记与可选远程文字识别** 于一体。

## 核心功能

- **四合一创作空间**：
  - **图文笔记**：富文本 / Markdown 快捷编辑、选中悬浮格式条、`Ctrl+V` / 拖拽贴图、图片预览与识图、插入画板/导图/拓扑快照卡片。
  - **涂鸦画板**：高分平滑画笔、荧光笔、矢量整笔橡皮擦、圆角图形与箭头、手写识字、PNG/SVG 导出。
  - **思维导图**：有机贝塞尔曲线分支、`Tab`/`Enter`/方向键快速录入、拖拽重挂父节点、左右均衡 / 向右树自动排版、PNG/SVG/Markdown 导出。
  - **网络拓扑**：11 种圆角设备图标、子网分组框、倒角折线/曲线连线、IP/VLAN/带宽标注、**局域网自动扫描生成拓扑**、PNG/SVG/Markdown 导出。
- **单文件便携与本地加密 (`RunNoteConfig/`)**：
  - 独立单文件 `RunNote.exe`，启动即在同级目录自动创建 `RunNoteConfig/`（兼容旧版 `RunNoteData/` 自动迁移，不写入 `%AppData%`）。
  - 支持首次引导设密或暂不设密、随时修改密码、`Ctrl+L` 一键锁屏、空闲自动锁屏及 `.rnbak` 加密备份与恢复。
- **多端加密同步（内置 [synctool](https://github.com/yellowdking/synctool)）**：
  - 支持配置中继服务器、扫码 / 配对码配对设备、发送与接收单篇笔记及单次码分享。
- **可选文字识别（兼容 [ocr-hub](https://github.com/yellowdking/ocr-hub)）**：
  - 在设置中填入服务地址与密钥即可使用图片/手写识字、贴图自动索引与速记贴图识字，密钥加密保存在 `RunNoteConfig/config.enc`。
- **历史版本时间线**：
  - 编辑自动留存加密快照，支持手动「存为版本」、预览与一键恢复。
- **系统托盘与全局速记**：
  - 支持关闭时最小化到系统托盘，全局快捷键（默认 `Ctrl+Alt+N`）随时唤起速记浮窗。

## 便携目录结构

```text
任意目录/
├── RunNote.exe            # 单文件独立便携程序（内置同步组件）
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

### 3. 打包单文件便携版 `RunNote.exe`
```powershell
python scripts/build_portable.py
```
构建脚本会自动拉取 `synctool.exe` 并打包进单文件 `dist/RunNote.exe`（同时生成 `dist/RunNote-windows-x64.zip`）。
