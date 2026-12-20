/* 英雄 x 海克斯胜率查询 (纯函数, 无 I/O)。数据来自 data/winrate.json (aramhex-data 16.22, CC BY-NC 4.0, 需署名、非商业)。
   各卡按可比较周期的持有胜负合算。样本充足的普通卡与推荐榜共用档内位次；
   低样本卡仅保留带 low 标志的全观察样本位次，不挤占推荐榜或正常卡片的名次。
   档位 rarity: silver 银色 / gold 金色 / prismatic 棱彩。

   池子语义 (见 augment-catalog.js): 只有 kind='augment' 的普通三档卡参与档内排名;
   主题卡 (如 Pentakill 主题系列) 与事件选择卡 rankScope='none', 不给档内位次, 展示 tier 也为 null
   (源表的技术 rarity 保留在 sourceRarity)。没有 catalog 时一律保守: 不给排名。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./augment-catalog.js'));
  else root.HexWinrate = factory(root.HexAugmentCatalog);
})(typeof self !== 'undefined' ? self : this, function (Catalog) {
  const TIERS = ['silver', 'gold', 'prismatic'];
  const TIER_TEXT = { silver: '银色', gold: '金色', prismatic: '棱彩' };
  const RANK_POLICY_VERSION = 3;
  const RANK_POPULATION = 'hero-rarity-non-low-sample-normal-pool-only';
  const LOW_SAMPLE_RANK_POPULATION = 'hero-rarity-all-observed-normal-pool';

  function make(data, options) {
    const opts = options || {};
    const catalog = Catalog.index(opts.catalog);
    const catalogLoaded = catalog.size > 0;
    const effectiveByHero = new Map();
    const peersByHero = new Map();

    const stat = (heroId, augId) => {
      const row = recordsFor(heroId)[augId];
      if (!observed(row)) return null;
      const hero = data.heroes[heroId];
      const heroGames = row[5];
      const out = {
        games: row[0], wr: row[1], low: !!row[2], wins:row[3] ?? null, sample:row[4],
        hold: Number.isSafeInteger(heroGames) && row[0] <= heroGames ? row[0] / heroGames : null,
        delta: hero ? row[1] - hero.wr : null,
        // 同档均线三件套: 只对普通三档、非低样本的卡有意义; 主题/事件/低样本一律 null。
        tierMeanWr: null, deltaTierMean: null, tierPeerCount: null,
      };
      const info = classify(augId);
      if (info.rankScope === 'tier' && !out.low) {
        const t = tierStats(heroId, info.poolId, augId);
        out.tierMeanWr = t.mean;
        out.tierPeerCount = t.count;
        out.deltaTierMean = t.mean === null ? null : row[1] - t.mean;
      }
      return out;
    };

    // 分类: 有 catalog 按 internal 判; 没有则 unknown (保守, 不进榜)
    const classify = (augId) => {
      const info = Catalog.classifyRaw(catalogLoaded ? catalog.get(Number(augId)) : null);
      return Object.assign({}, info, { catalog: catalogLoaded ? 'loaded' : 'missing' });
    };
    const rankable = (augId) => classify(augId).rankScope === 'tier';

    // 展示用档位: 普通三档才给 tier; 主题/事件/未知 -> null
    const tierOf = (augId) => (rankable(augId) ? classify(augId).poolId : null);
    // 源表技术档位 (仅用于说明, 不参与排名)
    const sourceRarity = (augId) => {
      const info = classify(augId);
      if (info.sourceRarity) return info.sourceRarity;
      const row = data.augments[augId] || {};
      return row.rarity || null;
    };
    // 胜率表里的档 (旧字段), 保留给兼容调用
    const rawTier = (augId) => (data.augments[augId] || {}).rarity || null;

    function observed(row) {
      return Array.isArray(row) && Number.isSafeInteger(row[0]) && row[0] > 0 &&
        Number.isFinite(row[1]) && row[1] >= 0 && row[1] <= 1;
    }

    function currentWins(row) {
      if (row.length >= 4) {
        const wins = row[3];
        return Number.isSafeInteger(wins) && wins >= 0 && wins <= row[0] &&
          Math.abs(wins / row[0] - row[1]) <= .000001 ? wins : null;
      }
      // Older clients saved a rate rounded to six decimal places. Use it only if exactly
      // one integer win count can produce that rate within the rounding interval.
      const bound = row[0] * .0000005 + Number.EPSILON * row[0];
      const estimate = row[0] * row[1];
      const lo = Math.max(0, Math.ceil(estimate - bound));
      const hi = Math.min(row[0], Math.floor(estimate + bound));
      return lo === hi ? lo : null;
    }

    // Match the selected hero's data window, and leave its own holdings out of the baseline.
    function otherHeroDifference(heroId, augId, stat, context) {
      let games = 0, wins = 0;
      for (const other of Object.keys(data.heroes)) {
        if (other === String(heroId)) continue;
        const current = data.ha[other]?.[augId];
        if (current !== undefined) {
          if (!observed(current)) return null;
          const count = currentWins(current);
          if (count === null) return null;
          games += current[0];
          wins += count;
        }
        if (stat.sample?.previousGames) {
          const prior = opts.previousPeriod(other, augId, context);
          if (prior?.status === 'observed') {
            if (!Number.isSafeInteger(prior.wins) || !Number.isSafeInteger(prior.games) ||
                prior.wins < 0 || prior.wins > prior.games) return null;
            games += prior.games;
            wins += prior.wins;
          }
        }
      }
      return games ? stat.wr - wins / games : null;
    }

    function recordsFor(heroId) {
      const key = String(heroId);
      if (effectiveByHero.has(key)) return effectiveByHero.get(key);
      const current = data.ha[key] || {};
      const records = {};
      // The active source's augment IDs bound the historical search, including rows
      // observed only in the older window. Retired IDs cannot reappear in the ranks.
      const ids = opts.previousPeriod && data.heroes[key] ? Object.keys(data.augments) : Object.keys(current);
      for (const id of ids) {
        const row = current[id];
        if (row !== undefined && !observed(row)) continue;
        const n = row ? row[0] : 0;
        const wins = row ? currentWins(row) : 0;
        const ref = opts.previousPeriod && opts.previousPeriod(heroId, id, classify(id));
        const usePrior = ref && ref.status === 'observed' && Number.isSafeInteger(ref.wins) && wins !== null;
        if (!n && !usePrior) continue;
        const previousGames = usePrior ? ref.games : 0;
        const games = n + previousGames;
        const totalWins = usePrior ? wins + ref.wins : wins;
        const rate = totalWins === null ? row[1] : totalWins / games;
        const low = usePrior ? Number(games < data.meta.lowSampleThreshold) : row[2];
        const sample = {currentGames:n, previousGames, previousPatch:ref?.patch ?? null,
          reason:usePrior ? 'pooled' : ref?.status === 'observed' ? 'missing-wins' : (ref?.status || 'current')};
        if (usePrior) sample.previousWindow = ref.window;
        const heroGames = data.heroes[key]?.games;
        const periodGames = Number.isSafeInteger(heroGames) && (!usePrior || Number.isSafeInteger(ref.heroGames))
          ? heroGames + (usePrior ? ref.heroGames : 0) : null;
        records[id] = [games, rate, low, totalWins, sample, periodGames];
      }
      effectiveByHero.set(key, records);
      return records;
    }

    const peersInTier = (heroId, tier) => {
      const hero = String(heroId);
      if (!peersByHero.has(hero)) {
        const groups = {silver:[], gold:[], prismatic:[]};
        for (const id of Object.keys(recordsFor(hero))) {
          const group = tierOf(id);
          if (groups[group]) groups[group].push(id);
        }
        peersByHero.set(hero, groups);
      }
      return peersByHero.get(hero)[tier] || [];
    };

    function rankInTier(peers, records, wr) {
      return 1 + peers.filter(id => records[id][1] > wr).length;
    }

    const eligiblePeersInTier = (heroId, tier) => {
      const records = recordsFor(heroId);
      return peersInTier(heroId, tier).filter(id => !records[id][2]);
    };

    // 同档均线: 本英雄同品阶、非低样本、普通池里「排除本卡后」的算术平均 (不按人气加权)。
    // 主题/事件卡不进这个集合; 除本卡后没有别的卡 -> null + count 0。
    const tierStats = (heroId, tier, excludeId) => {
      const m = recordsFor(heroId);
      const others = eligiblePeersInTier(heroId, tier).filter((k) => Number(k) !== Number(excludeId));
      if (!others.length) return { mean: null, count: 0 };
      const sum = others.reduce((acc, k) => acc + m[k][1], 0);
      return { mean: sum / others.length, count: others.length };
    };

    // 开局、阵亡和玩法页推荐：入榜、名次、分母均使用同一批样本充足的普通卡。
    function recommendationRows(heroId, tier) {
      const m = recordsFor(heroId);
      const rows = eligiblePeersInTier(heroId, tier)
        .map((id) => ({ id: Number(id), name: data.augments[id].name, games: m[id][0], wr: m[id][1],
          sample:m[id][4], availability: classify(id).availability }))
        .sort((a, b) => b.wr - a.wr || b.games - a.games);
      let rank = 0;
      rows.forEach((row, i) => {
        if (i === 0 || row.wr !== rows[i - 1].wr) rank = i + 1;
        row.rank = rank;
      });
      return rows;
    }

    function top(heroId, tier, n) {
      return recommendationRows(heroId, tier).slice(0, n);
    }

    // 某一档的完整榜（含真实名次与总人数），用于「开局目标」「阵亡后下个目标」这类表格。
    function topRanked(heroId, tier, n) {
      const hero = data.heroes[heroId];
      const peers = recommendationRows(heroId, tier);
      return { total: peers.length, rows: peers.slice(0, n).map(p => {
        const t = tierStats(heroId, tier, p.id);
        return Object.assign({}, p, {
          delta: hero ? p.wr - hero.wr : null,
          tierMeanWr: t.mean, deltaTierMean: t.mean === null ? null : p.wr - t.mean,
          tierPeerCount: t.count,
        });
      }) };
    }

    // 事件级 choiceContext: 这一屏到底是什么选择池。
    // 规则: 单一主题 -> theme_ability; 单一事件 -> event_choice; 单一普通档 -> augment(可排名);
    // 出现多个普通档或混合种类 -> 不得宣称单一池, rankScope='none' 且不给跨池 best。
    function choiceContextFromRows(rows) {
      const base = { catalog: catalogLoaded ? 'loaded' : 'missing', rerollAllowed: null };
      const kinds = new Set(rows.map((r) => r.choiceContext.kind));
      const themed = rows.filter((r) => r.choiceContext.kind === 'theme_ability');
      const normal = rows.filter((r) => r.choiceContext.kind === 'augment');
      const pools = new Set(normal.map((r) => r.choiceContext.poolId));

      if (kinds.size === 1 && kinds.has('theme_ability')) {
        return Object.assign(base, {
          kind: 'theme_ability', poolId: 'pentakill', theme: Catalog.PENTAKILL_THEME,
          rankScope: 'none',
          abilityKeys: themed.map((r) => r.choiceContext.abilityKey).filter((k) => k !== null),
          wrBasis: 'historical-observed',
          wrStrata: 'no-theme-or-level-window-stratified-sample',
          mixed: false,
        });
      }
      if (kinds.size === 1 && kinds.has('event_choice')) {
        return Object.assign(base, { kind: 'event_choice', poolId: null, theme: null, rankScope: 'none', mixed: false });
      }
      if (kinds.size === 1 && kinds.has('augment') && pools.size === 1) {
        return Object.assign(base, { kind: 'augment', poolId: [...pools][0], theme: null, rankScope: 'tier', mixed: false });
      }
      if (kinds.size === 1 && kinds.has('augment')) {
        // 混档(金+彩同屏): 各自保留本档位次, 但强弱只按「本次候选的实测胜率」比。
        // 禁止用「金第7 / 彩第7」这类名次数值跨档比强弱; 也不把持有胜率写成选了之后的因果增益。
        return Object.assign(base, { kind: 'augment', poolId: null, theme: null,
                                     rankScope: 'per-candidate-tier', mixed: true,
                                     mixedReason: 'multiple-tiers',
                                     comparisonBasis: 'offered-held-winrate' });
      }
      return Object.assign(base, { kind: 'mixed', poolId: null, theme: null, rankScope: 'none', mixed: true,
                                   mixedReason: 'multiple-kinds' });
    }

    function choiceContextFor(rows) {
      return choiceContextFromRows(rows.map((r) => ({ id: r.id, choiceContext: r.choiceContext })));
    }

    // 不看英雄胜率也能判池: 只靠 catalog + 候选 id。用于英雄统计缺失时仍能识别主题/事件。
    function choiceContextForIds(ids) {
      return choiceContextFromRows((ids || []).map((id) => ({ id, choiceContext: classify(id) })));
    }

    // 三个候选的胜率对比。tier 取普通三档候选里出现最多的档位; best 只在可排名候选里选。
    function compare(heroId, candidateIds) {
      const hero = data.heroes[heroId] || null;
      const rows = candidateIds.map((id) => {
        const s = stat(heroId, id);
        const ctx = classify(id);
        if (s) s.otherDiff = otherHeroDifference(heroId, id, s, ctx);
        const t = ctx.rankScope === 'tier' ? ctx.poolId : null;
        let rank = null, total = null, rankPopulation = null;
        if (s && t) {
          const peers = s.low ? peersInTier(heroId, t) : eligiblePeersInTier(heroId, t);
          total = peers.length;
          rank = rankInTier(peers, recordsFor(heroId), s.wr);
          rankPopulation = s.low ? LOW_SAMPLE_RANK_POPULATION : RANK_POPULATION;
        }
        return {
          id, name: catalog.get(Number(id))?.name || data.augments[id]?.name || null, tier: t,
          sourceRarity: ctx.sourceRarity || rawTier(id),
          stat: s, rankInTier: rank, tierTotal: total, rankPopulation, choiceContext: ctx,
        };
      });
      const choiceContext = choiceContextFor(rows);
      // 比较卡面显示的持有胜率。样本量警示和档内排名仍采用原有口径。
      const comparable = choiceContext.rankScope === 'tier' || choiceContext.rankScope === 'per-candidate-tier';
      const ok = comparable
        ? rows.filter((r) => r.stat && r.stat.games > 0 && Number.isFinite(r.stat.wr) &&
            r.stat.wr >= 0 && r.stat.wr <= 1 && r.choiceContext.rankScope === 'tier')
        : [];
      const visibleRate = r => {
        const pct = r.stat.wr * 100;
        // Python format(.1f) rounds exact halfway cases to even. In binary,
        // the only exactly representable decimal half-tenths end in .25 or .75.
        if (Number.isInteger(pct * 4) && !Number.isInteger(pct * 2)) return Math.round(pct * 5) / 5;
        return Number(pct.toFixed(1));
      };
      const high = ok.length >= 2 ? Math.max(...ok.map(visibleRate)) : null;
      const bestIds = ok.filter(r => visibleRate(r) === high).map(r => r.id);
      return {
        hero: hero && { name: hero.name, wr: hero.wr },
        tier: choiceContext.rankScope === 'tier' ? choiceContext.poolId : null,
        rows, choiceContext, best: bestIds.length === 1 ? bestIds[0] : null, bestIds,
      };
    }

    return {
      stat, tierOf, sourceRarity, rawTier, classify, rankable,
      top, topRanked, compare, choiceContextFor, choiceContextForIds,
      catalogLoaded, hasHero: (heroId) => !!data.ha[heroId] || (!!data.heroes[heroId] && Object.keys(recordsFor(heroId)).length > 0), meta: data.meta,
    };
  }

  return { make, TIERS, TIER_TEXT, RANK_POLICY_VERSION, RANK_POPULATION, LOW_SAMPLE_RANK_POPULATION };
});

