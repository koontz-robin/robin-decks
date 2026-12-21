#!/usr/bin/env python3
"""Build Primus November final + December MTD dashboard from cached Salesforce exports."""
import json, re
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
R=Path(__file__).parent
LOGO='https://7091219.fs1.hubspotusercontent-na1.net/hubfs/7091219/email-assets/logo-revio-white.png'

def amount(xs): return sum(float(x.get('Amount') or x.get('amount') or 0) for x in xs)
def money(x): return '${:,.0f}'.format(x)
def compact(x): return f'${x/1000:.0f}K' if abs(x)>=1000 else money(x)
def prod(x):
 s=str(x.get('Product_Type__c') or x.get('product') or 'Other').lower()
 if 'psa' in s or 'new rev' in s: return 'New Rev.io'
 if 'billing' in s or 'odin' in s: return 'Billing / Odin'
 if 'payment' in s: return 'Payments AR'
 if 'cyber' in s or 'commerce' in s: return 'Cyber + CommerceHub + Other'
 return 'Other / Not Set'
def stage(x): return x.get('StageName') or x.get('stage') or ''
def account(x):
 a=x.get('Account') or x.get('account') or x.get('Name') or x.get('name') or 'Unknown'
 return (a.get('Name') or 'Unknown') if isinstance(a,dict) else str(a)
def source(x): return x.get('source') or x.get('Marketing_Source__c') or 'Sales'
def section(t): return f'<div class="section-hdr"><div class="section-lbl">{t}</div><div class="section-rule"></div></div>'
def header(tag,title): return f'<div class="top-stripe"></div><div class="slide-header"><div class="slide-header-left"><div class="slide-tag">{tag}</div><h2>{title}</h2></div><img src="{LOGO}" alt="Rev.io"></div>'
def table(headers,rows):
 return '<div class="data-table"><table><thead><tr>'+''.join(f'<th>{escape(str(h))}</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{c}</td>' for c in r)+'</tr>' for r in rows)+'</tbody></table></div>'
def cards(won,open_,quotas):
 out=[]
 for p in ('Rev.io','Payments AR'):
  members={'New Rev.io','Billing / Odin'} if p=='Rev.io' else {p}
  w=[x for x in won if prod(x) in members]; o=[x for x in open_ if prod(x) in members]; q=quotas[p]; pct=round(amount(w)/q*100) if q else 0
  out.append(f'<div class="prod-card"><div class="prod-name">{p}</div><div class="prod-row"><span class="prod-row-lbl">Won MRR</span><span class="prod-row-val green">{money(amount(w))}</span></div><div class="prod-row"><span class="prod-row-lbl">Open Pipeline</span><span class="prod-row-val teal">{money(amount(o))}</span></div><div class="prod-row"><span class="prod-row-lbl">Opportunities Won</span><span class="prod-row-val">{len(w)}</span></div><div class="prod-row"><span class="prod-row-lbl">Adjusted Quota</span><span class="prod-row-val">{money(q)}</span></div><div class="quota-bar-wrap"><div class="quota-bar-bg"><div class="quota-bar-fill low" style="width:{min(pct,100)}%"></div></div><div class="quota-pct">{pct}% attained</div></div></div>')
 return '<div class="product-grid">'+''.join(out)+'</div>'
def extract_div(html, marker):
 start=html.index(marker)
 token=re.compile(r'<div\b|</div>')
 depth=0
 for m in token.finditer(html,start):
  depth += 1 if m.group(0).startswith('<div') else -1
  if depth==0: return html[start:m.end()]
 raise ValueError(f"Unclosed div: {marker}")

def main():
 nov=json.load(open(R/'sf_november_opps.json')); dec=json.load(open(R/'sf_december_opps.json'))
 pace=json.load(open(R/'sf_2026_pipeline_pace.json')); allc=pace['created_opportunities']
 created={m:[x for x in allc if (x.get('created_date') or '').startswith(f'2026-{m:02d}')] for m in range(1,13)}
 close={11:nov,12:dec}; won={m:[x for x in close[m] if stage(x)=='Closed Won'] for m in (11,12)}; lost={m:[x for x in close[m] if stage(x)=='Closed Lost'] for m in (11,12)}
 open_dec=[x for x in dec if stage(x) not in ('Closed Won','Closed Lost')]
 excluded={'Cyber + CommerceHub + Other'}
 nw=[x for x in won[11] if prod(x) not in excluded]; dw=[x for x in won[12] if prod(x) not in excluded]; do=[x for x in open_dec if prod(x) not in excluded]
 nov_quotas={'Rev.io':17646,'Payments AR':2472}
 dec_quotas={'Rev.io':38280,'Payments AR':2966}
 slides=[]
 strip=lambda w,o: f'<div class="month-total-strip"><span>Total won MRR <strong class="green">{money(amount(w))}</strong></span><span>Total opportunities won <strong>{len(w)}</strong></span><span>Total open pipeline <strong>{money(amount(o))}</strong></span><span>Total open opps <strong>{len(o)}</strong></span></div>'
 slides.append(f'<div class="slide active expanded-snapshot" id="slide-1">{header("Prior Month + Current Month Snapshot","November Final and December MTD")}<div class="slide-body">{section("November Product Results — Quota Attainment")}{strip(nw,[])}{cards(nw,[],nov_quotas)}{section("December Product Results — Quota Attainment")}{strip(dw,do)}{cards(dw,do,dec_quotas)}</div></div>')
 stage3={'3 - Initial Product Demo','4 - Proposal Sent','5 - Product / Contract Validated','6 - Verbal Commit'}
 q4=sorted([x for x in dec if stage(x) in stage3 and prod(x) in {'New Rev.io','Billing / Odin'} and float(x.get('Amount') or 0)>=1000],key=lambda x:float(x.get('Amount') or 0),reverse=True)
 war=json.load(open(R/'weekly_pipeline_war_room_data.json'))
 q1=sorted([x for x in war.get('current',[]) if '2027-01-01' <= (x.get('CloseDate') or '') <= '2027-03-31' and float(x.get('Amount') or 0)>2000 and stage(x) not in ('Closed Won','Closed Lost')],key=lambda x:float(x.get('Amount') or 0),reverse=True)
 rows=[]
 for i,x in enumerate(q4[:16],1): rows.append([str(i),f'<strong>{escape(account(x))}</strong>',escape(stage(x).replace(' - Initial Product Demo',' - Demo').replace(' - Product / Contract Validated',' - Validated')),escape(x.get('Forecast_Status__c') or 'Not Categorized'),escape(x.get('CloseDate') or '—'),f'<strong>{money(float(x.get("Amount") or 0))}</strong>'])
 q1rows=[]
 for i,x in enumerate(q1,1): q1rows.append([str(i),f'<strong>{escape(account(x))}</strong>',escape(stage(x).replace(' - Initial Product Demo',' - Demo').replace(' - Product / Contract Validated',' - Validated')),escape(x.get('Forecast_Status__c') or 'Not Categorized'),escape(x.get('CloseDate') or '—'),f'<strong>{money(float(x.get("Amount") or 0))}</strong>'])
 q1table=table(["#","Account","Stage","Forecast","Close Date","MRR"],q1rows).replace('class="data-table"','class="data-table q1-table"',1)
 slides.append(f'<div class="slide pipeline-combined" id="slide-q4">{header("Q4 + Q1 Pipeline","Remaining Q4 Pipeline + Q1 Opportunities Over $2K")}<div class="slide-body"><div class="month-total-strip"><span>Q4 open MRR <strong class="green">{money(amount(q4))}</strong></span><span>Q4 opportunities <strong>{len(q4)}</strong></span><span>Q1 >$2K MRR <strong class="green">{money(amount(q1))}</strong></span><span>Q1 opportunities <strong>{len(q1)}</strong></span></div><div class="pipeline-block">{section("Q4 Remaining Pipeline")}{table(["#","Account","Stage","Forecast","Close Date","MRR"],rows)}</div><div class="pipeline-block q1-block">{section("Q1 2027 Pipeline — Opportunities Over $2K")}{q1table}</div></div></div>')
 months=range(9,13); labels=['Sep','Oct','Nov','Dec MTD']; prods=['New Rev.io','Billing / Odin','Payments AR','Other / Not Set']
 pc=[]
 for p in prods: pc.append([f'<strong>{p}</strong>']+[f'{len([x for x in created[m] if prod(x)==p])} · {compact(amount([x for x in created[m] if prod(x)==p]))}' for m in months])
 sources=sorted({source(x) for m in months for x in created[m]},key=lambda s:-sum(source(x)==s for m in months for x in created[m]))[:8]
 sr=[[f'<strong>{escape(s)}</strong>']+[str(sum(source(x)==s for x in created[m])) for m in months] for s in sources]
 mc=''.join(f'<div class="month-card"><div class="month-name {"current" if m==12 else ""}">{labels[i]}</div><div class="month-pipe">{compact(amount(created[m]))}</div><div class="month-sub">{len(created[m])} opps</div></div>' for i,m in enumerate(months))
 False and slides.append(f'<div class="slide zoomed-pipeline" id="slide-pipeline">{header("Pipeline Creation","Pipeline Trends — September Through December MTD")}<div class="slide-body">{section("Monthly Pipeline Created")}<div class="month-grid">{mc}</div><div class="trend-grid"><div>{section("Pipeline by Product")}{table(["Metric"]+labels,pc)}</div><div>{section("Pipeline by Source")}{table(["Metric"]+labels,sr)}</div></div></div></div>')
 reasons=Counter(x.get('Loss_Reason__c') or 'Unknown' for x in nov+dec).most_common(9)
 rr=[]
 for r,_ in reasons:
  nv=sum((x.get('Loss_Reason__c') or 'Unknown')==r for x in lost[11]); dv=sum((x.get('Loss_Reason__c') or 'Unknown')==r for x in lost[12]); rr.append([f'<strong>{escape(r)}</strong>',str(nv),str(dv),f'{dv-nv:+d}'])
 top=(Counter(x.get('Loss_Reason__c') or 'Unknown' for x in lost[12]).most_common(1) or [('None',0)])[0][0]
 slides.append(f'<div class="slide" id="slide-loss">{header("Closed-Lost Analysis","November Final vs December MTD")}<div class="slide-body">{section("Closed Lost Volume")}<div class="summary-strip"><div><strong>{len(lost[11])}</strong><span>November losses</span></div><div><strong>{len(lost[12])}</strong><span>December MTD losses</span></div><div><strong>{escape(top)}</strong><span>Top December reason</span></div></div>{section("Loss Reason Comparison")}{table(["Reason","November","December MTD","Change"],rr)}</div></div>')
 old=(R/'primus-october-progress-dashboard.html').read_text()
 slides.insert(2, extract_div(old, '<div class="slide zoomed-pipeline" id="slide-5">'))
 style=re.search(r'<style>(.*?)</style>',old,re.S).group(1)
 style += '.expanded-snapshot .product-grid{grid-template-columns:repeat(2,1fr)}.pipeline-combined .slide-body{padding:14px 38px 60px}.pipeline-combined .month-total-strip{padding:10px 16px;margin-bottom:12px}.pipeline-combined .month-total-strip span{font-size:11px}.pipeline-combined .month-total-strip strong{font-size:17px}.pipeline-combined .section-hdr{margin:5px 0 6px}.pipeline-combined .section-lbl{font-size:12px}.pipeline-combined .data-table{margin-bottom:10px;border-radius:12px}.pipeline-combined .data-table table{font-size:12px}.pipeline-combined .data-table td,.pipeline-combined .data-table th{padding:9px 10px}.pipeline-combined .data-table th{font-size:10px}.pipeline-combined .q1-block{margin-top:12px;padding:10px 12px 4px;border:1px solid rgba(159,140,255,.45);border-radius:10px;background:rgba(159,140,255,.07)}.pipeline-combined .q1-block .section-lbl{color:#c4b5fd}.pipeline-combined .q1-table{border-color:rgba(159,140,255,.35)}.pipeline-combined .q1-table th{color:#c4b5fd;background:rgba(159,140,255,.12)}.month-grid{grid-template-columns:repeat(4,1fr)!important}.trend-grid{grid-template-columns:1fr 1fr}.data-table table{font-size:10px}.data-table td,.data-table th{padding:7px 6px}'
 ids=['slide-1','slide-q4','slide-5','slide-loss']; labelsnav=['November + December','Remaining Q4 Pipeline','Pipeline Trends','Closed Lost']
 script=f'''const IDS={json.dumps(ids)},LABELS={json.dumps(labelsnav)};let cur=1;function buildDots(){{let w=document.getElementById('nav-dots');IDS.forEach((_,i)=>{{let d=document.createElement('div');d.className='nav-dot';d.title=LABELS[i];d.onclick=()=>showSlide(i+1);w.appendChild(d)}})}}function showSlide(n){{cur=Math.max(1,Math.min(IDS.length,n));document.querySelectorAll('.slide').forEach(x=>x.classList.remove('active'));document.getElementById(IDS[cur-1]).classList.add('active');document.querySelectorAll('.nav-dot').forEach((x,i)=>x.classList.toggle('active',i===cur-1));document.getElementById('nav-counter').textContent=cur+' / '+IDS.length;document.getElementById('btn-prev').disabled=cur===1;document.getElementById('btn-next').disabled=cur===IDS.length}}function goSlide(d){{showSlide(cur+d)}}buildDots();showSlide(1);addEventListener('keydown',e=>{{if(e.key==='ArrowRight')goSlide(1);if(e.key==='ArrowLeft')goSlide(-1)}});'''
 nav=f'<div class="nav-bar"><div class="nav-title">Primus Sales · November + December Progress</div><div class="nav-controls"><button class="nav-btn" id="btn-prev" onclick="goSlide(-1)">← Prev</button><div class="nav-dots" id="nav-dots"></div><span class="nav-counter" id="nav-counter">1 / 4</span><button class="nav-btn" id="btn-next" onclick="goSlide(1)">Next →</button></div><img src="{LOGO}" class="nav-logo"></div>'
 html=f'<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Primus Sales · November + December Progress</title><style>{style}</style></head><body><div class="deck">{"".join(slides)}</div>{nav}<script>{script}</script></body></html>'
 (R/'primus-november-december-progress-dashboard.html').write_text(html)
 print(json.dumps({'november':{'won':len(nw),'won_mrr':amount(nw),'lost':len(lost[11])},'december_mtd':{'won':len(dw),'won_mrr':amount(dw),'open':len(do),'open_mrr':amount(do),'lost':len(lost[12])}},indent=2))
if __name__=='__main__': main()
