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
 'Quota Pirates':['Andy Whisenant','Joe Abarno','Jaylin Bender','Blake Boatright','Miguel Ocampo','Pete Xhigoli'],
 'Sales Team 6':['Jamie Butler','Connor Flynn','Jake Borah','Patrick Davies','Max Coopman','Daniel Taiwo','Harrison Crenshaw'],
 'Referral Rangers':['Justin Lee','Katerra Stephenson Greenwood','Ingrid Beard','Jakob Champion'],
}
ALIASES={
 'Joseph Abarno':'Joe Abarno','Andrew Whisenant':'Andy Whisenant','Harrison Crewnshaw':'Harrison Crenshaw',
 'Connor Flyn':'Connor Flynn','Harrrison Crenshaw':'Harrison Crenshaw','Petrit Xhigoli':'Pete Xhigoli','KT':'Katerra Stephenson Greenwood',
 'Katerra Greenwood':'Katerra Stephenson Greenwood','Jacob Champion':'Jakob Champion',
}
TEAM_BY_REP={ALIASES.get(n,n):t for t,ns in TEAMS.items() for n in ns}
SDR_SETTERS={'Blake Boatright','Miguel Ocampo','Pete Xhigoli','Max Coopman','Daniel Taiwo','Harrison Crenshaw'}

def nrm(n): return ALIASES.get((n or '').strip(),(n or '').strip())
def utc(dt): return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
def txt(v): return '' if v is None else str(v).strip()
def strip_attrs(v):
 if isinstance(v,dict): return {k:strip_attrs(x) for k,x in v.items() if k!='attributes'}
 if isinstance(v,list): return [strip_attrs(x) for x in v]
 return v

def build():
 now=datetime.now(ET); monday=(now-timedelta(days=now.weekday())).date()
 # Retain every week from launch onward; each refresh adds the newest week tab.
 first_week=datetime(2026,11,30,tzinfo=ET).date()
 periods={}
 cursor=first_week
 while cursor <= monday:
  periods[cursor.isoformat()]=(cursor,cursor+timedelta(days=7))
  cursor+=timedelta(days=7)
 qstart=datetime.combine(first_week,time.min,ET); qend=datetime.combine(monday+timedelta(days=7),time.min,ET)
 base,h=sf_auth()
 tasks=sf_query(base,h,f"""SELECT Id, Subject, Description, Task_Notes__c, ActivityDate, CreatedDate,
 Owner.Name, CreatedBy.Name, WhoId, Who.Name, WhatId, What.Name, AccountId,
 Account.Name, Account.Industry, Account.NumberOfEmployees, Account.PSA_Platform__c,
 Account.Competitor_Contract_End_Date__c
 FROM Task WHERE IsDeleted=false AND CreatedDate >= {utc(qstart)} AND CreatedDate < {utc(qend)}
 AND Subject LIKE '%Discovery Meeting%' ORDER BY CreatedDate DESC""")
 # Keep genuine meeting-set tasks and credit the Task owner (the setter), never Event owner.
 tasks=[x for x in tasks if 'set' in txt(x.get('Subject')).lower() and 'cancel' not in txt(x.get('Subject')).lower() and nrm((x.get('Owner') or {}).get('Name')) in TEAM_BY_REP]
 cbr_events=sf_query(base,h,f"""SELECT Id, Subject, Description, ActivityDate, Date_Appt_Was_Set__c, CreatedDate,
  Owner.Name, WhoId, Who.Name, AccountId, Account.Name, Account.Industry, Account.NumberOfEmployees,
  Account.PSA_Platform__c, Account.Competitor_Contract_End_Date__c
  FROM Event WHERE IsDeleted=false AND Type='Client Business Review'
  AND Date_Appt_Was_Set__c >= {first_week.isoformat()} AND Date_Appt_Was_Set__c < {(monday+timedelta(days=7)).isoformat()}
  ORDER BY Date_Appt_Was_Set__c DESC""")
 cbr_events=[e for e in cbr_events if TEAM_BY_REP.get(nrm((e.get('Owner') or {}).get('Name')))=='Referral Rangers']
 contact_ids={x.get('WhoId') for x in tasks+cbr_events if txt(x.get('WhoId')).startswith('003')}
 contacts={}
 if contact_ids:
  ids=", ".join("'"+x+"'" for x in contact_ids)
  for c in sf_query(base,h,f"""SELECT Id, Name, Email, Title, AccountId, Outreach_Stage__c,
   Outreach_Actively_Being_Sequenced__c, Outreach_Current_Sequence_Name__c,
   Outreach_Current_Sequence_Status__c, Outreach_Date_Added_to_Sequence__c,
   Description, pi__notes__c FROM Contact WHERE Id IN ({ids})"""):
   contacts[c['Id']]=c
 account_ids={x.get('AccountId') for x in tasks+cbr_events if x.get('AccountId')}
 opps=defaultdict(list); histories=defaultdict(list); events=defaultdict(list)
 contract_changes=sf_query(base,h,f"""SELECT Id, AccountId, Account.Name, OldValue, NewValue, CreatedDate, CreatedBy.Name
  FROM AccountHistory WHERE Field='Competitor_Contract_End_Date__c'
  AND CreatedDate >= {utc(qstart)} AND CreatedDate < {utc(qend)} ORDER BY CreatedDate DESC""")
 if account_ids:
  ids=", ".join("'"+x+"'" for x in account_ids)
  for e in sf_query(base,h,f"""SELECT Id, Subject, Type, ActivityDate, CreatedDate, Date_Appt_Was_Set__c,
   Owner.Name, WhoId, AccountId FROM Event WHERE IsDeleted=false AND AccountId IN ({ids})
   AND (Type='1-Discovery Call' OR Subject LIKE '%Discovery%') ORDER BY CreatedDate DESC"""):
   events[e['AccountId']].append(e)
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
   # Match the set task to its discovery Event by account/contact and nearest creation time.
   candidates=[]
   for e in events.get(aid,[]):
    edt=datetime.fromisoformat(e['CreatedDate'].replace('Z','+00:00')).astimezone(ET)
    age=abs((edt-created).total_seconds())
    if age <= 7*86400:
     contact_penalty=0 if x.get('WhoId') and e.get('WhoId')==x.get('WhoId') else 86400
     date_penalty=0 if e.get('Date_Appt_Was_Set__c')==created.date().isoformat() else 43200
     candidates.append((age+contact_penalty+date_penalty,e))
   matched=min(candidates,key=lambda z:z[0])[1] if candidates else None
   meeting_for=(matched.get('Owner') or {}).get('Name') if matched and setter in SDR_SETTERS else ''
   rows.append({'task_id':x.get('Id'),'setter':setter,'team':TEAM_BY_REP[setter],'created':created.isoformat(),'meeting_date':x.get('ActivityDate'),'meeting_for':meeting_for,'event_id':matched.get('Id') if matched else '','subject':x.get('Subject'),'account_id':aid,'account':acct.get('Name') or (x.get('What') or {}).get('Name') or 'Unknown','account_url':f'{SF}/{aid}' if aid else '', 'industry':acct.get('Industry'),'employees':employees,'psa_platform':acct.get('PSA_Platform__c'),'contract_end_date':acct.get('Competitor_Contract_End_Date__c'),'contact':c.get('Name') or (x.get('Who') or {}).get('Name'),'title':c.get('Title'),'outreach':outreach,'outreach_stage':c.get('Outreach_Stage__c'),'sequence':c.get('Outreach_Current_Sequence_Name__c'),'notes':notes,'icp':icp,'icp_reason':('10+ employees + qualifying $1K+ New Rev.io opportunity' if icp else ('Employee count below 10' if employees is not None and employees<10 else 'No qualifying $1K+ New Rev.io opportunity found')),'opportunity':qualifying[0].get('Name') if qualifying else '', 'changes':changes[:8]})
  for e in cbr_events:
   set_date=datetime.fromisoformat(e['Date_Appt_Was_Set__c']).date()
   if not (start <= set_date < end): continue
   setter=nrm((e.get('Owner') or {}).get('Name')); acct=e.get('Account') or {}; c=contacts.get(e.get('WhoId'),{})
   rows.append({'task_id':'','setter':setter,'team':'Referral Rangers','created':datetime.combine(set_date,time.min,ET).isoformat(),'meeting_date':e.get('ActivityDate'),'meeting_for':'','event_id':e.get('Id'),'subject':e.get('Subject'),'account_id':e.get('AccountId') or '','account':acct.get('Name') or 'Unknown','account_url':f"{SF}/{e.get('AccountId')}" if e.get('AccountId') else '', 'industry':acct.get('Industry'),'employees':acct.get('NumberOfEmployees'),'psa_platform':acct.get('PSA_Platform__c'),'contract_end_date':acct.get('Competitor_Contract_End_Date__c'),'contact':c.get('Name') or (e.get('Who') or {}).get('Name'),'title':c.get('Title'),'outreach':bool(c.get('Outreach_Stage__c') or c.get('Outreach_Date_Added_to_Sequence__c') or c.get('Outreach_Current_Sequence_Name__c')),'outreach_stage':c.get('Outreach_Stage__c'),'sequence':c.get('Outreach_Current_Sequence_Name__c'),'notes':txt(e.get('Description')),'icp':False,'icp_reason':'CBR — ICP qualification does not apply','opportunity':'','changes':[],'activity_kind':'CBR'})
  totals={t:sum(1 for r in rows if r['team']==t) for t in TEAMS}
  contract_totals={t:0 for t in TEAMS}; contract_by_rep={t:{n:0 for n in ns} for t,ns in TEAMS.items()}
  for change in contract_changes:
   cdt=datetime.fromisoformat(change['CreatedDate'].replace('Z','+00:00')).astimezone(ET)
   rep=nrm((change.get('CreatedBy') or {}).get('Name'))
   team=TEAM_BY_REP.get(rep)
   if team and start <= cdt.date() < end:
    contract_totals[team]+=1; contract_by_rep[team][rep]+=1
  result['periods'][pk]={'start':start.isoformat(),'end':(end-timedelta(days=1)).isoformat(),'rows':rows,'team_totals':totals,'contract_updates':contract_totals,'contract_updates_by_rep':contract_by_rep,'icp':sum(r['icp'] for r in rows)}
 DATA.write_text(json.dumps(strip_attrs(result),indent=2)+'\n')
 render(result)
 print(f'Wrote {OUT.name}: {len(periods)} stored weeks, {len(result["periods"][monday.isoformat()]["rows"])} meetings this week')

def render(d):
 js=json.dumps(strip_attrs(d),separators=(',',':')).replace('</','<\\/')
 html='''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly Meetings Set</title><style>
:root{--bg:#06111f;--line:#203c56;--ink:#f5f9ff;--muted:#9eb0c2;--cyan:#33d4f2;--gold:#ffc857;--green:#72e6a3}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 15% 0,#183c59 0,transparent 34%),var(--bg);color:var(--ink);font:14px/1.45 Inter,system-ui,sans-serif}main{max-width:1500px;margin:auto;padding:28px}header{display:flex;justify-content:space-between;gap:20px;align-items:end;border-bottom:1px solid var(--line);padding-bottom:20px}.eyebrow{color:var(--cyan);font-weight:900;letter-spacing:.14em;text-transform:uppercase;font-size:11px}h1{font-size:clamp(32px,5vw,60px);line-height:1;margin:8px 0}.muted{color:var(--muted)}nav{display:flex;gap:8px;margin:18px 0;overflow:auto;padding-bottom:3px}button{border:1px solid var(--line);background:#0a192a;color:var(--muted);padding:10px 16px;border-radius:99px;font-weight:800;cursor:pointer;white-space:nowrap}button.on{background:var(--cyan);color:#04111d}.teamnav{margin-top:0}.teamnav button{min-width:190px;border-radius:12px}.teamnav button.on.pirate{background:var(--gold)}.score{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:16px}.tile,.meeting,.rep{background:linear-gradient(145deg,#102942,#0a192a);border:1px solid var(--line);border-radius:16px}.tile{padding:18px}.tile strong{font-size:32px;display:block}.tile.pirate strong{color:var(--gold)}.tile.six strong{color:var(--cyan)}.rep{margin:10px 0;overflow:hidden}.rep>summary{cursor:pointer;list-style:none;padding:18px;display:flex;align-items:center;font-size:19px;font-weight:900}.rep>summary::-webkit-details-marker{display:none}.rep>summary:after{content:'＋';color:var(--cyan);font-size:24px}.rep[open]>summary:after{content:'−'}.repcount{font-size:12px;color:var(--muted);font-weight:700;margin-left:auto;margin-right:18px}.repbody{padding:0 14px 14px}.meeting{padding:18px;margin:10px 0;background:#091a2b}.top{display:flex;justify-content:space-between;gap:14px}.acct{font-size:20px;font-weight:900;color:var(--ink)}a{color:var(--cyan)}.badges{display:flex;gap:7px;flex-wrap:wrap;margin:10px 0}.badge{padding:4px 9px;border-radius:99px;background:#17314a;color:var(--muted);font-size:11px;font-weight:800}.yes{background:#143b2a;color:var(--green)}.no{background:#462231;color:#ffafbc}.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-top:13px}.label{color:var(--muted);text-transform:uppercase;font-size:9px;font-weight:900;letter-spacing:.08em}.detail{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}.detail summary{cursor:pointer;color:var(--cyan);font-weight:800}.change{padding:7px 0;border-bottom:1px dashed var(--line)}.empty{padding:45px;text-align:center;border:1px dashed var(--line);border-radius:16px;color:var(--muted)}@media(max-width:800px){main{padding:16px}header,.top{display:block}.score{grid-template-columns:1fr}.grid{grid-template-columns:1fr 1fr}.stamp{margin-top:10px}}@media(max-width:450px){.grid{grid-template-columns:1fr}}
</style></head><body><main><header><div><div class="eyebrow">Rev.io · Weekly inspection</div><h1>Meetings Set</h1><div class="muted">Credited to the person who set the meeting — AE or SDR — not the receiving AE.</div></div><div class="stamp muted" id="stamp"></div></header><nav id="weeknav"></nav><nav class="teamnav" id="teamnav"><button data-team="Overview" class="on">📊 Overview</button><button data-team="Quota Pirates" class="pirate">🏴‍☠️ Quota Pirates</button><button data-team="Sales Team 6">⚡ Sales Team 6</button><button data-team="Referral Rangers">🤝 Referral Rangers</button></nav><div id="app"></div><p class="muted">ICP uses Rev.io's strict definition: 10+ employees and a qualifying New Rev.io opportunity of at least $1,000. Salesforce Updates shows tracked Account field history within 36 hours of the meeting-set task plus task notes.</p></main><script id="data" type="application/json">DATA_JSON</script><script>
const D=JSON.parse(document.getElementById('data').textContent),esc=s=>(s??'—').toString().replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
function card(r){let ch=r.changes.length?r.changes.map(x=>`<div class="change"><b>${esc(x.field)}</b>: ${esc(x.old)} → <b>${esc(x.new)}</b> <span class="muted">by ${esc(x.by)}</span></div>`).join(''):'<div class="muted">No tracked Account field changes found near the meeting-set time.</div>';return `<article class="meeting"><div class="top"><div><a class="acct" target="_blank" href="${esc(r.account_url)}">${esc(r.account)} ↗</a><div class="muted">Set ${new Date(r.created).toLocaleString()}${r.meeting_for?` · <b>Meeting for ${esc(r.meeting_for)}</b>`:''}</div></div><b>${esc(r.meeting_date||'Meeting date TBD')}</b></div><div class="badges"><span class="badge ${r.icp?'yes':'no'}">${r.icp?'ICP':'Not verified ICP'}</span><span class="badge">${r.outreach?'In Outreach':'No Outreach sync found'}</span></div><div class="grid"><div><div class="label">Industry</div>${esc(r.industry)}</div><div><div class="label">Employees</div>${esc(r.employees)}</div><div><div class="label">Current PSA</div>${esc(r.psa_platform)}</div><div><div class="label">Contract End Date</div>${esc(r.contract_end_date)}</div><div><div class="label">Contact / Title</div>${esc(r.contact)} · ${esc(r.title)}</div><div><div class="label">Outreach</div>${esc(r.outreach_stage||r.sequence)}</div></div><div class="detail"><div class="label">Notes</div>${esc(r.notes)}</div><details class="detail"><summary>Salesforce updates (${r.changes.length})</summary>${ch}</details><div class="detail muted">ICP check: ${esc(r.icp_reason)}</div></article>`}
let activeWeek=Object.keys(D.periods).sort().at(-1),activeTeam='Overview';const SDRS=new Set(['Blake Boatright','Miguel Ocampo','Pete Xhigoli','Max Coopman','Daniel Taiwo','Harrison Crenshaw']);const weekLabel=k=>'Week of '+new Date(k+'T12:00:00').toLocaleDateString(undefined,{month:'short',day:'numeric'});document.getElementById('weeknav').innerHTML=Object.keys(D.periods).sort().reverse().map((k,i)=>`<button data-week="${k}" class="${i?'':'on'}">${weekLabel(k)}</button>`).join('');
function render(){const x=D.periods[activeWeek];document.getElementById('stamp').textContent=`${x.start} through ${x.end} · refreshed ${new Date(D.generated_at_et).toLocaleString()}`;if(activeTeam==='Overview'){const teams=['Quota Pirates','Sales Team 6'],metrics=[['Meetings Set',r=>r.length],['ICP Meetings Set',r=>r.filter(x=>x.icp).length],['Contract End Dates Updated',(r,t)=>x.contract_updates[t]],['AE Meetings Set',r=>r.filter(x=>!SDRS.has(x.setter)).length],['SDR Meetings Set',r=>r.filter(x=>SDRS.has(x.setter)).length]];let h=`<section class="score">${teams.map(t=>{const r=x.rows.filter(a=>a.team===t);return `<div class="tile ${t==='Quota Pirates'?'pirate':'six'}"><span>${esc(t)}</span><strong>${r.length}</strong><small>total meetings set this week</small></div>`}).join('')}<div class="tile"><span>Combined</span><strong>${x.rows.filter(r=>teams.includes(r.team)).length}</strong><small>Quota Pirates + Sales Team 6</small></div></section><div class="rep" style="overflow:auto"><table style="width:100%;border-collapse:collapse;min-width:680px"><thead><tr><th style="text-align:left;padding:16px">Weekly Metric</th>${teams.map(t=>`<th style="text-align:right;padding:16px">${esc(t)}</th>`).join('')}<th style="text-align:right;padding:16px">Combined</th></tr></thead><tbody>${metrics.map(([label,fn])=>{const vals=teams.map(t=>fn(x.rows.filter(r=>r.team===t),t));return `<tr style="border-top:1px solid var(--line)"><td style="padding:16px;font-weight:800">${label}</td>${vals.map(v=>`<td style="padding:16px;text-align:right;font-size:22px;font-weight:900">${v}</td>`).join('')}<td style="padding:16px;text-align:right;font-size:22px;font-weight:900;color:var(--cyan)">${vals.reduce((a,b)=>a+b,0)}</td></tr>`}).join('')}</tbody></table></div>`;document.getElementById('app').innerHTML=h;return}const rows=x.rows.filter(r=>r.team===activeTeam),roster=D.teams[activeTeam],by=Object.fromEntries(roster.map(n=>[n,rows.filter(r=>r.setter===n)])),active=roster.filter(n=>by[n].length),activityLabel=activeTeam==='Referral Rangers'?'CBRs':'meetings';let h=`<section class="score"><div class="tile ${activeTeam==='Quota Pirates'?'pirate':activeTeam==='Sales Team 6'?'six':''}"><span>${esc(activeTeam)}</span><strong>${rows.length}</strong><small>${activityLabel} set this week</small></div><div class="tile"><span>${activeTeam==='Referral Rangers'?'CBRs Set':'Verified ICP'}</span><strong>${activeTeam==='Referral Rangers'?rows.length:rows.filter(r=>r.icp).length}</strong><small>${activeTeam==='Referral Rangers'?'Client Business Reviews':'of '+rows.length+' meetings'}</small></div><div class="tile"><span>Contract Dates Updated</span><strong>${x.contract_updates[activeTeam]}</strong><small>by ${activeTeam} this week · ${active.length} active setters</small></div></section>`;h+=roster.map((n,i)=>`<details class="rep" ${by[n].length&&i===roster.findIndex(x=>by[x].length)?'open':''}><summary><span>${esc(n)}</span><span class="repcount">${by[n].length} ${activeTeam==='Referral Rangers'?'CBR':`meeting${by[n].length===1?'':'s'}`} set</span></summary><div class="repbody">${by[n].length?by[n].map(card).join(''):`<div class="empty">No ${activityLabel} set this week.</div>`}</div></details>`).join('');document.getElementById('app').innerHTML=h}
document.getElementById('weeknav').onclick=e=>{const b=e.target.closest('[data-week]');if(!b)return;activeWeek=b.dataset.week;document.querySelectorAll('[data-week]').forEach(x=>x.classList.toggle('on',x===b));render()};document.getElementById('teamnav').onclick=e=>{const b=e.target.closest('[data-team]');if(!b)return;activeTeam=b.dataset.team;document.querySelectorAll('[data-team]').forEach(x=>x.classList.toggle('on',x===b));render()};render();
</script></body></html>'''.replace('DATA_JSON',js)
 OUT.write_text(html)

if __name__=='__main__': build()
