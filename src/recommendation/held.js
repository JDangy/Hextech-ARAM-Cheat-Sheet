// 从 2999 的 allgamedata 里读取某个玩家 "已拿的海克斯" (只能拿到带主动技能的那一类)。
// 海克斯在技能槽里的 rawDisplayName 形如 GeneratedTip_Spell_Augment_<内部名>_DisplayName 或 GeneratedTip_SummonerSpell_Augment_ARAM_<内部名>_DisplayName。
// 内部名再去客户端表 (augment-names.json) 按 augmentNameId 查 ID。查不到就返回 null, 不猜。
function heldFromLive(allgamedata, riotId, table) {
  const me = (allgamedata.allPlayers || []).find((p) => p.riotId === riotId);
  if (!me) return { ok: false, reason: '找不到该玩家', ids: [] };
  const byInternal = new Map(table.map((a) => [a.internal, a.id]));
  const ids = [], unknown = [];
  for (const v of Object.values(me.summonerSpells || {})) {
    const raw = v.rawDisplayName || '';
    const m = raw.match(/Augment_(?:ARAM_)?(.+?)_DisplayName$/);
    if (!m) continue;             // 不是海克斯, 普通召唤师技能
    const internal = m[1];
    const id = byInternal.get(internal);
    if (id) ids.push(id); else unknown.push(internal);
  }
  return { ok: true, ids, unknown };
}
module.exports = { heldFromLive };
