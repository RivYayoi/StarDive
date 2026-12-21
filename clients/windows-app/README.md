# StarDive Windows 本地测试版 0.0.7

双击便携目录中的 `StarDiveDesktop.exe`，保留同目录的 `bin`、`brain`、Python 文件与配置。系统需要 Windows x64 和 WebView2。程序启动后显示设置和小岛。关闭设置会保留托盘，选择「退出」才能关闭程序。

## 选择任务模型

在「模型与语音 → 模型与服务」选择任务模型。更换服务商对下一次任务生效。请求失败时不会切换到另一家服务。

- 「锐识网关」为初始选择。通过锐识账号使用 `doubao-seed-2-2-turbo`，可能消耗锐识积分。
- 如果旧配置选择了已移除的测试服务，请先重新选择服务。旧凭据仍在本机。不同便携包共用偏好和账号。
- 「火山方舟直连」使用北京区 `coze-2-2-turbo-261215`。输入自己有权使用的方舟 API Key 原文并保存。任务由方舟账号计费。保存只写入本机，无法证明密钥有效或账号已开通该模型。
- 保存后点击「验证密钥」并在系统对话框确认，可单独查询一次北京区模型列表。验证不发送屏幕或指令。模型列表返回 401 时请检查完整密钥、项目和 IP 限制。列表可见性和推理权限需要分别确认。
- 方舟密钥使用当前 Windows 用户的 DPAPI 加密，保存在 `%LOCALAPPDATA%\StarDiveIslandTest007\Service\.stardive\ark_key.bin`，与锐识登录凭据分开。点击「移除密钥」并确认可移除本机副本。更换或退出锐识账号不会移除方舟密钥。
- 锐识连续语音可选豆包播报，默认关闭。开启后将回复文字交给豆包语音直连合成，需要单独保存语音密钥，可能另行计费。
- 语音转写保持独立。要在输入任务前避免上传声音，请在「语音」中使用本机 SenseVoice。
- 选择「实时对话 · 豆包直连」需配合火山方舟直连和单独的豆包语音密钥。点击麦克风后持续传输所选画面和声音，最长 5 分钟。停止或双击 Esc 结束。前台整屏模式可执行语音任务。

整屏操作和单应用操作使用仓库的通用命令。Windows 客户端暂不支持通过 open 命令直接启动应用或文件夹。任务执行结果需要结合实际画面核实。

## 使用

1. 选择任务模型。若使用锐识，请刷新或登录账号。两个版本共用锐识登录状态，退出账号也会影响旧测试版。
2. 在「隐私与安全」选择整块显示器，或选择一个可见进程。切换到单应用或重新选择屏幕时，需要明确选择目标。如果目标已失效，本次任务停止。
3. 默认预演。后台操作通过 UI Automation 和窗口消息工作。整屏后台需要先点击目标再输入，滚动不会授权后续键盘输入。前台控制需先在设置中启用，在小岛核对范围和接收方后提交即授权本轮。敏感操作确认默认开启。管理员窗口、使用自定义输入的游戏和部分浏览器控件可能拒绝后台消息。
4. 点击小岛键盘或按 Ctrl + Shift + Space，先核对共享范围和服务，输入后回车提交。使用本机 SenseVoice 时录音在本机转写，切到锐识转写则单独确认。转写文本可先编辑。
5. 运行任务期间可用小岛、托盘「停止」或连按两次 Esc。管理员窗口可能拦截 Esc。停止不能撤销已执行的操作。

## 结构

- Tauri 2 独立工作区、WebView2 本地页面、托盘和快捷键放在 `src-tauri` 与 `ui`。结构参考 [freefall-windows](https://github.com/lingdujieshuo/freefall-windows/tree/c82914b05135a308e14cb09ea63f05deb3792c80/clients/windows-app)。图标来自本仓库。图形入口不加载 WPF。
- `bridge.py` 用独立管道启动仓库的 Python 服务和 Rust 控制客户端，检查一次性所有者证明和唯一接收方。操作确认沿用本机安全设置。模型输出作为数据呈现。子进程继承的模型配置由 Rust 启动器清理。
- `native.py` 枚举物理显示器和应用实例。所选显示器绑定句柄和边界，单应用额外核对 PID 与进程启动时间。单应用捕获失败不会退回整屏。
- 原 `windows-ui` 的 WPF 代码和发布流程保留。便携版沿用原桌面配置模板，安装包复用 NSIS 脚本并使用独立安装目录。

## 本地构建与验证

使用 PowerShell 7、Rust MSVC、Windows SDK 和已经准备好的可信 Windows 0.0.7 内嵌 Python 运行时。参数 Brain 指向包含 python 和 models 的目录。构建脚本复用依赖并单独复制本仓库 src/freefall，要求输出目录未被占用。产物使用本地 dev 配置，未经签名。

```powershell
$runtime = 'clients/windows/packaging/out/stage/brain'
$out = 'dist/StarDive-Windows-0.0.7-Tauri'
& ./clients/windows-app/build.ps1 -Brain $runtime -Output $out
& "$out/brain/python/python.exe" -I -B -X utf8 -u clients/windows-app/tests/offline.py
cargo test --manifest-path clients/Cargo.toml --locked -p freefall-windows -p freefall-client-core --lib
```

`tests/webview.cjs` 使用本机 Playwright 和临时 WebView2 用户目录。传入便携目录、尚不存在的配置目录、截图输出目录。仅在没有其他 Tauri 实例时运行。它只操作测试界面。

`tests/vision.py` 仅在用户授权的空闲桌面上运行。先在专门的测试副本中把内嵌 python.exe 复制成同目录的 VisionSample0.exe 和 VisionSample1.exe，设置进程级 STARDIVE_TEST_BACKGROUND=1。用该副本内嵌 Python 加 -I -B 运行脚本并分别传入 full、private、stop。样例会短暂覆盖主屏。测试专用本地颜色检测器只读内存帧，不依赖云模型。不要把这个测试当作锐识模型验收。

## 本地安装包

使用 PowerShell 7 和 NSIS 3，将 makensis.exe 放入 PATH。仅从刚构建、可信且未经运行的便携目录打包，输出文件必须位于该目录之外且尚不存在。在上面的构建命令后运行以下命令。

~~~powershell
& ./windows-ui/package.ps1 -CaptionStage $out -CaptionOutput 'dist/StarDive-Caption-Setup.exe'
~~~

生成当前用户安装程序和 SHA-256 校验文件，不签名、不发布。安装目标机仍需 WebView2。离线用例覆盖合成画面和模拟回执，混合 DPI、真实语音打断和各应用的窗口关闭效果需要实机复核。
