# Hextech ARAM Cheat Sheet · 海斗小抄

[简体中文](README.md) · **English**　|　Created by **@百香里_** on Bilibili

A Windows companion for **League of Legends ARAM: Mayhem on the Chinese servers**. Compare champions in Champ Select, check how each Augment fits your build, and hold **Tab** to see what to buy next. You can also browse the database and plan builds without opening League.

**[Download for Windows x64](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest/download/HextechAssistant.exe)** · [Release notes and checksum](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases/latest) · [Report an issue](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues)

**Free for personal use only. Commercial use is prohibited.** You can inspect, build and test the source for personal use. Please share the official project or download link. [License terms](#license-and-credits)

> This is an independent fan project. It has no affiliation with or endorsement from Riot Games or Tencent Games. The app displays information. You choose your champion and Augments, buy items and cast abilities yourself. Third-party tools carry account risk. We cannot guarantee that your account will be free of restrictions.

![Draven's database page with Augment comparisons on the left and builds, alternatives and item order on the right](docs/images/draven-guide.png)

*The first tab shows the Work from Home build for Draven. Compare Augment win rates on the left and see core picks, alternatives and item order on the right. Jeweled Gauntlet and Jeweled Bracelet can be held together.*

## Before your first game

The interface and card recognition target Simplified Chinese. The Chinese menu labels below match the app. In these menus, 符文 refers to the Augments offered during the match.

1. **Run** `HextechAssistant.exe`. The first launch unpacks its runtimes, assets and offline database. You do not need to install Python or Node.js separately. Version 0.1.86 is unsigned. You can compare the file's SHA-256 with `SHA256SUMS.txt` from the same release.
2. **Check OCR.** In 运行状态 (Status), check that Chinese OCR is ready and the win rate data is loaded. If OCR is missing, open 启动与诊断 → 中文识别 and click 安装 Windows 中文识别. Follow the Windows prompts. Installation may require internet access and system approval.
3. **Use Borderless mode.** In a match, go to **Esc → Video → Window Mode → Borderless → Confirm**. This lets the overlay appear above the game. The app reads this setting and leaves changes to you.
4. **Choose how the app starts and exits.** Both options under 启动与诊断 → 游戏联动 are on by default for a new installation. You can change either independently. Updates keep your preferences.

<details>
<summary>Verify the download and find your local installation</summary>

Open PowerShell in the download folder. Adjust the filename if needed.

```powershell
Get-FileHash -LiteralPath .\HextechAssistant.exe -Algorithm SHA256
```

Compare the entire hash for the same file and release. If it differs, do not run the file. Download it again from the release page.

The first manual launch saves a copy under `%LOCALAPPDATA%\LOLHextechAssistant\app` and adds 海斗小抄 shortcuts to your desktop and Start menu. You can then use either shortcut. Deleting the download leaves the local copy in place. If you remove the desktop shortcut, the app respects that choice.

</details>

## From Champ Select to the shop

| When | What to look for |
| --- | --- |
| Initial draw | Compare the server-wide win rate and rank at the bottom of each of the three champion cards before choosing. |
| Champ Select | The bench shows available champions' ranks. The left panel shows your team's champion win rates. The lower left lists top Augments for your champion in the Prismatic, Gold and Silver tiers. Open a build on the right to see its core Augments, items and game plan. |
| Loading screen | Check win rates and ranks for all ten champions. These figures describe the champions' overall performance across games. |
| Augment selection | Check each card's rank, then the win rate and comparisons below. The top bar shows core and backup Augments and highlights matches in your hand. After a reroll, let OCR finish reading the new cards. |
| Scoreboard | Hold **Tab** to see core and backup Augments, items and strategy above the scoreboard. Use **← / →** to switch builds. Release Tab to hide the strip. |
| Shop | Recommended purchases and alternatives appear on the right. During Augment selection or while the shop is open, press **Shift + ← / →** to switch builds across panels for your champion. |
| Playbook | Hold **~** for the full guide, including strategy, Augments and items. Click the round icon on the right to pin it. |

## Why can two cards light up at once?

Once the app has confirmed all three or four cards, it checks two things independently. **Which card has the highest win rate in this hand? Which cards are core to the build?** The answers can differ.

| Condition | Default animation | Rule |
| --- | --- | --- |
| Unique highest win rate | Quest upgrade arrows | At least two regular Augments must have comparable data. The app compares the displayed rates to one decimal place. A tie for first gets no winner effect. |
| Core Augment | New quest beam | The card is an unowned core pick for the selected build. With no build selected, the app checks the builds visible in the match. A backup pick alone does not trigger this effect. |
| Both | Ability upgrade flash | One card is both a core pick and the unique win rate leader in the current hand. |

For example, Draven's Work from Home build can highlight 珠光护手 (Jeweled Gauntlet) as a core pick while 亮出你的剑 (Draw Your Sword) leads the hand by win rate. One effect points to the build, the other to past results. Your current Augments and team composition still matter.

![Three recommendation effects presented side by side on a historical replay frame](docs/images/pick.png)

*The replay image combines effects for comparison. Live recommendations depend on the cards offered. After the initial animation, sparkles along the frame keep recommended cards visible. The blue hover outline is a separate setting.*

In 助手设置 → 符文选卡, preview card layouts, choose full, static or no recommendation effects, and control sound and volume separately. Under 选人与加载 and 局内显示, you can toggle bench ranks, team win rates, build suggestions, loading data, the Tab strip and the shop panel.

## Reading the numbers

**The win rate for an Augment counts matches where the champion still held it at the end of the game.** If a quest transforms one Augment into another, the two have separate records. If the original has no data, the app marks it as missing.

| Metric | What it compares |
| --- | --- |
| 持有率 · Hold rate | The share of a champion's games in the sample that ended with this Augment. |
| 同档位次 · Tier rank | Regular Augments on the same champion within one tier, ranked by win rate. Fifth in Prismatic and fifth in Gold come from different lists. Themed abilities and event options stay outside regular rankings. |
| 同档差 · Tier difference | This Augment's win rate minus the simple average for the champion's other regular Augments in that tier with enough samples. Each eligible Augment counts equally. |
| 英雄差 · Champion difference | This champion's win rate with the Augment minus the pooled win rate of all other champions holding the same Augment. |
| 胜率差 · Database and playbook | This champion's win rate with the Augment minus the champion's overall win rate. |

**1 pt means one percentage point.** In the first screenshot Draven wins 51.3% overall and 64.8% when he finishes with 弹跳蜜蜂. The difference is **+13.5 pt**. Players, team compositions and game states vary. The difference cannot predict how much a single pick will change your odds.

**“!” marks fewer than 3,000 observations.** A small sample can still lead the current hand. It does not displace well-sampled Augments on the regular tier leaderboard. Its own rank uses all observed regular Augments in that tier. Missing data does not imply a zero win rate.

## Find a guide or make your own

- **Start with a champion.** In 数据库 → 英雄, filter by role or search by champion name, title or alias. Compare Augments by tier on the left and browse builds, alternatives, purchase order and guide credits on the right.
- **Start with an Augment.** In 数据库 → 符文, search by name, mechanic or effect. See which champions often finish games with it and how those games turn out.
- **Make a build.** On a champion page choose 复制 (Copy) or ＋ 新建 (New). Edit core picks, alternatives, items and strategy. Choose 存为草稿 (Save draft) or 保存并上场 (Save and enable). You can set a default for the champion. Personal builds stay on this PC, with up to four active per champion.

Version 0.1.86 includes China server patch 16.24, data batch 28, through 18 December 2026 at 01:00 Beijing time (UTC+8). It covers **173 champions and 238 Augments**. There are 216 champion-specific guide entries across 104 champions, plus one statistical fallback for every champion, for **389 entries**. The 69 champions without authored guides still have a fallback.

The database keeps the complete list. In a match, up to five builds appear. Guides and enabled personal builds share the first four slots. The final slot is reserved for 高胜率组合, a fallback based on individual Augment and item statistics. **There is no measured win rate for the build as a whole.**

<details>
<summary>See the statistical fallback on the last tab</summary>

![Draven’s statistical fallback and its source credit](docs/images/hero.png)

</details>

## Startup, performance and exit

- **Launch with League.** At Windows sign-in a small launcher waits for the League client to open, then starts the companion.
- **Exit with League.** Once the client has run and both the client and match have closed, a notification appears for about three seconds before the app exits. You can browse the database independently if you have not opened League.
- **Check resource use.** 启动与诊断 → 性能监测 shows current, average and peak CPU and memory use for the companion, plus a breakdown by game phase. It excludes the game. CPU percentages use total system capacity. Memory defaults to the private working set and is labeled when it includes shared memory. Compare similar game phases over similar sampling periods.
- **Pause or exit.** Check 暂停识别与推荐 under 运行状态 to hide the overlays temporarily. Minimizing or closing the main window sends the app to the system tray. Choose 退出助手 in the tray menu to exit. Turn off automatic launch first if you want it to stay closed next time League opens.

## Updates and troubleshooting

**App and data updates are separate.** Click 检查助手更新 in the lower left to check the software version. Download and run a newer version from [Releases](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/releases). If your old build has no online check, use the same download. The footer date in 国服 16.24（时间截止到 261218）means 18 December 2026. 启动与诊断 → 数据更新 shows the full cutoff and batch number.

The repository checks upstream hourly. New statistics for the same patch and Augment pool go to the [data branch](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/tree/data) after validation. Patch changes, pool changes and new guides require review. The app checks hourly while idle, defers checks during matches and keeps the last valid data if a request or validation fails. Routine data refreshes do not require a new EXE.

| Symptom | First checks |
| --- | --- |
| Overlays are missing | Check whether recognition is paused, the game is in Borderless mode and the relevant panel is enabled in 助手设置. |
| Cards appear without highlights | Check OCR, data status and effect settings. Wait for recognition after rerolling. Ties, missing comparisons and a lack of core matches can leave cards unmarked. |
| Launching or exiting with League fails | Open the client, click 重新检测 under 启动与诊断 → 游戏联动 and check the two independent switches. |

## Local data and feedback

The app reads local League interfaces, Champ Select logs and the saved window mode. Windows OCR reads card names locally. The app draws separate overlays without changing game files or injecting code into the game. After recognition failures, it can retain up to eight sets of cropped images and text locally. [Storage, network requests and startup settings (Chinese)](docs/privacy.md)

Update requests do not require a GitHub account or include your game account, screen images, logs or personal builds. “Star on GitHub” opens the repository in your browser. The app does not collect a GitHub username or check star status. Starring is optional.

When [reporting an issue or proposing a guide](https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues), include the app version, data batch, champion, Augment, resolution and steps to reproduce. Crop screenshots and cover usernames, chat, account details and local paths. For guides, include the patch, core and alternative Augments, purchase order, strategy and source.

Developers can consult [Build instructions](BUILD.md) and [Data updates and tests](cloud/README.md), both in Chinese. Rebuilding requires the matching release EXE for its third-party runtimes and prepared assets.

## License and credits

**Free for personal use only. No commercial use.** The [personal non-commercial license](LICENSE) lets you inspect the project's own source and study, compile, test and use the software on personal devices. You may share the official page and download links. Your rights to view and fork the repository under GitHub's terms remain unchanged.

Without prior written permission from the relevant rights holders, you may not commercialize the project's own source, software or modified versions. This includes selling the software or access, charging for installation, bundling it for sale, integrating it into paid products or offering paid services based on it. This license does not grant permission to publish modified versions or redistribute installers.

Statistics come from [czgreat/aramhex-data](https://github.com/czgreat/aramhex-data) under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). The companion normalizes fields, links champions with Augments, calculates differences and sorts results. Third-party code, game assets, data and guides retain their own terms and permissions. Individual guides credit their sources where available. Game names, logos and assets belong to their respective rights holders. See [Third-party notices](THIRD_PARTY.md).
