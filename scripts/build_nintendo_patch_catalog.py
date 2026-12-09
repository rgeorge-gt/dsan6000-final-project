#!/usr/bin/env python3
"""Extract Nintendo's Splatoon 3 official update history into auditable CSV tables.

Use: python scripts/extract_nintendo_patches.py

This preserves the exact version and release date, extracts named weapon table changes,
retains multi-weapon kit variants, and flags ambiguous multiplayer adjustments for
manual review. It does NOT infer whether all non-table changes are balance changes.
Data comes directly from Nintendo's two official support pages; HTML is cached under
`data/nintendo/` (gitignored). All output files are UTF-8 CSVs.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

NINTENDO_ARCHIVE = "https://en-americas-support.nintendo.com/app/answers/detail/a_id/61257/~/splatoon-3-update-history"
NINTENDO_NEW = "https://en-americas-support.nintendo.com/app/answers/detail/a_id/59461/~/how-to-update-splatoon-3"
SOURCES = {"2022-2025_history": NINTENDO_ARCHIVE, "2026_and_current": NINTENDO_NEW}
VERSION = re.compile(r"\bVer\.?\s*(\d+\.\d+\.\d+)\s*\(\s*Released\s+([A-Za-z]+\s+\d{1,2},?\s+\d{4})\s*\)", re.I)
BATTLE_WORDS = re.compile(r"\b(weapon|shots?|blasters?|damage|ink|special|roll|hit\s*detection|collis|attack|armor|blast|splat|swim|range|fligh[t]?\s+distance|gear ability|player movement|movement speed|explos|charge|recovery|shield|canopy|bullet|turret|reefslider|tenta missiles)\b", re.I)
ACTION_WORDS = re.compile(r"\b(increas|decreas|reduc|adjust|expand|extend|shorten|lower|raise|chang|improv|slowed|slower|fast|made it|more|less|modified)\w*\b", re.I)
BUGFIX = re.compile(r"\bfix(es|ed)?\b|bug fixes|issue", re.I)

VERSION_COLUMNS = ["game_version", "release_date_us", "classification", "direct_weapon_rows", "gameplay_review_candidates", "balance_patch", "classification_notes", "source_url"]
CHANGE_COLUMNS = ["game_version", "release_date_us", "balance_patch", "change_scope", "affected_weapon", "change_text", "special_points_before", "special_points_after", "effect_label", "review_required", "source_url"]
REVIEW_COLUMNS = ["game_version", "release_date_us", "section", "candidate_change", "reason", "source_url"]


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def node_text(node: Tag) -> str:
    return clean(node.get_text(" ", strip=True))


def text_values(node: Tag) -> list[str]:
    # Retain separate names when Nintendo puts multiple weapon kits in one table cell.
    return [clean(s) for s in node.get_text("\n", strip=True).splitlines() if clean(s)]


def outside_table(node: NavigableString) -> bool:
    return not any(a.name in {"table", "script", "style", "noscript", "nav", "footer"} for a in node.parents)


def detect_version(node: NavigableString):
    # Handles a complete version label inside one string OR split across strong/p/span.
    direct = VERSION.search(str(node))
    if direct:
        try:
            return direct.group(1), datetime.strptime(direct.group(2).replace(",", ""), "%B %d %Y").date().isoformat()
        except ValueError:
            raise ValueError(f"Unrecognized Nintendo release date in heading: {str(node).strip()}")
    for parent in [node.parent, *(list(node.parents)[:4])]:
        if not isinstance(parent, Tag):
            continue
        if parent.name not in {"p", "li", "strong", "b", "h1", "h2", "h3", "h4", "h5", "h6", "div", "span"}:
            continue
        title = node_text(parent)
        if len(title) > 200:
            continue
        match = VERSION.search(title)
        if match and (title.startswith("Ver") or title.startswith("Latest update") or len(title) < 95):
            try:
                date = datetime.strptime(match.group(2).replace(",", ""), "%B %d %Y").date().isoformat()
            except ValueError:
                raise ValueError(f"Unrecognized Nintendo release date in heading: {title}")
            return match.group(1), date
    return None


def categorise_header(headers: list[str], context: str) -> str | None:
    h = [clean(x).lower() for x in headers]
    c = context.lower()
    if len(h) >= 3 and "before" in h[1] and "after" in h[2] and ("points required" in c or "special gauge" in c or "points needed" in c):
        return "special_points"
    if len(h) < 2 or not any("change details" in x or x == "details" for x in h[1:]):
        return None
    if "sub weapon" in h[0] or "sub weapons" in c:
        return "sub_weapon"
    if "special weapon" in h[0] or "special weapons" in c:
        return "special_weapon"
    if "main weapon" in h[0] or "main weapons" in c:
        return "main_weapon"
    if h[0] == "weapon" and "specifications" in c:
        return "main_weapon"
    return None


def extract_table(table: Tag, version: str, date: str, context: str, url: str):
    rows = table.find_all("tr")
    if len(rows) < 2:
        return [], None
    first = rows[0].find_all(["th", "td"], recursive=False)
    headers = [node_text(x) for x in first]
    scope = categorise_header(headers, context)
    if not scope:
        return [], {"table_header": headers, "context": context, "game_version": version}
    out = []
    for tr in rows[1:]:
        tds = tr.find_all(["td", "th"], recursive=False)
        if len(tds) < 2:
            continue
        variants = text_values(tds[0])
        if not variants:
            continue
        if scope == "special_points":
            if len(tds) < 3:
                continue
            before, after = node_text(tds[1]), node_text(tds[2])
            try:
                b, a = float(before), float(after)
                effect = "buff" if a < b else "nerf" if a > b else "no_change"
            except ValueError:
                effect = "needs_review"
            description = f"Special gauge points: {before} → {after}"
            for variant in variants:
                out.append({"game_version": version, "release_date_us": date, "balance_patch": version,
                            "change_scope": scope, "affected_weapon": variant, "change_text": description,
                            "special_points_before": before, "special_points_after": after,
                            "effect_label": effect, "review_required": "false" if effect != "needs_review" else "true", "source_url": url})
        else:
            detail = tds[1]
            points = [node_text(li) for li in detail.find_all("li") if node_text(li)]
            if not points:
                points = text_values(detail)
            if not points:
                points = [node_text(detail)]
            # Preserve changes as separate statements; avoid labeling trade-offs as buffs/nerfs.
            for variant in variants:
                for detail_text in dict.fromkeys(points):
                    out.append({"game_version": version, "release_date_us": date, "balance_patch": version,
                                "change_scope": scope, "affected_weapon": variant, "change_text": detail_text,
                                "special_points_before": "", "special_points_after": "", "effect_label": "requires_interpretation",
                                "review_required": "true", "source_url": url})
    return out, None


def parse_nintendo_html(html: str, url: str):
    soup = BeautifulSoup(html, "html.parser")
    root = soup.body or soup
    versions = {}  # source order, (version -> fields)
    changes = []
    review = []
    ignored_tables = []
    current_version = None
    current_date = ""
    table_context = ""
    section = ""
    seen_version_at = set()
    seen_candidate = set()
    for node in root.descendants:
        if isinstance(node, Tag) and node.name == "table":
            if current_version and section not in {"bug_fixes", "unrelated"}:
                extracted, ignored = extract_table(node, current_version, current_date, table_context, url)
                changes.extend(extracted)
                if ignored:
                    ignored_tables.append(ignored)
            continue
        if not isinstance(node, NavigableString) or not outside_table(node):
            continue
        s = clean(str(node))
        if not s:
            continue
        detected = detect_version(node)
        if detected:
            v, d = detected
            if v not in seen_version_at:
                seen_version_at.add(v)
                versions[v] = {"game_version": v, "release_date_us": d, "source_url": url}
            current_version, current_date = v, d
            table_context = ""
            section = ""
            continue
        if not current_version:
            continue
        low = s.lower()
        # Track explicitly named sections; don't confuse bug-fix tables with intended balance.
        if low in {"bug fixes", "other fixes", "fixes to multiplayer", "fixes to player controls", "other changes", "fixes to game operation"} or low.startswith("fixes to "):
            section = "bug_fixes"
            table_context = ""
            continue
        if low.startswith(("changes to multiplayer", "game content adjustments")):
            section = "multiplayer"
            table_context = ""
            continue
        if low.startswith(("changes to salmon run", "changes to story mode", "changes to dlc", "changes to splatnet", "changes to challenges", "changes to gamechat", "changes to x battles", "changes to anarchy battle", "changes to gear", "season and catalog", "other changes", "changes to communications")):
            section = "unrelated"
            table_context = ""
            continue
        if any(phrase in low for phrase in ("specifications for some main weapons", "specifications for some sub weapons", "specifications for some special weapons", "points required for some special weapons")):
            table_context = low
            continue
        if section == "bug_fixes" and BATTLE_WORDS.search(s) and BUGFIX.search(s) and len(s) < 650:
            key = (current_version, s)
            if key not in seen_candidate:
                seen_candidate.add(key)
                review.append({"game_version": current_version, "release_date_us": current_date,
                               "section": section, "candidate_change": s,
                               "reason": "weapon or combat-related bug fix; inspect for gameplay impact",
                               "source_url": url})
        if section == "multiplayer" and BATTLE_WORDS.search(s) and ACTION_WORDS.search(s) and not BUGFIX.search(s):
            key = (current_version, s)
            if key not in seen_candidate and len(s) < 650:
                seen_candidate.add(key)
                review.append({"game_version": current_version, "release_date_us": current_date,
                               "section": section, "candidate_change": s,
                               "reason": "non-table multiplayer adjustment; check whether direct balance change or explanatory text",
                               "source_url": url})
    changes = list({tuple(r.get(k, "") for k in CHANGE_COLUMNS): r for r in changes}.values())
    per_ver = Counter(r["game_version"] for r in changes)
    candidate_ver = Counter(r["game_version"] for r in review)
    final_versions = []
    for v, data in versions.items():
        direct, candidates = per_ver[v], candidate_ver[v]
        classification = "documented_weapon_balance" if direct else "multiplayer_review_needed" if candidates else "no_direct_balance_identified"
        final_versions.append({**data, "classification": classification,
                               "direct_weapon_rows": direct, "gameplay_review_candidates": candidates,
                               "balance_patch": v if direct else "",
                               "classification_notes": "Manually review non-table changes and bug fixes before merging versions"})
    return final_versions, changes, review, ignored_tables


def save_csv(path: Path, columns: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)



# Enhanced catalog builder for Nintendo HTML saved locally, including partial-source support.
# This is deliberately conservative: direct weapon stats and contextual multiplayer changes
# remain separate, and updates outside the supplied sources are not silently classified.
from collections import defaultdict
import unicodedata

DETAIL_URL = NINTENDO_NEW


def classify_adjustment(change: dict) -> tuple[str, str]:
    """Mechanical direction hint, not a claim about causal gameplay outcomes."""
    if change["change_scope"] == "special_points":
        try:
            a = float(change["special_points_after"])
            b = float(change["special_points_before"])
            return ("buff" if a < b else "nerf" if a > b else "neutral"), "special_gauge"
        except (TypeError, ValueError):
            return "needs_review", "special_gauge"
    s = change["change_text"].casefold()
    rules = [
        ("ink_efficiency", "buff", ["reduced the amount of ink consumed", "decreased the amount of ink consumed", "reduced ink consumption", "decreased ink consumption"]),
        ("ink_efficiency", "nerf", ["increased the amount of ink consumed", "increased ink consumption"]),
        ("shot_damage", "buff", ["increased maximum damage", "increased damage from", "extended the flight distance", "increased the speed of shots", "increase the speed of shots"]),
        ("shot_damage", "nerf", ["decreased maximum damage", "reduced damage from"]),
        ("paint_coverage", "buff", ["increased the radius inked", "expanded the inking", "increased the radius of the ink splatter", "increased the inking"]),
        ("paint_coverage", "nerf", ["decreased the radius inked", "decreased the radius of the ink splatter", "decreased the size of the area inked"]),
        ("handling", "buff", ["reduced the scatter", "reduced the time when movement is restricted", "reduced the amount of time it takes for ink to begin recovering", "increased the maximum movement speed", "increased movement speed"]),
        ("handling", "nerf", ["extended the time when movement is restricted", "extended the amount of time it takes for ink to begin recovering"]),
    ]
    hits = [(label, mechanic) for mechanic, label, needles in rules if any(x in s for x in needles)]
    if len(set(x[0] for x in hits)) > 1:
        return "mixed", "/".join(sorted(set(x[1] for x in hits)))
    if hits:
        return hits[0]
    return "requires_interpretation", "other_gameplay_change"


def review_category(text: str, section: str) -> str:
    t = text.lower()
    if "new weapon" in t or "new weapons" in t:
        return "weapon_pool"
    if "matchmaking" in t or "team division" in t or "similar preferred range" in t or "matched" in t or "x power" in t or "group of two" in t or "participating as part of groups" in t:
        return "matchmaking"
    if "no-contest" in t or "disconnect" in t:
        return "battle_rules"
    if "stage" in t or "terrain" in t and "fixed an issue" in t:
        return "map_environment"
    if "bug" in section or "fixed an issue" in t:
        return "gameplay_bug_fix"
    if "remaining health" in t or "health will now be displayed" in t:
        return "combat_information"
    return "combat_system"


def useful_multiplayer_text(text: str, section: str) -> bool:
    s = text.lower()
    if len(s) > 900 or len(s) < 20:
        return False
    if s.startswith(("specifications for some", "points required for", "this update focuses", "in this update", "the next update", "for multiplayer balance", "as for multiplayer balance")):
        return False
    if "gamechat" in section or "splatnet" in section or "salmon" in section or "challenges" in section:
        return False
    keys = ("weapon", "ink", "blaster", "hit", "collision", "damage", "player", "flow aura", "matchmaking", "team division", "battle", "special", "jump", "no-contest", "range", "replay", "stage", "roll", "swim", "shoot", "shot", "terrain", "collision")
    return any(x in s for x in keys)


def extract_context_events(html: str, url: str) -> list[dict]:
    """Parse first-party multiplayer and gameplay-fix bullet lists, excluding tables."""
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one("div.rn_RecordText.rn_AnswerText") or soup
    out = []
    match_version = re.compile(r"Ver\.?\s*(\d+\.\d+\.\d+)\s*\(Released\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\)")
    for version_li in article.select("li.accordion-item"):
        anchor = version_li.select_one("a.accordion-title")
        if not anchor:
            continue
        mo = match_version.search(anchor.get_text(" ", strip=True))
        if not mo:
            continue
        ver = mo.group(1)
        released = datetime.strptime(mo.group(2).replace(",", ""), "%B %d %Y").date().isoformat()
        box = version_li.select_one("div.accordion-content")
        if not box:
            continue
        current_section = ""
        for element in box.find_all(recursive=False):
            if element.name in {"p", "h6", "h5", "h4"}:
                t = element.get_text(" ", strip=True)
                if t.lower().startswith(("changes to ", "bug fixes", "fixes to ")):
                    current_section = t
                continue
            if element.name != "ul":
                continue
            if current_section.lower().startswith("changes to"):
                for bullet in element.find_all("li", recursive=False):
                    if bullet.find("table"):
                        continue
                    t = clean(bullet.get_text(" ", strip=True))
                    if any(k in current_section.lower() for k in ("gamechat","challenge","splatnet", "salmon run")):
                        continue
                    if not useful_multiplayer_text(t, current_section):
                        continue
                    cat = review_category(t, current_section)
                    if "x battles" in current_section.lower() or "anarchy battle" in current_section.lower():
                        cat = "matchmaking"
                    if cat == "matchmaking" and ("X Battle" in current_section or "Anarchy Battle" in current_section):
                        relevance = "potential_matchmaking_confounder"
                    elif cat == "weapon_pool":
                        relevance = "weapon_availability_confounder"
                    else:
                        relevance = "candidate_balance_event"
                    out.append({"game_version": ver,"release_date_us": released,
                                "section": current_section,"candidate_change": t,
                                "reason": "official multiplayer note; review for patch-response analysis",
                                "analysis_role": cat,"analysis_relevance": relevance,
                                "source_url": url})
            if current_section.lower().startswith("bug fixes"):
                for fix in element.select("div.accordion-content li"):
                    if fix.find("ul"):
                        continue
                    t = clean(fix.get_text(" ", strip=True))
                    if ("sound effect" in t.lower() or "controller would vibrate" in t.lower() or "not being displayed" in t.lower()):
                        continue
                    if useful_multiplayer_text(t, "bug fixes"):
                        out.append({"game_version":ver,"release_date_us":released,
                                    "section":"Bug Fixes", "candidate_change":t,
                                    "reason":"gameplay-related fix; possible meta confounder",
                                    "analysis_role":review_category(t, "bug fixes"),
                                    "analysis_relevance":"review_before_inclusion", "source_url":url})
    # Remove textual duplicates while retaining distinct source versions.
    dedup = {}
    for row in out:
        dedup[(row["game_version"], row["section"], row["candidate_change"])] = row
    return list(dedup.values())


def release_key(v):
    return tuple(int(x) for x in v.split("."))


def build_catalog(current_html: Path, archive_html: Path | None, output: Path, version_summary: Path | None):
    sources = [("2026_page", NINTENDO_NEW, current_html)]
    if archive_html is not None:
        sources.append(("2022_2025_page", NINTENDO_ARCHIVE, archive_html))
    allv, allc, allr, audit = {}, [], [], {}
    for label, url, path in sources:
        html = path.read_text(encoding="utf-8")
        vv, cc, rr, ignored = parse_nintendo_html(html, url)
        events = extract_context_events(html, url)
        if len(vv) < (6 if label == "2026_page" else 20):
            raise ValueError(f"Too few Nintendo versions found in {path}: {len(vv)}. Verify the HTML source.")
        if len(cc) < (50 if label == "2026_page" else 60):
            raise ValueError(f"Too few weapon change rows in {path}: {len(cc)}. Source may be incomplete.")
        audit[label] = {"file": str(path.name), "version_count":len(vv),
                        "weapon_rows":len(cc),"multiplayer_review_candidates":len(rr),
                        "context_events":len(events),"unparsed_tables":len(ignored),
                        "unparsed_table_header_examples":ignored[:5]}
        for v in vv:
            allv[v["game_version"]] = v
        allc.extend(cc)
        # Prefer the broadly scoped bullet-level events, include distinct parser candidates when nonduplicates.
        raw_reviews = events + [{**x,"analysis_role":review_category(x["candidate_change"], x["section"]),"analysis_relevance":"review_before_inclusion"} for x in rr if not any(y in x["candidate_change"].lower() for y in ("splatnet", "gamechat", "challenge power", "sound effect", "controller would vibrate", "not being displayed")) and not any(y in x["section"].lower() for y in ("splatnet", "gamechat", "challenge"))]
        allr.extend(raw_reviews)
    changes = list({(x["game_version"],x["change_scope"],x["affected_weapon"],x["change_text"]):x for x in allc}.values())
    for x in changes:
        inferred, mechanic = classify_adjustment(x)
        x["effect_label"] = inferred
        x["mechanic"] = mechanic
        x["review_required"] = str(inferred in {"requires_interpretation","mixed"}).lower()
    combo = defaultdict(set)
    for x in changes:
        if x["effect_label"] in ("buff","nerf"):
            combo[(x["game_version"],x["affected_weapon"])].add(x["effect_label"])
    for x in changes:
        kinds = combo[(x["game_version"],x["affected_weapon"])]
        x["weapon_patch_direction"] = "mixed" if len(kinds)>1 else next(iter(kinds)) if kinds else "requires_interpretation"
        if x["weapon_patch_direction"]=="mixed":
            x["review_required"]="true"
    changes.sort(key=lambda x:(release_key(x["game_version"]),x["change_scope"],x["affected_weapon"],x["change_text"]))
    reviews = list({(x["game_version"],x["candidate_change"]):x for x in reversed(allr) if useful_multiplayer_text(x["candidate_change"],x["section"])}.values())
    # The latest 12.0.1 entry is outside the historical update accordions on Nintendo's page.
    if "12.0.1" in allv:
        reviews.append({"game_version":"12.0.1", "release_date_us":allv["12.0.1"]["release_date_us"],
                        "section":"Fixes to Issues with Anarchy Battle (Series)",
                        "candidate_change":"Fixed an issue in Anarchy Battle (Series) where sometimes matchmaking would not complete.",
                        "reason":"matchmaking bug fix, not a documented weapon balance change",
                        "analysis_role":"matchmaking", "analysis_relevance":"potential_matchmaking_confounder", "source_url":NINTENDO_NEW})
    reviews.sort(key=lambda x:(release_key(x["game_version"]),x["section"],x["candidate_change"]))
    if "12.0.1" in allv:
        # Explicitly note that the uploaded 2026 source identifies this as a matchmaking-only fix.
        for v in (allv["12.0.1"],):
            v["classification"]="matchmaking_fix_no_direct_weapon_adjustment"
            v["classification_notes"]="Matchmaking fix in Anarchy Battle (Series); not a weapon balance event"
    versions = sorted(allv.values(),key=lambda x:release_key(x["game_version"]))
    confirmed = {x["game_version"] for x in versions}
    # Build strictly chronological balance *regimes*: maintenance-only software updates
    # inherit their last material regime. Material global events may affect the meta
    # without appearing in a weapon-specific balance table.
    events_by_ver = defaultdict(list)
    for r in reviews:
        events_by_ver[r["game_version"]].append(r)
    periods = {}
    statuses = {}
    official_versions = sorted(allv, key=release_key)
    last_regime = None
    for ver in official_versions:
        info = allv[ver]
        evs = events_by_ver[ver]
        direct = any(c["game_version"] == ver for c in changes)
        systemic = any(e.get("analysis_role") in ("combat_system", "weapon_pool", "battle_rules", "combat_information", "map_environment")
                       and e.get("analysis_relevance") in ("candidate_balance_event", "weapon_availability_confounder")
                       for e in evs)
        if direct:
            last_regime = ver
            statuses[ver] = "direct_weapon_balance_event"
        elif systemic:
            last_regime = ver
            statuses[ver] = "potential_meta_event_review_context"
        elif last_regime is None:
            last_regime = ver
            statuses[ver] = "initial_software_baseline"
        else:
            statuses[ver] = "no_new_documented_balance_regime"
        periods[ver] = last_regime
    eda_rows=[]
    if version_summary and version_summary.exists():
        with version_summary.open(newline="",encoding="utf-8-sig") as f:
            eda_rows=list(csv.DictReader(f))
    observed_by_version = {r["game_version"]:r for r in eda_rows}
    rows=[]
    for ver in sorted(set(official_versions)|set(observed_by_version),key=release_key):
        info = allv.get(ver)
        observed=observed_by_version.get(ver,{})
        if info:
            bp=periods[ver]
            st=statuses[ver]
            dt=info["release_date_us"]
            url=info["source_url"]
        else:
            bp="UNREVIEWED_"+ver
            st="official_release_not_found_in_sources"
            dt=observed.get("official_version_release_date_us","")
            url=""
        rows.append({"game_version":ver,"balance_patch":bp,"release_date_us":dt,
                     "status":st,"record_count":observed.get("record_count","0"),
                     "first_observed_period_utc":observed.get("first_observed_period_utc",""),
                     "last_observed_period_utc":observed.get("last_observed_period_utc",""),
                     "source_url":url})
    timeline=[]
    for mapped in rows:
        v=mapped["game_version"]
        info=allv.get(v)
        ccount=sum(x["game_version"]==v for x in changes)
        rcount=sum(x["game_version"]==v for x in reviews)
        event_type=("official_version_not_found" if not info else
                    "direct_weapon_balance" if ccount else
                    "multiplayer_context_only" if rcount else
                    "no_balance_adjustment_identified")
        timeline.append({"game_version":v,"balance_patch":mapped["balance_patch"],
                         "release_date_us": mapped["release_date_us"],
                         "first_observed_period_utc":mapped["first_observed_period_utc"],
                         "last_observed_period_utc":mapped["last_observed_period_utc"],
                         "record_count":mapped["record_count"],"balance_event":event_type,
                         "weapon_adjustment_rows":ccount,"multiplayer_context_rows":rcount,
                         "status":mapped["status"],"source_url":mapped["source_url"]})
    output.mkdir(parents=True,exist_ok=True)
    save_csv(output/"nintendo_balance_changes.csv", CHANGE_COLUMNS+["mechanic","weapon_patch_direction"],changes)
    save_csv(output/"nintendo_multiplayer_review.csv", REVIEW_COLUMNS+["analysis_role","analysis_relevance"],reviews)
    save_csv(output/"nintendo_patch_versions.csv", VERSION_COLUMNS, versions)
    save_csv(output/"version_to_balance_patch.csv", ["game_version","balance_patch","release_date_us","status","record_count","first_observed_period_utc","last_observed_period_utc","source_url"], rows)
    save_csv(output/"balance_patch_timeline.csv", ["game_version","balance_patch","release_date_us","first_observed_period_utc","last_observed_period_utc","record_count","balance_event","weapon_adjustment_rows","multiplayer_context_rows","status","source_url"],timeline)
    # A SINGLE LONG-FORM MASTER: distinct rows for direct changes and broader
    # multiplayer context. This is the canonical artifact for downstream dashboards.
    import hashlib
    master=[]
    release_to_period={x["game_version"]:x["balance_patch"] for x in rows}
    for x in changes:
        item={"game_version":x["game_version"], "release_date_us":x["release_date_us"],
              "balance_patch":release_to_period.get(x["game_version"],x["game_version"]),
              "event_type":"direct_balance_change", "change_scope":x["change_scope"],
              "affected_weapon":x["affected_weapon"],"change_description":x["change_text"],
              "effect_label":x["effect_label"],"weapon_patch_direction":x["weapon_patch_direction"],
              "mechanic":x["mechanic"],"special_points_before":x["special_points_before"],
              "special_points_after":x["special_points_after"],"requires_review":x["review_required"],
              "source_url":x["source_url"]}
        master.append(item)
    for x in reviews:
        item={"game_version":x["game_version"],"release_date_us":x["release_date_us"],
              "balance_patch":release_to_period.get(x["game_version"],x["game_version"]),
              "event_type":"multiplayer_context", "change_scope":x["section"],
              "affected_weapon":"","change_description":x["candidate_change"],
              "effect_label":"requires_interpretation", "weapon_patch_direction":"",
              "mechanic":x["analysis_role"],"special_points_before":"", "special_points_after":"",
              "requires_review":"true","source_url":x["source_url"]}
        master.append(item)
    master.sort(key=lambda x:(release_key(x["game_version"]),x["event_type"],x["affected_weapon"],x["change_description"]))
    master_cols=["change_id","game_version","release_date_us","balance_patch","event_type","change_scope","affected_weapon","change_description","effect_label","weapon_patch_direction","mechanic","special_points_before","special_points_after","requires_review","source_url"]
    for x in master:
        stable=(x["game_version"],x["event_type"],x["change_scope"],x["affected_weapon"],x["change_description"])
        x["change_id"]=hashlib.sha256("\x1f".join(stable).encode()).hexdigest()[:16]
    save_csv(output/"nintendo_patch_history_master.csv",master_cols,master)
    # Optional ingestion-format crosswalk; do not silently overwrite the root
    # config/version_to_balance_patch.csv used by preexisting Parquet partitions.
    ingest_cols=["game_version","balance_patch","release_date_us","classification","notes","release_notes_url"]
    ingestion=[{"game_version":x["game_version"],"balance_patch":x["balance_patch"],
                "release_date_us":x["release_date_us"],"classification":x["status"],
                "notes":"Observed battle uploads: "+str(x["record_count"]),
                "release_notes_url":x["source_url"]} for x in rows]
    save_csv(output/"ingestion_version_to_balance_patch.csv",ingest_cols,ingestion)
    # A human-readable single-document index. The CSV retains full detailed change statements.
    document=output.parent.parent/"reports"/"nintendo"/"NINTENDO_BALANCE_HISTORY_2022_2026.md"
    document.parent.mkdir(parents=True,exist_ok=True)
    lines=["# Splatoon 3 — Consolidated Nintendo Balance History (2022–2026)","",
           "A combined index of Nintendo's official software updates and the relevant multiplayer balance changes. Detailed changes are in `config/nintendo/nintendo_patch_history_master.csv`.","",
           "## Sources","",f"- Historical: {NINTENDO_ARCHIVE}",f"- Newer: {NINTENDO_NEW}","",
           "## Version coverage","", "| Software version | Release date (US) | Balance regime | Direct adjustment rows | Other multiplayer entries | Status |", "|---|---|---|---:|---:|---|"]
    changecounts=Counter(x["game_version"] for x in changes)
    reviewcounts=Counter(x["game_version"] for x in reviews)
    for v in sorted(rows,key=lambda x:release_key(x["game_version"])):
        ver=v["game_version"]
        lines.append(f"| {ver} | {v['release_date_us'] or 'Unverified'} | {v['balance_patch']} | {changecounts[ver]} | {reviewcounts[ver]} | {v['status']} |")
    lines.extend(["", "## How to interpret the history", "",
        "- **Direct adjustments:** each row refers to a named weapon kit, component, or special gauge change. Multiple rows can belong to one patch.",
        "- **Multiplayer review:** map changes, system-wide combat and matchmaking alterations may influence the meta but are not automatically buffs or nerfs.",
        "- **Balance regime:** maintenance releases can inherit the previous regime. Context-only releases are provisional where gameplay impact needs manual review.",
        "- **Release dates:** Nintendo's US dates; stat.ink two-hour `period` is not an exact match timestamp.",
        "- **Study limits:** community-uploaded battle results may contain repeated matches; patch impacts are observational, not causal.","",
        "## Notable methodological cases", "",
        "- **11.0.1:** Rapid Blaster changes were included unexpectedly and must be counted as a balance intervention.",
        "- **12.0.1:** matchmaking fix only; not a separate direct weapon balance intervention.","",
        "For full intervention-level details, consult the master CSV and the two separate source-specific CSVs."])
    # The Markdown is the single human-readable combined document, not merely an index.
    # Keep only competitive-balance adjustments and selected multiplayer context;
    # unrelated cosmetics, Salmon Run and UI notes remain excluded.
    lines.extend(["", "## Detailed changes, by official update", ""])
    by_changes=defaultdict(list)
    by_reviews=defaultdict(list)
    for x in changes:
        by_changes[x["game_version"]].append(x)
    for x in reviews:
        by_reviews[x["game_version"]].append(x)
    for v in sorted(rows,key=lambda x:release_key(x["game_version"])):
        ver=v["game_version"]
        lines.extend([f"### Version {ver} — {v['release_date_us'] or 'date unverified'}", "",
                      f"Balance regime: **{v['balance_patch']}** · {v['status']}", "",
                      f"Official source: {v['source_url'] or 'Not available'}", ""])
        if by_changes[ver]:
            lines.append("**Documented direct adjustments**")
            lines.append("")
            for entry in by_changes[ver]:
                scope=entry["change_scope"].replace("_"," ")
                direction=entry["effect_label"]
                desc=entry["change_text"].replace("\n"," ")
                lines.append(f"- **{entry['affected_weapon']}** ({scope}; {direction}): {desc}")
            lines.append("")
        if by_reviews[ver]:
            lines.append("**Other potentially meta-relevant multiplayer changes**")
            lines.append("")
            for entry in by_reviews[ver]:
                desc=entry["candidate_change"].replace("\n"," ")
                lines.append(f"- **{entry['analysis_role']}** — {desc}")
            lines.append("")
        if not by_changes[ver] and not by_reviews[ver]:
            lines.extend(["No directly documented competitive balance adjustment or material multiplayer-review event was extracted from this version.",""])
    document.write_text("\n".join(lines)+"\n",encoding="utf-8")
    audit["source_pages"]=[x[0] for x in sources]
    audit["master_event_rows"] = len(master)
    audit["covered_eda_version_count"] = len(set(observed_by_version)&set(allv))
    audit["eda_version_count"] = len(observed_by_version)
    audit["unverified_eda_versions"] = sorted(set(observed_by_version)-set(allv),key=release_key)
    audit["complete_historical_source_supplied"] = archive_html is not None
    audit["total_versions_in_nintendo_html"] = len(versions)
    audit["weapon_adjustment_rows"] = len(changes)
    audit["multiplayer_context_rows"] = len(reviews)
    audit["historical_versions_not_verified_from_supplied_HTML"] = sum(x["status"]=="official_release_not_found_in_sources" for x in rows)
    audit["caution"] = "No claims of causal patch effects; volunteer battle uploads. Values not grouped when historical Nintendo notes are unavailable. Manual review required for direction hints and contextual events."
    (output/"nintendo_extraction_audit.json").write_text(json.dumps(audit,indent=2),encoding="utf-8")
    print(f"Nintendo source versions: {len(versions)}; weapon-change rows: {len(changes)}; contextual multiplayer events: {len(reviews)}")
    print(f"Crosswalk rows: {len(rows)}; older history supplied: {archive_html is not None}")
    print(f"Output: {output.resolve()}")



def download_page(url: str, path: Path, refresh: bool = False) -> Path:
    """Fetch Nintendo's official HTML once; subsequent runs reuse local cache.

    Cache goes under data/nintendo, ignored by Git. The cached HTML is not
    considered an analysis deliverable or a separate source of truth.
    """
    if path.is_file() and path.stat().st_size > 20000 and not refresh:
        return path
    import urllib.request
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0 Safari/537.36", "Accept":"text/html,application/xhtml+xml"})
    try:
        with urllib.request.urlopen(req,timeout=60) as response:
            content=response.read()
    except Exception as exc:
        raise RuntimeError(f"Cannot download Nintendo source {url}. If blocked, save the webpage as HTML and pass --historical-html or --current-html. Details: {exc}") from exc
    if len(content) < 20000 or b"Splatoon 3" not in content or b"Ver" not in content:
        raise RuntimeError(f"Nintendo response doesn't contain complete patch notes ({len(content)} bytes): {url}")
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(content)
    print(f"Cached official source at {path}")
    return path


def main():
    ap=argparse.ArgumentParser(description="Build complete Nintendo 2022–2026 master and all patch CSVs")
    ap.add_argument("--current-html",type=Path,default=Path("data/nintendo/nintendo_current_2026.html"))
    ap.add_argument("--historical-html",type=Path,default=Path("data/nintendo/nintendo_history_2022_2025.html"))
    ap.add_argument("--version-summary",type=Path,default=Path("data/processed/reports/version_summary.csv"))
    ap.add_argument("--output",type=Path,default=Path("config/nintendo"))
    ap.add_argument("--refresh",action="store_true",help="Redownload and replace cached HTML")
    ap.add_argument("--fetch-history",action="store_true",help="Compatibility with previous command; now the default")
    a=ap.parse_args()
    if not a.version_summary.is_file():
        raise FileNotFoundError(
            f"Missing {a.version_summary}: the full version_summary.csv from the 5.89-million-record EDA is required for record-count and coverage verification."
        )
    current=download_page(NINTENDO_NEW,a.current_html,refresh=a.refresh)
    old=download_page(NINTENDO_ARCHIVE,a.historical_html,refresh=a.refresh)
    # Build in a private staging directory so an incomplete download or parse
    # NEVER overwrites your working 2026 catalog.
    import tempfile, shutil
    repo_root=Path.cwd()
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nintendo_merge_",dir=repo_root) as tmp:
        stage_root=Path(tmp)
        stage_output=stage_root/"config"/"nintendo"
        build_catalog(current,old,stage_output,a.version_summary)
        audit=json.loads((stage_output/"nintendo_extraction_audit.json").read_text())
        if audit["covered_eda_version_count"] < audit["eda_version_count"]:
            raise RuntimeError(f"Nintendo history missing observed versions: {audit['unverified_eda_versions']}. Existing CSV files were NOT changed.")
        if audit["total_versions_in_nintendo_html"] < 40:
            raise RuntimeError("Unexpectedly few official versions found; existing CSVs were NOT changed.")
        if audit["weapon_adjustment_rows"] < 250:
            raise RuntimeError("Suspiciously few lifetime weapon changes; existing CSVs were NOT changed.")
        a.output.mkdir(parents=True,exist_ok=True)
        for path in stage_output.iterdir():
            shutil.copy2(path,a.output/path.name)
        doc_source=stage_root/"reports"/"nintendo"/"NINTENDO_BALANCE_HISTORY_2022_2026.md"
        doc_dest=repo_root/"reports"/"nintendo"/doc_source.name
        doc_dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(doc_source,doc_dest)
    print("All full merged CSV files and readable Markdown history created.")
    print("Official versions:",audit["total_versions_in_nintendo_html"],
          "direct adjustment rows:", audit["weapon_adjustment_rows"],
          "other multiplayer entries:",audit["multiplayer_context_rows"])
    print("Source coverage:",audit["covered_eda_version_count"],"/",audit["eda_version_count"],"stat.ink versions")
    print("Full merged catalog and readable Markdown history created.")


if __name__=="__main__":
    main()
