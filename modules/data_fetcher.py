"""Camada de busca de dados, sessões HTTP, caches e scrapers B3 (Fundamentus, CVM, Yahoo, BCB)."""

from collections import OrderedDict
from datetime import timedelta, timezone
import gc
import threading
import time

from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
import streamlit as st

from modules.ranking_filtros import parse_br_num

BRT = timezone(timedelta(hours=-3))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

TTL_FALHA_YAHOO = 300
TTL_NOTICIAS = 3 * 3600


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


@st.cache_resource(show_spinner=False)
def _criar_estado_persistente(_v: int = 5) -> dict:
    """Criado uma única vez por processo para sobreviver entre reruns e threads."""
    miss = object()
    limites = {
        "yf": (600, 3600), "yf_leve": (600, 3600), "i10": (600, 3600), "news": (800, 14400),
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
    }


_ESTADO = _criar_estado_persistente()
_CACHE_MISS = _ESTADO["miss"]
_CACHE_YF = _ESTADO["caches"]["yf"]
_CACHE_YF_LEVE = _ESTADO["caches"]["yf_leve"]
_CACHE_I10 = _ESTADO["caches"]["i10"]
_CACHE_NEWS = _ESTADO["caches"]["news"]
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
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(HEADERS)
        _HTTP_SESS_LOCAL.sess = sess
    return sess


def _limpar_caches_memoria():
    for c_mem in _TODAS_CACHES_MEMORIA:
        c_mem.clear()
    gc.collect()


@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_setores_fundamentus() -> dict[str, str]:
    url = "https://www.fundamentus.com.br/buscaavancada.php"
    soup = None
    try:
        with _get_http_session().get(url, headers=HEADERS, timeout=15) as resp:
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
        return setores
    finally:
        if soup is not None:
            soup.decompose()


def _ler_tabela_fundamentus(url: str, session: requests.Session | None = None, timeout: float = 20) -> list[dict]:
    cliente = session or _get_http_session()
    soup = None
    try:
        with cliente.get(url, headers=HEADERS, timeout=timeout) as resp:
            resp.raise_for_status()
            if not resp.encoding or resp.encoding.lower() in ("ascii", "utf-8"):
                resp.encoding = "ISO-8859-1"
            soup = BeautifulSoup(resp.text, "lxml")
        tabela = soup.find("table", {"id": "resultado"})
        if not tabela:
            return []
        cabecalho = [th.get_text(strip=True) for th in tabela.find("thead").find_all("th")]
        registros = []
        tbody = tabela.find("tbody")
        if not tbody:
            return []
        for tr in tbody.find_all("tr"):
            celulas = [td.get_text(strip=True) for td in tr.find_all("td")]
            if len(celulas) == len(cabecalho):
                registros.append(dict(zip(cabecalho, celulas)))
        return registros
    finally:
        if soup is not None:
            soup.decompose()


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


@st.cache_data(ttl=900, show_spinner=False, max_entries=2)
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
    return ativos


def carregar_todos_ativos_b3() -> list[dict]:
    return _carregar_todos_ativos_b3_cached()