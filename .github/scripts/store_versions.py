#!/usr/bin/env python3
"""ストアで公開中の版を読み取り、 トップページのダウンロードボタンへ書き込む

  python .github/scripts/store_versions.py            読み取って index.html と <lang>/index.html を書き換える
  python .github/scripts/store_versions.py --dry-run  読み取るだけで書き換えない
  python .github/scripts/store_versions.py --strict   どちらかのストアが読めなかったら終了コード 1

書き込む先は <span class="dl-ver" data-store="msstore|play"></span> の中身 (例 b644)。
build.py の訳の鍵にならないよう、 区切り (dl-sep) とストア名 (dl-store) とは別の要素にしてある。
ストアが読めなかった時・版の番号が取れなかった時は、 今ページにある版をそのまま残す。

版の番号 (b644 の 644) の出どころ:
  Microsoft Store  MSIX の版 1.0.644.0 の 3 つめ (pubspec.yaml の msix_version)
  Google Play      Android の versionName 1.0.0+644 の + の後ろ (android/app/build.gradle)
GitHub Actions (.github/workflows/store-versions.yml) から数時間おきに動く。 標準ライブラリだけで動く。
"""
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MS_STORE_ID = '9N1TW1JD747L'
PLAY_ID = 'com.hisatornotebook.app'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
SLOT = re.compile(r'(<span class="dl-ver" data-store="(msstore|play)">)([^<]*)(</span>)')


def log(level, msg):
    """GitHub Actions では ::notice:: / ::warning:: が実行結果の注記になる"""
    if os.environ.get('GITHUB_ACTIONS'):
        print('::%s::%s' % (level, msg))
    else:
        print('[%s] %s' % (level, msg))


def fetch(url, accept='*/*'):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Accept': accept, 'Accept-Language': 'en-US,en;q=0.8,ja;q=0.6'})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode('utf-8', 'replace')


def label(version):
    """ストアの版の文字列 → ボタンに出す b644。 番号が読み取れなければ None"""
    v = (version or '').strip()
    for pat in (r'\+(\d+)$',                     # 1.0.0+644 (Android の versionName)
                r'\bb(\d+)\b',                   # 1.0.0-b644 / b644
                r'^\d+\.\d+\.(\d{3,})(?:\.\d+)?$'):  # 1.0.644.0 (MSIX)
        m = re.search(pat, v)
        if m:
            return 'b%d' % int(m.group(1))
    return None


# ── Microsoft Store ──────────────────────────────────────────────────────────

def msstore_version():
    """公開中のパッケージの版 (例 1.0.644.0)。 カタログの API はパッケージ名に版が入る"""
    url = ('https://displaycatalog.mp.microsoft.com/v7.0/products?bigIds=%s'
           '&market=JP&languages=ja-jp,en-us,neutral' % MS_STORE_ID)
    data = json.loads(fetch(url, 'application/json'))
    found = []
    for prod in data.get('Products') or []:
        for dsa in prod.get('DisplaySkuAvailabilities') or []:
            props = (dsa.get('Sku') or {}).get('Properties') or {}
            for pkg in props.get('Packages') or []:
                m = re.search(r'_(\d+(?:\.\d+){3})_', pkg.get('PackageFullName') or '')
                if m:
                    found.append(tuple(int(x) for x in m.group(1).split('.')))
    if found:
        return '.'.join(map(str, max(found)))

    # 予備: winget の msstore ソースが使う API (MSIX では Unknown のこともある)
    url = 'https://storeedgefd.dsx.mp.microsoft.com/v9.0/packageManifests/%s' % MS_STORE_ID
    data = json.loads(fetch(url, 'application/json'))
    vers = [v.get('PackageVersion') for v in (data.get('Data') or {}).get('Versions') or []]
    vers = [v for v in vers if v and re.match(r'^\d+(\.\d+)+$', v)]
    if vers:
        return max(vers, key=lambda v: tuple(int(x) for x in v.split('.')))
    raise ValueError('パッケージの版が見つからない')


# ── Google Play ──────────────────────────────────────────────────────────────

def play_blocks(html):
    """ページに埋め込まれた AF_initDataCallback({key: 'ds:N', ..., data: [...]}) を取り出す"""
    dec = json.JSONDecoder()
    blocks = {}
    for m in re.finditer(r"AF_initDataCallback\(\{key:\s*'(ds:\d+)'", html):
        i = html.find('data:', m.end())
        if i < 0:
            continue
        i += len('data:')
        while i < len(html) and html[i].isspace():
            i += 1
        try:
            blocks[m.group(1)], _ = dec.raw_decode(html, i)
        except ValueError:
            continue
    return blocks


def dig(o, *path):
    """o[k1][k2]...。 途中が JSON のオブジェクト ({"141": ...}) なら鍵は文字列で引く"""
    for k in path:
        try:
            o = o[str(k)] if isinstance(o, dict) else o[k]
        except (IndexError, KeyError, TypeError):
            return None
    return o


def walk_strings(o, path=()):
    """(位置, 文字列) を全部たどる"""
    if isinstance(o, str):
        yield path, o
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk_strings(v, path + (i,))
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from walk_strings(v, path + (k,))


def play_version():
    """Google Play に出ている versionName (例 1.0.0+644)"""
    errs = []
    for gl in ('JP', 'US'):
        url = 'https://play.google.com/store/apps/details?id=%s&hl=en&gl=%s' % (PLAY_ID, gl)
        try:
            html = fetch(url, 'text/html')
        except Exception as e:  # 国によっては配信していない (404)
            errs.append('gl=%s: %s' % (gl, e))
            continue
        blocks = play_blocks(html)
        # 「バージョン」 の位置。 2026-12 時点は ds:5 の [1][2][112][141][0][0][0]
        #   (その次の [1][1][0][0][1] は「Android x.x 以上」)。 前の形 [1][2][140][0][0][0] も見る
        for path in ((1, 2, 112, 141, 0, 0, 0), (1, 2, 140, 0, 0, 0)):
            v = dig(blocks.get('ds:5'), *path)
            if isinstance(v, str) and re.match(r'^\d+\.\d+', v.strip()):
                return v.strip()
        # 位置が変わった時の予備: 1.0.0+644 の形の文字列をページ全体から探す
        found = [(k,) + p for k, b in blocks.items() for p, s in walk_strings(b)
                 if re.fullmatch(r'\d+\.\d+\.\d+\+\d+', s)]
        if found:
            return dig(blocks, *found[0])
        # 見つからない時は、 版らしい文字列の位置を出しておく (Google がページの形を変えた時の手がかり)
        hints = ['%s=%r' % ('/'.join(map(str, (k,) + p)), s) for k, b in blocks.items()
                 for p, s in walk_strings(b) if re.fullmatch(r'\d+(\.\d+){1,3}([+-]\w+)?', s)]
        errs.append('ページ (gl=%s) に版が見つからない (ds ブロック %d 個: %s、 版らしい文字列: %s)'
                    % (gl, len(blocks), ' '.join(sorted(blocks)), ', '.join(hints[:15]) or 'なし'))
    raise ValueError(' / '.join(errs))


# ── ページへの書き込み ───────────────────────────────────────────────────────

def pages():
    out = [ROOT / 'index.html']
    out += sorted(p for p in ROOT.glob('*/index.html') if not p.parent.name.startswith(('.', '_')))
    return [p for p in out if p.exists() and 'class="dl-ver"' in p.read_text(encoding='utf-8')]


def main():
    dry = '--dry-run' in sys.argv
    strict = '--strict' in sys.argv
    stores = {'msstore': ('Microsoft Store', msstore_version),
              'play': ('Google Play', play_version)}
    want, failed = {}, []
    for key, (name, read) in stores.items():
        try:
            version = read()
        except Exception as e:
            failed.append(name)
            log('warning', '%s の版を読めなかった (ページの版はそのまま): %s' % (name, e))
            continue
        lab = label(version)
        if lab:
            want[key] = lab
            log('notice', '%s: %s → %s' % (name, version, lab))
        else:
            log('notice', '%s: %s (ビルド番号が入っていないので、 ページの版はそのまま)' % (name, version))

    changed = []
    for path in pages():
        text = path.read_text(encoding='utf-8')

        def rep(m):
            new = want.get(m.group(2), m.group(3))
            return m.group(1) + new + m.group(4)
        new_text = SLOT.sub(rep, text)
        if new_text != text:
            changed.append(path.relative_to(ROOT).as_posix())
            if not dry:
                path.write_text(new_text, encoding='utf-8')

    summary = ' / '.join('%s %s' % (stores[k][0], v) for k, v in want.items())
    if changed:
        log('notice', '%s: %d ページ %s' % ('書き換える予定 (dry-run)' if dry else '書き換えた',
                                           len(changed), ', '.join(changed)))
    else:
        print('ページの版は最新のまま')
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        with open(out, 'a', encoding='utf-8') as f:
            f.write('changed=%s\n' % ('true' if changed and not dry else 'false'))
            f.write('summary=%s\n' % summary)
    return 1 if strict and failed else 0


if __name__ == '__main__':
    sys.exit(main())
