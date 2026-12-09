#!/usr/bin/env python3
"""Get stat.ink's authoritative kit IDs and main/sub/special mapping.

Run: python scripts/fetch_weapon_catalog.py
Source: https://stat.ink/api/v3/weapon
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen
import pandas as pd
from patch_analysis_common import csv_save

URL = 'https://stat.ink/api/v3/weapon'
COLS = ['weapon_key', 'weapon_name', 'main_key', 'main_name', 'sub_key', 'sub_name', 'special_key', 'special_name', 'source_url']


def name(field):
    if isinstance(field, dict):
        return str(field.get('name', {}).get('en_US', ''))
    return ''


def catalog_from_json(data):
    rows = []
    for w in data:
        if not isinstance(w, dict) or not w.get('key'):
            continue
        main_field = w.get('main')
        main_key = main_field.get('key', '') if isinstance(main_field, dict) else (main_field or '')
        rows.append(dict(weapon_key=w['key'], weapon_name=name(w), main_key=main_key,
                         main_name='', sub_key=(w.get('sub') or {}).get('key', ''),
                         sub_name=name(w.get('sub')), special_key=(w.get('special') or {}).get('key', ''),
                         special_name=name(w.get('special')), source_url=URL))
    df = pd.DataFrame(rows, columns=COLS).drop_duplicates('weapon_key')
    mains = df.set_index('weapon_key').weapon_name.to_dict()
    df['main_name'] = [mains.get(k, '') for k in df.main_key]
    return df


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, default=Path('config/statink_weapon_catalog.csv'))
    p.add_argument('--from-json', type=Path, help='Use a previously downloaded JSON for offline validation')
    a=p.parse_args()
    if a.from_json:
        data=json.loads(a.from_json.read_text(encoding='utf8'))
    else:
        req=Request(URL, headers={'User-Agent':'Splatoon3 DSAN6000 research project'})
        with urlopen(req, timeout=60) as f:
            data=json.load(f)
    if not isinstance(data, list) or len(data)<30:
        raise ValueError('Unexpected weapon catalog response; no output written')
    df=catalog_from_json(data)
    if df.empty or df.weapon_name.eq('').any():
        raise ValueError('Missing English names; check source before using')
    csv_save(df, a.out, COLS)
    print(f'Saved {len(df):,} weapon kits to {a.out}')

if __name__=='__main__':
    main()
