"""
Fantacalcio.it Direct API Integration for FantaPando.
Communicates directly with apileague.fantacalcio.it microservices using the official
app_key and the user's league Bearer token, with automatic token refresh via
/onboarding/v1/refresh whenever Fantacalcio invalidates the league JWT (ATH011/ATH004).

Features:
- Live synchronization of league teams and rosters.
- Native loan synchronization (extracting sDay and eDay).
- Automatic matchday-based loan expiration and cleanup.
- Automatic JWT refresh using TokenAuth when league state rotates.
- Resilient local persistence (fallback to offline cache).
"""

import os
import sys
import json
import base64
import datetime
import requests
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine.fanta_calendar import get_matchday_from_date
from engine.league_manager import (
    get_active_league_id,
    get_league_paths,
    load_loans_registry,
    save_loans_registry,
    save_league_rosters,
    save_league_metadata,
    reconcile_rosters_with_loans,
    sync_user_roster_from_league,
    get_active_my_team,
    set_active_my_team,
    DATA_DIR
)

# Official production app_key for leghe.fantacalcio.it client
PROD_APP_KEY = "ICiELOObd5DF5uJEATi77CRvHiiRuMU0"
BASE_API_URL = "https://apileague.fantacalcio.it"


def _extract_jwt_claims(jwt_token: str) -> dict:
    """Safely decodes the payload of a Fantacalcio JWT (without signature verification) to extract t_id and user_id."""
    try:
        clean = str(jwt_token or "").strip()
        if clean.startswith("Bearer "):
            clean = clean[7:].strip()
        parts = clean.split(".")
        if len(parts) < 2:
            return {}
        payload_b64 = parts[1]
        padding = "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8", errors="ignore")
        data = json.loads(decoded)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _detect_user_team_from_api(teams_raw: list, effective_auth: dict) -> tuple:
    """
    Identifies the authenticated user's team name and ID in teams_raw using JWT claims (t_id / user_id)
    and effective_auth['userId']. Handles team renames on Fantacalcio.it automatically.
    Returns: (team_name: str | None, team_id: int | None)
    """
    claims = _extract_jwt_claims(effective_auth.get('jwt', ''))
    target_tid = None
    target_uid = None
    for k in ('t_id', 'teamId', 'team_id', 'idt'):
        if claims.get(k) is not None:
            try:
                target_tid = int(claims[k])
                break
            except Exception:
                pass
    for k in ('user_id', 'userId', 'sub', 'idu', 'nameid'):
        if claims.get(k) is not None:
            try:
                target_uid = int(claims[k])
                break
            except Exception:
                pass
    if target_uid is None and effective_auth.get('userId') is not None:
        try:
            target_uid = int(effective_auth['userId'])
        except Exception:
            pass

    for t in teams_raw:
        tid = t.get('id')
        idu = t.get('idu')
        tname = str(t.get('n') or t.get('name') or t.get('squadra') or '').strip()
        if not tname:
            continue
        if target_tid is not None and tid is not None:
            try:
                if int(tid) == target_tid:
                    return tname, int(tid)
            except Exception:
                pass
        if target_uid is not None and idu is not None:
            try:
                if int(idu) == target_uid:
                    return tname, int(tid) if tid is not None else None
            except Exception:
                pass
    return None, None


def _build_browser_headers(jwt_token: str, extra: dict = None) -> dict:
    """Builds the exact browser headers expected by apileague.fantacalcio.it / CloudFront WAF."""
    clean = str(jwt_token or "").strip()
    if clean.startswith("Bearer "):
        clean = clean[7:].strip()
    headers = {
        'accept': 'application/json, text/plain, */*',
        'accept-language': 'it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7',
        'app_key': PROD_APP_KEY,
        'authorization': f'Bearer {clean}',
        'origin': 'https://leghe.fantacalcio.it',
        'referer': 'https://leghe.fantacalcio.it/',
        'sec-ch-ua': '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'same-site',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
    }
    if extra:
        headers.update(extra)
    return headers


def parse_auth_input(raw_input) -> dict:
    """
    Normalizes either a bare JWT string, a JSON string (optionally quote-wrapped),
    or a dict into a standard auth dict: {jwt, tokenAuth, userId, leagueId}.
    """
    if isinstance(raw_input, dict):
        jwt_val = str(raw_input.get('jwt') or raw_input.get('token') or raw_input.get('fantacalcio_token') or '').strip()
        if jwt_val.startswith("Bearer "):
            jwt_val = jwt_val[7:].strip()
        return {
            'jwt': jwt_val,
            'tokenAuth': str(raw_input.get('tokenAuth') or raw_input.get('fantacalcio_token_auth') or '').strip(),
            'userId': raw_input.get('userId') or raw_input.get('fantacalcio_user_id'),
            'leagueId': raw_input.get('leagueId') or raw_input.get('fantacalcio_league_id')
        }

    text = str(raw_input or "").strip()
    # Strip accidental outer single/double quotes from browser console copy
    if (text.startswith("'") and text.endswith("'")) or (text.startswith('"') and text.endswith('"')):
        inner = text[1:-1].strip()
        if inner.startswith("{") and inner.endswith("}"):
            text = inner

    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parse_auth_input(parsed)
        except Exception:
            pass

    if text.startswith("Bearer "):
        text = text[7:].strip()

    return {
        'jwt': text,
        'tokenAuth': '',
        'userId': None,
        'leagueId': None
    }


def get_stored_api_auth(league_id=None) -> dict:
    """Retrieves the full stored Fantacalcio API auth bundle from league_config.json."""
    paths = get_league_paths(league_id)
    cfg_file = paths.get('config')
    if cfg_file and os.path.exists(cfg_file):
        try:
            with open(cfg_file, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                return {
                    'jwt': str(cfg.get('fantacalcio_token', '')).strip(),
                    'tokenAuth': str(cfg.get('fantacalcio_token_auth', '')).strip(),
                    'userId': cfg.get('fantacalcio_user_id'),
                    'leagueId': cfg.get('fantacalcio_league_id'),
                    'token_updated_at': cfg.get('token_updated_at', '')
                }
        except Exception:
            pass
    return {'jwt': '', 'tokenAuth': '', 'userId': None, 'leagueId': None, 'token_updated_at': ''}


def save_stored_api_auth(auth_bundle: dict, league_id=None) -> bool:
    """Saves the full Fantacalcio API auth bundle (including auto-refresh credentials) into league_config.json."""
    paths = get_league_paths(league_id)
    cfg_file = paths.get('config')
    if not cfg_file:
        return False
    try:
        cfg = {}
        if os.path.exists(cfg_file):
            with open(cfg_file, 'r', encoding='utf-8') as f:
                cfg = json.load(f)

        norm = parse_auth_input(auth_bundle)
        cfg['fantacalcio_token'] = norm.get('jwt', '')
        if norm.get('tokenAuth'):
            cfg['fantacalcio_token_auth'] = norm['tokenAuth']
        elif norm.get('jwt') == '':
            # Explicit clear
            cfg.pop('fantacalcio_token_auth', None)
            cfg.pop('fantacalcio_user_id', None)
            cfg.pop('fantacalcio_league_id', None)

        if norm.get('userId') is not None:
            try:
                cfg['fantacalcio_user_id'] = int(norm['userId'])
            except Exception:
                cfg['fantacalcio_user_id'] = norm['userId']
        if norm.get('leagueId') is not None:
            try:
                cfg['fantacalcio_league_id'] = int(norm['leagueId'])
            except Exception:
                cfg['fantacalcio_league_id'] = norm['leagueId']

        cfg['token_updated_at'] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(cfg_file, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


def get_stored_api_token(league_id=None) -> str:
    """Retrieves the stored Fantacalcio API JWT token from the league configuration."""
    return get_stored_api_auth(league_id).get('jwt', '')


def save_stored_api_token(token: str, league_id=None) -> bool:
    """Saves the Fantacalcio API token (or JSON auth bundle) into the league configuration."""
    return save_stored_api_auth(parse_auth_input(token), league_id=league_id)


def refresh_league_jwt(auth_bundle: dict, league_id=None) -> dict:
    """
    Calls POST /onboarding/v1/refresh using TokenAuth, UserId, LeagueId and the previous JWT
    to obtain a fresh valid league JWT whenever Fantacalcio invalidates the old one (ATH011/ATH004).
    """
    norm = parse_auth_input(auth_bundle)
    if not norm.get('tokenAuth') or not norm.get('userId') or not norm.get('leagueId'):
        return {}

    headers = _build_browser_headers(
        norm.get('jwt', ''),
        extra={
            'Content-Type': 'application/json',
            'X-Retry': 'true'
        }
    )
    payload = {
        "LeagueId": int(norm['leagueId']),
        "JWT": "",
        "UserId": int(norm['userId']),
        "TokenAuth": norm['tokenAuth']
    }
    try:
        resp = requests.post(
            f"{BASE_API_URL}/onboarding/v1/refresh",
            headers=headers,
            json=payload,
            timeout=15
        )
        if resp.status_code == 200:
            res = resp.json()
            new_jwt = str(res.get('jwt') or '').strip()
            new_ta = str(res.get('tokenAuth') or norm['tokenAuth']).strip()
            if new_jwt:
                updated = {
                    'jwt': new_jwt,
                    'tokenAuth': new_ta,
                    'userId': res.get('userId') or norm['userId'],
                    'leagueId': res.get('leagueId') or norm['leagueId']
                }
                if league_id:
                    save_stored_api_auth(updated, league_id=league_id)
                return updated
    except Exception:
        pass
    return {}


def fetch_raw_league_data(token_or_bundle, league_id=None) -> tuple:
    """
    Calls the apileague.fantacalcio.it endpoint to fetch all teams, rosters, and loans.
    Automatically triggers /onboarding/v1/refresh on 401 (ATH011/ATH004) if TokenAuth is available.
    Returns: (raw_payload: dict|list, effective_auth: dict)
    """
    auth = parse_auth_input(token_or_bundle)
    # Merge stored auto-refresh fields if only a bare JWT was passed
    if league_id and (not auth.get('tokenAuth') or not auth.get('userId') or not auth.get('leagueId')):
        stored = get_stored_api_auth(league_id)
        if not auth.get('jwt'):
            auth['jwt'] = stored.get('jwt', '')
        if not auth.get('tokenAuth'):
            auth['tokenAuth'] = stored.get('tokenAuth', '')
        if not auth.get('userId'):
            auth['userId'] = stored.get('userId')
        if not auth.get('leagueId'):
            auth['leagueId'] = stored.get('leagueId')

    if not auth.get('jwt') and not auth.get('tokenAuth'):
        raise ValueError("Token API non fornito o vuoto.")

    endpoints_to_try = [
        f"{BASE_API_URL}/onboarding/v1/league/teams?page=1&pageSize=50",
        f"{BASE_API_URL}/market/v1/user/action/teamplayers/A"
    ]

    refreshed_once = False
    last_error = None

    for _attempt in range(2):
        headers = _build_browser_headers(auth.get('jwt', ''))
        needs_refresh = False

        for ep in endpoints_to_try:
            try:
                resp = requests.get(ep, headers=headers, timeout=15)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, (dict, list)):
                        return data, auth
                elif resp.status_code in (401, 403):
                    err_code = ""
                    try:
                        err_code = str(resp.json().get("code", ""))
                    except Exception:
                        pass
                    last_error = f"Errore autorizzazione ({resp.status_code} {err_code}): Token di sessione scaduto o non valido."
                    if resp.status_code == 401 and not refreshed_once and auth.get('tokenAuth'):
                        needs_refresh = True
                        break
                else:
                    last_error = f"Errore HTTP {resp.status_code} su endpoint {ep}."
            except Exception as e:
                last_error = f"Errore di rete: {str(e)}"

        if needs_refresh and not refreshed_once:
            refreshed_once = True
            new_auth = refresh_league_jwt(auth, league_id=league_id)
            if new_auth and new_auth.get('jwt'):
                auth = new_auth
                continue
        break

    raise RuntimeError(last_error or "Impossibile recuperare i dati da Fantacalcio.it.")


def sync_league_from_fantacalcio_api(token, league_id=None, df_master=None) -> tuple:
    """
    Performs full end-to-end synchronization from Fantacalcio.it:
    1. Fetches teams, players, and active loans with sDay and eDay (auto-refreshing JWT if needed).
    2. Maps players to official master dataset (names, Mantra roles, stats).
    3. Auto-expires loans where eDay < current_matchday.
    4. Updates loans_registry.json and league_rosters.json.
    5. Stores auth bundle for continuous zero-click background sync.

    Returns: (success: bool, message: str, stats: dict)
    """
    lid = league_id or get_active_league_id()

    # Load master player dictionary if not supplied
    if df_master is None or df_master.empty:
        master_csv = os.path.join(DATA_DIR, "players_master.csv")
        if os.path.exists(master_csv):
            try:
                df_master = pd.read_csv(master_csv)
            except Exception:
                df_master = pd.DataFrame()

    player_map_by_cod = {}
    if df_master is not None and not df_master.empty and 'Cod' in df_master.columns:
        for _, row in df_master.iterrows():
            try:
                cod_int = int(row['Cod'])
                player_map_by_cod[cod_int] = row.to_dict()
            except Exception:
                pass

    try:
        raw_payload, effective_auth = fetch_raw_league_data(token, league_id=lid)
    except Exception as e:
        return False, str(e), {}

    # Extract team array
    teams_raw = []
    if isinstance(raw_payload, dict):
        if 'data' in raw_payload and isinstance(raw_payload['data'], list):
            teams_raw = raw_payload['data']
        elif 'teams' in raw_payload and isinstance(raw_payload['teams'], list):
            teams_raw = raw_payload['teams']
        elif 'squadre' in raw_payload and isinstance(raw_payload['squadre'], list):
            teams_raw = raw_payload['squadre']
    elif isinstance(raw_payload, list):
        teams_raw = raw_payload

    if not teams_raw:
        return False, "Nessuna squadra trovata nella risposta dell'API di Fantacalcio.it.", {}

    # Map team IDs to team names
    team_names_by_id = {}
    for t in teams_raw:
        tid = t.get('id')
        tname = str(t.get('n') or t.get('name') or t.get('squadra') or f"Squadra_{tid}").strip()
        if tid is not None:
            team_names_by_id[tid] = tname

    # Determine current Serie A matchday
    current_giornata = 1
    try:
        current_giornata, _ = get_matchday_from_date()
    except Exception:
        pass

    # Extract all loans across all teams, deduplicating by unique loan identity
    seen_loan_keys = set()
    unique_loans_raw = []
    for t in teams_raw:
        pls = t.get('pl') or t.get('loans') or []
        for l in pls:
            p_cod = l.get('id') or l.get('playerId')
            t_from = l.get('tFrom') or l.get('from')
            t_to = l.get('tTo') or l.get('to')
            s_day = int(l.get('sDay') or 1)
            e_day = int(l.get('eDay') or 38)
            key = (p_cod, t_from, t_to, s_day, e_day)
            if key not in seen_loan_keys:
                seen_loan_keys.add(key)
                unique_loans_raw.append(l)

    # Process loans: active vs terminated
    active_loans_reg = []
    terminated_loans_reg = []
    loan_lookup_active = {}  # (player_cod, borrower_team_id) -> loan_dict

    for l in unique_loans_raw:
        p_cod = l.get('id') or l.get('playerId')
        t_from = l.get('tFrom') or l.get('from')
        t_to = l.get('tTo') or l.get('to')
        s_day = int(l.get('sDay') or 1)
        e_day = int(l.get('eDay') or 38)

        owner_name = team_names_by_id.get(t_from, f"Team_{t_from}")
        borrower_name = team_names_by_id.get(t_to, f"Team_{t_to}")

        p_info = player_map_by_cod.get(int(p_cod)) if p_cod is not None else None
        p_name = p_info.get('Giocatore') if p_info else f"Calciatore_{p_cod}"

        is_expired = current_giornata > e_day

        loan_record = {
            'player_name': p_name,
            'player_cod': p_cod,
            'owner_team': owner_name,
            'owner_team_id': t_from,
            'borrower_team': borrower_name,
            'borrower_team_id': t_to,
            'start_matchday': s_day,
            'end_matchday': e_day,
            'sDay': s_day,
            'eDay': e_day,
            'scadenza_giornata': e_day,
            'cost': 1,
            'loan_fee': 0,
            'status': 'expired' if is_expired else 'active'
        }

        if is_expired:
            terminated_loans_reg.append({
                'player_name': p_name,
                'owner_team': owner_name,
                'borrower_team': borrower_name,
                'terminated_at': f"Auto-scaduto alla G{current_giornata} (scadenza: G{e_day})"
            })
        else:
            active_loans_reg.append(loan_record)
            if p_cod is not None:
                loan_lookup_active[(int(p_cod), t_to)] = loan_record

    # Parse rosters per team
    parsed_league_rosters = {}
    total_players = 0

    for t in teams_raw:
        t_id = t.get('id')
        t_name = team_names_by_id.get(t_id, f"Squadra_{t_id}")
        roster_list = []

        cal_str = t.get('cal') or ""
        cs_str = t.get('cs') or ""

        cal_ids = [int(x.strip()) for x in str(cal_str).split(';') if x.strip().isdigit()]
        costs = [int(x.strip()) for x in str(cs_str).split(';') if x.strip().isdigit()]

        while len(costs) < len(cal_ids):
            costs.append(1)

        for idx, cod in enumerate(cal_ids):
            cost_val = costs[idx] if idx < len(costs) else 1
            p_data = player_map_by_cod.get(cod)

            if p_data:
                player_entry = {
                    'Cod': cod,
                    'Giocatore': str(p_data.get('Giocatore', f'Calciatore {cod}')),
                    'NomeGrezzo': str(p_data.get('Giocatore', f'Calciatore {cod}')),
                    'Squadra': str(p_data.get('Squadra', 'Serie A')),
                    'RuoloClassic': str(p_data.get('RuoloClassic', 'C')),
                    'RuoloMantra': str(p_data.get('RuoloMantra', 'C')),
                    'Costo': cost_val,
                    'FuoriSerieA': False,
                    'InPrestito': False,
                    'Prestito_OUT': False
                }
            else:
                player_entry = {
                    'Cod': cod,
                    'Giocatore': f'Calciatore {cod}',
                    'NomeGrezzo': f'Calciatore {cod}',
                    'Squadra': 'Serie A',
                    'RuoloClassic': 'C',
                    'RuoloMantra': 'C',
                    'Costo': cost_val,
                    'FuoriSerieA': False,
                    'InPrestito': False,
                    'Prestito_OUT': False
                }

            # Check if this player is in an active loan into this team
            if (cod, t_id) in loan_lookup_active:
                loan_info = loan_lookup_active[(cod, t_id)]
                player_entry['InPrestito'] = True
                player_entry['Controparte'] = loan_info['owner_team']
                player_entry['Costo'] = loan_info.get('loan_fee', 0)
                player_entry['Prestito_OUT'] = False
            elif cost_val == 0:
                # If Cost == 0 but NOT in active loans -> expired ghost loan, skip it!
                continue

            roster_list.append(player_entry)

        parsed_league_rosters[t_name] = roster_list
        total_players += len(roster_list)

    # Flag Prestito_OUT on owner rosters
    for loan_info in active_loans_reg:
        o_name = loan_info['owner_team']
        p_cod = loan_info.get('player_cod')
        if o_name in parsed_league_rosters:
            for p in parsed_league_rosters[o_name]:
                if p.get('Cod') == p_cod or p.get('Giocatore').strip().lower() == loan_info['player_name'].strip().lower():
                    p['Prestito_OUT'] = True
                    p['Controparte'] = loan_info['borrower_team']
                    break

    # Update loans_registry.json
    existing_reg = load_loans_registry(lid)
    existing_term = existing_reg.get('terminated_loans', [])
    combined_term_map = {(t.get('player_name', '').strip().lower(), t.get('borrower_team', '').strip().lower()): t for t in existing_term}
    for t in terminated_loans_reg:
        combined_term_map[(t.get('player_name', '').strip().lower(), t.get('borrower_team', '').strip().lower())] = t

    updated_registry = {
        'league_id': lid,
        'loans': active_loans_reg,
        'terminated_loans': list(combined_term_map.values()),
        'last_updated': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        'sync_source': 'Fantacalcio.it API'
    }
    save_loans_registry(updated_registry, lid)

    # Reconcile & save league rosters
    reconcile_rosters_with_loans(parsed_league_rosters, league_id=lid, df_master=df_master)
    save_league_rosters(parsed_league_rosters, league_id=lid)

    # Save full auth bundle (including auto-refresh TokenAuth)
    save_stored_api_auth(effective_auth, league_id=lid)

    # Update metadata
    save_league_metadata(
        source="Fantacalcio.it API Live Sync",
        filename=f"API_Live_{lid}",
        league_id=lid,
        extra={
            'last_imported_file': 'Fantacalcio.it Direct API',
            'teams_count': len(parsed_league_rosters),
            'players_count': total_players,
            'active_loans_count': len(active_loans_reg),
            'expired_loans_count': len(terminated_loans_reg),
            'auto_refresh_enabled': bool(effective_auth.get('tokenAuth'))
        }
    )

    # Auto-detect user's team from API (handles team renames like Bluelock -> Pando F.C.)
    detected_user_team, detected_user_tid = _detect_user_team_from_api(teams_raw, effective_auth)
    try:
        paths = get_league_paths(lid)
        cfg_file = paths.get('config')
        stored_my_team = None
        if cfg_file and os.path.exists(cfg_file):
            with open(cfg_file, 'r', encoding='utf-8') as f:
                cfg_data = json.load(f)
                stored_my_team = cfg_data.get('my_team')

        if detected_user_team and detected_user_team in parsed_league_rosters:
            # Update persisted my_team whenever missing or stale (team renamed on Fantacalcio.it)
            if not stored_my_team or stored_my_team not in parsed_league_rosters:
                set_active_my_team(detected_user_team, persist_disk=True, league_id=lid)
                active_team = detected_user_team
            else:
                active_team = get_active_my_team(league_id=lid)
        else:
            active_team = get_active_my_team(league_id=lid)

        if active_team and active_team in parsed_league_rosters:
            sync_user_roster_from_league(parsed_league_rosters, team_name=active_team, league_id=lid)
    except Exception:
        pass

    summary_stats = {
        'teams_count': len(parsed_league_rosters),
        'players_count': total_players,
        'active_loans': len(active_loans_reg),
        'expired_loans': len(terminated_loans_reg),
        'auto_refresh_enabled': bool(effective_auth.get('tokenAuth')),
        'current_giornata': current_giornata,
        'detected_user_team': detected_user_team
    }

    msg = f"Sincronizzazione API completata: {len(parsed_league_rosters)} squadre, {total_players} calciatori e {len(active_loans_reg)} prestiti attivi (G{current_giornata})."
    return True, msg, summary_stats
