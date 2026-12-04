"""
Injuries and Suspensions Manager for Fantacalcio Mantra.
Fetches official live injured/suspended players from Fantacalcio.it
and supports local manual overrides and custom player availability statuses.
"""

import os
import sys
import re
import html
import json
import urllib.request
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine.roster_manager import match_player_name

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
INJURIES_FILE = os.path.join(DATA_DIR, "injuries_and_suspensions.json")
MASTER_CSV = os.path.join(DATA_DIR, "players_master.csv")

FANTACALCIO_INDISPONIBILI_URL = "https://www.fantacalcio.it/indisponibili-serie-a"

SERIE_A_TEAMS = [
    'Atalanta', 'Bologna', 'Cagliari', 'Como', 'Empoli', 'Fiorentina', 'Genoa',
    'Inter', 'Juventus', 'Lazio', 'Lecce', 'Milan', 'Monza', 'Napoli', 'Parma',
    'Roma', 'Sassuolo', 'Torino', 'Udinese', 'Venezia', 'Verona', 'Frosinone'
]


def load_injuries_data():
    """Loads current injuries and suspensions cache."""
    if os.path.exists(INJURIES_FILE):
        try:
            with open(INJURIES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            print(f"Error loading injuries cache: {e}")
    return {'auto': {}, 'manual_overrides': {}, 'last_updated': None}


def save_injuries_data(data):
    """Saves injuries and suspensions cache."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(INJURIES_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return data


def fetch_live_injuries_from_fantacalcio():
    """
    Scrapes and parses official real-time injured, suspended, and booked players
    directly from Fantacalcio.it.
    Returns:
      parsed_dict: { 'Giocatore': {'Stato': 'Infortunato'|'Squalificato'|'Diffidato', 'Squadra': ..., 'Dettaglio': ...} }
    """
    master_names = []
    if os.path.exists(MASTER_CSV):
        try:
            df_m = pd.read_csv(MASTER_CSV)
            master_names = df_m['Giocatore'].dropna().tolist()
        except Exception:
            pass

    req = urllib.request.Request(
        FANTACALCIO_INDISPONIBILI_URL,
        headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
    )

    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw_html = resp.read().decode('utf-8', errors='ignore')
    except Exception as e:
        print(f"Failed to fetch {FANTACALCIO_INDISPONIBILI_URL}: {e}")
        # Return existing cached auto data if network fails
        existing = load_injuries_data()
        return existing.get('auto', {})

    clean = re.sub(r'<script.*?</script>', '', raw_html, flags=re.DOTALL)
    clean = re.sub(r'<style.*?</style>', '', clean, flags=re.DOTALL)
    clean_text = re.sub(r'<[^>]+>', '\n', clean)
    lines = [html.unescape(l.strip()) for l in clean_text.split('\n') if l.strip()]

    team_indices = []
    for i, l in enumerate(lines):
        if l in SERIE_A_TEAMS and (i + 1 < len(lines) and lines[i + 1] in ['Infortunati', 'Squalificati']):
            team_indices.append((i, l))

    auto_dict = {}

    for k in range(len(team_indices)):
        start_idx, team = team_indices[k]
        end_idx = team_indices[k + 1][0] if k + 1 < len(team_indices) else start_idx + 80
        sec = None
        sublines = lines[start_idx + 1:end_idx]
        idx = 0

        while idx < len(sublines):
            line = sublines[idx]
            if line in ['Infortunati', 'Squalificati', 'Diffidati']:
                sec = line
                idx += 1
                continue
            if line == 'Nessuno':
                idx += 1
                continue

            if sec == 'Infortunati':
                player_raw = line
                desc = sublines[idx + 1] if idx + 1 < len(sublines) and sublines[idx + 1] not in ['Infortunati', 'Squalificati', 'Diffidati'] else ''
                
                # Clean and match player name
                m_target = player_raw if player_raw in master_names else match_player_name(player_raw, master_names)
                official_name = m_target if m_target else player_raw

                auto_dict[official_name] = {
                    'Giocatore': official_name,
                    'NomeOriginale': player_raw,
                    'Squadra': team,
                    'Stato': 'Infortunato',
                    'Dettaglio': desc.strip()
                }
                idx += 2

            elif sec in ['Squalificati', 'Diffidati']:
                player_raw = line
                m_target = player_raw if player_raw in master_names else match_player_name(player_raw, master_names)
                official_name = m_target if m_target else player_raw

                status = 'Squalificato' if sec == 'Squalificati' else 'Diffidato'
                auto_dict[official_name] = {
                    'Giocatore': official_name,
                    'NomeOriginale': player_raw,
                    'Squadra': team,
                    'Stato': status,
                    'Dettaglio': f'{status} per il prossimo turno' if status == 'Squalificato' else 'In diffida'
                }
                idx += 1
            else:
                idx += 1

    # Update cache while preserving manual overrides
    cache_data = load_injuries_data()
    cache_data['auto'] = auto_dict
    import datetime
    cache_data['last_updated'] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_injuries_data(cache_data)

    print(f"Successfully scraped {len(auto_dict)} unavailable/booked players from Fantacalcio.it")
    return auto_dict


def get_player_status(player_name, cache_data=None):
    """
    Returns current status and notes for a player, applying manual overrides first.
    Statuses: 'Disponibile', 'Infortunato', 'Squalificato', 'In dubbio', 'Diffidato'
    """
    if cache_data is None:
        cache_data = load_injuries_data()

    manual = cache_data.get('manual_overrides', {})
    auto = cache_data.get('auto', {})

    clean_p = str(player_name).replace('*', '').strip()

    # 1. Check manual override
    if clean_p in manual:
        return manual[clean_p]

    # 2. Check auto scraper
    if clean_p in auto:
        return auto[clean_p]

    return {
        'Giocatore': clean_p,
        'Stato': 'Disponibile',
        'Dettaglio': ''
    }


_ITALIAN_MONTH_MAP = {
    'gennaio': 1, 'febbraio': 2, 'marzo': 3, 'aprile': 4, 'maggio': 5, 'giugno': 6,
    'luglio': 7, 'agosto': 8, 'settembre': 9, 'ottobre': 10, 'novembre': 11, 'dicembre': 12
}
_MONTH_DISPLAY_IT = {
    1: 'Gennaio', 2: 'Febbraio', 3: 'Marzo', 4: 'Aprile', 5: 'Maggio', 6: 'Giugno',
    7: 'Luglio', 8: 'Agosto', 9: 'Settembre', 10: 'Ottobre', 11: 'Novembre', 12: 'Dicembre'
}


def _date_to_season_matchday(month_num: int, day_num: int, current_giornata: int) -> int:
    """Maps a (month, day) return estimate to the real Serie A matchday using fanta_calendar."""
    import datetime
    try:
        from engine.fanta_calendar import get_matchday_from_date
        today = datetime.date.today()
        season_start_year = today.year if today.month >= 7 else today.year - 1
        target_year = season_start_year if month_num >= 7 else season_start_year + 1
        # Clamp day safely (e.g. Feb 28)
        safe_day = min(day_num, 28 if month_num == 2 else (30 if month_num in (4, 6, 9, 11) else 31))
        g_est, _ = get_matchday_from_date(datetime.date(target_year, month_num, safe_day))
        return max(int(current_giornata or 1), int(g_est))
    except Exception:
        return int(current_giornata or 1)


def _extract_return_forecast_segment(det_lower: str) -> str:
    """
    Isolates the return-forecast part of a Fantacalcio.it medical bulletin so that
    past injury/surgery dates ('KO il 22 novembre', 'fermo da metà novembre', 'operato il 3 dicembre')
    are NEVER mistaken for expected return dates.
    """
    anchors = [
        r'ipotizziamo\b',
        r'ipotesi\s+(?:di\s+)?rientr',
        r'ipotesi\s+(?:di\s+)?ritorn',
        r'possibilit[aà]\s+di\s+rivederlo',
        r'rivederlo\s+in\s+campo',
        r'possibile\s+ritorn',
        r'rientro\s+(?:in\s+campo|possibile|previsto|stimato|tra\s+i\s+convocati|da|dall|per|in\s+vista)',
        r'tentativo\s+di\s+rientro',
        r'ritorno\s+in\s+campo',
        r'recuperabil[ei]',
        r'punta\s+a\s+tornare',
        r'prover[aà]\s+a\s+tornare',
        r'pronto\s+a\s+tornare',
        r'tornare\s+(?:in\s+campo|convocabile|arruolabile|a\s+disposizione)',
        r'possa\s+tornare',
        r'nel\s+mirino\b',
        r'da\s+valutare\s+(?:rientro|convocazione|il\s+pieno\s+recupero|in\s+vista|nei\s+prossimi)',
        r'in\s+vista\s+della\b',
        r'ipotesi\s+da\b',
        r'un\s+recupero\s+da\b',
    ]
    first_start = None
    for pat in anchors:
        for m in re.finditer(pat, det_lower):
            if first_start is None or m.start() < first_start:
                first_start = m.start()
    if first_start is not None:
        return det_lower[first_start:]
    return ""


def parse_injury_details(det, status, current_giornata=None):
    """
    Parses verbose Fantacalcio.it medical bulletin text and returns structured fields:
    - Motivo: concise diagnosis (e.g. 'Lesione bicipite femorale', 'Rottura crociato', 'Squalifica')
    - Rientro_Previsto: human return timeframe (e.g. 'Stagione finita', '15ª Giornata', 'Gennaio 2027')
    - Badge_Rientro: calendar-accurate badge tied to real Serie A matchdays
    - Giornata_Target: integer target matchday (39 for season-ending) or None
    - Dettaglio_Completo: original full text
    """
    if current_giornata is None:
        try:
            from engine.fanta_calendar import get_matchday_from_date
            current_giornata, _ = get_matchday_from_date()
        except Exception:
            current_giornata = 1
    det_lower = str(det or '').lower()

    # 1. Status specific
    if status == 'Squalificato':
        target_g = current_giornata + 1 if current_giornata else 2
        return {
            'Tipo': '🔴 Squalifica',
            'Motivo': 'Squalificato per il turno',
            'Rientro_Previsto': f'{target_g}ª Giornata',
            'Badge_Rientro': f'🟢 Rientro {target_g}ª G.',
            'Giornata_Target': target_g,
            'Dettaglio_Completo': det or 'Squalificato per il turno di campionato'
        }

    if status == 'Diffidato':
        return {
            'Tipo': '🟡 Diffida',
            'Motivo': 'In diffida (a rischio)',
            'Rientro_Previsto': 'Disponibile',
            'Badge_Rientro': 'In campo',
            'Giornata_Target': current_giornata,
            'Dettaglio_Completo': det or 'In diffida'
        }

    # 2. Extract Motivo Sintetico
    motivo = 'Guaio fisico'
    if 'crociato' in det_lower:
        motivo = 'Rottura crociato'
    elif 'menisco' in det_lower:
        motivo = 'Lesione menisco'
    elif 'bicipite femorale' in det_lower:
        motivo = 'Lesione bicipite femorale'
    elif 'flessore' in det_lower or 'flessori' in det_lower:
        motivo = 'Problema ai flessori'
    elif 'retto femorale' in det_lower or 'retto-adduttoria' in det_lower:
        motivo = 'Problema retto femorale'
    elif 'quadricipite' in det_lower:
        motivo = 'Problema al quadricipite'
    elif 'adduttore' in det_lower or 'adduttori' in det_lower or 'addutore' in det_lower:
        motivo = 'Problema adduttori'
    elif 'polpaccio' in det_lower:
        motivo = 'Problema al polpaccio'
    elif 'caviglia' in det_lower:
        motivo = 'Distorsione/caviglia'
    elif 'ginocchio' in det_lower:
        motivo = 'Problema al ginocchio'
    elif 'tendine' in det_lower:
        motivo = 'Problema al tendine'
    elif 'frattura' in det_lower or 'tibia' in det_lower or 'perone' in det_lower:
        motivo = 'Frattura'
    elif 'spalla' in det_lower:
        motivo = 'Problema alla spalla'
    elif 'schiena' in det_lower or 'vertebra' in det_lower:
        motivo = 'Problema alla schiena'
    elif 'anca' in det_lower:
        motivo = "Problema all'anca"
    elif 'piede' in det_lower or 'metatarso' in det_lower:
        motivo = 'Problema al piede'
    elif 'risentimento' in det_lower:
        motivo = 'Risentimento muscolare'
    elif 'affaticamento' in det_lower or 'sovraccarico' in det_lower:
        motivo = 'Affaticamento muscolare'
    elif 'distrazione' in det_lower or 'elongazione' in det_lower:
        motivo = 'Distrazione muscolare'
    elif 'lesione' in det_lower:
        motivo = 'Lesione muscolare'
    elif 'operat' in det_lower:
        motivo = 'Post-operatorio'
    elif 'trauma' in det_lower or 'contusion' in det_lower:
        motivo = 'Trauma contusivo'

    # 3. Extract Rientro & Mappa Giornata (strictly prioritized: season-ending > explicit matchday > return-clause date/month > status fallback)
    rientro_txt = 'Da valutare'
    g_target = None
    badge_rientro = '🟡 Da valutare'

    def _badge_for_target(gt: int, is_doubt: bool = False) -> str:
        delta = gt - current_giornata
        if is_doubt and delta <= 0:
            return f'🟡 In dubbio ({gt}ª G.)'
        if delta <= 1:
            return f'🟢 Rientro {gt}ª G.'
        if delta == 2:
            return f'🟡 Rientro {gt}ª G.'
        if delta <= 4:
            return f'🟠 Rientro ~{gt}ª G.'
        return f'🔴 Rientro ~{gt}ª G.'

    # 3a. Season-ending patterns ALWAYS win over any past injury/surgery date in the text
    season_over_patterns = [
        r'stagione\b.{0,45}\b(finita|terminata|conclusa|chiusa|compromessa)',
        r'campionato\b.{0,45}\b(finito|terminato|concluso|chiuso)',
        r'\banzitempo\b',
        r'\bstagione\s+finita\b',
        r'\bprossima\s+stagione\b',
    ]
    if any(re.search(pat, det_lower) for pat in season_over_patterns):
        return {
            'Tipo': '🔴 Infortunio',
            'Motivo': motivo,
            'Rientro_Previsto': 'Stagione finita',
            'Badge_Rientro': '🔴 Stagione finita',
            'Giornata_Target': 39,
            'Dettaglio_Completo': det
        }

    # 3b. Isolate return-forecast segment (excludes injury/surgery dates like "fermo da metà novembre", "KO il 22 novembre")
    ret_seg = _extract_return_forecast_segment(det_lower)

    # 3c. Explicit matchday mention in return forecast (e.g. "in vista della 15a giornata", "nella 14a di campionato")
    m_giorn = re.search(
        r'(?:in\s+vista\s+della|per\s+la|dalla|alla|nella)\s+(?:[a-zàèéìòù]+\s+nella\s+)?(\d{1,2})\s*[aª°]?\s*(?:giornata|di\s+campionato|di\s+a\b)',
        ret_seg or det_lower
    )
    if m_giorn:
        g_num = int(m_giorn.group(1))
        if 1 <= g_num <= 38:
            g_target = max(current_giornata, g_num)
            is_doubt_now = (g_target == current_giornata and 'da valutare' in det_lower)
            rientro_txt = f'{g_target}ª Giornata (in dubbio)' if is_doubt_now else f'{g_target}ª Giornata'
            badge_rientro = _badge_for_target(g_target, is_doubt=is_doubt_now)
            return {
                'Tipo': '🔴 Infortunio',
                'Motivo': motivo,
                'Rientro_Previsto': rientro_txt,
                'Badge_Rientro': badge_rientro,
                'Giornata_Target': g_target,
                'Dettaglio_Completo': det
            }

    # 3d. Explicit day + month ONLY inside the return-forecast segment (e.g. "nel mirino ... dell'11 dicembre")
    if ret_seg:
        m_day_month = re.search(
            r'(\d{1,2})\s+(gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)\b',
            ret_seg
        )
        if m_day_month:
            d_num = int(m_day_month.group(1))
            m_name = m_day_month.group(2)
            m_num = _ITALIAN_MONTH_MAP[m_name]
            g_target = _date_to_season_matchday(m_num, d_num, current_giornata)
            rientro_txt = f'{d_num} {_MONTH_DISPLAY_IT[m_num]}'
            badge_rientro = _badge_for_target(g_target)
            return {
                'Tipo': '🔴 Infortunio',
                'Motivo': motivo,
                'Rientro_Previsto': rientro_txt,
                'Badge_Rientro': badge_rientro,
                'Giornata_Target': g_target,
                'Dettaglio_Completo': det
            }

        # 3e. Month + optional period qualifier ONLY inside the return-forecast segment
        #     (e.g. "dalla seconda metà di dicembre", "da inizio gennaio", "da fine febbraio", "da aprile")
        m_month = re.search(
            r'(?:(prima\s+met[aà]|seconda\s+met[aà]|inizio|met[aà]|fine)\s+(?:di\s+|del\s+|dell[\'\u2019]\s*)?)?'
            r'(gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)\b',
            ret_seg
        )
        if m_month:
            qual = (m_month.group(1) or '').strip()
            m_name = m_month.group(2)
            m_num = _ITALIAN_MONTH_MAP[m_name]
            m_disp = _MONTH_DISPLAY_IT[m_num]

            if qual in ('inizio', 'prima metà', 'prima meta'):
                day_est = 5
                qual_lbl = 'Inizio ' if 'inizio' in qual else 'Prima metà '
            elif qual in ('metà', 'meta'):
                day_est = 15
                qual_lbl = 'Metà '
            elif qual in ('seconda metà', 'seconda meta'):
                day_est = 21
                qual_lbl = 'Seconda metà '
            elif qual == 'fine':
                day_est = 27
                qual_lbl = 'Fine '
            else:
                day_est = 10
                qual_lbl = ''

            g_target = _date_to_season_matchday(m_num, day_est, current_giornata)
            year_suffix = ' 2027' if m_num <= 6 else ''
            rientro_txt = f'{qual_lbl}{m_disp}{year_suffix}'.strip()
            if m_num == 5 and qual == 'fine':
                badge_rientro = '🔴 Fine stagione'
            else:
                badge_rientro = _badge_for_target(g_target)
            return {
                'Tipo': '🔴 Infortunio',
                'Motivo': motivo,
                'Rientro_Previsto': rientro_txt,
                'Badge_Rientro': badge_rientro,
                'Giornata_Target': g_target,
                'Dettaglio_Completo': det
            }

    # 3f. Surgery / long stop pending timeline evaluation (e.g. Cabal: "verrà operato nei prossimi giorni...")
    if any(k in det_lower for k in ['verrà operato', 'verra operato', 'lungo stop', 'intervento chirurgico']):
        return {
            'Tipo': '🔴 Infortunio',
            'Motivo': motivo,
            'Rientro_Previsto': 'Lungo stop (da valutare)',
            'Badge_Rientro': '🔴 Lungo stop',
            'Giornata_Target': None,
            'Dettaglio_Completo': det
        }

    # 3g. Explicitly ruled out for the current matchday (next check on current_giornata + 1)
    if any(k in det_lower for k in ['out nel prossimo turno', 'out anche per', 'assente lunedì', 'assente domenica', 'assente sabato', 'assente venerdì', 'non ci sarà', 'forfait anche']):
        g_target = min(38, current_giornata + 1)
        return {
            'Tipo': '🔴 Infortunio',
            'Motivo': motivo,
            'Rientro_Previsto': f'Da valutare ({g_target}ª G.)',
            'Badge_Rientro': f'🟡 Da valutare ({g_target}ª G.)',
            'Giornata_Target': g_target,
            'Dettaglio_Completo': det
        }

    # 3h. Doubtful / day-to-day
    if any(k in det_lower for k in ['prossimo turno', 'in dubbio', 'da valutare', 'a rischio']):
        return {
            'Tipo': '🔴 Infortunio',
            'Motivo': motivo,
            'Rientro_Previsto': 'In dubbio',
            'Badge_Rientro': f'🟡 In dubbio ({current_giornata}ª G.)',
            'Giornata_Target': current_giornata,
            'Dettaglio_Completo': det
        }

    return {
        'Tipo': '🔴 Infortunio',
        'Motivo': motivo,
        'Rientro_Previsto': rientro_txt,
        'Badge_Rientro': badge_rientro,
        'Giornata_Target': g_target,
        'Dettaglio_Completo': det
    }


def classify_injury_status(player_name, cache_data=None):
    """
    Analyzes medical bulletin and dynamic return timeline for a player.
    Uses live calendar matchdays (zero hardcoded months) to classify severity.
    Returns:
      {
        'Is_Injured': bool,
        'Stato': str ('Disponibile', 'Infortunato', 'Squalificato', 'In dubbio', 'Diffidato'),
        'Dettaglio': str,
        'Is_Long_Term': bool,  # >= 3 matchdays out, season-ending, or surgery/long-stop without near return
        'Is_Short_Term': bool, # <= 1 matchday out or minor doubt
        'Severity_Label': 'DISPONIBILE' | 'SQUALIFICATO' | 'INFORTUNIO_BREVE' | 'INFORTUNIO_MEDIO' | 'INFORTUNIO_LUNGO',
        'Can_Be_Traded_Out': bool, # False if injured/suspended!
        'Can_Be_Targeted_In': bool # False if long-term injured! True only if healthy or short-term stash
      }
    """
    info = get_player_status(player_name, cache_data)
    st = info.get('Stato', 'Disponibile')
    det = info.get('Dettaglio', '')
    det_lower = det.lower()

    if st == 'Disponibile' or 'Disponibile' in st:
        return {
            'Is_Injured': False,
            'Stato': st,
            'Dettaglio': det,
            'Is_Long_Term': False,
            'Is_Short_Term': False,
            'Severity_Label': 'DISPONIBILE',
            'Can_Be_Traded_Out': True,
            'Can_Be_Targeted_In': True
        }

    if st == 'Squalificato':
        return {
            'Is_Injured': True,
            'Stato': st,
            'Dettaglio': det or 'Squalificato per il turno di campionato',
            'Is_Long_Term': False,
            'Is_Short_Term': True,
            'Severity_Label': 'SQUALIFICATO',
            'Can_Be_Traded_Out': False,
            'Can_Be_Targeted_In': False
        }

    try:
        from engine.fanta_calendar import get_matchday_from_date
        current_g, _ = get_matchday_from_date()
    except Exception:
        current_g = 1

    parsed = parse_injury_details(det, st, current_giornata=current_g)
    g_target = parsed.get('Giornata_Target')
    badge = parsed.get('Badge_Rientro', '')
    delta_g = (g_target - current_g) if g_target is not None else None

    if 'Stagione finita' in badge or 'Lungo stop' in badge or (delta_g is not None and delta_g >= 3):
        is_long = True
    elif delta_g is not None and delta_g <= 2:
        # Returning within 0-2 matchdays (even if recovering from an earlier long injury like Parisi/Yildiz)
        is_long = False
    else:
        long_keywords = [
            'crociato', 'rottura', 'lungo stop', 'mesi', 'due mesi', 'tre mesi',
            'quattro mesi', 'un mese', 'verrà operato', 'intervento chirurgico', 'anzitempo'
        ]
        is_long = any(k in det_lower for k in long_keywords)

    is_short = (not is_long) and (
        st == 'In dubbio'
        or (delta_g is not None and delta_g <= 1)
    )

    if is_long:
        sev_label = 'INFORTUNIO_LUNGO'
    elif is_short:
        sev_label = 'INFORTUNIO_BREVE'
    else:
        sev_label = 'INFORTUNIO_MEDIO'

    return {
        'Is_Injured': True,
        'Stato': st,
        'Dettaglio': det,
        'Is_Long_Term': is_long,
        'Is_Short_Term': is_short,
        'Severity_Label': sev_label,
        'Can_Be_Traded_Out': False,
        'Can_Be_Targeted_In': not is_long
    }


def set_player_manual_override(player_name, status, dettaglio=""):
    """
    Sets a manual override for a specific player:
    status can be: 'Disponibile', 'Infortunato', 'Squalificato', 'In dubbio'.
    """
    cache_data = load_injuries_data()
    clean_p = str(player_name).replace('*', '').strip()

    if 'manual_overrides' not in cache_data:
        cache_data['manual_overrides'] = {}

    if status == 'Disponibile' and clean_p in cache_data.get('auto', {}):
        # Explicit override to force availability even if auto scraped as injured
        cache_data['manual_overrides'][clean_p] = {
            'Giocatore': clean_p,
            'Stato': 'Disponibile (Forzato)',
            'Dettaglio': dettaglio or 'Disponibile da decisione utente'
        }
    elif status == 'Disponibile':
        # Remove manual override if was set
        cache_data['manual_overrides'].pop(clean_p, None)
    else:
        cache_data['manual_overrides'][clean_p] = {
            'Giocatore': clean_p,
            'Stato': status,
            'Dettaglio': dettaglio or f'Impostato manualmente come {status}'
        }

    save_injuries_data(cache_data)
    return cache_data


def clear_player_manual_override(player_name):
    """Clears any manual override for player, reverting to auto status."""
    cache_data = load_injuries_data()
    clean_p = str(player_name).replace('*', '').strip()
    if 'manual_overrides' in cache_data:
        cache_data['manual_overrides'].pop(clean_p, None)
        save_injuries_data(cache_data)
    return cache_data


def clear_all_manual_overrides():
    """Clears all manual overrides, reverting fully to automatic scraper data."""
    cache_data = load_injuries_data()
    cache_data['manual_overrides'] = {}
    save_injuries_data(cache_data)
    return cache_data


def get_all_unavailable_players(cache_data=None):
    """Returns a list of all currently unavailable players (injured, suspended, in doubt)."""
    if cache_data is None:
        cache_data = load_injuries_data()

    auto = dict(cache_data.get('auto', {}))
    manual = cache_data.get('manual_overrides', {})

    # Apply manual overrides on top of auto
    combined = auto.copy()
    for p, info in manual.items():
        if info['Stato'] == 'Disponibile' or 'Disponibile (Forzato)' in info['Stato']:
            combined.pop(p, None)
        else:
            combined[p] = info

    return list(combined.values())


def get_all_unavailable_df(df_master=None, current_giornata=None):
    """
    Returns a clean, sorted pandas DataFrame of all unavailable Serie A players
    with synthetic diagnosis, return date, and target Serie A matchday badge.
    """
    if current_giornata is None:
        try:
            from engine.fanta_calendar import get_matchday_from_date
            current_giornata, _ = get_matchday_from_date()
        except Exception:
            current_giornata = 1
    unavail = get_all_unavailable_players()
    if not unavail:
        return pd.DataFrame(columns=['Giocatore', 'Ruolo', 'Squadra', 'Stato', 'Diagnosi', 'Rientro Stimato', 'Giornata Prevista', 'Giornata_Target', 'Dettaglio Completo'])
    
    role_map = {}
    if df_master is not None and not df_master.empty and 'Giocatore' in df_master.columns:
        r_col = 'RuoloMantra' if 'RuoloMantra' in df_master.columns else ('RuoloClassic' if 'RuoloClassic' in df_master.columns else 'Ruolo')
        if r_col in df_master.columns:
            role_map = dict(zip(df_master['Giocatore'].astype(str), df_master[r_col].fillna('').astype(str)))

    rows = []
    for u in unavail:
        g_name = u.get('Giocatore', '')
        st_val = u.get('Stato', 'Infortunato')
        det_val = u.get('Dettaglio', '')
        parsed = parse_injury_details(det_val, st_val, current_giornata=current_giornata)
        
        rows.append({
            'Giocatore': g_name,
            'Ruolo': role_map.get(g_name, '-'),
            'Squadra': u.get('Squadra', '-'),
            'Stato': st_val,
            'Diagnosi': parsed['Motivo'],
            'Rientro Stimato': parsed['Rientro_Previsto'],
            'Giornata Prevista': parsed['Badge_Rientro'],
            'Giornata_Target': parsed['Giornata_Target'] or 99,
            'Dettaglio Completo': det_val
        })

    df = pd.DataFrame(rows)
    df = df.sort_values(by=['Giornata_Target', 'Squadra', 'Giocatore'], ascending=[True, True, True]).reset_index(drop=True)
    return df


if __name__ == '__main__':
    print("Testing live fetch from Fantacalcio.it...")
    data = fetch_live_injuries_from_fantacalcio()
    print(f"Total live entries: {len(data)}")
    for name in ['Locatelli', 'Conceicao', 'Leysen F.', 'Scalvini', 'Barella', 'Dybala']:
        st = get_player_status(name)
        print(f"  {name:15}: {st['Stato']} | {st['Dettaglio'][:70] if st['Dettaglio'] else 'OK'}")
