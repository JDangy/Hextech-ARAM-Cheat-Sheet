// A cumulative snapshot is indivisible. Only reviewed, disjoint windows enter the same estimate.
function periodLookup(data, catalog, history, review) {
  const noReference = () => null;
  if (!review || !history || history.schema !== 1 || !history.meta) return noReference;
  const now = data.meta, old = history.meta;
  if (!now || old.patch !== review.fromPatch || now.patch !== review.toPatch || old.patch === now.patch ||
      !old.manifestSha256 || old.manifestSha256 !== review.fromManifest ||
      !Array.isArray(now.builds) || !now.builds.length || !Array.isArray(review.reviewedBuilds) ||
      !now.builds.every(build => review.reviewedBuilds.includes(build))) return noReference;
  if (review.maxCurrentWindowEnd != null &&
      !(Date.parse(now.window?.end_exclusive) <= Date.parse(review.maxCurrentWindowEnd))) return noReference;
  const sameScope = ['source', 'sourceSchema', 'mode', 'band', 'exposure', 'lowSampleThreshold']
    .every(key => old[key] != null && old[key] === now[key]);
  const regions = x => Array.isArray(x.regions) ? [...new Set(x.regions)].sort().join('|') : '';
  if (!sameScope || !regions(old) || regions(old) !== regions(now) ||
      !old.window || !now.window || old.window.periods != null || now.window.periods != null ||
      !(Date.parse(old.window.start) < Date.parse(old.window.end_exclusive) &&
        Date.parse(old.window.end_exclusive) <= Date.parse(now.window.start) &&
        Date.parse(now.window.start) < Date.parse(now.window.end_exclusive))) return noReference;
  if (!Array.isArray(review.excludedHeroIds) || !Array.isArray(review.excludedAugmentIds) ||
      !Array.isArray(history.augmentIds) || !history.identities || !history.ha) return noReference;
  const changedHeroes = new Set(review.excludedHeroIds), changedCards = new Set(review.excludedAugmentIds);
  const pastIds = new Set(history.augmentIds);
  const days = review.maxSampleAgeDays;
  const poolable = review.pooling === 'compatible-held-counts-v1' && Number.isInteger(days) &&
    days > 0 && days <= 28 &&
    Date.parse(now.window.end_exclusive) - Date.parse(old.window.start) <= days * 86400000;
  return (heroId, id, context) => {
    const patch = old.patch;
    if (!context || context.kind === 'unknown') return null;
    if (changedCards.has(Number(id))) return {patch, status: 'card-changed'};
    if (changedHeroes.has(Number(heroId))) return {patch, status: 'hero-changed'};
    if (!pastIds.has(String(id))) return {patch, status: 'no-prior-record'};
    const prior = history.identities[id], entry = catalog.get(Number(id)), current = data.augments[id];
    const sourceTier = entry && ({kSilver:'silver', kGold:'gold', kPrismatic:'prismatic'}[entry.rarity] || entry.rarity);
    if (!entry || !current || !prior || prior.internal !== entry.internal ||
        prior.tier !== sourceTier || prior.tier !== current.rarity) return null;
    const pair = history.ha[heroId] && history.ha[heroId][id];
    if (!pair) return {patch, status: 'no-prior-record'};
    if (!Array.isArray(pair)) return null;
    const [games, wr, low, wins] = pair;
    if (!Number.isSafeInteger(games) || games <= 0 || !Number.isFinite(wr) || wr < 0 || wr > 1 ||
        low !== Number(games < old.lowSampleThreshold)) return null;
    const exact = Number.isSafeInteger(wins) && wins >= 0 && wins <= games && Math.abs(wins/games - wr) <= .000001;
    if (!poolable || !exact) return {patch, status: 'outside-reviewed-window'};
    const heroGames = history.heroAppearances?.[heroId];
    return {status: 'observed', patch, games, wins, wr, low: !!low, sourceSeq: old.sourceSeq,
            heroGames: Number.isSafeInteger(heroGames) && heroGames >= games ? heroGames : null,
            window: old.window, balanceScope: old.balanceScope, band: old.band, mode: old.mode};
  };
}
module.exports = { periodLookup };
