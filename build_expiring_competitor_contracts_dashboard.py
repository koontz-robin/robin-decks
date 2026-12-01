#!/usr/bin/env python3
"""Build and publish the expiring competitor contracts dashboard.

Source: Salesforce report 00OPX000009VWxh2AG ("Expiring Contracts").
Rules:
- Accounts with fewer than 35 employees are included when the competitor
  contract date falls 4-8 calendar months out.
- Accounts with 35 or more employees are included when the competitor
  contract date falls 6-12 calendar months out.
- Unknown employee counts use the 4-8 month window.
- The windows roll automatically on the first day of each month.
- Accounts with a known employee count below 8 are excluded.
- Open Salesforce opportunities and account last activity are shown for context.
- Accounts owned by Ardit Berdyna or Ryan Koontz are excluded.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import requests


WORKSPACE = Path("/home/openclaw/.openclaw/workspace")
SOURCE_REPORT_ID = "00OPX000009VWxh2AG"
SOURCE_REPORT_URL = f"https://rev-io.lightning.force.com/lightning/r/Report/{SOURCE_REPORT_ID}/view"
HTML_FILE = WORKSPACE / "expiring-competitor-contracts-dashboard.html"
DATA_FILE = WORKSPACE / "expiring_competitor_contracts_dashboard.json"
PAGE_URL = "https://koontz-robin.github.io/robin-decks/expiring-competitor-contracts-dashboard.html"

SF_INSTANCE = "https://rev-io.my.salesforce.com"
SF_CLIENT_ID = "3MVG91ftikjGaMd.NAf5_nx2GISRurI0fIm1aTgGSe.jNIN4bOdlqn95rfrur3RACkqjIZlDG8iCTnKzFRa.N"
SF_CLIENT_SECRET = "FA7C3F3F72D6A1786F374CF966B505DB9B07AE43D69A6D54F127B2397713716E"
EXCLUDED_OWNERS = {"Ardit Berdyna", "Ryan Koontz"}
EMPLOYEE_THRESHOLD = 35
MIN_EMPLOYEES = 8


@dataclass(frozen=True)
class Row:
    account_id: str
    account_name: str
    owner: str
    competitor: str
    employees: int | None
    contract_end_date: date
    status: str
    segment: str
    window_months: int
    include_reason: str
    days_until: int
    source_group: str
    billing_platform: str = "Unknown"
    sdr_owner: str = "Unassigned"
    last_activity_date: date | None = None
    contacted_last_60_days: bool = False
    contact_task_subject: str | None = None
    contact_task_date: date | None = None
    open_opportunities: tuple[dict[str, Any], ...] = ()


def sf_auth() -> tuple[str, dict[str, str]]:
    response = requests.post(
        f"{SF_INSTANCE}/services/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": SF_CLIENT_ID,
            "client_secret": SF_CLIENT_SECRET,
        },
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    return payload["instance_url"], {"Authorization": f"Bearer {payload['access_token']}"}


def sf_query(base: str, headers: dict[str, str], query: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    url = f"{base}/services/data/v59.0/query"
    params = {"q": query.strip()}
    while True:
        response = requests.get(url, headers=headers, params=params, timeout=60)
        response.raise_for_status()
        payload = response.json()
        rows.extend(payload.get("records") or [])
        if payload.get("done", True):
            return rows
        url = base + payload["nextRecordsUrl"]
        params = {}


def parse_date(value: Any, label: str | None = None) -> date | None:
    raw = str(value or "").strip()
    if raw and raw != "-":
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    label = (label or "").strip()
    for fmt in ("%m/%d/%Y", "%-m/%-d/%Y"):
        try:
            return datetime.strptime(label, fmt).date()
        except ValueError:
            continue
    return None


def parse_int(value: Any, label: str | None = None) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    raw = str(value if value not in (None, "") else label or "").strip().replace(",", "")
    if not raw or raw == "-":
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    month_lengths = [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return date(year, month, min(start.day, month_lengths[month - 1]))


def window_for(employees: int | None) -> tuple[str, int, int]:
    if employees is None:
        return "Unknown size", 4, 8
    if employees < EMPLOYEE_THRESHOLD:
        return f"<{EMPLOYEE_THRESHOLD} employees", 4, 8
    return f"{EMPLOYEE_THRESHOLD}+ employees", 6, 12


def rolling_window_bounds(today: date, start_month: int, end_month: int) -> tuple[date, date]:
    """Return inclusive calendar-month bounds relative to the current month."""
    current_month = today.replace(day=1)
    start = add_months(current_month, start_month)
    month_after_window = add_months(current_month, end_month + 1)
    end = month_after_window.fromordinal(month_after_window.toordinal() - 1)
    return start, end


def chunks(values: list[str], size: int = 100) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def open_opportunity_accounts(base: str, headers: dict[str, str], account_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    open_by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    clean_ids = sorted({account_id for account_id in account_ids if account_id})
    for batch in chunks(clean_ids):
        id_list = ",".join(f"'{account_id}'" for account_id in batch)
        records = sf_query(
            base,
            headers,
            f"""
            SELECT Id, Name, AccountId, StageName, Amount, CloseDate, Owner.Name
            FROM Opportunity
            WHERE IsClosed = false
              AND AccountId IN ({id_list})
            ORDER BY CloseDate ASC, Name ASC
            """,
        )
        for record in records:
            open_by_account[record.get("AccountId") or ""].append(record)
    return open_by_account


def live_account_details(base: str, headers: dict[str, str], account_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch current Account owner and last activity so report-cached data cannot go stale."""
    details: dict[str, dict[str, Any]] = {}
    clean_ids = sorted({account_id for account_id in account_ids if account_id})
    for batch in chunks(clean_ids):
        id_list = ",".join(f"'{account_id}'" for account_id in batch)
        records = sf_query(
            base,
            headers,
            f"""
            SELECT Id, Owner.Name, SDR_Owner__c, LastActivityDate,
                   PSA_Platform__c, Billing_Platform__c
            FROM Account
            WHERE Id IN ({id_list})
            """,
        )
        for record in records:
            details[record.get("Id") or ""] = {
                "owner": (record.get("Owner") or {}).get("Name") or "Unassigned",
                "sdr_owner": record.get("SDR_Owner__c") or "Unassigned",
                "last_activity_date": parse_date(record.get("LastActivityDate")),
                "psa_platform": record.get("PSA_Platform__c") or "Unknown",
                "billing_platform": record.get("Billing_Platform__c") or "Unknown",
            }
    return details


def recent_contact_tasks(base: str, headers: dict[str, str], account_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Return the newest qualifying task per account from the trailing 60 days."""
    contacted: dict[str, dict[str, Any]] = {}
    clean_ids = sorted({account_id for account_id in account_ids if account_id})
    for batch in chunks(clean_ids):
        id_list = ",".join(f"'{account_id}'" for account_id in batch)
        records = sf_query(
            base,
            headers,
            f"""
            SELECT Id, AccountId, Subject, ActivityDate, CreatedDate
            FROM Task
            WHERE AccountId IN ({id_list})
              AND ActivityDate = LAST_N_DAYS:60
            ORDER BY ActivityDate DESC, CreatedDate DESC
            """,
        )
        for record in records:
            subject = record.get("Subject") or ""
            lowered = subject.lower()
            if "[in]" not in lowered and "[in}" not in lowered and "contact" not in lowered:
                continue
            account_id = record.get("AccountId") or ""
            if account_id and account_id not in contacted:
                contacted[account_id] = record
    return contacted


def fetch_report_rows(base: str, headers: dict[str, str], today: date) -> tuple[list[Row], dict[str, Any]]:
    response = requests.get(
        f"{base}/services/data/v59.0/analytics/reports/{SOURCE_REPORT_ID}",
        headers=headers,
        params={"includeDetails": "true"},
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    columns = payload.get("reportMetadata", {}).get("detailColumns") or []
    expected = ["Account.PSA_Platform__c", "USERS.NAME", "ACCOUNT.NAME", "EMPLOYEES", "DUE_DATE", "TYPE"]
    if columns[:6] != expected:
        raise RuntimeError(f"Unexpected report columns: {columns}")

    rows: list[Row] = []
    source_rows = 0
    skipped_past = 0
    skipped_outside_window = 0
    skipped_no_date = 0
    skipped_under_minimum_employees = 0
    seen: set[tuple[str, date]] = set()
    window_start, window_end = rolling_window_bounds(today, 4, 12)

    for fact_key, fact in (payload.get("factMap") or {}).items():
        if not fact_key.endswith("!T"):
            continue
        for raw_row in fact.get("rows") or []:
            cells = raw_row.get("dataCells") or []
            if len(cells) < 6:
                continue
            source_rows += 1
            competitor = cells[0].get("label") or ""
            owner = cells[1].get("label") or ""
            account_name = cells[2].get("label") or ""
            account_id = cells[2].get("recordId") or cells[2].get("value") or ""
            employees = parse_int(cells[3].get("value"), cells[3].get("label"))
            contract_date = parse_date(cells[4].get("value"), cells[4].get("label"))
            status = cells[5].get("label") or ""
            if not contract_date:
                skipped_no_date += 1
                continue
            key = (account_id or account_name, contract_date)
            if key in seen:
                continue
            seen.add(key)
            days_until = (contract_date - today).days
            segment, window_start_month, window_months = window_for(employees)
            account_window_start, account_window_end = rolling_window_bounds(today, window_start_month, window_months)
            if contract_date < account_window_start:
                skipped_past += 1
                continue
            if contract_date > account_window_end:
                skipped_outside_window += 1
                continue
            include_reason = f"{window_start_month}-{window_months} months"
            rows.append(
                Row(
                    account_id=account_id,
                    account_name=account_name,
                    owner=owner or "Unassigned",
                    competitor=competitor or "Unknown",
                    employees=employees,
                    contract_end_date=contract_date,
                    status=status,
                    segment=segment,
                    window_months=window_months,
                    include_reason=include_reason,
                    days_until=days_until,
                    source_group=fact_key,
                )
            )

    direct_window_rows = sf_query(
        base,
        headers,
        f"""
        SELECT Id, Name, Owner.Name, PSA_Platform__c, Billing_Platform__c,
               NumberOfEmployees, Competitor_Contract_End_Date__c, Type
        FROM Account
        WHERE Competitor_Contract_End_Date__c >= {window_start.isoformat()}
          AND Competitor_Contract_End_Date__c <= {window_end.isoformat()}
          AND Type IN ('Cold Prospect', 'Warm Prospect')
        ORDER BY Competitor_Contract_End_Date__c ASC, Owner.Name ASC, Name ASC
        LIMIT 2000
        """,
    )
    direct_window_included = 0
    for account in direct_window_rows:
        contract_date = parse_date(account.get("Competitor_Contract_End_Date__c"))
        if not contract_date:
            continue
        key = (account.get("Id") or account.get("Name") or "", contract_date)
        if key in seen:
            continue
        seen.add(key)
        days_until = (contract_date - today).days
        employees = parse_int(account.get("NumberOfEmployees"))
        segment, window_start_month, window_months = window_for(employees)
        account_window_start, account_window_end = rolling_window_bounds(today, window_start_month, window_months)
        if contract_date < account_window_start or contract_date > account_window_end:
            continue
        owner = (account.get("Owner") or {}).get("Name") or "Unassigned"
        rows.append(
            Row(
                account_id=account.get("Id") or "",
                account_name=account.get("Name") or "",
                owner=owner,
                competitor=account.get("PSA_Platform__c") or "Unknown",
                employees=employees,
                contract_end_date=contract_date,
                status=account.get("Type") or "",
                segment=segment,
                window_months=window_months,
                include_reason=f"{window_start_month}-{window_months} months",
                days_until=days_until,
                source_group="direct_segment_window_account_query",
                billing_platform=account.get("Billing_Platform__c") or "Unknown",
            )
        )
        direct_window_included += 1

    rows_before_employee_filter = len(rows)
    rows = [row for row in rows if row.employees is None or row.employees >= MIN_EMPLOYEES]
    skipped_under_minimum_employees = rows_before_employee_filter - len(rows)

    account_details = live_account_details(base, headers, [row.account_id for row in rows])
    ownership_changes = sum(
        1 for row in rows if row.account_id in account_details and account_details[row.account_id]["owner"] != row.owner
    )
    rows = [
        replace(
            row,
            owner=account_details.get(row.account_id, {}).get("owner", row.owner),
            competitor=account_details.get(row.account_id, {}).get("psa_platform", row.competitor),
            billing_platform=account_details.get(row.account_id, {}).get("billing_platform", row.billing_platform),
            sdr_owner=account_details.get(row.account_id, {}).get("sdr_owner", "Unassigned"),
            last_activity_date=account_details.get(row.account_id, {}).get("last_activity_date"),
        )
        for row in rows
    ]

    contact_tasks = recent_contact_tasks(base, headers, [row.account_id for row in rows])
    rows = [
        replace(
            row,
            contacted_last_60_days=row.account_id in contact_tasks,
            contact_task_subject=(contact_tasks.get(row.account_id) or {}).get("Subject"),
            contact_task_date=parse_date((contact_tasks.get(row.account_id) or {}).get("ActivityDate")),
        )
        for row in rows
    ]

    open_opps_by_account = open_opportunity_accounts(base, headers, [row.account_id for row in rows])
    rows = [
        replace(row, open_opportunities=tuple(open_opps_by_account.get(row.account_id, [])))
        for row in rows
    ]
    open_opp_rows = sum(1 for row in rows if row.open_opportunities)
    open_opp_accounts = len(open_opps_by_account)
    rows_before_owner_filter = len(rows)
    rows = [row for row in rows if row.owner not in EXCLUDED_OWNERS]
    excluded_owner_rows = rows_before_owner_filter - len(rows)

    metadata = {
        "source_report_id": SOURCE_REPORT_ID,
        "source_report_url": SOURCE_REPORT_URL,
        "source_rows": source_rows,
        "included_rows": len(rows),
        "skipped_no_date": skipped_no_date,
        "skipped_past": skipped_past,
        "skipped_outside_window": skipped_outside_window,
        "skipped_under_minimum_employees": skipped_under_minimum_employees,
        "direct_window_source_rows": len(direct_window_rows),
        "direct_window_included": direct_window_included,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "open_opp_rows": open_opp_rows,
        "open_opp_accounts": open_opp_accounts,
        "excluded_owner_rows": excluded_owner_rows,
        "live_accounts_checked": len(account_details),
        "ownership_changes_applied": ownership_changes,
        "contacted_last_60_days_accounts": sum(1 for row in rows if row.contacted_last_60_days),
        "excluded_owners": sorted(EXCLUDED_OWNERS),
        "open_opportunity_accounts": {
            account_id: [
                {
                    "id": opp.get("Id"),
                    "name": opp.get("Name"),
                    "stage": opp.get("StageName"),
                    "amount": opp.get("Amount"),
                    "close_date": opp.get("CloseDate"),
                    "owner": (opp.get("Owner") or {}).get("Name"),
                }
                for opp in opps
            ]
            for account_id, opps in sorted(open_opps_by_account.items())
        },
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "as_of": today.isoformat(),
        "report_name": payload.get("reportName") or payload.get("attributes", {}).get("reportName") or "Expiring Contracts",
    }
    return rows, metadata


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def fmt_date(value: date) -> str:
    return value.strftime("%b %-d, %Y")


def fmt_int(value: int | None) -> str:
    return "Unknown" if value is None else f"{value:,}"


def fmt_currency(value: float | int | None) -> str:
    return f"${float(value or 0):,.0f}"


def urgency(days: int) -> str:
    if days <= 30:
        return "urgent"
    if days <= 90:
        return "soon"
    if days <= 180:
        return "watch"
    return "future"


def urgency_label(days: int) -> str:
    if days == 0:
        return '<span class="badge urgent">Today</span>'
    if days <= 30:
        return f'<span class="badge urgent">{days}d</span>'
    if days <= 90:
        return f'<span class="badge soon">{days}d</span>'
    if days <= 180:
        return f'<span class="badge watch">{days}d</span>'
    return f'<span class="badge future">{days}d</span>'


def segment_class(segment: str) -> str:
    if segment == f"<{EMPLOYEE_THRESHOLD} employees":
        return "small-segment"
    if segment == f"{EMPLOYEE_THRESHOLD}+ employees":
        return "large-segment"
    return "unknown-segment"


def row_to_dict(row: Row) -> dict[str, Any]:
    return {
        "account_id": row.account_id,
        "account_name": row.account_name,
        "owner": row.owner,
        "sdr_owner": row.sdr_owner,
        "competitor": row.competitor,
        "billing_platform": row.billing_platform,
        "employees": row.employees,
        "contract_end_date": row.contract_end_date.isoformat(),
        "status": row.status,
        "segment": row.segment,
        "window_months": row.window_months,
        "include_reason": row.include_reason,
        "days_until": row.days_until,
        "last_activity_date": row.last_activity_date.isoformat() if row.last_activity_date else None,
        "contacted_last_60_days": row.contacted_last_60_days,
        "contact_task_subject": row.contact_task_subject,
        "contact_task_date": row.contact_task_date.isoformat() if row.contact_task_date else None,
        "open_opportunities": [
            {
                "id": opp.get("Id"),
                "name": opp.get("Name"),
                "stage": opp.get("StageName"),
                "amount": opp.get("Amount"),
                "close_date": opp.get("CloseDate"),
                "owner": (opp.get("Owner") or {}).get("Name"),
            }
            for opp in row.open_opportunities
        ],
    }


def owner_section(owner: str, owner_rows: list[Row]) -> str:
    owner_rows = sorted(owner_rows, key=lambda row: (row.days_until, row.account_name))
    urgent_count = sum(1 for row in owner_rows if row.days_until <= 30)
    soon_count = sum(1 for row in owner_rows if 30 < row.days_until <= 90)
    small_count = sum(1 for row in owner_rows if row.segment == f"<{EMPLOYEE_THRESHOLD} employees")
    large_count = sum(1 for row in owner_rows if row.segment == f"{EMPLOYEE_THRESHOLD}+ employees")
    section_id = re.sub(r"[^a-z0-9]+", "-", owner.lower()).strip("-") or "unassigned"
    rows_html = []
    for row in owner_rows:
        link = f"https://rev-io.my.salesforce.com/{esc(row.account_id)}" if row.account_id else "#"
        size_note = f"{row.segment} / {row.include_reason}"
        if row.open_opportunities:
            opp_links = []
            for opp in row.open_opportunities:
                opp_url = f"https://rev-io.my.salesforce.com/{esc(opp.get('Id') or '')}"
                opp_links.append(
                    f'<a class="opp-link" href="{opp_url}" target="_blank">{esc(opp.get("Name") or "Open opportunity")}</a>'
                    f'<div class="subtext">{esc(opp.get("StageName") or "No stage")} · closes {esc(opp.get("CloseDate") or "TBD")}</div>'
                )
            opportunity_html = f'<span class="opp-badge yes">Yes · {len(row.open_opportunities)}</span>{"".join(opp_links)}'
        else:
            opportunity_html = '<span class="opp-badge no">No</span>'
        last_activity_html = fmt_date(row.last_activity_date) if row.last_activity_date else '<span class="never">No activity</span>'
        if row.contacted_last_60_days:
            contacted_html = '<span class="opp-badge yes">Yes</span>'
            contacted_html += f'<div class="subtext">{fmt_date(row.contact_task_date) if row.contact_task_date else ""} · {esc(row.contact_task_subject or "")}</div>'
        else:
            contacted_html = '<span class="opp-badge no">No</span>'
        rows_html.append(
            f"""
          <tr class="row-{urgency(row.days_until)}">
            <td>
              <a class="account-link" href="{link}" target="_blank">{esc(row.account_name)}</a>
              <div class="subtext">{esc(row.status or 'No status')}</div>
            </td>
            <td>{esc(row.competitor)}</td>
            <td>{esc(row.billing_platform)}</td>
            <td>{fmt_int(row.employees)}</td>
            <td><span class="segment {segment_class(row.segment)}">{esc(size_note)}</span></td>
            <td>{opportunity_html}</td>
            <td>{last_activity_html}</td>
            <td>{contacted_html}</td>
            <td>{fmt_date(row.contract_end_date)}</td>
            <td>{urgency_label(row.days_until)}</td>
          </tr>"""
        )
    return f"""
    <details class="owner-section" id="owner-{section_id}">
      <summary class="owner-header">
        <div>
          <h2>{esc(owner)}</h2>
          <p>{len(owner_rows)} accounts · {small_count} below {EMPLOYEE_THRESHOLD} · {large_count} {EMPLOYEE_THRESHOLD}+</p>
        </div>
        <div class="owner-pills">
          <span>{urgent_count} next 30d</span>
          <span>{soon_count} next 90d</span>
        </div>
      </summary>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Account</th>
              <th>PSA Platform</th>
              <th>Billing Platform</th>
              <th>Employees</th>
              <th>Rule</th>
              <th>Open Opportunity</th>
              <th>Last Activity</th>
              <th>Contacted last 60 days?</th>
              <th>Contract End</th>
              <th>Timing</th>
            </tr>
          </thead>
          <tbody>{''.join(rows_html)}</tbody>
        </table>
      </div>
    </details>"""


def sdr_section(sdr_owner: str, sdr_rows: list[Row]) -> str:
    sdr_rows = sorted(sdr_rows, key=lambda row: (row.days_until, row.account_name))
    section_id = re.sub(r"[^a-z0-9]+", "-", sdr_owner.lower()).strip("-") or "unassigned"
    rows_html = []
    for row in sdr_rows:
        account_url = f"https://rev-io.my.salesforce.com/{esc(row.account_id)}" if row.account_id else "#"
        opp_count = len(row.open_opportunities)
        pipeline = sum(float(opp.get("Amount") or 0) for opp in row.open_opportunities)
        rows_html.append(
            f"<tr><td><a class=\"account-link\" href=\"{account_url}\" target=\"_blank\">{esc(row.account_name)}</a></td>"
            f"<td>{esc(row.owner)}</td><td>{esc(row.competitor)}</td><td>{esc(row.billing_platform)}</td><td>{fmt_date(row.contract_end_date)}</td>"
            f"<td>{opp_count}</td><td>{fmt_currency(pipeline)}</td>"
            f"<td>{fmt_date(row.last_activity_date) if row.last_activity_date else '<span class=\"never\">No activity</span>'}</td></tr>"
        )
    return f"""
    <details class="owner-section sdr-detail" id="sdr-{section_id}">
      <summary class="owner-header"><div><h2>{esc(sdr_owner)}</h2><p>{len(sdr_rows)} assigned accounts</p></div></summary>
      <div class="table-wrap"><table class="sdr-table"><thead><tr><th>Account</th><th>Account Owner</th><th>PSA Platform</th><th>Billing Platform</th><th>Contract End</th><th>Open Opps</th><th>Pipeline</th><th>Last Activity</th></tr></thead><tbody>{''.join(rows_html)}</tbody></table></div>
    </details>"""


def render_html(rows: list[Row], metadata: dict[str, Any]) -> str:
    rows = sorted(rows, key=lambda row: (row.days_until, row.owner, row.account_name))
    by_owner: dict[str, list[Row]] = defaultdict(list)
    by_sdr: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        by_owner[row.owner].append(row)
        by_sdr[row.sdr_owner].append(row)

    competitor_counts = Counter(row.competitor for row in rows)
    segment_counts = Counter(row.segment for row in rows)
    urgent_count = sum(1 for row in rows if row.days_until <= 30)
    soon_count = sum(1 for row in rows if 30 < row.days_until <= 90)
    small_count = segment_counts[f"<{EMPLOYEE_THRESHOLD} employees"]
    large_count = segment_counts[f"{EMPLOYEE_THRESHOLD}+ employees"]
    unknown_count = segment_counts["Unknown size"]
    open_opp_count = sum(1 for row in rows if row.open_opportunities)
    unique_opportunities: dict[str, tuple[dict[str, Any], Row]] = {}
    for row in rows:
        for opp in row.open_opportunities:
            opp_key = str(opp.get("Id") or f"{row.account_id}:{opp.get('Name')}:{opp.get('CloseDate')}")
            unique_opportunities[opp_key] = (opp, row)
    pipeline_amount = sum(float(opp.get("Amount") or 0) for opp, _ in unique_opportunities.values())
    pipeline_by_stage: dict[str, dict[str, float | int]] = defaultdict(lambda: {"count": 0, "amount": 0.0})
    closing_90_count = 0
    closing_90_amount = 0.0
    as_of_date = date.fromisoformat(metadata["as_of"])
    close_90_end = as_of_date.fromordinal(as_of_date.toordinal() + 90)
    for opp, _ in unique_opportunities.values():
        stage = str(opp.get("StageName") or "No stage")
        amount = float(opp.get("Amount") or 0)
        pipeline_by_stage[stage]["count"] += 1
        pipeline_by_stage[stage]["amount"] += amount
        close_date = parse_date(opp.get("CloseDate"))
        if close_date and as_of_date <= close_date <= close_90_end:
            closing_90_count += 1
            closing_90_amount += amount
    pipeline_stage_cards = "".join(
        f'<div class="stage-card"><span>{esc(stage)}</span><b>{values["count"]} opp{("" if values["count"] == 1 else "s")}</b><strong>{fmt_currency(values["amount"])}</strong></div>'
        for stage, values in sorted(
            pipeline_by_stage.items(),
            key=lambda item: (-float(item[1]["amount"]), -int(item[1]["count"]), item[0]),
        )
    ) or '<p class="subtext">No open opportunities for accounts in the current contract window.</p>'
    top_competitors = competitor_counts.most_common(8)

    owners_sorted = sorted(
        by_owner,
        key=lambda owner: (
            min(row.days_until for row in by_owner[owner]),
            owner,
        ),
    )
    sdr_owners_sorted = sorted(by_sdr, key=lambda sdr: (-len(by_sdr[sdr]), sdr))
    sdr_owner_cards = []
    for sdr_owner in sdr_owners_sorted:
        owner_rows = by_sdr[sdr_owner]
        section_id = re.sub(r"[^a-z0-9]+", "-", sdr_owner.lower()).strip("-") or "unassigned"
        owner_opps: dict[str, dict[str, Any]] = {}
        for row in owner_rows:
            for opp in row.open_opportunities:
                key = str(opp.get("Id") or f"{row.account_id}:{opp.get('Name')}:{opp.get('CloseDate')}")
                owner_opps[key] = opp
        owner_pipeline = sum(float(opp.get("Amount") or 0) for opp in owner_opps.values())
        owner_next_90 = sum(1 for row in owner_rows if row.days_until <= 90)
        sdr_owner_cards.append(
            f'<a class="sdr-card" href="#sdr-{section_id}" '
            f'onclick="document.getElementById(\'sdr-{section_id}\').open=true">'
            f'<span class="sdr-name">{esc(sdr_owner)}</span>'
            f'<strong>{len(owner_rows)} accounts</strong>'
            f'<div><b>{owner_next_90}</b> expire ≤90d <b>{len(owner_opps)}</b> open opps</div>'
            f'<small>{fmt_currency(owner_pipeline)} pipeline</small></a>'
        )
    sdr_owner_grid = "".join(sdr_owner_cards)
    sdr_sections = "".join(sdr_section(sdr, by_sdr[sdr]) for sdr in sdr_owners_sorted)
    nav = " ".join(
        f'<a href="#owner-{re.sub(r"[^a-z0-9]+", "-", owner.lower()).strip("-") or "unassigned"}" onclick="document.getElementById(\'owner-{re.sub(r"[^a-z0-9]+", "-", owner.lower()).strip("-") or "unassigned"}\').open=true">{esc(owner.split()[0])}</a>'
        for owner in owners_sorted
    )
    sections = "".join(owner_section(owner, by_owner[owner]) for owner in owners_sorted)
    competitor_bars = "".join(
        f'<div class="bar-row"><span>{esc(name)}</span><b>{count}</b><i style="width:{(count / max(1, top_competitors[0][1])) * 100:.1f}%"></i></div>'
        for name, count in top_competitors
    )

    generated = datetime.now(timezone.utc).strftime("%b %-d, %Y %-I:%M %p UTC")
    as_of = date.fromisoformat(metadata["as_of"]).strftime("%b %-d, %Y")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Expiring Competitor Contracts</title>
<style>
:root {{
  --bg:#f6f7fb;
  --ink:#1d2433;
  --muted:#657086;
  --line:#d9deea;
  --panel:#ffffff;
  --panel2:#eef2f8;
  --blue:#2854a3;
  --cyan:#177e89;
  --gold:#b7791f;
  --red:#b42318;
  --green:#2f7d32;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font-family:Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; font-size:14px; }}
a {{ color:var(--blue); }}
.shell {{ max-width:1480px; margin:0 auto; padding:22px; }}
header {{ display:grid; grid-template-columns:1.2fr .8fr; gap:18px; align-items:end; padding:22px 0 18px; border-bottom:1px solid var(--line); }}
.eyebrow {{ color:var(--cyan); text-transform:uppercase; font-size:12px; font-weight:800; letter-spacing:.08em; }}
h1 {{ margin:4px 0 8px; font-size:34px; line-height:1.06; letter-spacing:0; }}
.lede {{ max-width:840px; margin:0; color:var(--muted); font-size:15px; line-height:1.45; }}
.meta {{ text-align:right; color:var(--muted); font-size:12px; line-height:1.5; }}
.kpis {{ display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:10px; margin:18px 0; }}
.kpi {{ background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:14px; }}
.kpi span {{ display:block; color:var(--muted); font-size:12px; font-weight:700; text-transform:uppercase; }}
.kpi b {{ display:block; font-size:28px; margin-top:4px; }}
.pipeline-summary {{ margin:0 0 18px; padding:16px; background:linear-gradient(135deg,#172554,#2854a3); color:#fff; border-radius:10px; box-shadow:0 8px 24px rgba(40,84,163,.14); }}
.pipeline-heading {{ display:flex; justify-content:space-between; align-items:flex-end; gap:16px; margin-bottom:13px; }}
.pipeline-heading h2 {{ margin:0; font-size:20px; }}
.pipeline-heading p {{ margin:3px 0 0; color:#dbeafe; font-size:12px; }}
.pipeline-totals {{ display:flex; gap:18px; flex-wrap:wrap; text-align:right; }}
.pipeline-total span {{ display:block; color:#bfdbfe; font-size:11px; font-weight:800; text-transform:uppercase; letter-spacing:.05em; }}
.pipeline-total b {{ display:block; font-size:22px; margin-top:2px; }}
.stage-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(155px,1fr)); gap:8px; }}
.stage-card {{ padding:10px 12px; border:1px solid rgba(255,255,255,.18); border-radius:8px; background:rgba(255,255,255,.09); }}
.stage-card span {{ display:block; color:#dbeafe; font-size:11px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
.stage-card b {{ display:block; margin-top:5px; font-size:14px; }}
.stage-card strong {{ display:block; margin-top:2px; font-size:18px; }}
.sdr-summary {{ margin:0 0 18px; }}
.sdr-summary-head {{ display:flex; justify-content:space-between; align-items:end; gap:12px; margin-bottom:9px; }}
.sdr-summary-head h2 {{ margin:0; font-size:20px; }}
.sdr-summary-head p {{ margin:2px 0 0; color:var(--muted); font-size:12px; }}
.sdr-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:9px; }}
.sdr-card {{ display:block; padding:12px; color:var(--ink); text-decoration:none; background:var(--panel); border:1px solid var(--line); border-radius:8px; transition:transform .12s ease,border-color .12s ease,box-shadow .12s ease; }}
.sdr-card:hover {{ transform:translateY(-1px); border-color:#9db3dc; box-shadow:0 5px 14px rgba(40,84,163,.10); }}
.sdr-name {{ display:block; color:var(--blue); font-size:13px; font-weight:850; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
.sdr-card strong {{ display:block; margin-top:5px; font-size:21px; }}
.sdr-card div {{ display:flex; justify-content:space-between; gap:8px; margin-top:7px; color:var(--muted); font-size:11px; }}
.sdr-card div b {{ color:var(--ink); }}
.sdr-card small {{ display:block; margin-top:5px; color:var(--green); font-size:12px; font-weight:800; }}
.sdr-details {{ display:grid; gap:9px; margin-top:10px; }}
.sdr-table {{ min-width:900px; }}
.grid {{ display:grid; grid-template-columns:340px 1fr; gap:16px; align-items:start; }}
.side {{ position:sticky; top:12px; display:grid; gap:12px; }}
.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:14px; }}
.panel h2 {{ margin:0 0 10px; font-size:15px; }}
.rule-list {{ display:grid; gap:8px; color:var(--muted); }}
.rule-list b {{ color:var(--ink); }}
.nav {{ display:flex; flex-wrap:wrap; gap:6px; }}
.nav a {{ text-decoration:none; border:1px solid var(--line); background:var(--panel2); color:var(--ink); border-radius:999px; padding:4px 9px; font-size:12px; font-weight:700; }}
.bar-row {{ position:relative; display:grid; grid-template-columns:1fr auto; gap:8px; padding:7px 0; border-bottom:1px solid #edf0f6; overflow:hidden; }}
.bar-row:last-child {{ border-bottom:0; }}
.bar-row span,.bar-row b {{ position:relative; z-index:1; }}
.bar-row i {{ position:absolute; left:0; bottom:4px; height:6px; border-radius:99px; background:rgba(23,126,137,.18); }}
.main {{ display:grid; gap:14px; }}
.section-heading h2 {{ margin:0; font-size:20px; }}
.section-heading p {{ margin:2px 0 0; color:var(--muted); font-size:12px; }}
.owner-section {{ background:var(--panel); border:1px solid var(--line); border-radius:8px; overflow:hidden; }}
.owner-header {{ display:flex; align-items:center; justify-content:space-between; gap:12px; padding:13px 44px 13px 15px; background:linear-gradient(180deg,#fff,#f7f9fd); cursor:pointer; position:relative; list-style:none; }}
.owner-header::-webkit-details-marker {{ display:none; }}
.owner-header::after {{ content:'+'; position:absolute; right:16px; top:50%; transform:translateY(-50%); width:22px; height:22px; border:1px solid var(--line); border-radius:50%; display:grid; place-items:center; color:var(--blue); font-size:18px; font-weight:800; line-height:1; background:#fff; }}
.owner-section[open] .owner-header {{ border-bottom:1px solid var(--line); }}
.owner-section[open] .owner-header::after {{ content:'−'; }}
.owner-header:hover {{ background:#f2f5fb; }}
.owner-header h2 {{ margin:0; font-size:18px; }}
.owner-header p {{ margin:2px 0 0; color:var(--muted); font-size:12px; }}
.owner-pills {{ display:flex; gap:6px; flex-wrap:wrap; justify-content:flex-end; }}
.owner-pills span {{ border:1px solid var(--line); border-radius:99px; padding:3px 8px; color:var(--muted); font-size:12px; font-weight:700; background:#fff; }}
.table-wrap {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; min-width:1180px; }}
th {{ text-align:left; font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); padding:9px 12px; border-bottom:1px solid var(--line); white-space:nowrap; }}
td {{ padding:10px 12px; border-bottom:1px solid #edf0f6; vertical-align:middle; }}
tbody tr:last-child td {{ border-bottom:0; }}
.account-link {{ font-weight:800; text-decoration:none; }}
.opp-link {{ display:block; margin-top:5px; font-weight:750; text-decoration:none; white-space:nowrap; }}
.opp-badge {{ display:inline-block; border-radius:99px; padding:3px 8px; font-size:12px; font-weight:800; white-space:nowrap; }}
.opp-badge.yes {{ background:#dcfae6; color:#176b32; }}
.opp-badge.no {{ background:#eef2f8; color:#657086; }}
.never {{ color:var(--muted); font-style:italic; }}
.subtext {{ color:var(--muted); font-size:12px; margin-top:2px; }}
.segment,.badge {{ display:inline-block; border-radius:99px; padding:3px 8px; font-size:12px; font-weight:800; white-space:nowrap; }}
.segment {{ background:#eef2f8; color:#334155; border:1px solid #d7deeb; }}
.small-segment {{ background:#e9f7f2; color:#116149; border-color:#b7e4d4; }}
.large-segment {{ background:#e9eefb; color:#24488f; border-color:#c3d0f3; }}
.unknown-segment {{ background:#fff7ed; color:#9a3412; border-color:#fed7aa; }}
.urgent {{ background:#fee4e2; color:var(--red); }}
.soon {{ background:#fef0c7; color:var(--gold); }}
.watch {{ background:#dcfae6; color:var(--green); }}
.future {{ background:#e0f2fe; color:#075985; }}
.row-urgent {{ box-shadow:inset 4px 0 0 var(--red); }}
.row-soon {{ box-shadow:inset 4px 0 0 var(--gold); }}
.row-watch {{ box-shadow:inset 4px 0 0 var(--green); }}
.row-future {{ box-shadow:inset 4px 0 0 #0284c7; }}
footer {{ color:var(--muted); font-size:12px; padding:18px 0 6px; }}
@media (max-width:980px) {{
  .shell {{ padding:14px; }}
  header,.grid {{ grid-template-columns:1fr; }}
  .meta {{ text-align:left; }}
  .kpis {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }}
  .side {{ position:static; }}
}}
</style>
</head>
<body>
<div class="shell">
  <header>
    <div>
      <div class="eyebrow">Salesforce Contract Timing</div>
      <h1>Expiring Competitor Contracts</h1>
    </div>
    <div class="meta">
      Generated {esc(generated)}<br>
      As of {esc(as_of)}<br>
      <a href="{esc(SOURCE_REPORT_URL)}">Source Salesforce report</a>
    </div>
  </header>

  <section class="kpis">
    <div class="kpi"><span>Accounts In Window</span><b>{len(rows)}</b></div>
    <div class="kpi"><span>Next 30 Days</span><b>{urgent_count}</b></div>
    <div class="kpi"><span>31-90 Days</span><b>{soon_count}</b></div>
    <div class="kpi"><span>&lt;{EMPLOYEE_THRESHOLD} Employees</span><b>{small_count}</b></div>
    <div class="kpi"><span>Open Opportunities</span><b>{open_opp_count}</b></div>
  </section>

  <section class="pipeline-summary">
    <div class="pipeline-heading">
      <div>
        <h2>Open Pipeline for Expiring-Contract Accounts</h2>
        <p>Only open Salesforce opportunities tied to accounts currently visible on this dashboard.</p>
      </div>
      <div class="pipeline-totals">
        <div class="pipeline-total"><span>Open Opportunities</span><b>{len(unique_opportunities)}</b></div>
        <div class="pipeline-total"><span>Accounts</span><b>{open_opp_count}</b></div>
        <div class="pipeline-total"><span>Total Pipeline</span><b>{fmt_currency(pipeline_amount)}</b></div>
        <div class="pipeline-total"><span>Closing ≤90 Days</span><b>{closing_90_count} · {fmt_currency(closing_90_amount)}</b></div>
      </div>
    </div>
    <div class="stage-grid">{pipeline_stage_cards}</div>
  </section>

  <div class="grid">
    <aside class="side">
      <section class="panel">
        <h2>Rules</h2>
        <div class="rule-list">
          <div><b>Contract expiration windows:</b> accounts under {EMPLOYEE_THRESHOLD} employees: 4-8 months; accounts with {EMPLOYEE_THRESHOLD}+ employees: 6-12 months.</div>
          <div><b>Current overall range:</b> {esc(fmt_date(date.fromisoformat(metadata["window_start"])))} through {esc(fmt_date(date.fromisoformat(metadata["window_end"])))}, with each account filtered by its size-based window.</div>
          <div><b>Monthly rollover:</b> both windows roll automatically on the first day of each month.</div>
          <div><b>Minimum size:</b> accounts with a known employee count below {MIN_EMPLOYEES} are excluded. Current excluded count: {metadata["skipped_under_minimum_employees"]}</div>
          <div><b>Open opportunities:</b> retained and displayed with opportunity name, stage, close date, and a direct Salesforce link. Current count: {metadata["open_opp_accounts"]} accounts</div>
          <div><b>Last activity:</b> Salesforce Account Last Activity Date; blank values display as “No activity.”</div>
          <div><b>Owner exclusions:</b> Ardit Berdyna and Ryan Koontz are excluded. Current excluded count: {metadata["excluded_owner_rows"]}</div>
          <div><b>Unknown employees:</b> included on the 4-8 month rule and counted separately. Current unknown count: {unknown_count}</div>
        </div>
      </section>
      <section class="panel">
        <h2>Top Competitors</h2>
        {competitor_bars or '<p class="subtext">No rows in window.</p>'}
      </section>
      <section class="panel">
        <h2>AE Owners</h2>
        <div class="nav">{nav}</div>
      </section>
    </aside>
    <main class="main">
      <div class="section-heading"><h2>AE Ownership</h2><p>Accounts grouped by Salesforce Account Owner. Expand an AE to review their assigned accounts.</p></div>
      {sections or '<section class="owner-section"><div class="owner-header"><div><h2>No accounts in window</h2><p>The report returned no matching contract dates for the current rules.</p></div></div></section>'}
    </main>
  </div>

  <section class="sdr-summary">
    <div class="sdr-summary-head">
      <div><h2>SDR Ownership</h2><p>Based on Salesforce Account.SDR Owner. Click any SDR to expand the exact accounts tagged with their name.</p></div>
    </div>
    <div class="sdr-grid">{sdr_owner_grid}</div>
    <div class="sdr-details">{sdr_sections}</div>
  </section>
  <footer>
    Source report rows: {metadata["source_rows"]}. Direct rolling-window rows: {metadata["direct_window_source_rows"]}. Accounts with open opportunities: {metadata["open_opp_accounts"]}. Excluded below {MIN_EMPLOYEES} employees: {metadata["skipped_under_minimum_employees"]}. Excluded by owner: {metadata["excluded_owner_rows"]}. Skipped beyond the rolling window: {metadata["skipped_outside_window"]}. Skipped from prior months: {metadata["skipped_past"]}. Skipped missing dates: {metadata["skipped_no_date"]}.
  </footer>
</div>
</body>
</html>"""


def run(cmd: list[str], cwd: Path = WORKSPACE, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, check=False)
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    if result.returncode:
        raise RuntimeError(f"{' '.join(cmd)} exited {result.returncode}")
    return result.stdout


def publish(files: list[Path]) -> str | None:
    tmp_parent = Path(tempfile.mkdtemp(prefix="expiring-contracts-publish."))
    worktree = tmp_parent / "worktree"
    env = os.environ.copy()
    ssh_key = Path("/home/openclaw/.openclaw/ssh/id_ed25519")
    if ssh_key.exists():
        env["GIT_SSH_COMMAND"] = f"ssh -i {ssh_key} -o StrictHostKeyChecking=no"
    try:
        run(["git", "fetch", "robin-decks", "master"], env=env)
        run(["git", "worktree", "add", str(worktree), "FETCH_HEAD"], env=env)
        for file in files:
            shutil.copy2(file, worktree / file.name)
        run(["git", "config", "user.name", "Robin"], cwd=worktree, env=env)
        run(["git", "config", "user.email", "robin@rev.io"], cwd=worktree, env=env)
        run(["git", "add", *[file.name for file in files]], cwd=worktree, env=env)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=worktree, env=env)
        if diff.returncode == 0:
            print("No publish changes")
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        run(["git", "commit", "-m", f"refresh expiring competitor contracts dashboard ({stamp})"], cwd=worktree, env=env)
        run(["git", "push", "robin-decks", "HEAD:master"], cwd=worktree, env=env)
        return run(["git", "rev-parse", "--short", "HEAD"], cwd=worktree, env=env).strip()
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(worktree)], cwd=WORKSPACE, env=env, check=False)
        shutil.rmtree(tmp_parent, ignore_errors=True)


def main() -> int:
    today = date.today()
    base, headers = sf_auth()
    rows, metadata = fetch_report_rows(base, headers, today)
    payload = {
        "metadata": metadata,
        "rows": [row_to_dict(row) for row in sorted(rows, key=lambda row: (row.days_until, row.owner, row.account_name))],
    }
    DATA_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    HTML_FILE.write_text(render_html(rows, metadata), encoding="utf-8")
    commit = publish([HTML_FILE, DATA_FILE])
    print(
        "Expiring competitor contracts dashboard refreshed: "
        f"{metadata['included_rows']} included from {metadata['source_rows']} source rows; "
        f"{metadata['direct_window_included']} direct rolling-window additions; "
        f"{metadata['open_opp_accounts']} accounts have open opps; "
        f"{metadata['skipped_under_minimum_employees']} below {MIN_EMPLOYEES} employees; "
        f"{metadata['excluded_owner_rows']} excluded by owner; "
        f"{metadata['skipped_outside_window']} outside window; {metadata['skipped_past']} past."
    )
    print(f"Dashboard: {PAGE_URL}")
    if commit:
        print(f"Published commit: {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
