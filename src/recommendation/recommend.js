/* 选卡推荐核心 (纯函数, 无任何 I/O)。浏览器里挂到 window.HexRecommend, Node 里 require 即可。

   输入:  heroId     本人英雄 id
          taken      本人已拿的海克斯 id 列表
          candidates 本次三选一的海克斯 id (通常 3 个)
          plays      套路列表, 每条 { id, hero, src, title, core:[id], alt:[id], creator }
   输出:  cards[] 每张候选卡的标记与理由; pick 推荐拿哪张 (没有匹配时为 null, 不硬凑)

   标记 (从强到弱):
     complete  完成套路   拿了它, 一个 >=2 张核心的套路就凑齐
     continue  推进套路   已持有该套路至少 1 张核心, 它是下一张
     solo      单卡推荐   社区只把这一张当核心 (套路核心只有 1 张)
     start     起手套路   >=2 张核心的套路, 目前一张都没有, 它是其中之一
     alt       替补       只在某个套路的替补里
     none      无匹配
     taken     已拥有
   这些档位是约定的排序规则, 不是统计出来的概率, 也不含任何胜率数值。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.HexRecommend = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  const TIER = { complete: 1, continue: 2, solo: 3, start: 4, alt: 5 };
  const LABEL_TEXT = { complete: '完成套路', continue: '推进套路', solo: '单卡推荐', start: '起手套路', alt: '替补', none: '无匹配', taken: '已拥有' };
  // 来源优先级: 视频整理 (有作者与视频出处, 人工整理) 排在社区搭配前面。数字越小越靠前。
  const DEFAULT_SRC_ORDER = { video: 0, am: 1 };

  function kindFor(play, c, takenSet) {
    const core = play.core || [];
    const alt = play.alt || [];
    const inCore = core.indexOf(c) >= 0;
    if (inCore) {
      const have = core.filter((x) => takenSet.has(x)).length;
      const after = have + 1;
      const kind = core.length === 1 ? 'solo' : after === core.length ? 'complete' : have >= 1 ? 'continue' : 'start';
      return { kind, have, after, coreLen: core.length };
    }
    if (alt.indexOf(c) >= 0) {
      return { kind: 'alt', have: core.filter((x) => takenSet.has(x)).length, after: null, coreLen: core.length };
    }
    return null;
  }

  function recommend(input, options) {
    const opt = options || {};
    const sources = opt.sources || ['video', 'am']; // 默认不含 demo (博主示例, 虚构)
    const srcOrder = opt.srcOrder || DEFAULT_SRC_ORDER;
    const creators = opt.creators || {};
    const heroId = input.heroId;
    const takenSet = new Set(input.taken || []);
    const seen = new Set();
    const candidates = (input.candidates || []).filter((c) => (seen.has(c) ? false : (seen.add(c), true)));
    const heroPlays = (input.plays || []).filter((p) => p.hero === heroId && sources.indexOf(p.src) >= 0);

    const cards = candidates.map((c, index) => {
      if (takenSet.has(c)) return { id: c, index, label: 'taken', labelText: LABEL_TEXT.taken, reasons: [], key: null };
      const reasons = [];
      for (const p of heroPlays) {
        const k = kindFor(p, c, takenSet);
        if (!k) continue;
        const who = (creators[p.creator] && creators[p.creator].n) || (p.src === 'am' ? '社区搭配' : p.creator || '');
        const progress = k.kind === 'alt' ? '(替补)' : k.coreLen === 1 ? '(单卡)' : '(已有 ' + k.have + '/' + k.coreLen + ' 张核心)';
        reasons.push(Object.assign({ playId: p.id, title: p.title, src: p.src, creator: p.creator || null, who, text: '「' + p.title + '」' + who + progress }, k));
      }
      if (!reasons.length) return { id: c, index, label: 'none', labelText: LABEL_TEXT.none, reasons: [], key: null };
      // 排序键: 档位 -> 来源 -> 进度比 (拿了之后核心占比, 越高越好) -> 支持它的套路数
      reasons.sort((a, b) => TIER[a.kind] - TIER[b.kind]
        || (srcOrder[a.src] ?? 9) - (srcOrder[b.src] ?? 9)
        || (b.after / b.coreLen || 0) - (a.after / a.coreLen || 0));
      const best = reasons[0];
      const support = reasons.filter((r) => r.kind === best.kind).length;
      const ratio = best.after ? best.after / best.coreLen : 0;
      return {
        id: c, index, label: best.kind, labelText: LABEL_TEXT[best.kind], reasons, best, support,
        key: [TIER[best.kind], srcOrder[best.src] ?? 9, -ratio, -support],
      };
    });

    const cmp = (a, b) => { for (let i = 0; i < 4; i++) { if (a.key[i] !== b.key[i]) return a.key[i] - b.key[i]; } return a.index - b.index; };
    const matched = cards.filter((c) => c.key).sort(cmp);
    const tied = matched.length >= 2 && matched[0].key.every((v, i) => v === matched[1].key[i]);
    // 并列 (同档同来源同进度) 时不硬选: 没有依据区分, 只列出标记, pick 为 null
    const pick = matched.length && !tied ? matched[0].id : null;

    let note = '';
    if (!heroPlays.length) note = '该英雄暂无套路数据 (当前只收录视频整理与社区搭配)';
    else if (!matched.length) note = '三张都不在任何套路里, 不强行推荐, 请按自己的判断选';
    else if (tied) note = '有多张同档, 排序只按来源与顺序, 并非谁更强';
    return { heroId, taken: [...takenSet], cards, pick, tied, note, heroPlayCount: heroPlays.length };
  }

  return { recommend, LABEL_TEXT, TIER, DEFAULT_SRC_ORDER };
});
