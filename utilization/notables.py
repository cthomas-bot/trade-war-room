#!/usr/bin/env python3
"""Risers, fallers and injured/IR players for the utilization dashboard.

Run after build_utilization.py:  python notables.py --season 2026 --data data
- Adds `status` / `status_note` to every row of data/dash_{wr,te,rb,qb}.json, from the latest
  nflverse weekly roster (IR / PUP / NFI / inactive) and that week's injury report (game status,
  practice participation).
- Writes data/movers.json: players whose role grew or shrank over the last RECENT weeks compared
  with their earlier games, plus notable players who are out or on IR, so a drop caused by an
  injury is not read as a lost role.
"""
import argparse, json, os, urllib.request
import numpy as np
import pandas as pd
import build_utilization as b

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
RECENT = 3                       # weeks in the "recent" window
MAIN = {"WR": "tgt_share", "TE": "tgt_share", "RB": "rush_share"}
LABEL = {"tgt_share": "Target share", "rush_share": "Carry share"}
THRESH = {"WR": 0.07, "TE": 0.07, "RB": 0.15}   # change in share that counts as a real move
RES = {"R01": "IR", "R48": "IR (designated to return)", "R02": "IR", "R04": "PUP", "R05": "Non-football injury list",
       "R49": "IR", "R27": "Suspended"}


def get(rel, cache):
    path = os.path.join(cache, os.path.basename(rel))
    urllib.request.urlretrieve(f"{BASE}/{rel}", path)
    return pd.read_parquet(path)


def statuses(season, cache, sleeper_path=None):
    ro = get(f"weekly_rosters/roster_weekly_{season}.parquet", cache)
    inj = get(f"injuries/injuries_{season}.parquet", cache)
    wk = int(ro.week.max())
    cur = ro[ro.week == wk].drop_duplicates("gsis_id", keep="last").set_index("gsis_id")
    ij = inj[inj.week == wk].drop_duplicates("gsis_id", keep="last").set_index("gsis_id")
    # Live Sleeper statuses for players rostered in our leagues (repo status_snapshot.json, hourly).
    # nflverse's injury report lags (teams post it on their own days, in-game injuries never show).
    slp = {}
    if sleeper_path and os.path.exists(sleeper_path):
        snap = json.load(open(sleeper_path)).get("players", {})
        slp = {str(k): v.get("i") for k, v in snap.items() if v.get("i")}
    out = {}
    for pid, r in cur.iterrows():
        code, st = r.status_description_abbr, r.status
        i = ij.loc[pid] if pid in ij.index else None
        injury = None if i is None else (i.report_primary_injury if isinstance(i.report_primary_injury, str) else i.practice_primary_injury)
        injury = injury if isinstance(injury, str) and "Not injury" not in injury else None
        game = None if i is None or not isinstance(i.report_status, str) else i.report_status
        prac = None if i is None or not isinstance(i.practice_status, str) else i.practice_status
        if st == "RES":
            label = RES.get(code, "Reserve list")
            if prac and "Did Not" not in prac:
                label = "IR, back at practice"
        elif slp.get(str(r.sleeper_id).split(".")[0]) in ("IR", "Out", "Doubtful", "Questionable", "Sus", "PUP"):
            label = {"Sus": "Suspended"}.get(slp[str(r.sleeper_id).split(".")[0]], slp[str(r.sleeper_id).split(".")[0]])
            injury = injury or "per Sleeper"
        elif st in ("CUT", "RET", "TRC", "TRT"):
            label = "Released / not on roster"
        elif game in ("Out", "Doubtful", "Questionable"):
            label = game
        elif prac and "Did Not" in prac and injury:
            label = "Missed practice"
        elif prac and "Limited" in prac and injury:
            label = "Limited in practice"
        else:
            label = "Active"
        note = ", ".join(x for x in [injury, prac.replace(" in Practice", "").replace(" In Practice", "") if prac else None] if x)
        out[pid] = {"status": label, "status_note": note or "", "team_now": r.team}
    return wk, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--data", default="data")
    ap.add_argument("--cache", default=".cache")
    ap.add_argument("--sleeper", default="../status_snapshot.json")
    a = ap.parse_args()
    os.makedirs(a.cache, exist_ok=True)
    rwk, st = statuses(a.season, a.cache, a.sleeper)
    hurt = lambda s: s not in ("Active", "Limited in practice")
    out_grp = lambda s: "Out / IR" if s in ("Out", "Doubtful", "Suspended", "PUP", "Non-football injury list", "Released / not on roster") or s.startswith("IR") else "Injury watch"

    for pos in ["wr", "te", "rb", "qb"]:
        p = os.path.join(a.data, f"dash_{pos}.json")
        d = json.load(open(p))
        for r in d["rows"]:
            s = st.get(r["pid"], {"status": "Unknown", "status_note": ""})
            r["status"], r["status_note"] = s["status"], s["status_note"]
        d["meta"] = [m for m in d["meta"] if m.get("label") != "notables.py"] + [
            {"label": "Injury status", "value": f"nflverse weekly roster + injury report, Week {rwk}"},
            {"label": "notables.py", "value": open(os.path.abspath(__file__)).read(), "type": "code", "lang": "python"}]
        json.dump(d, open(p, "w"))

    g, pbp_wk, snap_wk = b.build(a.season, a.cache, 4)
    wk = min(pbp_wk, snap_wk)
    recent = list(range(wk - RECENT + 1, wk + 1))
    before = list(range(1, wk - RECENT + 1))
    sr, sb = b.summarize(g, recent).set_index("pid"), b.summarize(g, before).set_index("pid")
    season = b.summarize(g, list(range(1, wk + 1))).set_index("pid")
    rows = []
    for pos, m in MAIN.items():
        j = sb[sb.pos == pos].join(sr[[m, "games", "ppr_pg", "snap_pct", "route_part"]], rsuffix="_r", how="inner")
        j = j[(j.games >= 3) & (j.games_r >= 2)]
        j["chg"] = j[m + "_r"] - j[m]
        for pid, r in j.iterrows():
            s = st.get(pid, {"status": "Unknown", "status_note": ""})
            if r.chg >= THRESH[pos] and (r.ppr_pg_r >= 6 or r[m + "_r"] >= 0.2):
                grp = "Rising"
            elif r.chg <= -THRESH[pos] and r.ppr_pg >= 8:
                grp = out_grp(s["status"]) if hurt(s["status"]) else "Falling"
            else:
                continue
            rows.append({"key": pid, "group": grp, "pos": pos, "name": r["name"], "team": r.team, "metric": LABEL[m],
                         "before": r[m], "recent": r[m + "_r"], "change": r.chg, "ppr_before": r.ppr_pg, "ppr_recent": r.ppr_pg_r,
                         "status": s["status"], "status_note": s["status_note"]})
    # Notable players who are hurt or on IR but did not play enough lately to be compared
    have = {x["key"] for x in rows}
    ss = season[season.pos.isin(MAIN.keys()) & (season.games >= 3) & (season.ppr_pg >= 9)]
    for pid, r in ss.iterrows():
        s = st.get(pid)
        if pid in have or not s or not hurt(s["status"]):
            continue
        played = int(sr.games.get(pid, 0))
        rows.append({"key": pid, "group": out_grp(s["status"]), "pos": r.pos, "name": r["name"], "team": r.team, "metric": LABEL[MAIN[r.pos]],
                     "before": r[MAIN[r.pos]], "recent": sr[MAIN[r.pos]].get(pid, np.nan) if played else np.nan,
                     "change": np.nan, "ppr_before": r.ppr_pg, "ppr_recent": sr.ppr_pg.get(pid, np.nan) if played else np.nan,
                     "status": s["status"], "status_note": s["status_note"]})
    df = pd.DataFrame(rows)
    order = {"Rising": 0, "Falling": 1, "Injury watch": 2, "Out / IR": 3}
    df["o"] = df.group.map(order)
    df["mag"] = df.change.abs().fillna(0) + df.ppr_before.fillna(0) / 100
    df = df.sort_values(["o", "mag"], ascending=[True, False]).groupby("group").head(15).drop(columns=["o", "mag"])
    df = df.replace([np.inf, -np.inf], np.nan)
    meta = [{"label": "Recent", "value": f"Weeks {recent[0]}-{recent[-1]}"},
            {"label": "Compared with", "value": f"Weeks 1-{before[-1]} (games played)"},
            {"label": "Rule", "value": "Rising/Falling = target share (WR/TE) moved 7+ points or carry share (RB) moved 15+ points. "
                                       "A faller or notable player (9+ PPR/G) who is hurt goes to Injury watch (questionable, missed practice) or Out / IR."},
            {"label": "Injury status", "value": f"nflverse weekly roster + injury report, Week {rwk}; live Sleeper status for players rostered in our leagues"},
            {"label": "notables.py", "value": open(os.path.abspath(__file__)).read(), "type": "code", "lang": "python"}]
    json.dump({"rows": json.loads(df.to_json(orient="records", double_precision=4)), "meta": meta},
              open(os.path.join(a.data, "movers.json"), "w"))
    print(df.groupby("group").size().to_dict(), "status week", rwk)


if __name__ == "__main__":
    main()
