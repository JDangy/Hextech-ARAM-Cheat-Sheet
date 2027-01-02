// 端到端推荐: 窗口候选 (按卡位多数投票) + 本人英雄 + 已拿海克斯 (2999) -> 推荐结果。纯计算, 不做截屏。
const { recommend } = require('./recommend.js');
const { heldFromLive } = require('./held.js');

// slotsMajority: [卡位1名字[], 卡位2名字[], 卡位3名字[]], 每个为该窗口内的全部识别结果
function majorityNames(list) {
  const c = new Map();
  for (const n of list) c.set(n, (c.get(n) || 0) + 1);
  return [...c.entries()].sort((a, b) => b[1] - a[1]).map(([n]) => n);
}

function run({ heroId, slotsMajority, liveData, riotId, table, plays, creators }) {
  const idByName = new Map(table.map((a) => [a.name, a.id]));
  const nameById = new Map(table.map((a) => [a.id, a.name]));
  // 每个卡位取多数投票第一名 (只取一张卡); 查不到 ID 的记入 unresolved
  const picks = slotsMajority.map((list) => majorityNames(list)[0]).filter(Boolean);
  const unresolved = picks.filter((n) => !idByName.has(n));
  const candidates = picks.map((n) => idByName.get(n)).filter(Boolean);
  const held = liveData ? heldFromLive(liveData, riotId, table) : { ids: [] };
  const r = recommend({ heroId, taken: held.ids, candidates, plays }, { creators });
  return {
    candidates: picks.map((n) => ({ name: n, id: idByName.get(n) ?? null })),
    unresolved,
    held: held.ids.map((i) => nameById.get(i) || i),
    pick: r.pick ? nameById.get(r.pick) : null,
    note: r.note || '',
    cards: r.cards.map((c) => ({ name: nameById.get(c.id) || c.id, label: c.labelText })),
  };
}
module.exports = { run, majorityNames };
