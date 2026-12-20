# 第三方组件与来源

## 适用范围

本页列出 Windows 发行包使用的第三方代码、数据和资源。各项许可仅对应相关组件。`licenses/` 内的第三方许可不授予助手自有代码的使用权。项目自有源码目前未指定开源许可证。对源码的使用和再发布请先与维护者确认。

## 运行环境与依赖

版本对应本次 Windows x64 构建的资源包。下表链接到随包附带的许可原文，内容完全相同的文件只保留一份。涉及多种许可的组件以其随附声明为准。

| 组件 | 用途 | 许可和声明 |
| --- | --- | --- |
| CPython 3.14.3 | 解包、识别和数据处理 | [Python 及内含组件](licenses/python/LICENSE.txt) |
| Node.js 24.5.0 | 本机推荐计算 | [Node.js 及内含组件](licenses/node/LICENSE.txt) |
| NumPy 2.4.4 | 数组和像素处理 | [主许可](licenses/numpy/LICENSE.txt)、[各子模块](licenses/numpy/) |
| opencv-python 4.13.0.92 | 图像识别与视频解码 | [Python 包](licenses/cv2/LICENSE.txt)、[OpenCV、FFmpeg 等组件](licenses/cv2/LICENSE-3RD-PARTY.txt) |
| Pillow 12.2.0 | 图片处理和绘制 | [Pillow 及内含组件](licenses/pillow/LICENSE) |
| mss 10.2.0 | 读取可见画面 | [mss](licenses/mss/LICENSE.txt) |
| typing_extensions 4.16.0 | Python 类型支持 | [typing_extensions](licenses/typing_extensions/LICENSE) |
| winocr 0.0.15 | 调用 Windows 文字识别 | [winocr](licenses/winocr/LICENSE) |
| winrt-runtime 4.1.0 和 Windows 运行时绑定 | 访问 Windows OCR、图像、存储流和语言设置 | [Python/WinRT](licenses/winrt_runtime/LICENSE) |
| 桌面界面和标题字体 | 界面字重、标题排版。界面字体由 Noto Sans SC 生成静态字重并修改内部名称 | [界面字体](licenses/fonts/OFL.txt)、[标题字体](licenses/fonts/OFL-Serif.txt) |

Windows、.NET Framework、WPF、PowerShell 和简体中文 OCR 由系统提供。Zig 用于编译联动程序，编译器无需随助手一同安装。详见[构建说明](BUILD.md)。

## 统计与玩法

- 原始统计来自 [czgreat/aramhex-data](https://github.com/czgreat/aramhex-data)，采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans)。助手整理了字段、关联英雄和符文、计算差值并排序。发布新版数据时请保留来源、许可链接和修改说明。
- 玩法包含整理后的组合、说明及装备顺序。单条攻略的作者和出处以该条标注为准。本项目未将第三方攻略、视频或图片纳入统计数据许可。

## 游戏内容

《英雄联盟》的名称、标志、图标、插画、声音和其他相关素材归各自权利人所有。本项目由玩家独立制作，与 Riot Games 和腾讯游戏无隶属关系，未获得其官方背书。项目对素材来源的说明不代表获得其再分发授权。
