"""Offline parser contract tests. Mock old history is synthetic and never shipped as data."""
import csv
import importlib.util
import json
import tempfile
from pathlib import Path
from datetime import date, timedelta

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/build_nintendo_patch_catalog.py'
SPEC = importlib.util.spec_from_file_location('catalog', SCRIPT)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)
ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT / 'data/nintendo/nintendo_current_2026.html'


def test_current_html():
    vs, cs, rs, bad = MOD.parse_nintendo_html(CURRENT.read_text(), MOD.NINTENDO_NEW)
    assert len(vs) == 7
    assert len(cs) >= 200
    assert any(x['game_version'] == '11.0.1' and x['affected_weapon'] == 'Rapid Blaster' for x in cs)
    assert not any(x['game_version'] == '12.0.1' for x in cs)
    assert not bad


def test_older_format_and_full_merge():
    with tempfile.TemporaryDirectory() as scratch:
        t=Path(scratch)
        versions=[]
        with (ROOT / 'tests' / 'version_summary_fixture.csv').open() as f:
            versions=[r['game_version'] for r in csv.DictReader(f) if MOD.release_key(r['game_version']) < (11,0,0)]
        versions=['1.1.0'] + versions
        # Fake mechanical adjustments and dates intentionally ONLY in the test fixture.
        panels=[]
        for i,v in enumerate(versions):
            day=(date(2022,9,7)+timedelta(days=i*20)).strftime('%B %d, %Y')
            heading=f'Ver{"" if v == "7.0.0" else "."} {v} (Released {day})'
            main=f'<li>Specifications for some main weapons have changed.<table><tr><th>Weapon</th><th>Change Details</th></tr><tr><td>Test Weapon<br/>Test Weapon Deco</td><td><ul><li>Increased maximum damage from 30.0 to 31.0.</li><li>Reduced ink consumption.</li></ul></td></tr></table></li>'
            special='<li>Points required for some special weapons have been changed.<table><tr><th>Weapon</th><th>Before</th><th>After</th></tr><tr><td>Test Weapon</td><td>200</td><td>190</td></tr></table></li>'
            context='<li>Adjusted the hit detection of shots to be wider.</li>'
            panels.append(f'<li class="accordion-item"><a class="accordion-title">{heading}</a><div class="accordion-content"><p>Changes to Multiplayer</p><ul>{main}{special}{context}</ul></div></li>')
        old=t/'fake_old_history.html'
        old.write_text('<html><body><div class="rn_RecordText rn_AnswerText"><ul class="accordion">'+''.join(panels)+'</ul></div></body></html>')
        observed = ROOT / 'tests' / 'version_summary_fixture.csv'
        dest=t/'config'/'nintendo'
        MOD.build_catalog(CURRENT,old,dest,observed)
        audit=json.loads((dest/'nintendo_extraction_audit.json').read_text())
        assert audit['covered_eda_version_count'] == 42
        assert audit['complete_historical_source_supplied']
        assert audit['total_versions_in_nintendo_html'] >= 44
        maps={r['game_version']:r for r in csv.DictReader((dest/'version_to_balance_patch.csv').open())}
        assert maps['7.0.0']['status'] == 'direct_weapon_balance_event'
        assert maps['10.0.1']['balance_patch'] == '10.0.1' # fake note includes weapon change
        assert maps['12.0.1']['balance_patch'] == '12.0.0'
        master=list(csv.DictReader((dest/'nintendo_patch_history_master.csv').open()))
        assert all(x['change_id'] for x in master)
        assert len({x['change_id'] for x in master})==len(master)
        doc=t/'reports'/'nintendo'/'NINTENDO_BALANCE_HISTORY_2022_2026.md'
        assert doc.exists()
        assert '7.0.0' in doc.read_text()
