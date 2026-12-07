#!/usr/bin/env python3
"""Compute "the year in the mirror" from a normalized income CSV.

Input CSV columns: date (YYYY-MM-DD), client, amount_net, doc_type, status
status: counted | excluded | review   (only "counted" rows enter the numbers)

Usage:
  python3 mirror.py plans/2026-income.csv --year 2026
  python3 mirror.py plans/2026-income.csv --year 2026 --target 480000   # adds seasonal monthly targets
  python3 mirror.py ... --first-month 3 --partial-month 12   # export starts in March; December not over
  python3 mirror.py ... --target 480000 --blocked 8:0.5,10:0.6   # August at half capacity, October (holidays) at 60%
  python3 mirror.py ... --target 480000 --close-rate 0.3          # adds leads per month (close rate = interview answer or assumption)

Output: JSON on stdout (Hebrew-safe). No network, no writes.
"""
import argparse
import csv
import json
import sys
from collections import Counter, defaultdict


def load(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--target", type=float, help="annual revenue target, before VAT")
    ap.add_argument("--first-month", type=int, help="first month the export covers (default: earliest row)")
    ap.add_argument("--last-month", type=int, help="last month the export covers (default: latest row)")
    ap.add_argument("--partial-month", type=int, help="a month that is not over yet (e.g. the current month): shown, but kept out of best/worst, averages and the seasonal shape")
    ap.add_argument("--blocked", help="months with less working time, as month:share-available pairs, e.g. 8:0.5,10:0.6 (vacation, holidays). Their target shrinks and the rest of the year carries it")
    ap.add_argument("--close-rate", type=float, help="share of leads that become a deal (0-1), for the leads-per-month line")
    ap.add_argument("--close-rate-assumed", action="store_true", help="the close rate is an assumption, not an answer from the owner")
    ap.add_argument("--flat", action="store_true", help="split the target evenly: use when last year's shape came from growth or lumpy billing, not from seasons")
    a = ap.parse_args()

    rows = load(a.csv)
    status_count = Counter(r.get("status", "").strip() for r in rows)
    excluded_by_type = Counter(r["doc_type"] for r in rows if r.get("status") == "excluded")
    review = [r for r in rows if r.get("status") == "review"]

    counted = []
    bad = []
    for r in rows:
        if r.get("status") != "counted":
            continue
        try:
            y, m = int(r["date"][:4]), int(r["date"][5:7])
            amt = float(str(r["amount_net"]).replace(",", ""))
        except (ValueError, KeyError):
            bad.append(r)
            continue
        if y != a.year:
            continue
        counted.append({"m": m, "client": (r.get("client") or "").strip(), "amt": amt})

    if not counted:
        print(json.dumps({"error": "no counted rows for this year", "rows": len(rows)}, ensure_ascii=False))
        sys.exit(1)

    months_with_rows = sorted({c["m"] for c in counted})
    first = a.first_month or months_with_rows[0]
    last = a.last_month or months_with_rows[-1]

    by_month = defaultdict(float)
    by_client = defaultdict(float)
    client_months = defaultdict(set)
    client_docs = Counter()
    for c in counted:
        by_month[c["m"]] += c["amt"]
        name = c["client"] or "לקוח ללא שם"
        by_client[name] += c["amt"]
        client_months[name].add(c["m"])
        client_docs[name] += 1

    # month value: number if covered by the export, None ("חסר") if outside coverage
    months = []
    for m in range(1, 13):
        covered = first <= m <= last
        months.append({"month": m, "income": round(by_month.get(m, 0.0)) if covered else None,
                       "partial": m == a.partial_month})

    total = sum(c["amt"] for c in counted)
    named = {k: v for k, v in by_client.items() if k != "לקוח ללא שם"}
    ranked = sorted(named.items(), key=lambda kv: kv[1], reverse=True)
    top3 = sum(v for _, v in ranked[:3])
    covered_vals = [x for x in months if x["income"] is not None and not x["partial"]]
    avg_month = sum(x["income"] for x in covered_vals) / len(covered_vals)
    best = max(covered_vals, key=lambda x: x["income"])
    worst = min(covered_vals, key=lambda x: x["income"])
    small = [(k, v) for k, v in ranked if v < total * 0.02]

    out = {
        "year": a.year,
        "coverage": {
            "rows": len(rows),
            "counted": status_count.get("counted", 0),
            "excluded": status_count.get("excluded", 0),
            "excludedByType": dict(excluded_by_type),
            "review": len(review),
            "unreadable": len(bad),
            "monthsCovered": f"{first}-{last}",
            "monthsMissing": [m for m in range(1, 13) if not (first <= m <= last)],
            "partialMonth": a.partial_month,
        },
        "total": round(total),
        "months": months,
        "avgMonth": round(avg_month),
        # 12 x the average full month: the honest yearly pace when the year is not complete
        "runRate": round(avg_month * 12),
        "bestMonth": best,
        "worstMonth": worst,
        "clients": len(named),
        "avgDeal": round(total / len(counted)),
        "docsCounted": len(counted),
        "topClients": [{"name": k, "income": round(v), "share": round(v / total * 100, 1)} for k, v in ranked[:5]],
        "top1Share": round(ranked[0][1] / total * 100, 1) if ranked else None,
        "top3Share": round(top3 / total * 100, 1),
        "returningClients": sum(1 for k in named if len(client_months[k]) >= 3),
        # clients billed in 6+ different months behave like retainers: their monthly
        # average is the base the business can count on, and "avg deal" means little for them
        "retainers": [{"name": k, "months": len(client_months[k]), "monthlyAvg": round(by_client[k] / len(client_months[k]))}
                      for k, _ in ranked if len(client_months[k]) >= 6],
        "smallClients": {
            "count": len(small),
            "income": round(sum(v for _, v in small)),
            "docs": sum(client_docs[k] for k, _ in small),
        },
    }

    # "if nothing changes": next year = this year's shape at this year's pace.
    # full months keep their actual value; partial / missing months get the average full month
    base_monthly = [{"month": x["month"], "income": x["income"] if (x["income"] is not None and not x["partial"]) else round(avg_month)} for x in months]
    out["baseline"] = {"annual": sum(b["income"] for b in base_monthly), "monthly": base_monthly,
                       "note": "אותה שנה שוב: חודשים מלאים כמו שהיו, חודש חסר או חלקי = הממוצע"}

    if a.target:
        # spread the target by last year's shape; fall back to /12 with <9 covered months
        if len(covered_vals) >= 9 and total > 0 and not a.flat:
            shape_total = sum(x["income"] for x in covered_vals)
            avg_share = 1 / len(covered_vals)
            shares = {x["month"]: x["income"] / shape_total for x in covered_vals}
            # missing months get the average share, then renormalize
            for m in range(1, 13):
                shares.setdefault(m, avg_share)
            s = sum(shares.values())
            monthly = {m: a.target * shares[m] / s for m in range(1, 13)}
            method = "seasonal"
        else:
            monthly = {m: a.target / 12 for m in range(1, 13)}
            method = "flat (by choice)" if a.flat else "flat (<9 months of data)"
        blocked = {}
        if a.blocked:
            for part in a.blocked.split(","):
                mm, share = part.split(":")
                blocked[int(mm)] = max(0.0, min(1.0, float(share)))
            free = sum(monthly[m] for m in range(1, 13) if m not in blocked)
            removed = sum(monthly[m] * (1 - blocked[m]) for m in blocked)
            for m in blocked:
                monthly[m] *= blocked[m]
            if free > 0:  # the rest of the year carries what the blocked months give up
                for m in range(1, 13):
                    if m not in blocked:
                        monthly[m] += removed * monthly[m] / free
            method += " + blocked months"
        cum, q = 0.0, []
        for qi in range(4):
            cum += sum(monthly[m] for m in range(qi * 3 + 1, qi * 3 + 4))
            q.append(round(cum))
        out["targetPlan"] = {
            "annual": round(a.target),
            "growthPct": round((a.target / total - 1) * 100, 1),
            "growthVsRunRatePct": round((a.target / (avg_month * 12) - 1) * 100, 1),
            "method": method,
            "monthly": [{"month": m, "target": round(monthly[m]), **({"available": blocked[m]} if m in blocked else {})} for m in range(1, 13)],
            "cumulativeByQuarter": q,
            "gapVsBaseline": round(a.target - out["baseline"]["annual"]),
        }
        # from the goal to the leads: how many deals the target means at last year's average deal
        deals_year = a.target / out["avgDeal"]
        pipe = {"avgDeal": out["avgDeal"], "dealsLastYear": out["docsCounted"],
                "dealsYear": round(deals_year), "dealsMonth": round(deals_year / 12, 1),
                "extraDeals": round(deals_year - out["docsCounted"])}
        if a.close_rate:
            pipe.update({"closeRate": a.close_rate, "closeRateAssumed": a.close_rate_assumed,
                         "leadsMonth": round(deals_year / 12 / a.close_rate, 1)})
        out["targetPlan"]["pipeline"] = pipe

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
