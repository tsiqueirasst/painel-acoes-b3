"""Camada de busca de dados, sessões HTTP, caches e scrapers B3 (Fundamentus, CVM, Yahoo, BCB)."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import gc
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import zipfile

from bs4 import BeautifulSoup
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
import streamlit as st
import yfinance as yf

from modules.ranking_filtros import _norm_txt, parse_br_num

BRT = timezone(timedelta(hours=-3))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

TTL_FALHA_YAHOO = 300
TTL_GF_COTACAO = 30
TTL_FALHA_GF = 20
TTL_NOTICIAS = 3 * 3600
TTL_RANKEAR_PERSIST = 86400


def _cotacao_stale_por_horario(cot_ts: float | None) -> bool:
    """Detecta se uma cotação em cache ficou velha por mudança de dia ou pós-fechamento/leilão B3."""
    if not cot_ts:
        return True
    try:
        ts_f = float(cot_ts)
    except (TypeError, ValueError):
        return True
    if ts_f <= 0:
        return True
    agora_b = datetime.now(BRT)
    dt_cot = datetime.fromtimestamp(ts_f, tz=BRT)
    if dt_cot.date() < agora_b.date():
        # Em dia útil a partir das 10h, ou se a cotação anterior foi colhida antes do fechamento (18:20), força atualização
        if agora_b.weekday() < 5 and (agora_b.hour > 10 or (agora_b.hour == 10 and agora_b.minute >= 0)):
            return True
        if dt_cot.weekday() < 5 and (dt_cot.hour < 18 or (dt_cot.hour == 18 and dt_cot.minute < 20)):
            return True
        return False
    if agora_b.weekday() < 5:
        for h_m, m_m in ((17, 5), (17, 56), (18, 10), (18, 25)):
            marco = agora_b.replace(hour=h_m, minute=m_m, second=0, microsecond=0)
            if dt_cot < marco <= agora_b:
                return True
    return False


class _BoundedTTLCache:
    def __init__(self, maxsize: int, ttl: float, miss: object):
        self.miss = miss
        self.maxsize = max(1, int(maxsize))
        self.ttl = float(ttl)
        self._data: OrderedDict[object, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return self.miss
            exp, val = item
            if now >= exp:
                self._data.pop(key, None)
                return self.miss
            self._data.move_to_end(key)
            return val

    def set(self, key, val, ttl: float | None = None):
        now = time.monotonic()
        exp = now + (self.ttl if ttl is None else float(ttl))
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = (exp, val)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)
            while self._data:
                oldest_k = next(iter(self._data))
                if now >= self._data[oldest_k][0]:
                    self._data.popitem(last=False)
                else:
                    break

    def clear(self):
        with self._lock:
            self._data.clear()

    def delete_keys(self, keys):
        with self._lock:
            for k in keys:
                self._data.pop(k, None)

    def exportar_valido(self, keys=None, filtro=None) -> dict[str, list]:
        now_m = time.monotonic()
        now_w = time.time()
        alvo = set(keys) if keys is not None else None
        out: dict[str, list] = {}
        with self._lock:
            for k, (exp_m, val) in self._data.items():
                if now_m >= exp_m:
                    continue
                if alvo is not None and k not in alvo:
                    continue
                if filtro is not None and not filtro(val):
                    continue
                exp_wall = now_w + (exp_m - now_m)
                out[str(k)] = [round(exp_wall, 3), val]
        return out

    def importar_valido(self, dados: dict):
        if not isinstance(dados, dict):
            return
        now_w = time.time()
        for k, item in dados.items():
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            try:
                exp_wall = float(item[0])
            except (TypeError, ValueError):
                continue
            rem = exp_wall - now_w
            if rem > 1.0 and self.get(k) is self.miss:
                self.set(k, item[1], ttl=rem)


@st.cache_resource(show_spinner=False)
def _criar_estado_persistente(_v: int = 11) -> dict:
    """Criado uma única vez por processo para sobreviver entre reruns e threads."""
    miss = object()
    limites = {
        "yf": (600, TTL_RANKEAR_PERSIST), "yf_leve": (600, 300), "i10": (600, TTL_RANKEAR_PERSIST), "news": (800, TTL_RANKEAR_PERSIST),
        "gf": (800, TTL_GF_COTACAO),
        "fund_det": (60, 3600), "divs_cart": (40, 1800), "divs_at": (50, 1800),
        "cambio": (6, 86400), "setores_id": (50, 86400), "i10_chart": (25, 300),
        "ohlcv": (15, 180), "hist_fund": (12, 900), "selic": (8, 43200),
        "cvm_doc": (6, 86400),
    }
    return {
        "miss": miss,
        "caches": {k: _BoundedTTLCache(mx, ttl, miss) for k, (mx, ttl) in limites.items()},
        "cvm_lock": threading.Lock(),
        "cvm_locks": {},
        "fundamentus": {
            "lock": threading.Lock(),
            "ativos": [],
            "setores": {},
        },
        "setores": {
            "lock": threading.Lock(),
            "thread": None,
            "proxima_tentativa": 0.0,
            "disco_lido": False,
            "por_sid": {},
            "por_ticker": {},
            "falhas": {},
        },
        "news_meta": {
            "lock": threading.Lock(),
            "ts_por_ticker": {},
            "ultima_atualizacao": None,
        },
        "rankear": {
            "lock": threading.Lock(),
            "disco_lido": False,
            "tickers": set(),
            "sem_news": set(),
            "expira_em": 0.0,
        },
    }


_ESTADO = _criar_estado_persistente()
_CACHE_MISS = _ESTADO["miss"]
_CACHE_YF = _ESTADO["caches"]["yf"]
_CACHE_YF_LEVE = _ESTADO["caches"]["yf_leve"]
_CACHE_I10 = _ESTADO["caches"]["i10"]
_CACHE_NEWS = _ESTADO["caches"]["news"]
_CACHE_GF = _ESTADO["caches"]["gf"]
_CACHE_FUND_DET = _ESTADO["caches"]["fund_det"]
_CACHE_DIVS_CART = _ESTADO["caches"]["divs_cart"]
_CACHE_DIVS_AT = _ESTADO["caches"]["divs_at"]
_CACHE_CAMBIO = _ESTADO["caches"]["cambio"]
_CACHE_SETORES_ID = _ESTADO["caches"]["setores_id"]
_CACHE_I10_CHART = _ESTADO["caches"]["i10_chart"]
_CACHE_OHLCV = _ESTADO["caches"]["ohlcv"]
_CACHE_HIST_FUND = _ESTADO["caches"]["hist_fund"]
_CACHE_SELIC = _ESTADO["caches"]["selic"]
_CACHE_CVM_DOC = _ESTADO["caches"]["cvm_doc"]

_TODAS_CACHES_MEMORIA = (
    _CACHE_YF,
    _CACHE_YF_LEVE,
    _CACHE_I10,
    _CACHE_NEWS,
    _CACHE_GF,
    _CACHE_FUND_DET,
    _CACHE_DIVS_CART,
    _CACHE_DIVS_AT,
    _CACHE_CAMBIO,
    _CACHE_SETORES_ID,
    _CACHE_I10_CHART,
    _CACHE_OHLCV,
    _CACHE_HIST_FUND,
    _CACHE_SELIC,
    _CACHE_CVM_DOC,
)

_HTTP_SESS_LOCAL = threading.local()


def _get_http_session() -> requests.Session:
    """Sessão HTTP por thread com pool keep-alive para reutilizar conexões TCP/TLS."""
    sess = getattr(_HTTP_SESS_LOCAL, "sess", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(HEADERS)
        _HTTP_SESS_LOCAL.sess = sess
    return sess


def _limpar_caches_memoria():
    for c_mem in _TODAS_CACHES_MEMORIA:
        c_mem.clear()
    gc.collect()


_ARQ_RANKEAR = os.path.join(tempfile.gettempdir(), "painel_b3_rankear.json")
_ARQ_RANKEAR_IO_LOCK = threading.Lock()


def _escrever_rankear_disco(tks_up: set[str], snw_up: set[str], expira_em: float):
    meta_nw = _ESTADO["news_meta"]
    with meta_nw["lock"]:
        ts_por_tk = {
            str(t): float(ts)
            for t, ts in meta_nw["ts_por_ticker"].items()
            if t in tks_up and isinstance(ts, (int, float))
        }
        ult_nw = meta_nw.get("ultima_atualizacao")
    payload = {
        "schema_v": 5,
        "expira_em": float(expira_em),
        "tickers": sorted(tks_up),
        "sem_news": sorted(snw_up),
        "cache_yf": _CACHE_YF.exportar_valido(tks_up, filtro=lambda v: bool(v)),
        "cache_i10": _CACHE_I10.exportar_valido(tks_up, filtro=lambda v: bool(v)),
        "cache_news": _CACHE_NEWS.exportar_valido(tks_up, filtro=lambda v: not getattr(v, "falhou", False)),
        "news_meta": {
            "ts_por_ticker": ts_por_tk,
            "ultima_atualizacao": float(ult_nw) if ult_nw else None,
        },
    }
    with _ARQ_RANKEAR_IO_LOCK:
        try:
            tmp_rk = f"{_ARQ_RANKEAR}.tmp"
            with open(tmp_rk, "w", encoding="utf-8") as f_rk:
                json.dump(payload, f_rk, ensure_ascii=False)
            os.replace(tmp_rk, _ARQ_RANKEAR)
        except OSError:
            pass


def _remover_rankear_disco():
    with _ARQ_RANKEAR_IO_LOCK:
        try:
            if os.path.exists(_ARQ_RANKEAR):
                os.unlink(_ARQ_RANKEAR)
        except OSError:
            pass


def carregar_rankear_persistido() -> tuple[set[str], set[str], float]:
    """Recupera o estado do rankeamento válido por até 24h (memória do servidor + disco)."""
    est = _ESTADO["rankear"]
    agora = time.time()
    with est["lock"]:
        if not est["disco_lido"]:
            est["disco_lido"] = True
            try:
                with _ARQ_RANKEAR_IO_LOCK:
                    with open(_ARQ_RANKEAR, encoding="utf-8") as f_rk:
                        salvo = json.load(f_rk)
            except (OSError, ValueError):
                salvo = None
            if isinstance(salvo, dict):
                try:
                    exp_salvo = float(salvo.get("expira_em") or 0.0)
                except (TypeError, ValueError):
                    exp_salvo = 0.0
                if salvo.get("schema_v") == 5 and exp_salvo > agora:
                    est["tickers"] = {str(t).strip().upper() for t in (salvo.get("tickers") or []) if str(t).strip()}
                    est["sem_news"] = {str(t).strip().upper() for t in (salvo.get("sem_news") or []) if str(t).strip()}
                    est["expira_em"] = min(exp_salvo, agora + TTL_RANKEAR_PERSIST)
                    _CACHE_YF.importar_valido(salvo.get("cache_yf") or {})
                    _CACHE_I10.importar_valido(salvo.get("cache_i10") or {})
                    _CACHE_NEWS.importar_valido(salvo.get("cache_news") or {})
                    nm_s = salvo.get("news_meta")
                    if isinstance(nm_s, dict):
                        meta_nw = _ESTADO["news_meta"]
                        with meta_nw["lock"]:
                            for t_nm, ts_nm in (nm_s.get("ts_por_ticker") or {}).items():
                                if t_nm not in meta_nw["ts_por_ticker"]:
                                    try:
                                        meta_nw["ts_por_ticker"][str(t_nm)] = float(ts_nm)
                                    except (TypeError, ValueError):
                                        pass
                            if not meta_nw.get("ultima_atualizacao") and nm_s.get("ultima_atualizacao"):
                                try:
                                    meta_nw["ultima_atualizacao"] = float(nm_s["ultima_atualizacao"])
                                except (TypeError, ValueError):
                                    pass
        if est["expira_em"] > 0.0 and agora >= est["expira_em"]:
            est["tickers"] = set()
            est["sem_news"] = set()
            est["expira_em"] = 0.0
            _remover_rankear_disco()
        return set(est["tickers"]), set(est["sem_news"]), float(est["expira_em"])


def salvar_rankear_persistido(
    tickers,
    sem_news,
    renovar_ttl: bool = False,
    expira_em_forcado: float | None = None,
) -> float:
    est = _ESTADO["rankear"]
    tks_up = {str(t).strip().upper() for t in (tickers or set()) if str(t).strip()}
    snw_up = {str(t).strip().upper() for t in (sem_news or set()) if str(t).strip()}
    agora = time.time()
    with est["lock"]:
        est["disco_lido"] = True
        if not tks_up:
            est["tickers"] = set()
            est["sem_news"] = set()
            est["expira_em"] = 0.0
            _remover_rankear_disco()
            return 0.0
        if expira_em_forcado is not None and float(expira_em_forcado) > agora:
            est["expira_em"] = min(float(expira_em_forcado), agora + TTL_RANKEAR_PERSIST)
        elif renovar_ttl or est["expira_em"] <= agora:
            est["expira_em"] = agora + TTL_RANKEAR_PERSIST
        est["tickers"] = set(tks_up)
        est["sem_news"] = set(snw_up)
        expira_em = float(est["expira_em"])
    _escrever_rankear_disco(tks_up, snw_up, expira_em)
    return expira_em


def atualizar_caches_rankear_disco():
    est = _ESTADO["rankear"]
    agora = time.time()
    with est["lock"]:
        if not est["tickers"] or est["expira_em"] <= agora:
            return
        tks_up = set(est["tickers"])
        snw_up = set(est["sem_news"])
        expira_em = float(est["expira_em"])
    _escrever_rankear_disco(tks_up, snw_up, expira_em)


_ARQ_FUNDAMENTUS_FALLBACK = os.path.join(tempfile.gettempdir(), "painel_b3_fundamentus_v1.json")
_FUND_HEADERS = {
    **HEADERS,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.fundamentus.com.br/",
    "Upgrade-Insecure-Requests": "1",
}


def _salvar_fundamentus_fallback(ativos: list[dict] | None = None, setores: dict[str, str] | None = None):
    est_f = _ESTADO["fundamentus"]
    with est_f["lock"]:
        if ativos:
            est_f["ativos"] = list(ativos)
        if setores:
            est_f["setores"] = dict(setores)
        payload = {
            "ts": time.time(),
            "ativos": est_f["ativos"],
            "setores": est_f["setores"],
        }
        try:
            tmp_f = f"{_ARQ_FUNDAMENTUS_FALLBACK}.tmp"
            with open(tmp_f, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False)
            os.replace(tmp_f, _ARQ_FUNDAMENTUS_FALLBACK)
        except OSError:
            pass


def _ler_fundamentus_fallback() -> tuple[list[dict], dict[str, str]]:
    est_f = _ESTADO["fundamentus"]
    with est_f["lock"]:
        ativos_mem = list(est_f["ativos"])
        setores_mem = dict(est_f["setores"])
    if ativos_mem or setores_mem:
        return ativos_mem, setores_mem
    try:
        if os.path.exists(_ARQ_FUNDAMENTUS_FALLBACK):
            with open(_ARQ_FUNDAMENTUS_FALLBACK, encoding="utf-8") as fp:
                salvo = json.load(fp)
            if isinstance(salvo, dict):
                ativos_d = salvo.get("ativos") or []
                setores_d = salvo.get("setores") or {}
                with est_f["lock"]:
                    if ativos_d and not est_f["ativos"]:
                        est_f["ativos"] = list(ativos_d)
                    if setores_d and not est_f["setores"]:
                        est_f["setores"] = dict(setores_d)
                return list(ativos_d), dict(setores_d)
    except (OSError, ValueError):
        pass
    return [], {}


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def _carregar_setores_fundamentus_cached() -> dict[str, str]:
    url = "https://www.fundamentus.com.br/buscaavancada.php"
    for tent in range(3):
        soup = None
        sess_local = None
        try:
            cliente = _get_http_session() if tent == 0 else requests.Session()
            if tent > 0:
                sess_local = cliente
            with cliente.get(url, headers=_FUND_HEADERS, timeout=15) as resp:
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "lxml")
            select = soup.find("select", {"name": "setor"})
            setores = {}
            if select:
                for opt in select.find_all("option"):
                    val = (opt.get("value") or "").strip()
                    nome = " ".join(opt.text.split())
                    if val and nome:
                        setores[nome] = val
            if setores:
                _salvar_fundamentus_fallback(setores=setores)
                return setores
        except Exception:
            pass
        finally:
            if soup is not None:
                soup.decompose()
            if sess_local is not None:
                sess_local.close()
        if tent < 2:
            time.sleep(0.5 * (tent + 1))
    raise RuntimeError("Lista de setores vazia do Fundamentus")


def carregar_setores_fundamentus() -> dict[str, str]:
    try:
        setores = _carregar_setores_fundamentus_cached()
        if setores:
            return setores
    except Exception:
        pass
    _, setores_fb = _ler_fundamentus_fallback()
    return setores_fb


def _ler_tabela_fundamentus(url: str, session: requests.Session | None = None, timeout: float = 20) -> list[dict]:
    tentativas = 1 if session is not None else 3
    for tent in range(tentativas):
        soup = None
        sess_local = None
        try:
            if session is not None:
                cliente = session
            elif tent == 0:
                cliente = _get_http_session()
            else:
                sess_local = requests.Session()
                cliente = sess_local
            with cliente.get(url, headers=_FUND_HEADERS, timeout=timeout) as resp:
                resp.raise_for_status()
                if not resp.encoding or resp.encoding.lower() in ("ascii", "utf-8"):
                    resp.encoding = "ISO-8859-1"
                soup = BeautifulSoup(resp.text, "lxml")
            tabela = soup.find("table", {"id": "resultado"})
            if tabela:
                cabecalho = [th.get_text(strip=True) for th in tabela.find("thead").find_all("th")]
                registros = []
                tbody = tabela.find("tbody")
                if tbody:
                    for tr in tbody.find_all("tr"):
                        celulas = [td.get_text(strip=True) for td in tr.find_all("td")]
                        if len(celulas) == len(cabecalho):
                            registros.append(dict(zip(cabecalho, celulas)))
                if registros:
                    return registros
        except Exception:
            if session is not None:
                raise
        finally:
            if soup is not None:
                soup.decompose()
            if sess_local is not None:
                sess_local.close()
        if tent + 1 < tentativas:
            time.sleep(0.6 * (tent + 1))
    return []


def buscar_detalhes_fundamentus(ticker: str) -> dict:
    tk_up = str(ticker or "").strip().upper()
    if not tk_up:
        return {}
    cached = _CACHE_FUND_DET.get(tk_up)
    if cached is not _CACHE_MISS:
        return cached
    soup = None
    try:
        url = f"https://www.fundamentus.com.br/detalhes.php?papel={tk_up}"
        with _get_http_session().get(url, headers=HEADERS, timeout=15) as resp:
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
        dados = {}
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            i = 0
            while i + 1 < len(tds):
                cls_lbl = " ".join(tds[i].get("class", []))
                if "label" in cls_lbl:
                    lbl = tds[i].get_text(strip=True).lstrip("?").strip()
                    val = tds[i + 1].get_text(strip=True)
                    if lbl and lbl not in dados:
                        dados[lbl] = val
                    i += 2
                else:
                    i += 1
        _CACHE_FUND_DET.set(tk_up, dados)
        return dados
    except Exception:
        return {}
    finally:
        if soup is not None:
            soup.decompose()


@st.cache_data(ttl=300, show_spinner=False, max_entries=2)
def _carregar_todos_ativos_b3_cached(_v: int = 3) -> list[dict]:
    linhas = _ler_tabela_fundamentus("https://www.fundamentus.com.br/resultado.php")
    ativos = []
    for row in linhas:
        papel = row.get("Papel", "").strip().upper()
        cotacao = parse_br_num(row.get("Cotação"))
        if not papel or not cotacao or cotacao <= 0:
            continue

        pl = parse_br_num(row.get("P/L"))
        pvp = parse_br_num(row.get("P/VP"))
        dy = parse_br_num(row.get("Div.Yield")) or 0.0
        roe = parse_br_num(row.get("ROE"))
        liq_2m = parse_br_num(row.get("Liq.2meses")) or 0.0
        ev_ebitda = parse_br_num(row.get("EV/EBITDA") or row.get("EV / EBITDA"))
        ev_ebit = parse_br_num(row.get("EV/EBIT") or row.get("EV / EBIT"))
        roic = parse_br_num(row.get("ROIC"))
        marg_liq = parse_br_num(row.get("Mrg. Líq.") or row.get("Mrg Líq."))
        marg_ebit = parse_br_num(row.get("Mrg Ebit") or row.get("Mrg. Ebit"))
        liq_corr = parse_br_num(row.get("Liq. Corr."))
        div_brut_patrim = parse_br_num(row.get("Dív.Brut/ Patrim.") or row.get("Dív.Líq/ Patrim."))
        cresc_rec_5a = parse_br_num(row.get("Cresc. Rec.5a") or row.get("Cresc. Rec. 5a"))

        lpa = (cotacao / pl) if (pl is not None and pl != 0) else None
        vpa = (cotacao / pvp) if (pvp is not None and pvp != 0) else None
        dpa_12m = cotacao * (dy / 100.0)

        ativos.append({
            "ticker": papel, "nome": papel, "cotacao": cotacao, "dy_12m": dy,
            "pl": pl, "pvp": pvp, "roe": roe, "lpa": lpa, "vpa": vpa,
            "dpa_12m": dpa_12m, "liq_2m": liq_2m,
            "ev_ebitda": ev_ebitda, "ev_ebit": ev_ebit, "roic": roic,
            "marg_liq": marg_liq, "marg_ebit": marg_ebit, "liq_corr": liq_corr,
            "div_brut_patrim": div_brut_patrim, "cresc_rec_5a": cresc_rec_5a,
        })
    if not ativos:
        raise RuntimeError("Lista de ativos vazia do Fundamentus")
    _salvar_fundamentus_fallback(ativos=ativos)
    return ativos


def carregar_todos_ativos_b3() -> list[dict]:
    try:
        ativos = _carregar_todos_ativos_b3_cached()
        if ativos:
            return ativos
    except Exception:
        ativos_fb, _ = _ler_fundamentus_fallback()
        if ativos_fb:
            return ativos_fb
        raise
    ativos_fb, _ = _ler_fundamentus_fallback()
    if ativos_fb:
        return ativos_fb
    raise RuntimeError("Lista de ativos vazia do Fundamentus")


def formatar_nome_empresa_completo(nome_bruto: str) -> str:
    txt = " ".join((nome_bruto or "").split())
    if not txt:
        return ""
    txt = re.sub(r"\((Brasil|Brazil)\)", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"(?<!\w)(S\.A\.?|S/A|SA|Ltda\.?|S\.A)(?!\w)", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*[-–/.,]+\s*$", "", " ".join(txt.split())).strip()
    if not txt:
        return ""
    minusculas = {"de", "da", "do", "das", "dos", "e", "em", "na", "no", "para", "com"}
    siglas = {
        "ISA", "B3", "MG", "SP", "RJ", "PR", "RS", "BA", "CE", "SC", "GO", "ES", "BR",
        "CPFL", "AES", "EDP", "CCR", "WEG", "BRF", "JBS", "MRV", "CSN", "TIM", "OI",
        "IRB", "XP", "BTG", "CEMIG", "COPEL", "TAESA", "SANEPAR", "COPASA", "SABESP",
        "PETROBRAS", "ELETROBRAS", "ENGIE", "KLABIN", "SUZANO", "VALE", "ITAU", "ITAÚ",
        "II", "III", "IV",
    }
    palavras = txt.split()
    out = []
    for idx, p in enumerate(palavras):
        p_clean = re.sub(r"^[^A-Za-zÀ-ÿ0-9]+|[^A-Za-zÀ-ÿ0-9]+$", "", p).upper()
        if p_clean in siglas:
            out.append(p.upper())
        elif idx > 0 and p.lower() in minusculas:
            out.append(p.lower())
        else:
            out.append(p[:1].upper() + p[1:].lower())
    return " ".join(out)


def _mapear_setor_cvm_para_fund(setor_ativ: str, denom_ref: str = "") -> str:
    s = _norm_txt(setor_ativ)
    d = _norm_txt(denom_ref)
    if not s:
        return ""
    if any(k in s for k in ("banco", "intermediac", "arrendamento mercantil")):
        return "Intermediários Financeiros"
    if any(k in s for k in ("segurad", "previdenc")):
        return "Previdência e Seguros"
    if "energia eletrica" in s:
        return "Energia Elétrica"
    if "saneamento" in s or "agua" in s:
        return "Água e Saneamento"
    if "telecomunicac" in s:
        return "Telecomunicações"
    if "petroleo" in s or "combustiv" in s:
        return "Petróleo, Gás e Biocombustíveis"
    if "extracao mineral" in s or "minerac" in s:
        return "Mineração"
    if "siderurg" in s or "metalurg" in s:
        return "Siderurgia e Metalurgia"
    if "papel e celulose" in s or "madeira" in s:
        return "Madeira e Papel"
    if "construcao civil" in s or "const. civil" in s or "incorporac" in s:
        return "Construção Civil"
    if "imobiliari" in s or "exploracao de imoveis" in s or "shopping" in s or "aluguel de imoveis" in s:
        return "Exploração de Imóveis"
    if any(k in s for k in ("agropecuar", "agricultura", "pecuaria", "sucroalcooleiro")):
        return "Agropecuária"
    if "alimentos" in s:
        return "Alimentos Processados"
    if "bebidas" in s:
        return "Bebidas"
    if "comercio" in s or "varejo" in s:
        return "Comércio"
    if "transporte" in s or "logistica" in s:
        return "Transporte"
    if any(k in s for k in ("textil", "vestuario", "calcad")):
        return "Tecidos, Vestuário e Calçados"
    if any(k in s for k in ("educac", "ensino", "universid", "escolar")) or any(
        k in d for k in ("educac", "cogna", "yduqs", "ser educ", "vitru", "anima", "cruzeiro do sul", "bahema")
    ):
        return "Educação"
    if any(k in s for k in ("locac", "aluguel de veiculos", "aluguel de maquinas", "arrendamento operacional")) or any(
        k in d for k in ("localiza", "movida", "vamos", "mills", "armas", "arml")
    ):
        return "Locação e Logística"
    if any(k in s for k in ("farmaceut", "medicament", "saude", "hospital", "servicos medicos")):
        return "Serv.Méd.Hospit..Análises e Diagnósticos"
    if "quimic" in s or "petroquimic" in s:
        return "Químicos"
    if any(k in s for k in ("informatica", "software", "tecnologia")):
        return "Programas e Serviços"
    if "maquinas" in s or "equipamentos" in s:
        return "Máquinas e Equipamentos"
    if any(k in s for k in ("servicos financeiros", "bolsas", "securitiz", "credito")):
        return "Serviços Financeiros Diversos"
    if "participac" in s or "holding" in s:
        if any(k in d for k in ("banco", "itau", "bradesco", "btg", "banrisul")):
            return "Intermediários Financeiros"
        if any(k in d for k in ("energia", "eletric", "geracao", "transmiss")):
            return "Energia Elétrica"
        if any(k in d for k in ("segur", "previd")):
            return "Previdência e Seguros"
        if "saneam" in d:
            return "Água e Saneamento"
        if "telecom" in d:
            return "Telecomunicações"
        return "Holdings Diversificadas"
    if s == "diversos":
        return "Diversos"
    return setor_ativ.strip()


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def _carregar_cad_cia_aberta_completo() -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, tuple[str, str]]]:
    """Baixa cad_cia_aberta.csv uma única vez e retorna (cd_cvm->cnpj, cnpj->nome, cnpj->setor, cnpj->(soc,com))."""
    mapa_cod: dict[str, str] = {}
    mapa_cnpj_nome: dict[str, str] = {}
    mapa_cnpj_setor: dict[str, str] = {}
    mapa_cnpj_pares: dict[str, tuple[str, str]] = {}
    try:
        with requests.get(
            "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv",
            headers=HEADERS,
            timeout=20,
        ) as resp_cad:
            if resp_cad.status_code != 200:
                return mapa_cod, mapa_cnpj_nome, mapa_cnpj_setor, mapa_cnpj_pares
            txt_cad = resp_cad.content.decode("latin-1", errors="replace")
        reader = csv.DictReader(io.StringIO(txt_cad, newline=""), delimiter=";")
        for row in reader:
            cnpj_c = str(row.get("CNPJ_CIA") or "").strip()
            if not cnpj_c:
                continue
            cd_c = str(row.get("CD_CVM") or "").strip().lstrip("0")
            if cd_c:
                mapa_cod[cd_c] = cnpj_c
            soc_raw = str(row.get("DENOM_SOCIAL") or "")
            com_raw = str(row.get("DENOM_COMERC") or "")
            soc = formatar_nome_empresa_completo(soc_raw)
            com = formatar_nome_empresa_completo(com_raw)
            if soc or com:
                mapa_cnpj_pares[cnpj_c] = (soc, com)
            if soc and com:
                soc_n = _norm_txt(soc)
                com_n = _norm_txt(com)
                if com_n in soc_n or len(com) <= 3:
                    nome_f = soc
                elif soc_n in com_n:
                    nome_f = com
                else:
                    nome_f = f"{soc} ({com})" if len(soc) <= 38 else com
            else:
                nome_f = soc or com
            if nome_f:
                mapa_cnpj_nome[cnpj_c] = nome_f
            setor_cvm = _mapear_setor_cvm_para_fund(str(row.get("SETOR_ATIV") or ""), f"{soc_raw} {com_raw}")
            if setor_cvm:
                mapa_cnpj_setor[cnpj_c] = setor_cvm
        del txt_cad
    except Exception:
        pass
    gc.collect()
    return mapa_cod, mapa_cnpj_nome, mapa_cnpj_setor, mapa_cnpj_pares


def _carregar_cad_cia_aberta_cvm() -> tuple[dict[str, str], dict[str, str]]:
    """Retorna (mapa_cd_cvm_para_cnpj, mapa_cnpj_para_nome)."""
    mapa_cod, mapa_cnpj_nome, _, _ = _carregar_cad_cia_aberta_completo()
    return mapa_cod, mapa_cnpj_nome


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_pares_nomes_cvm_cnpj() -> dict[str, tuple[str, str]]:
    _, _, _, mapa_cnpj_pares = _carregar_cad_cia_aberta_completo()
    return mapa_cnpj_pares


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_setores_cvm_tickers() -> dict[str, str]:
    """Retorna mapa {ticker: setor} direto da base cadastral da CVM (fallback confiável)."""
    mapa_tk, _ = carregar_mapa_cvm_tickers()
    if not mapa_tk:
        return {}
    _, _, mapa_cnpj_setor, _ = _carregar_cad_cia_aberta_completo()
    if not mapa_cnpj_setor:
        return {}
    return {tk: mapa_cnpj_setor[cnpj] for tk, cnpj in mapa_tk.items() if cnpj in mapa_cnpj_setor}


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_mapa_cvm_tickers() -> tuple[dict[str, str], dict[str, str]]:
    """Retorna (mapa_ticker_para_cnpj, mapa_cd_cvm_para_cnpj)."""
    ano_atual = datetime.now(BRT).year
    mapa_tk: dict[str, str] = {}
    pat_tk = re.compile(r"^[A-Z]{4}\d{1,2}$")

    for ano in (ano_atual, ano_atual - 1, ano_atual - 2):
        tmp_fca = None
        try:
            url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip"
            with requests.get(url, headers=HEADERS, timeout=25, stream=True) as resp:
                if resp.status_code != 200:
                    continue
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                    tmp_fca = tf.name
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            tf.write(chunk)
            with zipfile.ZipFile(tmp_fca) as zf:
                alvos = [n for n in zf.namelist() if "valor_mobiliario" in n.lower() and n.lower().endswith(".csv")]
                if not alvos:
                    continue
                with zf.open(alvos[0]) as f_raw:
                    txt_f = io.TextIOWrapper(f_raw, encoding="latin-1", errors="replace", newline="")
                    reader = csv.reader(txt_f, delimiter=";")
                    try:
                        header = next(reader)
                    except StopIteration:
                        continue
                    col_map = {c.strip().lower(): i for i, c in enumerate(header)}
                    i_tk = col_map.get("codigo_negociacao", -1)
                    i_cnpj = col_map.get("cnpj_companhia", -1)
                    i_fim = col_map.get("data_fim_negociacao", -1)
                    i_ref = col_map.get("data_referencia", -1)
                    if i_tk < 0 or i_cnpj < 0:
                        continue
                    linhas_fca: list[tuple[str, int, str, str, str]] = []
                    for idx_r, row in enumerate(reader):
                        if not row:
                            continue
                        tk_val = row[i_tk].strip().upper() if i_tk < len(row) else ""
                        cnpj_val = row[i_cnpj].strip() if i_cnpj < len(row) else ""
                        if not pat_tk.match(tk_val) or not cnpj_val:
                            continue
                        fim_val = row[i_fim].strip() if (i_fim >= 0 and i_fim < len(row)) else ""
                        ref_val = row[i_ref].strip() if (i_ref >= 0 and i_ref < len(row)) else ""
                        linhas_fca.append((ref_val, idx_r, tk_val, cnpj_val, fim_val))
                if i_ref >= 0:
                    linhas_fca.sort(key=lambda x: (x[0], x[1]))
                for _, _, tk_val, cnpj_val, fim_val in linhas_fca:
                    if fim_val and fim_val < f"{ano - 1}-01-01" and tk_val in mapa_tk:
                        continue
                    mapa_tk[tk_val] = cnpj_val
            if mapa_tk:
                break
        except Exception:
            continue
        finally:
            if tmp_fca and os.path.exists(tmp_fca):
                try:
                    os.unlink(tmp_fca)
                except OSError:
                    pass

    mapa_cod, _ = _carregar_cad_cia_aberta_cvm()
    return mapa_tk, mapa_cod


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_nomes_cvm_tickers() -> dict[str, str]:
    """Retorna mapa {ticker: Nome Completo Formatado} direto da base cadastral da CVM."""
    mapa_tk, _ = carregar_mapa_cvm_tickers()
    if not mapa_tk:
        return {}
    _, mapa_cnpj_nome = _carregar_cad_cia_aberta_cvm()
    if not mapa_cnpj_nome:
        return {}
    return {tk: mapa_cnpj_nome[cnpj] for tk, cnpj in mapa_tk.items() if cnpj in mapa_cnpj_nome}


def obter_mapa_tk_cnpj_div() -> dict[str, str]:
    """Retorna mapa {ticker: CNPJ} com proteção contra falhas de rede."""
    try:
        mapa_tk, _ = carregar_mapa_cvm_tickers()
        return mapa_tk
    except Exception:
        return {}


_ARQ_SETORES = os.path.join(tempfile.gettempdir(), "painel_b3_setores.json")
_PAUSA_FALHA_SETORES = 180


def _ler_setores_disco():
    """Recupera a última lista de setores obtida com sucesso (sobrevive a reinícios do app)."""
    est = _ESTADO["setores"]
    with est["lock"]:
        if est["disco_lido"]:
            return
        est["disco_lido"] = True
        try:
            with open(_ARQ_SETORES, encoding="utf-8") as f_set:
                salvo = json.load(f_set)
            est["por_sid"].update(salvo.get("por_sid") or {})
            est["por_ticker"].update(salvo.get("por_ticker") or {})
        except (OSError, ValueError):
            pass


def _salvar_setores_disco():
    est = _ESTADO["setores"]
    with est["lock"]:
        try:
            tmp_set = f"{_ARQ_SETORES}.tmp"
            with open(tmp_set, "w", encoding="utf-8") as f_set:
                json.dump({"por_sid": dict(est["por_sid"]), "por_ticker": dict(est["por_ticker"])}, f_set)
            os.replace(tmp_set, _ARQ_SETORES)
        except OSError:
            pass


def _baixar_setores_fundamentus(setor_ids: list[str]):
    """Baixa os setores um a um, com intervalo. Após 3 falhas seguidas, aguarda antes de tentar de novo."""
    est = _ESTADO["setores"]
    if not setor_ids or time.monotonic() < est["proxima_tentativa"]:
        return
    houve_sucesso = False
    with requests.Session() as sess_s:
        sess_s.headers.update(HEADERS)
        try:
            sess_s.get("https://www.fundamentus.com.br/buscaavancada.php", timeout=8)
        except Exception:
            pass
        falhas_seg = 0
        # Quem já falhou vai para o fim da fila, para não travar os demais setores
        for sid in sorted(setor_ids, key=lambda x: est["falhas"].get(x, 0)):
            if _CACHE_SETORES_ID.get(sid) is not _CACHE_MISS:
                continue
            papeis_ok = None
            for tentativa in range(2):
                try:
                    linhas = _ler_tabela_fundamentus(
                        f"https://www.fundamentus.com.br/resultado.php?setor={sid}", session=sess_s, timeout=8
                    )
                    papeis_ok = [row.get("Papel", "").strip().upper() for row in linhas if row.get("Papel", "").strip()]
                    if papeis_ok:
                        break
                except Exception:
                    pass
                time.sleep(1.0 * (tentativa + 1))
            if papeis_ok:
                falhas_seg = 0
                houve_sucesso = True
                _CACHE_SETORES_ID.set(sid, papeis_ok)
                est["por_sid"][sid] = papeis_ok
            else:
                falhas_seg += 1
                est["falhas"][sid] = est["falhas"].get(sid, 0) + 1
                if falhas_seg >= 3:
                    est["proxima_tentativa"] = time.monotonic() + _PAUSA_FALHA_SETORES
                    break
            time.sleep(0.35)
    if houve_sucesso:
        _salvar_setores_disco()
    gc.collect()


def _mapa_dos_setores(setor_ids, setores_dict: dict[str, str]) -> dict[str, str]:
    """Monta {ticker: setor} com o que já foi baixado (cache atual ou último sucesso)."""
    id_para_nome = {v: k for k, v in setores_dict.items()}
    mapa: dict[str, str] = {}
    for sid in dict.fromkeys(setor_ids):
        papeis = _CACHE_SETORES_ID.get(sid)
        if papeis is _CACHE_MISS:
            papeis = _ESTADO["setores"]["por_sid"].get(sid, [])
        for papel in papeis:
            mapa[papel] = id_para_nome.get(sid, f"Setor {sid}")
    return mapa


def carregar_tickers_por_setor(setor_ids: tuple[str, ...]) -> dict[str, str]:
    """Carga imediata, usada só para os poucos setores necessários agora."""
    if not setor_ids:
        return {}
    _ler_setores_disco()
    setores_dict = carregar_setores_fundamentus()
    _baixar_setores_fundamentus([sid for sid in setor_ids if _CACHE_SETORES_ID.get(sid) is _CACHE_MISS])
    return _mapa_dos_setores(setor_ids, setores_dict)


def setores_em_carregamento() -> bool:
    thread_set = _ESTADO["setores"]["thread"]
    return thread_set is not None and thread_set.is_alive()


def carregar_mapa_todos_setores() -> dict[str, str]:
    """Responde na hora (CVM + setores já baixados) e completa o Fundamentus em segundo plano."""
    _ler_setores_disco()
    est = _ESTADO["setores"]
    mapa: dict[str, str] = {}
    try:
        mapa.update(carregar_setores_cvm_tickers())
    except Exception:
        pass
    mapa.update(est["por_ticker"])
    try:
        setores_dict = carregar_setores_fundamentus()
        ids_todos = list(setores_dict.values())
        faltam = [sid for sid in ids_todos if _CACHE_SETORES_ID.get(sid) is _CACHE_MISS]
        with est["lock"]:
            if faltam and not setores_em_carregamento() and time.monotonic() >= est["proxima_tentativa"]:
                est["thread"] = threading.Thread(target=_baixar_setores_fundamentus, args=(faltam,), daemon=True)
                est["thread"].start()
        mapa.update(_mapa_dos_setores(ids_todos, setores_dict))
    except Exception:
        pass
    return mapa


def completar_setores_por_empresa(mapa: dict[str, str], tickers: list[str]):
    """Classes da mesma empresa (ON, PN, Unit) compartilham o setor: BBDC3 -> BBDC4."""
    por_raiz = {tk[:4]: setor for tk, setor in mapa.items() if setor}
    for tk in tickers:
        if not mapa.get(tk) and tk[:4] in por_raiz:
            mapa[tk] = por_raiz[tk[:4]]


@st.cache_data(ttl=600, show_spinner=False, max_entries=2)
def buscar_ret_ibov_30d() -> float | None:
    try:
        h = yf.Ticker("^BVSP").history(period="3mo", interval="1d", auto_adjust=False)
        if h is not None and not h.empty and "Close" in h.columns:
            c = h["Close"].dropna()
            if len(c) >= 22 and float(c.iloc[-22]) > 0:
                return ((float(c.iloc[-1]) / float(c.iloc[-22])) - 1.0) * 100.0
    except Exception:
        pass
    return None


@st.cache_data(ttl=1800, show_spinner=False, max_entries=10)
def buscar_serie_max_ajustada(ticker: str) -> pd.Series:
    tk = yf.Ticker(f"{ticker}.SA")
    df = tk.history(period="max", interval="1d", auto_adjust=True)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df["Close"].dropna()


@st.cache_data(ttl=900, show_spinner=False, max_entries=4)
def buscar_selic_meta_efetiva_bcb() -> dict:
    """Selic Meta (Copom, SGS 432) e Selic Efetiva/Over (SGS 1178), ambas em % a.a., via API SGS do Banco Central."""
    out: dict = {"meta": None, "efetiva": None, "meta_data": None, "efetiva_data": None}
    for chave, cod in (("meta", 432), ("efetiva", 1178)):
        try:
            url = f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{cod}/dados/ultimos/1?formato=json"
            with _get_http_session().get(url, headers=HEADERS, timeout=8) as resp:
                if resp.status_code == 200:
                    arr = resp.json()
                    if isinstance(arr, list) and arr:
                        v = float(str(arr[-1]["valor"]).replace(",", "."))
                        if v > 0:
                            out[chave] = v
                        dt_raw = str(arr[-1].get("data") or "").strip()
                        if dt_raw:
                            try:
                                out[f"{chave}_data"] = datetime.strptime(dt_raw, "%d/%m/%Y").strftime("%Y-%m-%d")
                            except Exception:
                                pass
        except Exception:
            continue
    return out


def _parse_gf_num_ativo(s_val: str, min_val: float = 0.01, locale_en: bool | None = None) -> float | None:
    s_c = (s_val or "").strip().replace("\u2212", "-").replace("\u2013", "-")
    s_c = re.sub(r"[^\d.,-]", "", s_c)
    if not s_c or s_c in ("-", ".", ","):
        return None
    if "," in s_c and "." in s_c:
        if s_c.rfind(",") > s_c.rfind("."):
            s_c = s_c.replace(".", "").replace(",", ".")
        else:
            s_c = s_c.replace(",", "")
    elif "," in s_c:
        if locale_en is True and re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", s_c):
            s_c = s_c.replace(",", "")
        else:
            s_c = s_c.replace(",", ".")
    elif "." in s_c and locale_en is False and re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", s_c):
        s_c = s_c.replace(".", "")
    try:
        v = float(s_c)
        return v if abs(v) >= min_val else None
    except ValueError:
        return None


def _fetch_google_finance_ativo(ticker: str) -> tuple[str, dict]:
    """Lê cotação oficial (mesmo feed de =GOOGLEFINANCE("BVMF:TICKER";"price")) diretamente do Google Finance."""
    tk_up = str(ticker or "").strip().upper().replace(".SA", "")
    if not tk_up:
        return ticker, {}
    eh_cripto = "-" in tk_up
    if eh_cripto:
        slug_gf = tk_up
        sym_af, exch_af = tk_up.split("-", 1)
        cands_source = {tk_up, sym_af}
        min_px = 0.0001
    else:
        slug_gf = f"{tk_up}:BVMF"
        sym_af, exch_af = tk_up, "BVMF"
        cands_source = {tk_up, f"{tk_up}:BVMF"}
        min_px = 0.01

    _hdr_en = {
        **HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,pt-BR;q=0.8,pt;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+299; SOCS=CAESHAgBEhJnd3NfMjAyNDA1MTQtMF9SQzIaAmVuIAEaBgiA_LyuBg",
    }
    _hdr_pt = {
        **HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Cookie": "CONSENT=YES+cb.20210328-17-p0.pt-BR+FX+299; SOCS=CAESHAgBEhJnd3NfMjAyNDA1MTQtMF9SQzIaAmVuIAEaBgiA_LyuBg",
    }
    tentativas_gf = (
        (f"https://www.google.com/finance/quote/{slug_gf}?hl=en", _hdr_en, True),
        (f"https://www.google.com/finance/quote/{slug_gf}?gl=BR&hl=pt-BR", _hdr_pt, False),
    )

    def _match_exato_el(cand_el) -> bool:
        src_attr = str(cand_el.get("data-source") or "").strip().upper()
        if not src_attr:
            return False
        if eh_cripto:
            tgt_attr = str(cand_el.get("data-target") or "").strip().upper()
            return src_attr == tk_up or (src_attr == sym_af and (not tgt_attr or tgt_attr == exch_af))
        ex_attr = str(cand_el.get("data-exchange") or "").strip().upper()
        return src_attr == f"{tk_up}:BVMF" or (src_attr == tk_up and (not ex_attr or ex_attr == "BVMF"))

    for url_gf, hdrs_gf, eh_en in tentativas_gf:
        soup = None
        try:
            with requests.Session() as sess_gf:
                with sess_gf.get(url_gf, headers=hdrs_gf, timeout=(4, 7)) as resp:
                    u_r = str(resp.url or "").lower()
                    if resp.status_code != 200 or "consent.google" in u_r or "/sorry/" in u_r:
                        continue
                    html_gf = resp.text or ""
            low_head = html_gf[:8000].lower()
            if not html_gf or "before you continue" in low_head or "antes de continuar" in low_head or "unusual traffic" in low_head:
                continue

            last_price = None
            prev_close = None
            var_dia_gf = None
            market_ts = None

            soup = BeautifulSoup(html_gf, "lxml")
            main_tag = soup.select_one("main")
            main_el = main_tag or soup

            # 1) Prioriza atributos machine-readable oficiais (mesmo feed de =GOOGLEFINANCE)
            el_px = None
            for escopo in (main_el, soup):
                for cand_el in escopo.find_all(attrs={"data-last-price": True}):
                    if _match_exato_el(cand_el):
                        el_px = cand_el
                        break
                if el_px is not None:
                    break
            if el_px is None and main_tag is not None:
                cand_main = main_tag.find(attrs={"data-last-price": True})
                if cand_main is not None:
                    src_m = str(cand_main.get("data-source") or "").strip().upper()
                    ex_m = str(cand_main.get("data-exchange") or "").strip().upper()
                    if (not src_m or src_m in cands_source) and (eh_cripto or not ex_m or ex_m == "BVMF"):
                        el_px = cand_main

            if el_px is not None:
                try:
                    lp_dom = float(el_px["data-last-price"])
                    if lp_dom >= min_px:
                        last_price = lp_dom
                except (TypeError, ValueError):
                    pass
                if el_px.get("data-previous-close"):
                    try:
                        pc_dom = float(el_px["data-previous-close"])
                        if pc_dom >= min_px:
                            prev_close = pc_dom
                    except (TypeError, ValueError):
                        pass
                ts_raw = el_px.get("data-last-normal-market-timestamp") or el_px.get("data-last-timestamp")
                if ts_raw:
                    try:
                        t_val = float(ts_raw)
                        if t_val > 1e12:
                            t_val /= 1000.0
                        if t_val > 1e9:
                            market_ts = t_val
                    except (TypeError, ValueError):
                        pass

            # 2) Fallback: preço principal renderizado em <main>
            if last_price is None and main_tag is not None:
                el_main_px = main_tag.select_one("div.YMlKec.fxKbKc")
                if el_main_px is not None:
                    txt_main_px = el_main_px.get_text(" ", strip=True)
                    moeda_ok = eh_cripto or ("R$" in txt_main_px) or ("BRL" in txt_main_px) or ("$" not in txt_main_px)
                    if moeda_ok:
                        lp_txt = _parse_gf_num_ativo(txt_main_px, min_val=min_px, locale_en=eh_en)
                        if lp_txt:
                            last_price = lp_txt

            # 3) Fallback fechamento anterior na tabela resumo de <main>
            if prev_close is None:
                for row_gf in main_el.select("div.gyFHrc"):
                    lbl_el = row_gf.select_one("div.mfs7Fc")
                    val_el = row_gf.select_one("div.P6K39c")
                    if not lbl_el or not val_el:
                        continue
                    tn = _norm_txt(lbl_el.get_text(" ", strip=True))
                    if any(k in tn for k in ("fechamento anterior", "fech. ant", "previous close", "prev close")):
                        pc_v = _parse_gf_num_ativo(val_el.get_text(" ", strip=True), min_val=min_px, locale_en=eh_en)
                        if pc_v:
                            prev_close = pc_v
                            break

            # 4) Fallback AF_initDataCallback embutido no HTML
            if last_price is None or prev_close is None:
                m_af = re.search(
                    rf'\["{re.escape(sym_af)}"\s*,\s*"{re.escape(exch_af)}"\].{{0,260}}?\[(\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)',
                    html_gf,
                )
                if m_af:
                    try:
                        lp_af = float(m_af.group(1))
                        chg_af = float(m_af.group(2))
                        pct_af = float(m_af.group(3))
                        if lp_af >= min_px and abs(chg_af) < lp_af * 0.50 and abs(pct_af) < 60.0:
                            pc_af = lp_af - chg_af
                            if pc_af >= min_px and abs((((lp_af / pc_af) - 1.0) * 100.0) - pct_af) <= 1.5:
                                if last_price is None:
                                    last_price = lp_af
                                if prev_close is None:
                                    prev_close = pc_af
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass

            if last_price is not None and prev_close is not None and prev_close >= min_px:
                var_cand = ((last_price / prev_close) - 1.0) * 100.0
                if abs(var_cand) <= 60.0:
                    var_dia_gf = var_cand
                else:
                    prev_close = None

            if last_price is not None and last_price >= min_px:
                return ticker, {
                    "cotacao_gf": float(last_price),
                    "prev_close_gf": float(prev_close) if (prev_close and prev_close >= min_px) else None,
                    "var_dia_gf": float(var_dia_gf) if var_dia_gf is not None else None,
                    "_cot_ts": time.time(),
                    "_gf_market_ts": market_ts,
                    "fonte_cot": "google_finance",
                }
        except Exception:
            continue
        finally:
            if soup is not None:
                soup.decompose()
    return ticker, {}


_GF_BLOCK_LOCK = threading.Lock()
_GF_BLOCKED_UNTIL = 0.0

_GS_LOCK = threading.Lock()
_GS_CACHE_MAP: dict[str, dict] = {}
_GS_TICKERS_PLANILHA: set[str] = set()
_GS_CACHE_EXP = 0.0
_GS_CACHE_URL = ""
_GS_META: dict = {"configurado": False, "ok": False, "qtd": 0, "ts": 0.0, "erro": ""}
_GS_TTL_OK = 45.0
_GS_TTL_ERR = 30.0

_GS_SYNC_LOCK = threading.Lock()
_GS_PENDENTES_SYNC: set[str] = set()
_GS_ENVIADOS_SYNC: dict[str, float] = {}
_GS_SYNC_WORKER_ATIVO = False
_GS_SYNC_ULTIMO_ENVIO = 0.0
_GS_SYNC_COOLDOWN_S = 15.0
_GS_RETRY_TICKER_S = 6 * 3600.0
_RE_TK_GS_VALIDO = re.compile(
    r"^(?:[A-Z]{4}(?:3|4|5|6|11|12|13|31|32|33|34|35|39)|[A-Z0-9]{2,10}-BRL|IBOV)$"
)


def _obter_url_gs_cotacoes() -> str:
    url = ""
    try:
        url = str(st.secrets.get("GOOGLE_SHEETS_COTACOES_URL", "") or "").strip()
    except Exception:
        url = ""
    if not url:
        url = str(os.environ.get("GOOGLE_SHEETS_COTACOES_URL", "") or "").strip()
    return url


def _obter_webhook_gs_cotacoes() -> tuple[str, str]:
    url = ""
    token = ""
    try:
        url = str(st.secrets.get("GOOGLE_SHEETS_WEBHOOK_URL", "") or "").strip()
        token = str(st.secrets.get("GOOGLE_SHEETS_WEBHOOK_TOKEN", "") or "").strip()
    except Exception:
        pass
    if not url:
        url = str(os.environ.get("GOOGLE_SHEETS_WEBHOOK_URL", "") or "").strip()
    if not token:
        token = str(os.environ.get("GOOGLE_SHEETS_WEBHOOK_TOKEN", "") or "").strip()
    return url, token


def _worker_enviar_novos_gs() -> None:
    global _GS_SYNC_WORKER_ATIVO, _GS_SYNC_ULTIMO_ENVIO
    try:
        while True:
            time.sleep(4.0)
            url, token = _obter_webhook_gs_cotacoes()
            if not url:
                with _GS_SYNC_LOCK:
                    _GS_PENDENTES_SYNC.clear()
                return
            with _GS_SYNC_LOCK:
                if not _GS_PENDENTES_SYNC:
                    return
                espera = _GS_SYNC_COOLDOWN_S - (time.monotonic() - _GS_SYNC_ULTIMO_ENVIO)
            if espera > 0:
                time.sleep(espera)
            with _GS_SYNC_LOCK:
                if not _GS_PENDENTES_SYNC:
                    return
                lote = sorted(_GS_PENDENTES_SYNC)[:100]
                _GS_PENDENTES_SYNC.difference_update(lote)
                agora_ts = time.time()
                for tk in lote:
                    _GS_ENVIADOS_SYNC[tk] = agora_ts
                _GS_SYNC_ULTIMO_ENVIO = time.monotonic()

            payload: dict = {"tickers": lote}
            if token:
                payload["token"] = token
            ok_envio = False
            try:
                resp = requests.post(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                    timeout=(5, 25),
                    allow_redirects=True,
                )
                if 200 <= resp.status_code < 300:
                    ok_envio = True
                    try:
                        js = resp.json()
                        if isinstance(js, dict) and js.get("ok") is False:
                            ok_envio = False
                        elif isinstance(js, dict) and int(js.get("adicionados") or 0) > 0:
                            invalidar_cache_google_sheets()
                    except ValueError:
                        pass
            except Exception:
                ok_envio = False

            if not ok_envio:
                # Permite nova tentativa após 5 min em vez de esperar 6h
                retry_ts = time.time() - _GS_RETRY_TICKER_S + 300.0
                with _GS_SYNC_LOCK:
                    for tk in lote:
                        _GS_ENVIADOS_SYNC[tk] = retry_ts
    finally:
        with _GS_SYNC_LOCK:
            _GS_SYNC_WORKER_ATIVO = False


def _enfileirar_novos_tickers_gs(tickers: list[str]) -> None:
    global _GS_SYNC_WORKER_ATIVO
    if not tickers:
        return
    url, _ = _obter_webhook_gs_cotacoes()
    if not url:
        return
    agora_ts = time.time()
    iniciar = False
    with _GS_SYNC_LOCK:
        for raw in tickers:
            tk = str(raw or "").strip().upper().replace(".SA", "")
            if not tk or not _RE_TK_GS_VALIDO.match(tk):
                continue
            if tk in _GS_TICKERS_PLANILHA or tk in _GS_PENDENTES_SYNC:
                continue
            ult = _GS_ENVIADOS_SYNC.get(tk, 0.0)
            if (agora_ts - ult) < _GS_RETRY_TICKER_S:
                continue
            _GS_PENDENTES_SYNC.add(tk)
        if _GS_PENDENTES_SYNC and not _GS_SYNC_WORKER_ATIVO:
            _GS_SYNC_WORKER_ATIVO = True
            iniciar = True
    if iniciar:
        threading.Thread(target=_worker_enviar_novos_gs, daemon=True, name="gs-sync-tickers").start()


def _parse_gs_num(val: str) -> float | None:
    s = str(val or "").strip().replace("\u2212", "-").replace("\u2013", "-")
    if not s or s.startswith("#") or s.lower() in ("n/a", "nan", "null", "none", "-"):
        return None
    s = re.sub(r"[^\d.,-]", "", s)
    if not s or s in ("-", ".", ","):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _carregar_google_sheets_cotacoes() -> dict[str, dict]:
    """Lê cotações oficiais (=GOOGLEFINANCE) da planilha Google Sheets publicada em CSV (1 requisição HTTP em lote)."""
    global _GS_CACHE_MAP, _GS_CACHE_EXP, _GS_CACHE_URL
    url = _obter_url_gs_cotacoes()
    if not url:
        with _GS_LOCK:
            _GS_META.update({"configurado": False, "ok": False, "qtd": 0, "erro": ""})
        return {}
    agora = time.monotonic()
    with _GS_LOCK:
        if url == _GS_CACHE_URL and agora < _GS_CACHE_EXP:
            return _GS_CACHE_MAP

    mapa: dict[str, dict] = {}
    tickers_csv: set[str] = set()
    ttl_prox = _GS_TTL_ERR
    erro_msg = ""
    try:
        hdrs_gs = {
            **HEADERS,
            "Accept": "text/csv,text/plain,*/*",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }
        with _get_http_session().get(url, headers=hdrs_gs, timeout=(4, 8)) as resp:
            if resp.status_code != 200:
                erro_msg = f"HTTP {resp.status_code}"
            else:
                txt = resp.content.decode("utf-8-sig", errors="replace").strip()
                if not txt or txt[:20].lower().startswith(("<!doctype", "<html")):
                    erro_msg = "resposta inválida (não-CSV)"
                else:
                    primeira_linha = txt.splitlines()[0] if txt.splitlines() else ""
                    delim = ";" if (";" in primeira_linha and "," not in primeira_linha) else ","
                    leitor = list(csv.reader(io.StringIO(txt), delimiter=delim))
                    if len(leitor) >= 2:
                        hdr = [_norm_txt(c) for c in leitor[0]]
                        i_tk = next((i for i, h in enumerate(hdr) if h in ("ticker", "ativo", "codigo", "papel", "symbol")), 0)
                        i_px = next((i for i, h in enumerate(hdr) if h in ("price", "preco", "cotacao", "atual", "close")), 1)
                        i_pc = next((i for i, h in enumerate(hdr) if h in ("closeyest", "prev_close", "fechamento anterior", "fech_ant")), 2 if len(hdr) > 2 else -1)
                        i_ch = next((i for i, h in enumerate(hdr) if h in ("changepct", "var_dia", "variacao", "var", "change")), 3 if len(hdr) > 3 else -1)
                        ts_now = time.time()
                        for row in leitor[1:]:
                            if i_tk >= len(row) or i_px >= len(row):
                                continue
                            tk_r = str(row[i_tk] or "").strip().upper().replace(".SA", "")
                            if not tk_r:
                                continue
                            tickers_csv.add(tk_r)
                            px = _parse_gs_num(row[i_px])
                            if px is None or px <= 0.0:
                                continue
                            pc = _parse_gs_num(row[i_pc]) if (0 <= i_pc < len(row)) else None
                            if pc is not None and pc <= 0.0:
                                pc = None
                            ch = _parse_gs_num(row[i_ch]) if (0 <= i_ch < len(row)) else None
                            if ch is not None and abs(ch) >= 60.0:
                                ch = None
                            mapa[tk_r] = {
                                "cotacao_gs": float(px),
                                "prev_close_gs": float(pc) if pc is not None else None,
                                "var_dia_gs": float(ch) if ch is not None else None,
                                "_cot_ts": ts_now,
                                "fonte_cot": "google_sheets",
                            }
                        if mapa:
                            ttl_prox = _GS_TTL_OK
                        else:
                            erro_msg = "nenhuma cotação válida no CSV"
                    else:
                        erro_msg = "CSV vazio"
    except Exception as exc:
        mapa = {}
        erro_msg = type(exc).__name__

    with _GS_LOCK:
        _GS_CACHE_URL = url
        if mapa:
            _GS_CACHE_MAP = mapa
            _GS_TICKERS_PLANILHA.clear()
            _GS_TICKERS_PLANILHA.update(tickers_csv)
            _GS_CACHE_EXP = time.monotonic() + ttl_prox
            _GS_META.update({"configurado": True, "ok": True, "qtd": len(mapa), "ts": time.time(), "erro": ""})
        else:
            # Se falhou transitoriamente, mantém mapa anterior válido se houver por curto prazo
            _GS_CACHE_EXP = time.monotonic() + _GS_TTL_ERR
            _GS_META.update({"configurado": True, "ok": False, "qtd": len(_GS_CACHE_MAP), "erro": erro_msg or "erro"})
        return _GS_CACHE_MAP if _GS_CACHE_MAP else mapa


def obter_cotacoes_gs_cache() -> dict[str, dict]:
    """Retorna o mapa de cotações da planilha Google Sheets em memória (1 req HTTP a cada 45s)."""
    return _carregar_google_sheets_cotacoes()


def invalidar_cache_google_sheets() -> None:
    """Força nova leitura do CSV do Google Sheets na próxima consulta."""
    global _GS_CACHE_EXP
    with _GS_LOCK:
        _GS_CACHE_EXP = 0.0


def status_fontes_cotacoes() -> dict:
    """Resumo leve de saúde das fontes de cotação para exibição discreta na sidebar."""
    url_cfg = bool(_obter_url_gs_cotacoes())
    with _GS_LOCK:
        meta = dict(_GS_META)
    with _GF_BLOCK_LOCK:
        gf_cooldown = max(0.0, _GF_BLOCKED_UNTIL - time.time())
    return {
        "gs_configurado": url_cfg,
        "gs_ok": bool(meta.get("ok")),
        "gs_qtd": int(meta.get("qtd") or 0),
        "gs_ts": float(meta.get("ts") or 0.0),
        "gs_erro": str(meta.get("erro") or ""),
        "gf_cooldown_s": int(round(gf_cooldown)),
    }


def _gf_market_ts_eh_pre_fechamento(market_ts: float | None) -> bool:
    """Detecta se o timestamp oficial retornado pelo Google Finance ficou congelado antes do fechamento/leilão B3."""
    if not market_ts:
        return False
    try:
        ts_f = float(market_ts)
    except (TypeError, ValueError):
        return False
    if ts_f <= 0:
        return False
    agora_b = datetime.now(BRT)
    dt_m = datetime.fromtimestamp(ts_f, tz=BRT)
    if dt_m.weekday() < 5 and (dt_m.hour < 17 or (dt_m.hour == 17 and dt_m.minute < 50)):
        if dt_m.date() < agora_b.date():
            return True
        if dt_m.date() == agora_b.date() and (agora_b.hour > 18 or (agora_b.hour == 18 and agora_b.minute >= 20)):
            return True
    return False


def _fetch_tradingview_b3_lote(tickers_b3: list[str]) -> dict[str, dict]:
    """Busca cotações oficiais BMFBOVESPA (fechamento/tempo real) em 1 único POST JSON via TradingView Scanner."""
    out: dict[str, dict] = {}
    limpos = list(dict.fromkeys(
        str(t or "").strip().upper().replace(".SA", "")
        for t in tickers_b3
        if str(t or "").strip() and "-" not in str(t)
    ))
    if not limpos:
        return out
    try:
        payload = {
            "symbols": {"tickers": [f"BMFBOVESPA:{t}" for t in limpos]},
            "columns": ["close", "change", "change_abs"],
        }
        hdrs_tv = {
            **HEADERS,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://www.tradingview.com",
            "Referer": "https://www.tradingview.com/",
        }
        with _get_http_session().post(
            "https://scanner.tradingview.com/brazil/scan",
            json=payload,
            headers=hdrs_tv,
            timeout=(4, 6),
        ) as resp:
            if resp.status_code != 200:
                return out
            js = resp.json()
        rows = js.get("data") if isinstance(js, dict) else None
        if not isinstance(rows, list):
            return out
        agora_ts = time.time()
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym_s = str(row.get("s") or "").upper()
            tk_r = sym_s.split(":")[-1].strip()
            vals = row.get("d")
            if not tk_r or not isinstance(vals, list) or not vals:
                continue
            try:
                px = float(vals[0]) if vals[0] is not None else 0.0
                if not (px > 0.0 and math.isfinite(px)):
                    continue
                chg_pct = float(vals[1]) if (len(vals) > 1 and vals[1] is not None) else None
                chg_abs = float(vals[2]) if (len(vals) > 2 and vals[2] is not None) else None
                if chg_pct is not None and (not math.isfinite(chg_pct) or abs(chg_pct) >= 60.0):
                    chg_pct = None
                prev_c = (px - chg_abs) if (chg_abs is not None and math.isfinite(chg_abs) and (px - chg_abs) > 0.0) else None
                if prev_c is None and chg_pct is not None and (1.0 + chg_pct / 100.0) > 0.0:
                    prev_c = px / (1.0 + chg_pct / 100.0)
                out[tk_r] = {
                    "cotacao_tv": float(px),
                    "prev_close_tv": float(prev_c) if (prev_c and prev_c > 0.0) else None,
                    "var_dia_tv": float(chg_pct) if chg_pct is not None else None,
                    "_cot_ts": agora_ts,
                    "fonte_cot": "tradingview",
                }
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return out


def _fetch_tradingview_cripto_lote(tickers_cripto: list[str]) -> dict[str, dict]:
    """Busca cotações de criptomoedas (*-BRL) em 1 único POST JSON via TradingView Crypto Scanner."""
    out: dict[str, dict] = {}
    pares: dict[str, str] = {}
    syms_req: list[str] = []
    for raw_t in tickers_cripto:
        tk_u = str(raw_t or "").strip().upper()
        if "-" not in tk_u:
            continue
        base_c, quote_c = tk_u.split("-", 1)
        if not base_c or not quote_c:
            continue
        pares[f"{base_c}{quote_c}"] = tk_u
        syms_req.append(f"BINANCE:{base_c}{quote_c}")
        syms_req.append(f"MERCADOBITCOIN:{base_c}{quote_c}")
    if not syms_req:
        return out
    try:
        payload = {
            "symbols": {"tickers": list(dict.fromkeys(syms_req))},
            "columns": ["close", "change", "change_abs"],
        }
        hdrs_tv = {
            **HEADERS,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://www.tradingview.com",
            "Referer": "https://www.tradingview.com/",
        }
        with _get_http_session().post(
            "https://scanner.tradingview.com/crypto/scan",
            json=payload,
            headers=hdrs_tv,
            timeout=(4, 6),
        ) as resp:
            if resp.status_code != 200:
                return out
            js = resp.json()
        rows = js.get("data") if isinstance(js, dict) else None
        if not isinstance(rows, list):
            return out
        agora_ts = time.time()
        # Processa MERCADOBITCOIN primeiro e deixa BINANCE sobrescrever se ambos vierem
        rows_ord = sorted(rows, key=lambda rw: 1 if str((rw or {}).get("s") or "").upper().startswith("BINANCE:") else 0)
        for row in rows_ord:
            if not isinstance(row, dict):
                continue
            sym_s = str(row.get("s") or "").upper()
            par_k = sym_s.split(":")[-1].strip()
            tk_orig = pares.get(par_k)
            vals = row.get("d")
            if not tk_orig or not isinstance(vals, list) or not vals:
                continue
            try:
                px = float(vals[0]) if vals[0] is not None else 0.0
                if not (px > 0.0 and math.isfinite(px)):
                    continue
                chg_pct = float(vals[1]) if (len(vals) > 1 and vals[1] is not None) else None
                chg_abs = float(vals[2]) if (len(vals) > 2 and vals[2] is not None) else None
                if chg_pct is not None and (not math.isfinite(chg_pct) or abs(chg_pct) >= 95.0):
                    chg_pct = None
                prev_c = (px - chg_abs) if (chg_abs is not None and math.isfinite(chg_abs) and (px - chg_abs) > 0.0) else None
                if prev_c is None and chg_pct is not None and (1.0 + chg_pct / 100.0) > 0.0:
                    prev_c = px / (1.0 + chg_pct / 100.0)
                out[tk_orig] = {
                    "cotacao_tv": float(px),
                    "prev_close_tv": float(prev_c) if (prev_c and prev_c > 0.0) else None,
                    "var_dia_tv": float(chg_pct) if chg_pct is not None else None,
                    "_cot_ts": agora_ts,
                    "fonte_cot": "tradingview_crypto",
                }
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return out


def buscar_google_finance_lote(tickers_tuple: tuple[str, ...]) -> dict[str, dict]:
    global _GF_BLOCKED_UNTIL
    if not tickers_tuple:
        return {}
    resultados: dict[str, dict] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for tk in tickers_tuple:
        if not tk or tk in vistos:
            continue
        vistos.add(tk)
        cached = _CACHE_GF.get(tk)
        if cached is not _CACHE_MISS and not (cached and _cotacao_stale_por_horario(cached.get("_cot_ts"))):
            resultados[tk] = cached
        else:
            faltantes.append(tk)

    if not faltantes:
        return resultados

    # 1) Fonte #1 ultrarrápida: planilha Google Sheets publicada em CSV (=GOOGLEFINANCE)
    gs_map = _carregar_google_sheets_cotacoes()
    eh_fds_brt = datetime.now(BRT).weekday() >= 5
    coletados_gs: dict[str, dict] = {}
    faltam_gf: list[str] = []
    precisam_tv: list[str] = []
    precisam_tv_cripto: list[str] = []

    for tk_r in faltantes:
        tk_k = str(tk_r or "").strip().upper().replace(".SA", "")
        d_gs = gs_map.get(tk_k)
        if d_gs and d_gs.get("cotacao_gs"):
            coletados_gs[tk_r] = dict(d_gs)
            v_gs = d_gs.get("var_dia_gs")
            # No fim de semana, GOOGLEFINANCE costuma zerar changepct; busca % oficial de sexta no TradingView
            if "-" not in tk_r and (v_gs is None or (eh_fds_brt and abs(float(v_gs)) < 1e-9)):
                precisam_tv.append(tk_r)
        else:
            faltam_gf.append(tk_r)

    # 2) Para ativos fora da planilha (ex.: cripto ou ticker novo), usa Google Finance -> TradingView (B3 / Crypto)
    coletados_gf: dict[str, dict] = {}
    if faltam_gf:
        agora = time.time()
        with _GF_BLOCK_LOCK:
            gf_em_cooldown = agora < _GF_BLOCKED_UNTIL

        if not gf_em_cooldown:
            with ThreadPoolExecutor(max_workers=min(10, len(faltam_gf))) as ex:
                for tk_r, dados_r in ex.map(_fetch_google_finance_ativo, faltam_gf):
                    if dados_r and dados_r.get("cotacao_gf"):
                        coletados_gf[tk_r] = dados_r
                        if _gf_market_ts_eh_pre_fechamento(dados_r.get("_gf_market_ts")):
                            dados_r["_gf_stale"] = True
                            if "-" not in tk_r:
                                precisam_tv.append(tk_r)
                    elif "-" in tk_r:
                        precisam_tv_cripto.append(tk_r)
                    else:
                        precisam_tv.append(tk_r)
            if len(faltam_gf) >= 2 and not coletados_gf:
                with _GF_BLOCK_LOCK:
                    _GF_BLOCKED_UNTIL = time.time() + 180.0
        else:
            for tk_r in faltam_gf:
                if "-" in tk_r:
                    precisam_tv_cripto.append(tk_r)
                else:
                    precisam_tv.append(tk_r)

    tv_map = _fetch_tradingview_b3_lote(precisam_tv) if precisam_tv else {}
    tv_cripto_map = _fetch_tradingview_cripto_lote(precisam_tv_cripto) if precisam_tv_cripto else {}
    if tv_cripto_map:
        tv_map.update(tv_cripto_map)

    novos_para_gs: list[str] = []
    gs_ok_agora = bool(gs_map)
    for tk_r in faltantes:
        d_gs = coletados_gs.get(tk_r) or {}
        d_gf = coletados_gf.get(tk_r) or {}
        d_tv = tv_map.get(tk_r) or {}
        if d_gs:
            mesclado = {**d_tv, **d_gs}
            v_gs = d_gs.get("var_dia_gs")
            v_tv = d_tv.get("var_dia_tv")
            if (v_gs is None or (eh_fds_brt and abs(float(v_gs)) < 1e-9)) and v_tv is not None and abs(float(v_tv)) > 1e-9:
                mesclado["var_dia_gs"] = float(v_tv)
                if d_tv.get("prev_close_tv"):
                    mesclado["prev_close_gs"] = float(d_tv["prev_close_tv"])
            mesclado["fonte_cot"] = "google_sheets"
            mesclado["_cot_ts"] = max(float(d_gs.get("_cot_ts") or 0.0), float(d_tv.get("_cot_ts") or 0.0))
            _CACHE_GF.set(tk_r, mesclado)
            resultados[tk_r] = mesclado
        elif d_gf and d_tv:
            mesclado = {**d_gf, **d_tv, "_cot_ts": max(float(d_gf.get("_cot_ts") or 0.0), float(d_tv.get("_cot_ts") or 0.0))}
            if d_gf.get("_gf_stale"):
                mesclado["fonte_cot"] = "tradingview"
            _CACHE_GF.set(tk_r, mesclado)
            resultados[tk_r] = mesclado
            if gs_ok_agora:
                novos_para_gs.append(tk_r)
        elif d_gf:
            _CACHE_GF.set(tk_r, d_gf)
            resultados[tk_r] = d_gf
            if gs_ok_agora:
                novos_para_gs.append(tk_r)
        elif d_tv:
            _CACHE_GF.set(tk_r, d_tv)
            resultados[tk_r] = d_tv
            if gs_ok_agora:
                novos_para_gs.append(tk_r)
        else:
            _CACHE_GF.set(tk_r, {}, ttl=TTL_FALHA_GF)
            resultados[tk_r] = {}
    if novos_para_gs:
        _enfileirar_novos_tickers_gs(novos_para_gs)
    return resultados