# 海斗小抄 · Hextech ARAM Cheat Sheet

**简体中文** · [English](README.en.md)　｜　B 站 UP 主 [@百香里_](https://space.bilibili.com/147521399)

《英雄联盟》国服海克斯大乱斗助手。选人时看英雄胜率，发牌时看哪些符文适合这套打法，进商店就能看到下一件装备。

**[下载 Windows 版](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest)** · [使用说明](docs/guide.md) · [反馈问题](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues)

每次启动会检查程序版本，有新版时弹出提醒。胜率、符文和装备数据在空闲时自动更新。「启动与诊断 → 数据更新」保留最近 50 条本地同步结果，未发现新数据的检查也会显示。

新一批数据通过校验后，已下架或没有当期数据的符文和成装会退出推荐，有数据后自动恢复。助手会清理过期缓存，保留当前、上一次可用和待启用的数据。个人套路原文件保留。

[数据分支](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/tree/data) · [同步记录](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/refresh-data.yml) · [下载检查](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/check-download.yml)

在下载页的 **Assets** 里点带版本号的程序，例如 `HextechAssistant-0.1.88.exe`。首次使用请确认 Windows 已安装简体中文 OCR，游戏内按 **Esc → 视频 → 窗口模式 → 无边框**。

## 初选

英雄名下方显示国服胜率和排名。图里的炼金术士胜率 **50.1%**，排名 **65 / 173**。

![三选一时，狂暴之心、炼金术士和武器大师的胜率与排名](docs/images/initial.png)

## 选人

- **顶部**的数字是备选英雄的胜率排名。
- **左侧**列出队友所选英雄的胜率和排名，左下分棱彩、金色、银色三档，各列出当前英雄的三枚推荐符文和同档胜率差。
- **右侧**可以换套路，提前看核心符文、备选符文、出装顺序和打法。

![德莱文选人页，顶部备选栏、左侧队伍数据和右侧居家办公流](docs/images/champ-select.jpg)

## 加载

双方十位英雄的国服胜率和排名都显示在各自卡片的左下角。

![加载页双方十位英雄各自的胜率和排名](docs/images/loading.jpg)

## 选卡

顶栏列出当前套路的核心和备选符文。卡名上方是这枚符文在当前英雄、同一品阶中的排名，卡底是持有胜率、同档差和英雄差。

![居家办公流选卡示例，中间的亮出你的剑有上升箭头，右侧的珠光护手有一道光束](docs/images/augments.jpg)

图里「亮出你的剑」的持有胜率是 **59.6%**，三张里最高，卡上有上升箭头。右边的光束标出了「居家办公流」的核心符文「珠光护手」。如果核心符文的持有胜率也独占第一，卡上会闪出技能强化特效。

## 计分板 · Tab

按住 **Tab**，推荐栏就在双方计分板上方。左边看核心和备选符文，右边看出装和打法。按 **← / →** 切换套路，商店里的推荐也会一起换。

![完整计分板及其上方的推荐栏，左侧为符文，中间切换套路，右侧为装备与玩法说明](docs/images/scoreboard.jpg)

## 商店

推荐装备按购买顺序排在商店右侧，买过的会打勾。打开商店或选卡时，按 **Shift + ← / →** 也能切换套路。

<img src="docs/images/shop.jpg" width="410" alt="商店右侧的出装顺序，已经买到的装备带绿色对勾">

## 玩法手册

按住 **~** 查看这套打法的符文搭配、装备和操作细节。点屏幕右侧的圆形图标可以固定手册。

![玩法手册，德莱文的四套打法、符文胜率、出装和操作细节](docs/images/playbook.png)

## 桌面数据库

不开游戏也能查。选英雄可以比较各档符文，选符文可以反查适合的英雄。想改出装或换掉一枚符文，复制现有套路，改好后点「保存并上场」。

![桌面数据库，左侧按品阶显示德莱文的符文数据，右侧显示攻略和装备](docs/images/draven-guide.png)

## 套路来源

小抄把玩家攻略里的核心符文、出装顺序和打法整理到英雄页，并补充部分备选。以德莱文为例，点作者名可以看原视频。

- 居家办公流 · [乱斗螃蟹](https://www.bilibili.com/video/BV1etxh61EEP/)
- 弹跳蜜蜂流 · [大汉只是个外号](https://www.bilibili.com/video/BV1ngWq6eEcp/)
- 大腕爆杀流 · [海斗小助手](https://www.bilibili.com/video/BV1aJxi6xEfD/)

每位英雄最后一栏的「高胜率组合」由 [@百香里_](https://space.bilibili.com/147521399) 根据单枚符文和装备的对局数据整理。整套组合没有单独统计胜率。

对局统计来自 [czgreat/aramhex-data](https://github.com/czgreat/aramhex-data)，采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans) 许可。小抄按英雄和品阶整理数据，计算排名与差值。

## 使用许可与来源

**个人免费，禁止商用。** 源码供个人学习、编译和测试。请分享项目链接，勿另行分发安装包。详见[使用许可](LICENSE)和[第三方来源](THIRD_PARTY.md)。

本项目由玩家独立制作，与 Riot Games、腾讯游戏无隶属关系，未获官方背书。助手仅显示信息，选人、选卡和购买装备都由你操作。使用第三方工具存在账号风险。

[安装、统计口径与常见问题](docs/guide.md) · [隐私说明](docs/privacy.md) · [源码构建](BUILD.md) · [数据更新](cloud/README.md)
