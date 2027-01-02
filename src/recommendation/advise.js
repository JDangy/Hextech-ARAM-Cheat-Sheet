// 推荐命令行入口: 从标准输入读一个 JSON, 把推荐结果以 JSON 写到标准输出。纯计算, 不做截屏、不联网。
// 输入: { heroId, slots: [[卡位1名字...], [卡位2名字...], [卡位3名字...]], liveData?, riotId? }
// 输出: pipeline.run 的结果 + { heroName, playsForHero }
const fs = require('fs');
const path = require('path');
const { run } = require('./pipeline.js');
const snapshots = require('./data-snapshot.js');
// Internal offer workers may be preloaded while a cache file is locked.
// Only this opt-in pipe needs to know which file to check for recovery.
const watchSnapshot = process.argv[2] === '--offer' && process.argv[3] === '--watch-snapshot';
let lockedSource;
const winrateData = snapshots.select(error => {
  if (watchSnapshot && !lockedSource && error.path) lockedSource = error.path;
});
const data = JSON.parse(fs.readFileSync(path.join(__dirname, 'data', 'mvp-data.json'), 'utf8'));
// catalog 决定卡属于哪个选择池 (普通三档 / 主题 / 事件); 没有它就只能保守地不给排名。
let table = JSON.parse(fs.readFileSync(path.join(__dirname, 'data', 'augment-names.json'), 'utf8'))
  .filter(entry => entry.mode === undefined || entry.mode === 'normal');
if (winrateData.resources) {
  // v2 owns the full tier pool, including removals. Keep separate events.
  const byId = new Map(table.filter(row => row.rarity === 'kEventChoice').map(row => [row.id, row]));
  const tiers = {silver:'kSilver', gold:'kGold', prismatic:'kPrismatic'};
  for (const [key, row] of Object.entries(winrateData.resources.augments)) {
    const id = Number(key);
    if (!row.enabled || !row.internal) byId.delete(id);
    else byId.set(id, {...byId.get(id), id, name:row.name, internal:row.internal, rarity:tiers[row.tier]});
  }
  table = [...byId.values()];
  const available = id => byId.has(id) && Object.hasOwn(winrateData.augments, id);
  data.plays = data.plays.filter(play => (play.core || []).every(available))
    .map(play => ({...play, alt: (play.alt || []).filter(available)}));
}
const {history, revision: referenceRevision} = snapshots.previousPeriod(winrateData.meta.patch);
const previousPeriod = require('./period-reference.js').periodLookup(
  winrateData, new Map(table.map(entry => [entry.id, entry])), history, history && history.review);
const Winrate = require('./winrate.js');
const winrate = Winrate.make(winrateData, { catalog: table, previousPeriod });
// A separate cross-hero snapshot. Never mix its sample or ranking into hero WR.
let popularity = null;
try {
  const value = JSON.parse(fs.readFileSync(path.join(__dirname, 'data', 'global-pickrate.json'), 'utf8'));
  if (value.meta && (!winrateData.resources || value.meta.patch === winrateData.meta.patch) && value.meta.scope === 'global' && value.rows && !Array.isArray(value.rows)) popularity = value;
} catch (_) { /* unavailable data remains explicitly absent */ }

function advise(inp) {
  const hero = data.heroes.find((h) => h.id === inp.heroId);
  const out = run({
    heroId: inp.heroId,
    slotsMajority: inp.slots,
    liveData: inp.liveData || null,
    riotId: inp.riotId || null,
    table,
    plays: data.plays,
    creators: data.creators,
  });
  out.heroName = winrateData.resources?.heroes[inp.heroId]?.name || hero?.name || null;
  // 胜率: 候选各自的持有胜率与档内排名; 并给出这个英雄各档胜率最高的, 套路库没数据时也能用
  const ids = out.candidates.map((c) => c.id).filter(Boolean);
  const rankLimit = inp.fullRankings === true ? undefined : 3;
  out.winrate = winrate.hasHero(inp.heroId)
    ? Object.assign(winrate.compare(inp.heroId, ids), {
        top: { silver: winrate.top(inp.heroId, 'silver', 5), gold: winrate.top(inp.heroId, 'gold', 5), prismatic: winrate.top(inp.heroId, 'prismatic', 5) },
        topRanked: {
          silver: winrate.topRanked(inp.heroId, 'silver', rankLimit),
          gold: winrate.topRanked(inp.heroId, 'gold', rankLimit),
          prismatic: winrate.topRanked(inp.heroId, 'prismatic', rankLimit),
        },
        patch: winrate.meta.patch,
        meta: {
          source: winrate.meta.source, license: winrate.meta.license,
          patch: winrate.meta.patch, snapshotAt: winrate.meta.snapshotAt,
          window: winrate.meta.window, builds: winrate.meta.builds,
          sourceSeq: winrate.meta.sourceSeq, balanceScope: winrate.meta.balanceScope,
          validMatches: winrate.meta.validMatches, sourcePath: winrate.meta.sourcePath,
          manifestSha256: winrate.meta.manifestSha256,
          exposure: 'final-six-slots-held-at-game-end', choiceStageStratified: false,
          playerUnlockStatusKnown: false,
          statKind: 'held-winrate', rankPolicyVersion: Winrate.RANK_POLICY_VERSION,
          rankPopulation: Winrate.RANK_POPULATION,
          recommendationRankPopulation: Winrate.RANK_POPULATION,
          lowSampleRankPopulation: Winrate.LOW_SAMPLE_RANK_POPULATION,
          lowSampleThreshold: winrate.meta.lowSampleThreshold || 3000, periodComparisonVersion: 2,
          referenceRevision,
          tierMeanKind: 'unweighted-arithmetic-mean-excluding-self',
          poolSemantics: 'normal-thirds-exclude-theme-and-event-choice',
          catalog: winrate.catalogLoaded ? 'loaded' : 'missing',
        },
      })
    : null;
  // 事件级选择池语义 (这一屏是普通三选一 / 主题系列 / 事件选择), 与逐行 choiceContext 一起给渲染层。
  // 英雄统计缺失时也要能判池: 只靠 catalog + 候选 id, 不因为 winrate=null 丢掉主题识别。
  out.choiceContext = out.winrate ? out.winrate.choiceContext : winrate.choiceContextForIds(ids);
  const globalById = {};
  for (const candidate of out.candidates) {
    const value = popularity && popularity.rows[String(candidate.id)];
    if (value && Number.isFinite(value.pickRate) && value.pickRate >= 0 && value.pickRate <= 100)
      globalById[String(candidate.id)] = Object.assign({}, value, {scope:'global'});
  }
  out.globalPopularity = {meta:popularity ? popularity.meta : null, byId:globalById};
  if (out.winrate) {
    out.winrate.popularityMeta = popularity ? popularity.meta : null;
    for (const row of out.winrate.rows) {
      row.globalPick = globalById[String(row.id)] || null;
    }
  }
  out.heldCoverage = { complete: false, source: 'active-summoner-augment-only' };
  out.playsForHero = data.plays.filter((p) => p.hero === inp.heroId).length;
  if (lockedSource) out._retrySnapshot = lockedSource;
  return out;
}

// Reuse immutable tables for one match and statistics revision. Each line carries
// fresh slots and live player data. A broken worker is restarted by the caller.
if (process.argv[2] === '--offer') {
  const lines = require('node:readline').createInterface({ input: process.stdin, terminal: false });
  lines.on('line', raw => process.stdout.write(JSON.stringify(advise(JSON.parse(raw))) + '\n'));
} else {
  let raw = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', c => { raw += c; });
  process.stdin.on('end', () => process.stdout.write(JSON.stringify(advise(JSON.parse(raw)))));
}

