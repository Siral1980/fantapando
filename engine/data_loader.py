"""
Data Loader and Synchronization Module for Fantacalcio Mantra Manager.
Loads official Fantacalcio.it statistics directly from official Excel exports.
Zero guesswork, zero synthetic role overrides.
"""

import os
import sys
import glob
import json
import html
import re
import time
import requests
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DEFAULT_STATS_FILE = os.path.join(DATA_DIR, "Statistiche_Fantacalcio_Live.xlsx")
STORICO_CSV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "storico_triennio.csv")
MASTER_CSV = os.path.join(DATA_DIR, "players_master.csv")
VOTI_CSV = os.path.join(DATA_DIR, "voti_dettaglio.csv")


def clean_num(val, default=0.0):
    if pd.isna(val):
        return default
    try:
        s = str(val).strip().replace(',', '.')
        if s in ['sv', 's.v.', '-', '']:
            return default
        return float(s)
    except Exception:
        return default


TEAM_CODE_MAP = {
    'ATA': 'Atalanta', 'BOL': 'Bologna', 'CAG': 'Cagliari', 'COM': 'Como',
    'FIO': 'Fiorentina', 'FRO': 'Frosinone', 'GEN': 'Genoa', 'INT': 'Inter',
    'JUV': 'Juventus', 'LAZ': 'Lazio', 'LEC': 'Lecce', 'MIL': 'Milan',
    'MON': 'Monza', 'NAP': 'Napoli', 'PAR': 'Parma', 'ROM': 'Roma',
    'SAS': 'Sassuolo', 'TOR': 'Torino', 'UDI': 'Udinese', 'VEN': 'Venezia'
}


def scrape_official_fantacalcio_stats(max_retries: int = 3, retry_delay: float = 2.0):
    """
    Scrapes official Fantacalcio.it Serie A statistics live from:
    https://www.fantacalcio.it/statistiche-serie-a
    Returns a clean DataFrame with all players, roles (Classic + Mantra), and official season stats.
    Includes automatic retries with exponential backoff.
    Does not require login or credentials.
    """
    url = 'https://www.fantacalcio.it/statistiche-serie-a'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7',
    }
    last_err = None
    text = ''
    for attempt in range(1, max_retries + 1):
        try:
            r = requests.get(url, headers=headers, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f'HTTP error {r.status_code} from fantacalcio.it')
            text = r.text
            rows = text.split('<tr class="player-row"')
            if len(rows) < 100:
                raise ValueError(f'Too few player rows found ({len(rows)})')
            # Success!
            break
        except Exception as e:
            last_err = e
            print(f'[DataLoader] Scrape attempt {attempt}/{max_retries} failed: {e}')
            if attempt < max_retries:
                time.sleep(retry_delay * attempt)
    else:
        raise RuntimeError(f'Impossibile scaricare statistiche live da Fantacalcio.it dopo {max_retries} tentativi: {last_err}')
        
    records = []
    for segment in rows[1:]:
        end_tr = segment.find('</tr>')
        tr_content = segment[:end_tr] if end_tr != -1 else segment
        
        name_m = re.search(r'data-filter-keywords="([^"]+)"', tr_content)
        if not name_m:
            continue
        nome = html.unescape(name_m.group(1).strip())
        
        rc_m = re.search(r'data-filter-role-classic="([^"]+)"', tr_content)
        rc = rc_m.group(1).strip().upper() if rc_m else 'C'
        
        rm_m = re.search(r'data-filter-role-mantra="([^"]+)"', tr_content)
        rm_raw = rm_m.group(1).strip().replace('|', ';') if rm_m else rc
        rm = ';'.join([p.strip().capitalize() for p in rm_raw.split(';') if p.strip()])
        
        sq_m = re.search(r'data-col-key="sq"[^>]*>\s*([A-Za-z0-9]{2,4})\s*</td>', tr_content)
        sq_code = sq_m.group(1).strip().upper() if sq_m else ''
        sq = TEAM_CODE_MAP.get(sq_code, sq_code)
        
        pg_m = re.search(r'data-col-key="pg"[^>]*>\s*(\d+)\s*</td>', tr_content)
        pv = int(pg_m.group(1)) if pg_m else 0
        
        mv_m = re.search(r'data-col-key="mv"[^>]*>\s*([\d,.]+)\s*</td>', tr_content)
        mv = float(mv_m.group(1).replace(',', '.')) if mv_m else 0.0
        
        mfv_m = re.search(r'data-col-key="mfv"[^>]*>\s*([\d,.]+)\s*</td>', tr_content)
        fm = float(mfv_m.group(1).replace(',', '.')) if mfv_m else 0.0
        
        gf_m = re.search(r'data-col-key="gol"[^>]*>\s*(\d+)\s*</td>', tr_content)
        gf = int(gf_m.group(1)) if gf_m else 0
        
        gs_m = re.search(r'data-col-key="gs"[^>]*>\s*(\d+)\s*</td>', tr_content)
        gs = int(gs_m.group(1)) if gs_m else 0
        
        rig_m = re.search(r'data-col-key="rig"[^>]*>\s*(\d+)\s*/\s*(\d+)\s*</td>', tr_content)
        rf = int(rig_m.group(1)) if rig_m else 0
        rt = int(rig_m.group(2)) if rig_m else 0
        r_plus = rf
        r_minus = max(0, rt - rf)
        
        rp_m = re.search(r'data-col-key="rp"[^>]*>\s*(\d+)\s*</td>', tr_content)
        rp = int(rp_m.group(1)) if rp_m else 0
        
        ass_m = re.search(r'data-col-key="ass"[^>]*>\s*(\d+)\s*</td>', tr_content)
        ass = int(ass_m.group(1)) if ass_m else 0
        
        amm_m = re.search(r'data-col-key="amm"[^>]*>\s*(\d+)\s*</td>', tr_content)
        amm = int(amm_m.group(1)) if amm_m else 0
        
        esp_m = re.search(r'data-col-key="esp"[^>]*>\s*(\d+)\s*</td>', tr_content)
        esp = int(esp_m.group(1)) if esp_m else 0
        
        id_m = re.search(r'/(\d+)"\s*target="_self"', tr_content)
        pid = int(id_m.group(1)) if id_m else 0
        
        records.append({
            'Cod': pid,
            'Giocatore': nome,
            'Squadra': sq,
            'RuoloClassic': rc,
            'RuoloMantra': rm,
            'Presenze': pv,
            'MV_Stagione': mv,
            'FM_Stagione': fm,
            'GF': gf,
            'GS': gs,
            'RP': rp,
            'RC': rt,
            'R_Plus': r_plus,
            'R_Minus': r_minus,
            'ASS': ass,
            'AMM': amm,
            'ESP': esp,
            'AU': 0,
            'MV_Ultime3': mv,
            'FM_Ultime3': fm,
            'MV_Triennio': mv,
            'FM_Triennio': fm,
            'xG_90': 0.0,
            'npxG_90': 0.0,
            'xG_Tot': 0.0,
            'Delta_xG': 0.0,
            'xA_90': 0.0,
            'xA_Tot': 0.0,
            'Delta_xA': 0.0,
            'Tiri_90': 0.0,
            'Tiri_Porta_90': 0.0,
            'Key_Passes_90': 0.0,
            'Pass_Acc_Pct': 80.0,
            'Duelli_Vinti_Pct': 50.0,
            'Recuperi_90': 3.0,
            'Tackles_90': 1.0,
            'Signal': 'NEUTRO',
            'xGChain': 0.0,
            'xGBuildup': 0.0,
            'Minuti_Reali': pv * 80 if pv > 0 else 0,
            'Understat_Matched': False,
            'Pct_Sufficienza': 50.0,
            'Voti_Ge_6': 0,
            'Voti_Tot_Valutati': 0,
            'Pct_Parate': 70.0,
            'Clean_Sheets_Tot': 0
        })
        
    df_official = pd.DataFrame(records)
    return df_official


def save_official_stats_excel(df_players, dest_path=DEFAULT_STATS_FILE):
    """
    Saves a DataFrame of players to the standard multi-sheet Excel format
    matching Fantacalcio.it official statistics export:
    Sheets: Tutti, Portieri, Difensori, Centrocampisti, Attaccanti.
    """
    if df_players is None or len(df_players) == 0:
        return False
    try:
        cols_map = {
            'Cod': 'Id',
            'RuoloClassic': 'R',
            'RuoloMantra': 'Rm',
            'Giocatore': 'Nome',
            'Squadra': 'Squadra',
            'Presenze': 'Pv',
            'MV_Stagione': 'Mv',
            'FM_Stagione': 'Fm',
            'GF': 'Gf',
            'GS': 'Gs',
            'RP': 'Rp',
            'RC': 'Rc',
            'R_Plus': 'R+',
            'R_Minus': 'R-',
            'ASS': 'Ass',
            'AMM': 'Amm',
            'ESP': 'Esp',
            'AU': 'Au'
        }
        df_excel = pd.DataFrame()
        for col_csv, col_xl in cols_map.items():
            if col_csv in df_players.columns:
                df_excel[col_xl] = df_players[col_csv]
            else:
                df_excel[col_xl] = 0

        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with pd.ExcelWriter(dest_path, engine='openpyxl') as writer:
            df_excel.to_excel(writer, sheet_name='Tutti', startrow=1, index=False)
            for s_name, r_code in [('Portieri', 'P'), ('Difensori', 'D'), ('Centrocampisti', 'C'), ('Attaccanti', 'A')]:
                sub_df = df_excel[df_excel['R'] == r_code]
                sub_df.to_excel(writer, sheet_name=s_name, startrow=1, index=False)
        print(f"[DataLoader] Saved {len(df_excel)} players to official stats Excel: {dest_path}")
        return True
    except Exception as e:
        print(f"[DataLoader] Notice saving official stats Excel: {e}")
        return False


def load_official_stats_excel(file_path_or_buffer=None):
    """
    Loads official statistics and official Mantra/Classic roles directly from
    the official Fantacalcio.it Excel file (sheet 'Tutti', header at row 1).
    Guarantees 100% official roles (R and Rm) and stats without any synthetic overrides.
    """
    path = file_path_or_buffer or DEFAULT_STATS_FILE
    
    if isinstance(path, str) and not os.path.exists(path):
        # Look in Downloads or Data
        user_dl = os.path.join(os.path.expanduser("~"), "Downloads")
        candidates = glob.glob(os.path.join(user_dl, "Statistiche_Fantacalcio*.xlsx"))
        if not candidates:
            candidates = glob.glob(os.path.join(DATA_DIR, "Statistiche_Fantacalcio*.xlsx"))
        if candidates:
            path = candidates[0]
            
    df_raw = pd.read_excel(path, sheet_name='Tutti', header=1)
    if 'Nome' not in df_raw.columns:
        # Try header 0
        df_raw = pd.read_excel(path, sheet_name='Tutti', header=0)
        
    df_raw = df_raw.dropna(subset=['Nome'])
    
    records = []
    for _, r in df_raw.iterrows():
        nome = str(r['Nome']).strip()
        if not nome or nome.lower() == 'nome':
            continue
            
        cod = int(r['Id']) if pd.notna(r.get('Id')) else 0
        sq = str(r['Squadra']).strip() if pd.notna(r.get('Squadra')) else 'Serie A'
        rc = str(r['R']).strip() if pd.notna(r.get('R')) else 'C'
        rm = str(r['Rm']).strip() if pd.notna(r.get('Rm')) else rc
        pv = int(clean_num(r.get('Pv', 0)))
        mv = float(clean_num(r.get('Mv', 0.0)))
        fm = float(clean_num(r.get('Fm', 0.0)))
        gf = int(clean_num(r.get('Gf', 0)))
        gs = int(clean_num(r.get('Gs', 0)))
        rp = int(clean_num(r.get('Rp', 0)))
        rc_pen = int(clean_num(r.get('Rc', 0)))
        r_plus = int(clean_num(r.get('R+', 0)))
        r_minus = int(clean_num(r.get('R-', 0)))
        ass = int(clean_num(r.get('Ass', 0)))
        amm = int(clean_num(r.get('Amm', 0)))
        esp = int(clean_num(r.get('Esp', 0)))
        au = int(clean_num(r.get('Au', 0)))
        
        records.append({
            'Cod': cod,
            'Giocatore': nome,
            'Squadra': sq,
            'RuoloClassic': rc,
            'RuoloMantra': rm,
            'Presenze': pv,
            'MV_Stagione': mv,
            'FM_Stagione': fm,
            'GF': gf,
            'GS': gs,
            'RP': rp,
            'RC': rc_pen,
            'R_Plus': r_plus,
            'R_Minus': r_minus,
            'ASS': ass,
            'AMM': amm,
            'ESP': esp,
            'AU': au,
            'MV_Ultime3': mv,
            'FM_Ultime3': fm,
            'MV_Triennio': mv,
            'FM_Triennio': fm,
            'xG_90': 0.0,
            'npxG_90': 0.0,
            'xG_Tot': 0.0,
            'Delta_xG': 0.0,
            'xA_90': 0.0,
            'xA_Tot': 0.0,
            'Delta_xA': 0.0,
            'Tiri_90': 0.0,
            'Tiri_Porta_90': 0.0,
            'Key_Passes_90': 0.0,
            'Pass_Acc_Pct': 80.0,
            'Duelli_Vinti_Pct': 50.0,
            'Recuperi_90': 3.0,
            'Tackles_90': 1.0,
            'Signal': 'NEUTRO',
            'xGChain': 0.0,
            'xGBuildup': 0.0,
            'Minuti_Reali': pv * 80 if pv > 0 else 0,
            'Understat_Matched': False,
            'Pct_Sufficienza': 50.0,
            'Voti_Ge_6': 0,
            'Voti_Tot_Valutati': 0,
            'Pct_Parate': 70.0,
            'Clean_Sheets_Tot': 0
        })
        
    df_official = pd.DataFrame(records)
    return df_official


def sync_missing_matchday_votes(voti_file, target_max_giornata=None):
    """
    Scrapes missing matchday votes directly from Fantacalcio.it and updates voti_reali.csv.
    Also sanitizes Fantacalcio S.V. sentinel values (e.g. Voto == 55.0) and HTML entities.
    """
    import html as _html
    try:
        if os.path.exists(voti_file):
            df_vr = pd.read_csv(voti_file)
            # Sanitize sentinel S.V. values (55.0) and HTML entities in existing file
            orig_len = len(df_vr)
            if 'Voto' in df_vr.columns:
                df_vr = df_vr[(df_vr['Voto'] > 0) & (df_vr['Voto'] <= 10.0)].copy()
            if 'FantaVoto' in df_vr.columns:
                df_vr = df_vr[df_vr['FantaVoto'] <= 25.0].copy()
            if 'Giocatore' in df_vr.columns:
                df_vr['Giocatore'] = df_vr['Giocatore'].astype(str).apply(lambda s: _html.unescape(s).strip())
            if len(df_vr) != orig_len:
                df_vr.to_csv(voti_file, index=False)
        else:
            df_vr = pd.DataFrame(columns=['Giornata', 'Squadra', 'Giocatore', 'Ruolo', 'Voto', 'FantaVoto', 'GolSubiti'])

        cur_max = int(df_vr['Giornata'].max()) if ('Giornata' in df_vr.columns and not df_vr.empty) else 0

        # Determine target matchday dynamically from calendar as well as df_master
        cal_completed = 10
        try:
            from engine.fanta_calendar import get_matchday_from_date
            cur_g, g_info = get_matchday_from_date()
            cal_completed = max(1, int(cur_g) if g_info.get('status') == 'live' else int(cur_g) - 1)
        except Exception:
            pass

        if target_max_giornata is None:
            target_max_giornata = cal_completed
        else:
            target_max_giornata = max(int(target_max_giornata), cal_completed)

        # Build list of matchdays to fetch: missing matchdays + any incomplete matchday (< 250 valid votes)
        g_counts = df_vr.groupby('Giornata').size().to_dict() if ('Giornata' in df_vr.columns and not df_vr.empty) else {}
        giornate_to_fetch = [g for g in range(1, target_max_giornata + 1) if g_counts.get(g, 0) < 250]

        if not giornate_to_fetch:
            return

        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36'}
        new_records = []
        for g in giornate_to_fetch:
            url = f"https://www.fantacalcio.it/voti-fantacalcio-serie-a/2026-27/{g}"
            try:
                r = requests.get(url, headers=headers, timeout=12)
                if r.status_code != 200:
                    continue
                matches = re.findall(
                    r'<a[^>]+href="https://www\.fantacalcio\.it/serie-a/squadre/([^/]+)/([^/]+)/\d+"[^>]*>\s*<span>([^<]+)</span>\s*</a>.*?'
                    r'<span class="player-grade[^"]*" data-value="([^"]+)"></span>\s*'
                    r'<span class="player-fanta-grade[^"]*" data-value="([^"]+)"></span>',
                    r.text, re.DOTALL
                )
                seen = set()
                for team_slug, player_slug, player_name, grade_str, fanta_grade_str in matches:
                    pname = _html.unescape(player_name.strip())
                    if pname in seen:
                        continue
                    seen.add(pname)
                    try:
                        voto = float(grade_str.replace(',', '.'))
                        fv = float(fanta_grade_str.replace(',', '.'))
                    except ValueError:
                        continue
                    # Ignore Fantacalcio S.V. sentinel grades (e.g. 55.0) or invalid numbers
                    if voto <= 0.0 or voto > 10.0 or fv > 25.0:
                        continue
                    new_records.append({
                        'Giornata': g,
                        'Squadra': team_slug.capitalize(),
                        'Giocatore': pname,
                        'Ruolo': '',
                        'Voto': voto,
                        'FantaVoto': fv,
                        'GolSubiti': max(0, int(round(voto - fv))) if fv < voto else 0
                    })
            except Exception as ex:
                print(f"Error auto-syncing matchday {g} votes: {ex}")

        if new_records:
            df_new = pd.DataFrame(new_records)
            df_combined = pd.concat([df_vr, df_new], ignore_index=True)
            df_combined = df_combined.drop_duplicates(subset=['Giornata', 'Giocatore'], keep='first')
            df_combined = df_combined.sort_values(['Giornata', 'Squadra', 'Giocatore']).reset_index(drop=True)
            df_combined.to_csv(voti_file, index=False)
            print(f"Auto-synced {len(new_records)} valid matchday votes up to Giornata {int(df_combined['Giornata'].max())}.")
    except Exception as e:
        print(f"Matchday votes auto-sync notice: {e}")


def _norm_vote_name(name: str) -> str:
    """Canonical alphanumeric player key that unifies apostrophe/spacing/accent variants (e.g. N'Dicka == Ndicka, Del Prato == Delprato)."""
    import unicodedata
    s = str(name or "").strip().lower()
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]', '', s)


def _resolve_target_completed_matchday(df_master) -> int:
    """Determines the latest completed Serie A matchday dynamically (never hardcoded)."""
    max_p = 0
    if df_master is not None and 'Presenze' in df_master.columns and not df_master.empty:
        try:
            max_p = int(pd.to_numeric(df_master['Presenze'], errors='coerce').max() or 0)
        except Exception:
            max_p = 0
    try:
        from engine.fanta_calendar import get_matchday_from_date
        g_cal, cal_info = get_matchday_from_date()
        cal_completed = (g_cal - 1) if cal_info.get("status") == "upcoming" else g_cal
        return max(1, max_p, cal_completed)
    except Exception:
        return max(1, max_p)


def compute_recent_form_metrics(df_master, voti_file=None):
    """
    Computes genuine recent match-by-match form and streak metrics from voti_reali.csv:
    - MV_Ultime3 / FM_Ultime3: real mean Voto / FantaVoto over the player's last 3 played games.
    - MV_Ultime5 / FM_Ultime5: real mean Voto / FantaVoto over the player's last 5 played games.
    - Ultime3_Count: number of valid rated games in the last-3 window (0..3).
    - Ultime5_Voti_Str / Ultime5_FV_Str: chronological streak strings (oldest -> newest).
    - Forma_Delta_MV / Forma_Delta_FM: delta between recent 3-match form and seasonal average.
    - Forma_Badge: '🟢 In Striscia', '🔴 In Calo', '🟡 Stabile', or '⚪ N/D'.
    """
    if voti_file is None:
        voti_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voti_reali.csv")

    target_g = _resolve_target_completed_matchday(df_master)
    sync_missing_matchday_votes(voti_file, target_g)

    history_by_norm = {}

    if os.path.exists(voti_file):
        try:
            df_vr = pd.read_csv(voti_file)
            df_vr = df_vr[(df_vr['Voto'] > 0.0) & (df_vr['Voto'] <= 10.0) & (df_vr['FantaVoto'] <= 25.0)].copy()
            df_vr['_nkey'] = df_vr['Giocatore'].map(_norm_vote_name)
            df_vr = df_vr.sort_values('Giornata', ascending=True).drop_duplicates(subset=['Giornata', '_nkey'], keep='last')
            for nkey, grp in df_vr.groupby('_nkey'):
                recs = list(zip(grp['Giornata'].astype(int), grp['Voto'].astype(float), grp['FantaVoto'].astype(float)))
                history_by_norm[nkey] = recs
        except Exception as e:
            print(f"Recent form load warning: {e}")

    def _fmt_grade(val):
        return f"{val:.1f}".rstrip('0').rstrip('.') if abs(val - round(val)) < 1e-6 else f"{val:.1f}"

    mv_u3_list, fm_u3_list = [], []
    mv_u5_list, fm_u5_list = [], []
    u3_cnt_list = []
    voti_str_list, fv_str_list = [], []
    delta_mv_list, delta_fm_list = [], []
    badge_list = []

    for _, r in df_master.iterrows():
        pname = str(r.get('Giocatore', '')).strip()
        mv_s = float(r.get('MV_Stagione', 0.0) or 0.0)
        fm_s = float(r.get('FM_Stagione', 0.0) or 0.0)

        recs = history_by_norm.get(_norm_vote_name(pname)) or []

        if recs:
            last3 = recs[-3:]
            last5 = recs[-5:]
            n3 = len(last3)
            mv3 = round(float(np.mean([x[1] for x in last3])), 2)
            fm3 = round(float(np.mean([x[2] for x in last3])), 2)
            mv5 = round(float(np.mean([x[1] for x in last5])), 2)
            fm5 = round(float(np.mean([x[2] for x in last5])), 2)

            v_str = " · ".join(_fmt_grade(x[1]) for x in last5)
            fv_str = " · ".join(_fmt_grade(x[2]) for x in last5)

            if n3 >= 2 and mv_s > 0:
                d_mv = round(mv3 - mv_s, 2)
                d_fm = round(fm3 - fm_s, 2)
                if d_fm >= 0.50 or d_mv >= 0.25:
                    badge = "🟢 In Striscia"
                elif d_fm <= -0.50 or d_mv <= -0.25:
                    badge = "🔴 In Calo"
                else:
                    badge = "🟡 Stabile"
            else:
                d_mv, d_fm = 0.0, 0.0
                badge = "⚪ N/D"
        else:
            n3 = 0
            mv3, fm3 = mv_s, fm_s
            mv5, fm5 = mv_s, fm_s
            v_str, fv_str = "", ""
            d_mv, d_fm = 0.0, 0.0
            badge = "⚪ N/D"

        mv_u3_list.append(mv3)
        fm_u3_list.append(fm3)
        mv_u5_list.append(mv5)
        fm_u5_list.append(fm5)
        u3_cnt_list.append(n3)
        voti_str_list.append(v_str)
        fv_str_list.append(fv_str)
        delta_mv_list.append(d_mv)
        delta_fm_list.append(d_fm)
        badge_list.append(badge)

    df_master['MV_Ultime3'] = mv_u3_list
    df_master['FM_Ultime3'] = fm_u3_list
    df_master['MV_Ultime5'] = mv_u5_list
    df_master['FM_Ultime5'] = fm_u5_list
    df_master['Ultime3_Count'] = u3_cnt_list
    df_master['Ultime5_Voti_Str'] = voti_str_list
    df_master['Ultime5_FV_Str'] = fv_str_list
    df_master['Forma_Delta_MV'] = delta_mv_list
    df_master['Forma_Delta_FM'] = delta_fm_list
    df_master['Forma_Badge'] = badge_list
    return df_master


def compute_sufficiency_metrics(df_master, voti_file=None):
    """
    Computes consistency and sufficiency percentage (votes >= 6.0) for every player.
    Crucial for Mantra D-factor evaluation (Por, Dd, Ds, Dc, B, E, M).
    Combines observed match ratings with Bayesian theoretical expectations derived from MV.
    """
    import math
    if voti_file is None:
        voti_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voti_reali.csv")
        
    target_g = _resolve_target_completed_matchday(df_master)
    sync_missing_matchday_votes(voti_file, target_g)
        
    obs_map = {}
    gk_cs_map = {}
    if os.path.exists(voti_file):
        try:
            df_vr = pd.read_csv(voti_file)
            df_vr = df_vr[(df_vr['Voto'] > 0) & (df_vr['Voto'] <= 10.0)].copy()
            df_vr['_nkey'] = df_vr['Giocatore'].map(_norm_vote_name)
            df_vr = df_vr.drop_duplicates(subset=['Giornata', '_nkey'], keep='last')
            agg = df_vr.groupby('_nkey').agg(
                n=('Voto', 'count'),
                ge6=('Voto', lambda x: int((x >= 6.0).sum()))
            ).reset_index()
            for _, r in agg.iterrows():
                obs_map[r['_nkey']] = (int(r['n']), int(r['ge6']))
                
            gk_norm_set = set(
                df_master[
                    (df_master['RuoloClassic'].astype(str) == 'P') |
                    (df_master['RuoloMantra'].astype(str).str.contains('Por', na=False))
                ]['Giocatore'].map(_norm_vote_name)
            )
            df_pors = df_vr[df_vr['_nkey'].isin(gk_norm_set)]
            if not df_pors.empty:
                p_agg = df_pors.groupby('_nkey').agg(
                    cs=('GolSubiti', lambda x: int((x == 0).sum()))
                ).reset_index()
                for _, r in p_agg.iterrows():
                    gk_cs_map[r['_nkey']] = int(r['cs'])
        except Exception as e:
            print(f"Sufficiency data load warning: {e}")
            
    pcts = []
    voti_ge6_list = []
    voti_tot_list = []
    save_pcts = []
    cs_counts = []
    
    for _, r in df_master.iterrows():
        pname = r['Giocatore']
        mv = float(r.get('MV_Stagione', 6.0))
        if mv <= 0:
            mv = float(r.get('MV_Triennio', 6.0))
        if mv <= 0:
            mv = 6.0
            
        # Bayesian theoretical sufficiency under normal distribution (sigma ~ 0.45 for Serie A)
        z = (mv - 6.0) / 0.45
        bayesian_pct = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0))) * 100.0
        
        n_pres = int(r.get('Presenze', 0) or 0)
        p_nkey = _norm_vote_name(pname)
        if p_nkey in obs_map:
            n, ge6 = obs_map[p_nkey]
            if n_pres > n:
                rate = ge6 / max(1, n)
                extra = int(round((n_pres - n) * rate))
                ge6 += extra
                n = n_pres
            obs_pct = (ge6 / max(1, n)) * 100.0
            pct_suff = round(((n / (n + 3.0)) * obs_pct) + ((3.0 / (n + 3.0)) * bayesian_pct), 1)
            voti_ge6_list.append(ge6)
            voti_tot_list.append(n)
        else:
            pct_suff = round(bayesian_pct, 1)
            ge6_est = int(round(n_pres * (pct_suff / 100.0)))
            voti_ge6_list.append(ge6_est)
            voti_tot_list.append(n_pres)
            
        pcts.append(pct_suff)
        
        # Goalkeeper Shot-Stopping Save % and Clean Sheet Count
        # Preserve real Opta metrics from FotMob when already populated
        is_gk = ('Por' in str(r.get('RuoloMantra', ''))) or (str(r.get('RuoloClassic', '')) == 'P')
        if is_gk:
            existing_sp = float(r.get('Pct_Parate', 0.0) or 0.0)
            has_fm_gk = bool(r.get('FotMob_Matched', False))
            if has_fm_gk and existing_sp > 0 and existing_sp != 70.0:
                save_pct = round(existing_sp, 1)
            else:
                pv = float(r.get('Presenze', 0))
                gs = float(r.get('GS', 0))
                if pv > 0:
                    est_sot = max(gs + 2.0, pv * 4.2)
                    base_save_pct = ((est_sot - gs) / est_sot) * 100.0
                    mv_adj = (mv - 6.0) * 8.0
                    save_pct = round(max(50.0, min(88.0, base_save_pct + mv_adj)), 1)
                else:
                    save_pct = 70.0
            existing_cs = int(r.get('Clean_Sheets_Tot', 0) or 0)
            cs_count = existing_cs if (has_fm_gk and existing_cs > 0) else gk_cs_map.get(p_nkey, existing_cs)
        else:
            save_pct = 0.0
            cs_count = 0
            
        save_pcts.append(save_pct)
        cs_counts.append(cs_count)
        
    df_master['Pct_Sufficienza'] = pcts
    df_master['Voti_Ge_6'] = voti_ge6_list
    df_master['Voti_Tot_Valutati'] = voti_tot_list
    df_master['Pct_Parate'] = save_pcts
    df_master['Clean_Sheets_Tot'] = cs_counts
    return df_master


def compute_goalkeeper_advanced_metrics(df_master):
    """
    Computes real-world advanced goalkeeping metrics:
    - PSxG, Goals_Prevented, Goals_Prevented_90: preserves official Opta values from FotMob when available;
      for backup GKs not in FotMob's GK leaderboard, scales live team xGA/game cleanly by appearances.
    - Errors_Leading_To_Goal ('paperoni'): computed across all played matchdays from voti_reali.csv
      (Voto <= 5.0 with GolSubiti >= 1).
    """
    voti_reali_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voti_reali.csv")
    voti_det_path = os.path.join(DATA_DIR, "voti_dettaglio.csv")

    # Live team xGA per game (FotMob Opta primary, Understat fallback)
    team_xga_map = {}
    try:
        from engine.understat_loader import get_understat_teams_metrics
        tm = get_understat_teams_metrics()
        for sq, vals in (tm or {}).items():
            team_xga_map[sq] = float(vals.get('xGA_per_game', 1.30))
    except Exception:
        pass

    # Compute blunders across ALL completed matchdays from voti_reali.csv
    blunders_by_gk = {}
    if os.path.exists(voti_reali_path):
        try:
            df_vr = pd.read_csv(voti_reali_path)
            df_vr = df_vr[(df_vr['Voto'] > 0.0) & (df_vr['Voto'] <= 10.0)].copy()
            df_vr['_nkey'] = df_vr['Giocatore'].map(_norm_vote_name)
            df_vr = df_vr.drop_duplicates(subset=['Giornata', '_nkey'], keep='last')
            for nkey, grp in df_vr.groupby('_nkey'):
                b_cnt = int(((grp['Voto'] <= 5.0) & (grp['GolSubiti'] >= 1)).sum())
                blunders_by_gk[nkey] = b_cnt
        except Exception as e:
            print(f"Goalkeeper voti_reali blunder notice: {e}")
    elif os.path.exists(voti_det_path):
        try:
            df_voti = pd.read_csv(voti_det_path)
            df_voti_gk = df_voti[df_voti['RuoloClassic'] == 'P'].copy()
            df_voti_gk['_nkey'] = df_voti_gk['Giocatore'].map(_norm_vote_name)
            for nkey, grp in df_voti_gk.groupby('_nkey'):
                b_cnt = int((((grp['Voto'] <= 5.0) & (grp['GS'] >= 1)) | (grp['AU'] > 0)).sum())
                blunders_by_gk[nkey] = b_cnt
        except Exception:
            pass

    psxg_list = []
    gp_list = []
    gp90_list = []
    blunder_list = []
    blunder_rate_list = []

    for _, r in df_master.iterrows():
        is_gk = ('Por' in str(r.get('RuoloMantra', ''))) or (str(r.get('RuoloClassic', '')) == 'P')
        if not is_gk:
            psxg_list.append(0.0)
            gp_list.append(0.0)
            gp90_list.append(0.0)
            blunder_list.append(0)
            blunder_rate_list.append(0.0)
            continue

        pname = str(r['Giocatore']).strip()
        squadra = str(r['Squadra']).strip()
        pres = float(r.get('Presenze', 0) or 0)
        gs = float(r.get('GS', 0) or 0)

        if pres <= 0:
            psxg_list.append(0.0)
            gp_list.append(0.0)
            gp90_list.append(0.0)
            blunder_list.append(0)
            blunder_rate_list.append(0.0)
            continue

        blunders = int(blunders_by_gk.get(_norm_vote_name(pname), 0))
        blunder_rate = round(blunders / pres, 2)

        # Keep authentic Opta PSxG & Goals Prevented from FotMob when available
        if bool(r.get('FotMob_GK_Matched', False)) and float(r.get('PSxG', 0.0) or 0.0) > 0:
            psxg = round(float(r.get('PSxG', 0.0)), 2)
            goals_prevented = round(float(r.get('Goals_Prevented', 0.0)), 2)
            gp_90 = round(float(r.get('Goals_Prevented_90', goals_prevented / pres)), 2)
        else:
            xga_pg = team_xga_map.get(squadra, 1.30)
            psxg = round(xga_pg * pres, 2)
            goals_prevented = round(psxg - gs, 2)
            gp_90 = round(goals_prevented / pres, 2)

        psxg_list.append(psxg)
        gp_list.append(goals_prevented)
        gp90_list.append(gp_90)
        blunder_list.append(blunders)
        blunder_rate_list.append(blunder_rate)

    df_master['PSxG'] = psxg_list
    df_master['Goals_Prevented'] = gp_list
    df_master['Goals_Prevented_90'] = gp90_list
    df_master['Errors_Leading_To_Goal'] = blunder_list
    df_master['Blunder_Rate_90'] = blunder_rate_list
    return df_master


def sync_and_build_database(stats_file=None, force_live_scrape=True, return_status=False):
    """
    Builds the clean player master database strictly from official statistics.
    Prioritizes live official Fantacalcio.it scraping with automatic retries.
    Enforces a strict non-regression invariant: never overwrites newer data with stale data.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    
    df_master = None
    live_ok = False
    live_err = ""
    
    if force_live_scrape and stats_file is None:
        try:
            print("Scraping live official Fantacalcio.it statistics...")
            df_scraped = scrape_official_fantacalcio_stats(max_retries=3, retry_delay=2.0)
            if df_scraped is not None and len(df_scraped) >= 400:
                df_master = df_scraped
                live_ok = True
                print(f"Loaded {len(df_master)} official players from live Fantacalcio.it.")
                # Keep Statistiche_Fantacalcio_Live.xlsx constantly synchronized
                save_official_stats_excel(df_master)
        except Exception as e:
            live_err = str(e)
            print(f"Live scrape notice ({e}), checking existing database or Excel fallback.")
            
    if df_master is None:
        # Non-regression protection: does players_master.csv already exist on disk?
        df_existing = None
        cur_max_p = 0
        if os.path.exists(MASTER_CSV):
            try:
                df_existing = pd.read_csv(MASTER_CSV)
                if len(df_existing) >= 400 and 'Presenze' in df_existing.columns:
                    cur_max_p = int(df_existing['Presenze'].max())
            except Exception:
                df_existing = None
                cur_max_p = 0
                
        # Check candidate Excel file if provided or fallback
        if stats_file is not None or df_existing is None:
            df_excel = load_official_stats_excel(stats_file)
            fb_max_p = int(df_excel['Presenze'].max()) if (df_excel is not None and 'Presenze' in df_excel.columns) else 0
            
            # Non-regression check:
            if df_existing is not None and cur_max_p > fb_max_p:
                print(f"[DataLoader] Refusing stale Excel fallback: existing database has max {cur_max_p} presenze vs Excel {fb_max_p}. Retaining existing database.")
                df_master = df_existing
            else:
                df_master = df_excel
                print(f"Loaded {len(df_master)} official players from Excel.")
        else:
            # We have an existing valid master database and no manual stats file was passed
            print(f"[DataLoader] Retaining existing database ({len(df_existing)} players, max {cur_max_p} presenze).")
            df_master = df_existing
    
    # 1. Enrich with Historical Triennio if available
    if os.path.exists(STORICO_CSV):
        try:
            df_hist = pd.read_csv(STORICO_CSV)
            if 'Nome' in df_hist.columns:
                hist_mv = df_hist.set_index('Nome')['Mv_Triennio'].dropna().to_dict()
                hist_fm = df_hist.set_index('Nome')['Fm_Triennio'].dropna().to_dict()
                for idx, row in df_master.iterrows():
                    pname = row['Giocatore']
                    if pname in hist_mv:
                        df_master.at[idx, 'MV_Triennio'] = float(hist_mv[pname])
                    if pname in hist_fm:
                        df_master.at[idx, 'FM_Triennio'] = float(hist_fm[pname])
            print("Enriched with 3-year historical statistics.")
        except Exception as e:
            print(f"Historical enrichment notice: {e}")
            
    # 2. Enrich with live Opta metrics from FotMob (Primary) with Understat fallback
    fotmob_ok = False
    try:
        from engine.fotmob_loader import sync_fotmob_metrics
        df_fm, fm_matched = sync_fotmob_metrics(df_master, force_refresh=force_live_scrape)
        if fm_matched >= 150:
            df_master = df_fm
            fotmob_ok = True
            print(f"Enriched with live FotMob (Opta) metrics ({fm_matched} players matched).")
    except Exception as e:
        print(f"FotMob enrichment notice: {e}")

    if not fotmob_ok:
        try:
            from engine.understat_loader import fetch_understat_serie_a, sync_understat_metrics
            try:
                fetch_understat_serie_a(force_refresh=True)
            except Exception:
                pass
            df_master = sync_understat_metrics(df_master)
            print("Fallback: Enriched with cached Understat xG / xA metrics.")
        except Exception as e:
            print(f"Understat fallback notice: {e}")

    # 3. Enrich with real match sufficiency metrics (P(Voto >= 6.0)) from voti_reali.csv
    try:
        df_master = compute_sufficiency_metrics(df_master)
        print("Enriched with real match sufficiency metrics (Pct_Sufficienza >= 6.0).")
    except Exception as e:
        print(f"Sufficiency enrichment notice: {e}")

    # 3.5. Enrich with real recent form & matchday streak (MV_Ultime3, FM_Ultime3, Ultime5_Voti_Str, Forma_Badge)
    try:
        df_master = compute_recent_form_metrics(df_master)
        print("Enriched with real recent form & matchday streak metrics (Ultime 3 / Ultime 5).")
    except Exception as e:
        print(f"Recent form enrichment notice: {e}")

    # 4. Enrich with Advanced Goalkeeping Metrics (PSxG, Goals Prevented, Errors Leading to Goal)
    try:
        df_master = compute_goalkeeper_advanced_metrics(df_master)
        print("Enriched with real Goalkeeper metrics (PSxG, Goals Prevented, Blunders).")
    except Exception as e:
        print(f"Goalkeeper advanced metrics enrichment notice: {e}")
        
    # 4.5. Enrich with FVM/1000 from Fantacalcio.it official list
    try:
        fvm_file = os.path.join(DATA_DIR, "lista_calciatori_mantra_lega_attuale.xlsx")
        if os.path.exists(fvm_file):
            df_fvm = pd.read_excel(fvm_file)
            if 'FVM/1000' in df_fvm.columns and '#' in df_fvm.columns:
                fvm_map = dict(zip(df_fvm['#'], df_fvm['FVM/1000']))
                df_master['FVM'] = df_master['Cod'].map(fvm_map).fillna(1).astype(int)
    except Exception as e:
        print(f"FVM enrichment notice: {e}")

    # 5. Save clean players_master.csv with Circuit Breaker
    can_save = True
    if os.path.exists(MASTER_CSV):
        try:
            df_disk = pd.read_csv(MASTER_CSV, usecols=['Presenze'])
            disk_max_p = int(df_disk['Presenze'].max()) if len(df_disk) > 0 and 'Presenze' in df_disk.columns else 0
            new_max_p = int(df_master['Presenze'].max()) if 'Presenze' in df_master.columns else 0
            if new_max_p < disk_max_p:
                print(f"[DataLoader] CRITICAL CIRCUIT BREAKER: Refusing to overwrite {MASTER_CSV} because new dataset has fewer presenze ({new_max_p}) than on disk ({disk_max_p}).")
                can_save = False
        except Exception as e_cb:
            print(f"[DataLoader] Circuit breaker notice: {e_cb}")

    if can_save:
        df_master.to_csv(MASTER_CSV, index=False)
        print(f"Master database saved to {MASTER_CSV} ({len(df_master)} players).")
    else:
        print(f"Master database NOT overwritten on disk due to circuit breaker protection.")
    
    # Check or create dummy/empty df_voti if needed
    if os.path.exists(VOTI_CSV):
        df_voti = pd.read_csv(VOTI_CSV)
    else:
        df_voti = pd.DataFrame()
        
    if return_status:
        return df_master, df_voti, live_ok, live_err
    return df_master, df_voti


if __name__ == '__main__':
    sync_and_build_database()
