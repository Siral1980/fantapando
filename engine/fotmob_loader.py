"""
FotMob (Opta) Integration Module for FantaPando.
Replaces Understat as the primary live source for Serie A 2026/27 advanced football metrics:
- Official Opta player metrics: Minutes, Matches, xG, xG/90, xA, xA/90, Shots/90, Shots on Target/90,
  Chances Created (Key Passes/90), Pass Accuracy %, Tackles/90, Recoveries/90, Interceptions/90.
- Official Opta goalkeeper metrics: Goals Prevented, PSxG (xGOT faced), Save %, Clean Sheets.
- Official Opta team metrics: Team xG, Team xGA, Team xG Diff, and live Serie A standings.
"""

import os
import re
import json
import datetime
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
import pandas as pd
import numpy as np

from engine.roster_manager import match_player_name

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
FOTMOB_STATS_PAGE = "https://www.fotmob.com/leagues/55/stats/serie-a"
FOTMOB_CACHE_FILE = os.path.join(DATA_DIR, "fotmob_serie_a_2026.json")

FOTMOB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7"
}

FOTMOB_TO_FANTACALCIO_TEAM = {
    'AC Milan': 'Milan',
    'Milan': 'Milan',
    'Parma Calcio 1913': 'Parma',
    'Parma': 'Parma',
    'Hellas Verona': 'Verona',
    'Verona': 'Verona',
    'Inter': 'Inter',
    'Internazionale': 'Inter',
    'Inter Milan': 'Inter',
    'FC Internazionale Milano': 'Inter',
    'Juventus': 'Juventus',
    'Roma': 'Roma',
    'Lazio': 'Lazio',
    'Napoli': 'Napoli',
    'Atalanta': 'Atalanta',
    'Fiorentina': 'Fiorentina',
    'Bologna': 'Bologna',
    'Torino': 'Torino',
    'Monza': 'Monza',
    'Udinese': 'Udinese',
    'Cagliari': 'Cagliari',
    'Lecce': 'Lecce',
    'Empoli': 'Empoli',
    'Como': 'Como',
    'Venezia': 'Venezia',
    'Genoa': 'Genoa',
    'Sassuolo': 'Sassuolo',
    'Frosinone': 'Frosinone',
    'Cremonese': 'Cremonese',
    'Pisa': 'Pisa'
}

# Explicit nickname/short-name aliases between FotMob (Opta) and Fantacalcio master liston
# Keyed by (transliterated_fotmob_name, fantacalcio_team) -> exact Fantacalcio 'Giocatore' name
FOTMOB_PLAYER_ALIASES = {
    ('valde', 'Fiorentina'): 'Valdepenas',
    ('pote', 'Fiorentina'): 'Goncalves P.',
    ('enrico del prato', 'Parma'): 'Delprato',
    ("evan n'dicka", 'Roma'): 'Ndicka',
}

# Max cache age before FotMob auto-refreshes live data (prevents fossilized matchdays)
FOTMOB_CACHE_TTL_HOURS = 12

PLAYER_STAT_KEYS = [
    "mins_played",
    "expected_goals",
    "expected_goals_per_90",
    "expected_assists",
    "expected_assists_per_90",
    "total_scoring_att",
    "ontarget_scoring_att",
    "total_att_assist",
    "accurate_pass",
    "total_tackle",
    "ball_recovery",
    "interception",
    "_goals_prevented",
    "_save_percentage",
    "clean_sheet",
]

TEAM_STAT_KEYS = [
    "expected_goals_team",
    "expected_goals_conceded_team",
    "_xg_diff_team",
]

_MEM_FOTMOB_CACHE = None
_MEM_FOTMOB_CACHE_TS = None


def _is_cache_fresh(cached_payload: dict, max_age_hours: float = FOTMOB_CACHE_TTL_HOURS) -> bool:
    """Checks whether a FotMob cached payload is within max_age_hours."""
    if not cached_payload or not cached_payload.get("players"):
        return False
    fetched_str = str(cached_payload.get("fetched_at") or "").strip()
    if not fetched_str:
        return False
    try:
        fetched_dt = datetime.datetime.strptime(fetched_str, "%Y-%m-%d %H:%M:%S")
        age_hours = (datetime.datetime.now() - fetched_dt).total_seconds() / 3600.0
        return 0.0 <= age_hours <= max_age_hours
    except Exception:
        return False


def _compact_name(name: str) -> str:
    """Strips spaces, apostrophes, dots, and hyphens (e.g. \"Evan N'Dicka\" -> 'evanndicka', 'Del Prato' -> 'delprato')."""
    return re.sub(r'[^a-z0-9]', '', _transliterate_name(name))


def _transliterate_name(name: str) -> str:
    """Normalizes player names including Nordic/Slavic characters (ð, ø, ł, đ, ß) for reliable matching."""
    if not name:
        return ""
    s = str(name).strip()
    repl = {
        'ð': 'd', 'Ð': 'D', 'đ': 'd', 'Đ': 'D',
        'ø': 'o', 'Ø': 'O', 'ł': 'l', 'Ł': 'L',
        'þ': 'th', 'Þ': 'Th', 'ß': 'ss', 'æ': 'ae', 'Æ': 'Ae',
        'œ': 'oe', 'Œ': 'Oe', '’': "'", '`': "'"
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    s = re.sub(r'[^a-zA-Z0-9\s\'.-]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip().lower()


def _fetch_stat_json(stat_key: str, url: str) -> tuple:
    try:
        r = requests.get(url, headers=FOTMOB_HEADERS, timeout=12)
        if r.status_code == 200:
            jd = r.json()
            top_lists = jd.get("TopLists", [])
            if top_lists and isinstance(top_lists, list):
                return stat_key, top_lists[0].get("StatList", [])
    except Exception:
        pass
    return stat_key, []


def fetch_fotmob_serie_a(force_refresh: bool = False, max_age_hours: float = FOTMOB_CACHE_TTL_HOURS) -> dict:
    """
    Downloads live Serie A 2026/27 standings, player Opta stats, and team Opta stats from FotMob.
    Caches to data/fotmob_serie_a_2026.json with automatic TTL expiration (default 12h)
    and falls back to cache only if offline.
    """
    global _MEM_FOTMOB_CACHE, _MEM_FOTMOB_CACHE_TS
    if not force_refresh and _MEM_FOTMOB_CACHE is not None and _is_cache_fresh(_MEM_FOTMOB_CACHE, max_age_hours):
        return _MEM_FOTMOB_CACHE

    if not force_refresh and os.path.exists(FOTMOB_CACHE_FILE):
        try:
            with open(FOTMOB_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
                if _is_cache_fresh(cached, max_age_hours):
                    _MEM_FOTMOB_CACHE = cached
                    _MEM_FOTMOB_CACHE_TS = datetime.datetime.now()
                    return cached
        except Exception as e:
            print(f"[FotMob] Cache read warning: {e}")

    try:
        resp = requests.get(FOTMOB_STATS_PAGE, headers=FOTMOB_HEADERS, timeout=15)
        if resp.status_code != 200:
            raise RuntimeError(f"FotMob stats page HTTP {resp.status_code}")

        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', resp.text)
        if not m:
            raise RuntimeError("FotMob __NEXT_DATA__ not found")

        nd = json.loads(m.group(1))
        pp = nd.get("props", {}).get("pageProps", {})
        stats_block = pp.get("stats", {})

        # Build URL map from FotMob's live season metadata
        url_map = {}
        for cat in stats_block.get("players", []) + stats_block.get("teams", []):
            cname = cat.get("name")
            curl = cat.get("fetchAllUrl")
            if cname and curl:
                url_map[cname] = curl

        # Extract live Serie A standings table
        standings = []
        tbl = pp.get("table", [])
        if tbl and isinstance(tbl, list):
            all_rows = tbl[0].get("data", {}).get("table", {}).get("all", [])
            for row in all_rows:
                raw_name = str(row.get("name", "")).strip()
                sq = FOTMOB_TO_FANTACALCIO_TEAM.get(raw_name, raw_name)
                scores_str = str(row.get("scoresStr", "0-0"))
                gf, ga = 0, 0
                if "-" in scores_str:
                    parts = scores_str.split("-")
                    try:
                        gf, ga = int(parts[0].strip()), int(parts[1].strip())
                    except Exception:
                        pass
                played = int(row.get("played", 0) or 0)
                pts = int(row.get("pts", 0) or 0)
                standings.append({
                    "team_id": row.get("id"),
                    "Squadra": sq,
                    "Posizione": int(row.get("idx", 0) or 0),
                    "Partite": played,
                    "Punti": pts,
                    "V": int(row.get("wins", 0) or 0),
                    "N": int(row.get("draws", 0) or 0),
                    "P": int(row.get("losses", 0) or 0),
                    "GF": gf,
                    "GS": ga,
                    "DR": gf - ga,
                    "PPG": round(pts / max(1, played), 2)
                })

        # Fetch all player & team stat JSONs concurrently
        to_fetch = [(k, url_map[k]) for k in (PLAYER_STAT_KEYS + TEAM_STAT_KEYS) if k in url_map]
        fetched_lists = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_fetch_stat_json, k, u) for k, u in to_fetch]
            for fut in as_completed(futs):
                k, sl = fut.result()
                fetched_lists[k] = sl

        # Merge player stats keyed by FotMob ParticipantId
        players_by_id = {}

        def _ensure_player(item):
            pid = item.get("ParticiantId") or item.get("ParticipantId")
            if pid is None:
                return None
            pid_key = str(pid)
            if pid_key not in players_by_id:
                raw_t = str(item.get("TeamName") or "").strip()
                players_by_id[pid_key] = {
                    "id": pid,
                    "player_name": str(item.get("ParticipantName") or "").strip(),
                    "team": FOTMOB_TO_FANTACALCIO_TEAM.get(raw_t, raw_t),
                    "minutes": int(item.get("MinutesPlayed") or 0),
                    "matches": int(item.get("MatchesPlayed") or 0),
                }
            else:
                # Keep maximum observed minutes/matches
                p = players_by_id[pid_key]
                mp_v = int(item.get("MinutesPlayed") or 0)
                gm_v = int(item.get("MatchesPlayed") or 0)
                if mp_v > p["minutes"]:
                    p["minutes"] = mp_v
                if gm_v > p["matches"]:
                    p["matches"] = gm_v
            return players_by_id[pid_key]

        for skey in PLAYER_STAT_KEYS:
            for item in fetched_lists.get(skey, []):
                p = _ensure_player(item)
                if p is None:
                    continue
                val = item.get("StatValue")
                sub = item.get("SubStatValue")
                if skey == "mins_played":
                    if val is not None:
                        p["minutes"] = max(p["minutes"], int(round(float(val))))
                elif skey == "expected_goals":
                    p["xG"] = float(val or 0.0)
                    if sub is not None:
                        p["goals"] = int(round(float(sub)))
                elif skey == "expected_goals_per_90":
                    p["xG_90"] = float(val or 0.0)
                elif skey == "expected_assists":
                    p["xA"] = float(val or 0.0)
                elif skey == "expected_assists_per_90":
                    p["xA_90"] = float(val or 0.0)
                elif skey == "total_scoring_att":
                    p["shots_90"] = float(val or 0.0)
                elif skey == "ontarget_scoring_att":
                    p["sot_90"] = float(val or 0.0)
                elif skey == "total_att_assist":
                    p["chances_created"] = float(val or 0.0)
                    if sub is not None:
                        p["key_passes_90"] = float(sub or 0.0)
                elif skey == "accurate_pass":
                    p["acc_passes_90"] = float(val or 0.0)
                    if sub is not None:
                        p["pass_acc_pct"] = float(sub or 0.0)
                elif skey == "total_tackle":
                    p["tackles_90"] = float(val or 0.0)
                elif skey == "ball_recovery":
                    p["recoveries_90"] = float(val or 0.0)
                elif skey == "interception":
                    p["interceptions_90"] = float(val or 0.0)
                elif skey == "_goals_prevented":
                    gp = float(val or 0.0)
                    ga = float(sub or 0.0)
                    p["goals_prevented"] = round(gp, 2)
                    p["gk_ga"] = int(round(ga))
                    p["psxg"] = round(gp + ga, 2)
                elif skey == "_save_percentage":
                    p["save_pct"] = round(float(val or 0.0), 1)
                elif skey == "clean_sheet":
                    p["clean_sheets"] = int(round(float(val or 0.0)))

        # Merge team xG / xGA metrics
        teams_metrics = {}
        for s_row in standings:
            sq = s_row["Squadra"]
            teams_metrics[sq] = {
                "matches": s_row["Partite"],
                "xG_tot": 0.0,
                "xGA_tot": 0.0,
                "xG_per_game": 1.30,
                "xGA_per_game": 1.30,
                "xG_Diff": 0.0
            }

        for item in fetched_lists.get("expected_goals_team", []):
            raw_t = str(item.get("ParticipantName") or item.get("TeamName") or "").strip()
            sq = FOTMOB_TO_FANTACALCIO_TEAM.get(raw_t, raw_t)
            mp = max(1, int(item.get("MatchesPlayed") or 1))
            xg_tot = float(item.get("StatValue") or 0.0)
            if sq not in teams_metrics:
                teams_metrics[sq] = {"matches": mp, "xG_tot": 0.0, "xGA_tot": 0.0, "xG_per_game": 1.30, "xGA_per_game": 1.30, "xG_Diff": 0.0}
            teams_metrics[sq]["matches"] = max(teams_metrics[sq]["matches"], mp)
            teams_metrics[sq]["xG_tot"] = round(xg_tot, 2)
            teams_metrics[sq]["xG_per_game"] = round(xg_tot / max(1, teams_metrics[sq]["matches"]), 2)

        for item in fetched_lists.get("expected_goals_conceded_team", []):
            raw_t = str(item.get("ParticipantName") or item.get("TeamName") or "").strip()
            sq = FOTMOB_TO_FANTACALCIO_TEAM.get(raw_t, raw_t)
            mp = max(1, int(item.get("MatchesPlayed") or 1))
            xga_tot = float(item.get("StatValue") or 0.0)
            if sq not in teams_metrics:
                teams_metrics[sq] = {"matches": mp, "xG_tot": 0.0, "xGA_tot": 0.0, "xG_per_game": 1.30, "xGA_per_game": 1.30, "xG_Diff": 0.0}
            teams_metrics[sq]["matches"] = max(teams_metrics[sq]["matches"], mp)
            teams_metrics[sq]["xGA_tot"] = round(xga_tot, 2)
            teams_metrics[sq]["xGA_per_game"] = round(xga_tot / max(1, teams_metrics[sq]["matches"]), 2)

        for sq, td in teams_metrics.items():
            td["xG_Diff"] = round(td["xG_per_game"] - td["xGA_per_game"], 2)

        max_matches_played = max([int(r.get("Partite", 0) or 0) for r in standings], default=0)
        payload = {
            "source": "FotMob (Opta)",
            "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "max_matches_played": max_matches_played,
            "standings": standings,
            "teams_metrics": teams_metrics,
            "players": list(players_by_id.values())
        }

        if payload["players"]:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(FOTMOB_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            _MEM_FOTMOB_CACHE = payload
            _MEM_FOTMOB_CACHE_TS = datetime.datetime.now()
            print(f"[FotMob] Synced {len(payload['players'])} players & {len(teams_metrics)} teams (Opta live, G{max_matches_played}).")
            return payload
    except Exception as e:
        print(f"[FotMob] Fetch warning: {e}")

    # Fallback to disk cache
    if os.path.exists(FOTMOB_CACHE_FILE):
        try:
            with open(FOTMOB_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
                _MEM_FOTMOB_CACHE = cached
                return cached
        except Exception:
            pass
    return {}


def _match_fotmob_to_master(
    fm_name: str,
    candidates: list,
    norm_to_orig: dict,
    is_gk_hint=None,
    master_gk_map: dict = None
) -> str:
    """
    Matches a FotMob full name (e.g., 'Francesco Pio Esposito', 'Albert Guðmundsson', 'Enrico Del Prato',
    'Josep Martínez', 'Lautaro Martínez', "Evan N'Dicka") against Fantacalcio master names within the
    same Serie A team (e.g., 'Esposito F.P.', 'Gudmundsson A.', 'Delprato', 'Martinez Jo.', 'Martinez L.', 'Ndicka').
    """
    if not fm_name or not candidates:
        return None

    def _role_compatible(cand_orig: str) -> bool:
        if is_gk_hint is None or not master_gk_map:
            return True
        cand_gk = master_gk_map.get(cand_orig)
        if cand_gk is None:
            return True
        return bool(cand_gk) == bool(is_gk_hint)

    nf = _transliterate_name(fm_name)
    nf_compact = _compact_name(fm_name)

    if nf in norm_to_orig and _role_compatible(norm_to_orig[nf]):
        return norm_to_orig[nf]

    tokens = [t for t in re.split(r'[\s-]+', nf) if t]
    if not tokens:
        return None

    surname = tokens[-1]
    surname_compact = re.sub(r'[^a-z0-9]', '', surname)
    first_tokens = tokens[:-1]

    # 1. Exact surname / compact surname match within team
    surname_hits = []
    for c_norm, c_orig in norm_to_orig.items():
        c_parts = [t for t in re.split(r'[\s.]+', c_norm) if t]
        if not c_parts:
            continue
        c_compact = re.sub(r'[^a-z0-9]', '', c_norm)
        c_first_compact = re.sub(r'[^a-z0-9]', '', c_parts[0])
        c_base_no_initials = [p for p in c_parts if len(p) > 1]
        c_base_compact = re.sub(r'[^a-z0-9]', '', "".join(c_base_no_initials))

        matched_surname = (
            c_parts[0] == surname
            or c_first_compact == surname_compact
            or (len(c_base_no_initials) >= 1 and " ".join(c_base_no_initials) in nf)
            or (len(c_compact) >= 4 and nf_compact.endswith(c_compact))
            or (len(c_base_compact) >= 5 and nf_compact.endswith(c_base_compact))
        )
        if matched_surname:
            surname_hits.append((c_norm, c_orig, c_parts))

    # Filter by GK/outfield role consistency when available
    if len(surname_hits) > 1 and is_gk_hint is not None and master_gk_map:
        role_filtered = [h for h in surname_hits if _role_compatible(h[1])]
        if role_filtered:
            surname_hits = role_filtered

    if len(surname_hits) == 1 and _role_compatible(surname_hits[0][1]):
        return surname_hits[0][1]

    # 2. Disambiguate homonyms in same team using initials & 2-letter prefixes
    #    (e.g., Martinez Jo. vs Martinez L., Esposito F.P. vs Esposito Se., Rrahmani Al. vs Rrahmani)
    if len(surname_hits) > 1 and first_tokens:
        fm_initials = "".join(t[0] for t in first_tokens if t)
        fm_first = first_tokens[0]
        best_c = None
        best_score = -1
        for c_norm, c_orig, c_parts in surname_hits:
            if not _role_compatible(c_orig):
                continue
            # Disambiguator tokens are everything after the surname (e.g., ['jo'], ['l'], ['f', 'p'], ['se'])
            disamb_parts = [p for p in c_parts[1:] if p]
            c_initials = "".join(p[0] for p in disamb_parts)
            score = 0
            if disamb_parts:
                # 2+ letter prefix match like 'jo' -> 'josep', 'se' -> 'sebastiano', 'al' -> 'albion'
                if len(disamb_parts[0]) >= 2 and fm_first.startswith(disamb_parts[0]):
                    score = 20 + len(disamb_parts[0])
                elif len(disamb_parts) >= 2 and fm_initials.startswith(c_initials):
                    score = 15 + len(c_initials)
                elif len(disamb_parts[0]) == 1 and fm_first.startswith(disamb_parts[0]):
                    score = 10
                elif c_initials and fm_initials.startswith(c_initials):
                    score = 8 + len(c_initials)
            else:
                # Plain surname with no initial (e.g., 'Rrahmani' vs 'Rrahmani Al.') gets small fallback
                score = 1
            if score > best_score:
                best_score = score
                best_c = c_orig
        if best_c and best_score > 0:
            return best_c

    # 3. Check if any master candidate's full normalized tokens are a subset of FotMob full name
    for c_norm, c_orig in norm_to_orig.items():
        if not _role_compatible(c_orig):
            continue
        c_words = [w for w in re.split(r'[\s.-]+', c_norm) if len(w) >= 2]
        if c_words and all(w in tokens for w in c_words):
            return c_orig

    # 4. Compact full-name containment check (handles 'Delprato' inside 'Enrico Del Prato', 'Ndicka' inside "Evan N'Dicka")
    for c_norm, c_orig in norm_to_orig.items():
        if not _role_compatible(c_orig):
            continue
        c_compact = re.sub(r'[^a-z0-9]', '', c_norm)
        if len(c_compact) >= 5 and (c_compact in nf_compact or nf_compact in c_compact):
            return c_orig

    # 5. Fallback to fuzzy matcher (respecting role consistency)
    fuzzy_hit = match_player_name(nf, candidates)
    if fuzzy_hit and _role_compatible(fuzzy_hit):
        return fuzzy_hit
    return None


def sync_fotmob_metrics(df_master: pd.DataFrame, force_refresh: bool = False) -> tuple:
    """
    Enriches df_master with live Opta metrics from FotMob:
    - Real minutes played, games, Min_Per_Pres
    - Real xG, xG/90, xA, xA/90, Tiri/90, Tiri in Porta/90, Key Passes/90
    - Real Pass Accuracy %, Tackles/90, Recoveries/90
    - Real Goalkeeper PSxG, Goals Prevented, Save %, Clean Sheets
    Returns: (df_enriched, matched_count)
    """
    if df_master is None or df_master.empty:
        return df_master, 0

    fm_data = fetch_fotmob_serie_a(force_refresh=force_refresh)
    fm_players = fm_data.get("players", [])
    if not fm_players:
        return df_master, 0

    # Group master names by Serie A team
    team_master_names = {}
    team_norm_maps = {}
    all_master_names = df_master['Giocatore'].tolist()
    all_norm_map = {_transliterate_name(n): n for n in all_master_names}
    master_team_map = {}
    master_gk_map = {}

    for _, r in df_master.iterrows():
        pname = str(r['Giocatore']).strip()
        sq = str(r.get('Squadra', '')).strip()
        is_gk = ('Por' in str(r.get('RuoloMantra', ''))) or (str(r.get('RuoloClassic', '')) == 'P')
        master_team_map[pname] = sq
        master_gk_map[pname] = is_gk
        team_master_names.setdefault(sq, []).append(pname)
        team_norm_maps.setdefault(sq, {})[_transliterate_name(pname)] = pname

    # Match FotMob players to master names (strictly team-first + role-consistent to prevent homonym collisions)
    matched_data = {}
    for fm_p in fm_players:
        fm_name = fm_p.get("player_name", "")
        raw_fm_team = fm_p.get("team", "")
        fm_team = FOTMOB_TO_FANTACALCIO_TEAM.get(raw_fm_team, raw_fm_team)
        nf_key = (_transliterate_name(fm_name), fm_team)

        # Infer GK/outfield hint from Opta stat profile
        if any(k in fm_p for k in ("goals_prevented", "save_pct", "psxg")):
            is_gk_hint = True
        elif float(fm_p.get("xG", 0.0) or 0.0) >= 0.25 or float(fm_p.get("shots_90", 0.0) or 0.0) >= 0.4:
            is_gk_hint = False
        else:
            is_gk_hint = None

        target = None
        if nf_key in FOTMOB_PLAYER_ALIASES and FOTMOB_PLAYER_ALIASES[nf_key] in master_team_map:
            target = FOTMOB_PLAYER_ALIASES[nf_key]
        if not target and fm_team in team_master_names:
            target = _match_fotmob_to_master(
                fm_name,
                team_master_names[fm_team],
                team_norm_maps[fm_team],
                is_gk_hint=is_gk_hint,
                master_gk_map=master_gk_map
            )
        if not target:
            target = _match_fotmob_to_master(
                fm_name,
                all_master_names,
                all_norm_map,
                is_gk_hint=is_gk_hint,
                master_gk_map=master_gk_map
            )

        if target:
            if target in matched_data:
                existing = matched_data[target]
                m_team = master_team_map.get(target, "")
                ex_team = FOTMOB_TO_FANTACALCIO_TEAM.get(existing.get("team", ""), existing.get("team", ""))
                if fm_team == m_team and ex_team != m_team:
                    matched_data[target] = fm_p
                elif fm_team == ex_team and fm_p.get("minutes", 0) > existing.get("minutes", 0):
                    matched_data[target] = fm_p
            else:
                matched_data[target] = fm_p

    updated_records = []
    matched_count = 0

    for _, row in df_master.iterrows():
        pname = str(row['Giocatore']).strip()
        r_dict = row.to_dict()

        if pname in matched_data:
            fp = matched_data[pname]
            matched_count += 1

            mins = int(fp.get("minutes", 0) or 0)
            mp = max(1, int(fp.get("matches", 0) or 0))
            p90 = max(0.5, mins / 90.0) if mins > 0 else 1.0

            xg_tot = round(float(fp.get("xG", 0.0) or 0.0), 2)
            xa_tot = round(float(fp.get("xA", 0.0) or 0.0), 2)
            xg_90 = round(float(fp.get("xG_90", 0.0) or (xg_tot / p90 if mins >= 25 else 0.0)), 2)
            xa_90 = round(float(fp.get("xA_90", 0.0) or (xa_tot / p90 if mins >= 25 else 0.0)), 2)

            shots_90 = round(float(fp.get("shots_90", 0.0) or 0.0), 1)
            sot_90 = round(float(fp.get("sot_90", 0.0) or 0.0), 1)
            if "key_passes_90" in fp and fp["key_passes_90"] is not None:
                kp_90 = round(float(fp["key_passes_90"]), 1)
            elif "chances_created" in fp and mins >= 25:
                kp_90 = round(float(fp["chances_created"]) / p90, 1)
            else:
                kp_90 = 0.0

            pass_acc = round(float(fp.get("pass_acc_pct", 0.0) or 0.0), 1)
            tackles_90 = round(float(fp.get("tackles_90", 0.0) or 0.0), 1)
            rec_90 = round(float(fp.get("recoveries_90", 0.0) or 0.0), 1)

            min_per_pres = round(min(90.0, mins / mp), 1) if mins > 0 else 0.0

            r_dict['Minuti_Reali'] = mins
            r_dict['Min_Per_Pres'] = min_per_pres
            r_dict['Understat_Games'] = mp
            r_dict['Understat_Minutes'] = mins
            r_dict['xG_Tot'] = xg_tot
            r_dict['xG_90'] = xg_90
            r_dict['npxG_90'] = xg_90  # Opta FotMob xG/90
            r_dict['xA_Tot'] = xa_tot
            r_dict['xA_90'] = xa_90
            r_dict['Tiri_90'] = shots_90
            r_dict['Tiri_Porta_90'] = sot_90
            r_dict['Key_Passes_90'] = kp_90
            if pass_acc > 0:
                r_dict['Pass_Acc_Pct'] = pass_acc
            if tackles_90 > 0:
                r_dict['Tackles_90'] = tackles_90
            elif mins >= 45:
                r_dict['Tackles_90'] = 0.0
            if rec_90 > 0:
                r_dict['Recuperi_90'] = rec_90
            elif mins >= 45:
                r_dict['Recuperi_90'] = 0.0

            r_dict['Understat_Matched'] = True
            r_dict['FotMob_Matched'] = True

            # Goalkeeper real Opta metrics when present
            is_gk = ('Por' in str(r_dict.get('RuoloMantra', ''))) or (str(r_dict.get('RuoloClassic', '')) == 'P')
            if is_gk:
                if "save_pct" in fp and fp["save_pct"] > 0:
                    r_dict['Pct_Parate'] = fp["save_pct"]
                if "clean_sheets" in fp:
                    r_dict['Clean_Sheets_Tot'] = int(fp["clean_sheets"])
                if "goals_prevented" in fp:
                    gp_val = float(fp["goals_prevented"])
                    psxg_val = float(fp["psxg"])
                    r_dict['PSxG'] = round(psxg_val, 2)
                    r_dict['Goals_Prevented'] = round(gp_val, 2)
                    r_dict['Goals_Prevented_90'] = round(gp_val / max(1.0, p90), 2)
                    r_dict['FotMob_GK_Matched'] = True

            # Real Delta xG / xA & Signal
            gf = float(r_dict.get('GF', 0.0))
            ass = float(r_dict.get('ASS', 0.0))
            delta_xg = round(gf - xg_tot, 2)
            delta_xa = round(ass - xa_tot, 2)
            r_dict['Delta_xG'] = delta_xg
            r_dict['Delta_xA'] = delta_xa

            if delta_xg <= -0.75 or (xg_tot >= 1.5 and gf == 0):
                r_dict['Signal'] = "BUY-LOW (Sottoperforma xG)"
            elif delta_xg >= 1.40:
                r_dict['Signal'] = "SELL-HIGH (Sovraperforma xG)"
            elif xa_90 >= 0.22 or kp_90 >= 2.0:
                r_dict['Signal'] = "CREATORE ELITE (High xA)"
            elif xg_90 >= 0.40:
                r_dict['Signal'] = "BOMBER PURO (High xG)"
            else:
                r_dict['Signal'] = "NEUTRO"
        else:
            r_dict['FotMob_Matched'] = False

        updated_records.append(r_dict)

    return pd.DataFrame(updated_records), matched_count


def get_fotmob_teams_metrics(force_refresh: bool = False) -> dict:
    """Returns team-level Opta xG/game, xGA/game, and xG_Diff for all 20 Serie A clubs."""
    fm = fetch_fotmob_serie_a(force_refresh=force_refresh)
    return fm.get("teams_metrics", {})


def get_fotmob_team_defensive_xga(team_name: str) -> float:
    """Returns live Opta xGA/game conceded by the given Serie A club."""
    tm = get_fotmob_teams_metrics()
    if team_name in tm:
        return float(tm[team_name].get("xGA_per_game", 1.30))
    return 1.30


def get_fotmob_standings_df(force_refresh: bool = False) -> pd.DataFrame:
    """Returns live Serie A standings DataFrame from FotMob."""
    fm = fetch_fotmob_serie_a(force_refresh=force_refresh)
    rows = fm.get("standings", [])
    if not rows:
        return pd.DataFrame()
    df_s = pd.DataFrame(rows).sort_values(by=['Punti', 'DR', 'GF'], ascending=False).reset_index(drop=True)
    df_s.index += 1
    df_s['Posizione'] = df_s.index
    return df_s
