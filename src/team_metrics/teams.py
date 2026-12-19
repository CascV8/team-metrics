"""Team metrics: every NHL team's numbers for a season, its rank on each among the 32, and its lineups.

    team-metrics lineups      # refresh the Daily Faceoff lineups and NHL rosters (at most every REFRESH_HOURS)

season_teams() gives a season's teams, for the season under way and each complete season with its lineup after
the trade deadline shipped in team_seasons/ (deadline.py); a front end draws them (pattullometrics' team pages).

Team metrics, all from the season so far, not tonight's lineup, each shown as a rank among the 32 teams (1st best):
    P%, PP%, PK%     NHL stats
    Forwards,        the 5v5 overall percentile of every forward (defenceman) who played for the team, averaged
    Blueline         weighted by ice time
    categories       each skater category's 5v5 percentile, averaged by ice time within the forwards and within the
                     defencemen separately, then the two blended by their share of a lineup (12 forwards, 6 defencemen),
                     so the defencemen's longer shifts don't swamp the forwards (Competition left out)
    (curved)         Forwards, Blueline, the categories and Goaltending also get a percentile: the team's standard score within its
                     own season, placed among every team-season's from 2016-17 on (team_pool.json holds the seasons
                     before the ones tracked). Within-season first, since seasons don't share a scale.
    Goaltending      the team's goalies' overall ratings, weighted by games
    overall          the average of a team's metric ranks (all but P%, the standings it's compared with), ranked again

Lineups: Daily Faceoff's line combinations (the __NEXT_DATA__ JSON on each team's page), matched to NHL player ids
by name against the team's NHL roster. Daily Faceoff's slots: f1-f4 forward lines, d1-d3 pairs, g, pp1-pp2,
pk1-pk2, ir. Anyone else on the roster is an extra.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

import requests

from nhl_microstats import collect

log = logging.getLogger("team_metrics.teams")

LINEUPS = collect.DATA / "lineups"          # <ABBR>.json: Daily Faceoff's combinations and the NHL roster, as fetched
REFRESH_HOURS = 6
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
NHL = "https://api-web.nhle.com/v1"
STATS = "https://api.nhle.com/stats/rest/en"
TEAM_STATS = [("pointPct", "P%"), ("powerPlayPct", "PP%"), ("penaltyKillPct", "PK%")]


def _get(url: str, tries: int = 4, **kw):
    """GET, waiting and retrying when rate-limited (the NHL's API answers 429 to a burst of 32 roster requests)."""
    for attempt in range(tries):
        r = requests.get(url, timeout=30, **kw)
        if r.status_code != 429 or attempt == tries - 1:
            break
        time.sleep(float(r.headers.get("Retry-After") or 0) or 2 ** (attempt + 1))
    r.raise_for_status()
    return r


def standings() -> list[dict]:
    return _get(f"{NHL}/standings/now").json()["standings"]


def slug(name: str) -> str:
    """Daily Faceoff's team slug: the NHL's full name, ASCII, hyphenated ("Montréal Canadiens" -> montreal-canadiens)."""
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_).strip("-")


def _combinations(team_name: str) -> dict:
    html = _get(f"https://www.dailyfaceoff.com/teams/{slug(team_name)}/line-combinations", headers=UA).text
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("no __NEXT_DATA__ on the page")
    return json.loads(m.group(1))["props"]["pageProps"]["combinations"]


def _roster(abbr: str) -> list[list]:
    """[name, id, position code] for everyone on the team's current NHL roster."""
    d = _get(f"{NHL}/roster/{abbr}/current").json()
    return [[f'{p["firstName"]["default"]} {p["lastName"]["default"]}', p["id"], p["positionCode"]]
            for grp in ("forwards", "defensemen", "goalies") for p in d.get(grp, [])]


def refresh_lineups(force: bool = False) -> tuple[str, int]:
    """Fetch each team's lineup and roster when ours is older than REFRESH_HOURS (or always, with ``force``).
    A team that can't be fetched keeps what it had. Returns a fingerprint of every lineup and roster, which changes
    only when one of them does (not when they are merely re-fetched), and how many teams were fetched."""
    LINEUPS.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    fetched_now = 0
    for t in standings():
        abbr, name = t["teamAbbrev"]["default"], t["teamName"]["default"]
        path = LINEUPS / f"{abbr}.json"
        if path.exists() and not force:
            fetched = dt.datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["fetched"])
            if now - fetched < dt.timedelta(hours=REFRESH_HOURS):
                continue
        try:
            entry = {"fetched": now.isoformat(timespec="seconds"), "name": name,
                     "combinations": _combinations(name), "roster": _roster(abbr)}
        except Exception as e:   # one team's page failing shouldn't stop the others
            log.warning("%s: lineup not refreshed (%s)", abbr, e)
            continue
        path.write_text(json.dumps(entry), encoding="utf-8")
        fetched_now += 1
        time.sleep(0.5)   # spaced out, so the NHL's API doesn't rate-limit the rosters
    return lineups_fingerprint(), fetched_now


def lineups_fingerprint() -> str:
    h = hashlib.sha256()
    for path in sorted(LINEUPS.glob("*.json")):
        d = json.loads(path.read_text(encoding="utf-8"))
        h.update(path.stem.encode() + json.dumps([d.get("combinations"), d.get("roster")], sort_keys=True).encode())
    return h.hexdigest()


def _summary(y: int) -> list[dict]:
    """The NHL's team summary for season ``y``, regular season."""
    # The stats API 400s on anything but this request: these parameters in this order, the sort as compact JSON,
    # and the filter's terms as game type, season end, season start.
    params = {"isAggregate": "false", "isGame": "false", "sort": '[{"property":"teamId","direction":"ASC"}]',
              "start": 0, "limit": 100, "cayenneExp": f"gameTypeId=2 and seasonId<={y}{y + 1} and seasonId>={y}{y + 1}"}
    return _get(f"{STATS}/team/summary", params=params).json()["data"]



def _key(name: str) -> str:
    return unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace(".", "").strip()


def _group(pos: str) -> str:
    pos = pos.upper()
    return "G" if pos.startswith("G") else "D" if pos in ("D", "LD", "RD") else "F"


def _matcher(roster: list[list]):
    """name, Daily Faceoff slot -> NHL id, or None. Matches the full name within the position group, then the last
    name (Daily Faceoff writes "Elias Nils Pettersson" for the defenceman). Special-teams and IR slots (sk1, ir1...)
    aren't positions: those match in any group, on the full name only when two players share it."""
    people = [(_key(n), pid, _group(pos)) for n, pid, pos in roster]

    def match(name: str, slot: str, taken: set = frozenset()):
        k, g = _key(name), (None if slot.lower()[:2] in ("sk", "ir") else _group(slot))
        ok = lambda rg: g is None or rg == g
        full = [pid for n, pid, rg in people if n == k and ok(rg)]
        last = [pid for n, pid, rg in people if n.split()[-1] == k.split()[-1] and ok(rg)]
        if len(full) == 1:
            return full[0]
        if g is None and len(full) > 1:
            # two players share the name (the two Elias Petterssons): the one already placed in an even-strength slot
            # isn't the one on IR or a special-teams unit, so what's left is
            left = [pid for pid in full if pid not in taken]
            return left[0] if len(left) == 1 else None
        return last[0] if len(last) == 1 else None
    return match


# ── The pages' data ──────────────────────────────────────────────────────────────────────────────────────

def _teams_of(team: str) -> list[str]:
    return [t for t in re.split(r"[/,]", team or "") if t]


def _ranks(values: dict[str, float | None], lower_better: bool = False) -> dict[str, int | None]:
    """Each team's rank, 1 the best; ties share the higher rank; a team without a value has none."""
    have = [v for v in values.values() if v is not None]
    better = (lambda x, v: x < v) if lower_better else (lambda x, v: x > v)
    return {a: None if v is None else 1 + sum(1 for x in have if better(x, v)) for a, v in values.items()}


def _current_teams(y: int, rows: list[dict], gdata: dict) -> list[dict]:
    """The season under way: today's standings and stats, and Daily Faceoff's lineups matched to NHL ids. Each team:
    abbrev, name, record, points, gp, stats, groups {Daily Faceoff group: [(id, name, slot)]}, extras, source."""
    now = {_key(t["teamFullName"]): t for t in _summary(y)}
    table = standings()
    opening = _season_openers(y, len(table))
    out = []
    for t in table:
        abbr, name = t["teamAbbrev"]["default"], t["teamName"]["default"]
        lp = LINEUPS / f"{abbr}.json"
        saved = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else {}
        combos, roster = saved.get("combinations") or {"players": []}, saved.get("roster") or []
        # match against the roster and everyone who has played for the team this season: the NHL's current roster
        # leaves out players on long-term injured reserve, who Daily Faceoff still lists
        on_roster = {pid for _, pid, _ in roster}
        played = [[r["name"], r["id"], r["pos"]] for r in rows if abbr in _teams_of(r["team"]) and r["id"] not in on_roster]
        played += [[g["name"], g["id"], "G"] for g in gdata["goalies"] if abbr in _teams_of(g["team"]) and g["id"] not in on_roster]
        match = _matcher(roster + played)
        # even-strength slots carry real positions, so they match reliably; special-teams and IR slots reuse them
        ev = {p["name"]: match(p["name"], p["positionIdentifier"]) for p in combos["players"]
              if p["positionIdentifier"].lower()[:2] not in ("sk", "ir")}
        groups: dict[str, list] = {}
        for p in combos["players"]:
            pid = ev.get(p["name"]) or match(p["name"], p["positionIdentifier"], taken=set(ev.values()))
            groups.setdefault(p["groupIdentifier"], []).append((pid, p["name"], p["positionIdentifier"].upper()))
        dressed = {pid for g in [*(groups.get(f"f{i}", []) for i in range(1, 5)), *(groups.get(f"d{i}", []) for i in range(1, 4)),
                                 groups.get("g", []), groups.get("ir", [])] for pid, _, _ in g}
        s = now.get(_key(name)) or {}
        latest = {"key": "latest", "label": "Latest", "groups": groups,
                  "extras": [(pid, n, pos) for n, pid, pos in roster if pid not in dressed],
                  "source": {"site": "Daily Faceoff", "updated": combos.get("updatedAt"), "via": combos.get("sourceName"),
                             "url": f"https://www.dailyfaceoff.com/teams/{slug(name)}/line-combinations"}}
        out.append({"abbrev": abbr, "name": name, "record": f'{t["wins"]}-{t["losses"]}-{t["otLosses"]}',
                    "points": t["points"], "gp": t["gamesPlayed"], "stats": {k: s.get(k) for k, _ in TEAM_STATS},
                    "lineups": [latest, *_opening(opening.get(abbr), rows, gdata)]})
    return out


def _named(rows: list[dict], gdata: dict):
    """(id, slot) -> (id, name, slot) from the season's skaters and goalies; and id -> the player's own position."""
    names = {r["id"]: (r["name"], r["pos"]) for r in rows} | {g["id"]: (g["name"], "G") for g in gdata["goalies"]}
    return (lambda pid, slot: (pid, names.get(pid, ("", ""))[0], slot)), (lambda pid: names.get(pid, ("", ""))[1] or "")


def _groups(lineup: dict, who, own) -> dict[str, list]:
    """A lineup from the shift charts (deadline.py) in Daily Faceoff's groups: f1-f4, d1-d3, g, pp1-pp2, pk1-pk2."""
    groups = {f"f{i + 1}": [who(p, FORWARD_SLOTS[j] if len(line) == 3 else own(p)) for j, p in enumerate(line)]
              for i, line in enumerate(lineup["lines"])}
    groups |= {f"d{i + 1}": [who(p, "D") for p in pair] for i, pair in enumerate(lineup["pairs"])}
    groups["g"] = [who(p, f"G{j + 1}") for j, p in enumerate(lineup["goalies"])]
    groups |= {f"pp{i + 1}": [who(p, own(p)) for p in u] for i, u in enumerate(lineup["pp"])}
    groups |= {f"pk{i + 1}": [who(p, own(p)) for p in u] for i, u in enumerate(lineup["pk"])}
    return groups


def _opening(lineup: dict | None, rows: list[dict], gdata: dict) -> list[dict]:
    """The opening-night lineup as a page lineup (none if the team's first game isn't known)."""
    if not lineup:
        return []
    who, own = _named(rows, gdata)
    return [{"key": "opening", "label": "Opening night", "groups": _groups(lineup, who, own), "extras": None,
             "source": {"site": "the NHL's shift charts", "opening": lineup["date"]}}]


def _season_openers(y: int, n_teams: int) -> dict[str, dict]:
    """The season under way's opening-night lineups, worked out once every team has played (deadline.py) and kept."""
    path = collect.DATA / f"opening_{y}_v2.json"   # v2: every dressed player in four lines and three pairs
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    from .deadline import opening_lineups   # it reads the shift charts; deadline.py imports this module
    try:
        opening = opening_lineups(y)
    except Exception as e:
        log.warning("%s: no opening-night lineups (%s)", y, e)
        return {}
    if len(opening) >= n_teams:
        path.write_text(json.dumps(opening), encoding="utf-8")
    return opening


SEASONS_SHIPPED = Path(__file__).with_name("team_seasons")   # <year>.json, written by deadline.py
FORWARD_SLOTS = ("LW", "C", "RW")


def _deadline_teams(y: int, rows: list[dict], gdata: dict) -> list[dict]:
    """A complete season: each team's final numbers and its lineup after the trade deadline (deadline.py), in the
    same shape as _current_teams."""
    d = json.loads((SEASONS_SHIPPED / f"{y}.json").read_text(encoding="utf-8"))
    who, own = _named(rows, gdata)
    out = []
    for t in d["teams"]:
        after = {"key": "deadline", "label": "Post-deadline", "groups": _groups(t, who, own),
                 "extras": [who(p, own(p)) for p in t["extras"]],
                 "source": {"site": "the NHL's shift charts", "deadline": d["deadline"], "games": t["games_after"]}}
        out.append({"abbrev": t["abbrev"], "name": t["name"], "record": t["record"], "points": t["points"], "gp": t["gp"],
                    "stats": t["stats"], "lineups": [after, *_opening(t.get("opening"), rows, gdata)]})
    return out


GROUP_SHARE = {"F": 12 / 18, "D": 6 / 18}          # a dressed lineup: 12 forwards, 6 defencemen
ROSTER = {"F": "Forwards", "D": "Blueline"}         # the roster ratings, one per position group


def _weighted(rows: list[dict], abbr: str, value) -> dict[str, float | None]:
    """{"F": ..., "D": ...}: ``value(row)`` averaged over the team's forwards and its defencemen separately, each
    weighted by ice time (games x TOI/GP) within its own group. A row whose value is None doesn't count."""
    out = {}
    for grp in GROUP_SHARE:
        num = den = 0.0
        for r in rows:
            if abbr in _teams_of(r["team"]) and _group(r["pos"]) == grp and (v := value(r)) is not None:
                w = r["gp"] * r["toi"]; num += v * w; den += w
        out[grp] = num / den if den else None
    return out


def _blend(by_group: dict[str, float | None]) -> float | None:
    have = {g: v for g, v in by_group.items() if v is not None}
    return sum(GROUP_SHARE[g] * v for g, v in have.items()) / sum(GROUP_SHARE[g] for g in have) if have else None


def _overall(r: dict) -> float | None:
    o = r["modes"]["5v5"]["overall"]
    return o[0] if o else None


def roster_ratings(rows: list[dict]) -> dict[str, dict[str, float | None]]:
    """Every team's roster ratings for a season, {abbr: {"Forwards": ..., "Blueline": ...}}: its forwards' and its
    defencemen's 5v5 overall percentiles, each averaged by ice time within the group."""
    abbrs = {a for r in rows for a in _teams_of(r["team"])}
    return {a: {ROSTER[g]: v for g, v in _weighted(rows, a, _overall).items()} for a in abbrs}


def _categories(rows: list[dict]) -> list[str]:
    return [c for c in (rows[0]["modes"]["5v5"]["cats"] if rows else {}) if c != "Competition"]


def skater_metrics(rows: list[dict]) -> dict[str, dict[str, float | None]]:
    """Every team's skater metrics for a season, {abbr: {metric: value}}: the roster ratings (Forwards, Blueline)
    and each category's 5v5 percentile, by ice time within forwards and defencemen, then blended 2:1."""
    cats = _categories(rows)
    out = {}
    for a, r in roster_ratings(rows).items():
        out[a] = dict(r)
        for c in cats:
            out[a][c] = _blend(_weighted(rows, a, lambda x: v[0] if (v := x["modes"]["5v5"]["cats"].get(c)) else None))
    return out


def goaltending(goalies: list[dict]) -> dict[str, float]:
    """Every team's goaltending for a season, {abbr: value}: its goalies' overall ratings (nhl_microstats.goalies),
    weighted by games. A goalie traded mid-season counts for each of his teams."""
    num, den = defaultdict(float), defaultdict(float)
    for g in goalies:
        if g.get("overall") is None:
            continue
        for a in _teams_of(g["team"]):
            num[a] += g["overall"] * g["gp"]; den[a] += g["gp"]
    return {a: num[a] / den[a] for a in num if den[a]}


# Earlier seasons' team metrics, {"<start year>": {abbr: {metric: value}}}: the skater metrics and Goaltending for the
# seasons before the ones tracked, kept only so the curves' pool reaches back about ten seasons. Written by
# `pattullometrics team-pool`. Seasons before 2021-22 have no Edge numbers, so no Speed: its pool starts in 2021-22.
TEAM_POOL = Path(__file__).with_name("team_pool.json")


def shipped_pool() -> dict[int, dict[str, dict[str, float | None]]]:
    """The earlier seasons' skater metrics that ship with the package, {season: {abbr: metrics}}; {} if none."""
    if not TEAM_POOL.exists():
        return {}
    return {int(y): teams_ for y, teams_ in json.loads(TEAM_POOL.read_text(encoding="utf-8")).items()}


def standardised(season: dict[str, dict[str, float | None]], metric: str) -> dict[str, float]:
    """One season's teams on ``metric`` as standard scores, {abbr: (value - season mean) / season sd}: how far above
    or below that season's teams each one is. Seasons don't share a scale (the NHL's event recording changes, a season
    under way runs low), so the curves compare teams to their own season before comparing across seasons."""
    v = {a: m[metric] for a, m in season.items() if m.get(metric) is not None}
    if len(v) < 2:
        return {}
    mean = sum(v.values()) / len(v)
    sd = (sum((x - mean) ** 2 for x in v.values()) / len(v)) ** 0.5
    return {a: (x - mean) / sd for a, x in v.items()} if sd > 0 else {}


def curve(value: float | None, pool: list[float]) -> float | None:
    """``value``'s percentile in ``pool`` (0-100, ties counting half): where a team-season stands among them all."""
    if value is None or not pool:
        return None
    below = sum(1 for x in pool if x < value)
    ties = sum(1 for x in pool if x == value)
    return 100 * (below + ties / 2) / len(pool)


def season_teams(y: int, rows: list[dict], gdata: dict, pool: dict[int, list[dict]] | None = None,
                 goalie_pool: dict[int, dict] | None = None) -> dict | None:
    """Season ``y``'s teams and their metrics, from its skaters' and goalies' exported numbers (``rows``: the
    microstats index rows; ``gdata``: the goalie ratings): the season under way from Daily Faceoff and today's
    standings, a complete season from its lineup after the trade deadline (team_seasons/<y>.json). None when
    there's neither. ``pool``: every tracked season's rows ({season: rows}), which the roster ratings are curved
    against along with the earlier seasons in team_pool.json; just this season's and those when not given.
    ``goalie_pool``: every tracked season's goalie ratings ({season: gdata}), for Goaltending's curve.

    Returns {"teams": [...], "values": {abbr: {metric: value}}, "ranks": {metric: {abbr: rank}},
    "curved": {abbr: {skater metric: percentile}}, "overall": {abbr: rank}, "metrics": [metric names in order]}."""
    skaters = skater_metrics(rows)
    blank = {name: None for name in [*ROSTER.values(), *_categories(rows)]}
    goal = goaltending(gdata["goalies"])

    # team metrics: the roster ratings; categories by ice time within forwards and defencemen; goaltending by games
    def profile(abbr: str) -> dict:
        return dict(skaters.get(abbr) or blank) | {"Goaltending": goal.get(abbr)}
    table = standings()
    if table and int(str(table[0]["seasonId"])[:4]) == y:
        teams = _current_teams(y, rows, gdata)
    elif (SEASONS_SHIPPED / f"{y}.json").exists():
        teams = _deadline_teams(y, rows, gdata)
    else:
        log.info("teams: none for %s (not under way, and no lineup after its deadline)", y)
        return None

    # every metric's value per team, then each team's rank on each, and the overall from the ranks
    values = {t["abbrev"]: {label: t["stats"].get(k) for k, label in TEAM_STATS} | profile(t["abbrev"]) for t in teams}
    metrics = list(next(iter(values.values())))
    ranks = {m: _ranks({a: v[m] for a, v in values.items()}) for m in metrics}
    # P% is the result the overall is set against (the standings), so it isn't one of the overall's inputs
    rated = [m for m in metrics if m != "P%"]
    mean_rank = {a: (sum(r) / len(r) if (r := [ranks[m][a] for m in rated if ranks[m][a] is not None]) else None)
                 for a in values}

    # the skater metrics (roster ratings and categories) and Goaltending curved against every team-season tracked and
    # the earlier seasons that ship with the package: each team's standard score within its own season, placed among
    # about ten seasons of them (where this team's lead over its league stands among every team's lead over its league)
    seasons = {**(pool or {}), y: rows}
    every = {s: skater_metrics(r) for s, r in seasons.items()}
    for s, g in (goalie_pool or {}).items():
        for a, v in goaltending(g["goalies"]).items():
            every.setdefault(s, {}).setdefault(a, {})["Goaltending"] = v
    every |= {s: m for s, m in shipped_pool().items() if s not in every}
    curved_metrics = [*blank, "Goaltending"]
    every[y] = {a: {name: v[name] for name in curved_metrics} for a, v in values.items()}
    curved = {a: {} for a in values}
    for name in curved_metrics:
        z = {s: standardised(m, name) for s, m in every.items()}
        pool_z = [v for zs in z.values() for v in zs.values()]
        for a in values:
            curved[a][name] = curve(z[y].get(a), pool_z)
    return {"teams": teams, "values": values, "ranks": ranks, "curved": curved,
            "overall": _ranks(mean_rank, lower_better=True), "metrics": metrics}
