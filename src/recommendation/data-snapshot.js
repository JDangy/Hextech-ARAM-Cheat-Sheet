// Both numerical tables are committed by one active.json. Never read a partial download.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const baseline = path.join(__dirname, 'data');
const probe = process.env.LOL_PROBE || path.join(process.env.LOCALAPPDATA || '', 'Temp', 'lol-probe');
const cache = path.join(probe, 'data-updates-v2');
const read = p => JSON.parse(fs.readFileSync(p, 'utf8'));
const resourceDigest = name => crypto.createHash('sha256').update(fs.readFileSync(path.join(baseline, name))).digest('hex');

// Match the canonical representation produced by resource_update.digest.
function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value && typeof value === 'object')
    return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}';
  return JSON.stringify(value);
}

function checkResources(folder, format, data) {
  const r = data.resources, m = data.meta;
  if (format === 1) {
    if ('resources' in data || 'resourcesSha256' in m) throw Error('Missing v2 descriptor');
    return;
  }
  if (!r || r.schema !== 1 || r.seq !== m.sourceSeq || r.patch !== m.patch ||
      !Number.isInteger(m.dataChecks) || m.dataChecks < 5 ||
      crypto.createHash('sha256').update(canonical(r)).digest('hex') !== m.resourcesSha256)
    throw Error('Incompatible catalog');
  for (const [kind, rows] of Object.entries(r.icons)) {
    if (!['aug', 'champ', 'item'].includes(kind)) throw Error('Invalid icon type');
    for (const [id, hash] of Object.entries(rows)) {
      if (!/^[1-9][0-9]{0,8}$/.test(id)) throw Error('Invalid icon ID');
      const file = path.join(folder, 'assets', kind, id + '.png');
      if (fs.statSync(file).size > 262144 || crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex') !== hash)
        throw Error('Bad icon hash');
    }
  }
  for (const [id, hero] of Object.entries(data.heroes))
    if (r.heroes[id]?.name !== hero.name) throw Error('Mismatched champion');
}

// Mirror data_snapshot.verified for the optional reviewed_playbooks.project
// attachment. Older releases without either field remain valid.
function checkReviewedPlaybooks(data) {
  const guides = data.reviewedPlaybooks, meta = data.meta;
  if (!('reviewedPlaybooks' in data) && !('reviewedPlaybooksSha256' in meta)) return;
  if (!guides || typeof guides !== 'object' || Array.isArray(guides) ||
      (guides.revision ?? null) !== (meta.knowledgeBaseRevision ?? null) ||
      crypto.createHash('sha256').update(canonical(guides)).digest('hex') !== meta.reviewedPlaybooksSha256)
    throw Error('Cached guide projection differs from its statistics publication');
}

function observedCardDigest(augments, resources) {
  const normal = resources ? [] : read(path.join(baseline, 'augment-names.json')).filter(card => (card.mode || 'normal') === 'normal');
  const known = new Map(normal.map(card => [String(card.id), card]));
  const game = resources ? resources.augments : read(path.join(baseline, 'game-reference.json')).augments;
  const tiers = {kSilver: 'silver', kGold: 'gold', kPrismatic: 'prismatic'};
  const rows = Object.keys(augments).sort((a, b) => Number(a) - Number(b)).map(id => {
    const rule = game[id], source = augments[id];
    const card = resources ? (rule?.enabled ? {...rule, rarity: rule.tier} : null) : known.get(id);
    if (!card || !rule || typeof rule.internal !== 'string' || !rule.internal ||
        card.internal !== rule.internal || !Object.values(tiers).includes(rule.tier) ||
        (tiers[card.rarity] || card.rarity) !== rule.tier || source.rarity !== rule.tier ||
        source.name !== card.name) throw Error('Observed card identity differs: ' + id);
    return [id, rule.internal, rule.tier];
  });
  return crypto.createHash('sha256').update(JSON.stringify(rows), 'utf8').digest('hex');
}

function compatiblePatch(data, embedded) {
  const meta = data.meta;
  if (Number.isSafeInteger(meta.dataChecks) && meta.dataChecks >= 3) {
    return typeof meta.patch === 'string' && /^\d+\.\d+$/.test(meta.patch) &&
      Array.isArray(meta.builds) && meta.builds.length > 0 &&
      meta.builds.every(build => typeof build === 'string' && /^\d+\.\d+\.\d+\.\d+$/.test(build) &&
        build.split('.').slice(0, 2).join('.') === meta.patch) &&
      (meta.dataChecks >= 4
        ? meta.observedCardIdentitySha256 === observedCardDigest(data.augments, data.resources)
        : meta.catalogSha256 === resourceDigest('augment-names.json') &&
          meta.gameReferenceSha256 === resourceDigest('game-reference.json'));
  }
  if (meta.patch === embedded.patch) return true;
  if (typeof meta.patch !== 'string' || !/^\d+\.\d+$/.test(meta.patch)) return false;
  const [major, minor] = meta.patch.split('.').map(Number);
  const [baseMajor, baseMinor] = embedded.patch.split('.').map(Number);
  const build = meta.compatibleGameBuild;
  return (major > baseMajor || (major === baseMajor && minor > baseMinor)) &&
    typeof build === 'string' && /^\d+\.\d+\.\d+\.\d+$/.test(build) &&
    build.split('.').slice(0, 2).join('.') === meta.patch && Array.isArray(meta.builds) &&
    meta.builds.includes(build) && meta.catalogSha256 === resourceDigest('augment-names.json');
}

function olderSnapshot(meta, base) {
  const [major, minor] = meta.patch.split('.').map(Number);
  const [baseMajor, baseMinor] = base.patch.split('.').map(Number);
  const newer = major > baseMajor || (major === baseMajor && minor > baseMinor);
  const now = Date.parse(meta.snapshotAt), before = Date.parse(base.snapshotAt);
  return (!newer && meta.patch !== base.patch) || !(now >= before) ||
    (meta.sourceSeq < base.sourceSeq && !(newer && now > before));
}

function readPointer(file) {
  const text = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true}).decode(fs.readFileSync(file));
  const pointer = JSON.parse(text);
  // Python requires an integer format token. JSON.parse alone erases the
  // difference between 2, 2.0 and 2e0. Skip punctuation inside JSON strings.
  let depth = 0;
  for (const [token, key, number] of text.matchAll(/("(?:[^"\\]|\\.)*")(?:\s*:\s*(-?[\d.eE+-]+))?|[{}\[\]]/g)) {
    if (key) {
      if (depth === 1 && number && JSON.parse(key) === 'format' && !/^[12]$/.test(number))
        throw Error('Invalid snapshot format token');
    } else if (token === '{' || token === '[') {
      if (++depth > 128) throw Error('Excessive snapshot pointer nesting');
    } else depth--;
  }
  // In valid JSON, each colon outside a string denotes one object member.
  // Re-encoding drops duplicate keys, including escaped and nested duplicates.
  const members = s => s.replace(/"(?:[^"\\]|\\.)*"/g, '').split(':').length - 1;
  if (members(text) !== members(JSON.stringify(pointer))) throw Error('Duplicate snapshot key');
  return pointer;
}

function select(onTemporaryFailure) {
  const embedded = read(path.join(baseline, 'winrate.json'));
  for (const name of ['active.json', 'previous.json']) {
    try {
      const pointer = readPointer(path.join(cache, name));
      if (![1, 2].includes(pointer.format) || !/^[a-f0-9]{64}$/.test(pointer.revision)) throw Error('Unsupported data pointer');
      const folder = path.join(cache, 'versions', pointer.revision);
      const values = {};
      for (const file of ['winrate.json', 'hero-overview.json']) {
        const bytes = fs.readFileSync(path.join(folder, file)), expected = pointer.files[file];
        if (bytes.length !== expected.size || crypto.createHash('sha256').update(bytes).digest('hex') !== expected.sha256) throw Error('Bad data hash');
        values[file] = JSON.parse(bytes.toString('utf8'));
      }
      const data = values['winrate.json'], meta = data.meta;
      checkResources(folder, pointer.format, data);
      checkReviewedPlaybooks(data);
      const overview = values['hero-overview.json'].meta;
      if (!compatiblePatch(data, embedded.meta) ||
          ['patch', 'snapshotAt', 'sourceSeq'].some(key => meta[key] !== pointer[key] || meta[key] !== overview[key]) ||
          olderSnapshot(meta, embedded.meta)) throw Error('Incompatible data snapshot');
      // Match Python: for the same upstream publication, do not let an old
      // validation/cache-normalization level replace the newer embedded copy.
      // A higher sequence is a separate publication and remains eligible.
      if (meta.sourceSeq === embedded.meta.sourceSeq && Date.parse(meta.snapshotAt) === Date.parse(embedded.meta.snapshotAt) &&
          embedded.meta.knowledgeBaseRevision && meta.knowledgeBaseRevision === embedded.meta.knowledgeBaseRevision &&
          embedded.meta.reviewedPlaybooksSha256 && !meta.reviewedPlaybooksSha256) {
        throw Error('Cached snapshot lacks the embedded reviewed playbooks');
      }
      if (meta.patch === embedded.meta.patch && meta.sourceSeq === embedded.meta.sourceSeq &&
          Date.parse(meta.snapshotAt) === Date.parse(embedded.meta.snapshotAt) &&
          Number.isSafeInteger(embedded.meta.dataChecks) && embedded.meta.dataChecks > 0 &&
          (!Number.isSafeInteger(meta.dataChecks) || meta.dataChecks < embedded.meta.dataChecks)) {
        throw Error('Cached snapshot has older validation than the embedded baseline');
      }
      if (meta.sourceSeq === embedded.meta.sourceSeq && Date.parse(meta.snapshotAt) === Date.parse(embedded.meta.snapshotAt) &&
          Number.isSafeInteger(embedded.meta.dataChecks) && embedded.meta.dataChecks >= 4 &&
          embedded.meta.knowledgeBaseRevision && meta.knowledgeBaseRevision !== embedded.meta.knowledgeBaseRevision &&
          meta.validatedAgainstEmbeddedRevision !== embedded.meta.knowledgeBaseRevision) {
        throw Error('Different revision of the same batch needs validation against the embedded publication');
      }
      // A validated older client cache can represent the identical raw observations
      // without retaining wins. Keep its pointer metadata and use the lossless rows.
      const rawHash = embedded.meta.sourceFiles?.['hero_augments.json']?.sha256;
      if (!data.resources && rawHash && meta.patch === embedded.meta.patch && meta.sourceSeq === embedded.meta.sourceSeq &&
          rawHash === meta.sourceFiles?.['hero_augments.json']?.sha256) {
        return {...data, ha:embedded.ha};
      }
      return data;
    } catch (error) {
      // A worker can retry a locked file without polling permanently invalid caches.
      if (typeof onTemporaryFailure === 'function' &&
          ['EACCES','EPERM','EBUSY','EMFILE','ENFILE','EIO','EAGAIN','EINTR','ETIMEDOUT'].includes(error.code))
        onTemporaryFailure(error);
    }
  }
  return embedded;
}
// Reviewed comparison packs are data only. The current snapshot is still selected above.
function previousPeriod(patch) {
  const absent = {history: null, revision: null};
  if (!/^\d+\.\d+$/.test(patch)) return absent;
  const local = path.join(cache, 'period-reviews', patch + '.json');
  for (const file of [local, path.join(baseline, 'previous-period.json')]) {
    let raw;
    try { raw = fs.readFileSync(file); }
    catch (error) { if (error.code === 'ENOENT') continue; return absent; }
    const revision = crypto.createHash('sha256').update(raw).digest('hex');
    if (file === local && (read(path.join(baseline, 'data-policy.json')).supersededPeriodPacks || []).includes(revision)) continue;
    try { return {history: JSON.parse(raw.toString('utf8')), revision}; }
    catch (_) { return {history: null, revision}; }
  }
  return absent;
}
module.exports = { select, previousPeriod };
