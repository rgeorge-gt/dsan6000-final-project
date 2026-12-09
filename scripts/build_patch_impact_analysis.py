#!/usr/bin/env python3
"""Generate pre/post weapon pick and observed win-rate responses to Nintendo balance changes.

Reads only locally aggregated daily stat.ink observations (no need to re-ingest).
By default, compares up to 21 FULL UTC calendar dates before and after each
release, excluding release day and clipping to adjacent reviewed balance events.
Notes in nintendo_multiplayer_review.csv are NOT automatically treated as
verified changes; approve particular rows in config/reviewed_multiplayer_events.csv.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
import pandas as pd
from patch_analysis_common import (FOUR_MODES, DAILY_COLUMNS, IMPACT_COLUMNS,
    csv_save, read_csv_or_empty, normalize, weapon_catalog, version_tuple, rate)

REVIEW_COLS=['game_version','release_date_us','candidate_change','approved','weapon_keys','effect_label','source_url']
UNMATCHED_COLS=['game_version','release_date_us','change_scope','affected_weapon','change_text','reason']


def resolve_change(change, catalog):
    """Return all exact kit codes affected by the named weapon/main/sub/special.

    main_weapon changes apply to all kits sharing the main weapon (including variants).
    special_points changes apply to the explicitly named kit only.
    """
    target=normalize(change['affected_weapon'])
    scope=change['change_scope']
    if not target or catalog.empty:
        return []
    if scope=='main_weapon':
        matching=catalog[(catalog.weapon_name.map(normalize)==target) | (catalog.main_name.map(normalize)==target)]
        if matching.empty:
            return []
        mains=set(matching.main_key)-{''}
        return sorted(set(catalog[catalog.main_key.isin(mains)].weapon_key))
    if scope=='special_points':
        return sorted(set(catalog.loc[catalog.weapon_name.map(normalize)==target,'weapon_key']))
    if scope in ('special_weapon','sub_weapon'):
        col='special_name' if scope=='special_weapon' else 'sub_name'
        return sorted(set(catalog.loc[catalog[col].map(normalize)==target,'weapon_key']))
    return []


def change_events(changes, reviewed, catalog):
    """Events keyed by (release version, stat.ink kit); audit unresolved names."""
    out=defaultdict(lambda:{'scopes':set(),'labels':set(),'affected':set(),'urls':set()})
    unmatched=[]
    for _, row in changes.iterrows():
        keys=resolve_change(row,catalog)
        if not keys:
            unmatched.append({'game_version':row.game_version, 'release_date_us':row.release_date_us,
                              'change_scope':row.change_scope,'affected_weapon':row.affected_weapon,
                              'change_text':row.change_text,'reason':'No exact match in stat.ink weapon catalog. Needs manual name review.'})
            continue
        for key in keys:
            x=out[(row.game_version,row.release_date_us,key)]
            x['scopes'].add(row.change_scope)
            x['labels'].add(row.effect_label)
            x['affected'].add(row.affected_weapon)
            x['urls'].add(row.source_url)
    if not reviewed.empty:
        for _,row in reviewed.iterrows():
            if row.approved.lower() not in ('true','yes','1'):
                continue
            keys=[s.strip() for s in row.weapon_keys.split(';') if s.strip()]
            if not keys:
                # Verified GLOBAL mechanics impact, but not assignable to one weapon.
                # Recorded as a cutoff event; compare kit-specific responses only to named changes.
                continue
            unknown=[k for k in keys if k not in set(catalog.weapon_key)]
            if unknown:
                unmatched.append({'game_version':row.game_version,'release_date_us':row.release_date_us,
                                  'change_scope':'reviewed_multiplayer','affected_weapon':';'.join(unknown),
                                  'change_text':row.candidate_change,'reason':'Manually approved weapon_keys absent from catalog'})
            for key in (set(keys)-set(unknown)):
                x=out[(row.game_version,row.release_date_us,key)]
                x['scopes'].add('reviewed_multiplayer')
                x['labels'].add(row.effect_label or 'requires_interpretation')
                x['affected'].add(row.candidate_change)
                x['urls'].add(row.source_url)
    return out,pd.DataFrame(unmatched,columns=UNMATCHED_COLS)


def valid_dates(daily, cutoff, prev_date, next_date, days):
    start_pre=cutoff-pd.Timedelta(days=days)
    end_pre=cutoff-pd.Timedelta(days=1)
    start_post=cutoff+pd.Timedelta(days=1)
    end_post=cutoff+pd.Timedelta(days=days)
    if prev_date is not None:
        start_pre=max(start_pre,prev_date+pd.Timedelta(days=1))
    if next_date is not None:
        end_post=min(end_post,next_date-pd.Timedelta(days=1))
    return start_pre,end_pre,start_post,end_post


def build_impact(daily, changes, reviewed, catalog, days=21, min_picks=100):
    df=daily.copy()
    for col in ['picks','wins']:
        df[col]=pd.to_numeric(df[col],errors='raise').astype('int64')
    df['date_dt']=pd.to_datetime(df.date_utc,errors='coerce',utc=True).dt.normalize()
    if df.date_dt.isna().any():
        raise ValueError('Daily observations contain invalid dates')
    changes=changes.copy()
    changes['release_date_us']=changes.release_date_us.astype(str)
    verified_events=change_events(changes, reviewed, catalog)
    events, unmatched=verified_events
    # Dates of official documented weapon changes, plus manually approved multiplayer changes.
    possible=list(changes.release_date_us)
    if not reviewed.empty:
        possible.extend(reviewed.loc[reviewed.approved.str.lower().isin(['true','yes','1']),'release_date_us'])
    cutoffs=sorted(set(pd.to_datetime(possible,utc=True,errors='coerce').dropna().normalize()))
    catalog_names=dict(zip(catalog.weapon_key,catalog.weapon_name))
    rows=[]
    for (version,release,key), info in sorted(events.items(),key=lambda z:(version_tuple(z[0][0]),z[0][2])):
        cutoff=pd.to_datetime(release,errors='coerce',utc=True)
        if pd.isna(cutoff):
            unmatched.loc[len(unmatched)]={'game_version':version,'release_date_us':release,'change_scope':'event',
                'affected_weapon':key,'change_text':'','reason':'Invalid release date'}
            continue
        prevs=[d for d in cutoffs if d<cutoff]; nexts=[d for d in cutoffs if d>cutoff]
        a,b,c,d=valid_dates(df,cutoff,max(prevs) if prevs else None,min(nexts) if nexts else None,days)
        for mode in FOUR_MODES:
            relevant=df[df['mode']==mode]
            vnum=version_tuple(version)
            before=relevant[(relevant.date_dt>=a)&(relevant.date_dt<=b) & relevant.game_version.map(lambda x:version_tuple(x)<vnum)]
            after=relevant[(relevant.date_dt>=c)&(relevant.date_dt<=d) & relevant.game_version.map(lambda x:version_tuple(x)>=vnum)]
            pre_tot=int(before.picks.sum()); post_tot=int(after.picks.sum())
            p=before[before.weapon_key==key]; q=after[after.weapon_key==key]
            pre_picks=int(p.picks.sum());post_picks=int(q.picks.sum())
            pre_wins=int(p.wins.sum());post_wins=int(q.wins.sum())
            r1=rate(pre_picks,pre_tot);r2=rate(post_picks,post_tot)
            w1=rate(pre_wins,pre_picks);w2=rate(post_wins,post_picks)
            if not pre_tot or not post_tot:
                status='no_observations_in_one_window'
            elif min(pre_picks,post_picks)<min_picks:
                status='low_weapon_sample'
            else:
                status='sufficient_observed_picks'
            rows.append(dict(patch_version=version, official_release_date=release, mode=mode,
                weapon_key=key,weapon_name=catalog_names.get(key,key),
                change_scopes='; '.join(sorted(info['scopes'])),change_labels='; '.join(sorted(info['labels'])),
                nintendo_affected_weapons='; '.join(sorted(info['affected'])),
                pre_window_start=a.date().isoformat(),pre_window_end=b.date().isoformat(),
                post_window_start=c.date().isoformat(),post_window_end=d.date().isoformat(),
                pre_picks=pre_picks,post_picks=post_picks,pre_mode_total_picks=pre_tot,post_mode_total_picks=post_tot,
                pre_pick_rate_pct=r1,post_pick_rate_pct=r2,pick_rate_delta_pp=r2-r1,
                relative_pick_rate_change_pct=((r2/r1-1)*100 if r1 else float('nan')),
                pre_win_rate_pct=w1,post_win_rate_pct=w2,win_rate_delta_pp=w2-w1,
                pre_days_observed=before.date_utc.nunique(),post_days_observed=after.date_utc.nunique(),
                pre_game_versions='; '.join(sorted(set(before.game_version),key=version_tuple)),
                post_game_versions='; '.join(sorted(set(after.game_version),key=version_tuple)),
                sample_status=status,source_urls='; '.join(sorted(info['urls'])),
                notes='Descriptive association only; 2h rotation timestamps; uploader A1 excluded; community sample may include duplicate match uploads.'))
    return pd.DataFrame(rows,columns=IMPACT_COLUMNS), unmatched


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--daily',type=Path,default=Path('data/processed/reports/weapon_daily_counts.csv'))
    p.add_argument('--changes',type=Path,default=Path('config/nintendo/nintendo_balance_changes.csv'))
    p.add_argument('--reviewed',type=Path,default=Path('config/reviewed_multiplayer_events.csv'))
    p.add_argument('--catalog',type=Path,default=Path('config/statink_weapon_catalog.csv'))
    p.add_argument('--out',type=Path,default=Path('reports/analysis/patch_impact_analysis.csv'))
    p.add_argument('--unmatched',type=Path,default=Path('reports/analysis/unmatched_nintendo_changes.csv'))
    p.add_argument('--days',type=int,default=21)
    p.add_argument('--min-picks',type=int,default=100)
    a=p.parse_args()
    if not a.daily.exists():
        raise FileNotFoundError(f'{a.daily} is missing. Run build_patch_weapon_metrics.py first.')
    df=read_csv_or_empty(a.daily,DAILY_COLUMNS)
    if df.empty:raise ValueError(f'{a.daily} is empty; no data to analyze.')
    changes=read_csv_or_empty(a.changes,['game_version','release_date_us','change_scope','affected_weapon','change_text','effect_label','source_url'])
    if changes.empty:raise ValueError(f'{a.changes} is empty/missing. Run and verify extract_nintendo_patches.py first.')
    reviewed=read_csv_or_empty(a.reviewed,REVIEW_COLS)
    catalog=weapon_catalog(a.catalog)
    if catalog.empty:raise ValueError('Weapon catalog is empty. Run scripts/fetch_weapon_catalog.py first.')
    impact,unmatched=build_impact(df,changes,reviewed,catalog,days=a.days,min_picks=a.min_picks)
    csv_save(impact,a.out,IMPACT_COLUMNS)
    csv_save(unmatched,a.unmatched,UNMATCHED_COLS)
    print(f'Saved {len(impact):,} weapon/patch/mode comparisons to {a.out}')
    print(f'{len(unmatched):,} Nintendo rows could not be mapped automatically: {a.unmatched}')

if __name__=='__main__':
    main()
