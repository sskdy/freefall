<h1 align="center">Freefall · Windows 增强版</h1>

<p align="center">用中文说出任务，让桌面助手在屏幕上标出下一步，或在你授权后操作窗口。</p>

<p align="center">
  <a href="https://github.com/sskdy/freefall/releases/download/windows-v0.2.7/Freefall-Windows-0.2.7-x64.msi"><strong>下载 Windows x64 安装包 · 0.2.7</strong></a>　·　
  <a href="https://github.com/sskdy/freefall/releases/tag/windows-v0.2.7">发布说明</a>　·　<a href="#安装与启动">安装与启动</a>　·　
  <a href="clients/windows/README.md">Windows 详细指南</a>　·　
  <a href="README.en.md">English</a>
</p>

<p align="center">
  <img src="assets/windows-preview.png" width="45%" alt="浅色主题下的离线预演面板，可输入任务、选择显示器和预览共享范围">
  <img src="assets/windows-live.png" width="45%" alt="深色主题下的 Live 实时指导设置，可选语音播放、重连对话和单窗口共享">
</p>

<p align="center"><sub>左图为离线预演，右图为 Live 实时指导的启动界面。两张截图均来自 Windows 客户端。</sub></p>

这是 [sskdy 维护的 Windows 分支](https://github.com/sskdy/freefall)，基于 [Freefall 原项目](https://github.com/walidboulanouar/freefall) 开发。桌面端采用 WPF，提供中文面板、系统托盘和全局快捷键。

> **0.2.7 · 应用内更新**　首次升级请手动安装本版。以后可从「设置 → 通用 → 检查更新」或托盘菜单查看新版本。默认启动时每天最多检查一次，可关闭。点击「立即更新」后会验证更新清单签名和安装包哈希，安装并重启。

> **任务执行模式**　在「设置 → 隐私」选择谨慎、智能或自主模式，或切换防截屏保护。新用户默认使用自主模式，升级保留已有选择。自主模式下发送、删除等操作也可能直接执行，连按两次 Esc 可停止。前台控制在目标变化时会重新截图并规划，支持滚动和翻页查找。New API 统一配置见 [.env.example](.env.example)，实时语音要求网关兼容千问 WebSocket 事件。

> **百炼实时听写**　在语音设置选择百炼，复用百炼 API Key，按 Ctrl + Alt + V 听写。麦克风音频将发送至阿里云并按时长计费。开启「仅本地语音」可使用离线模型。Live 对话配置保持不变。

> **首次使用**　推荐使用本仓库的 MSI，已内置 Python 和桌面服务，无需安装开发工具。无需 API Key 就能试用离线演示。

## 选择适合你的模式

| 想做什么 | 选择模式 | 试试这样说 |
| --- | --- | --- |
| 先看操作计划，保留鼠标控制权 | **预演** | “先列出导出这张表的步骤。” |
| 自己动手，让助手在屏幕上标出位置 | **指导** | “帮我圈出浏览器里管理扩展的入口。” |
| 允许助手操作鼠标和键盘 | **控制** | “打开筛选菜单，等我确认下一步。” |
| 只操作选定窗口中可识别的控件 | **后台** | “在飞书的搜索框里输入项目名称。” |
| 一边说话，一边根据变化的画面追问 | **Live** | “看着这份表格，告诉我下一步怎么按日期排序。” |

这些示例需要配置相应模型。离线演示按固定脚本运行。飞书、浏览器和 Office 的后台操作取决于应用版本及其开放的 UI Automation 控件。

## 安装与启动

### 直接安装

1. 确认系统为 Windows x64，已启用 .NET Framework 4.8。下载 [Freefall Windows 0.2.7 安装包（约 54 MiB）](https://github.com/sskdy/freefall/releases/download/windows-v0.2.7/Freefall-Windows-0.2.7-x64.msi)。
2. 退出正在运行的 Freefall，双击 MSI 为当前用户安装。在开始菜单搜索 **Freefall Windows** 并启动。
3. 点击 **试用演示** 体验本机标注。按 **Ctrl + Alt + Space** 呼出面板，连按两次 **Esc** 停止任务。

安装目录为 `%LOCALAPPDATA%\FreefallWindows`。可在 Windows 的“已安装的应用”中卸载。此版本包含 WPF 客户端，不包含独立 Rust 命令行客户端。

> 安装包尚未进行代码签名，Windows 可能提示或阻止运行。请从本仓库下载，并使用 PowerShell 的 `Get-FileHash .\Freefall-Windows-0.2.7-x64.msi` 对照 [SHA-256 校验文件](https://github.com/sskdy/freefall/releases/download/windows-v0.2.7/SHA256SUMS.txt)。请勿关闭系统安全防护。

### 从源码构建（可选）

准备 **Windows x64**、**.NET Framework 4.8**、**Python 3.11** 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。推荐使用 Python 3.11 以兼容可选的本地语音组件。

1. [下载源码 ZIP](https://github.com/sskdy/freefall/archive/refs/heads/main.zip) 并解压。在包含 `pyproject.toml` 的目录打开 PowerShell。也可以用 Git 获取源码。

   ```powershell
   git clone https://github.com/sskdy/freefall.git
   Set-Location freefall
   ```

2. 创建项目环境，安装依赖，编译并启动桌面端。

   ```powershell
   uv venv --python 3.11 .venv
   uv pip install --python .venv/Scripts/python.exe -e '.[dev]'
   & ./clients/windows/desktop/build.ps1
   & ./build/Freefall.exe
   ```

3. 保持默认的 `fake:demo`，点击 **试用演示**。客户端会在本机截取画面并演示标注，不上传画面，也不会点击桌面。

以后直接打开 `build\Freefall.exe` 即可。请保留项目目录和 `.venv`，单独复制 EXE 无法运行。如果主面板已隐藏，按 **Ctrl + Alt + Space** 呼出。

## 接入自己的模型

**安装包用户**打开资源管理器，在地址栏输入 `%LOCALAPPDATA%\FreefallWindows`。**源码用户**打开项目根目录。在对应目录将 `.env.example` 复制为 `.env`。已有配置可以直接编辑，避免覆盖原文件。以下以百炼的 OpenAI 兼容接口为例，请把模型名和密钥替换为你已开通的值。

```dotenv
FREEFALL_PROVIDER=openai-compatible:你的视觉模型名
FREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
OPENAI_COMPATIBLE_API_KEY=你的API密钥
```

重启客户端，确认面板显示所选模型。需要读屏时请选择支持图片输入的模型。请勿提交或分享 `.env`。

**实时语音**　打开 **Live → 实时指导**，可留空实时模型以使用本地听写，也可按 [配置示例](.env.example) 设置 `FREEFALL_LIVE_PROVIDER`。使用实时模型前请核对麦克风和画面接收方。使用本地听写时，识别出的文字及共享画面仍可能发送给规划模型。

## 共享与控制

- **先预览再共享**。可以选显示器或单个窗口。只读模式下可合成同一进程最多 4 个窗口，包括弹窗和其他文档。隐私遮蔽无法覆盖通知、缩略图和内嵌内容，处理敏感信息时建议只共享一个窗口。
- **切走暂停**。从源码构建的 Windows 面板在单窗口任务中会跟踪目标窗口。切到别的窗口后，助手隐藏标注并暂停派发操作。切回原窗口后，仍有效的操作才会继续。暂停期间共享仍在进行，授权和任务超时仍然生效。要结束共享，请连按两次 Esc。
- **跨窗口协作**。在内置 Brain 的 Live 协作模式中选择经授权的窗口，让助手分步处理任务。独立 Brain 支持实时指导和逐步确认的控制，暂不支持多窗口委派。
- **记忆与历史**。可按需启用长期偏好、应用备注和任务历史。开启连续追问后，切换模型或模式时可以确认带入最近 6 条对话，操作授权不会随对话转移。
- **随时停止**。按住 **Ctrl + Alt + V** 听写，松开结束听写。执行过程中可连按两次 **Esc** 或点击共享条停止。

更多设置见 [Windows 使用指南](clients/windows/README.md)。macOS、Linux 和原项目架构见 [英文文档](README.en.md)。本项目遵循 [MIT 许可证](LICENSE)。
