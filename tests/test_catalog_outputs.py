import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'config' / 'nintendo'


def load(name):
    with (ROOT / name).open(encoding='utf-8-sig', newline='') as file:
        return list(csv.DictReader(file))


def test_sources_versions():
    versions = load('nintendo_patch_versions.csv')
    assert len(versions) == 7
    index = {r['game_version']: r for r in versions}
    assert index['12.0.0']['release_date_us'] == '2026-11-17'
    assert index['12.0.1']['release_date_us'] == '2026-11-26'
    assert index['11.0.1']['classification'] == 'documented_weapon_balance'


def test_weapon_change_mechanics():
    changes = load('nintendo_balance_changes.csv')
    assert len(changes) == 211
    assert not [x for x in changes if x['game_version']=='12.0.1']
    assert any(x['game_version']=='12.0.0' and x['affected_weapon']=='Sploosh-o-matic' and '38.0 to 40.0' in x['change_text'] for x in changes)
    assert any(x['game_version']=='11.0.1' and x['affected_weapon']=='Rapid Blaster Pro' for x in changes)
    assert any(x['game_version']=='12.0.0' and x['change_scope']=='special_points' and x['affected_weapon']=='Blaster' and x['special_points_after']=='200' for x in changes)


def test_multiplayer_context():
    review=load('nintendo_multiplayer_review.csv')
    assert any(x['game_version']=='11.0.0' and 'Flow Aura' in x['candidate_change'] for x in review)
    assert any(x['game_version']=='12.0.0' and 'flight distance of blaster shots' in x['candidate_change'] for x in review)
    assert any(x['game_version']=='12.0.1' and 'matchmaking would not complete' in x['candidate_change'] for x in review)


def test_crosswalk_preserves_all_eda_rows():
    cross=load('version_to_balance_patch.csv')
    assert len(cross)==43
    assert sum(int(x['record_count'] or 0) for x in cross)==5886306
    assert next(x for x in cross if x['game_version']=='12.0.1')['balance_patch']=='12.0.0'
    assert any(x['status']=='requires_older_nintendo_history' for x in cross)
    with (ROOT/'nintendo_extraction_audit.json').open() as f:
        audit=json.load(f)
    assert audit['complete_historical_source_supplied'] is False
