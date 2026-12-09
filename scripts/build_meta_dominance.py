#!/usr/bin/env python3
"""Identify recurring weapon meta dominance by game mode across VERIFIED balance eras.

Operational definition: a weapon is dominant in a balance era if it is among
that mode's top N most-picked weapons AND its observed win rate is at least the
mode-wide non-uploader baseline. A weapon must have min_picks observations;
patches with fewer than min_mode_picks eligible picks are excluded entirely.
Longitudinal streaks include zero-pick missing weapons as NOT dominant.
This is a descriptive label, not proof of weapon strength or causation.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import pandas as pd
from patch_analysis_common import METRICS_COLUMNS,DOMINANCE_COLUMNS, csv_save,read_csv_or_empty,version_tuple


def compute_dominance(metrics,min_picks=200,min_mode_picks=5000,top_n=10,include_unreviewed=False):
    df=metrics.copy()
    for c in ['picks','mode_total_picks','wins','win_rate_pct','mode_baseline_win_rate_pct','pick_rate_pct']:
        df[c]=pd.to_numeric(df[c],errors='coerce')
    df=df.dropna(subset=['picks','mode_total_picks','win_rate_pct'])
    if not include_unreviewed:
        df=df[~df.balance_patch.astype(str).str.startswith('UNREVIEWED_')]
    df=df[df.mode_total_picks>=min_mode_picks]
    rows=[];detail=[]
    for mode, sub in df.groupby('mode'):
        patches=sorted(sub.balance_patch.unique(),key=version_tuple)
        if not patches:continue
        ranked=sub.copy()
        ranked['pick_rank']=ranked.groupby('balance_patch').picks.rank(method='min',ascending=False)
        ranked['dominant_in_patch']=(ranked.picks>=min_picks) & (ranked.pick_rank<=top_n) & (ranked.win_rate_pct>=ranked.mode_baseline_win_rate_pct)
        detail.extend(ranked[['balance_patch','mode','weapon_key','weapon_name','picks','pick_rate_pct','win_rate_pct','mode_baseline_win_rate_pct','pick_rank','dominant_in_patch']].to_dict('records'))
        for key, w in ranked.groupby('weapon_key'):
            by_patch=w.set_index('balance_patch')
            current=[];best=[];n=0
            for patch in patches:
                yes=patch in by_patch.index and bool(by_patch.loc[patch,'dominant_in_patch'])
                if yes:
                    current.append(patch);n+=1
                    if len(current)>len(best):best=current.copy()
                else:
                    current=[]
            picks=w.picks.sum();wins=w.wins.sum()
            totals_by_patch=ranked.drop_duplicates('balance_patch').set_index('balance_patch').mode_total_picks
            denominator=totals_by_patch.sum()
            # Weighted pick rate represents share of all picks over examined patches.
            weighted_pick_rate=100*picks/denominator if denominator else float('nan')
            weighted_win_rate=100*wins/picks if picks else float('nan')
            rows.append(dict(mode=mode,weapon_key=key,weapon_name=w.weapon_name.iloc[0],
                total_patches_evaluated=len(patches),patches_qualified=len(w),
                dominant_patches=n,longest_consecutive_dominant=len(best),
                longest_streak_start=best[0] if best else '',longest_streak_end=best[-1] if best else '',
                total_picks=int(picks),weighted_pick_rate_pct=weighted_pick_rate,
                weighted_win_rate_pct=weighted_win_rate,mean_pick_rank=w.pick_rank.mean(),
                dominance_definition=f'top {top_n} usage and win rate >= per-mode baseline; >= {min_picks} weapon picks; >= {min_mode_picks} mode picks per era'))
    result=pd.DataFrame(rows,columns=DOMINANCE_COLUMNS)
    if not result.empty:
        result=result.sort_values(['mode','longest_consecutive_dominant','dominant_patches','total_picks'],ascending=[True,False,False,False])
    return result,pd.DataFrame(detail,columns=['balance_patch','mode','weapon_key','weapon_name','picks','pick_rate_pct','win_rate_pct','mode_baseline_win_rate_pct','pick_rank','dominant_in_patch'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--metrics',type=Path,default=Path('reports/analysis/patch_weapon_metrics.csv'))
    p.add_argument('--out',type=Path,default=Path('reports/analysis/meta_dominance.csv'))
    p.add_argument('--detail',type=Path,default=Path('reports/analysis/meta_dominance_by_patch.csv'))
    p.add_argument('--min-picks',type=int,default=200)
    p.add_argument('--min-mode-picks',type=int,default=5000)
    p.add_argument('--top-n',type=int,default=10)
    p.add_argument('--include-unreviewed',action='store_true')
    a=p.parse_args()
    df=read_csv_or_empty(a.metrics,METRICS_COLUMNS)
    if df.empty:raise ValueError('Patch metrics CSV is empty. Run build_patch_weapon_metrics.py on your local data first.')
    result,detail=compute_dominance(df,min_picks=a.min_picks,min_mode_picks=a.min_mode_picks,top_n=a.top_n,include_unreviewed=a.include_unreviewed)
    if result.empty:raise ValueError('No eligible patch/mode observations. Check reviewed version mapping and minimum thresholds.')
    csv_save(result,a.out,DOMINANCE_COLUMNS)
    detail.to_csv(a.detail,index=False)
    print(f'Saved {len(result):,} weapons x modes to {a.out}')
    print(f'Saved patch-by-patch dominance flags to {a.detail}')

if __name__=='__main__':
    main()
