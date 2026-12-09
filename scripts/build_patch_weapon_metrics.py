#!/usr/bin/env python3
"""Read stat.ink patch-partitioned Parquet, create patch_weapon_metrics.csv + daily intermediate.

Usage: python scripts/build_patch_weapon_metrics.py
Requires the complete existing scripts/ingest_archive.py extraction (not --summary-only).
Uses only ranked modes and non-uploader slots (A2-A4, B1-B4).
No match deduplication: entries are volunteer-uploaded battles, not unique games.
"""
from __future__ import annotations
import argparse
import json
from collections import defaultdict
from pathlib import Path
import pandas as pd
from patch_analysis_common import (FOUR_MODES, RANKED_LOBBIES, SLOTS, DAILY_COLUMNS,
    METRICS_COLUMNS, csv_save, load_mapping, rate, weapon_catalog, read_csv_or_empty)


def aggregate_frame(frame, tallies):
    """Incremental reducer; unit-testable without Parquet installed."""
    df=frame.copy()
    for c in ['period','game-ver','mode','win']:
        if c not in df:
            raise ValueError(f'Missing required column: {c}')
    if 'lobby' in df:
        df=df[df['lobby'].isin(RANKED_LOBBIES)]
    df=df[df['mode'].isin(FOUR_MODES) & df['win'].isin(('alpha','bravo'))]
    if df.empty:
        return 0
    dt=pd.to_datetime(df.period, utc=True, errors='coerce')
    df=df.assign(date_utc=dt.dt.strftime('%Y-%m-%d'))
    df=df[df.date_utc.notna() & df['game-ver'].astype(str).str.match(r'^\d+\.\d+\.\d+$')]
    for slot in SLOTS:
        col=f'{slot}-weapon'
        if col not in df:
            continue
        ss=df[['date_utc','game-ver','mode','win',col]].copy()
        ss[col]=ss[col].fillna('').astype(str).str.strip()
        ss=ss[ss[col].ne('')]
        if ss.empty:
            continue
        ss['won']=(ss.win=='alpha' if slot[0]=='A' else ss.win=='bravo').astype('int8')
        counts=ss.groupby(['date_utc','game-ver','mode',col],sort=False).won.agg(['count','sum'])
        for (day, ver, mode, weapon), row in counts.iterrows():
            key=(str(day),str(ver),str(mode),str(weapon))
            current=tallies[key]
            current[0]+=int(row['count']);current[1]+=int(row['sum'])
    return len(df)


def build_metrics(daily, patch_for, catalog, releases, complete_flag):
    if daily.empty:
        raise ValueError('No valid competitive battle observations')
    df=daily.copy()
    df['balance_patch']=df.game_version.map(patch_for)
    patches=df.groupby(['balance_patch','mode','weapon_key'],as_index=False).agg(
        picks=('picks','sum'), wins=('wins','sum'),
        first_observed_utc=('date_utc','min'), last_observed_utc=('date_utc','max'))
    den=df.groupby(['balance_patch','mode'],as_index=False).agg(mode_total_picks=('picks','sum'), total_wins=('wins','sum'))
    patches=patches.merge(den,on=['balance_patch','mode'],validate='many_to_one')
    versions=df[['balance_patch','game_version']].drop_duplicates().groupby('balance_patch').game_version.agg(
        lambda v:', '.join(sorted(v, key=lambda x:tuple(int(n) for n in x.split('.')))))
    patches['game_versions']=patches.balance_patch.map(versions)
    names=catalog.set_index('weapon_key').weapon_name.to_dict() if not catalog.empty else {}
    patches['weapon_name']=patches.weapon_key.map(lambda x:names.get(x,x))
    patches['patch_release_date']=patches.balance_patch.map(releases).fillna('')
    patches['losses']=patches.picks-patches.wins
    patches['pick_rate_pct']=patches.picks/patches.mode_total_picks*100
    patches['win_rate_pct']=patches.wins/patches.picks*100
    patches['mode_baseline_win_rate_pct']=patches.total_wins/patches.mode_total_picks*100
    patches['sample_complete_archive']=bool(complete_flag)
    return patches.sort_values(['balance_patch','mode','picks'],ascending=[True,True,False])[METRICS_COLUMNS]


def run(a):
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError('PyArrow is required: python -m pip install pyarrow') from exc
    files=sorted(a.parquet_root.rglob('*.parquet'))
    if not files:
        raise FileNotFoundError(f'No parquet files under {a.parquet_root}. Run full ingest_archive.py without --summary-only.')
    meta_path=a.parquet_root.parent/'reports/run_metadata.json'
    meta=json.loads(meta_path.read_text()) if meta_path.exists() else {}
    complete=bool(meta.get('run_is_complete_archive',False))
    if not complete and not a.allow_partial:
        raise RuntimeError('Ingest metadata is partial or missing. Run full ingestion first; or explicitly use --allow-partial for testing.')
    tallies=defaultdict(lambda:[0,0])
    rows=0
    for i, path in enumerate(files,1):
        parquet=pq.ParquetFile(path)
        cols=set(parquet.schema.names)
        wanted=['game-ver','period','lobby','mode','win']+[f'{slot}-weapon' for slot in SLOTS]
        required={'game-ver','period','mode','win'}
        if not required.issubset(cols):
            raise ValueError(f'{path} lacks {required-cols}')
        for batch in parquet.iter_batches(batch_size=a.batch_size,columns=[c for c in wanted if c in cols]):
            rows+=aggregate_frame(batch.to_pandas(),tallies)
        if i==1 or i%500==0 or i==len(files):
            print(f'Parquet parts: {i:,}/{len(files):,}; valid ranked battle uploads: {rows:,}', flush=True)
    if not tallies:
        raise ValueError('No eligible ranked weapon picks found. Inspect mode/lobby schema.')
    daily=pd.DataFrame([(*k,v[0],v[1]) for k,v in tallies.items()],columns=['date_utc','game_version','mode','weapon_key','picks','wins'])
    patch_for=load_mapping(a.patch_map,a.changes)
    daily['balance_patch']=daily.game_version.map(patch_for)
    daily=daily[DAILY_COLUMNS].sort_values(['date_utc','game_version','mode','weapon_key'])
    catalog=weapon_catalog(a.catalog)
    versions=read_csv_or_empty(a.versions,['game_version','release_date_us'])
    release_by_version=dict(zip(versions.game_version,versions.release_date_us))
    mapped={v:patch_for(v) for v in daily.game_version.unique()}
    patch_releases={patch:release_by_version.get(patch,'') for patch in set(mapped.values())}
    metrics=build_metrics(daily,patch_for,catalog,patch_releases,complete)
    csv_save(daily,a.daily,DAILY_COLUMNS)
    csv_save(metrics,a.out,METRICS_COLUMNS)
    print(f'Saved {len(metrics):,} patch/mode/weapon rows -> {a.out}')
    print(f'Saved {len(daily):,} daily aggregate rows -> {a.daily} (locally stored; ignored by Git)')
    return metrics


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--parquet-root',type=Path,default=Path('data/processed/battles'))
    p.add_argument('--patch-map',type=Path,default=Path('config/nintendo/version_to_balance_patch.csv'))
    p.add_argument('--changes',type=Path,default=Path('config/nintendo/nintendo_balance_changes.csv'))
    p.add_argument('--catalog',type=Path,default=Path('config/statink_weapon_catalog.csv'))
    p.add_argument('--versions',type=Path,default=Path('config/nintendo/nintendo_patch_versions.csv'))
    p.add_argument('--daily',type=Path,default=Path('data/processed/reports/weapon_daily_counts.csv'))
    p.add_argument('--out',type=Path,default=Path('reports/analysis/patch_weapon_metrics.csv'))
    p.add_argument('--batch-size',type=int,default=15000)
    p.add_argument('--allow-partial',action='store_true')
    run(p.parse_args())

if __name__=='__main__':
    main()
