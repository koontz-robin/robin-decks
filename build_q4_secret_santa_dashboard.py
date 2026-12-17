#!/usr/bin/env python3
"""Build and publish the 2026 Q4 Secret Santa sales contest dashboard."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import date, datetime, time, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from refresh_monday_team_activity_dashboard import (
    get_team_members,
    normalize_name,
    sf_auth,
    sf_query,
)

WORKSPACE = Path(os.environ.get("ROBIN_WORKSPACE", "/home/openclaw/.openclaw/workspace"))
HTML_FILE = WORKSPACE / "q4-secret-santa-contest.html"
DATA_FILE = WORKSPACE / "q4_secret_santa_contest.json"
LIBRARY_FILE = WORKSPACE / "DECKS-LIBRARY.md"
ET = ZoneInfo("America/New_York")
CONTEST_START = date(2026, 10, 1)
CONTEST_END = date(2026, 12, 17)
SOLUTION_ENGINEERS = {"Tony Mehner", "Michael Young"}
EXCLUDED_PEOPLE = {"Abbey McIntosh", "Ptah Robinson", "Daniel Taiwo", "Justin Lee", "Joseph Abarno"}
# Contest-approved standard-user totals. These override Salesforce quantities
# because renewals are not consistently represented by the new-deal field.
MANUAL_STANDARD_USER_TOTALS = {
    "Ingrid Beard": 42,
    "Justin Lee": 5,
    "Katerra Stephenson Greenwood": 22,
}
# Contest-approved channel-sourced bookings total. Salesforce's Channel
# Coverage field currently captures only part of Jake's eligible bookings.
MANUAL_CHANNEL_MRR = 1250.0
# Contest-approved bonuses. Quota Pirates received +3 on Dec. 7, Dec. 14,
# and Dec. 17. Sweater Bonus recipients received +1 on Dec. 17. Persist these
# so future Salesforce refreshes retain every award.
MANUAL_BONUS_POINTS = {
    "Andy Whisenant": 10,
    "Jaylin Bender": 9,
    "Blake Boatright": 9,
    "Miguel Ocampo": 9,
    "Petrit Xhigoli": 9,
    "Jake Borah": 1,
    "Jamie Butler": 1,
    "Patrick Davies": 1,
    "Ingrid Beard": 1,
    "Connor Flynn": 1,
}


def iso_utc(d: date) -> str:
    return datetime.combine(d, time.min, ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def money(v):
    return f"${float(v or 0):,.0f}"


def build_payload():
    now_et = datetime.now(ET)
    through = min(now_et.date(), CONTEST_END)
    end_exclusive = min(now_et.date() + __import__("datetime").timedelta(days=1), CONTEST_END + __import__("datetime").timedelta(days=1))
    base, headers = sf_auth()
    roster = get_team_members(base, headers)
    roster = {name: role for name, role in roster.items() if name not in EXCLUDED_PEOPLE}
    # Solutions Engineers are excluded from this contest dashboard.
    roster = {name: role for name, role in roster.items() if role != "SE" and name not in SOLUTION_ENGINEERS}
    roster["Petrit Xhigoli"] = "AE"
    roster["Jake Mitchell"] = "Channel"
    people = {
        name: {
            "name": name, "role": role, "standard_seats": 0, "classic_mrr": 0.0,
            "sourced_standard_users": 0, "sourced_classic_mrr": 0.0,
            "influenced_standard_users": 0, "influenced_classic_mrr": 0.0,
            "referrals_received": 0, "channel_mrr": 0.0,
            "closed_won": 0, "closed_mrr": 0.0,
            "sdr_discoveries": 0, "sdr_wins": 0, "demos_covered": 0, "calls": 0,
            "contract_enddate_updates": 0,
        }
        for name, role in roster.items()
    }

    wins = sf_query(base, headers, f"""
        SELECT Id, Name, Amount, CloseDate, Owner.Name, SDR_Influence__c, Account.Name,
               Product_Type__c, New_Deal_Quantity__c, Rev_io_Influence__r.Name,
               Channel_Coverage__c
        FROM Opportunity
        WHERE IsDeleted = false
          AND StageName = 'Closed Won'
          AND CloseDate >= {CONTEST_START.isoformat()}
          AND CloseDate < {end_exclusive.isoformat()}
    """)
    for opp in wins:
        owner = normalize_name((opp.get("Owner") or {}).get("Name"))
        amount = max(0.0, float(opp.get("Amount") or 0))
        # Jake receives channel influence credit from Salesforce's Channel
        # Influence field, not from Marketing Source.
        if (opp.get("Channel_Coverage__c") or "").strip():
            people["Jake Mitchell"]["channel_mrr"] += amount
        if owner in people:
            people[owner]["closed_won"] += 1
            people[owner]["closed_mrr"] += amount
            if opp.get("Product_Type__c") == "PSA 2.0":
                people[owner]["standard_seats"] += int(opp.get("New_Deal_Quantity__c") or 0)
            # Opportunity Amount is monthly recurring revenue for contest scoring.
            people[owner]["classic_mrr"] += amount
        influencer = normalize_name((opp.get("Rev_io_Influence__r") or {}).get("Name"))
        if influencer in people and people[influencer]["role"] == "SE":
            if opp.get("Product_Type__c") == "PSA 2.0":
                people[influencer]["influenced_standard_users"] += int(opp.get("New_Deal_Quantity__c") or 0)
            people[influencer]["influenced_classic_mrr"] += amount
        sdr = normalize_name(opp.get("SDR_Influence__c"))
        if sdr in people and people[sdr]["role"] == "SDR":
            people[sdr]["sdr_wins"] += 1
            if opp.get("Product_Type__c") == "PSA 2.0":
                people[sdr]["sourced_standard_users"] += int(opp.get("New_Deal_Quantity__c") or 0)
            if opp.get("Product_Type__c") in ("Billing", "Billing Add-on", "Odin", "New Rev.io Add-on"):
                people[sdr]["sourced_classic_mrr"] += amount

    discoveries = sf_query(base, headers, f"""
        SELECT Id, ActivityDate, SDR_Influence__c
        FROM Event
        WHERE IsDeleted = false
          AND ActivityDate >= {CONTEST_START.isoformat()}
          AND ActivityDate < {end_exclusive.isoformat()}
          AND Type = '1-Discovery Call'
          AND Appointment_Status__c = 'Completed'
          AND SDR_Influence__c != null
          AND SDR_Influence__c != 'None'
    """)
    for event in discoveries:
        sdr = normalize_name(event.get("SDR_Influence__c"))
        if sdr in people and people[sdr]["role"] == "SDR":
            people[sdr]["sdr_discoveries"] += 1

    contract_updates = sf_query(base, headers, f"""
        SELECT AccountId, CreatedBy.Name
        FROM AccountHistory
        WHERE Field = 'Competitor_Contract_End_Date__c'
          AND CreatedDate >= {iso_utc(CONTEST_START)}
          AND CreatedDate < {iso_utc(end_exclusive)}
        ORDER BY CreatedDate DESC
    """)
    # Score unique accounts per updater; repeat edits to the same account do not
    # create additional contest credit.
    updated_accounts_by_person = {}
    for update in contract_updates:
        updater = normalize_name((update.get("CreatedBy") or {}).get("Name"))
        account_id = update.get("AccountId")
        if updater in people and account_id:
            updated_accounts_by_person.setdefault(updater, set()).add(account_id)
    for updater, account_ids in updated_accounts_by_person.items():
        people[updater]["contract_enddate_updates"] = len(account_ids)

    referrals = sf_query(base, headers, f"""
        SELECT Id
        FROM Event
        WHERE IsDeleted = false
          AND ActivityDate >= {CONTEST_START.isoformat()}
          AND ActivityDate < {end_exclusive.isoformat()}
          AND Type = 'Referral Received'
          AND Owner.Name = 'Jake Mitchell'
    """)
    people["Jake Mitchell"]["referrals_received"] = len(referrals)

    demos = sf_query(base, headers, f"""
        SELECT Id, Owner.Name
        FROM Event
        WHERE IsDeleted = false
          AND ActivityDate >= {CONTEST_START.isoformat()}
          AND ActivityDate < {end_exclusive.isoformat()}
          AND Type = '2-Initial DEMO'
          AND Appointment_Status__c = 'Completed'
    """)
    for event in demos:
        owner = normalize_name((event.get("Owner") or {}).get("Name"))
        if owner in people and people[owner]["role"] == "SE":
            people[owner]["demos_covered"] += 1

    calls = sf_query(base, headers, f"""
        SELECT Owner.Name, COUNT(Id) total
        FROM Task
        WHERE IsDeleted = false
          AND CreatedDate >= {iso_utc(CONTEST_START)}
          AND CreatedDate < {iso_utc(end_exclusive)}
          AND Type = 'Call'
        GROUP BY Owner.Name
    """)
    for row in calls:
        owner = normalize_name(row.get("Name") or row.get("Owner.Name"))
        # Salesforce aggregate relationship fields can be flattened or nested.
        if not owner:
            owner = normalize_name((row.get("Owner") or {}).get("Name"))
        if owner in people:
            people[owner]["calls"] = int(row.get("total") or 0)

    for name, standard_users in MANUAL_STANDARD_USER_TOTALS.items():
        if name in people:
            people[name]["standard_seats"] = standard_users

    people["Jake Mitchell"]["channel_mrr"] = MANUAL_CHANNEL_MRR

    for p in people.values():
        if p["role"] == "SDR":
            p["scoring_users"] = p["sourced_standard_users"]
            # SDR points come from completed sourced discovery calls.
            p["scoring_mrr"] = 0.0
            p["points_discoveries"] = p["sdr_discoveries"] // 3
            p["points_demos"] = 0
        elif p["role"] == "SE":
            p["scoring_users"] = p["influenced_standard_users"]
            p["scoring_mrr"] = p["influenced_classic_mrr"]
            p["points_discoveries"] = 0
            p["points_demos"] = p["demos_covered"] // 5
        elif p["role"] == "Channel":
            p["scoring_users"] = 0
            p["scoring_mrr"] = p["channel_mrr"]
            p["points_discoveries"] = 0
            p["points_demos"] = 0
        else:
            p["scoring_users"] = p["standard_seats"]
            p["scoring_mrr"] = p["classic_mrr"]
            p["points_discoveries"] = 0
            p["points_demos"] = 0
        # Standard users remain visible as a tracked contest metric but no longer
        # contribute points.
        p["points_users"] = 0
        if p["name"] == "Jamie Butler":
            mrr_point_rate = 200
        elif p["role"] in {"SE", "Channel"}:
            mrr_point_rate = 250
        else:
            mrr_point_rate = 100
        p["points_classic_mrr"] = int(p["scoring_mrr"] // mrr_point_rate)
        p["points_referrals"] = p["referrals_received"] if p["role"] == "Channel" else 0
        p["points_contract_updates"] = p["contract_enddate_updates"] // 5
        p["points_bonus"] = MANUAL_BONUS_POINTS.get(p["name"], 0)
        p["points"] = p["points_discoveries"] + p["points_demos"] + p["points_classic_mrr"] + p["points_referrals"] + p["points_contract_updates"] + p["points_bonus"]

    standings = sorted(people.values(), key=lambda p: (-p["points"], -p["classic_mrr"], -p["standard_seats"], p["name"]))
    last_points = None
    rank = 0
    for idx, p in enumerate(standings, 1):
        if p["points"] != last_points:
            rank = idx
            last_points = p["points"]
        p["rank"] = rank

    # Lowest score picks first; deterministic alphabetical tie-break for equal scores.
    pick_order = sorted(standings, key=lambda p: (p["points"], p["classic_mrr"], p["standard_seats"], p["name"]))
    for pick, p in enumerate(pick_order, 1):
        p["pick_order"] = pick

    total_days = (CONTEST_END - CONTEST_START).days + 1
    elapsed_days = max(0, min(total_days, (through - CONTEST_START).days + 1))
    return {
        "generated_at_et": now_et.strftime("%b %-d, %Y %-I:%M %p ET"),
        "contest": {
            "start": CONTEST_START.isoformat(), "end": CONTEST_END.isoformat(),
            "through": through.isoformat(), "elapsed_days": elapsed_days,
            "total_days": total_days, "percent_complete": round(elapsed_days / total_days * 100, 1),
        },
        "standings": standings,
        "pick_order": [p["name"] for p in pick_order],
        "totals": {
            "points": sum(p["points"] for p in standings),
            "standard_seats": sum(p["standard_seats"] for p in standings),
            "classic_mrr": sum(p["classic_mrr"] for p in standings),
            "closed_won": sum(p["closed_won"] for p in standings),
            "mrr": sum(p["closed_mrr"] for p in standings),
            "discoveries": sum(p["sdr_discoveries"] for p in standings),
            "sdr_wins": sum(p["sdr_wins"] for p in standings),
            "calls": sum(p["calls"] for p in standings),
        },
        "rules": [
            {"label": "AEs & CSAs: MRR sold", "points": "1 pt per full $100"},
            {"label": "Strategic AE Jamie Butler: MRR sold", "points": "1 pt per full $200"},
            {"label": "SDR discovery calls influenced", "points": "1 pt per 3 calls"},
            {"label": "Jake Mitchell: referral received", "points": "1 pt each"},
            {"label": "Competitor contract-end-date accounts updated in Q4", "points": "1 pt per 5 unique accounts"},
            {"label": "Jake Mitchell: Channel Influence MRR", "points": "1 pt per full $250"},
            {"label": "Quota Pirates team bonuses · awarded Dec. 7, Dec. 14, and Dec. 17", "points": "+9 pts each"},
            {"label": "Sweater Bonus · awarded Dec. 17", "points": "+1 pt each"},
        ],
    }


def build_html(payload):
    standings = payload["standings"]
    totals = payload["totals"]
    contest = payload["contest"]
    leader_points = standings[0]["points"] if standings else 0
    podium = "".join(
        f'<div class="podium p{i}"><div class="medal">{["🥇","🥈","🥉"][i-1]}</div><div class="podium-name">{escape(p["name"])}</div><div class="podium-role">{escape(p["role"])}</div><div class="podium-points">{p["points"]} pts</div><div class="pick">Picks #{p["pick_order"]}</div></div>'
        for i, p in enumerate(standings[:3], 1)
    )
    rows = []
    for p in standings:
        gap = leader_points - p["points"]
        rows.append(f'''<tr>
          <td class="rank">#{p['rank']}</td>
          <td><strong>{escape(p['name'])}</strong><small>{'Solutions Engineer' if p['role'] == 'SE' else escape(p['role'])}</small></td>
          <td class="points">{p['points']}<small>{f"includes +{p['points_bonus']} bonus" if p['points_bonus'] else ""}</small></td>
          <td>{p['sdr_discoveries'] if p['role'] == 'SDR' else '—'}<small>{p['points_discoveries']} pts</small></td>
          <td>{p['referrals_received'] if p['role'] == 'Channel' else '—'}<small>{p['points_referrals']} pts</small></td>
          <td>{p['contract_enddate_updates']}<small>{p['points_contract_updates']} pts</small></td>
          <td>{money(p['scoring_mrr'])}<small>{p['points_classic_mrr']} pts</small></td>
          <td class="pick-number">#{p['pick_order']}</td>
          <td>{'Leader' if gap == 0 else f'{gap} pts back'}</td>
        </tr>''')
    rule_cards = "".join(f'<div class="rule"><span>🎁</span><strong>{escape(r["points"])}</strong><small>{escape(r["label"])}</small></div>' for r in payload["rules"])
    pick_list = "".join(f'<li><span>{i}</span>{escape(name)}</li>' for i, name in enumerate(payload["pick_order"], 1))
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Q4 Secret Santa Contest</title>
<style>
:root{{--pine:#062f26;--pine2:#0a4938;--red:#c62828;--red2:#8f151b;--gold:#f4cf73;--cream:#fff9e9;--ink:#16372f;--snow:#f7fbff;--muted:#6d7d76}}*{{box-sizing:border-box}}body{{margin:0;font-family:Inter,Segoe UI,system-ui,sans-serif;background:radial-gradient(circle at 15% 5%,rgba(255,255,255,.16),transparent 24%),linear-gradient(145deg,#041e19,#083f31 55%,#5b1118);color:var(--cream);min-height:100vh}}body:before{{content:'❄   ·   ❅      ·   ❄   ·      ❅   ·   ❄      ·   ❅';position:fixed;inset:0;font-size:34px;line-height:110px;word-spacing:44px;color:rgba(255,255,255,.12);pointer-events:none;transform:rotate(-8deg) scale(1.2)}}.wrap{{position:relative;z-index:1;max-width:1580px;margin:auto;padding:22px}}.hero{{position:relative;overflow:hidden;background:linear-gradient(130deg,rgba(6,47,38,.96),rgba(10,73,56,.9));border:1px solid rgba(244,207,115,.45);border-radius:26px;padding:28px 30px;box-shadow:0 28px 80px rgba(0,0,0,.35)}}.lights{{position:absolute;left:0;right:0;top:0;height:16px;background:repeating-linear-gradient(90deg,#e43131 0 14px,#f4cf73 14px 28px,#fff 28px 42px,#2db56f 42px 56px);box-shadow:0 0 24px rgba(244,207,115,.7)}}.brand-row{{display:flex;align-items:center;justify-content:space-between;gap:20px;margin:4px 0 12px}}.brand-logo{{width:min(230px,48vw);filter:drop-shadow(0 0 14px rgba(255,255,255,.55))}}.santa-train{{font-size:28px;letter-spacing:8px;animation:bob 1.5s ease-in-out infinite}}.eyebrow{{color:var(--gold);font-size:11px;font-weight:800;letter-spacing:.22em;text-transform:uppercase}}h1{{font-family:Georgia,serif;font-size:clamp(42px,6vw,78px);line-height:.95;margin:13px 0 10px;font-weight:500}}h1 em{{color:var(--gold)}}.sub{{max-width:850px;color:#dce9e4;font-size:15px;line-height:1.55}}.progress-wrap{{margin-top:20px;display:flex;align-items:center;gap:14px}}.track{{height:10px;flex:1;max-width:650px;background:rgba(255,255,255,.12);border-radius:99px;overflow:hidden}}.bar{{height:100%;width:{contest['percent_complete']}%;background:linear-gradient(90deg,#dc3038,var(--gold));border-radius:99px}}.progress-label{{font-size:12px;color:#dce9e4}}.stats{{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:14px 0}}.stat,.panel{{background:rgba(255,249,233,.97);color:var(--ink);border-radius:17px;border:1px solid rgba(244,207,115,.52);box-shadow:0 18px 50px rgba(0,0,0,.2)}}.stat{{padding:15px}}.stat strong{{font-size:25px;display:block}}.stat small{{color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.12em;font-weight:800}}.rules{{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:14px 0}}.rule{{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.16);border-radius:15px;padding:13px;min-height:92px}}.rule span{{font-size:20px;float:right}}.rule strong,.rule small{{display:block}}.rule strong{{color:var(--gold);font-size:17px;margin-bottom:6px}}.rule small{{color:#e4eee9;line-height:1.3}}.podiums{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:14px 0}}.podium{{text-align:center;border-radius:18px;padding:17px;background:linear-gradient(145deg,rgba(255,249,233,.98),rgba(244,207,115,.88));color:var(--ink);border:2px solid var(--gold)}}.p1{{transform:translateY(-4px);box-shadow:0 0 35px rgba(244,207,115,.32)}}.medal{{font-size:30px}}.podium-name{{font-weight:900;font-size:18px}}.podium-role{{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.12em}}.podium-points{{font-size:27px;font-weight:900;color:var(--red)}}.pick{{font-size:11px;font-weight:800;color:var(--pine2)}}.grid{{display:grid;grid-template-columns:minmax(0,4fr) minmax(250px,1fr);gap:14px}}.panel{{overflow:hidden}}.panel-head{{padding:15px 17px;background:linear-gradient(90deg,#f6ecd0,#fff9e9);border-bottom:1px solid #e6dcc4}}h2{{margin:0;font-family:Georgia,serif;font-size:22px}}.panel-note{{font-size:11px;color:var(--muted);margin-top:4px}}.table-wrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;min-width:1120px}}th{{font-size:9px;letter-spacing:.09em;text-transform:uppercase;text-align:left;color:#6d7d76;background:#f5f0e3;padding:10px}}td{{padding:11px 10px;border-top:1px solid #eee7d8;font-size:13px}}td strong,td small{{display:block}}td small{{font-size:10px;color:var(--muted);margin-top:2px}}.rank,.points,.pick-number{{font-weight:900}}.points{{font-size:20px;color:var(--red)}}.pick-number{{font-size:17px;color:var(--pine2)}}ol{{list-style:none;margin:0;padding:10px 16px 18px}}li{{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px dashed #ddd3bc;font-weight:700;font-size:13px}}li span{{width:25px;height:25px;border-radius:50%;display:grid;place-items:center;background:var(--red);color:white;font-size:11px}}.hero:after{{content:'🎄  🎁  🦌  🎅  🦌  🎁  🎄';position:absolute;right:22px;bottom:16px;font-size:24px;letter-spacing:5px;opacity:.9}}h1{{text-shadow:0 0 14px rgba(255,255,255,.25),0 4px 0 rgba(143,21,27,.8)}}.panel,.stat{{outline:3px solid rgba(220,48,56,.16)}}.rule:nth-child(odd){{background:linear-gradient(135deg,rgba(198,40,40,.7),rgba(6,47,38,.85))}}.rule:nth-child(even){{background:linear-gradient(135deg,rgba(6,47,38,.85),rgba(198,40,40,.7))}}@keyframes bob{{0%,100%{{transform:translateY(0) rotate(-2deg)}}50%{{transform:translateY(-7px) rotate(2deg)}}}}@keyframes twinkle{{0%,100%{{filter:brightness(1)}}50%{{filter:brightness(1.8) drop-shadow(0 0 8px #fff)}}}}.lights{{animation:twinkle 1.2s steps(2) infinite}}.footer{{text-align:center;color:#d9e8e2;font-size:10px;letter-spacing:.1em;padding:18px}}@media(max-width:1050px){{.stats,.rules{{grid-template-columns:repeat(2,1fr)}}.grid{{grid-template-columns:1fr}}}}@media(max-width:650px){{.wrap{{padding:10px}}.hero{{padding:24px 18px}}.podiums{{grid-template-columns:1fr}}.p1{{transform:none}}}}
</style></head><body><main class="wrap"><section class="hero"><div class="lights"></div><div class="brand-row"><img class="brand-logo" src="revio-logo-white.png" alt="Rev.io"><div class="santa-train">🎅🛷🦌</div></div><div class="eyebrow">Rev.io Sales · Q4 2026 · North Pole Division</div><h1>Secret Santa <em>Showdown</em> 🎄</h1><div class="sub">Earn points from October 1 through December 17. The twist: the leaderboard runs opposite the gift table—<strong>last place picks first, and the leader picks last.</strong></div><div class="progress-wrap"><div class="track"><div class="bar"></div></div><div class="progress-label">{contest['percent_complete']:.0f}% complete · Through {escape(contest['through'])}</div></div></section>
<section class="stats"><div class="stat"><strong>{totals['points']:,}</strong><small>Total points</small></div><div class="stat"><strong>{totals['standard_seats']:,}</strong><small>New Rev.io standard seats sold or renewed</small></div><div class="stat"><strong>{money(totals['classic_mrr'])}</strong><small>Classic Rev.io or Payments MRR sold</small></div></section>
<section class="rules">{rule_cards}</section><section class="podiums">{podium}</section>
<section class="grid"><div class="panel"><div class="panel-head"><h2>Leaderboard</h2><div class="panel-note">AEs/CSAs earn on MRR sold, SDRs on completed influenced discoveries, everyone earns on contract-date coverage, and Jake earns on referrals and channel-influenced MRR.</div></div><div class="table-wrap"><table><thead><tr><th>Rank</th><th>Teammate</th><th>Points</th><th>SDR Discovery Calls Influenced</th><th>Referrals Received</th><th>Contract End-Date Accounts Updated</th><th>Eligible MRR</th><th>Pick</th><th>Gap</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></div><aside class="panel"><div class="panel-head"><h2>🎁 Gift Pick Order</h2><div class="panel-note">Least points draws first; most points draws last. Equal-score ties are ordered alphabetically.</div></div><ol>{pick_list}</ol></aside></section>
<div class="footer">🎄 ❄️ 🎁 SALESFORCE LIVE DATA · GENERATED {escape(payload['generated_at_et'])} · CONTEST ENDS DECEMBER 17, 2026 🎁 ❄️ 🎄</div></main></body></html>'''


def update_library():
    row = "| Q4 Secret Santa Contest | q4-secret-santa-contest.html | https://koontz-robin.github.io/robin-decks/q4-secret-santa-contest.html | On demand |"
    text = LIBRARY_FILE.read_text(encoding="utf-8")
    if "q4-secret-santa-contest.html" not in text:
        text = text.rstrip() + "\n" + row + "\n"
        LIBRARY_FILE.write_text(text, encoding="utf-8")


def publish(paths):
    tmp_parent = Path(tempfile.mkdtemp(prefix="secret-santa-publish."))
    repo = tmp_parent / "repo"
    env = os.environ.copy()
    env["GIT_SSH_COMMAND"] = "ssh -i /home/openclaw/.openclaw/ssh/id_ed25519 -o StrictHostKeyChecking=no"
    try:
        subprocess.run(["git", "clone", "git@github.com:koontz-robin/robin-decks.git", str(repo)], check=True, env=env)
        subprocess.run(["git", "config", "user.name", "Robin"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "robin.bot@rev.io"], cwd=repo, check=True)
        for path in paths:
            shutil.copy2(path, repo / path.name)
        subprocess.run(["git", "add", *[p.name for p in paths]], cwd=repo, check=True)
        changed = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode != 0
        if changed:
            subprocess.run(["git", "commit", "-m", "Add Q4 Secret Santa contest dashboard"], cwd=repo, check=True)
            subprocess.run(["git", "push", "origin", "master"], cwd=repo, check=True, env=env)
    finally:
        shutil.rmtree(tmp_parent, ignore_errors=True)


def main():
    payload = build_payload()
    DATA_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    HTML_FILE.write_text(build_html(payload), encoding="utf-8")
    update_library()
    if os.environ.get("NO_PUBLISH") != "1":
        publish([HTML_FILE, DATA_FILE, LIBRARY_FILE, Path(__file__).resolve(), WORKSPACE / "revio-logo-white.png"])
    print(f"Built {HTML_FILE}")
    print(f"URL: https://koontz-robin.github.io/robin-decks/{HTML_FILE.name}")


if __name__ == "__main__":
    main()
