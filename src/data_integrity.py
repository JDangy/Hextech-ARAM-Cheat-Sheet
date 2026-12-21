"""Cross-table checks for the publisher's normal, all-player ARAM Mayhem data."""
import hashlib
import json


HELD = '对局结束时持有；同一玩家六个槽位去重，任意槽位持有即计入'
VALID_MATCH = ('对局时长240至14400秒、截止前正常结束（GameComplete）、非私人对局；'
               '10名不同真人、无电脑、两队各5人且队内胜负一致，共5胜5负；数据不全的对局不计')


def load_source(raw):
    def reject_constant(value):
        raise ValueError('Non-finite value in publisher data: ' + value)

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate key in publisher data: ' + key)
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)


def check_totals(latest, meta, heroes, augments):
    counts = meta['matches']
    if (meta.get('augment_exposure') != HELD or counts.get('validity_rule') != VALID_MATCH
            or meta.get('regions_combined') is not True or not meta.get('regions')
            or len(set(meta['regions'])) != len(meta['regions'])
            or any(meta.get('components', {}).get(k) != 'same-window' for k in ('heroes', 'augments'))):
        raise ValueError('Statistical scope changed; review match and held-sample definitions')
    if latest.get('matches_detail') != counts:
        raise ValueError('Match exclusions differ between manifest and metadata')
    rarity = meta.get('rarity_check', {})
    if rarity.get('checked_ids') != len(augments) or rarity.get('mismatches') != 0:
        raise ValueError('Publisher reports incomplete or inconsistent rarity coverage')
    if (any(type(counts.get(k)) is not int or counts[k] < 0 for k in ('collected', 'excluded', 'valid'))
            or counts['collected'] - counts['excluded'] != counts['valid']):
        raise ValueError('Collected minus excluded does not equal valid matches')
    games = sum(row['games'] for row in heroes.values())
    wins = sum(row['wins'] for row in heroes.values())
    if (len(heroes) != meta.get('heroes') or games != meta.get('hero_participations')
            or games != 10 * counts['valid'] or wins != 5 * counts['valid']):
        raise ValueError('Champion counts disagree with 10 participants and 5 wins per valid match')


def check_held(hero_id, hero, pairs):
    # A player can have at most one sample for this ID and six distinct held IDs.
    wins, losses = hero['wins'], hero['games'] - hero['wins']
    held_wins = held_losses = 0
    for card, row in pairs.items():
        w, l = row['wins'], row['games'] - row['wins']
        if w > wins or l > losses:
            raise ValueError(f'Held observations exceed champion outcomes: {hero_id}/{card}')
        held_wins += w
        held_losses += l
    if held_wins > 6 * wins or held_losses > 6 * losses:
        raise ValueError(f'Held observations exceed six end-of-game slots: {hero_id}')


def check_resources(augments, catalog, data_dir, new_patch=None):
    game = json.loads((data_dir / 'game-reference.json').read_bytes())
    if new_patch and game['patch'] != new_patch:
        raise ValueError('New patch needs its own reviewed game-resource directory: ' + new_patch)
    reference = game['augments']
    folder = data_dir.parent.parent / 'dist/assets/aug'
    for card, row in augments.items():
        game = reference.get(card)
        if not game or (game['internal'], game['tier']) != (catalog[card].get('internal'), row['rarity']):
            raise ValueError(f'Augment identity or tier needs game-resource review: {card}')
        icon = folder / (card + '.png')
        if not icon.is_file() or hashlib.sha256(icon.read_bytes()).hexdigest() != game['packagedIconSha256']:
            raise ValueError(f'Augment icon missing or differs from the reviewed image: {card}')
