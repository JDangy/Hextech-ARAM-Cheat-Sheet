# 从源码构建 Windows 桌面版

普通用户可以直接在 [Releases](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest) 下载带版本号的程序，例如 `HextechAssistant-0.1.88.exe`。下面的步骤适合希望核对、修改或重新编译桌面版的开发者。

## 构建范围

公开仓库包含桌面界面、游戏联动、识别、推荐、更新和启动解包的源码。构建脚本从同版本正式 EXE 取得第三方解释器和依赖、已处理的图标与字体、音视频资源及离线数据。它用本地源码替换包内的助手脚本，重新编译 C# 主程序和 C++ 联动程序，并重建每个文件的校验值。

这条路径需要一个可信的发行包作为资源输入。它不包含私人对局录像、内部审核资料和原始美术资源的重制流程。独立构建的时间、压缩设置和程序集信息会影响文件校验值。请勿以本地重编译结果冒充正式发布文件。

## 准备工具

- Windows 10 或 11 x64，启用 .NET Framework 4.8 和 Windows PowerShell 5.1。构建使用系统自带的 C# 编译器、WPF 和 WinMetadata。
- 64 位 Python 3.14，使用其标准库中的 ZIP Zstandard 支持。
- Zig 0.13.0。可以把 `zig.exe` 所在目录加入 PATH，或配置 `LOL_ZIG`。也可预装 Python 包 `ziglang==0.13.0`。
- 建议使用较短的本机路径并预留 3 GB 可用空间，供编译缓存和解包测试使用。首次装工具时需要联网。备齐工具及资源包后即可离线构建。

## 构建与验证

1. 获取与发行标签一致的仓库源码，在根目录新建 `seed` 文件夹。
2. 将同一发行页的 EXE 与 `SHA256SUMS.txt` 放入 `seed`。构建 0.1.88 时也可使用 [0.1.87 正式版](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/tag/v0.1.87) 的资源。保留原始文件名，每次只放一份安装包。校验值必须取自可信的发行页。
3. 从仓库根目录运行以下 PowerShell 命令。带版本号的附件和历史固定文件名均可使用。

```powershell
$version = '0.1.122'
$files = @(Get-ChildItem -LiteralPath .\seed -File | Where-Object { $_.Name -match '^HextechAssistant(?:-[0-9]{1,4}(?:\.[0-9]{1,4}){2})?\.exe$' })
if ($files.Count -ne 1) { throw "请在 seed 目录保留一份发行包" }
$seed = $files[0]
$pattern = '^[A-Fa-f0-9]{64}\s+\*?' + [regex]::Escape($seed.Name) + '$'
$lines = @(Get-Content -LiteralPath .\seed\SHA256SUMS.txt | Where-Object { $_ -match $pattern })
if ($lines.Count -ne 1) { throw "未找到与文件名匹配的唯一 EXE 校验值" }
$digest = ($lines[0] -split '\s+')[0]
python -B -X utf8 build_standalone.py --seed $seed.FullName --sha256 $digest --version $version --check
```

结果写入 `build/HextechAssistant-0.1.122.exe`。输入包保持不变。校验或编译失败时不会替换上次成功的输出。构建必须显式传入 `--version`（不再静默回落到 `0.1.88`），`--check` 会同时核对输出 EXE 的 `ProductVersion`、`ProductName` 与清单一致性。

`--check` 会在一次性工作目录调用新程序的解包逻辑，检查冷启动和缓存复用，逐项比对解包后的助手脚本，最后用包内 Python 执行离线回归测试。它不启动游戏或安装登录联动。依赖私人录像、截图和旧发布记录的测试在报告中标记为跳过。常规编译可以省略此选项。

## 源码位置

| 文件 | 用途 |
| --- | --- |
| `build_standalone.py` | 从仓库根目录构建并验证 Windows 发行包 |
| `desktop/` | C#、XAML 和应用清单，包含 WPF 桌面、设置、数据库、托盘、联动和启动器 |
| `desktop/LeagueLink.cpp` | 随游戏启动与退出的轻量程序 |
| `src/` | 选人、局内显示、OCR、监控和玩家数据更新 |
| `mvp-src/` | Node.js 推荐、统计和装备辅助逻辑 |
| `tools/` | 版本号、资源整理和打包辅助工具，`bundle_unpack.py` 负责首次解压及文件校验 |
| `tests/` | 使用模拟输入和正式资源的回归测试 |

游戏运行时的中文屏幕识别需要 Windows 简体中文 OCR 组件。离线测试不证明对局、云端定时发布或每种用户电脑上的完整行为。
