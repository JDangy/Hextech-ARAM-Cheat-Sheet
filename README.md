# 海克斯助手 · Hextech Assistant

> 加入光荣的进化吧

**简体中文** · [English](README.en.md)　｜　[下载免费测试版](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest) · [排位模式](#排位模式) · [日常使用](#日常使用) · [海克斯大乱斗](#海克斯大乱斗) · [原仓库、致谢与许可](#原仓库致谢与许可)

打排位时看克制、战绩、对线和打野习惯，打海克斯大乱斗时自动切回大乱斗选卡和出装。本项目是基于 [海斗小抄](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet)（原作者 `yuejianli-z` / B 站 UP 主 [@百香里_](https://space.bilibili.com/147521399)）**独立维护的修改版（免费测试版）**，已获作者回复允许免费分享测试版（见 [原仓库 Issue #4](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues/4)）。个人免费自用、禁止商用，安装目录、运行数据、快捷方式和自动更新都与原版完全隔离，可以和原版海斗小抄同时装在同一台电脑上互不影响。

**[直接下载 Windows 测试版（Releases）](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest)**　·　启动后免口令自动检查公开新版，下载校验通过后再由你点击重启升级。

![海克斯助手桌面控制台，左侧可随时在排位模式和海克斯大乱斗之间切换](docs/images/console-overview.png)

---

## 排位模式

单双排和灵活排位自动生效，切回海克斯大乱斗时自动恢复原版。

### 选人与克制

左右两侧直接列出对面已选英雄的热门克制，带金环说明国服和韩服都推荐，被禁或被选的会自动替补；点分路图标可以手动改摇摆位。顶部提醒阵容缺什么、什么时候发力，锁完英雄后底部会亮出推荐符文，换方案时能看出差异，悬停还能看胜率差。

![排位选人页，顶部提醒阵容，两侧显示克制推荐，底部显示推荐符文](docs/images/ranked-bp-comp.png)

### 禁人与老冤家

禁人时顶部直接列出你最近前 14 分钟打得最难受的英雄，省得临场犹豫。选人时对面要是亮出你常输的老冤家，右侧还会顺手标出之前对线的输赢和经济差。

![排位禁人阶段顶部的常输英雄提醒，以及右侧个人对线记录](docs/images/ranked-bp-ledger.png)

### 后手选英雄

轮到你后手还没锁时，底部会结合对位、队友配合和阵容短板，直接推 3 个本路好打的选择，悬停就能看理由。锁完英雄后自动切回推荐符文。

![排位后手选人时，底部推荐 3 个本路好打的英雄与理由](docs/images/ranked-bp-late-pick.png)

### 加载界面

黑金横条贴在英雄名上方，完全不挡原生符文和召唤师技能。这里只统计最近 25 场纯排位战绩（不混大乱斗），自己的赛季胜率和队友近期胜率分开显示，双排车队、`绝活`、`补(主玩)`、`红温`、`核心` 一眼就能认出来。最底下顺带给对面打野常去哪路开野、前期爱抓哪路，并标明参考了几局。

![排位加载页，双方十人黑金战绩条与底部对面打野开野习惯](docs/images/ranked-loading.jpg)

### 局内按 Tab

局内按住 **Tab**，计分板上方按五条路固定对齐，直接看双方战绩、连胜连败和可见装备经济差，松开就收起来。就算有人隐藏了战绩，也不会缺行错位，身上的装备经济差照样能看。

![局内按住 Tab 查看双方五路对齐的战绩、标签与可见装备经济差](docs/images/ranked-tab.png)

### 局内按 ~ 查对线

按住 **`~`**（或按 **`Alt+~`** 开关）看单杀比例、整体克制和早中后期发力期曲线。当前打到哪个时间段会自动亮起，给一句该打还是该发育的简短提醒，下面顺手算好双方当前可见装备差，也会提示对面打野的开野习惯；玩下路或辅助时，会一起显示搭档和双人组合配合度。

![局内按住 ~ 查看发力期亮起提示、当前可见装备差、单杀比例和下路组合配合度](docs/images/ranked-matchup.png)

### 对线账本

平时在大厅也能翻看：近期排位走势、最难打的 5 个天敌、最容易赢线的 5 个提款机，还有五条路前 14 分钟的平均经济差。数据只存在你自己的电脑里，不联网也能看。

![控制台对线账本，展示近期走势、天敌与提款机榜单及五路前 14 分钟平均经济差](docs/images/ranked-ledger-console.png)

### 敌方技能手动秒表（默认关闭）

想要的话在「排位设置」里自己开。按住 Tab 时敌方技能按钮就在战绩板正下方居中，顺手点一下就能记对面闪现或大招（默认自动扣 5 秒手点延迟），右键清零；松开 Tab 后，还没转好的技能会以无框圆形头像贴边提醒，自己在蓝色方时贴在屏幕左边，在红色方时贴在右边，左右镜像对称：靠屏幕内侧是召唤师技能，靠外侧是大招，统一只显示秒数，快转好时泛暖金色，归零自动消失，完全不挡操作。

<img src="docs/images/ranked-corner-stopwatch.png" width="320" alt="圆形头像手动秒表左右镜像对称：靠屏幕内侧是召唤师技能，靠外侧是大招">

> 注：以上排位配图为实际浮窗效果，排位里的各项开关和预览页都可以在控制台左侧「排位模式」里随时调。

---

## 日常使用

- **游戏开无边框**：游戏内按 **Esc → 视频 → 窗口模式 → 无边框**，浮窗才能正常显示。海克斯大乱斗需要 Windows 自带的简体中文文字识别（在「启动与诊断 → 中文识别」检查安装），打排位不需要。
- **WeGame 启动看不到战绩**：WeGame 启动时如果看不到战绩和段位，在控制台点一下「以管理员重启」就能恢复；平时正常打开就行，不会乱弹管理员窗口。
- **自动清缓存与更新数据**：版本更新后，排位和大乱斗的统计数据会在平时空闲时自动更新；升级后会自动清掉更早的旧缓存不占 C 盘，也能在「启动与诊断」手动点「清理旧版缓存」，不会动你的设置和对线记录。
- **只展示信息、不自动操作**：只展示对局信息，不改游戏文件，不帮你选人、点符文或买装备。想先试试排位浮窗，可以在「排位设置」里打开默认关闭的「自定义与训练模式测试」，或直接用控制台里的预览页看效果。
- **下载安装与免口令更新**：直接从本仓库 [Releases](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest) 下载 `HextechAssistant-*.exe` 即可运行；软件默认免口令检查公开更新，不需要填 GitHub 口令，也不碰原版「海斗小抄」的快捷方式和数据目录。想自己从源码编译请参考 [源码构建](BUILD.md)，日常操作和常见问题见 [使用说明](docs/guide.md) 与 [隐私说明](docs/privacy.md)。

---

## 海克斯大乱斗

### 初选

英雄名下方显示国服胜率和排名。图里的炼金术士胜率 **50.1%**，排名 **65 / 173**。

![三选一时，狂暴之心、炼金术士和武器大师的胜率与排名](docs/images/initial.png)

### 选人

- **顶部**的数字是备选英雄的胜率排名。
- **左侧**列出队友所选英雄的胜率和排名，左下分棱彩、金色、银色三档，各列出当前英雄的三枚推荐符文和同档胜率差。
- **右侧**可以换套路，提前看核心符文、备选符文、出装顺序和打法。

![德莱文选人页，顶部备选栏、左侧队伍数据和右侧居家办公流](docs/images/champ-select.jpg)

### 加载

双方十位英雄的国服胜率和排名都显示在各自卡片的左下角。

![加载页双方十位英雄各自的胜率和排名](docs/images/loading.jpg)

### 选卡

顶栏列出当前套路的核心和备选符文。卡名上方是这枚符文在当前英雄、同一品阶中的排名，卡底是持有胜率、同档差和英雄差。

![居家办公流选卡示例，中间的亮出你的剑有上升箭头，右侧的珠光护手有一道光束](docs/images/augments.jpg)

图里「亮出你的剑」的持有胜率是 **59.6%**，三张里最高，卡上有上升箭头。右边的光束标出了「居家办公流」的核心符文「珠光护手」。如果核心符文的持有胜率也独占第一，卡上会闪出技能强化特效。

### 计分板 · Tab

按住 **Tab**，推荐栏就在双方计分板上方。左边看核心和备选符文，右边看出装和打法。按 **← / →** 切换套路，商店里的推荐也会一起换。

![完整计分板及其上方的推荐栏，左侧为符文，中间切换套路，右侧为装备与玩法说明](docs/images/scoreboard.jpg)

### 商店

推荐装备按购买顺序排在商店右侧，买过的会打勾。打开商店或选卡时，按 **Shift + ← / →** 也能切换套路。

<img src="docs/images/shop.jpg" width="410" alt="商店右侧的出装顺序，已经买到的装备带绿色对勾">

### 玩法手册

按住 **~** 查看这套打法的符文搭配、装备和操作细节。点屏幕右侧的圆形图标可以固定手册。

![玩法手册，德莱文的四套打法、符文胜率、出装和操作细节](docs/images/playbook.png)

### 桌面数据库

不开游戏也能查。选英雄可以比较各档符文，选符文可以反查适合的英雄。想改出装或换掉一枚符文，复制现有套路，改好后点「保存并上场」。

![桌面数据库，左侧按品阶显示德莱文的符文数据，右侧显示攻略和装备](docs/images/draven-guide.png)

---

## 原仓库、致谢与许可

### 原仓库

本项目是基于 [yuejianli-z/Hextech-ARAM-Cheat-Sheet](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet)（原作者：`yuejianli-z`，B 站 UP 主 [@百香里_](https://space.bilibili.com/147521399)）**独立维护的修改版（免费测试版）**，相关授权说明见 [原作者回复（Issue #4）](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues/4)。

本修改版的安装、运行、快捷方式和更新通道均与原版完全隔离，可安心共存：

[本修改版免费测试版下载](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest) · [原版海斗小抄下载](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest) · [原版数据分支](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/tree/data) · [原版同步记录](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/refresh-data.yml) · [原版下载检查](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/check-download.yml) · [反馈问题](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/issues)

### 套路与数据致谢

小抄把玩家攻略里的核心符文、出装顺序和打法整理到英雄页，并补充部分备选。以德莱文为例，点作者名可以看原视频。

- 居家办公流 · [乱斗螃蟹](https://www.bilibili.com/video/BV1etxh61EEP/)
- 弹跳蜜蜂流 · [大汉只是个外号](https://www.bilibili.com/video/BV1ngWq6eEcp/)
- 大腕爆杀流 · [海斗小助手](https://www.bilibili.com/video/BV1aJxi6xEfD/)

每位英雄最后一栏的「高胜率组合」由 [@百香里_](https://space.bilibili.com/147521399) 根据单枚符文和装备的对局数据整理。整套组合没有单独统计胜率。

对局统计来自 [czgreat/aramhex-data](https://github.com/czgreat/aramhex-data)，采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans) 许可。小抄按英雄和品阶整理数据，计算排名与差值。

### 使用许可与免责声明

**免费自用，禁止商用。** 本修改版仅作个人免费测试和学习交流，不收取任何费用，也请不要打包倒卖或用于收费服务。原仓库许可原文见 [LICENSE](LICENSE)，第三方组件与数据来源见 [THIRD_PARTY.md](THIRD_PARTY.md)。

本项目由玩家独立制作，与 Riot Games、腾讯游戏无隶属关系，未获官方背书。助手仅显示信息，选人、选卡和购买装备都由你操作。使用第三方工具存在账号风险。

[安装、统计口径与常见问题](docs/guide.md) · [隐私说明](docs/privacy.md) · [源码构建](BUILD.md) · [数据更新](cloud/README.md)
