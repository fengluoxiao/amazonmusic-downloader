# Amazon Music Downloader · WinUI 3

Windows 桌面下载工具，支持原生 **Sony 360 Reality Audio、Dolby Atmos 和无损 FLAC**。界面由 Python + win32more 调用真实 WinUI 3；一个 EXE 即可启动。

## 下载与启动

**[下载 AmazonMusic360RA.exe](https://github.com/fengluoxiao/amazonmusic-downloader/raw/refs/heads/main/dist/AmazonMusic360RA.exe)**

双击 EXE，使用电脑上已安装的 **64 位 Python 3.10–3.13**，推荐 Python 3.12。没有兼容的 Python 时会弹窗提示安装，不会捆绑或下载 Python 解释器。

**WinUI 和下载器所需的 Python 依赖已经打包进 EXE。** 首次启动只解压内置依赖，随后直接打开 GUI，不运行 pip、不联网安装依赖，也不要求使用 CMD。程序按本机 Python 版本使用对应的扩展模块。

系统要求：Windows 10 2004（19041）以上或 Windows 11、x64。WinUI 3 还需要 [微软 Windows App Runtime 1.8 x64](https://aka.ms/windowsappsdk/1.8/latest/windowsappruntimeinstall-x64.exe)；缺少时程序会提示。无需安装 .NET SDK 或 Visual Studio。

## 使用

1. 点击 **初始化环境**。从 GitHub 获取固定版本的下载器及 API 子模块，并使用 EXE 内置依赖校验。安装了 Git 时使用 Git，没有 Git 时自动下载 ZIP；EXE 模式不创建 Python 虚拟环境，不执行 pip。
2. 已保存或导入过账号时，可直接使用。否则选择账号地区（如 `US`、`JP`），点击 **登录 Amazon Music** → **打开登录页**，自行在浏览器完成登录，再将地址栏中的完整回调链接粘贴到 GUI 并提交。
3. 也可以点击 **导入已有登录**，选择原下载器包含 `config.json` 和 `credentials.bin` 的 `config` 文件夹。导入的凭据仅保存在本机。
4. 粘贴歌曲或专辑链接，选择音质、保存目录，点击 **开始下载**。

支持多条链接、聊天中转义的 `https\://`、Markdown 链接和独立 ASIN，自动去重。

**专辑内的单曲链接只下载那首歌。** 例如 `.../albums/ALBUM_ID?trackAsin=TRACK_ID` 会优先读取 `trackAsin`；没有 `trackAsin` 的专辑链接才下载整张专辑。

| 音质 | 选择与保存方式 |
| --- | --- |
| 360 Reality Audio | 最高可用 MPEG-H 码率，原生 MP4 |
| Dolby Atmos | 最高可用 E-AC-3 JOC 码率，原生 MP4 |
| Ultra HD / HD | 可用的对应无损 FLAC 音轨 |

360RA / Atmos 不可用时跳过并注明，不自动回退到 FLAC。此版本暂不支持 AC-4、歌手主页和歌单。封面、内嵌歌词及 LRC 取决于平台返回内容。

文件按“专辑艺术家 / 专辑 / 曲目”保存。已有文件先核验实际格式再跳过；音质不符时会提示使用其他目录，不覆盖原文件。不同音质建议分别保存。

**停止** 会结束当前任务及其下载子进程，保留已完成文件。再次运行重新核验已有文件后继续；中断的单首需要重新下载。

## 本机数据

- 默认音乐目录：`用户目录\Music\AmazonMusic`，可在 GUI 修改。
- 依赖缓存、源码、登录凭据和设置：`%LOCALAPPDATA%\AmazonMusicWinUI`。
- 每次任务在保存目录的 `_reports` 中生成 JSON 结果和 SHA-256 清单，记录实际编码、时长、采样率、封面/歌词及失败曲目。
- EXE 更新沿用本机保存的账号和设置。源码仓库、EXE 均不含个人账号凭据；换电脑需要自行登录或导入。
- 支持按地区选择已保存账号；同地区多个账号暂不提供独立选择器。
- 原下载环境可通过本机 `backend.json` 复用。重新初始化时获取本程序自己的源码，不改动原下载器环境。

## 源码与构建

```text
amazon_music_winui.py          WinUI 界面、初始化、登录与下载任务
launcher/ExeLauncher.cs        本机 Python 检测、内置依赖解压和 EXE 启动器
requirements-vendor.lock       固定的第三方依赖版本
tools/bundle_dependencies.py   构建依赖包及 Python 3.10–3.13 的扩展模块
build.ps1                     编译单文件 EXE
tests/test_app.py             链接解析、登录桥接和空间音频选择测试
dist/AmazonMusic360RA.exe      可直接下载的成品
```

在 Windows 上安装 64 位 Python 3.12，运行：

```powershell
.\build.ps1
```

构建时联网下载第三方依赖到 `build/`，生成不含 Python 的依赖 ZIP，再用 Windows 自带 .NET Framework C# 编译器把源码和依赖嵌入 EXE。成品位于 `dist/AmazonMusic360RA.exe`。

已有依赖 ZIP 时可使用 `./build.ps1 -SkipDependencies` 重新编译。构建产物和个人配置已通过 `.gitignore` 排除，只有 `dist` 中的成品 EXE 随仓库保存。

自动测试需要可导入初始化后的 `amzdl` 后端，例如使用先前独立环境中的 Python：

```powershell
python -m unittest discover -s tests -v
```

可执行 `AmazonMusic360RA.exe --diagnose 检查报告路径` 做无窗口诊断：检测本机 Python，解压依赖，在禁用网络连接的条件下从内置依赖导入 WinUI 和下载依赖。不会打开主界面或自动操作桌面。

已在 Windows / Python 3.12 验证实际下载和原生音频文件核验；此前检查过真实 WinUI 窗口、原生文件夹选择框及输入提示。浏览器登录由用户手动完成。Python 3.10、3.11、3.13 包含对应官方扩展 wheel，尚未分别运行整套 GUI。

## 上游项目

- 界面绑定：[ynkdir/py-win32more](https://github.com/ynkdir/py-win32more)，Win32more 0.8.1 / Windows App SDK 1.8。
- 下载器：[allclients2/downloader](https://github.com/allclients2/downloader)，固定提交 `fca0ebb629b929ab3ab34da7e601e33d64ce3586`。
- API 子模块：[bascurtiz/orpheusdl-amazonmusic](https://github.com/bascurtiz/orpheusdl-amazonmusic)，固定提交 `964b0fd5278fe20306be20ab64f2cafb026945fb`。

第三方依赖按各自许可证分发，原始许可证及包元数据保留在 EXE 内置依赖中。修复/重新初始化使用上述固定版本，不自动跟随上游最新版本。
