#!/usr/bin/env python3
"""Pull live traffic numbers from GA4 and write admin-data.json for /admin.

Run daily by the Auto Deals workflow. Needs a Google service account with
Viewer access on the GA4 property, supplied as the GA4_SA_KEY secret (the
full JSON key). Without it the script leaves existing data alone but stamps
it stale, so the dashboard shows "last updated X" instead of pretending
there were no visitors.

GA4 property: Invisuale (540668206)

Also pulls Awin clicks / sales / commission (AWIN_PUBLISHER_ID + AWIN_API_TOKEN)
for the Sales panel. Amazon has no earnings API, so Amazon sales are only in
Associates Central.
"""
import json, os, sys, datetime, urllib.request, urllib.parse

PROPERTY_ID = os.environ.get("GA4_PROPERTY_ID", "540668206")
OUT = "admin-data.json"
API = f"https://analyticsdata.googleapis.com/v1beta/properties/{PROPERTY_ID}:runReport"
TZ = datetime.timezone(datetime.timedelta(hours=1))  # Europe/London (BST); date comes from GA4 anyway


def uk_today():
    """Today's date in Europe/London, matching what the dashboard checks."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Europe/London")).date().isoformat()
    except Exception:
        return datetime.date.today().isoformat()


def mark_stale(reason, awin=None):
    """Keep whatever data exists but flag it, so the page can be honest."""
    try:
        with open(OUT) as f:
            d = json.load(f)
    except Exception:
        return
    d["stale"] = True
    d["stale_reason"] = reason
    if awin:
        d["awin"] = awin
    with open(OUT, "w") as f:
        json.dump(d, f, indent=2)
    print(f"analytics: {reason} — existing data marked stale")


AWIN_START = datetime.date(2026, 6, 1)  # invisuale joined Awin in June 2026


def fetch_awin():
    """Clicks to shops, sales and commission from Awin's advertiser report.
    Returns None when the token is missing or the API fails (a 401 here means
    the token needs regenerating at ui.awin.com/awin-api)."""
    pid = os.environ.get("AWIN_PUBLISHER_ID", "").strip()
    tok = os.environ.get("AWIN_API_TOKEN", "").strip()
    if not (pid and tok):
        return None

    def summed(start, end):
        tot = {"clicks": 0, "sales": 0, "value": 0.0, "commission": 0.0}
        brands = {}
        d = start
        while d <= end:  # the report takes at most ~31 days per call
            e = min(d + datetime.timedelta(days=30), end)
            req = urllib.request.Request(
                f"https://api.awin.com/publishers/{pid}/reports/advertiser"
                f"?startDate={d}&endDate={e}&region=GB&timezone=Europe/London",
                headers={"Authorization": f"Bearer {tok}"})
            for r in json.loads(urllib.request.urlopen(req, timeout=60).read()):
                clicks, sales = r.get("clicks") or 0, r.get("totalNo") or 0
                comm = float(r.get("totalComm") or 0)
                b = brands.setdefault(r.get("advertiserName") or str(r.get("advertiserId")), [0, 0, 0.0])
                b[0] += clicks; b[1] += sales; b[2] += comm
                tot["clicks"] += clicks; tot["sales"] += sales; tot["commission"] += comm
                tot["value"] += float(r.get("totalValue") or 0)
            d = e + datetime.timedelta(days=1)
        tot["value"], tot["commission"] = round(tot["value"], 2), round(tot["commission"], 2)
        return tot, brands

    try:
        today = datetime.date.fromisoformat(uk_today())
        d28, brands = summed(today - datetime.timedelta(days=27), today)
        all_time, _ = summed(AWIN_START, today)
    except Exception as e:
        print(f"awin: failed ({e})")
        return None
    top = sorted(([n, b[0], b[1], round(b[2], 2)] for n, b in brands.items() if b[0] or b[1]),
                 key=lambda x: (-x[2], -x[1]))[:8]
    print(f"awin: {d28['clicks']} clicks / {d28['sales']} sales (28d), {all_time['sales']} sales since {AWIN_START}")
    return {"d28": d28, "all": all_time, "since": AWIN_START.isoformat(), "brands": top}


def get_token(sa):
    """Service-account JWT -> OAuth2 access token."""
    from google.oauth2 import service_account  # provided by google-auth
    import google.auth.transport.requests
    creds = service_account.Credentials.from_service_account_info(
        sa, scopes=["https://www.googleapis.com/auth/analytics.readonly"])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def run_report(token, body):
    req = urllib.request.Request(
        API, data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read())


def rows(res, n=1):
    """[(dimension, metric_int), ...] from a runReport response."""
    out = []
    for row in res.get("rows", []):
        dims = [d.get("value", "") for d in row.get("dimensionValues", [])]
        val = int(row.get("metricValues", [{}])[0].get("value", 0) or 0)
        out.append((dims[0] if dims else "", val) if n == 1 else (tuple(dims), val))
    return out


def total(res, idx=0):
    """Read a metric from a no-dimension report.

    GA4 only returns a `totals` block if you explicitly ask for
    metricAggregations, so rely on the single data row (which IS the total for
    a dimensionless query) and fall back to `totals` if it happens to be there.
    """
    for block in (res.get("rows") or [], res.get("totals") or []):
        if block:
            mv = block[0].get("metricValues") or []
            if idx < len(mv):
                return int(float(mv[idx].get("value") or 0))
    return 0


def pretty_source(s):
    s = (s or "").strip()
    return {"(direct)": "Direct", "(none)": "Direct", "": "Direct",
            "google": "Google", "bing": "Bing", "chatgpt.com": "ChatGPT",
            "sonysphoneshop": "Sony's Phone Shop", "ui.awin.com": "Awin",
            "uk.search.yahoo.com": "Yahoo"}.get(s.lower(), s)


def main():
    awin = fetch_awin()
    if awin is None:  # keep the last good numbers, flagged, rather than showing zeros
        try:
            with open(OUT) as f:
                awin = json.load(f).get("awin")
            if awin:
                awin["stale"] = True
        except Exception:
            awin = None
    raw = os.environ.get("GA4_SA_KEY", "").strip()
    if not raw:
        mark_stale("GA4_SA_KEY not set", awin)
        return 0
    try:
        sa = json.loads(raw)
        token = get_token(sa)
    except Exception as e:
        mark_stale(f"auth failed: {e}", awin)
        return 0

    try:
        d28 = {"dateRanges": [{"startDate": "28daysAgo", "endDate": "today"}]}
        d1 = {"dateRanges": [{"startDate": "today", "endDate": "today"}]}
        M = lambda *m: [{"name": x} for x in m]
        D = lambda *d: [{"name": x} for x in d]
        top = lambda k: {"limit": k, "orderBys": [{"desc": True, "metric": {"metricName": "screenPageViews"}}]}

        tot28 = run_report(token, {**d28, "metrics": M("totalUsers", "screenPageViews", "sessions")})
        tot1 = run_report(token, {**d1, "metrics": M("totalUsers", "screenPageViews", "sessions")})
        v24 = run_report(token, {"dateRanges": [{"startDate": "yesterday", "endDate": "today"}],
                                 "metrics": M("screenPageViews")})

        pages28 = run_report(token, {**d28, "dimensions": D("pagePath"), "metrics": M("screenPageViews"), **top(8)})
        pages1 = run_report(token, {**d1, "dimensions": D("pagePath"), "metrics": M("screenPageViews"), **top(5)})
        src28 = run_report(token, {**d28, "dimensions": D("sessionSource"), "metrics": M("totalUsers"),
                                   "limit": 8, "orderBys": [{"desc": True, "metric": {"metricName": "totalUsers"}}]})
        src1 = run_report(token, {**d1, "dimensions": D("sessionSource"), "metrics": M("totalUsers"),
                                  "limit": 5, "orderBys": [{"desc": True, "metric": {"metricName": "totalUsers"}}]})
        cty28 = run_report(token, {**d28, "dimensions": D("country", "countryId"), "metrics": M("totalUsers"),
                                   "limit": 7, "orderBys": [{"desc": True, "metric": {"metricName": "totalUsers"}}]})
        cty1 = run_report(token, {**d1, "dimensions": D("country", "countryId"), "metrics": M("totalUsers"),
                                  "limit": 5, "orderBys": [{"desc": True, "metric": {"metricName": "totalUsers"}}]})
        daily = run_report(token, {**d28, "dimensions": D("date"), "metrics": M("screenPageViews"),
                                   "orderBys": [{"dimension": {"dimensionName": "date"}}], "limit": 40})
    except Exception as e:
        mark_stale(f"GA4 query failed: {e}", awin)
        return 0

    def country_rows(res):
        """[name, users, ISO code] so the dashboard can show a flag."""
        out = []
        for row in res.get("rows", []):
            dv = [d.get("value", "") for d in row.get("dimensionValues", [])]
            v = int(row.get("metricValues", [{}])[0].get("value", 0) or 0)
            out.append([dv[0], v, dv[1] if len(dv) > 1 else ""])
        return out

    data = {
        "range": "Last 28 days",
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stale": False,
        "totals": {"visitors": total(tot28, 0), "pageviews": total(tot28, 1), "sessions": total(tot28, 2)},
        "today": {
            "date": uk_today(),
            "visitors": total(tot1, 0), "views": total(tot1, 1), "sessions": total(tot1, 2),
            "pages": [list(x) for x in rows(pages1)],
            "sources": [[pretty_source(k), v] for k, v in rows(src1)],
            "countries": country_rows(cty1),
        },
        "sources": [[pretty_source(k), v] for k, v in rows(src28)],
        "countries": country_rows(cty28),
        "pages": [list(x) for x in rows(pages28)],
        "daily": [v for _, v in rows(daily)],
    }
    data["totals"]["views24h"] = total(v24, 0)
    if awin:
        data["awin"] = awin

    with open(OUT, "w") as f:
        json.dump(data, f, indent=2)
    print(f"analytics: wrote {OUT} — {data['totals']['visitors']} visitors / "
          f"{data['totals']['pageviews']} views (28d), today {data['today']['views']} views")
    return 0


if __name__ == "__main__":
    sys.exit(main())
