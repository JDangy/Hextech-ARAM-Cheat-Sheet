"""Fit display labels without changing the names used for data or recognition."""
import unicodedata

# Curated by ID so closely related cards keep their distinguishing words.
RUNE_SHORT_NAMES = {
    1001: '泰坦坚决',
    1071: '更万用镜',
    1095: '风语祝福',
    1115: '最万用镜',
    1154: '海牛勇士',
    1156: '巫师帽',
    1170: '万用镜',
    1181: '重量级打击',
    1336: '无尽升级',
    1361: '艾卡西亚',
    1388: '无限循环',
    2018: '纯粹·术师',
    2096: '额外帮助',
    2141: '终极九头',
    3055: '终极循环',
    3078: '鼓声暴起',
    3081: '命运武器',
    3086: '小蜜蜂',
    3088: '红蓝闪光',
    3116: '放倒倒倒',
}


def rune_label_candidates(text, rune_id=None):
    name = ' '.join(str(text or '').split())
    short_name = RUNE_SHORT_NAMES.get(rune_id)
    if short_name and short_name != name:
        return name, short_name
    return (name,)


def label_clusters(text):
    """Keep combining marks, emoji sequences and regional flags on the same side of an ellipsis."""
    clusters = []
    regional = False
    for char in text:
        flag = '\U0001f1e6' <= char <= '\U0001f1ff'
        if clusters and (unicodedata.category(char).startswith('M') or char == '\u200d'
                         or clusters[-1].endswith('\u200d') or '\U0001f3fb' <= char <= '\U0001f3ff'
                         or flag and regional):
            clusters[-1] += char
        else:
            clusters.append(char)
        regional = flag and not regional
    return clusters


def fit_label(text, max_width, measure, *, rune_id=None):
    """Use the official label if it fits, then its known short label."""
    candidates = rune_label_candidates(text, rune_id)
    for name in candidates:
        if measure(name) <= max_width:
            return name

    shortest = label_clusters(candidates[-1])
    for end in range(len(shortest) - 1, -1, -1):
        shortened = ''.join(shortest[:end]).rstrip() + '…'
        if measure(shortened) <= max_width:
            return shortened
    return ''
