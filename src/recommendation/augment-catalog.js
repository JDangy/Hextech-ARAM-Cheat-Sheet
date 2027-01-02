/* 海克斯分类 (纯函数, 无 I/O)。
   目的: 把「这张卡属于哪个选择池」和「持有胜率」分开。胜率表只有持有胜率这一项观测, 不能代替池子语义。
   判据来源: data/augment-names.json 的稳定 internal 名, 不用 rarity 猜池子
   —— Pentakill 主题系列在源表里就是按 kGold 收录的, rarity 分辨不出来。

   三档 (silver/gold/prismatic) 的持有胜率榜只收 kind='augment' 且 rankScope='tier' 的卡;
   主题卡 (theme_ability) 与事件选择卡 (event_choice) 一律 rankScope='none'。
   没有 catalog 时无法判定, 保守处理: 全部 rankScope='none'。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.HexAugmentCatalog = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  const PENTAKILL_PREFIX = 'GoH_PentakillAug_';
  const PENTAKILL_THEME = 'Headliners: Pentakill';
  const ABILITY_SUFFIX = ['Q', 'W', 'E', 'R'];
  const RARITY_TO_TIER = { kSilver: 'silver', kGold: 'gold', kPrismatic: 'prismatic' };

  function index(catalog) {
    const map = new Map();
    let list = catalog;
    if (list && !Array.isArray(list) && typeof list === 'object') {
      if (Array.isArray(list.rows)) list = list.rows;
      else if (Array.isArray(list.augments)) list = list.augments;
      else list = null;
    }
    if (Array.isArray(list)) {
      for (const entry of list) {
        if (entry && entry.id !== undefined && entry.id !== null) map.set(Number(entry.id), entry);
      }
    }
    return map;
  }

  // 单条分类。entry 缺失 -> unknown, 绝不按 rarity 猜成普通三档。
  function classifyRaw(entry) {
    const base = { kind: 'unknown', poolId: null, theme: null, rankScope: 'none', abilityKey: null,
                   sourceRarity: null, rerollAllowed: null, wrBasis: null, wrStrata: null };
    if (!entry) return Object.assign(base, { reason: 'missing-catalog-entry' });

    const sourceRarity = entry.rarity || null;
    const internal = String(entry.internal || '');
    if (!internal && entry.kind !== 'augment') return Object.assign(base, { sourceRarity, reason: 'missing-internal' });

    if (internal.indexOf(PENTAKILL_PREFIX) === 0) {
      const suffix = internal.slice(PENTAKILL_PREFIX.length);
      const abilityKey = ABILITY_SUFFIX.indexOf(suffix) >= 0 ? suffix : null;
      return Object.assign(base, {
        kind: 'theme_ability', poolId: 'pentakill', theme: PENTAKILL_THEME, abilityKey,
        sourceRarity, wrBasis: 'historical-observed',
        wrStrata: 'no-theme-or-level-window-stratified-sample', reason: 'theme-pool',
      });
    }
    if (sourceRarity === 'kEventChoice') {
      return Object.assign(base, { kind: 'event_choice', sourceRarity, reason: 'event-choice-pool' });
    }
    const tier = RARITY_TO_TIER[sourceRarity];
    if (!tier) return Object.assign(base, { sourceRarity, reason: 'unknown-rarity' });
    return Object.assign(base, {
      kind: 'augment', poolId: tier, rankScope: 'tier', sourceRarity,
      wrBasis: 'historical-observed', reason: 'normal-tier',
      availability: Number(entry.id) === 3048 ? {
        kind: 'progression-unlock', playerUnlocked: null,
        requirement: 'Worlds 乐队路线第 3 里程碑',
        source: 'https://support.riotgames.com/en-us/league-of-legends/events/aram-mayhem-journey-to-stardom',
      } : null,
    });
  }

  return { index, classifyRaw, PENTAKILL_PREFIX, PENTAKILL_THEME, RARITY_TO_TIER };
});

