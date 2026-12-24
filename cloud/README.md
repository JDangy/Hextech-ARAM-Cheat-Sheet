# 玩家数据自动发布

GitHub Actions 的 [Refresh player statistics](../.github/workflows/refresh-data.yml) 每小时第 17 分钟尝试运行。它读取 [AramHex 常规模式统计](https://github.com/czgreat/aramhex-data/blob/main/latest.json)和 [CommunityDragon](https://raw.communitydragon.org/) 同版本游戏资料。无需作者电脑在线。定时运行、上游出数和客户端下载均有延迟。

## 两个入口

- 0.1.87 起读 `latest-v2.json`。同一修订下包含原始统计、`manifest.json` 和 `resources.json`，按需带装备和已审核攻略。资源含符文目录、中文名、品阶、内部名、英雄、装备及小图。客户端核对文件摘要、身份及图像后在空闲时切换。
- 旧版读 `latest.json`。同补丁、统计口径和原有目录都兼容时继续推进。卡池发生不兼容变化时，旧指针停在最近兼容批次，新入口独立推进。保留旧目录供已开始的下载使用。

## 发布规则

1. 校验版本、期号、窗口、来源许可、文件大小和摘要，复算胜场和持有记录。同一期有修订时重新校验整批数据。新补丁和统计截止时间都向前时，允许重新计期。沿用旧期的装备保留来源，客户端不会当作本期推荐。
2. 通过游戏 ID 合并同版本的 Kiwi 定义、简体中文字符串、英雄和装备。统计和游戏资源都通过校验后，缺少当期样本、已禁用或身份不符的符文退出推荐。任务完成后会换卡的「尊我为王」可供识别，不计算胜率。缺少当期样本的成装退出推荐。旧客户端可通过停用标记识别已退场的符文。
3. 仅从固定游戏资源地址取图，解码为最大 64 像素的 PNG，资源包上限 14 MiB。同版同源已验证图片可复用。五分钟后停止派发新图片任务，缺图可在下一小时补齐。即使期号未变，也会检查游戏资源变动。
4. 新入口忽略已被正式版替换的旧攻略附件。继续使用应用内的已审库，其他有效附件保留原始文字、作者和审核来源。没有新攻略时不自动编写。
5. 发布前复读上游清单。数据异常、并发变更或推送冲突时不覆盖线上指针。数据文件与两个入口通过一次快进提交发布到 data 分支。任务仅使用当次 GitHub 临时凭据。

## 本机数据保留

0.1.88 起，选卡、资料库、计分板和商店按本期数据展示。核心符文缺失的套路暂时隐藏，备选和出装只显示仍有效的条目。数据恢复后按同一规则重新展示。个人套路的原文件不改动。

助手空闲时检查更新。同步成功或确认无新数据后，自动清理已过期的完整数据缓存。当前批次、上次可用批次和等待启用的批次保留。下载失败、完整性校验失败或对局中不会执行清理。目录里有不明文件或链接时跳过该目录。

## 演练

在 Actions 手动运行时默认勾选 check_only，仅验证。取消勾选可发布更新。可填与源码对应的单个 release_tag，例如 v0.1.88，增加真实客户端演练。任务优先下载标签对应的 `HextechAssistant-0.1.88.exe`。历史发行页缺少带版本号的附件时，才查找 `HextechAssistant.exe`。它从发布 EXE 提取数据与图标，核对更新模块，验证激活、重复检查、对局内延后、损坏保留和公开下载。它不会启动 Windows 程序。旧版协议由独立离线测试覆盖。

本地从源码根目录运行，使用 Python 3.14 和 Pillow 12.2.0，../feed 为 data 分支的独立检出。前两条使用临时目录离线演练，后两条联网只读核验。均不会推送。

```sh
python -B cloud/exercise.py --feed ../feed
python -B cloud/test_publish.py --feed ../feed
python -B cloud/refresh.py --feed ../feed --check
python -B cloud/exercise.py --feed ../feed --live --exe ../HextechAssistant-0.1.88.exe
```

工作流依赖已审核的旧版种子。保留 data 分支的 .gitattributes 以避免换行变化。若仓库定时任务停用，需要在 Actions 里恢复。详见 [GitHub 定时任务说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。

## 排位 BP Counter 离线双源快照刷新

排位 BP 外侧 Top 3 Counter 默认读取随包内置的双源交叉校验快照 `mvp-src/data/ranked-counters-dual.json`（打包后位于 `mvp/data/ranked-counters-dual.json`），融合国服腾讯 101（`qq101`）与 OP.GG 韩服翡翠+（`opgg` `kr` / `emerald_plus`）。可用以下命令在联网环境下礼貌限速刷新全量快照（支持 `--cache-dir` 断点续传）：

```sh
python -B cloud/ranked_counter_sync.py --source dual --region kr --tier emerald_plus --workers 4 --delay 0.12 --cache-dir .cache/ranked-counter --out mvp-src/data/ranked-counters-dual.json
```

也支持通过 `--source qq101` 或 `--source opgg` 单独生成单源快照。运行期还可通过环境变量 `LOL_RANKED_COUNTERS` 或用户目录 `%LOCALAPPDATA%\Temp\lol-probe\ranked-counters\ranked-counters-{source}.json` 覆盖内置快照。
