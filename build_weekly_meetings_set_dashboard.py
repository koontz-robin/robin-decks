#!/usr/bin/env python3
"""Build weekly meetings-set dashboard for Quota Pirates and Sales Team Six."""
from __future__ import annotations
import json
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
from refresh_monday_team_activity_dashboard import sf_auth, sf_query

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'weekly-meetings-set-dashboard.html'
DATA=ROOT/'weekly_meetings_set_dashboard.json'
SF='https://rev-io.my.salesforce.com'
ET=ZoneInfo('America/New_York')
TEAMS={
 'Quota Pirates':['Joe Abarno','Andy Whisenant','Jaylin Bender','Miguel Ocampo','Ptah Robinson','Pete Xhigoli','Blake Boatright'],
 'Sales Team Six':['Connor Flynn','Jamie Butler','Patrick Davies','Jake Borah','Max Coopman','Daniel Taiwo','Harrison Crenshaw'],
}
ALIASES={'Joseph Abarno':'Joe Abarno','Andrew Whisenant':'Andy Whisenant','Harrison Crewnshaw':'Harrison Crenshaw'}
TEAM_BY_REP={ALIASES.get(n,n):t for t,ns in TEAMS.items() for n in ns}

def nrm(n): return ALIASES.get((n or '').strip(),(n or '').strip())
def utc(dt): return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
def txt(v): return '' if v is None else str(v).strip()
def strip_attrs(v):
 if isinstance(v,dict): return {k:strip_attrs(x) for k,x in v.items() if k!='attributes'}
 if isinstance(v,list): return [strip_attrs(x) for x in v]
 return v

def build():
 now=datetime.now(ET); monday=(now-timedelta(days=now.weekday())).date()
 periods={'this_week':(monday,monday+timedelta(days=7)),'last_week':(monday-timedelta(days=7),monday)}
 qstart=datetime.combine(periods['last_week'][0],time.min,ET); qend=datetime.combine(periods['this_week'][1],time.min,ET)
 base,h=sf_auth()
 tasks=sf_query(base,h,f"""SELECT Id, Subject, Description, Task_Notes__c, ActivityDate, CreatedDate,
 Owner.Name, CreatedBy.Name, WhoId, Who.Name, WhatId, What.Name, AccountId,
 Account.Name, Account.Industry, Account.NumberOfEmployees, Account.PSA_Platform__c
 FROM Task WHERE IsDeleted=false AND CreatedDate >= {utc(qstart)} AND CreatedDate < {utc(qend)}
 AND Subject LIKE '%Discovery Meeting%' ORDER BY CreatedDate DESC""")
 # Keep genuine meeting-set tasks and credit the Task owner (the setter), never Event owner.
 tasks=[x for x in tasks if 'set' in txt(x.get('Subject')).lower() and 'cancel' not in txt(x.get('Subject')).lower() and nrm((x.get('Owner') or {}).get('Name')) in TEAM_BY_REP]
 contact_ids={x.get('WhoId') for x in tasks if txt(x.get('WhoId')).startswith('003')}
 contacts={}
 if contact_ids:
  ids=", ".join("'"+x+"'" for x in contact_ids)
  for c in sf_query(base,h,f"""SELECT Id, Name, Email, Title, AccountId, Outreach_Stage__c,
   Outreach_Actively_Being_Sequenced__c, Outreach_Current_Sequence_Name__c,
   Outreach_Current_Sequence_Status__c, Outreach_Date_Added_to_Sequence__c,
   Description, pi__notes__c FROM Contact WHERE Id IN ({ids})"""):
   contacts[c['Id']]=c
 account_ids={x.get('AccountId') for x in tasks if x.get('AccountId')}
 opps=defaultdict(list); histories=defaultdict(list)
 if account_ids:
  ids=", ".join("'"+x+"'" for x in account_ids)
  for o in sf_query(base,h,f"""SELECT Id, Name, AccountId, Amount, Type, Product_Type__c, StageName, CreatedDate
   FROM Opportunity WHERE IsDeleted=false AND AccountId IN ({ids}) ORDER BY CreatedDate DESC"""):
   opps[o['AccountId']].append(o)
  for a in sf_query(base,h,f"""SELECT Id, AccountId, Field, OldValue, NewValue, CreatedDate, CreatedBy.Name
   FROM AccountHistory WHERE AccountId IN ({ids}) AND CreatedDate >= {utc(qstart)} AND CreatedDate < {utc(qend)} ORDER BY CreatedDate DESC"""):
   histories[a['AccountId']].append(a)
 result={'generated_at_et':now.isoformat(),'teams':TEAMS,'periods':{}}
 for pk,(start,end) in periods.items():
  rows=[]
  for x in tasks:
   created=datetime.fromisoformat(x['CreatedDate'].replace('Z','+00:00')).astimezone(ET)
   if not (start <= created.date() < end): continue
   setter=nrm((x.get('Owner') or {}).get('Name')); acct=x.get('Account') or {}; aid=x.get('AccountId') or ''
   c=contacts.get(x.get('WhoId'),{})
   employees=acct.get('NumberOfEmployees')
   qualifying=[]
   for o in opps.get(aid,[]):
    product=(txt(o.get('Product_Type__c'))+' '+txt(o.get('Type'))).lower()
    if float(o.get('Amount') or 0)>=1000 and ('psa' in product or 'new opportunity' in product or 'new rev.io' in txt(o.get('Name')).lower()): qualifying.append(o)
   icp=(employees is not None and employees>=10 and bool(qualifying))
   outreach=bool(c.get('Outreach_Stage__c') or c.get('Outreach_Date_Added_to_Sequence__c') or c.get('Outreach_Current_Sequence_Name__c'))
   # Show Account changes made near the set, plus the meeting task notes; this answers what was updated in SF without pretending blank history means no work.
   changes=[]
   for a in histories.get(aid,[]):
    adt=datetime.fromisoformat(a['CreatedDate'].replace('Z','+00:00')).astimezone(ET)
    if abs((adt-created).total_seconds()) <= 36*3600:
     changes.append({'field':a.get('Field'),'old':txt(a.get('OldValue')),'new':txt(a.get('NewValue')),'by':(a.get('CreatedBy') or {}).get('Name'),'at':adt.isoformat()})
   notes=txt(x.get('Task_Notes__c')) or txt(x.get('Description')) or txt(c.get('pi__notes__c')) or txt(c.get('Description'))
   rows.append({'task_id':x.get('Id'),'setter':setter,'team':TEAM_BY_REP[setter],'created':created.isoformat(),'meeting_date':x.get('ActivityDate'),'subject':x.get('Subject'),'account_id':aid,'account':acct.get('Name') or (x.get('What') or {}).get('Name') or 'Unknown','account_url':f'{SF}/{aid}' if aid else '', 'industry':acct.get('Industry'),'employees':employees,'psa_platform':acct.get('PSA_Platform__c'),'contact':c.get('Name') or (x.get('Who') or {}).get('Name'),'title':c.get('Title'),'outreach':outreach,'outreach_stage':c.get('Outreach_Stage__c'),'sequence':c.get('Outreach_Current_Sequence_Name__c'),'notes':notes,'icp':icp,'icp_reason':('10+ employees + qualifying $1K+ New Rev.io opportunity' if icp else ('Employee count below 10' if employees is not None and employees<10 else 'No qualifying $1K+ New Rev.io opportunity found')),'opportunity':qualifying[0].get('Name') if qualifying else '', 'changes':changes[:8]})
  totals={t:sum(1 for r in rows if r['team']==t) for t in TEAMS}
  result['periods'][pk]={'start':start.isoformat(),'end':(end-timedelta(days=1)).isoformat(),'rows':rows,'team_totals':totals,'icp':sum(r['icp'] for r in rows)}
 DATA.write_text(json.dumps(strip_attrs(result),indent=2)+'\n')
 render(result)
 print(f'Wrote {OUT.name}: {len(result["periods"]["this_week"]["rows"])} this week, {len(result["periods"]["last_week"]["rows"])} last week')

def render(d):
 js=json.dumps(strip_attrs(d),separators=(',',':')).replace('</','<\\/')
 html='''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly Meetings Set</title><style>
:root{--bg:#06111f;--card:#0d2034;--line:#203c56;--ink:#f5f9ff;--muted:#9eb0c2;--cyan:#33d4f2;--gold:#ffc857;--green:#72e6a3;--red:#ff758b}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 15% 0,#183c59 0,transparent 34%),var(--bg);color:var(--ink);font:14px/1.45 Inter,system-ui,sans-serif}main{max-width:1500px;margin:auto;padding:28px}header{display:flex;justify-content:space-between;gap:20px;align-items:end;border-bottom:1px solid var(--line);padding-bottom:20px}.eyebrow{color:var(--cyan);font-weight:900;letter-spacing:.14em;text-transform:uppercase;font-size:11px}h1{font-size:clamp(32px,5vw,60px);line-height:1;margin:8px 0}.muted{color:var(--muted)}nav{display:flex;gap:8px;margin:20px 0}button{border:1px solid var(--line);background:#0a192a;color:var(--muted);padding:10px 16px;border-radius:99px;font-weight:800;cursor:pointer}button.on{background:var(--cyan);color:#04111d}.score{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;margin-bottom:16px}.tile,.meeting{background:linear-gradient(145deg,#102942,#0a192a);border:1px solid var(--line);border-radius:16px}.tile{padding:18px}.tile strong{font-size:32px;display:block}.tile.pirate strong{color:var(--gold)}.tile.six strong{color:var(--cyan)}.teamhead{font-size:20px;margin:28px 0 10px}.meeting{padding:18px;margin:10px 0}.top{display:flex;justify-content:space-between;gap:14px}.acct{font-size:20px;font-weight:900;color:var(--ink)}a{color:var(--cyan)}.badges{display:flex;gap:7px;flex-wrap:wrap;margin:10px 0}.badge{padding:4px 9px;border-radius:99px;background:#17314a;color:var(--muted);font-size:11px;font-weight:800}.yes{background:#143b2a;color:var(--green)}.no{background:#462231;color:#ffafbc}.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-top:13px}.label{color:var(--muted);text-transform:uppercase;font-size:9px;font-weight:900;letter-spacing:.08em}.value{margin-top:3px}.detail{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}details summary{cursor:pointer;color:var(--cyan);font-weight:800}.change{padding:7px 0;border-bottom:1px dashed var(--line)}.empty{padding:45px;text-align:center;border:1px dashed var(--line);border-radius:16px;color:var(--muted)}@media(max-width:800px){main{padding:16px}header,.top{display:block}.score{grid-template-columns:1fr}.grid{grid-template-columns:1fr 1fr}.stamp{margin-top:10px}}@media(max-width:450px){.grid{grid-template-columns:1fr}}
</style></head><body><main><header><div><div class="eyebrow">Rev.io · Weekly inspection</div><h1>Meetings Set</h1><div class="muted">Credited to the person who set the meeting — AE or SDR — not the receiving AE.</div></div><div class="stamp muted" id="stamp"></div></header><nav><button data-p="this_week" class="on">This Week</button><button data-p="last_week">Last Week</button></nav><div id="app"></div><p class="muted">ICP uses Rev.io's strict definition: 10+ employees and a qualifying New Rev.io opportunity of at least $1,000. Salesforce Updates shows tracked Account field history within 36 hours of the meeting-set task plus task notes.</p></main><script id="data" type="application/json">DATA_JSON</script><script>
const D=JSON.parse(document.getElementById('data').textContent), esc=s=>(s??'—').toString().replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
function card(r){let ch=r.changes.length?r.changes.map(x=>`<div class="change"><b>${esc(x.field)}</b>: ${esc(x.old)} → <b>${esc(x.new)}</b> <span class="muted">by ${esc(x.by)}</span></div>`).join(''):'<div class="muted">No tracked Account field changes found near the meeting-set time.</div>';return `<article class="meeting"><div class="top"><div><a class="acct" target="_blank" href="${esc(r.account_url)}">${esc(r.account)} ↗</a><div class="muted">Set by <b>${esc(r.setter)}</b> · ${new Date(r.created).toLocaleString()}</div></div><div><b>${esc(r.meeting_date||'Meeting date TBD')}</b></div></div><div class="badges"><span class="badge ${r.icp?'yes':'no'}">${r.icp?'ICP':'Not verified ICP'}</span><span class="badge">${r.outreach?'In Outreach':'No Outreach sync found'}</span></div><div class="grid"><div><div class="label">Industry</div><div class="value">${esc(r.industry)}</div></div><div><div class="label">Employees</div><div class="value">${esc(r.employees)}</div></div><div><div class="label">Current PSA</div><div class="value">${esc(r.psa_platform)}</div></div><div><div class="label">Contact / Title</div><div class="value">${esc(r.contact)} · ${esc(r.title)}</div></div><div><div class="label">Outreach</div><div class="value">${esc(r.outreach_stage||r.sequence)}</div></div></div><div class="detail"><div class="label">Notes</div><div>${esc(r.notes)}</div></div><details class="detail"><summary>Salesforce updates (${r.changes.length})</summary>${ch}</details><div class="detail muted">ICP check: ${esc(r.icp_reason)}</div></article>`}
function render(p){let x=D.periods[p],teams=['Quota Pirates','Sales Team Six'],rows=x.rows;document.getElementById('stamp').textContent=`${x.start} through ${x.end} · refreshed ${new Date(D.generated_at_et).toLocaleString()}`;let h=`<section class="score"><div class="tile pirate"><span>Quota Pirates</span><strong>${x.team_totals['Quota Pirates']}</strong><small>meetings set</small></div><div class="tile six"><span>Sales Team Six</span><strong>${x.team_totals['Sales Team Six']}</strong><small>meetings set</small></div><div class="tile"><span>Verified ICP</span><strong>${x.icp}</strong><small>of ${rows.length} meetings</small></div></section>`;if(!rows.length)h+='<div class="empty">No Discovery Meeting Set tasks have been logged for this period yet.</div>';else for(const t of teams){const rs=rows.filter(r=>r.team===t);h+=`<h2 class="teamhead">${t} <span class="muted">· ${rs.length}</span></h2>`+(rs.length?rs.map(card).join(''):'<div class="empty">No meetings logged.</div>')}document.getElementById('app').innerHTML=h}
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{document.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x===b));render(b.dataset.p)});render('this_week');
</script></body></html>'''.replace('DATA_JSON',js)
 OUT.write_text(html)

if __name__=='__main__': build()
