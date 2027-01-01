# 润记 (RunNote)

一款圆润温润、便携安全的本地加密视觉笔记本，集 **图文笔记、涂鸦画板、思维导图、网络拓扑、语音笔记、多端加密同步、共享空间、临时网页分享、历史版本与纯本地离线识别** 于一体。

## 核心功能

- **五合一创作空间**：
  - **图文笔记**：富文本 / Markdown 快捷编辑、选中悬浮格式条、`Ctrl+V` / 拖拽贴图、四边文字环绕与图片放大预览、内嵌 Office/PDF/视频/语音附件，支持拖入 `.md` 导入及 PDF / 长图 / Markdown 导出。
  - **涂鸦画板**：高分平滑画笔、荧光笔、矢量整笔橡皮擦、套索框选移动、圆角图形与箭头、手写识字与笔迹规整、PNG/SVG 导出。
  - **思维导图**：有机贝塞尔曲线分支、`Tab`/`Enter`/方向键快速录入、拖拽重挂父节点、节点挂载关联笔记、左右均衡 / 向右树自动排版、PNG/SVG/Markdown 导出。
  - **网络拓扑**：圆角设备图标、子网分组框、折线/曲线连线、IP/VLAN/带宽标注、**局域网自动扫描生成拓扑**、PNG/SVG/Markdown 导出。
  - **语音笔记**：本地录音、离线声纹降噪、纯本地语音转文字与多语种翻译。
- **纯本地离线 AI**：
  - 内置离线模型提供图片 OCR 识字、版面识表/公式、语音转文字与笔记语义相关推荐，全程本地处理无需额外配置远程识图服务。
- **主库锁屏与单篇密码锁**：
  - 支持主库密码锁、最小化自动锁屏、空闲自动锁屏以及单篇笔记独立密码锁（隐私加锁笔记自动从搜索、反向链接、共享空间与网页分享中隔离）。
- **跨端加密同步与共享空间（Windows / Android / iOS 互通，内置 [synctool](https://github.com/yellowdking/synctool)）**：
  - 严格区分**双向设备配对**与**单次临时发送**（单次发送不会默认加入已配对设备）。
  - **共享空间**：支持创建单拥有者共享空间并邀请已配对设备加入；普通笔记一键加入/取消共享，源笔记编辑后自动同步最新内容至空间成员，解除配对时自动清理对应权限与空间成员。
  - 支持单篇自动推送、三路快进合并、并发冲突副本保护与双向解除配对。
- **临时网页分享（双轨流式附件）**：
  - 支持将单篇未加锁笔记生成临时只读网页链接，浏览器打开即可阅读图文、表格、清单、图片、涂鸦画布、导图大纲，并支持文档/PDF 下载与音视频播放。
  - 正文与 `≤ 15 MB` 附件本地端到端加密（图片懒加载解密、附件按需解密）；`> 15 MB` 大附件（单文件上限 200 MB、单次分享上限 300 MB）自动走 8 MB 分片流式落盘直链并支持 HTTP `Range` 拖动播放。
  - 支持 `1 小时` / `24 小时` / `7 天` 有效期、`阅后即焚` 以及随时一键撤销；配套轻量服务端源码与部署指南见 [deploy/runnote-share/](deploy/runnote-share/README.md)。
- **目录便携与本地加密 (`RunNoteConfig/`)**：
  - 绿色便携目录（`RunNote.exe` + `_internal/`），启动即在同级目录自动创建 `RunNoteConfig/`，支持历史版本时间线及 `.rnbak` 加密备份与恢复。
- **系统托盘与全局速记**：
  - 支持关闭时最小化到系统托盘，以及全局快捷键（默认 `Ctrl+Alt+N`）唤起速记浮窗。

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
    ├── web_shares.bin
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

### 3. 打包便携版与安装包
```powershell
python scripts/build_portable.py
```
构建脚本会自动拉取 `synctool.exe` 与离线模型并生成 `dist/RunNote/RunNote.exe`、`dist/RunNote-windows-x64.zip` 与 `dist/RunNote-windows-x64-setup.exe`。

### 4. 自部署临时网页分享服务端
详见 [deploy/runnote-share/README.md](deploy/runnote-share/README.md)。
