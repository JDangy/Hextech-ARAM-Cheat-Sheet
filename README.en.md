# Hextech Assistant · 海克斯助手

[简体中文](README.md) · **English**　|　Based on [海斗小抄](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet) by [@百香里_ on Bilibili](https://space.bilibili.com/147521399)

> An independently maintained modified edition (free test build) based on [yuejianli-z/Hextech-ARAM-Cheat-Sheet](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet) (`yuejianli-z` / [@百香里_](https://space.bilibili.com/147521399)), adding Summoner's Rift Ranked Mode overlays and a dark dual-mode desktop app. Shared free for personal non-commercial use per the upstream author's reply in [Issue #4](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues/4). Its installation path, runtime data, shortcuts, and updater are completely isolated from the original 海斗小抄 app so both can coexist without conflict. See the [Chinese README](README.md) for Ranked Mode details and screenshots.

A Windows companion for League of Legends ARAM: Mayhem and Ranked queues on the Chinese servers. Check champion win rates and matchups before the match, see which Augments fit your build, and find your next item in the shop.

**[Download modified test build (Windows x64)](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest)** · [Original 海斗小抄](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest) · [User guide](docs/guide.en.md) · [Issues](https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/issues)

This modified edition checks and downloads updates from public GitHub Releases with no token required, verifying `SHA256SUMS.txt` and file integrity before you click restart to upgrade. Statistics and game data refresh automatically while idle. The Data Updates page (启动与诊断 → 数据更新) keeps the last 50 local sync results, including checks that found no new data.

After a verified sync, recommendations drop unavailable augments and completed items with no current data. They return when data is available again. The app clears expired snapshots and keeps the current, previous and pending batches. Saved personal builds stay intact.

 [Player data](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/tree/data) · [Sync history](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/refresh-data.yml) · [Download checks](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/actions/workflows/check-download.yml)

Under **Assets**, select the versioned file, such as `HextechAssistant-0.1.88.exe`. The app uses Simplified Chinese Windows OCR. In game, set **Esc → Video → Window Mode → Borderless**.

## First pick

Each card shows the champion’s win rate and rank in China. Singed has a **50.1%** win rate and ranks **65th out of 173**.

![Win rates and ranks under Kennen, Singed and Jax](docs/images/initial.png)

## Champion select

- **Top** — The number on each available champion is their win rate rank.
- **Left** — Compare your team’s picks by win rate and rank. Below the team list, see three suggested Augments per tier and how each compares with its tier average.
- **Right** — Switch builds to preview core Augments, alternatives, item order and strategy.

![Draven in champion select with bench ranks, team stats and build recommendations](docs/images/champ-select.jpg)

## Loading screen

All ten cards show the champion’s win rate and rank in the bottom left corner.

![All ten champion cards with win rates and ranks](docs/images/loading.jpg)

## Augment selection

The top bar lists core and alternative Augments. Above each name is its rank within that tier for your champion. The bottom row shows win rate in games ending with that Augment and comparisons with other Augments and champions.

![The middle card has arrows and the right card has a beam in Draven’s Work from Home build](docs/images/augments.jpg)

The arrows mark 亮出你的剑 (Draw Your Sword) at **59.6%**, the highest win rate in this hand. The beam marks 珠光护手 (Jeweled Gauntlet), a core pick for Draven’s Work from Home build. When a single card fits both conditions, it gets an ability upgrade flash.

## Scoreboard · Tab

Hold **Tab** to see your build above the full scoreboard. Core and alternative Augments appear on the left, with items and strategy on the right. Press **← / →** to switch builds. The shop recommendations follow your selection.

![The scoreboard overlay with Augments, the selected build, items and strategy](docs/images/scoreboard.jpg)

## Shop

The right column lists items in purchase order. Check marks show what you already own. Press **Shift + ← / →** in the shop or during Augment selection to switch builds.

<img src="docs/images/shop.jpg" width="410" alt="The shop with a purchase list on the right and green checks for owned items">

## Playbook

Hold **~** to see how the Augments, items and ability timing work together. Click the round icon on the right of the screen to pin the playbook.

![Draven’s playbook with four builds, Augment win rates, items and gameplay tips](docs/images/playbook.png)

## Desktop database

Browse champions and compare Augments by tier, or select an Augment to see which champions use it. To customize a build, copy one, edit the items or Augments and choose 保存并上场 (Save and enable). The database works even when League is closed.

![Draven’s desktop page with Augment statistics, build notes and item order](docs/images/draven-guide.png)

## Build sources

The app organizes player guides into core Augments, item order and gameplay notes, with additional alternatives where helpful. These are the original videos for three Draven builds.

- 居家办公流 (Work from Home) · [乱斗螃蟹](https://www.bilibili.com/video/BV1etxh61EEP/)
- 弹跳蜜蜂流 · [大汉只是个外号](https://www.bilibili.com/video/BV1ngWq6eEcp/)
- 大腕爆杀流 · [海斗小助手](https://www.bilibili.com/video/BV1aJxi6xEfD/)

For each champion, [@百香里_](https://space.bilibili.com/147521399) compiled the final tab, 高胜率组合, from individual Augment and item statistics. The complete build has no measured win rate of its own.

Match statistics come from [czgreat/aramhex-data](https://github.com/czgreat/aramhex-data) under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). The app groups the data by champion and tier and calculates ranks and differences.

## License and credits

**Free for personal use only. Commercial use is prohibited.** This independently maintained modified edition (free test build) is based on [yuejianli-z/Hextech-ARAM-Cheat-Sheet](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet) (`yuejianli-z` / [@百香里_](https://space.bilibili.com/147521399)); see the author's reply in [Issue #4](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues/4). Installation, data, shortcuts, and updates are fully isolated from the original app. Original license text is kept intact in [LICENSE](LICENSE), and third-party sources and credits are listed in [THIRD_PARTY.md](THIRD_PARTY.md).

This independent fan project is unaffiliated with Riot Games and Tencent Games and has no official endorsement. The app displays information. Players make all picks and purchases. Third-party tools carry account risk.

[Setup, statistics and troubleshooting](docs/guide.en.md) · [Privacy (Chinese)](docs/privacy.md) · [Build from source](BUILD.md) · [Data updates](cloud/README.md)
