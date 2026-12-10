"""Camada de busca de dados, sessões HTTP, caches e scrapers B3 (Fundamentus, CVM, Yahoo, BCB)."""

from collections import OrderedDict
import csv
from datetime import datetime, timedelta, timezone
import gc
import io
import os
import re
import tempfile
import threading
import time
import zipfile

from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
import streamlit as st

from modules.ranking_filtros import _norm_txt, parse_br_num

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
    if any(k in s for k in ("farmaceut", "medicament", "saude", "hospital", "servic" and "medic")):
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