# 统计数据自动发布

桌面程序和统计数据分开发版。玩家只需要 EXE。GitHub 托管的任务独立执行，即使维护者关机也会定期检查[公开上游](https://github.com/czgreat/aramhex-data/blob/main/latest.json)。上游决定统计何时更新。定时检查和客户端取数都有延迟。

## 日常流程

1. 默认分支的 [Refresh player statistics](../.github/workflows/refresh-data.yml) 每小时第 17 分钟检查一次。先在临时目录跑离线测试，再读取公开清单。没有新批次时不提交。
2. 同一游戏版本、同一卡池的新一期需要通过序号、时间、口径、校验值、英雄和符文映射、对局总数、装备完整性等检查。程序复用已审核玩法，绝不自动导入新的攻略正文。guide_origin 和攻略内的溯源校验值标明原先的人工审核批次。
3. 通过后将 6 张表、玩法、批次清单以及根目录 latest.json 一次性提交到 data 分支。只允许常规快进推送。读取过程中上游发生变化、校验失败、分支冲突时，当前线上数据保持不变。
4. 客户端通过 GitHub 的公开原始文件地址读取 data 分支。下载或校验失败时继续用上次可用数据，游戏进行时延后检查。旧批次地址保留以便完成正在进行的下载。

## 维护和复核

- data 分支需要已审核的种子，包含 latest.json 和 releases/批次标识/ 下的 8 个文件。保留该分支的 .gitattributes 规则，避免改变 JSON 字节。新版本、新卡池、统计定义变化或新的人工玩法须单独审核。
- 仓库需启用 Actions，允许工作流对 data 分支写入内容。推送使用 GitHub 为当次任务提供的临时身份。无需添加个人令牌或云服务密钥。
- 在 Actions 中打开 Refresh player statistics 并选择 Run workflow。默认勾选 check_only，仅校验。取消勾选后可补发新批次。定时运行自动发布。
- 可选填同源码版本的 release_tag 做独立演练。任务下载该版 HextechAssistant.exe，只解出数据、图标并比对更新模块源码，不启动 Windows 程序。临时模拟上一期序号和时间，保留真实统计值，现场抓取上游，验证客户端激活、重复检查、局内延后、损坏回退及公开地址匿名下载。测试数据不会推送。历史提交的安装包若与当前源码不一致，演练会拒绝继续。
- 任务出错时查看 Actions 日志并开启失败通知，排查上游变化或仓库权限后手动复跑。公开仓库连续 60 天无活动时可能停用定时任务，需在 Actions 重新启用。[GitHub 定时任务说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## 本地复现

从仓库根目录运行。../feed 指向 data 分支的独立检出目录，需保留其中的原始文件和路径。日常发布脚本只需 Python 3.11 或更高版本的标准库。验证压缩包需 Python 3.14 和 Pillow 12.2.0。

```sh
python -B cloud/exercise.py --feed ../feed
python -B cloud/refresh.py --feed ../feed --check
python -B cloud/exercise.py --feed ../feed --live --exe ../HextechAssistant.exe
```

第一条离线模拟更新。第二条只读核验真实上游。第三条执行临时演练，可在末尾加 --public-base https://raw.githubusercontent.com/OWNER/REPO/data/，将 OWNER 和 REPO 换成公开仓库所有者和名称，以测试匿名下载。以上命令均不会推送任何数据。
