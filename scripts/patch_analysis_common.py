"""Shared helpers for Splatoon 3 patch-based descriptive analysis."""
from __future__ import annotations

import math
import re
from pathlib import Path
import pandas as pd

FOUR_MODES = ("area", "yagura", "hoko", "asari")
RANKED_LOBBIES = ("bankara_challenge", "bankara_open", "xmatch")
SLOTS = ("A2", "A3", "A4", "B1", "B2", "B3", "B4")

METRICS_COLUMNS = ["balance_patch", "patch_release_date", "game_versions", "mode", "weapon_key", "weapon_name", "picks", "mode_total_picks", "pick_rate_pct", "wins", "losses", "win_rate_pct", "mode_baseline_win_rate_pct", "first_observed_utc", "last_observed_utc", "sample_complete_archive"]
DAILY_COLUMNS = ["date_utc", "game_version", "balance_patch", "mode", "weapon_key", "picks", "wins"]
IMPACT_COLUMNS = ["patch_version", "official_release_date", "mode", "weapon_key", "weapon_name", "change_scopes", "change_labels", "nintendo_affected_weapons", "pre_window_start", "pre_window_end", "post_window_start", "post_window_end", "pre_picks", "post_picks", "pre_mode_total_picks", "post_mode_total_picks", "pre_pick_rate_pct", "post_pick_rate_pct", "pick_rate_delta_pp", "relative_pick_rate_change_pct", "pre_win_rate_pct", "post_win_rate_pct", "win_rate_delta_pp", "pre_days_observed", "post_days_observed", "pre_game_versions", "post_game_versions", "sample_status", "source_urls", "notes"]
DOMINANCE_COLUMNS = ["mode", "weapon_key", "weapon_name", "total_patches_evaluated", "patches_qualified", "dominant_patches", "longest_consecutive_dominant", "longest_streak_start", "longest_streak_end", "total_picks", "weighted_pick_rate_pct", "weighted_win_rate_pct", "mean_pick_rank", "dominance_definition"]


def normalize(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def version_tuple(value):
    pieces = re.findall(r"\d+", str(value))[:3]
    return tuple(int(n) for n in (pieces + ["0"] * 3)[:3])


def read_csv_or_empty(path: Path, required: list[str]):
    if not path.exists():
        return pd.DataFrame(columns=required)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = set(required) - set(df.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    return df


def load_mapping(path: Path, changes_path: Path):
    """Reviewed mappings first; official named balance changes for unmapped versions.

    Unknown versions are not silently combined across patches.
    """
    mapping_df = read_csv_or_empty(path, ["game_version", "balance_patch"])
    mapping = dict(zip(mapping_df.game_version, mapping_df.balance_patch))
    changes = read_csv_or_empty(changes_path, ["game_version"])
    known_changed = set(changes.game_version)

    def period_for(v):
        if v in mapping and mapping[v] and not mapping[v].startswith("UNREVIEWED_"):
            return mapping[v]
        if v in known_changed:
            return v
        return f"UNREVIEWED_{v}"
    return period_for


def weapon_catalog(path: Path):
    df = read_csv_or_empty(path, ["weapon_key", "weapon_name", "main_key", "main_name", "sub_name", "special_name"])
    if df.weapon_key.duplicated().any():
        raise ValueError("Duplicate weapon keys in catalog")
    return df


def rate(numerator, denominator):
    return 100.0 * numerator / denominator if denominator else float('nan')


def as_int(v):
    return int(v) if not pd.isna(v) else 0


def csv_save(df, path: Path, columns: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    for col in columns:
        if col not in df:
            df[col] = ""
    df.loc[:, columns].to_csv(path, index=False)
    return path
