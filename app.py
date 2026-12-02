import csv
import gc
import hashlib
import hmac
import html
import inspect
import io
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
import unicodedata

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import streamlit.components.v1 as components
import yfinance as yf
from bs4 import BeautifulSoup
from st_keyup import st_keyup

st.set_page_config(page_title="Painel Valuation B3", page_icon="📈", layout="wide")

BRT = timezone(timedelta(hours=-3))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}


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


TTL_FALHA_YAHOO = 300
TTL_NOTICIAS = 3 * 3600


@st.cache_resource(show_spinner=False)
def _criar_estado_persistente(_v: int = 5) -> dict:
    """Criado uma única vez por processo.

    O Streamlit executa o app.py em um módulo novo a cada rerun: variáveis globais comuns
    são zeradas. Tudo que precisa sobreviver entre reruns (e ser visto pelas threads) fica aqui.
    """
    miss = object()
    limites = {
        "yf": (1200, 900), "yf_leve": (1200, 900), "i10": (1200, 900), "news": (1200, 86400),
        "fund_det": (120, 3600), "divs_cart": (60, 1800), "divs_at": (80, 1800),
        "cambio": (8, 86400), "setores_id": (60, 86400), "i10_chart": (50, 300),
        "ohlcv": (35, 180), "hist_fund": (25, 900), "selic": (8, 43200),
    }
    return {
        "miss": miss,
        "caches": {k: _BoundedTTLCache(mx, ttl, miss) for k, (mx, ttl) in limites.items()},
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
)


def _limpar_caches_memoria():
    for c_mem in _TODAS_CACHES_MEMORIA:
        c_mem.clear()
    gc.collect()


class _ProgressoLote:
    def __init__(self, titulo: str, total_peso: float, key_prefix: str | None = None):
        self.titulo = titulo
        self.total_peso = max(1.0, float(total_peso))
        self.key_prefix = key_prefix
        self.peso_feito = 0.0
        self.inicio = time.monotonic()
        self.etapa = ""
        self.etapa_num = 0
        self.etapa_total_etapas = 0
        self.etapa_feitos = 0
        self.etapa_total = 0
        self._last_ui_ts = 0.0
        self._box = st.empty()
        self._lbl = None
        self._bar = None
        self._render(forcar=True)

    @staticmethod
    def _fmt_decorrido(segs: float) -> str:
        s = max(0, int(segs))
        h, resto = divmod(s, 3600)
        m, r = divmod(resto, 60)
        if h:
            return f"{h}h {m:02d}m {r:02d}s"
        return f"{m}m {r:02d}s" if m else f"{r}s"

    @staticmethod
    def _fmt_eta(segs: float) -> str:
        s = max(0, int(round(segs)))
        if s < 60:
            return f"~{s}s restantes"
        m, r = divmod(s, 60)
        if m < 60:
            return f"~{m}m {r:02d}s restantes"
        h, m = divmod(m, 60)
        return f"~{h}h {m:02d}m restantes"

    def _render(self, forcar: bool = False):
        agora = time.monotonic()
        if not forcar and (agora - self._last_ui_ts) < 0.12 and self.peso_feito < self.total_peso:
            return
        self._last_ui_ts = agora
        frac = min(1.0, max(0.0, self.peso_feito / self.total_peso))
        pct = frac * 100.0
        elapsed = agora - self.inicio
        if self.peso_feito >= self.total_peso:
            eta_txt = "Concluído"
        elif self.peso_feito >= 2.0 and elapsed >= 0.8:
            rate = self.peso_feito / elapsed
            eta_seg = (self.total_peso - self.peso_feito) / rate if rate > 0 else 0.0
            eta_txt = self._fmt_eta(eta_seg)
        else:
            eta_txt = "calculando tempo restante..."
        etapa_txt = ""
        if self.etapa:
            cnt_txt = f" ({self.etapa_feitos}/{self.etapa_total})" if self.etapa_total > 0 else ""
            if self.etapa_num > 0 and self.etapa_total_etapas > 0:
                etapa_lbl = f"Etapa {self.etapa_num}/{self.etapa_total_etapas}: {self.etapa}"
            else:
                etapa_lbl = f"Etapa: {self.etapa}"
            etapa_txt = f" · {etapa_lbl}{cnt_txt}"
        msg = f"⏳ **{self.titulo}** — **{fmt_num(pct, 1)}%** ({eta_txt}{etapa_txt})"
        if self._bar is None:
            with self._box.container():
                self._lbl = st.empty()
                self._bar = st.progress(frac)
                if self.key_prefix:
                    c_p1, c_p2, _ = st.columns([1.0, 1.0, 4.0])
                    with c_p1:
                        st.button("⏸️ Pausar", key=f"{self.key_prefix}_btn_pause", use_container_width=True)
                    with c_p2:
                        st.button("⏹️ Parar", key=f"{self.key_prefix}_btn_stop", use_container_width=True)
        self._lbl.markdown(msg)
        self._bar.progress(frac)

    def definir_etapa(self, etapa: str, total_etapa: int, num_etapa: int = 0, total_etapas: int = 0):
        self.etapa = etapa
        self.etapa_num = int(num_etapa)
        self.etapa_total_etapas = int(total_etapas)
        self.etapa_feitos = 0
        self.etapa_total = max(0, int(total_etapa))
        self._render(forcar=True)

    def avancar(self, peso: float = 1.0):
        self.etapa_feitos += 1
        self.peso_feito = min(self.total_peso, self.peso_feito + float(peso))
        self._render(forcar=(self.peso_feito >= self.total_peso))

    def fechar(self):
        self._box.empty()


def _executar_lote_cancelavel(itens: list[str], worker_fn, max_workers: int, on_item):
    if not itens:
        return
    cancel_ev = threading.Event()
    ex = ThreadPoolExecutor(max_workers=max_workers)
    try:
        def _run(it: str):
            if cancel_ev.is_set():
                return None
            return worker_fn(it, cancel_ev)

        futs = [ex.submit(_run, it) for it in itens]
        for fut in as_completed(futs):
            if cancel_ev.is_set():
                break
            res = fut.result()
            if res is not None:
                on_item(res)
    finally:
        cancel_ev.set()
        ex.shutdown(wait=False, cancel_futures=True)


def _executar_lote_cancelavel_bg(
    itens: list[str],
    worker_fn,
    max_workers: int,
    on_item,
    cancel_ev: threading.Event,
):
    if not itens or cancel_ev.is_set():
        return
    ex = ThreadPoolExecutor(max_workers=max_workers)
    try:
        def _run(it: str):
            if cancel_ev.is_set():
                return None
            return worker_fn(it, cancel_ev)

        futs = [ex.submit(_run, it) for it in itens]
        for fut in as_completed(futs):
            if cancel_ev.is_set():
                break
            try:
                res = fut.result()
            except Exception:
                res = None
            if res is not None and not cancel_ev.is_set():
                on_item(res)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


class _BackgroundLoader:
    def __init__(
        self,
        sig: tuple,
        tks_yf: list[str],
        tks_news: list[str],
        tks_i10: list[str],
        tks_leve: list[str],
    ):
        self.job_id = secrets.token_hex(4)
        self.sig = sig
        self.tks_yf = list(dict.fromkeys(tks_yf))
        self.tks_news = list(dict.fromkeys(tks_news))
        self.tks_i10 = list(dict.fromkeys(tks_i10))
        self.tks_leve = list(dict.fromkeys(tks_leve))
        self.cancel_ev = threading.Event()
        self._lock = threading.Lock()
        self.inicio = time.monotonic()
        self.done = False
        self.cancelled = False

        self.falt_leve = [
            t for t in self.tks_leve
            if _CACHE_YF_LEVE.get(t) is _CACHE_MISS and _CACHE_YF.get(t) is _CACHE_MISS
        ]
        self.falt_yf = [t for t in self.tks_yf if _CACHE_YF.get(t) is _CACHE_MISS]
        self.falt_nw = [t for t in self.tks_news if _CACHE_NEWS.get(t) is _CACHE_MISS]
        self.falt_i10 = [t for t in self.tks_i10 if _CACHE_I10.get(t) is _CACHE_MISS]

        self.n_leve = len(self.falt_leve)
        self.n_yf = len(self.falt_yf)
        self.n_nw = len(self.falt_nw)
        self.n_i10 = len(self.falt_i10)
        self.total_peso = max(1.0, self.n_leve + (self.n_yf * 2.0) + (self.n_nw * 1.5) + (self.n_i10 * 2.0))
        self.peso_feito = 0.0
        self.feitos_itens = 0
        self.etapa = ""
        self.etapa_num = 0
        self.etapa_total_etapas = sum(1 for q in (self.n_leve, self.n_yf, self.n_nw, self.n_i10) if q > 0)
        self.etapa_feitos = 0
        self.etapa_total = 0

        if self.n_yf > 0 or self.n_nw > 0 or self.n_i10 > 0:
            self.titulo = f"Calculando Ranking (técnicos e notícias) para {len(set(self.tks_yf + self.tks_news + self.tks_i10))} ativo(s)"
        else:
            self.titulo = f"Carregando cotações e dividendos para {self.n_leve} ativo(s)"

        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self.cancelled = True
        self.cancel_ev.set()

    def _set_etapa(self, nome: str, total: int):
        with self._lock:
            self.etapa_num += 1
            self.etapa = nome
            self.etapa_feitos = 0
            self.etapa_total = total

    def _avancar(self, peso: float):
        with self._lock:
            self.etapa_feitos += 1
            self.feitos_itens += 1
            self.peso_feito = min(self.total_peso, self.peso_feito + peso)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "titulo": self.titulo,
                "total_peso": self.total_peso,
                "peso_feito": self.peso_feito,
                "feitos_itens": self.feitos_itens,
                "etapa": self.etapa,
                "etapa_num": self.etapa_num,
                "etapa_total_etapas": self.etapa_total_etapas,
                "etapa_feitos": self.etapa_feitos,
                "etapa_total": self.etapa_total,
                "inicio": self.inicio,
                "done": self.done,
                "cancelled": self.cancelled,
            }

    def _run(self):
        try:
            if self.falt_leve and not self.cancel_ev.is_set():
                self._set_etapa("Cotações e dividendos", self.n_leve)

                def _w_leve(tk_f: str, ev: threading.Event):
                    if ev.is_set():
                        return None
                    res = _fetch_yf_leve(tk_f)
                    return None if ev.is_set() else res

                def _on_leve(res):
                    tk_r, dados_r = res
                    _CACHE_YF_LEVE.set(tk_r, dados_r, ttl=None if dados_r else TTL_FALHA_YAHOO)
                    self._avancar(1.0)

                _executar_lote_cancelavel_bg(self.falt_leve, _w_leve, 6, _on_leve, self.cancel_ev)

            if self.falt_yf and not self.cancel_ev.is_set():
                self._set_etapa("Yahoo Finance", self.n_yf)

                def _w_yf(tk_f: str, ev: threading.Event):
                    if ev.is_set():
                        return None
                    res = _fetch_yf(tk_f)
                    return None if ev.is_set() else res

                def _on_yf(res):
                    tk_r, dados_r = res
                    _CACHE_YF.set(tk_r, dados_r, ttl=None if dados_r else TTL_FALHA_YAHOO)
                    self._avancar(2.0)

                _executar_lote_cancelavel_bg(self.falt_yf, _w_yf, 4, _on_yf, self.cancel_ev)

            if self.falt_i10 and not self.cancel_ev.is_set():
                self._set_etapa("Investidor10", self.n_i10)

                def _w_i10(tk_f: str, ev: threading.Event):
                    if ev.is_set():
                        return None
                    res = _fetch_investidor10(tk_f)
                    return None if ev.is_set() else res

                def _on_i10(res):
                    tk_r, dados_r = res
                    _CACHE_I10.set(tk_r, dados_r, ttl=None if dados_r else TTL_FALHA_YAHOO)
                    self._avancar(2.0)

                _executar_lote_cancelavel_bg(self.falt_i10, _w_i10, 4, _on_i10, self.cancel_ev)

            if self.falt_nw and not self.cancel_ev.is_set():
                self._set_etapa("Notícias", self.n_nw)

                def _w_nw(tk_f: str, ev: threading.Event):
                    return _fetch_noticias_worker(tk_f, ev)

                def _on_nw(res):
                    tk_r, itens_r = res
                    _guardar_noticias(tk_r, itens_r)
                    self._avancar(1.5)

                _executar_lote_cancelavel_bg(self.falt_nw, _w_nw, 4, _on_nw, self.cancel_ev)
        finally:
            with self._lock:
                self.done = True
            gc.collect()


@st.fragment(run_every=timedelta(seconds=1.2))
def _frag_progresso_bg():
    job_f = st.session_state.get("_bg_job")
    if job_f is None or job_f.cancelled:
        return
    if st.session_state.get("bg_estado") != "running":
        return
    snap = job_f.snapshot()
    if snap["done"]:
        if st.session_state.get("_bg_applied_job_id") != job_f.job_id:
            st.session_state["_bg_applied_job_id"] = job_f.job_id
            st.rerun(scope="app")
        return

    frac = min(1.0, max(0.0, snap["peso_feito"] / snap["total_peso"]))
    pct = frac * 100.0
    elapsed = time.monotonic() - snap["inicio"]
    if snap["peso_feito"] >= 2.0 and elapsed >= 0.8:
        rate = snap["peso_feito"] / elapsed
        eta_seg = (snap["total_peso"] - snap["peso_feito"]) / rate if rate > 0 else 0.0
        eta_txt = _ProgressoLote._fmt_eta(eta_seg)
    else:
        eta_txt = "calculando tempo restante..."
    etapa_txt = ""
    if snap["etapa"]:
        cnt_txt = f" ({snap['etapa_feitos']}/{snap['etapa_total']})" if snap["etapa_total"] > 0 else ""
        if snap["etapa_num"] > 0 and snap["etapa_total_etapas"] > 0:
            etapa_lbl = f"Etapa {snap['etapa_num']}/{snap['etapa_total_etapas']}: {snap['etapa']}"
        else:
            etapa_lbl = f"Etapa: {snap['etapa']}"
        etapa_txt = f" · {etapa_lbl}{cnt_txt}"

    with st.container(border=True):
        st.markdown(
            f"⏳ **{snap['titulo']}** — **{fmt_num(pct, 1)}%** "
            f"(⏱️ decorrido: {_ProgressoLote._fmt_decorrido(elapsed)} · {eta_txt}{etapa_txt}) "
            "· _Você já pode clicar e mexer nos ativos abaixo enquanto carrega_"
        )
        st.progress(frac)
        feitos_novos = snap["feitos_itens"]
        c_b1, c_b2, c_b3, _ = st.columns([1.0, 1.0, 1.8, 2.2])
        with c_b1:
            if st.button("⏸️ Pausar", key=f"bg_pause_{job_f.job_id}", use_container_width=True):
                job_f.stop()
                st.session_state["bg_estado"] = "pausado"
                st.session_state["bg_paused_sig"] = job_f.sig
                st.rerun(scope="app")
        with c_b2:
            if st.button("⏹️ Parar", key=f"bg_stop_{job_f.job_id}", use_container_width=True):
                job_f.stop()
                st.session_state["bg_estado"] = "parado"
                st.session_state["bg_paused_sig"] = job_f.sig
                st.session_state["bg_aviso_parado_oculto"] = False
                if st.session_state.get("rankear_tickers"):
                    _sem_nw_stop = st.session_state.get("rankear_sem_news_tickers", set())
                    st.session_state["rankear_tickers"] = {
                        t for t in st.session_state["rankear_tickers"]
                        if _CACHE_YF.get(t) is not _CACHE_MISS
                        and (_CACHE_NEWS.get(t) is not _CACHE_MISS or t in _sem_nw_stop)
                    }
                st.rerun(scope="app")
        with c_b3:
            delta_novos = feitos_novos - st.session_state.get("_bg_rendered_itens", 0)
            if delta_novos > 0:
                if st.button(f"🔄 Aplicar já carregados (+{delta_novos})", key=f"bg_sync_{job_f.job_id}", use_container_width=True):
                    st.session_state["_bg_rendered_itens"] = feitos_novos
                    st.rerun(scope="app")


BESST_SETORES = {
    "Intermediários Financeiros",
    "Energia Elétrica",
    "Água e Saneamento",
    "Previdência e Seguros",
    "Telecomunicações",
}

SETOR_ALIAS = {
    "Intermediários Financeiros": "Bancos (Intermediários Financeiros)",
    "Água e Saneamento": "Saneamento (Água e Saneamento)",
    "Previdência e Seguros": "Seguros e Previdência",
}
ALIAS_PARA_SETOR = {v: k for k, v in SETOR_ALIAS.items()}

SETOR_CURTO = {
    "Intermediários Financeiros": "Bancos",
    "Energia Elétrica": "Energia Elétrica",
    "Água e Saneamento": "Saneamento",
    "Previdência e Seguros": "Seguros",
    "Telecomunicações": "Telecomunicações",
}


def _norm_txt(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()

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

def limpar_nome_empresa(short_name: str, long_name: str, ticker: str) -> str:
    ln = " ".join((long_name or "").split())
    sn = " ".join((short_name or "").split())
    ln_low = ln.lower()

    if ln and (ln_low.startswith("banco ") or "banco " in ln_low or "unibanco" in ln_low or ln_low.startswith("caixa ")):
        limpo = re.sub(r"(?<!\w)Holding(?!\w)", "", ln, flags=re.IGNORECASE)
        res_b = formatar_nome_empresa_completo(limpo)
        if res_b:
            return res_b

    if ln:
        res_l = formatar_nome_empresa_completo(ln)
        if res_l and res_l.upper() != ticker.upper():
            return res_l

    if sn:
        raw_sn = " ".join((short_name or "").split(" "))
        # Trata casos onde a B3/Yahoo cola o tipo (ON/PN/UNT) na 13ª posição
        if len(short_name or "") >= 13:
            s_pad = short_name
            if s_pad[12:15] in ("ON ", "PN ", "UNT", "PNA", "PNB", "PNC", "PND") or s_pad[12:14] in ("ON", "PN"):
                raw_sn = s_pad[:12] + " " + s_pad[12:]
        tokens_remover = {
            "ON", "PN", "PNA", "PNB", "PNC", "PND", "UNT",
            "N1", "N2", "NM", "MA", "MB", "ED", "EJ", "EDJ",
            "EB", "ES", "EX", "CI", "BDR", "DR1", "DR2", "DR3", "ATZ", "REC", "DIR",
        }
        partes = [p for p in raw_sn.split() if p.upper() not in tokens_remover]
        res = formatar_nome_empresa_completo(" ".join(partes).strip())
        if res:
            return res

    return ticker


# --- UTILITÁRIOS DE FORMATAÇÃO ---
def fmt_num(val: float, casas: int = 2) -> str:
    s = f"{val:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_bi_mi(val: float | None) -> str:
    if val is None or pd.isna(val):
        return "—"
    sinal = "-" if val < 0 else ""
    av = abs(float(val))
    if av >= 1e9:
        return f"{sinal}{fmt_num(av / 1e9)} BI"
    if av >= 1e6:
        return f"{sinal}{fmt_num(av / 1e6)} MI"
    if av >= 1e3:
        return f"{sinal}{fmt_num(av / 1e3)} mil"
    return f"{sinal}{fmt_num(av)}"


def parse_br_num(val: str) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(".", "").replace(",", ".")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


# --- SECRETS, GIST PRIVADO & AUTENTICAÇÃO ---
def get_secret(key: str, default=None):
    try:
        return st.secrets[key]
    except Exception:
        return default


def gist_configurado() -> bool:
    return bool(get_secret("GITHUB_TOKEN") and get_secret("GIST_ID"))


def sso_configurado() -> bool:
    return get_secret("auth") is not None


def _gist_headers() -> dict:
    return {
        "Authorization": f"Bearer {get_secret('GITHUB_TOKEN')}",
        "Accept": "application/vnd.github+json",
    }


def ler_db_gist() -> tuple[dict, str]:
    gist_id = get_secret("GIST_ID")
    url = f"https://api.github.com/gists/{gist_id}"
    resp = requests.get(url, headers=_gist_headers(), timeout=15)
    resp.raise_for_status()
    data = resp.json()
    files = data.get("files", {})
    if not files:
        return {"usuarios": {}}, "dados_painel.json"
    filename = "dados_painel.json" if "dados_painel.json" in files else next(iter(files.keys()))
    conteudo = files[filename].get("content", "{}").strip() or "{}"
    try:
        db = json.loads(conteudo)
    except json.JSONDecodeError:
        db = {}
    if "usuarios" not in db or not isinstance(db["usuarios"], dict):
        db["usuarios"] = {}
    return db, filename


def salvar_db_gist(db: dict, filename: str):
    gist_id = get_secret("GIST_ID")
    url = f"https://api.github.com/gists/{gist_id}"
    payload = {"files": {filename: {"content": json.dumps(db, ensure_ascii=False, indent=2)}}}
    resp = requests.patch(url, headers=_gist_headers(), json=payload, timeout=15)
    resp.raise_for_status()


def hash_senha(senha: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt, 100_000)
    return salt.hex(), dk.hex()


def verificar_senha(senha: str, salt_hex: str, hash_salvo: str) -> bool:
    if not salt_hex or not hash_salvo:
        return False
    _, novo_hash = hash_senha(senha, salt_hex)
    return hmac.compare_digest(novo_hash, hash_salvo)


def carregar_dados_usuario_nuvem(email: str):
    if not gist_configurado() or not email:
        return
    try:
        db, _ = ler_db_gist()
        u = db["usuarios"].get(email.lower(), {})
        favs = [str(x).upper() for x in u.get("favoritos", [])]
        lancs = u.get("lancamentos", [])
        provs_of = u.get("proventos_open_finance", [])
        st.session_state["favoritos"] = favs
        st.session_state["ms_favs"] = favs
        st.session_state["lancamentos"] = lancs
        st.session_state["proventos_open_finance"] = provs_of if isinstance(provs_of, list) else []
        st.session_state["nuvem_carregada_para"] = email.lower()
    except Exception:
        st.warning("Não foi possível carregar dados da nuvem. Confira seu GITHUB_TOKEN e GIST_ID nos Secrets.")

def salvar_dados_usuario_nuvem():
    email = st.session_state.get("usuario_email")
    if not gist_configurado() or not email:
        return
    try:
        db, filename = ler_db_gist()
        em = email.lower()
        u = db["usuarios"].get(em, {})
        u["favoritos"] = st.session_state.get("favoritos", [])
        u["lancamentos"] = st.session_state.get("lancamentos", [])
        u["proventos_open_finance"] = st.session_state.get("proventos_open_finance", [])
        db["usuarios"][em] = u
        salvar_db_gist(db, filename)
    except Exception:
        st.error("Erro ao salvar na nuvem. Confira suas credenciais nos Secrets.")


# --- NOTÍCIAS (GOOGLE NEWS RSS PT-BR) & SENTIMENTO ---
def _eh_pagina_seo_ou_irrelevante(titulo: str, fonte: str = "", link: str = "") -> bool:
    t = _norm_txt(titulo)
    f = _norm_txt(fonte)
    l = _norm_txt(link)
    if not t:
        return True

    padroes_seo_exatos = (
        "resultados, dividendos", "dividendos, cotacao", "cotacao e indicadores",
        "cotacao, dividendos", "indicadores, dividendos", "cotacao, graficos",
        "preco alvo, dividendos", "valor justo e dividendos", "o que saber antes",
        "cotacao hoje, dividendos", "cotacao de hoje", "graficos e noticias",
        "acoes - cotacao", "ficha tecnica", "raiox completo", "raio-x completo",
        "veja o calendario", "historico de cotacoes",
    )
    if any(p in t for p in padroes_seo_exatos):
        return True

    kws_ficha = ("resultados", "dividendos", "cotacao", "indicadores", "balancos", "graficos", "proventos", "valuation", "historico")
    hits_ficha = sum(1 for k in kws_ficha if re.search(rf"\b{k}\b", t))
    tem_pref_ticker = bool(re.match(r"^[a-z]{4}\d{1,2}\b", t))
    if hits_ficha >= 3 or (tem_pref_ticker and hits_ficha >= 2 and not re.search(r"\b(lucro|prejuizo|aprova|anuncia|paga|corta|sobe|cai|recua|dispara|avanca|fecha|vende|compra)\b", t)):
        return True

    dominios_ficha = ("investidor10", "statusinvest", "status invest", "fundamentus", "dadosdemercado", "analisedeacoes", "investsite", "oceans14", "trademap")
    if (any(d in f for d in dominios_ficha) or any(d in l for d in dominios_ficha)) and hits_ficha >= 2:
        return True

    return False

def _fator_idade_trimestre_noticia(titulo: str, agora_ts: float | None = None) -> float:
    t = _norm_txt(titulo)
    agora_dt = datetime.fromtimestamp(agora_ts if agora_ts is not None else time.time(), tz=BRT).date()
    matches = re.findall(r"\b([1-4])\s*(?:t|tri)\s*(20\d{2}|2\d)\b", t)
    matches += re.findall(r"\b([1-4])[o°]?\s*trimestre(?:\s+de)?\s*(20\d{2}|2\d)\b", t)
    if not matches:
        return 1.0

    fim_mais_recente = None
    for tri_s, ano_s in matches:
        tri = int(tri_s)
        ano = int(ano_s) if len(ano_s) == 4 else (2000 + int(ano_s))
        if ano < 2015 or ano > agora_dt.year + 1:
            continue
        mes_fim = tri * 3
        dia_fim = 31 if mes_fim in (3, 12) else 30
        dt_fim_tri = date(ano, mes_fim, dia_fim)
        if fim_mais_recente is None or dt_fim_tri > fim_mais_recente:
            fim_mais_recente = dt_fim_tri

    if fim_mais_recente is None:
        return 1.0

    dias_passados = (agora_dt - fim_mais_recente).days
    if dias_passados > 150:
        return 0.0
    if dias_passados > 115:
        return 0.35
    return 1.0

def _classificar_noticia(titulo: str) -> str:
    return _classificar_sentimento_noticia(titulo)[0]


_RJ_PAT = re.compile(r"recuperacao (?:extra)?judicial|pedido de falencia|\bfalencia\b")
_RJ_SAIDA = re.compile(r"\b(?:sai|saiu|saida|encerra|encerrou|encerramento|fim|termino)\b(?:\s+\w+){0,3}\s+recuperacao")


def _titulo_sinaliza_rj(t_norm: str) -> bool:
    """RJ/falência na manchete, ignorando notícias de saída da recuperação."""
    return bool(_RJ_PAT.search(t_norm)) and not _RJ_SAIDA.search(t_norm)


# --- CLASSIFICADOR DE NOTÍCIAS V2: ASSUNTO x DIREÇÃO x INTENSIDADE ---
# assunto: (peso, invertido). Invertido = quando cai é bom (despesa, dívida, prejuízo...)
_NEWS_SUBJ = {
    "lucro": (1.0, False), "lucros": (1.0, False), "lucra": (1.0, False), "lucram": (1.0, False),
    "resultado": (0.9, False), "resultados": (0.9, False), "ebitda": (1.0, False),
    "receita": (0.9, False), "receitas": (0.9, False), "faturamento": (0.9, False),
    "margem": (0.8, False), "margens": (0.8, False), "vendas": (0.7, False),
    "dividendo": (1.0, False), "dividendos": (1.0, False), "provento": (1.0, False),
    "proventos": (1.0, False), "jcp": (1.0, False), "payout": (0.8, False),
    "caixa": (0.7, False), "producao": (0.6, False), "alvo": (0.8, False),
    "prejuizo": (1.0, True), "prejuizos": (1.0, True), "divida": (0.9, True),
    "endividamento": (0.9, True), "alavancagem": (0.9, True), "despesas": (0.8, True),
    "custos": (0.8, True), "inadimplencia": (1.0, True), "provisoes": (0.8, True),
    "perdas": (0.9, True),
}
_NEWS_DIR = {
    "dispara": 3.0, "disparou": 3.0, "dispararam": 3.0, "salta": 3.0, "saltou": 3.0, "saltaram": 3.0,
    "salto": 3.0, "explode": 3.0, "multiplica": 3.0, "multiplicou": 3.0, "triplica": 3.0, "triplicou": 3.0,
    "dobra": 2.5, "dobrou": 2.5, "sobe": 2.0, "subiu": 2.0, "subiram": 2.0,
    "cresce": 2.0, "cresceu": 2.0, "cresceram": 2.0, "crescimento": 2.0, "aumenta": 2.0, "aumentou": 2.0,
    "aumentaram": 2.0, "aumento": 2.0, "avanca": 2.0, "avancou": 2.0, "avancaram": 2.0, "avanco": 2.0,
    "eleva": 2.0, "elevou": 2.0, "melhora": 2.0, "melhorou": 2.0, "melhoraram": 2.0, "melhoria": 2.0,
    "amplia": 2.0, "ampliou": 2.0, "expande": 2.0, "supera": 2.0, "superou": 2.0,
    "recupera": 1.5, "recuperacao": 1.5, "alta": 1.5,
    "despenca": -3.0, "despencou": -3.0, "despencaram": -3.0, "despencarem": -3.0,
    "desaba": -3.0, "desabou": -3.0, "desabaram": -3.0, "desabarem": -3.0,
    "derrete": -3.0, "derreteu": -3.0, "derreteram": -3.0, "derreterem": -3.0,
    "tomba": -3.0, "tombo": -3.0, "afunda": -3.0, "zera": -3.0, "zerou": -3.0,
    "reverte": -2.5, "reverteu": -2.5, "elimina": -2.5, "corta": -2.5, "cortou": -2.5, "cortaram": -2.5,
    "corte": -2.5, "suspende": -2.5, "suspendeu": -2.5, "suspenderam": -2.5, "cai": -2.0, "caiu": -2.0,
    "cairam": -2.0, "queda": -2.0, "recua": -2.0, "recuou": -2.0, "recuaram": -2.0, "recuo": -2.0,
    "reduz": -2.0, "reduziu": -2.0, "reducao": -2.0, "diminui": -2.0, "diminuiu": -2.0,
    "encolhe": -2.0, "encolheu": -2.0, "encolheram": -2.0, "piora": -2.0, "piorou": -2.0, "pioraram": -2.0,
    "deteriora": -2.0, "desacelera": -2.0, "desacelerou": -2.0, "desaceleracao": -2.0,
    "freia": -1.8, "freou": -1.8, "baixa": -1.5, "menor": -1.8, "menores": -1.8,
    "diminuir": -2.0, "cair": -2.0, "reduzir": -2.0, "encolher": -2.0, "despencar": -3.0, "desabar": -3.0, "cortar": -2.5,
    "subir": 2.0, "crescer": 2.0, "aumentar": 2.0, "disparar": 3.0, "saltar": 3.0,
}
_NEWS_FRASES = (
    ("passou de lucro a prejuizo", -3.0), ("passa de lucro a prejuizo", -3.0),
    ("passou de lucro para prejuizo", -3.0), ("passa de lucro para prejuizo", -3.0),
    ("de lucro a prejuizo", -3.0), ("de lucro para prejuizo", -3.0),
    ("sai de lucro para prejuizo", -3.0), ("saiu de lucro para prejuizo", -3.0),
    ("volta ao prejuizo", -2.8), ("voltou ao prejuizo", -2.8),
    ("protecao contra acoes", -2.5), ("protecao contra execucoes", -2.5), ("protecao contra credores", -2.5),
    ("suspensao de cobrancas", -2.5), ("suspensao de acoes", -2.0),
    ("reestruturacao de divida", -2.0), ("acordo com credores", -1.5),
    ("desacelera crescimento", -2.2), ("desaceleracao do crescimento", -2.2),
    ("acende alerta", -2.0), ("acendem alerta", -2.0), ("sinal de alerta", -1.6),
    ("ocorrencia em caldeira", -1.5), ("vao a hospital", -1.5), ("hospitalizados", -1.5),
    ("explosao", -2.0), ("incendio", -2.0),
    ("reenquadrar acoes", -1.5), ("reenquadramento", -1.5), ("grupamento", -1.2), ("deslistagem", -2.5),
    ("acima do esperado", 2.5), ("acima das estimativas", 2.5), ("acima das expectativas", 2.5),
    ("supera estimativas", 2.5), ("supera expectativas", 2.5), ("bate estimativas", 2.0),
    ("abaixo do esperado", -2.5), ("abaixo das estimativas", -2.5), ("abaixo das expectativas", -2.5),
    ("decepciona", -2.5), ("frustra", -2.5), ("sem prejuizo", 1.0), ("recorde", 1.5),
    ("mais que dobra", 2.4), ("mais que dobrou", 2.4),
    ("dividendos extraordinarios", 1.8), ("proventos extraordinarios", 1.8),
    ("aprova dividendos", 1.2), ("aprova proventos", 1.2), ("aprova jcp", 1.2),
    ("aprovam dividendos", 1.2), ("aprovam proventos", 1.2), ("aprovam jcp", 1.2),
    ("anuncia dividendos", 1.2), ("anuncia proventos", 1.2), ("anuncia jcp", 1.2),
    ("anunciam dividendos", 1.2), ("anunciam proventos", 1.2), ("anunciam jcp", 1.2),
    ("paga dividendos", 1.0), ("paga proventos", 1.0), ("paga jcp", 1.0),
    ("pagam dividendos", 1.0), ("pagam proventos", 1.0), ("pagam jcp", 1.0),
    ("eleva preco alvo", 1.6), ("eleva o preco alvo", 1.6), ("preco alvo elevado", 1.6), ("preco alvo sobe", 1.6),
    ("eleva recomendacao", 1.6), ("corta preco alvo", -1.8), ("corta o preco alvo", -1.8),
    ("reduz preco alvo", -1.8), ("reduz o preco alvo", -1.8), ("upgrade", 1.5),
    ("recompra", 1.0), ("cancela acoes", 1.0), ("cancelamento de acoes", 1.0),
    ("alienacao de ativos", 0.8), ("venda de participacao", 0.8),
    ("downgrade", -2.0), ("rebaixa", -2.0), ("rebaixamento", -2.0), ("multa", -1.5),
    ("investigacao", -2.0), ("investigada", -2.0), ("greve", -1.5), ("acidente", -2.0),
    ("vazamento", -2.0), ("rompimento", -2.0), ("duvidas", -1.8), ("incerteza", -1.5),
    ("pressao", -1.5), ("crise", -2.0),
    ("reforca compra", 1.2), ("recomendacao de compra", 1.0), ("potencial de alta", 0.8),
    ("rebaixa preco alvo", -1.8), ("corta previsao", -1.5),
    (" data de corte ", 0.0), (" data com ", 0.0),
    ("eleva prejuizo", -3.2), ("amplia prejuizo", -3.0), ("prejuizo maior", -2.6),
    ("prejuizo bilionario", -2.6), ("aumenta prejuizo", -3.0), ("rebaixa rating", -2.2),
    ("rebaixa nota de credito", -2.2), ("eleva rating", 1.8),
    ("resultados fracos", -2.2), ("resultado fraco", -2.2), ("balanco fraco", -2.2),
    ("balancos fracos", -2.2), ("desempenho fraco", -2.0), ("varejo fraco", -1.5),
)


def _classificar_sentimento_noticia(titulo: str, fonte: str = "", link: str = "") -> tuple[str, str, float]:
    if _eh_pagina_seo_ou_irrelevante(titulo, fonte=fonte, link=link):
        return "🚫 SEO/Ficha", "seo", 0.0

    tit_orig = (titulo or "").strip()
    tem_interrogacao = "?" in tit_orig

    # 1) Descarta sentenças em forma de pergunta/opinião, mantendo os fatos da manchete
    partes = re.split(r"(?<=\?)\s+|;\s+|\s+[-–|]\s+", tit_orig)
    fatos = [p for p in partes if p.strip() and not p.strip().endswith("?") and "vale a pena" not in _norm_txt(p)]
    if not fatos:
        return "❓ Pergunta/Opinião", "neutro", 0.0
    texto = " ".join(fatos)

    empresas = {tk[:4] for tk in re.findall(r"\b[A-Z]{4}\d{1,2}\b", texto)}
    if len(empresas) >= 3:
        return "📰 Notícia", "neutro", 0.0

    t = _norm_txt(texto)
    t_work = f" {' '.join(re.sub(r'[^a-z0-9%$]+', ' ', t).split())} "

    critico_kw = (
        "recuperacao judicial", "pedido de falencia", "falencia", "fraude",
        "calote", "default", "cvm investiga", "investigada pela cvm",
        "investigacao da cvm", "pf investiga", "mpf investiga",
        "rombo", "intervencao", "liquidacao extrajudicial", "recuperacao extrajudicial",
    )
    if any(k in t_work for k in critico_kw) and not _RJ_SAIDA.search(t_work):
        return "🚨 Risco Crítico", "critico", -7.0
    # OPA/oferta pública é evento societário de preço (não fundamento): não pontua como notícia positiva/negativa
    if re.search(r"\bopa\b|oferta publica", t_work):
        return "🏛️ Fato/Corporativo", "corporativo", 0.0
    # Resumos de pregão, rankings de altas/baixas e spam de mercado não são fatos da empresa
    if re.search(
        r"maiores (?:altas|baixas)|giro semanal|analise de fechamento|resumo da semana|"
        r"\bibovespa\b|\bibov\b|\bdolar\b|na bolsa hoje|nas acoes hoje|na abertura|"
        r"\bfii\b|\bfiis\b|fundos? imobiliarios?|\bbitcoin\b|comparacao de pares|forum",
        t_work,
    ):
        return "📰 Notícia", "neutro", 0.0

    score = 0.0

    # 1.1) Redução de capital com restituição/distribuição aos acionistas é retorno de caixa (positivo)
    if re.search(r"\breducao de capital\b", t_work) and re.search(r"\b(?:distribu|restitui|devolv|acionista|caixa cheio)\b", t_work):
        score += 1.2
        t_work = re.sub(r"\breducao\s+(?:de|do)\s+capital\b", " ", t_work)

    # 2) Frases/eventos com peso próprio
    for frase, pts in _NEWS_FRASES:
        if frase in t_work:
            score += pts
            t_work = t_work.replace(frase, " ")

    # 2.1) Evento de provento com verbo no meio da frase ou pagamento em R$ por ação
    if re.search(r"\b(?:aprova|aprovam|anuncia|anunciam|declara|declaram|distribui|distribuem|paga|pagam|vai pagar|vao pagar|pagara)\b(?:\s+\w+){0,6}?\s+(?:dividendos?|jcp|proventos|juros sobre capital)\b", t_work):
        score += 1.0
        t_work = re.sub(r"\b(?:dividendos?|jcp|proventos)\b", " ", t_work, count=1)
    elif re.search(r"\b(?:vai pagar|vao pagar|pagara|paga|pagam|distribui|distribuira)\b(?:\s+\w+){0,5}?\s+(?:r\$\s*)?\d+(?:\s+\d+)?(?:\s*(?:bi|mi|mil))?\s+por acao\b", t_work):
        score += 1.0

    # 2.2) Prejuízo declarado sem verbo de variação explícito
    if re.search(r"\b(?:registra|registrou|teve|apresenta|apresentou|fecha|fechou|tem|reporta|reportou)\s+(?:\w+\s+){0,3}prejuizo\b", t_work) and not re.search(r"\b(?:encolh|diminu|reduz|menor|recu|sem prejuizo)\b", t_work):
        score -= 2.2
        t_work = re.sub(r"\bprejuizo\b", " ", t_work, count=1)

    prej_encolhendo = bool(re.search(r"\bprejuizo\b(?:\s+\w+){0,5}\s+(?:encolh|diminu|reduz|recu)|\b(?:menor|reduz\w*|encolh\w*)\s+prejuizo\b", t_work))

    # 3) Direção (subiu/caiu) aplicada ao assunto mais próximo (invertido p/ despesa, dívida, prejuízo...)
    toks = t_work.split()
    usados: set[int] = set()
    for i, w in enumerate(toks):
        if w not in _NEWS_DIR:
            continue
        direcao = _NEWS_DIR[w]
        alvo = None
        for dist in range(1, 5):
            for j in (i + dist, i - dist):
                if 0 <= j < len(toks) and j not in usados and toks[j] in _NEWS_SUBJ:
                    alvo = j
                    break
            if alvo is not None:
                break
        fator_prox = 1.0
        if alvo is None:
            livres = [j for j, tk in enumerate(toks) if j not in usados and tk in _NEWS_SUBJ]
            if livres:
                alvo = min(livres, key=lambda j: abs(j - i))
                fator_prox = 0.8
        if alvo is not None:
            peso, inv = _NEWS_SUBJ[toks[alvo]]
            usados.add(alvo)
        else:
            peso, inv, fator_prox = 0.25, False, 1.0
        score += direcao * peso * fator_prox * (-1.0 if inv else 1.0)

    if abs(score) < 0.05 and re.search(r"\b(?:registra|registrou|teve|apresenta|apresentou|fecha|fechou|tem|reporta|reportou|lucra|lucrou)\s+(?:\w+\s+){0,3}lucro\b", t_work) and not re.search(r"\b(?:abaixo|frustra|decepciona|queda|cai|caiu|recua|recuou|menor|prejuizo)\b", t_work):
        score += 1.0

    if prej_encolhendo and score > 0.8:
        score = 0.8

    if abs(score) < 0.05:
        corp_kw = (
            "privatiz", "leilao", "fusao", "aquisicao", " compra ", " venda ",
            "fato relevante", "estatiz", "governo", "desestatiz", "bonificacao",
        )
        if any(k in t_work for k in corp_kw):
            return "🏛️ Fato/Corporativo", "corporativo", 0.0
        return "📰 Notícia", "neutro", 0.0

    # 4) Intensidade pelo percentual citado
    pcts = []
    for m in re.findall(r"(\d+(?:[.,]\d+)?)\s*%", t):
        try:
            pcts.append(float(m.replace(",", ".")))
        except ValueError:
            pass
    pct_max = max(pcts) if pcts else 0.0
    score *= 1.5 if pct_max >= 30.0 else (1.25 if pct_max >= 15.0 else (1.1 if pct_max >= 8.0 else 1.0))

    # 5) Ajustes de contexto: múltiplas empresas, especulação, efeito contábil/ajustado e perguntas
    if len(empresas) == 2:
        score *= 0.8
    if tem_interrogacao:
        score *= 0.6
    if re.search(r"\b(?:pode|podem|poderia|poderiam|devera|deverao)\b", t_work):
        score *= 0.6
    if re.search(r"efeito contabil|nao recorrente|sem efeito caixa|impacto tributario|poluido|ganho extraordinario", t_work):
        score *= 0.5
    if score < 0.0 and re.search(r"(?:resultado|lucro)\s+ajustado\s+(?:segue|fica|permanece)?\s*positivo|mantem lucro ajustado", t_work):
        score *= 0.45
    if re.search(r"\b(?:ligeiramente|levemente)\b", t_work):
        score *= 0.5

    s_final = round(6.0 * math.tanh(score / 6.0), 1)
    a = abs(s_final)
    if a < 0.7:
        return "📰 Notícia", "neutro", 0.0
    if s_final > 0:
        if a >= 3.5:
            return "🟢🟢 Muito Positivo", "positivo", s_final
        if a >= 1.8:
            return "🟢 Positivo", "positivo", s_final
        return "🟢 Levemente Positivo", "positivo", s_final
    if a >= 3.5:
        return "🔴🔴 Muito Negativo", "negativo", s_final
    if a >= 1.8:
        return "🔴 Negativo", "negativo", s_final
    return "🟠 Levemente Negativo", "negativo", s_final

def analisar_sentimento_noticias(itens: list[dict], agora_ts: float | None = None) -> dict:
    if not itens:
        return {
            "news_score": 0.0,
            "news_resumo": "⚪ Neutro",
            "qtd_30d": 0,
            "qtd_7d": 0,
            "tem_rj": False,
            "top_noticia_neg": None,
            "top_noticia_pos": None,
        }

    agora = agora_ts if agora_ts is not None else time.time()
    limite_30d = agora - (30 * 86400)
    limite_7d = agora - (7 * 86400)

    # Lista de eventos: [ts_mais_antigo, set_tokens, set_nums, best_pts_abs_signed, fator_trim_usado]
    eventos_vistos: list[list] = []
    _stop_ev = {
        "para", "como", "sobre", "apos", "mais", "acao", "acoes", "trimestre",
        "bilhoes", "bilhao", "milhoes", "milhao", "reais", "lucro", "prejuizo",
        "dividendos", "dividendo", "proventos", "empresa", "companhia", "mercado",
        "hoje", "veja", "confira", "detalhes", "terceiro", "segundo", "primeiro", "quarto",
    }
    qtd_30d = 0
    qtd_7d = 0
    cnt_critico = 0
    cnt_neg = 0
    cnt_pos = 0
    tem_rj = False
    tem_prej_ou_frustra = False
    tem_provento = False
    tem_balanco_pos = False

    top_neg = None
    best_neg_key = (-1.0, 0.0)
    top_pos = None
    best_pos_key = (-1.0, 0.0)

    # Ordena do mais antigo para o mais recente para que a data original do evento defina a janela de 7d
    itens_30d_ord = sorted(
        [it for it in itens if float(it.get("ts") or 0.0) >= limite_30d],
        key=lambda x: float(x.get("ts") or 0.0),
    )

    for it in itens_30d_ord:
        ts = float(it.get("ts") or 0.0)
        if ts <= 0.0 or ts < limite_30d:
            continue

        titulo = it.get("titulo") or ""
        fonte = it.get("fonte", "")
        link = it.get("link", "")
        if _eh_pagina_seo_ou_irrelevante(titulo, fonte=fonte, link=link):
            continue

        fator_trim = _fator_idade_trimestre_noticia(titulo, agora_ts=agora)
        if fator_trim <= 0.0:
            continue

        qtd_30d += 1
        peso_tempo = (2.0 if ts >= limite_7d else 1.0) * fator_trim
        if ts >= limite_7d:
            qtd_7d += 1

        t_norm = _norm_txt(titulo)
        _, cat, saldo_manchete = _classificar_sentimento_noticia(titulo, fonte=fonte, link=link)
        pts = float(saldo_manchete)

        impacto = abs(pts) * peso_tempo
        if abs(pts) > 0.0:
            toks_ev = {
                w for w in re.findall(r"[a-z]{4,}|[1-4]t2\d", t_norm)
                if w not in _stop_ev and not re.match(r"^[a-z]{4}\d", w)
            }
            nums_ev = {n for n in re.findall(r"\d+(?:[.,]\d+)?%?", t_norm) if len(n) >= 3 or "%" in n}
            mesmo_ev = False
            for ev in eventos_vistos:
                ts_ev, set_ev, set_nm, best_pts_ev, f_tr_ev = ev
                if abs(ts - ts_ev) <= 1814400.0 and ((pts > 0) == (best_pts_ev > 0)):
                    uniao_t = len(toks_ev | set_ev)
                    jacc_t = (len(toks_ev & set_ev) / uniao_t) if uniao_t > 0 else 0.0
                    if (
                        len(toks_ev & set_ev) >= 2
                        or jacc_t >= 0.30
                        or bool(nums_ev & set_nm)
                    ):
                        mesmo_ev = True
                        ev[0] = min(ts_ev, ts)
                        ev[1] = set_ev | toks_ev
                        ev[2] = set_nm | nums_ev
                        if abs(pts) > abs(best_pts_ev):
                            ev[3] = pts
                            ev[4] = max(f_tr_ev, fator_trim)
                        break
            if not mesmo_ev:
                eventos_vistos.append([ts, toks_ev, nums_ev, pts, fator_trim])
        if _titulo_sinaliza_rj(t_norm):
            tem_rj = True
        if cat in ("critico", "negativo") and saldo_manchete < 0.0:
            cand_n = (impacto, ts)
            if cand_n > best_neg_key:
                best_neg_key = cand_n
                top_neg = {
                    "titulo": titulo,
                    "fonte": fonte,
                    "data_str": it.get("data_str", ""),
                    "link": link,
                }
        if cat == "critico":
            cnt_critico += 1
        elif cat == "negativo" and saldo_manchete < 0.0:
            cnt_neg += 1
            if any(k in t_norm for k in ("prejuizo", "reverte lucro", "frustra", "queda de receita", "queda na receita", "corta dividendo", "corte de dividendo")):
                tem_prej_ou_frustra = True
        elif cat == "positivo" and saldo_manchete > 0.0:
            cnt_pos += 1
            cand_p = (impacto, ts)
            if cand_p > best_pos_key:
                best_pos_key = cand_p
                top_pos = {
                    "titulo": titulo,
                    "fonte": fonte,
                    "data_str": it.get("data_str", ""),
                    "link": link,
                }
            if any(k in t_norm for k in ("dividendo", "jcp", "juros sobre capital", "provento")):
                tem_provento = True
            if any(k in t_norm for k in ("lucro", "resultado", "supera", "recorde", "reverte prejuizo")):
                tem_balanco_pos = True

    contribs_news = [
        ev_pts * (2.0 if ev_ts >= limite_7d else 1.0) * ev_ft
        for ev_ts, _, _, ev_pts, ev_ft in eventos_vistos
    ]
    pos_c = sorted([c for c in contribs_news if c > 0.0], reverse=True)
    neg_c = sorted([-c for c in contribs_news if c < 0.0], reverse=True)
    soma_pts = sum(c * (0.7 ** i) for i, c in enumerate(pos_c)) - sum(c * (0.7 ** i) for i, c in enumerate(neg_c))
    n_ev = len(contribs_news)
    soma_shrunk = soma_pts * (n_ev / (n_ev + 1.5)) if n_ev > 0 else 0.0
    news_score = round(10.0 * math.tanh(soma_shrunk / 10.0), 1)

    if tem_rj:
        news_resumo = "🚨 Risco Crítico / RJ"
    elif cnt_critico > 0:
        news_resumo = "🔴 Alerta em Notícias"
    elif news_score <= -2.0 or (cnt_neg > cnt_pos and news_score <= -1.0):
        news_resumo = "🔴 Prejuízo / Corte Recente" if tem_prej_ou_frustra else "🔴 Notícias Negativas"
    elif news_score >= 2.0 or (cnt_pos > cnt_neg and news_score >= 1.0):
        news_resumo = "🟢 Balanço / Proventos" if (tem_provento or tem_balanco_pos) else "🟢 Positivo"
    else:
        news_resumo = "⚪ Neutro"

    return {
        "news_score": news_score,
        "news_resumo": news_resumo,
        "qtd_30d": qtd_30d,
        "qtd_7d": qtd_7d,
        "tem_rj": tem_rj,
        "top_noticia_neg": top_neg,
        "top_noticia_pos": top_pos,
    }

TTL_FALHA_NOTICIAS = 900


class _NoticiasIndisponiveis(list):
    """Lista vazia que indica falha na consulta (diferente de 'não há notícias')."""

    falhou = True


def _guardar_noticias(ticker: str, itens: list):
    falhou = getattr(itens, "falhou", False)
    _CACHE_NEWS.set(ticker, itens, ttl=TTL_FALHA_NOTICIAS if falhou else None)
    if not falhou:
        agora = time.time()
        meta = _ESTADO["news_meta"]
        with meta["lock"]:
            meta["ts_por_ticker"][ticker] = agora
            meta["ultima_atualizacao"] = agora


def _forcar_atualizacao_noticias(tickers: list[str] | None = None):
    prev_job = st.session_state.pop("_bg_job", None)
    if prev_job is not None:
        prev_job.stop()
    meta = _ESTADO["news_meta"]
    if tickers:
        _CACHE_NEWS.delete_keys(tickers)
        with meta["lock"]:
            for tk_del in tickers:
                meta["ts_por_ticker"].pop(tk_del, None)
    else:
        _CACHE_NEWS.clear()
        with meta["lock"]:
            meta["ts_por_ticker"].clear()
    st.session_state["bg_estado"] = "running"
    st.session_state.pop("bg_paused_sig", None)
    st.session_state.pop("_bg_applied_job_id", None)
    st.session_state["bg_aviso_parado_oculto"] = False
    st.session_state["news_pausado"] = False
    st.session_state["news_parado"] = False
    st.session_state["news_aviso_parado_oculto"] = False


def _obter_ts_ultima_atualizacao_noticias(tickers: list[str] | None = None) -> float | None:
    meta = _ESTADO["news_meta"]
    with meta["lock"]:
        if tickers:
            ts_vals = [
                meta["ts_por_ticker"][t]
                for t in tickers
                if t in meta["ts_por_ticker"] and _CACHE_NEWS.get(t) is not _CACHE_MISS
            ]
            if ts_vals:
                return max(ts_vals)
        return meta.get("ultima_atualizacao")


def _fmt_status_noticias(tickers: list[str] | None = None, compacto: bool = False) -> str:
    ts_ult = _obter_ts_ultima_atualizacao_noticias(tickers)
    if ts_ult is None:
        return (
            "🕒 Última atualiz. notícias: ainda não realizada."
            if compacto
            else "🕒 **Última atualização das notícias:** ainda não realizada nesta sessão."
        )
    dt_brt = datetime.fromtimestamp(ts_ult, tz=BRT)
    dt_str = dt_brt.strftime("%d/%m/%Y às %H:%M:%S")
    dt_curto = dt_brt.strftime("%d/%m %H:%M")
    idade_seg = max(0.0, time.time() - ts_ult)
    idade_min = max(0, int(idade_seg // 60))
    h_id, m_id = divmod(idade_min, 60)
    idade_txt = f"{h_id}h {m_id:02d}min" if h_id else f"{m_id}min"
    if idade_seg < TTL_NOTICIAS:
        if compacto:
            return f"🕒 Notícias: {dt_curto} (há {idade_txt} · < 3h)"
        return f"🕒 **Última atualização das notícias:** {dt_str} BRT (há **{idade_txt}** — menos de 3 horas atrás)."
    if compacto:
        return f"🕒 Notícias: {dt_curto} (há {idade_txt} · +3h)"
    return f"🕒 **Última atualização das notícias:** {dt_str} BRT (há **{idade_txt}** — mais de 3 horas atrás)."


MAX_NOTICIAS_ATIVO = 30


def _selecionar_noticias(itens: list[dict], limite: int, agora_ts: float | None = None) -> list[dict]:
    """Manchetes com fato pontuável têm prioridade; as demais completam por data.
    Sem isso, em ações muito noticiadas o balanço do mês some atrás de manchetes de pregão dos últimos dias."""
    # O Google News nem sempre respeita o "when:30d": a janela é conferida aqui, antes da prioridade por pontuação
    limite_30d = (agora_ts if agora_ts is not None else time.time()) - 30 * 86400
    ordem = sorted(
        itens,
        key=lambda x: (
            float(x.get("ts") or 0.0) >= limite_30d,
            abs(float(x.get("sentimento_pts") or 0.0)) > 0.0 or x.get("sentimento_cat") == "critico",
            float(x.get("ts") or 0.0),
        ),
        reverse=True,
    )[:limite]
    return sorted(ordem, key=lambda x: float(x.get("ts") or 0.0), reverse=True)


def _fetch_noticias_worker(ticker: str, cancel_ev: threading.Event | None = None, agora_ts: float | None = None):
    houve_resposta = False
    agora = agora_ts if agora_ts is not None else time.time()
    coletadas: dict[str, dict] = {}
    rz_set, al_set, q_nome = _obter_identidade_empresa_noticias(ticker)
    q_extra = f'intitle:"{q_nome}" when:30d' if q_nome else f'intitle:"{ticker}" ações when:30d'
    consultas = (
        f'intitle:"{ticker}" when:30d',
        f'"{ticker}" (lucro OR prejuízo OR resultado OR dividendos OR dívida OR JCP) when:30d',
        q_extra,
    )
    for i_q, q_str in enumerate(consultas):
        # A terceira consulta busca pelo nome da empresa quando as duas primeiras trazem poucas manchetes relevantes
        if i_q == 2 and len(coletadas) >= 8:
            break
        if cancel_ev is not None and cancel_ev.is_set():
            return None
        try:
            url = "https://news.google.com/rss/search"
            params = {"q": q_str, "hl": "pt-BR", "gl": "BR", "ceid": "BR:pt-419"}
            conteudo = None
            for tentativa in range(3):
                with requests.get(url, params=params, headers=HEADERS, timeout=6) as resp:
                    if resp.status_code in (429, 503) and tentativa < 2:
                        espera = 2.0 * (tentativa + 1)
                    else:
                        resp.raise_for_status()
                        conteudo = resp.content
                        break
                if cancel_ev is not None:
                    if cancel_ev.wait(espera):
                        return None
                else:
                    time.sleep(espera)
            root = ET.fromstring(conteudo)
            houve_resposta = True
            if cancel_ev is not None and cancel_ev.is_set():
                root.clear()
                return None
            itens = []
            for item in root.findall("./channel/item"):
                titulo = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                fonte_el = item.find("source")
                fonte = (fonte_el.text or "").strip() if fonte_el is not None else ""
                if fonte and titulo.endswith(f" - {fonte}"):
                    titulo = titulo[: -len(f" - {fonte}")].strip()
                if (
                    not titulo
                    or not link
                    or _eh_pagina_seo_ou_irrelevante(titulo, fonte=fonte, link=link)
                    or not _titulo_pertence_empresa(titulo, rz_set, al_set)
                ):
                    continue
                dt_obj = None
                dt_str = ""
                if pub:
                    try:
                        dt_obj = parsedate_to_datetime(pub)
                        dt_str = dt_obj.astimezone(BRT).strftime("%d/%m/%Y %H:%M")
                    except Exception:
                        dt_str = pub
                tag, cat, pts_s = _classificar_sentimento_noticia(titulo, fonte=fonte, link=link)
                fator_trim = _fator_idade_trimestre_noticia(titulo, agora_ts=agora)
                if fator_trim <= 0.0:
                    tag = "⏳ Trimestre Antigo"
                    pts_s = 0.0
                itens.append({
                    "titulo": titulo, "link": link, "fonte": fonte,
                    "data_str": dt_str, "tag": tag,
                    "sentimento_cat": cat, "sentimento_pts": pts_s,
                    "saldo_manchete": pts_s,
                    "ts": dt_obj.timestamp() if dt_obj else 0.0,
                })
            root.clear()
            for it_n in itens:
                coletadas.setdefault(_norm_txt(it_n["titulo"]), it_n)
        except Exception:
            continue
    if cancel_ev is not None and cancel_ev.is_set():
        return None
    if coletadas:
        return ticker, _selecionar_noticias(list(coletadas.values()), MAX_NOTICIAS_ATIVO, agora)
    return ticker, [] if houve_resposta else _NoticiasIndisponiveis()


def buscar_noticias_lote(tickers_tuple: tuple[str, ...], _v: int = 3, on_step=None) -> dict[str, list[dict]]:
    if not tickers_tuple:
        return {}
    _garantir_indice_empresas_noticias()
    agora_ts = time.time()

    out: dict[str, list[dict]] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for tk in tickers_tuple:
        if tk in vistos:
            continue
        vistos.add(tk)
        cached = _CACHE_NEWS.get(tk)
        if cached is not _CACHE_MISS:
            out[tk] = cached
        else:
            faltantes.append(tk)

    if faltantes:
        def _one(ticker: str, cancel_ev: threading.Event | None = None):
            return _fetch_noticias_worker(ticker, cancel_ev=cancel_ev, agora_ts=agora_ts)

        def _on_item_nw(res):
            t, itens_r = res
            _guardar_noticias(t, itens_r)
            out[t] = itens_r
            if on_step:
                on_step()

        _executar_lote_cancelavel(faltantes, _one, max_workers=4, on_item=_on_item_nw)
        gc.collect()
    return out


_STOP_EMP_NEWS = {
    "brasil", "brasileiro", "brasileira", "brasileiros", "brasileiras",
    "companhia", "cia", "empresa", "empresas", "participacoes", "participacao",
    "holding", "holdings", "servicos", "servico", "comercio", "comercial",
    "industria", "industrial", "industriais", "energia", "eletrica", "eletrico",
    "eletricas", "energetica", "energetico", "transmissao", "transmissora",
    "geracao", "distribuicao", "saneamento", "agua", "petroleo", "gas",
    "banco", "bancos", "seguros", "seguro", "seguridade", "previdencia",
    "capital", "credito", "financeira", "financeiro", "financeiros",
    "gestao", "empreendimentos", "imobiliarios", "imobiliario", "imobiliaria",
    "construcao", "incorporadora", "mineracao", "siderurgia", "metalurgia",
    "alimentos", "bebidas", "logistica", "transporte", "transportes",
    "tecnologia", "investimentos", "investimento", "grupo", "nacional",
    "internacional", "global", "sul", "norte", "leste", "oeste", "centro",
    "minas", "gerais", "paulo", "rio", "catarina", "parana", "brasilia",
    "estado", "estadual", "federal", "novo", "nova", "grande", "rede", "redes",
    "sistema", "sistemas", "solucoes", "saude", "educacao", "varejo",
    "america", "latina", "central", "unidos", "estados", "para", "sobre",
    "alianca", "porto", "azul", "gol", "lojas", "vale",
}

_ALIASES_EMP_EXTRA: dict[str, set[str]] = {
    "PETR": {"petrobras"},
    "CMIG": {"cemig"},
    "ISAE": {"isa energia", "cteep", "trpl"},
    "TAEE": {"taesa"},
    "SANB": {"santander"},
    "EGIE": {"engie", "tractebel"},
    "SAPR": {"sanepar"},
    "CSMG": {"copasa"},
    "BBAS": {"banco do brasil"},
    "ITUB": {"itau", "itau unibanco"},
    "ITSA": {"itausa"},
    "BBDC": {"bradesco"},
    "ELET": {"eletrobras", "axia"},
    "AXIA": {"axia", "eletrobras"},
    "SBSP": {"sabesp"},
    "CPLE": {"copel"},
    "CPFE": {"cpfl"},
    "EQTL": {"equatorial"},
    "ENEV": {"eneva"},
    "KLBN": {"klabin"},
    "SUZB": {"suzano"},
    "GGBR": {"gerdau"},
    "CSNA": {"csn", "siderurgica nacional"},
    "EMBR": {"embraer"},
    "WEGE": {"weg"},
    "RENT": {"localiza"},
    "RADL": {"raia drogasil", "rd saude"},
    "HAPV": {"hapvida"},
    "ABEV": {"ambev"},
    "JBSS": {"jbs"},
    "BRFS": {"brf"},
    "PRIO": {"prio", "petrorio"},
    "BRAV": {"brava", "brava energia"},
    "RECV": {"petroreconcavo"},
    "UGPA": {"ultrapar", "ipiranga"},
    "VBBR": {"vibra"},
    "CSAN": {"cosan"},
    "RAIL": {"rumo"},
    "CCRO": {"ccr", "motiva"},
    "MOTV": {"motiva", "ccr"},
    "BPAC": {"btg", "btg pactual"},
    "BRSR": {"banrisul"},
    "PSSA": {"porto seguro"},
    "BBSE": {"bb seguridade"},
    "CXSE": {"caixa seguridade"},
    "IRBR": {"irb", "irb brasil"},
    "TOTS": {"totvs"},
    "VIVT": {"vivo", "telefonica"},
    "TIMS": {"tim brasil"},
    "RDOR": {"rede dor"},
    "FLRY": {"fleury"},
    "CYRE": {"cyrela"},
    "EZTC": {"eztec"},
    "MRVE": {"mrv"},
    "DIRR": {"direcional"},
    "CURY": {"cury"},
    "MULT": {"multiplan"},
    "ALOS": {"allos"},
    "IGTI": {"iguatemi"},
    "MGLU": {"magalu", "magazine luiza"},
    "LREN": {"renner", "lojas renner"},
    "B3SA": {"b3"},
    "AZUL": {"azul linhas aereas"},
    "GOLL": {"gol linhas aereas"},
    "VALE": {"vale s.a", "mineradora vale"},
}


def _extrair_aliases_nome(nome: str) -> set[str]:
    out: set[str] = set()
    if not nome:
        return out
    for parte in re.split(r"\s+[-–/()]\s+|\s*\(\s*|\s*\)\s*", nome):
        p_norm = _norm_txt(" ".join(parte.split()))
        if not p_norm:
            continue
        pals = [w for w in re.findall(r"[a-z0-9]+", p_norm) if len(w) >= 2]
        if len(pals) >= 2:
            frase = " ".join(pals)
            if len(frase) >= 7:
                out.add(frase)
        for w in re.findall(r"[a-z]{4,}", p_norm):
            if w not in _STOP_EMP_NEWS:
                out.add(w)
    return out


def _garantir_indice_empresas_noticias() -> dict:
    idx_salvo = _ESTADO.get("news_emp_idx")
    if idx_salvo:
        return idx_salvo
    try:
        mapa_tk_cnpj, _ = carregar_mapa_cvm_tickers()
    except Exception:
        mapa_tk_cnpj = {}
    try:
        mapa_nomes_cvm = carregar_nomes_cvm_tickers()
    except Exception:
        mapa_nomes_cvm = {}
    try:
        mapa_pares_cvm = carregar_pares_nomes_cvm_cnpj()
    except Exception:
        mapa_pares_cvm = {}

    raizes_emp: dict[str, set[str]] = {}
    aliases_emp: dict[str, set[str]] = {}
    for tk, cnpj in mapa_tk_cnpj.items():
        emp_k = cnpj or tk[:4]
        rz = tk[:4].upper()
        raizes_emp.setdefault(emp_k, set()).add(rz)
        al = aliases_emp.setdefault(emp_k, set())
        al.update(_ALIASES_EMP_EXTRA.get(rz, set()))
        if rz == "ISAE":
            raizes_emp[emp_k].add("TRPL")
        if cnpj in mapa_pares_cvm:
            soc_c, com_c = mapa_pares_cvm[cnpj]
            al.update(_extrair_aliases_nome(soc_c))
            al.update(_extrair_aliases_nome(com_c))
        if tk in mapa_nomes_cvm:
            al.update(_extrair_aliases_nome(mapa_nomes_cvm[tk]))

    idx_novo = {"mapa_tk_cnpj": mapa_tk_cnpj, "raizes_emp": raizes_emp, "aliases_emp": aliases_emp}
    if mapa_tk_cnpj:
        _ESTADO["news_emp_idx"] = idx_novo
    return idx_novo


def _obter_identidade_empresa_noticias(ticker: str) -> tuple[set[str], set[str], str]:
    tk_up = str(ticker or "").strip().upper()
    rz = tk_up[:4]
    idx = _ESTADO.get("news_emp_idx") or {}
    mapa_tk_cnpj = idx.get("mapa_tk_cnpj", {})
    emp_k = mapa_tk_cnpj.get(tk_up) or rz
    rz_set = set(idx.get("raizes_emp", {}).get(emp_k, set()))
    rz_set.add(rz)
    if rz == "ISAE":
        rz_set.add("TRPL")
    al_set = set(idx.get("aliases_emp", {}).get(emp_k, set()))
    al_set.update(_ALIASES_EMP_EXTRA.get(rz, set()))

    q_nome = ""
    cands_q = sorted((a for a in al_set if len(a) >= 4), key=lambda x: (len(x.split()), len(x)))
    if cands_q:
        q_nome = cands_q[0]
    return rz_set, al_set, q_nome


def _titulo_pertence_empresa(titulo: str, rz_set: set[str], al_set: set[str]) -> bool:
    tit_orig = (titulo or "").strip()
    if not tit_orig:
        return False
    tit_up = tit_orig.upper()
    tks_no_tit = {m[:4] for m in re.findall(r"\b[A-Z]{4}\d{1,2}\b", tit_up)}
    if tks_no_tit & rz_set:
        return True
    tit_k = _norm_txt(tit_orig)
    tit_k_limpo = re.sub(r"\bvale\s+a\s+pena\b|\bao\s+vivo\b", " ", tit_k)
    if any(re.search(rf"\b{re.escape(al)}\b", tit_k_limpo) for al in al_set):
        return True
    if "VALE" in rz_set and re.search(r"\bVale\b(?!\s+a\s+pena)", tit_orig):
        return True
    if "BBAS" in rz_set and re.search(r"\bBB\b", tit_orig):
        return True
    if "TIMS" in rz_set and re.search(r"\bTIM\b", tit_orig):
        return True
    return False


def _ler_noticias_cache_lote(tickers_tuple: tuple[str, ...]) -> dict[str, list[dict]]:
    _garantir_indice_empresas_noticias()
    out: dict[str, list[dict]] = {}
    for tk in dict.fromkeys(tickers_tuple):
        cached = _CACHE_NEWS.get(tk)
        if cached is not _CACHE_MISS:
            if getattr(cached, "falhou", False):
                out[tk] = cached
            else:
                rz_set, al_set, _ = _obter_identidade_empresa_noticias(tk)
                out[tk] = [it for it in cached if _titulo_pertence_empresa(it.get("titulo", ""), rz_set, al_set)]
    return out


def _ler_sentimento_noticias_cache_lote(tickers_tuple: tuple[str, ...]) -> dict[str, dict]:
    noticias_lote = _ler_noticias_cache_lote(tickers_tuple)
    if not noticias_lote:
        return {}
    agora_ts = time.time()
    idx_emp = _garantir_indice_empresas_noticias()
    mapa_tk_cnpj = idx_emp.get("mapa_tk_cnpj", {})

    por_empresa: dict[str, list[dict]] = {}
    raizes_emp: dict[str, set[str]] = {}
    aliases_emp: dict[str, set[str]] = {}
    falhou_emp: dict[str, bool] = {}
    ok_emp: dict[str, bool] = {}
    for tk, itens in noticias_lote.items():
        emp_k = mapa_tk_cnpj.get(tk) or tk[:4]
        rz_tk, al_tk, _ = _obter_identidade_empresa_noticias(tk)
        raizes_emp.setdefault(emp_k, set()).update(rz_tk)
        aliases_emp.setdefault(emp_k, set()).update(al_tk)
        if getattr(itens, "falhou", False):
            falhou_emp[emp_k] = True
            continue
        ok_emp[emp_k] = True
        por_empresa.setdefault(emp_k, []).extend(itens)

    analise_emp: dict[str, tuple[dict, list[dict]]] = {}
    for emp_k in set(por_empresa.keys()) | set(falhou_emp.keys()):
        brutos = por_empresa.get(emp_k, [])
        rz_set = raizes_emp.get(emp_k, set())
        al_set = aliases_emp.get(emp_k, set())
        vistos_tit: dict[str, dict] = {}
        for it in sorted(brutos, key=lambda x: float(x.get("ts") or 0.0), reverse=True):
            tit_orig = it.get("titulo") or ""
            tit_k = _norm_txt(tit_orig)
            if not tit_k or tit_k in vistos_tit:
                continue
            if not _titulo_pertence_empresa(tit_orig, rz_set, al_set):
                continue
            tag_n, cat_n, pts_n = _classificar_sentimento_noticia(
                tit_orig, fonte=it.get("fonte", ""), link=it.get("link", "")
            )
            if _fator_idade_trimestre_noticia(tit_orig, agora_ts=agora_ts) <= 0.0:
                tag_n = "⏳ Trimestre Antigo"
                pts_n = 0.0
            vistos_tit[tit_k] = {
                **it,
                "tag": tag_n,
                "sentimento_cat": cat_n,
                "sentimento_pts": pts_n,
                "saldo_manchete": pts_n,
            }
        itens_emp = _selecionar_noticias(list(vistos_tit.values()), MAX_NOTICIAS_ATIVO, agora_ts)
        analise = analisar_sentimento_noticias(itens_emp, agora_ts=agora_ts)
        if not ok_emp.get(emp_k) and falhou_emp.get(emp_k):
            analise = {**analise, "news_resumo": "⚠️ Notícias indisponíveis", "indisponivel": True}
        analise_emp[emp_k] = (analise, itens_emp)

    out: dict[str, dict] = {}
    for tk in noticias_lote:
        emp_k = mapa_tk_cnpj.get(tk) or tk[:4]
        analise, itens_emp = analise_emp[emp_k]
        out[tk] = {**analise, "noticias": itens_emp}
    return out


def buscar_sentimento_noticias_lote(tickers_tuple: tuple[str, ...], on_step=None) -> dict[str, dict]:
    noticias_lote = buscar_noticias_lote(tickers_tuple, on_step=on_step)
    agora_ts = time.time()
    out: dict[str, dict] = {}
    for tk in tickers_tuple:
        itens = noticias_lote.get(tk, [])
        analise = analisar_sentimento_noticias(itens, agora_ts=agora_ts)
        out[tk] = {**analise, "noticias": itens}
    return out


# --- DADOS B3 (FUNDAMENTUS, CVM & YAHOO) ---
@st.cache_data(ttl=86400, show_spinner=False, max_entries=2)
def carregar_setores_fundamentus() -> dict[str, str]:
    url = "https://www.fundamentus.com.br/buscaavancada.php"
    soup = None
    try:
        with requests.get(url, headers=HEADERS, timeout=15) as resp:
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
    cliente = session or requests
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
        with requests.get(url, headers=HEADERS, timeout=15) as resp:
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


def _extrair_eventos_proventos_soup(soup) -> list[tuple[date | None, float, str]]:
    tabela_alvo = None
    cols_idx: dict[str, int] = {}
    for tbl in soup.find_all("table"):
        ths = [_norm_txt(th.get_text(" ", strip=True)) for th in tbl.find_all("th")]
        if any("tipo" in h for h in ths) and any("valor" in h for h in ths) and any("data" in h for h in ths):
            tabela_alvo = tbl
            for idx_h, h_txt in enumerate(ths):
                if h_txt in ("data", "data com", "data-com") or ("data" in h_txt and "pagamento" not in h_txt):
                    cols_idx.setdefault("data", idx_h)
                elif "valor" in h_txt:
                    cols_idx.setdefault("valor", idx_h)
                elif "tipo" in h_txt:
                    cols_idx.setdefault("tipo", idx_h)
                elif "por quantas" in h_txt or "acoes" in h_txt:
                    cols_idx.setdefault("por", idx_h)
            break

    if tabela_alvo is None or not {"data", "valor", "tipo"}.issubset(cols_idx.keys()):
        return []

    eventos: list[tuple[date | None, float, str]] = []
    tbody = tabela_alvo.find("tbody") or tabela_alvo
    for tr in tbody.find_all("tr"):
        tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(tds) <= max(cols_idx.values()):
            continue
        tipo_norm = _norm_txt(tds[cols_idx["tipo"]])
        if any(k in tipo_norm for k in ("rest", "bonific", "desdobr", "grup")):
            continue
        eh_jcp = any(k in tipo_norm for k in ("jcp", "jscp", "jrs", "jur", "juro"))
        eh_div = any(k in tipo_norm for k in ("dividendo", "rendimento"))
        if not (eh_jcp or eh_div):
            continue
        val_num = _parse_i10_num(tds[cols_idx["valor"]])
        if val_num is None or val_num <= 0.0:
            continue
        por_num = parse_br_num(tds[cols_idx["por"]]) if "por" in cols_idx else 1.0
        if por_num and por_num > 0.0:
            val_num = val_num / por_num
        dt_ev = None
        dt_txt = tds[cols_idx["data"]].strip()
        for fmt_dt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                dt_ev = datetime.strptime(dt_txt[:10], fmt_dt).date()
                break
            except Exception:
                pass
        eventos.append((dt_ev, float(val_num), "jcp" if eh_jcp else "div"))
    return eventos


def buscar_proporcao_jcp_ativo(ticker: str) -> dict:
    """Retorna a proporção recente de JCP vs Dividendos via Fundamentus (com fallback Investidor10)."""
    tk_up = str(ticker or "").strip().upper()
    if not tk_up:
        return {"frac_jcp": 0.0, "frac_div": 1.0, "tem_dados": False, "fonte": "", "n_eventos": 0}

    cache_k = ("jcp_ratio_v2", tk_up)
    cached = _CACHE_DIVS_AT.get(cache_k)
    if cached is not _CACHE_MISS:
        return cached

    eventos: list[tuple[date | None, float, str]] = []
    fonte_ok = ""

    # 1) Fonte principal: Fundamentus proventos.php
    soup = None
    try:
        url = f"https://www.fundamentus.com.br/proventos.php?papel={tk_up}&tipo=2"
        hdrs_f = {**HEADERS, "Referer": f"https://www.fundamentus.com.br/detalhes.php?papel={tk_up}"}
        with requests.get(url, headers=hdrs_f, timeout=8) as resp:
            if resp.status_code == 200:
                if not resp.encoding or resp.encoding.lower() in ("ascii", "utf-8"):
                    resp.encoding = "ISO-8859-1"
                soup = BeautifulSoup(resp.text, "lxml")
                eventos = _extrair_eventos_proventos_soup(soup)
                if eventos:
                    fonte_ok = "Fundamentus"
    except Exception:
        pass
    finally:
        if soup is not None:
            soup.decompose()

    # 2) Fallback: tabela de proventos no Investidor10
    if not eventos:
        soup_i10 = None
        try:
            url_i10 = f"https://investidor10.com.br/acoes/{tk_up.lower()}/"
            hdrs_i10 = {
                **HEADERS,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
                "Referer": "https://investidor10.com.br/",
            }
            with requests.get(url_i10, headers=hdrs_i10, timeout=8) as r_i10:
                if r_i10.status_code == 200 and "cf-browser-verification" not in r_i10.text[:1500]:
                    soup_i10 = BeautifulSoup(r_i10.text, "lxml")
                    eventos = _extrair_eventos_proventos_soup(soup_i10)
                    if eventos:
                        fonte_ok = "Investidor10"
        except Exception:
            pass
        finally:
            if soup_i10 is not None:
                soup_i10.decompose()

    if not eventos:
        res_fail = {"frac_jcp": 0.0, "frac_div": 1.0, "tem_dados": False, "fonte": "", "n_eventos": 0}
        _CACHE_DIVS_AT.set(cache_k, res_fail, ttl=120)
        return res_fail

    hoje_d = datetime.now(BRT).date()
    corte_400d = hoje_d - timedelta(days=400)
    corte_730d = hoje_d - timedelta(days=730)
    evs_400d = [e for e in eventos if e[0] is not None and e[0] >= corte_400d]
    evs_730d = [e for e in eventos if e[0] is not None and e[0] >= corte_730d]
    if len(evs_400d) >= 2:
        amostra = evs_400d
    elif len(evs_730d) >= 2:
        amostra = evs_730d
    elif evs_400d:
        amostra = evs_400d
    else:
        amostra = eventos[:6]

    soma_jcp = sum(v for _, v, k in amostra if k == "jcp")
    soma_div = sum(v for _, v, k in amostra if k == "div")
    total_prov = soma_jcp + soma_div
    if total_prov <= 0.0:
        res_fail = {"frac_jcp": 0.0, "frac_div": 1.0, "tem_dados": False, "fonte": "", "n_eventos": 0}
        _CACHE_DIVS_AT.set(cache_k, res_fail, ttl=120)
        return res_fail

    frac_jcp = soma_jcp / total_prov
    res_ok = {
        "frac_jcp": frac_jcp,
        "frac_div": max(0.0, 1.0 - frac_jcp),
        "tem_dados": True,
        "fonte": fonte_ok,
        "n_eventos": len(amostra),
    }
    _CACHE_DIVS_AT.set(cache_k, res_ok, ttl=86400)
    return res_ok


def _parse_i10_num(val: str | None) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("-", "--", "N/A", "N/D", "n/a", "n/d", "—"):
        return None
    s_clean = s.replace("R$", "").replace("%", "").strip()
    m = re.search(r"[-+]?\d{1,3}(?:\.\d{3})*(?:,\d+)?|[-+]?\d+(?:,\d+)?", s_clean)
    if not m:
        return None
    return parse_br_num(m.group(0))


_I10_NUM_RE = re.compile(r"^[-+]?\d{1,3}(?:\.\d{3})*(?:,\d+)?\s*%?$|^[-+]?\d+(?:,\d+)?\s*%?$")


def _extrair_indicadores_i10_texto(soup, mapa_campos: dict, dados: dict):
    """Preenche o que faltar em `dados` procurando 'rótulo' seguido de valor numérico nos textos da página."""
    textos = [" ".join(s.split()) for s in soup.stripped_strings]
    textos = [t for t in textos if t]
    n_txt = len(textos)
    for i, t in enumerate(textos):
        if len(t) > 40:
            continue
        chave = mapa_campos.get(_norm_txt(t.rstrip("?").strip()))
        if not chave or chave in dados:
            continue
        for j in range(i + 1, min(i + 4, n_txt)):
            cand = textos[j]
            if mapa_campos.get(_norm_txt(cand.rstrip("?").strip())):
                break
            cand_limpo = cand.replace("R$", "").strip()
            if _I10_NUM_RE.match(cand_limpo):
                v_num = _parse_i10_num(cand_limpo)
                if v_num is not None:
                    dados[chave] = v_num
                break


def _fetch_investidor10(ticker: str) -> tuple[str, dict]:
    soup = None
    try:
        url = f"https://investidor10.com.br/acoes/{ticker.lower()}/"
        i10_headers = {
            **HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://investidor10.com.br/",
        }
        with requests.get(url, headers=i10_headers, timeout=10) as resp:
            if resp.status_code != 200 or f"/{ticker.lower()}" not in resp.url.lower():
                return ticker, {}
            html_txt = resp.text
        if "cf-browser-verification" in html_txt or "Just a moment" in html_txt[:1500]:
            return ticker, {}

        soup = BeautifulSoup(html_txt, "lxml")
        del html_txt
        dados: dict[str, float] = {}

        for card in soup.find_all("div", class_=re.compile(r"\b_card\b")):
            hdr = card.find("div", class_=re.compile(r"_card-header"))
            body = card.find("div", class_=re.compile(r"_card-body"))
            if not hdr or not body:
                continue
            lbl = _norm_txt(" ".join(hdr.get_text(" ", strip=True).split()).rstrip("?").strip())
            if lbl == "cotacao":
                sp_cot = body.find("span", class_=re.compile(r"\bvalue\b")) or body.find("span")
                txt_cot = sp_cot.get_text(" ", strip=True) if sp_cot else ""
                if not txt_cot or "R$" not in txt_cot:
                    m_rs = re.search(r"R\$\s*[-+]?[\d.,]+", body.get_text(" ", strip=True))
                    txt_cot = m_rs.group(0) if m_rs else txt_cot
                val_c = _parse_i10_num(txt_cot)
                if val_c is not None and val_c > 0:
                    dados["cotacao_i10"] = val_c
                for el_v in body.find_all(["span", "div", "p", "small"]):
                    if sp_cot and el_v == sp_cot:
                        continue
                    t_el = " ".join(el_v.get_text(" ", strip=True).split())
                    if "%" not in t_el or len(t_el) > 24:
                        continue
                    m_vd = re.search(r"([-+]?\d{1,3}(?:,\d+)?)\s*%", t_el)
                    if not m_vd:
                        continue
                    v_num = parse_br_num(m_vd.group(1))
                    if v_num is None:
                        continue
                    ctx_cls = " ".join(el_v.get("class", [])).lower()
                    for ch_ic in el_v.find_all(["i", "svg", "span"]):
                        ctx_cls += " " + " ".join(ch_ic.get("class", [])).lower()
                    if any(k in t_el for k in ("-", "↓", "▼")) or any(k in ctx_cls for k in ("down", "danger", "red", "neg", "desval")):
                        dados["var_dia_i10"] = -abs(v_num)
                        break
                    if any(k in t_el for k in ("+", "↑", "▲")) or any(k in ctx_cls for k in ("up", "success", "green", "pos", "val")):
                        dados["var_dia_i10"] = abs(v_num)
                        break
            elif lbl in ("p/l", "p/vp", "dy", "dividend yield"):
                sp_v = body.find("span")
                val_v = _parse_i10_num(sp_v.get_text(" ", strip=True) if sp_v else body.get_text(" ", strip=True))
                if val_v is not None:
                    if lbl == "p/l":
                        dados["pl_i10"] = val_v
                    elif lbl == "p/vp":
                        dados["pvp_i10"] = val_v
                    else:
                        dados["dy_i10"] = val_v

        mapa_campos = {
            "p/l": "pl_i10",
            "p/vp": "pvp_i10",
            "lpa": "lpa_i10",
            "vpa": "vpa_i10",
            "roe": "roe_i10",
            "roic": "roic_i10",
            "dy": "dy_i10",
            "dividend yield": "dy_i10",
            "dividend yield (dy)": "dy_i10",
            "margem bruta": "marg_bruta_i10",
            "margem liquida": "marg_liq_i10",
            "margem ebit": "marg_ebit_i10",
            "ev/ebitda": "ev_ebitda_i10",
            "ev/ebit": "ev_ebit_i10",
            "liquidez corrente": "liq_corr_i10",
            "divida bruta / patrimonio": "div_brut_patrim_i10",
            "div. bruta / patrimonio": "div_brut_patrim_i10",
            "divida liquida / ebitda": "div_liq_ebitda_i10",
            "div. liquida / ebitda": "div_liq_ebitda_i10",
            "divida liquida / patrimonio": "div_liq_pl_i10",
            "div. liquida / patrimonio": "div_liq_pl_i10",
            "div. liquida / pl": "div_liq_pl_i10",
            "cagr receitas 5 anos": "cresc_rec_5a_i10",
            "cagr receita 5 anos": "cresc_rec_5a_i10",
            "cagr lucros 5 anos": "cresc_lucro_5a_i10",
            "cagr lucro 5 anos": "cresc_lucro_5a_i10",
        }

        container_ind = soup.find(id="table-indicators") or soup
        for cell in container_ind.find_all("div", class_=re.compile(r"\bcell\b")):
            val_div = cell.find("div", class_=re.compile(r"\bvalue\b"))
            lbl_raw = ""
            for child in cell.find_all(["span", "h3", "h4", "div"], recursive=False):
                cls_ch = " ".join(child.get("class", []))
                if "value" in cls_ch or "compare" in cls_ch:
                    continue
                t_ch = " ".join(child.get_text(" ", strip=True).split()).rstrip("?").strip()
                if t_ch:
                    lbl_raw = t_ch
                    break
            if not lbl_raw:
                sp_first = cell.find("span")
                if sp_first and (not val_div or sp_first not in val_div.descendants):
                    lbl_raw = " ".join(sp_first.get_text(" ", strip=True).split()).rstrip("?").strip()

            lbl_norm = _norm_txt(lbl_raw)
            chave_dst = mapa_campos.get(lbl_norm)
            if not chave_dst:
                continue

            txt_val = ""
            if val_div:
                for sp in val_div.find_all("span"):
                    cand_s = " ".join(sp.get_text(" ", strip=True).split())
                    if re.search(r"[\d]|^-+$|^N/[AD]$", cand_s, re.IGNORECASE):
                        txt_val = cand_s
                        break
                if not txt_val:
                    txt_val = re.split(r"\bSetor\b|\bSubsetor\b|\bSegmento\b", val_div.get_text(" ", strip=True), flags=re.IGNORECASE)[0]
            else:
                txt_cell = " ".join(cell.get_text(" ", strip=True).split())
                txt_sem_lbl = txt_cell[len(lbl_raw):].strip() if txt_cell.lower().startswith(lbl_raw.lower()) else txt_cell
                txt_val = re.split(r"\bSetor\b|\bSubsetor\b|\bSegmento\b", txt_sem_lbl, flags=re.IGNORECASE)[0]

            val_num = _parse_i10_num(txt_val)
            if val_num is not None:
                dados[chave_dst] = val_num

        # Fallback independente de layout: rótulo seguido de número na sequência de textos da página
        _extrair_indicadores_i10_texto(soup, mapa_campos, dados)
        if (
            "roe_i10" not in dados
            and dados.get("lpa_i10") is not None
            and dados.get("vpa_i10") is not None
            and dados["lpa_i10"] > 0
            and dados["vpa_i10"] > 0
        ):
            dados["roe_i10"] = dados["lpa_i10"] / dados["vpa_i10"] * 100.0

        for img_el in soup.find_all("img", src=True):
            src_i = (img_el.get("src") or "").strip()
            if "/storage/companies/" in src_i or "/companies/" in src_i:
                dados["logo_i10"] = ("https://investidor10.com.br" + src_i) if src_i.startswith("/") else src_i
                break

        return ticker, dados
    except Exception:
        return ticker, {}
    finally:
        if soup is not None:
            soup.decompose()


def buscar_investidor10_lote(tickers_tuple: tuple[str, ...], _v: int = 2, on_step=None) -> dict[str, dict]:
    if not tickers_tuple:
        return {}
    out: dict[str, dict] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for tk in tickers_tuple:
        if tk in vistos:
            continue
        vistos.add(tk)
        cached = _CACHE_I10.get(tk)
        if cached is not _CACHE_MISS:
            out[tk] = cached
        else:
            faltantes.append(tk)

    if faltantes:
        def _worker_i10(tk_f: str, cancel_ev: threading.Event):
            if cancel_ev.is_set():
                return None
            res = _fetch_investidor10(tk_f)
            if cancel_ev.is_set():
                return None
            return res

        def _on_item_i10(res):
            tk, dados = res
            _CACHE_I10.set(tk, dados)
            out[tk] = dados
            if on_step:
                on_step()

        _executar_lote_cancelavel(faltantes, _worker_i10, max_workers=4, on_item=_on_item_i10)
        gc.collect()
    return out


def buscar_cambio_brl(moeda: str) -> pd.Series:
    if not moeda or moeda.upper() == "BRL":
        return pd.Series(dtype=float)
    m_up = moeda.upper()
    cached = _CACHE_CAMBIO.get(m_up)
    if cached is not _CACHE_MISS:
        return cached
    try:
        tk_fx = yf.Ticker(f"{m_up}BRL=X")
        df_fx = tk_fx.history(period="max", interval="1d")
        if df_fx is not None and not df_fx.empty:
            df_fx.index = pd.to_datetime(df_fx.index).tz_localize(None)
            s_fx = df_fx["Close"].dropna()
            _CACHE_CAMBIO.set(m_up, s_fx)
            return s_fx
    except Exception:
        pass
    return pd.Series(dtype=float)


def buscar_dividendos_ativo(ticker: str) -> pd.Series:
    tk_up = str(ticker or "").strip().upper()
    cached = _CACHE_DIVS_AT.get(tk_up)
    if cached is not _CACHE_MISS:
        return cached
    try:
        divs = yf.Ticker(f"{tk_up}.SA").dividends
        if divs is not None and not divs.empty:
            divs.index = _idx_para_brt_naive(divs.index)
            s_div = divs[divs > 0].sort_index()
            _CACHE_DIVS_AT.set(tk_up, s_div)
            return s_div
    except Exception:
        pass
    empty_s = pd.Series(dtype=float)
    _CACHE_DIVS_AT.set(tk_up, empty_s)
    return empty_s


@st.cache_data(ttl=86400, show_spinner=False, max_entries=30)
def _descobrir_rotas_chart_i10(script_urls: tuple[str, ...], _v: int = 7) -> list[str]:
    rotas: list[str] = []
    pat = re.compile(r"""(['"`])((?:https?://[^'"`\s]+)?/(?:api/)?(?:cotacoes|quotations)/[^'"`\s]{3,180})\1""")
    pat_api = re.compile(r"""(['"`])((?:https?://[^'"`\s]+)?/api/[^'"`\s]{4,180})\1""")
    ign_js = ("jquery", "bootstrap", "popper", "chart.js", "apexcharts", "echarts", "highcharts", "sentry", "gtag", "analytics", "vendor")
    filtrados = [
        su for su in script_urls
        if not any(ig in su.lower() for ig in ign_js)
        and any(k in su.lower() for k in ("app", "main", "chart", "cotac", "quot", "acao", "acoes", "compan", "asset", "stock", "ticker", "bundle", "index", "show", "build", "pages"))
    ] or [su for su in script_urls if not any(ig in su.lower() for ig in ign_js)]

    def _ler_js(su: str):
        try:
            with requests.get(su, headers=HEADERS, timeout=2.5) as r:
                if r.status_code == 200:
                    return [p for _, p in (pat.findall(r.text) + pat_api.findall(r.text))]
        except Exception:
            pass
        return []

    with ThreadPoolExecutor(max_workers=4) as ex_js:
        for paths in ex_js.map(_ler_js, filtrados[:14]):
            for path in paths:
                p_low = path.lower()
                if any(k in p_low for k in ("/chart", "/intraday", "/quotations")):
                    norm_p = path if (path.startswith("http") or path.startswith("/api/")) else ("/api" + path if path.startswith(("/cotacoes/", "/quotations/")) else path)
                    if norm_p not in rotas:
                        rotas.append(norm_p)
    return rotas


@st.cache_data(ttl=86400, show_spinner=False, max_entries=50)
def _obter_meta_chart_i10(ticker: str, _v: int = 5) -> dict:
    url_pg = f"https://investidor10.com.br/acoes/{ticker.lower()}/"
    i10_cookie = str(get_secret("INVESTIDOR10_COOKIE", "") or "").strip()
    try:
        with requests.Session() as sess:
            sess.headers.update({
                **HEADERS,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
                "Referer": "https://investidor10.com.br/",
            })
            if i10_cookie:
                sess.headers["Cookie"] = i10_cookie

            with sess.get(url_pg, timeout=5) as resp_pg:
                if resp_pg.status_code != 200:
                    return {"erro": f"página HTTP {resp_pg.status_code}"}
                pg_txt = resp_pg.text
        if "cf-browser-verification" in pg_txt or "Just a moment" in pg_txt[:1500]:
            return {"erro": "bloqueio Cloudflare"}

        tid = ""
        for pat_tid in (
            r'/api/cotacoes/acao/chart/(\d{1,7})/',
            r'/api/cotacoes/acao/intraday/(\d{1,7})',
            r'["\']?ticker[_-]?id["\']?\s*[:=]\s*["\']?(\d{1,7})',
            r'data-ticker-id\s*=\s*["\']?(\d{1,7})',
            r'["\']?(?:acao|stock)[_-]?id["\']?\s*[:=]\s*["\']?(\d{1,7})',
            r'["\']?company[_-]?id["\']?\s*[:=]\s*["\']?(\d{1,7})',
            r'data-id\s*=\s*["\']?(\d{1,7})',
        ):
            m_id = re.search(pat_tid, pg_txt, re.IGNORECASE)
            if m_id:
                tid = m_id.group(1)
                break

        rotas_desc: list[str] = []
        for _, path in re.findall(r"""(['"`])((?:https?://[^'"`\s]+)?/(?:api/)?(?:cotacoes|quotations)/[^'"`\s]{3,180}|(?:https?://[^'"`\s]+)?/api/[^'"`\s]{4,180})\1""", pg_txt):
            if any(k in path.lower() for k in ("/chart", "/intraday", "/quotations")):
                norm_p = path if (path.startswith("http") or path.startswith("/api/")) else ("/api" + path if path.startswith(("/cotacoes/", "/quotations/")) else path)
                if norm_p not in rotas_desc:
                    rotas_desc.append(norm_p)

        srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', pg_txt, re.IGNORECASE)
        del pg_txt
        local_srcs = []
        for s in srcs:
            s_low = s.lower()
            if any(ig in s_low for ig in ("google", "gtm", "facebook", "clarity", "hotjar", "jquery", "bootstrap", "ads", "analytics", "cloudflare")):
                continue
            if s.startswith("/"):
                local_srcs.append("https://investidor10.com.br" + s)
            elif "investidor10.com.br" in s_low:
                local_srcs.append(s)
        if local_srcs:
            for rt_js in _descobrir_rotas_chart_i10(tuple(local_srcs)):
                if rt_js not in rotas_desc:
                    rotas_desc.append(rt_js)

        return {"tid": tid, "rotas": tuple(rotas_desc)}
    except Exception:
        return {"erro": "erro de conexão"}


def _parse_i10_chart_json(js, eh_intraday_per: bool) -> pd.Series:
    lista_pts = None
    if isinstance(js, list):
        lista_pts = js
    elif isinstance(js, dict):
        for k_l in ("real", "data", "prices", "cotacoes", "chart", "series", "intraday", "quotes", "quotations"):
            v_l = js.get(k_l)
            if isinstance(v_l, list) and v_l:
                lista_pts = v_l
                break
            if isinstance(v_l, dict):
                for k_sub in ("real", "data", "prices", "cotacoes", "series", "intraday", "quotations"):
                    if isinstance(v_l.get(k_sub), list) and v_l[k_sub]:
                        lista_pts = v_l[k_sub]
                        break
                if lista_pts:
                    break
        if not lista_pts:
            for v_l in js.values():
                if isinstance(v_l, list) and v_l and isinstance(v_l[0], (dict, list, tuple)):
                    lista_pts = v_l
                    break
    if not lista_pts:
        return pd.Series(dtype=float)

    hoje_brt_str = datetime.now(BRT).strftime("%Y-%m-%d")
    ano_brt_int = datetime.now(BRT).year
    datas, vals = [], []
    for pt in lista_pts:
        dt_raw, vl_raw, hr_raw = None, None, None
        if isinstance(pt, dict):
            for k_dt in ("created_at", "datetime", "date_time", "date", "data", "timestamp", "dt", "time", "x", "label"):
                if pt.get(k_dt) is not None:
                    dt_raw = pt.get(k_dt)
                    break
            hr_raw = pt.get("hour") or pt.get("hora") or (pt.get("time") if dt_raw != pt.get("time") else None)
            for k_vl in ("price", "quotation", "value", "close", "cotacao", "valor", "preco", "last", "adj_price", "adjusted_price", "y"):
                if pt.get(k_vl) is not None:
                    vl_raw = pt.get(k_vl)
                    break
        elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
            dt_raw, vl_raw = pt[0], pt[1]

        if dt_raw is None or vl_raw is None:
            continue
        if isinstance(dt_raw, (int, float)) and dt_raw > 1e11:
            dt_u = pd.to_datetime(dt_raw, unit="ms", utc=True, errors="coerce")
            dt_p = dt_u.tz_convert(BRT).tz_localize(None) if (pd.notna(dt_u) and (eh_intraday_per or dt_u.hour != 0 or dt_u.minute != 0)) else (dt_u.tz_localize(None) if pd.notna(dt_u) else dt_u)
        elif isinstance(dt_raw, (int, float)) and dt_raw > 1e8:
            dt_u = pd.to_datetime(dt_raw, unit="s", utc=True, errors="coerce")
            dt_p = dt_u.tz_convert(BRT).tz_localize(None) if (pd.notna(dt_u) and (eh_intraday_per or dt_u.hour != 0 or dt_u.minute != 0)) else (dt_u.tz_localize(None) if pd.notna(dt_u) else dt_u)
        else:
            dt_str_raw = str(dt_raw).strip()
            if hr_raw and len(dt_str_raw) <= 10 and ":" not in dt_str_raw:
                dt_str_raw = f"{dt_str_raw} {str(hr_raw).strip()}"
            if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?$", dt_str_raw):
                dt_p = pd.to_datetime(f"{hoje_brt_str} {dt_str_raw}", errors="coerce")
            elif re.match(r"^\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}", dt_str_raw):
                p_sp = dt_str_raw.split(None, 1)
                dt_p = pd.to_datetime(f"{p_sp[0]}/{ano_brt_int} {p_sp[1]}", dayfirst=True, errors="coerce")
            else:
                dt_p = pd.to_datetime(dt_str_raw, dayfirst=bool(re.match(r"^\d{1,2}/\d{1,2}/\d{2,4}", dt_str_raw)), errors="coerce")

        if isinstance(vl_raw, str) and ("," in vl_raw or "R$" in vl_raw):
            vl_p = _parse_i10_num(vl_raw)
        else:
            vl_p = pd.to_numeric(vl_raw, errors="coerce")
        if pd.notna(dt_p) and pd.notna(vl_p) and float(vl_p) > 0:
            if getattr(dt_p, "tzinfo", None) is not None:
                dt_p = dt_p.tz_convert(BRT).tz_localize(None)
            datas.append(dt_p)
            vals.append(float(vl_p))

    if len(datas) < 3:
        return pd.Series(dtype=float)
    s_out = pd.Series(vals, index=pd.DatetimeIndex(datas)).sort_index()
    return s_out[~s_out.index.duplicated(keep="last")]


def _buscar_serie_investidor10_chart_base(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    _v: int = 19,
) -> tuple[pd.Series, str]:
    """Busca e cacheia a série do gráfico do Investidor10 sem depender de cot_live."""
    cache_key = (ticker.upper(), periodo_label, bool(ajustada), _v)
    cached = _CACHE_I10_CHART.get(cache_key)
    if cached is not _CACHE_MISS:
        return cached

    # --- CAMINHO RÁPIDO: rotas oficiais descobertas via DevTools (sem descoberta de rotas/JS) ---
    tk_up_fp = ticker.upper()
    tk_lo_fp = ticker.lower()
    hoje_fp = datetime.now(BRT).date()
    dias_map_fp = {"30 D": 30, "6 M": 182, "1 A": 365, "5 A": 1825, "10 A": 3650, "15 A": 5475}
    adj_fp = "true" if ajustada else "false"
    base_fp = "https://investidor10.com.br/api"
    if periodo_label == "1 D":
        urls_fp = [f"{base_fp}/quotations/one-day/{tk_up_fp}/"]
    elif periodo_label == "7 D":
        urls_fp = [f"{base_fp}/quotations/seven-days/{tk_up_fp}/"]
    elif periodo_label == "YTD":
        dias_ytd_fp = max(1, (hoje_fp - date(hoje_fp.year - 1, 12, 20)).days)
        urls_fp = [
            f"{base_fp}/cotacoes/acao/chart/{tk_lo_fp}/{dias_ytd_fp}/{adj_fp}/real",
            f"{base_fp}/cotacoes/acao/chart/{tk_lo_fp}/ytd/{adj_fp}/real",
        ]
    elif periodo_label in dias_map_fp:
        urls_fp = [f"{base_fp}/cotacoes/acao/chart/{tk_lo_fp}/{dias_map_fp[periodo_label]}/{adj_fp}/real"]
    else:
        urls_fp = []

    if urls_fp:
        cookie_fp = str(get_secret("INVESTIDOR10_COOKIE", "") or "").strip()
        eh_intra_fp = periodo_label in ("1 D", "7 D")
        with requests.Session() as sess_fp:
            sess_fp.headers.update({
                **HEADERS,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
                "Referer": f"https://investidor10.com.br/acoes/{tk_lo_fp}/",
                "X-Requested-With": "XMLHttpRequest",
            })
            if cookie_fp:
                sess_fp.headers["Cookie"] = cookie_fp
            for url_fp in urls_fp:
                try:
                    with sess_fp.get(url_fp, timeout=6.0) as r_fp:
                        if r_fp.status_code != 200:
                            continue
                        if (r_fp.text or "").lstrip()[:15].lower().startswith(("<!doctype", "<html")):
                            continue
                        js_fp = r_fp.json()
                    s_fp = _parse_i10_chart_json(js_fp, eh_intraday_per=eh_intra_fp)
                    if s_fp.empty:
                        continue
                    tem_hora_fp = any((ts.hour != 0 or ts.minute != 0) for ts in s_fp.index)
                    if periodo_label == "1 D":
                        if not tem_hora_fp:
                            continue
                        s_fp = s_fp[s_fp.index.date == s_fp.index.date[-1]]
                        if len(s_fp) < 5:
                            continue
                    elif periodo_label == "7 D":
                        if not tem_hora_fp or len(s_fp) < 12 or len({ts.date() for ts in s_fp.index}) < 2:
                            continue
                    elif periodo_label == "YTD":
                        ano_fim_fp = s_fp.index[-1].year
                        s_ytd_fp = s_fp[s_fp.index >= pd.Timestamp(year=ano_fim_fp, month=1, day=1)]
                        if len(s_ytd_fp) < 3:
                            continue
                        s_fp = s_ytd_fp
                    elif len(s_fp) < 3:
                        continue
                    res_fp = (s_fp, "Investidor10 · " + url_fp.replace("https://investidor10.com.br/api/", ""))
                    _CACHE_I10_CHART.set(cache_key, res_fp)
                    return res_fp
                except Exception:
                    continue
    # --- FIM DO CAMINHO RÁPIDO (se falhar, segue o fluxo legado abaixo) ---
    mapa_dias = {
        "1 D": 1,
        "7 D": 7,
        "30 D": 30,
        "6 M": 180,
        "YTD": max(1, (datetime.now(BRT).date() - date(datetime.now(BRT).year, 1, 1)).days),
        "1 A": 365,
        "5 A": 1825,
        "10 A": 3650,
        "15 A": 5475,
    }
    if periodo_label not in mapa_dias:
        res_err = (pd.Series(dtype=float), "período não suportado")
        _CACHE_I10_CHART.set(cache_key, res_err)
        return res_err

    meta = _obter_meta_chart_i10(ticker)
    if meta.get("erro"):
        res_err = (pd.Series(dtype=float), meta["erro"])
        _CACHE_I10_CHART.set(cache_key, res_err)
        return res_err

    tid = meta.get("tid", "")
    rotas_desc = [r for r in meta.get("rotas", ()) if ("/chart" in r.lower() or "/intraday" in r.lower() or "/quotations" in r.lower())]
    url_pg = f"https://investidor10.com.br/acoes/{ticker.lower()}/"

    sess = requests.Session()
    sess.headers.update({
        **HEADERS,
        "Accept": "*/*",
        "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
        "Referer": url_pg,
        "X-Requested-With": "XMLHttpRequest",
    })
    i10_cookie = str(get_secret("INVESTIDOR10_COOKIE", "") or "").strip()
    if i10_cookie:
        sess.headers["Cookie"] = i10_cookie

    dias = mapa_dias[periodo_label]
    adj_str = "true" if ajustada else "false"
    adj_int = "1" if ajustada else "0"
    mapa_cands = {
        "1 D": [1, "1d", "intraday"],
        "7 D": [7, "7d", 5],
        "30 D": [30],
        "6 M": [182, 183, 184, 185, 180, 181, 186, "6m"],
        "YTD": ["ytd", dias],
        "1 A": [365, 366],
        "5 A": [1825, 1826],
        "10 A": [3650, 3652],
        "15 A": [5475, 5478],
    }
    dias_cands = mapa_cands.get(periodo_label, [dias])
    eh_intraday_per = periodo_label in ("1 D", "7 D")
    tk_up = ticker.upper()

    cands_urls: list[str] = []
    if periodo_label == "1 D":
        cands_urls.extend([
            f"https://investidor10.com.br/api/quotations/one-day/{tk_up}/",
            f"https://investidor10.com.br/api/quotations/one-day/{tk_up}",
        ])
    elif periodo_label == "7 D":
        cands_urls.extend([
            f"https://investidor10.com.br/api/quotations/seven-days/{tk_up}/",
            f"https://investidor10.com.br/api/quotations/seven-day/{tk_up}/",
            f"https://investidor10.com.br/api/quotations/one-week/{tk_up}/",
            f"https://investidor10.com.br/api/quotations/week/{tk_up}/",
        ])

    if tid:
        if periodo_label == "7 D":
            cands_urls.extend([
                f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/7/{adj_str}/real",
                f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/7/{adj_int}/real",
                f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/5/{adj_str}/real",
            ])
        elif periodo_label == "1 D":
            cands_urls.extend([
                f"https://investidor10.com.br/api/cotacoes/acao/intraday/{tid}",
                f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/1/{adj_str}/real",
            ])
        else:
            for d_c in dias_cands:
                d_s = str(d_c)
                cands_urls.append(f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/{d_s}/{adj_str}/real")
            for d_c in dias_cands[:2]:
                d_s = str(d_c)
                cands_urls.extend([
                    f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/{d_s}/{adj_int}/real",
                    f"https://investidor10.com.br/api/cotacoes/acao/chart/{tid}/{d_s}/{adj_str}",
                ])

    for d_c in dias_cands[:2]:
        d_s = str(d_c)
        for r_tpl in rotas_desc:
            url_mont = r_tpl if r_tpl.startswith("http") else ("https://investidor10.com.br" + (r_tpl if r_tpl.startswith("/") else "/" + r_tpl))
            url_mont = re.sub(r"\$\{[^}]*(?:id|ticker)[^}]*\}|\{(?:id|ticker_id|acao_id|company_id)\}", tid or ticker.upper(), url_mont, flags=re.IGNORECASE)
            url_mont = re.sub(r"\$\{[^}]*(?:day|dia|period)[^}]*\}|\{(?:days|dias|period)\}", d_s, url_mont, flags=re.IGNORECASE)
            url_mont = re.sub(r"\$\{[^}]*adj[^}]*\}|\{(?:adjusted|ajustada)\}", adj_str, url_mont, flags=re.IGNORECASE)
            url_mont = re.sub(r"\$\{[^}]*(?:curr|moeda)[^}]*\}|\{(?:currency|moeda)\}", "real", url_mont, flags=re.IGNORECASE)
            if "/chart/" in url_mont.lower():
                url_mont = re.sub(
                    r"(/chart/[^/]+/)\d+((?:/(?:true|false|1|0))(?:/[^/?#]+)?)?",
                    lambda m, _ds=d_s: f"{m.group(1)}{_ds}" + (f"/{adj_str}" + ("/real" if m.group(2) and m.group(2).count("/") >= 2 else "") if m.group(2) else ""),
                    url_mont,
                    flags=re.IGNORECASE,
                )
            elif url_mont.rstrip("/").endswith(("/intraday", "/chart")):
                url_mont = url_mont.rstrip("/") + (f"/{tid}" if tid else "") + (f"/{d_s}/{adj_str}/real" if "/chart" in url_mont else "")
            if "${" not in url_mont and "{" not in url_mont:
                tem_intra = "intraday" in url_mont.lower()
                if (eh_intraday_per and tem_intra) or re.search(rf"(?:/|=){re.escape(d_s)}(?:/|&|$)", url_mont):
                    cands_urls.append(url_mont)

    cands_urls.extend([
        f"https://investidor10.com.br/api/cotacoes/acao/chart/{ticker.upper()}/{dias_cands[0]}/{adj_str}/real",
        f"https://investidor10.com.br/api/cotacoes/acao/chart/{ticker.upper()}/{dias_cands[0]}/{adj_str}",
    ])

    vistos_u: set[str] = set()
    urls_unicas = [u for u in cands_urls if not (u in vistos_u or vistos_u.add(u))]
    diag_motivo = "indisponível"
    serie_diaria_fb = pd.Series(dtype=float)

    try:
        for url_c in urls_unicas[:10]:
            try:
                with sess.get(url_c, timeout=6.0) as r_c:
                    if r_c.status_code in (401, 403, 429):
                        diag_motivo = f"HTTP {r_c.status_code}"
                        break
                    if r_c.status_code != 200:
                        diag_motivo = f"HTTP {r_c.status_code}"
                        continue
                    txt_head = (r_c.text or "").lstrip()[:80].lower()
                    if txt_head.startswith(("<!doctype", "<html")):
                        diag_motivo = "HTML/Cloudflare na API"
                        continue
                    js = r_c.json()
                s_out = _parse_i10_chart_json(js, eh_intraday_per=eh_intraday_per)
                if s_out.empty:
                    diag_motivo = "lista vazia na API"
                    continue

                tem_hora = any((ts.hour != 0 or ts.minute != 0) for ts in s_out.index)
                if periodo_label == "1 D":
                    if not tem_hora or len(s_out) < 5:
                        diag_motivo = "API retornou apenas série diária para 1 D"
                        continue
                    s_out = s_out[s_out.index.date == s_out.index.date[-1]]
                    if len(s_out) < 5:
                        diag_motivo = "menos de 5 pontos intradiários para 1 D"
                        continue
                    res_ok = (s_out, "Investidor10")
                    _CACHE_I10_CHART.set(cache_key, res_ok)
                    return res_ok

                if periodo_label == "7 D":
                    dias_dist_i10 = len({ts.date() for ts in s_out.index})
                    if tem_hora and len(s_out) >= 12 and dias_dist_i10 >= 2:
                        res_ok = (s_out, "Investidor10")
                        _CACHE_I10_CHART.set(cache_key, res_ok)
                        return res_ok
                    if serie_diaria_fb.empty and len(s_out) >= 3 and dias_dist_i10 >= 2:
                        serie_diaria_fb = s_out
                    diag_motivo = "API retornou apenas série diária para 7 D"
                    continue

                span_dias = int((s_out.index[-1] - s_out.index[0]).days)
                dt_ini_s = s_out.index[0].date()
                dt_fim_s = s_out.index[-1].date()
                min_spans = {"6 M": 40, "1 A": 60, "5 A": 60, "10 A": 60, "15 A": 60}
                max_spans = {"30 D": 60, "6 M": 240, "YTD": 385, "1 A": 450}
                if periodo_label in min_spans and span_dias < min_spans[periodo_label]:
                    diag_motivo = f"retornou {span_dias}d para {periodo_label}"
                    continue
                if periodo_label in max_spans and span_dias > max_spans[periodo_label]:
                    diag_motivo = f"retornou {span_dias}d para {periodo_label}"
                    continue
                if periodo_label == "YTD":
                    if dt_ini_s < date(dt_fim_s.year - 1, 12, 20):
                        diag_motivo = f"YTD iniciou em {dt_ini_s.strftime('%d/%m/%Y')}"
                        continue
                res_ok = (s_out, "Investidor10")
                _CACHE_I10_CHART.set(cache_key, res_ok)
                return res_ok
            except Exception as exc:
                diag_motivo = f"{type(exc).__name__}: {str(exc)[:35]}"
                continue
    finally:
        sess.close()

    if periodo_label == "7 D" and not serie_diaria_fb.empty:
        res_fb = (serie_diaria_fb, "Investidor10 (diária 7 D)")
        _CACHE_I10_CHART.set(cache_key, res_fb)
        return res_fb

    res_empty = (pd.Series(dtype=float), diag_motivo)
    _CACHE_I10_CHART.set(cache_key, res_empty)
    return res_empty


def buscar_serie_investidor10_chart_com_info(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    cot_live: float | None = None,
    _v: int = 19,
) -> tuple[pd.Series, str]:
    """Tenta obter a série exata do gráfico do Investidor10 (retorna (serie, motivo))."""
    s_base, diag = _buscar_serie_investidor10_chart_base(ticker, periodo_label, ajustada, _v=_v)
    if s_base.empty:
        return s_base, diag
    s_out = s_base.copy()
    if cot_live and float(cot_live) > 0:
        s_out.iloc[-1] = float(cot_live)
    return s_out, diag


def buscar_serie_investidor10_chart(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    cot_live: float | None = None,
    _v: int = 15,
) -> pd.Series:
    return buscar_serie_investidor10_chart_com_info(ticker, periodo_label, ajustada, cot_live=cot_live)[0]


@st.cache_data(ttl=300, show_spinner=False, max_entries=50)
def buscar_prev_close_investidor10(
    ticker: str,
    data_ref_iso: str,
    p_ini_1d: float | None = None,
    p_fim_1d: float | None = None,
    n_pts_1d: int = 0,
    _v: int = 3,
) -> float | None:
    """Fechamento anterior segundo o Investidor10: último ponto do pregão anterior na série seven-days (fallback: série diária de 30 D)."""
    try:
        dt_ref = pd.Timestamp(data_ref_iso).normalize()
        agora_brt = datetime.now(BRT)
        hoje_brt_d = agora_brt.date()
        for per_pc in ("7 D", "30 D"):
            s_d, _ = buscar_serie_investidor10_chart_com_info(ticker, per_pc, False, None)
            if s_d is None or s_d.empty:
                continue
            if per_pc == "30 D":
                s_d_uteis = s_d[s_d.index.weekday < 5]
                if not s_d_uteis.empty:
                    s_d = s_d_uteis
            dias_d = sorted({ts.normalize() for ts in s_d.index})
            if not dias_d:
                continue
            dt_sessao = dt_ref
            if dt_ref not in dias_d:
                d_ult = dias_d[-1]
                eh_mesma_sessao = False
                if dt_ref.weekday() >= 5:
                    eh_mesma_sessao = True
                elif per_pc == "7 D" and p_ini_1d is not None and p_fim_1d is not None and n_pts_1d >= 5:
                    sub_ult = s_d[s_d.index.normalize() == d_ult]
                    if (
                        len(sub_ult) >= 5
                        and abs(len(sub_ult) - n_pts_1d) <= 5
                        and abs(float(sub_ult.iloc[0]) - p_ini_1d) <= 0.02
                        and abs(float(sub_ult.iloc[-1]) - p_fim_1d) <= 0.02
                    ):
                        eh_mesma_sessao = True
                elif per_pc == "30 D" and dt_ref.date() == hoje_brt_d and agora_brt.hour < 10:
                    eh_mesma_sessao = True
                if eh_mesma_sessao:
                    dt_sessao = d_ult
            s_ant = s_d[s_d.index.normalize() < dt_sessao]
            if s_ant.empty:
                continue
            v_prev = float(s_ant.iloc[-1])
            if v_prev > 0:
                return v_prev
        return None
    except Exception:
        return None


def _calc_ticks_y_i10(y_min: float, y_max: float) -> list[float]:
    span = y_max - y_min
    if span <= 0:
        return [round(y_min, 2)]
    raw_step = span / 5.0
    mag = 10 ** math.floor(math.log10(raw_step))
    cands = [1.0, 2.0, 2.5, 3.0, 5.0, 10.0]
    step = next((c * mag for c in cands if c * mag >= raw_step), 10.0 * mag)
    primeiro = math.ceil(y_min / step) * step
    ticks = [round(y_min, 2)]
    cur = primeiro
    while cur < y_max:
        if (cur - y_min) > step * 0.28 and (y_max - cur) > step * 0.28:
            ticks.append(round(cur, 2))
        cur += step
    ticks.append(round(y_max, 2))
    return sorted(set(ticks))


# --- MOTOR CVM DADOS ABERTOS (DFP + ITR) ---
_CVM_DRE_CODES = {"3.01", "3.03", "3.05", "3.11", "3.11.01", "3.13"}
_CVM_BPA_CODES = {"1.01.01", "1.01.02"}
_CVM_BPP_CODES = {"2.01.04", "2.02.01", "2.03", "2.03.09", "2.07", "2.07.01", "2.07.02"}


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
    if "construcao civil" in s:
        return "Construção Civil"
    if "imobiliari" in s or "exploracao de imoveis" in s or "shopping" in s:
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


def _ler_e_consolidar_cvm_zip(
    zf: zipfile.ZipFile,
    padrao_ind: str,
    padrao_con: str,
    tipo_doc: str,
    eh_fluxo: bool = False,
) -> dict[tuple[str, str], dict]:
    """Lê e consolida CSVs da CVM em streaming linha a linha (baixo uso de RAM)."""
    out: dict[tuple[str, str], dict] = {}
    nomes_zip = zf.namelist()
    for prioridade, padrao_nome in ((1, padrao_ind), (2, padrao_con)):
        alvos = [n for n in nomes_zip if padrao_nome in n and n.lower().endswith(".csv")]
        if not alvos:
            continue
        best_ranks: dict[tuple[str, str], dict[str, tuple[float, int]]] = {}
        with zf.open(alvos[0]) as f_raw:
            txt_f = io.TextIOWrapper(f_raw, encoding="latin-1", errors="replace", newline="")
            reader = csv.reader(txt_f, delimiter=";")
            try:
                header = next(reader)
            except StopIteration:
                continue
            col_idx = {c.strip(): i for i, c in enumerate(header)}
            i_cnpj = col_idx.get("CNPJ_CIA", -1)
            i_ver = col_idx.get("VERSAO", -1)
            i_ref = col_idx.get("DT_REFER", -1)
            i_ini = col_idx.get("DT_INI_EXERC", -1)
            i_fim = col_idx.get("DT_FIM_EXERC", -1)
            i_ord = col_idx.get("ORDEM_EXERC", -1)
            i_cd = col_idx.get("CD_CONTA", -1)
            i_ds = col_idx.get("DS_CONTA", -1)
            i_vl = col_idx.get("VL_CONTA", -1)
            i_esc = col_idx.get("ESCALA_MOEDA", -1)
            if i_cnpj < 0 or i_ref < 0 or i_cd < 0 or i_ds < 0 or i_vl < 0:
                continue
            tem_span = eh_fluxo and i_ini >= 0 and i_fim >= 0
            for row in reader:
                if not row:
                    continue
                if i_ord >= 0 and (i_ord >= len(row) or row[i_ord] != "ÚLTIMO"):
                    continue
                cd = row[i_cd].strip() if i_cd < len(row) else ""
                ds_raw = row[i_ds].strip() if i_ds < len(row) else ""
                ds_low = ds_raw.lower()
                if tipo_doc == "DRE":
                    ok = (cd in _CVM_DRE_CODES) or (
                        len(cd) <= 7
                        and cd.startswith("3.")
                        and ("lucro" in ds_low or "preju" in ds_low or "resultado líq" in ds_low or "resultado liq" in ds_low)
                    )
                elif tipo_doc == "BPA":
                    ok = cd in _CVM_BPA_CODES
                elif tipo_doc == "BPP":
                    ok = (cd in _CVM_BPP_CODES) or (
                        len(cd) <= 7
                        and cd.startswith("2.")
                        and ("patrimônio l" in ds_low or "patrimonio l" in ds_low)
                    )
                elif tipo_doc == "DFC_MI":
                    ok = cd.startswith("6.01") and ("deprecia" in ds_low or "amortiza" in ds_low or "exaust" in ds_low)
                else:
                    ok = False
                if not ok:
                    continue

                vl_s = row[i_vl].strip() if i_vl < len(row) else ""
                if not vl_s:
                    continue
                try:
                    vl = float(vl_s)
                except ValueError:
                    continue
                if not math.isfinite(vl):
                    continue
                if i_esc >= 0:
                    esc_s = row[i_esc].strip().upper() if i_esc < len(row) else ""
                    if esc_s == "MIL":
                        vl *= 1000.0
                else:
                    vl *= 1000.0

                versao = 1.0
                if i_ver >= 0 and i_ver < len(row):
                    vs = row[i_ver].strip()
                    if vs:
                        try:
                            vf = float(vs)
                            if math.isfinite(vf):
                                versao = vf
                        except ValueError:
                            pass

                span = 0
                if tem_span:
                    s_ini = row[i_ini].strip() if i_ini < len(row) else ""
                    s_fim = row[i_fim].strip() if i_fim < len(row) else ""
                    if len(s_ini) >= 10 and len(s_fim) >= 10:
                        try:
                            d_ini = date(int(s_ini[:4]), int(s_ini[5:7]), int(s_ini[8:10]))
                            d_fim = date(int(s_fim[:4]), int(s_fim[5:7]), int(s_fim[8:10]))
                            span = (d_fim - d_ini).days
                        except Exception:
                            span = 0

                cnpj = row[i_cnpj].strip() if i_cnpj < len(row) else ""
                dt_ref = row[i_ref].strip() if i_ref < len(row) else ""
                key = (cnpj, dt_ref)
                entry = out.get(key)
                if entry is None:
                    entry = {"_prio": prioridade, "contas": {}}
                    out[key] = entry
                    best_ranks[key] = {}
                elif prioridade < entry["_prio"]:
                    continue
                elif prioridade > entry["_prio"]:
                    entry = {"_prio": prioridade, "contas": {}}
                    out[key] = entry
                    best_ranks[key] = {}

                ranks_k = best_ranks.setdefault(key, {})
                rank_cur = (versao, span)
                prev_rank = ranks_k.get(cd)
                if prev_rank is None or rank_cur >= prev_rank:
                    ranks_k[cd] = rank_cur
                    entry["contas"][cd] = (ds_raw, vl)
        best_ranks.clear()
    return out


def _extrair_metricas_periodo(dre_c: dict, bpa_c: dict, bpp_c: dict, dfc_c: dict) -> dict | None:
    def _val(contas: dict, cd: str) -> float | None:
        it = contas.get(cd)
        return it[1] if it is not None else None

    def _ds(contas: dict, cd: str) -> str:
        it = contas.get(cd)
        return it[0].lower() if it is not None else ""

    rec = _val(dre_c, "3.01")
    lbr = _val(dre_c, "3.03")
    ebit = _val(dre_c, "3.05")

    lliq = None
    for cand_ll in ("3.11", "3.13", "3.11.01"):
        if cand_ll in dre_c:
            ds_ll = _ds(dre_c, cand_ll)
            if any(k in ds_ll for k in ("lucro", "preju", "resultado")):
                lliq = _val(dre_c, cand_ll)
                break
    if lliq is None:
        for cd_k, (ds_k, vl_k) in dre_c.items():
            d_low = ds_k.lower()
            if "lucro" in d_low or "preju" in d_low:
                if "consolidado" in d_low or "do período" in d_low or "do periodo" in d_low:
                    lliq = vl_k
                    break

    if rec is None and lliq is None and not bpp_c:
        return None

    # Patrimônio Líquido (compatível com empresas padrão 2.03 e bancos IFRS 9 2.07)
    patr = None
    # 1) Conta específica "Patrimônio Líquido Atribuído aos Controladores" (ex: 2.07.01)
    for cd_k, (ds_k, vl_k) in sorted(bpp_c.items()):
        d_low = ds_k.lower()
        if ("patrimônio l" in d_low or "patrimonio l" in d_low) and ("controlador" in d_low) and ("não" not in d_low and "nao" not in d_low):
            patr = vl_k
            break
    # 2) Conta 2.07 ou 2.03 desde que a descrição seja de fato Patrimônio Líquido (não Provisões)
    if patr is None:
        for cd_base, cd_nc in (("2.07", "2.07.02"), ("2.03", "2.03.09")):
            if cd_base in bpp_c and "patrim" in _ds(bpp_c, cd_base):
                pl_tot = _val(bpp_c, cd_base)
                pl_nc = _val(bpp_c, cd_nc)
                if pl_nc is not None and "não control" in _ds(bpp_c, cd_nc).replace("nao", "não"):
                    patr = pl_tot - pl_nc
                else:
                    patr = pl_tot
                break
    # 3) Fallback por descrição contendo patrimônio líquido
    if patr is None:
        for cd_k, (ds_k, vl_k) in sorted(bpp_c.items()):
            d_low = ds_k.lower()
            if ("patrimônio l" in d_low or "patrimonio l" in d_low) and ("não control" not in d_low and "nao control" not in d_low):
                patr = vl_k
                break

    # Dívida Líquida = (Empréstimos & Financiamentos CP + LP, que já incluem arrendamentos na CVM) - (Caixa + Aplicações)
    div_cp = _val(bpp_c, "2.01.04")
    div_lp = _val(bpp_c, "2.02.01")
    cx1 = _val(bpa_c, "1.01.01")
    cx2 = _val(bpa_c, "1.01.02")
    div_liq = None
    if div_cp is not None or div_lp is not None:
        div_bruta = (div_cp or 0.0) + (div_lp or 0.0)
        disp = (cx1 or 0.0) + (cx2 or 0.0)
        div_liq = div_bruta - disp

    # Depreciação & Amortização (DFC_MI) evitando dupla contagem entre conta pai e conta filha
    da = None
    if dfc_c:
        cods_ord = sorted(dfc_c.keys(), key=lambda x: (len(x), x))
        mantidos = []
        for c in cods_ord:
            if not any(c.startswith(m + ".") for m in mantidos):
                mantidos.append(c)
        soma_da = sum(dfc_c[c][1] for c in mantidos)
        if soma_da < 0 and ebit is not None and ebit > 0:
            soma_da = abs(soma_da)
        da = soma_da

    ebitda = (ebit + da) if (ebit is not None and da is not None) else None

    return {
        "rec": rec,
        "lbr": lbr,
        "ebit": ebit,
        "lliq": lliq,
        "patr": patr,
        "div_liq": div_liq,
        "da": da,
        "ebitda": ebitda,
    }


@st.cache_data(ttl=86400, show_spinner=False, max_entries=10)
def carregar_cvm_doc_ano(tipo: str, ano: int) -> dict[tuple[str, str], dict]:
    """Baixa (em disco) e resume DFP ou ITR de um ano da CVM por (CNPJ_CIA, DT_REFER)."""
    base = "DFP" if tipo == "DFP" else "ITR"
    url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{base}/DADOS/{tipo.lower()}_cia_aberta_{ano}.zip"
    tmp_path = None
    try:
        with requests.get(url, headers=HEADERS, timeout=45, stream=True) as resp:
            if resp.status_code != 200:
                return {}
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                tmp_path = tf.name
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        tf.write(chunk)

        with zipfile.ZipFile(tmp_path) as zf:
            pref = f"{tipo.lower()}_cia_aberta"
            dre_m = _ler_e_consolidar_cvm_zip(zf, f"{pref}_DRE_ind", f"{pref}_DRE_con", "DRE", eh_fluxo=True)
            bpa_m = _ler_e_consolidar_cvm_zip(zf, f"{pref}_BPA_ind", f"{pref}_BPA_con", "BPA", eh_fluxo=False)
            bpp_m = _ler_e_consolidar_cvm_zip(zf, f"{pref}_BPP_ind", f"{pref}_BPP_con", "BPP", eh_fluxo=False)
            dfc_m = _ler_e_consolidar_cvm_zip(zf, f"{pref}_DFC_MI_ind", f"{pref}_DFC_MI_con", "DFC_MI", eh_fluxo=True)

        chaves = set(dre_m.keys()) | set(bpp_m.keys())
        resumo: dict[tuple[str, str], dict] = {}
        for k in chaves:
            met = _extrair_metricas_periodo(
                dre_m.get(k, {}).get("contas", {}),
                bpa_m.get(k, {}).get("contas", {}),
                bpp_m.get(k, {}).get("contas", {}),
                dfc_m.get(k, {}).get("contas", {}),
            )
            if met is not None:
                resumo[k] = met
        dre_m.clear()
        bpa_m.clear()
        bpp_m.clear()
        dfc_m.clear()
        gc.collect()
        return resumo
    except Exception:
        return {}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def buscar_dados_cvm_empresa(ticker: str, det_fund: dict) -> tuple[dict[int, dict], dict | None]:
    """Retorna (anuais_por_ano, ttm_cvm) direto da CVM em R$ (processamento sequencial com baixo uso de RAM)."""
    mapa_tk, _ = carregar_mapa_cvm_tickers()
    cnpj = mapa_tk.get(ticker)
    if not cnpj:
        return {}, None

    ano_atual = datetime.now(BRT).year
    anos_dfp = list(range(ano_atual - 4, ano_atual))

    anuais: dict[int, dict] = {}
    for a_dfp in anos_dfp:
        dados_ano = carregar_cvm_doc_ano("DFP", a_dfp)
        for (c_cnpj, dt_ref), met in dados_ano.items():
            if c_cnpj == cnpj:
                yr = int(str(dt_ref)[:4])
                anuais[yr] = met

    if not anuais:
        return {}, None

    ult_yr = max(anuais.keys())
    if ult_yr + 1 == ano_atual:
        itr_curr = carregar_cvm_doc_ano("ITR", ano_atual)
        itr_prev = carregar_cvm_doc_ano("ITR", ano_atual - 1)
    else:
        itr_curr = carregar_cvm_doc_ano("ITR", ult_yr + 1)
        itr_prev = carregar_cvm_doc_ano("ITR", ult_yr)

    # TTM via CVM: DFP(último_ano) + ITR_atual - ITR_mesmo_trimestre_ano_anterior
    ttm_cvm = None

    datas_curr = sorted([dt_ref for (c_cnpj, dt_ref) in itr_curr.keys() if c_cnpj == cnpj])
    if datas_curr:
        dt_ult_itr = datas_curr[-1]
        mm_dd = dt_ult_itr[4:]
        dt_prev_itr = f"{ult_yr}{mm_dd}"
        met_curr = itr_curr.get((cnpj, dt_ult_itr))
        met_prev = itr_prev.get((cnpj, dt_prev_itr))
        met_dfp = anuais.get(ult_yr)

        if met_curr and met_prev and met_dfp:
            def _ttm_flow(k: str) -> float | None:
                v_dfp, v_c, v_p = met_dfp.get(k), met_curr.get(k), met_prev.get(k)
                if v_dfp is not None and v_c is not None and v_p is not None:
                    return v_dfp + v_c - v_p
                return None

            ebit_ttm = _ttm_flow("ebit")
            da_ttm = _ttm_flow("da")
            ebitda_ttm = (ebit_ttm + da_ttm) if (ebit_ttm is not None and da_ttm is not None) else _ttm_flow("ebitda")
            ttm_cvm = {
                "dt_ref": dt_ult_itr,
                "rec": _ttm_flow("rec"),
                "lbr": _ttm_flow("lbr"),
                "lliq": _ttm_flow("lliq"),
                "ebitda": ebitda_ttm,
                "patr": met_curr.get("patr"),
                "div_liq": met_curr.get("div_liq"),
                "ytd_rec": met_curr.get("rec"),
                "ytd_lbr": met_curr.get("lbr"),
                "ytd_lliq": met_curr.get("lliq"),
                "ytd_ebitda": met_curr.get("ebitda"),
            }

    return anuais, ttm_cvm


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


def _fetch_yf(ticker: str) -> tuple[str, dict]:
    try:
        tk = yf.Ticker(f"{ticker}.SA")
        info = tk.info or {}
        nome = limpar_nome_empresa(info.get("shortName", ""), info.get("longName", ""), ticker)

        cot_yf = None
        fi = None
        fi_pc = None
        try:
            fi = tk.fast_info
            if fi:
                cot_yf = fi.get("lastPrice") or fi.get("regularMarketPrice")
                fi_pc = fi.get("previousClose") or fi.get("regularMarketPreviousClose")
        except Exception:
            pass
        if not cot_yf:
            cot_yf = info.get("currentPrice") or info.get("regularMarketPrice")
        if not fi_pc:
            fi_pc = info.get("previousClose") or info.get("regularMarketPreviousClose")

        ifr_14 = None
        mm20 = None
        mm50 = None
        mm200 = None
        mm20_incl_pos = None
        dist_mm20_pct = None
        dist_mm50_pct = None
        dist_mm200_pct = None
        dist_max_52s_pct = None
        razao_volume = None
        var_dia_pct = None
        ret_5d_pct = None
        ret_30d_pct = None

        try:
            hist_1y = tk.history(period="1y", interval="1d", auto_adjust=False)
            # Split/grupamento no último ano distorce MMs, retornos e força relativa: refaz com preço ajustado
            if hist_1y is not None and not hist_1y.empty and "Close" in hist_1y.columns:
                _c_chk = hist_1y["Close"].dropna()
                _r_chk = (_c_chk / _c_chk.shift(1)).dropna()
                if len(_r_chk) and (float(_r_chk.max()) > 2.5 or float(_r_chk.min()) < 0.4):
                    _hist_adj = tk.history(period="1y", interval="1d", auto_adjust=True)
                    if _hist_adj is not None and not _hist_adj.empty and "Close" in _hist_adj.columns:
                        hist_1y = _hist_adj
            if hist_1y is not None and not hist_1y.empty and "Close" in hist_1y.columns:
                close_s = hist_1y["Close"].dropna()
                if not cot_yf and not close_s.empty:
                    cot_yf = float(close_s.iloc[-1])

                px_ref = float(cot_yf) if cot_yf else (float(close_s.iloc[-1]) if not close_s.empty else None)

                if not close_s.empty and px_ref and px_ref > 0:
                    idx_brt = _idx_para_brt_naive(close_s.index)
                    agora_brt = datetime.now(BRT)
                    hoje_brt_d = agora_brt.date()
                    ult_d_h = idx_brt[-1].date()
                    c_ult = float(close_s.iloc[-1])
                    c_ant = float(close_s.iloc[-2]) if len(close_s) >= 2 else None
                    prev_ref = None
                    if ult_d_h == hoje_brt_d:
                        prev_ref = c_ant
                    elif c_ant and abs(px_ref - c_ult) / c_ult <= 0.0005 and (hoje_brt_d.weekday() >= 5 or agora_brt.hour < 10):
                        prev_ref = c_ant
                    elif fi_pc and float(fi_pc) > 0:
                        fi_pc_f = float(fi_pc)
                        if c_ant and abs(fi_pc_f - c_ant) <= max(0.03, c_ant * 0.005):
                            prev_ref = c_ant
                        elif abs(fi_pc_f - c_ult) <= max(0.03, c_ult * 0.005):
                            prev_ref = c_ult
                        else:
                            prev_ref = fi_pc_f
                    else:
                        prev_ref = c_ult
                    if prev_ref and prev_ref > 0:
                        var_dia_pct = ((px_ref / prev_ref) - 1.0) * 100.0

                    if len(close_s) >= 6 and float(close_s.iloc[-6]) > 0:
                        ret_5d_pct = ((px_ref / float(close_s.iloc[-6])) - 1.0) * 100.0
                    if len(close_s) >= 22 and float(close_s.iloc[-22]) > 0:
                        ret_30d_pct = ((px_ref / float(close_s.iloc[-22])) - 1.0) * 100.0

                if len(close_s) >= 15:
                    delta = close_s.diff().dropna()
                    gain = delta.clip(lower=0.0)
                    loss = (-delta).clip(lower=0.0)
                    avg_gain = float(gain.iloc[:14].mean())
                    avg_loss = float(loss.iloc[:14].mean())
                    for g_val, l_val in zip(gain.iloc[14:], loss.iloc[14:]):
                        avg_gain = (avg_gain * 13.0 + float(g_val)) / 14.0
                        avg_loss = (avg_loss * 13.0 + float(l_val)) / 14.0
                    if avg_loss == 0.0:
                        ifr_14 = 100.0 if avg_gain > 0.0 else 50.0
                    else:
                        rs = avg_gain / avg_loss
                        ifr_14 = 100.0 - (100.0 / (1.0 + rs))

                if len(close_s) >= 20:
                    mm20 = float(close_s.tail(20).mean())
                    if px_ref and mm20 > 0:
                        dist_mm20_pct = ((px_ref / mm20) - 1.0) * 100.0
                    if len(close_s) >= 25:
                        mm20_prev = float(close_s.iloc[-25:-5].mean())
                        mm20_incl_pos = mm20 > mm20_prev
                if len(close_s) >= 50:
                    mm50 = float(close_s.tail(50).mean())
                    if px_ref and mm50 > 0:
                        dist_mm50_pct = ((px_ref / mm50) - 1.0) * 100.0
                if len(close_s) >= 200:
                    mm200 = float(close_s.tail(200).mean())
                    if px_ref and mm200 > 0:
                        dist_mm200_pct = ((px_ref / mm200) - 1.0) * 100.0

                high_s = hist_1y["High"].dropna() if "High" in hist_1y.columns else pd.Series(dtype=float)
                max_52s = float(high_s.max()) if not high_s.empty else (float(close_s.max()) if not close_s.empty else None)
                if px_ref and max_52s and max_52s > 0:
                    dist_max_52s_pct = ((px_ref / max_52s) - 1.0) * 100.0

                if "Volume" in hist_1y.columns:
                    vol_s = hist_1y["Volume"].dropna()
                    # O candle de hoje é parcial durante o pregão e subestima a média de 5 dias
                    if len(vol_s):
                        _agora_v = datetime.now(BRT)
                        if _idx_para_brt_naive(vol_s.index)[-1].date() == _agora_v.date() and _agora_v.hour < 18:
                            vol_s = vol_s.iloc[:-1]
                    if len(vol_s) >= 60:
                        vol_5d = float(vol_s.tail(5).mean())
                        vol_60d = float(vol_s.tail(60).mean())
                        if vol_60d > 0:
                            razao_volume = vol_5d / vol_60d
        except Exception:
            pass

        fin_curr = (info.get("financialCurrency") or "BRL").upper()
        fx_atual_yf = 1.0
        if fin_curr != "BRL":
            fx_s_yf = buscar_cambio_brl(fin_curr)
            if not fx_s_yf.empty:
                fx_atual_yf = float(fx_s_yf.iloc[-1])

        lpa = info.get("trailingEps") if fin_curr == "BRL" else None
        vpa = info.get("bookValue") if fin_curr == "BRL" else None
        roe_raw = info.get("returnOnEquity")
        roe = (roe_raw * 100) if roe_raw is not None else None

        mktcap_yf = info.get("marketCap")
        tot_debt_raw = info.get("totalDebt")
        tot_cash_raw = info.get("totalCash")
        ebitda_raw = info.get("ebitda")
        fcf_raw = info.get("freeCashflow")
        fco_raw = info.get("operatingCashflow")
        earn_g_raw = info.get("earningsGrowth")
        gross_m_raw = info.get("grossMargins")

        div_liq_ebitda_yf = None
        div_liq_fco_yf = None
        div_liq_mktcap_ratio = None
        fcf_yield_yf = None
        if tot_debt_raw is not None and tot_cash_raw is not None:
            div_liq_brl = (float(tot_debt_raw) - float(tot_cash_raw)) * fx_atual_yf
            if ebitda_raw is not None and float(ebitda_raw) > 0:
                ebitda_brl = float(ebitda_raw) * fx_atual_yf
                div_liq_ebitda_yf = div_liq_brl / ebitda_brl
            if fco_raw is not None and float(fco_raw) > 0:
                fco_brl = float(fco_raw) * fx_atual_yf
                div_liq_fco_yf = div_liq_brl / fco_brl
            if mktcap_yf is not None and float(mktcap_yf) > 0:
                div_liq_mktcap_ratio = div_liq_brl / float(mktcap_yf)
        if fcf_raw is not None and mktcap_yf is not None and float(mktcap_yf) > 0:
            fcf_yield_yf = ((float(fcf_raw) * fx_atual_yf) / float(mktcap_yf)) * 100.0
        cresc_lucro_yf = (float(earn_g_raw) * 100.0) if earn_g_raw is not None else None
        marg_bruta_yf = (float(gross_m_raw) * 100.0) if gross_m_raw is not None else None

        divs = tk.dividends
        dpa_12m = None
        dpa_med_6a = None
        anos_hist = 0
        anos_divs_consec = 0
        meses_dividendos: list[int] = []

        if divs is not None and not divs.empty:
            divs.index = pd.to_datetime(divs.index).tz_localize(None)
            hoje = pd.Timestamp.now().tz_localize(None)
            dpa_12m = float(divs[divs.index >= (hoje - timedelta(days=365))].sum())
            ano_atual = hoje.year
            anos_validos_5a = [a for a in range(ano_atual - 5, ano_atual)]
            divs_5a = divs[divs.index.year.isin(anos_validos_5a)]
            if not divs_5a.empty:
                por_ano = divs_5a.groupby(divs_5a.index.year).sum()
                anos_hist = len(por_ano)
                ano_min_div = int(por_ano.index.min())
                serie_anos = sorted([float(por_ano.get(a, 0.0)) for a in anos_validos_5a if a >= ano_min_div])
                if len(serie_anos) >= 3:
                    aparados = serie_anos[1:-1]
                    dpa_med_6a = float(sum(aparados) / len(aparados))
                elif serie_anos:
                    dpa_med_6a = float(sum(serie_anos) / len(serie_anos))
                else:
                    dpa_med_6a = float(por_ano.median())

            divs_pos = divs[divs > 0]
            if not divs_pos.empty:
                divs_4a = divs_pos[divs_pos.index >= (hoje - timedelta(days=365 * 4))]
                if not divs_4a.empty:
                    meses_dividendos = sorted({int(m) for m in divs_4a.index.month})
                anos_com_div = {int(y) for y in divs_pos.index.year}
                yr_chk = ano_atual if ano_atual in anos_com_div else (ano_atual - 1)
                while yr_chk in anos_com_div:
                    anos_divs_consec += 1
                    yr_chk -= 1

        payout = info.get("payoutRatio")
        div_rate = info.get("dividendRate")
        if lpa and lpa > 0 and payout and 0 < payout <= 1.2:
            dpa_proj = float(lpa * min(payout, 1.0))
        elif div_rate and div_rate > 0:
            dpa_proj = float(div_rate)
        elif dpa_12m is not None:
            dpa_proj = dpa_12m
        else:
            dpa_proj = None

        return ticker, {
            "nome": nome,
            "cotacao_yf": float(cot_yf) if cot_yf else None,
            "var_dia_pct": float(var_dia_pct) if var_dia_pct is not None else None,
            "ret_5d_pct": float(ret_5d_pct) if ret_5d_pct is not None else None,
            "ret_30d_pct": float(ret_30d_pct) if ret_30d_pct is not None else None,
            "lpa_yf": float(lpa) if lpa is not None else None,
            "vpa_yf": float(vpa) if vpa is not None else None,
            "roe_yf": float(roe) if roe is not None else None,
            "div_liq_ebitda_yf": float(div_liq_ebitda_yf) if div_liq_ebitda_yf is not None else None,
            "div_liq_fco_yf": float(div_liq_fco_yf) if div_liq_fco_yf is not None else None,
            "div_liq_mktcap_ratio": float(div_liq_mktcap_ratio) if div_liq_mktcap_ratio is not None else None,
            "fcf_yield_yf": float(fcf_yield_yf) if fcf_yield_yf is not None else None,
            "cresc_lucro_yf": float(cresc_lucro_yf) if cresc_lucro_yf is not None else None,
            "marg_bruta_yf": float(marg_bruta_yf) if marg_bruta_yf is not None else None,
            "dpa_12m_yf": float(dpa_12m) if dpa_12m is not None else None,
            "dpa_med_6a": float(dpa_med_6a) if dpa_med_6a is not None else None,
            "anos_hist": anos_hist,
            "anos_divs_consec": anos_divs_consec,
            "meses_dividendos": meses_dividendos,
            "dpa_proj": float(dpa_proj) if dpa_proj is not None else None,
            "ifr_14": float(ifr_14) if ifr_14 is not None else None,
            "mm20": float(mm20) if mm20 is not None else None,
            "mm50": float(mm50) if mm50 is not None else None,
            "mm200": float(mm200) if mm200 is not None else None,
            "mm20_incl_pos": mm20_incl_pos,
            "dist_mm20_pct": float(dist_mm20_pct) if dist_mm20_pct is not None else None,
            "dist_mm50_pct": float(dist_mm50_pct) if dist_mm50_pct is not None else None,
            "dist_mm200_pct": float(dist_mm200_pct) if dist_mm200_pct is not None else None,
            "dist_max_52s_pct": float(dist_max_52s_pct) if dist_max_52s_pct is not None else None,
            "razao_volume": float(razao_volume) if razao_volume is not None else None,
        }
    except Exception:
        return ticker, {}

def buscar_yahoo_lote(tickers_tuple: tuple[str, ...], _v: int = 2, on_step=None) -> dict[str, dict]:
    if not tickers_tuple:
        return {}
    resultados: dict[str, dict] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for tk in tickers_tuple:
        if tk in vistos:
            continue
        vistos.add(tk)
        cached = _CACHE_YF.get(tk)
        if cached is not _CACHE_MISS:
            resultados[tk] = cached
        else:
            faltantes.append(tk)

    if faltantes:
        def _worker_yf(tk_f: str, cancel_ev: threading.Event):
            if cancel_ev.is_set():
                return None
            res = _fetch_yf(tk_f)
            if cancel_ev.is_set():
                return None
            return res

        def _on_item_yf(res):
            ticker, dados = res
            _CACHE_YF.set(ticker, dados)
            resultados[ticker] = dados
            if on_step:
                on_step()

        _executar_lote_cancelavel(faltantes, _worker_yf, max_workers=4, on_item=_on_item_yf)
        gc.collect()
    return resultados


def _fetch_yf_leve(ticker: str) -> tuple[str, dict]:
    try:
        tk = yf.Ticker(f"{ticker}.SA")
        ano_ini = datetime.now(BRT).year - 5
        hist = tk.history(start=f"{ano_ini}-01-01", interval="1d", actions=True, auto_adjust=False)
        if hist is None or hist.empty or "Close" not in hist.columns:
            return ticker, {}

        close_s = hist["Close"].dropna()
        cot_yf = float(close_s.iloc[-1]) if not close_s.empty else None
        var_dia_pct = None
        if len(close_s) >= 2 and cot_yf and cot_yf > 0:
            idx_brt = _idx_para_brt_naive(close_s.index)
            agora_brt = datetime.now(BRT)
            hoje_brt_d = agora_brt.date()
            ult_d_h = idx_brt[-1].date()
            c_ult = float(close_s.iloc[-1])
            c_ant = float(close_s.iloc[-2])
            prev_ref = c_ant
            if ult_d_h < hoje_brt_d and hoje_brt_d.weekday() < 5 and agora_brt.hour >= 10:
                try:
                    fi = tk.fast_info
                    if fi:
                        fi_pc = fi.get("previousClose") or fi.get("regularMarketPreviousClose")
                        if fi_pc and float(fi_pc) > 0 and abs(float(fi_pc) - c_ult) <= max(0.03, c_ult * 0.005):
                            prev_ref = float(fi_pc)
                except Exception:
                    pass
            if prev_ref and prev_ref > 0:
                var_dia_pct = ((c_ult / prev_ref) - 1.0) * 100.0

        dpa_12m = None
        dpa_med_6a = None
        anos_hist = 0
        anos_divs_consec = 0
        if "Dividends" in hist.columns:
            divs = hist["Dividends"]
            divs = divs[divs > 0]
            if not divs.empty:
                divs.index = pd.to_datetime(divs.index).tz_localize(None)
                hoje = pd.Timestamp.now().tz_localize(None)
                dpa_12m = float(divs[divs.index >= (hoje - timedelta(days=365))].sum())
                ano_atual = hoje.year
                anos_validos_5a = [a for a in range(ano_atual - 5, ano_atual)]
                divs_5a = divs[divs.index.year.isin(anos_validos_5a)]
                if not divs_5a.empty:
                    por_ano = divs_5a.groupby(divs_5a.index.year).sum()
                    anos_hist = len(por_ano)
                    ano_min_div = int(por_ano.index.min())
                    serie_anos = sorted([float(por_ano.get(a, 0.0)) for a in anos_validos_5a if a >= ano_min_div])
                    if len(serie_anos) >= 3:
                        aparados = serie_anos[1:-1]
                        dpa_med_6a = float(sum(aparados) / len(aparados))
                    elif serie_anos:
                        dpa_med_6a = float(sum(serie_anos) / len(serie_anos))
                    else:
                        dpa_med_6a = float(por_ano.median())
                anos_com_div = {int(y) for y in divs.index.year}
                yr_chk = ano_atual if ano_atual in anos_com_div else (ano_atual - 1)
                while yr_chk in anos_com_div:
                    anos_divs_consec += 1
                    yr_chk -= 1

        del hist, tk
        return ticker, {
            "cotacao_yf": cot_yf,
            "var_dia_pct": float(var_dia_pct) if var_dia_pct is not None else None,
            "dpa_12m_yf": float(dpa_12m) if dpa_12m is not None else None,
            "dpa_med_6a": float(dpa_med_6a) if dpa_med_6a is not None else None,
            "anos_hist": anos_hist,
            "anos_divs_consec": anos_divs_consec,
        }
    except Exception:
        return ticker, {}


def buscar_yahoo_leve_lote(tickers_tuple: tuple[str, ...], on_step=None) -> dict[str, dict]:
    if not tickers_tuple:
        return {}
    resultados: dict[str, dict] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for tk in tickers_tuple:
        if tk in vistos:
            continue
        vistos.add(tk)
        full_c = _CACHE_YF.get(tk)
        if full_c is not _CACHE_MISS and full_c:
            resultados[tk] = full_c
            continue
        cached = _CACHE_YF_LEVE.get(tk)
        if cached is not _CACHE_MISS:
            resultados[tk] = cached
        else:
            faltantes.append(tk)

    if faltantes:
        def _worker_yf_leve(tk_f: str, cancel_ev: threading.Event):
            if cancel_ev.is_set():
                return None
            res = _fetch_yf_leve(tk_f)
            if cancel_ev.is_set():
                return None
            return res

        def _on_item_yf_leve(res):
            ticker, dados = res
            _CACHE_YF_LEVE.set(ticker, dados, ttl=None if dados else TTL_FALHA_YAHOO)
            resultados[ticker] = dados
            if on_step:
                on_step()

        _executar_lote_cancelavel(faltantes, _worker_yf_leve, max_workers=4, on_item=_on_item_yf_leve)
        gc.collect()
    return resultados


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


@st.cache_data(ttl=43200, show_spinner=False, max_entries=2)
def buscar_yield_exigido_bazin() -> float:
    """Retorna Yield exigido para Bazin Dinâmico entre 6,0% e 7,5% (NTN-B 10a + 1,0%)."""
    try:
        _, selic_aa = buscar_historico_selic_bcb()
        if selic_aa and selic_aa > 0:
            ntnb_est = 0.045 + max(0.0, (float(selic_aa) - 10.0) * 0.004)
            return max(0.060, min(0.075, ntnb_est + 0.010))
    except Exception:
        pass
    return 0.065


def _recortar_ohlcv_periodo(df: pd.DataFrame, periodo_label: str) -> pd.DataFrame:
    ult_d_ref = df.index.normalize().max()
    hoje_brt_ts = pd.Timestamp(datetime.now(BRT).date())
    ref_corte = max(ult_d_ref, hoje_brt_ts)
    offsets_per = {
        "30 D": pd.DateOffset(days=30),
        "6 M": pd.DateOffset(days=182),
        "1 A": pd.DateOffset(days=365),
        "5 A": pd.DateOffset(days=1825),
        "10 A": pd.DateOffset(days=3650),
        "15 A": pd.DateOffset(days=5475),
    }
    if periodo_label == "YTD":
        return df[df.index.normalize() >= pd.Timestamp(year=ref_corte.year, month=1, day=1)]
    if periodo_label in offsets_per:
        dt_corte = ref_corte - offsets_per[periodo_label]
        sub_corte = df[df.index.normalize() >= dt_corte]
        if not sub_corte.empty:
            return sub_corte
    return df


def _buscar_ohlcv_preco_base(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    _v: int = 4,
) -> pd.DataFrame:
    cache_key = (ticker.upper(), periodo_label, bool(ajustada), _v)
    cached = _CACHE_OHLCV.get(cache_key)
    if cached is not _CACHE_MISS:
        return cached

    tk = yf.Ticker(f"{ticker}.SA")
    eh_intraday = periodo_label in ("1 D", "7 D")

    if periodo_label == "1 D":
        df = tk.history(period="5d", interval="5m", auto_adjust=False)
        if df is not None and not df.empty:
            df.index = _idx_para_brt_naive(df.index)
            df = df[df.index.date == df.index.date[-1]]
    elif periodo_label == "7 D":
        df = tk.history(period="1mo", interval="15m", auto_adjust=ajustada)
        if df is not None and not df.empty:
            df.index = _idx_para_brt_naive(df.index)
            df = df[df.index >= (df.index.max().normalize() - timedelta(days=6))]
    else:
        mapa_fetch = {"30 D": "3mo", "6 M": "1y", "YTD": "2y", "1 A": "2y", "5 A": "10y", "10 A": "max", "15 A": "max"}
        df = tk.history(period=mapa_fetch.get(periodo_label, "2y"), interval="1d", auto_adjust=ajustada)
        if df is not None and not df.empty:
            df.index = _idx_para_brt_naive(df.index)

    if df is None or df.empty or "Close" not in df.columns:
        empty_df = pd.DataFrame()
        _CACHE_OHLCV.set(cache_key, empty_df)
        return empty_df

    cols_ok = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]
    df = df[cols_ok].dropna(subset=["Close"]).copy()
    if df.empty:
        _CACHE_OHLCV.set(cache_key, df)
        return df

    # Sincroniza pregões recentes caso o endpoint diário (1d) do Yahoo esteja 1+ dia atrasado
    if not eh_intraday:
        try:
            df_5d = tk.history(period="5d", interval="15m", auto_adjust=ajustada)
            if df_5d is not None and not df_5d.empty and "Close" in df_5d.columns:
                df_5d.index = _idx_para_brt_naive(df_5d.index)
                ult_data_df = df.index.normalize().max()
                dias_novos = sorted({d for d in df_5d.index.normalize() if d > ult_data_df})
                for d_n in dias_novos:
                    sub_d = df_5d[df_5d.index.normalize() == d_n].dropna(subset=["Close"])
                    if not sub_d.empty:
                        nova_linha = {
                            "Open": float(sub_d["Open"].iloc[0]) if "Open" in sub_d.columns else float(sub_d["Close"].iloc[0]),
                            "High": float(sub_d["High"].max()) if "High" in sub_d.columns else float(sub_d["Close"].max()),
                            "Low": float(sub_d["Low"].min()) if "Low" in sub_d.columns else float(sub_d["Close"].min()),
                            "Close": float(sub_d["Close"].iloc[-1]),
                            "Volume": float(sub_d["Volume"].sum()) if "Volume" in sub_d.columns else 0.0,
                        }
                        df.loc[d_n] = {k: nova_linha[k] for k in df.columns}
        except Exception:
            pass
        df = _recortar_ohlcv_periodo(df.sort_index(), periodo_label)

    df = df.sort_index()
    _CACHE_OHLCV.set(cache_key, df)
    return df


def buscar_ohlcv_preco(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    cot_live: float | None = None,
    _v: int = 4,
) -> pd.DataFrame:
    df_base = _buscar_ohlcv_preco_base(ticker, periodo_label, ajustada, _v=_v)
    if df_base is None or df_base.empty:
        return pd.DataFrame()
    df = df_base.copy()
    eh_intraday = periodo_label in ("1 D", "7 D")

    if cot_live and float(cot_live) > 0.0:
        cot_f = float(cot_live)
        if not eh_intraday:
            ult_data_df = df.index.normalize().max()
            dt_fund_ts = None
            try:
                det_f = buscar_detalhes_fundamentus(ticker)
                dt_str_f = (det_f.get("Data últ cot") or "").strip()
                if dt_str_f:
                    dt_fund_ts = pd.to_datetime(dt_str_f, format="%d/%m/%Y", errors="coerce")
            except Exception:
                dt_fund_ts = None

            if dt_fund_ts is not None and pd.notna(dt_fund_ts) and dt_fund_ts > ult_data_df:
                nova_l = {"Open": cot_f, "High": cot_f, "Low": cot_f, "Close": cot_f, "Volume": 0.0}
                df.loc[dt_fund_ts] = {k: nova_l[k] for k in df.columns}
                df = _recortar_ohlcv_periodo(df.sort_index(), periodo_label)
            elif abs(float(df["Close"].iloc[-1]) - cot_f) > 0.001:
                idx_ult = df.index[-1]
                df.loc[idx_ult, "Close"] = cot_f
                if "High" in df.columns:
                    df.loc[idx_ult, "High"] = max(float(df.loc[idx_ult, "High"]), cot_f)
                if "Low" in df.columns:
                    df.loc[idx_ult, "Low"] = min(float(df.loc[idx_ult, "Low"]), cot_f)
        else:
            if abs(float(df["Close"].iloc[-1]) - cot_f) > 0.001:
                idx_ult = df.index[-1]
                df.loc[idx_ult, "Close"] = cot_f
                if "High" in df.columns:
                    df.loc[idx_ult, "High"] = max(float(df.loc[idx_ult, "High"]), cot_f)
                if "Low" in df.columns:
                    df.loc[idx_ult, "Low"] = min(float(df.loc[idx_ult, "Low"]), cot_f)

    return df.sort_index()


def buscar_historico_preco(
    ticker: str,
    periodo_label: str,
    ajustada: bool,
    cot_live: float | None = None,
) -> pd.Series:
    df = buscar_ohlcv_preco(ticker, periodo_label, ajustada, cot_live=cot_live)
    if df is None or df.empty or "Close" not in df.columns:
        return pd.Series(dtype=float)
    return df["Close"].dropna()


@st.cache_data(ttl=300, show_spinner=False, max_entries=60)
def buscar_prev_close_ativo(ticker: str, ref_date: date | None = None, ajustada: bool = False, _v: int = 2) -> float | None:
    try:
        tk = yf.Ticker(f"{ticker}.SA")
        h5 = tk.history(period="1mo", interval="1d", auto_adjust=ajustada)
        if h5 is not None and not h5.empty and "Close" in h5.columns:
            h5.index = _idx_para_brt_naive(h5.index)
            c5 = h5["Close"].dropna()
            if not c5.empty:
                alvo_d = ref_date or c5.index[-1].date()
                anteriores = c5[c5.index.date < alvo_d]
                if not anteriores.empty:
                    return float(anteriores.iloc[-1])
        if not ajustada:
            fi = tk.fast_info
            if fi:
                pc = fi.get("previousClose") or fi.get("regularMarketPreviousClose")
                if pc and float(pc) > 0:
                    return float(pc)
    except Exception:
        pass
    return None


@st.cache_data(ttl=1800, show_spinner=False, max_entries=25)
def buscar_serie_max_ajustada(ticker: str) -> pd.Series:
    tk = yf.Ticker(f"{ticker}.SA")
    df = tk.history(period="max", interval="1d", auto_adjust=True)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df["Close"].dropna()


_TABELA_IOF_RF = (
    0, 96, 93, 90, 86, 83, 80, 76, 73, 70, 66, 63, 60, 56, 53,
    50, 46, 43, 40, 36, 33, 30, 26, 23, 20, 16, 13, 10, 6, 3,
)


def _calc_impostos_renda_fixa(ganho_bruto: float, dias_corridos: int) -> tuple[float, float, float, float, float]:
    """Retorna (iof_val, ir_val, aliq_iof_pct, aliq_ir_pct, imposto_total)."""
    if ganho_bruto <= 0.0:
        if dias_corridos <= 180:
            aliq_ir = 22.5
        elif dias_corridos <= 360:
            aliq_ir = 20.0
        elif dias_corridos <= 720:
            aliq_ir = 17.5
        else:
            aliq_ir = 15.0
        return 0.0, 0.0, 0.0, aliq_ir, 0.0

    aliq_iof_pct = float(_TABELA_IOF_RF[dias_corridos]) if 0 <= dias_corridos < 30 else 0.0
    iof_val = ganho_bruto * (aliq_iof_pct / 100.0)
    base_ir = max(0.0, ganho_bruto - iof_val)

    if dias_corridos <= 180:
        aliq_ir_pct = 22.5
    elif dias_corridos <= 360:
        aliq_ir_pct = 20.0
    elif dias_corridos <= 720:
        aliq_ir_pct = 17.5
    else:
        aliq_ir_pct = 15.0

    ir_val = base_ir * (aliq_ir_pct / 100.0)
    return iof_val, ir_val, aliq_iof_pct, aliq_ir_pct, (iof_val + ir_val)


def buscar_historico_selic_bcb() -> tuple[pd.Series, float | None]:
    """Retorna (serie_selic_diaria_pct, selic_anual_atual_pct) via API SGS do Banco Central."""
    hoje_brt = datetime.now(BRT).date()
    cache_k = hoje_brt.isoformat()
    cached = _CACHE_SELIC.get(cache_k)
    if cached is not _CACHE_MISS:
        return cached

    janelas = [
        (hoje_brt - timedelta(days=365 * 16 + 30), hoje_brt - timedelta(days=365 * 8 + 1)),
        (hoje_brt - timedelta(days=365 * 8), hoje_brt),
    ]

    def _baixar_serie_sgs(cod_serie: int) -> pd.Series:
        regs = []
        for d_ini, d_fim in janelas:
            try:
                url = (
                    f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{cod_serie}/dados"
                    f"?formato=json&dataInicial={d_ini.strftime('%d/%m/%Y')}&dataFinal={d_fim.strftime('%d/%m/%Y')}"
                )
                with requests.get(url, headers=HEADERS, timeout=12) as resp:
                    if resp.status_code == 200:
                        js = resp.json()
                        if isinstance(js, list):
                            regs.extend(js)
            except Exception:
                continue
        if not regs:
            return pd.Series(dtype=float)
        df_s = pd.DataFrame(regs)
        if not {"data", "valor"}.issubset(df_s.columns):
            return pd.Series(dtype=float)
        df_s["dt"] = pd.to_datetime(df_s["data"], format="%d/%m/%Y", errors="coerce")
        df_s["val"] = pd.to_numeric(df_s["valor"], errors="coerce")
        df_s = df_s.dropna(subset=["dt", "val"]).drop_duplicates(subset=["dt"]).sort_values("dt")
        if df_s.empty:
            return pd.Series(dtype=float)
        return pd.Series(df_s["val"].values, index=pd.DatetimeIndex(df_s["dt"]))

    serie = _baixar_serie_sgs(11)
    if serie.empty:
        serie = _baixar_serie_sgs(12)

    selic_aa = None
    for cod_aa in (1178, 432):
        try:
            url_aa = (
                f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{cod_aa}/dados"
                f"?formato=json&dataInicial={(hoje_brt - timedelta(days=30)).strftime('%d/%m/%Y')}&dataFinal={hoje_brt.strftime('%d/%m/%Y')}"
            )
            with requests.get(url_aa, headers=HEADERS, timeout=8) as resp_aa:
                if resp_aa.status_code == 200:
                    arr_aa = resp_aa.json()
                    if isinstance(arr_aa, list) and arr_aa:
                        v_aa = float(arr_aa[-1]["valor"])
                        if v_aa > 0:
                            selic_aa = v_aa
                            break
        except Exception:
            continue

    if selic_aa is None and not serie.empty:
        r_ult = float(serie.iloc[-1]) / 100.0
        if r_ult > 0:
            selic_aa = ((1.0 + r_ult) ** 252.0 - 1.0) * 100.0

    res = (serie, selic_aa)
    _CACHE_SELIC.set(cache_k, res)
    return res

def _baixar_serie_sgs_bcb(cod_serie: int, anos: int = 16) -> pd.Series:
    hoje_brt = datetime.now(BRT).date()
    if anos > 8:
        meio = anos // 2
        janelas = [
            (hoje_brt - timedelta(days=365 * anos + 30), hoje_brt - timedelta(days=365 * meio + 1)),
            (hoje_brt - timedelta(days=365 * meio), hoje_brt),
        ]
    else:
        janelas = [(hoje_brt - timedelta(days=365 * anos + 30), hoje_brt)]
    regs = []
    for d_ini, d_fim in janelas:
        try:
            url = (
                f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{cod_serie}/dados"
                f"?formato=json&dataInicial={d_ini.strftime('%d/%m/%Y')}&dataFinal={d_fim.strftime('%d/%m/%Y')}"
            )
            with requests.get(url, headers=HEADERS, timeout=12) as resp:
                if resp.status_code == 200:
                    js = resp.json()
                    if isinstance(js, list):
                        regs.extend(js)
        except Exception:
            continue
    if not regs:
        return pd.Series(dtype=float)
    df_s = pd.DataFrame(regs)
    if not {"data", "valor"}.issubset(df_s.columns):
        return pd.Series(dtype=float)
    df_s["dt"] = pd.to_datetime(df_s["data"], format="%d/%m/%Y", errors="coerce")
    df_s["val"] = pd.to_numeric(df_s["valor"], errors="coerce")
    df_s = df_s.dropna(subset=["dt", "val"]).drop_duplicates(subset=["dt"]).sort_values("dt")
    if df_s.empty:
        return pd.Series(dtype=float)
    return pd.Series(df_s["val"].values, index=pd.DatetimeIndex(df_s["dt"]))

def buscar_historico_cdi_bcb() -> tuple[pd.Series, float | None]:
    """Retorna (serie_cdi_diaria_pct, cdi_anual_atual_pct) via API SGS do Banco Central."""
    hoje_brt = datetime.now(BRT).date()
    cache_k = ("cdi", hoje_brt.isoformat())
    cached = _CACHE_SELIC.get(cache_k)
    if cached is not _CACHE_MISS:
        return cached

    serie_cdi = _baixar_serie_sgs_bcb(12, anos=16)
    cdi_aa = None
    try:
        url_aa = (
            "https://api.bcb.gov.br/dados/serie/bcdata.sgs.4389/dados"
            f"?formato=json&dataInicial={(hoje_brt - timedelta(days=30)).strftime('%d/%m/%Y')}&dataFinal={hoje_brt.strftime('%d/%m/%Y')}"
        )
        with requests.get(url_aa, headers=HEADERS, timeout=8) as resp_aa:
            if resp_aa.status_code == 200:
                arr_aa = resp_aa.json()
                if isinstance(arr_aa, list) and arr_aa:
                    v_aa = float(arr_aa[-1]["valor"])
                    if v_aa > 0:
                        cdi_aa = v_aa
    except Exception:
        pass

    if serie_cdi.empty:
        s_sel, sel_aa = buscar_historico_selic_bcb()
        serie_cdi = s_sel
        if cdi_aa is None and sel_aa:
            cdi_aa = max(0.0, float(sel_aa) - 0.10)
    elif cdi_aa is None:
        r_ult = float(serie_cdi.iloc[-1]) / 100.0
        if r_ult > 0:
            cdi_aa = ((1.0 + r_ult) ** 252.0 - 1.0) * 100.0

    res = (serie_cdi, cdi_aa)
    _CACHE_SELIC.set(cache_k, res)
    return res

def buscar_historico_ipca_bcb() -> pd.Series:
    """Retorna série mensal do IPCA (% a.m., SGS 433) do Banco Central."""
    hoje_brt = datetime.now(BRT).date()
    cache_k = ("ipca", hoje_brt.isoformat())
    cached = _CACHE_SELIC.get(cache_k)
    if cached is not _CACHE_MISS:
        return cached
    serie_ipca = _baixar_serie_sgs_bcb(433, anos=16)
    _CACHE_SELIC.set(cache_k, serie_ipca)
    return serie_ipca

_RF_TIPOS_RE = re.compile(r"\b(?:renda fixa|cdb|lci|lca|tesouro|rdb|cri|cra|debent\w*)\b")

def _eh_renda_fixa(tipo_ativo: str) -> bool:
    return bool(_RF_TIPOS_RE.search(_norm_txt(str(tipo_ativo or ""))))

def _contar_dias_uteis_aprox(d_ini: date, d_fim: date, serie_cdi: pd.Series | None = None) -> int:
    if d_fim <= d_ini:
        return 0
    if serie_cdi is not None and not serie_cdi.empty:
        ts_i = pd.Timestamp(d_ini)
        ts_f = pd.Timestamp(d_fim)
        ts_max = serie_cdi.index.max()
        if ts_i >= serie_cdi.index.min() and ts_f <= ts_max:
            return int(((serie_cdi.index >= ts_i) & (serie_cdi.index < ts_f)).sum())
    total_dias = (d_fim - d_ini).days
    semanas, resto = divmod(total_dias, 7)
    uteis = semanas * 5
    wd = d_ini.weekday()
    for off in range(resto):
        if (wd + off) % 7 < 5:
            uteis += 1
    return max(0, uteis)

def consolidar_lotes_rf(lancamentos: list[dict], dt_limite: pd.Timestamp | None = None) -> list[dict]:
    """Consolida lançamentos de Renda Fixa em lotes ativos (FIFO) até dt_limite."""
    ordenados = sorted(
        [(orig_idx, l) for orig_idx, l in enumerate(lancamentos) if _eh_renda_fixa(l.get("tipo_ativo", ""))],
        key=lambda pair: str(pair[1].get("data") or ""),
    )
    lotes_por_tk: dict[str, list[dict]] = {}
    for orig_idx, l in ordenados:
        dt_l = pd.to_datetime(l.get("data"), errors="coerce")
        if pd.isna(dt_l):
            dt_l = pd.Timestamp.now().tz_localize(None).normalize()
        else:
            dt_l = dt_l.normalize()
        if dt_limite is not None and dt_l > dt_limite.normalize():
            continue
        tk = str(l.get("ticker") or "CDB").strip()
        val_op = float(l.get("qtd") or 0.0) * float(l.get("preco") or 0.0)
        custos = float(l.get("custos") or 0.0)
        if l.get("tipo", "C") == "C":
            val_tot = val_op + custos
            if val_tot <= 0.0:
                continue
            lotes_por_tk.setdefault(tk, []).append({
                "lanc_idx": orig_idx,
                "ticker": tk,
                "tipo_ativo": l.get("tipo_ativo", "Renda Fixa (CDB)"),
                "instituicao": str(l.get("instituicao") or "").strip(),
                "indexador": str(l.get("indexador") or "CDI").strip(),
                "taxa": float(l.get("taxa") if l.get("taxa") is not None else 100.0),
                "vencimento": str(l.get("vencimento") or "").strip(),
                "isento_ir": bool(l.get("isento_ir", "lci" in str(l.get("tipo_ativo", "")).lower() or "lca" in str(l.get("tipo_ativo", "")).lower())),
                "data": dt_l,
                "valor": val_tot,
                "valor_atual_ref": float(l.get("valor_atual_ref") or 0.0),
            })
        else:
            rest = val_op
            for lt in lotes_por_tk.get(tk, []):
                if rest <= 0.0:
                    break
                if lt["valor"] <= 0.0:
                    continue
                abate = min(lt["valor"], rest)
                lt["valor"] -= abate
                rest -= abate
    ativos: list[dict] = []
    for lista_l in lotes_por_tk.values():
        for lt in lista_l:
            if lt["valor"] > 0.01:
                ativos.append(lt)
    return ativos

def _valorizar_lote_rf(
    lote: dict,
    dt_ref: pd.Timestamp,
    serie_cdi: pd.Series,
    cdi_aa: float | None,
    serie_ipca: pd.Series | None = None,
) -> dict:
    val_ap = float(lote["valor"])
    dt_ini = lote["data"].normalize()
    dt_fim = dt_ref.normalize()
    isento = bool(lote.get("isento_ir", False))
    if dt_fim <= dt_ini:
        return {
            "valor_aplicado": val_ap,
            "valor_bruto": val_ap,
            "ganho_bruto": 0.0,
            "iof": 0.0,
            "ir": 0.0,
            "aliq_iof": 0.0,
            "aliq_ir": 0.0 if isento else 22.5,
            "valor_liquido": val_ap,
            "ganho_liquido": 0.0,
            "rent_liq_pct": 0.0,
            "dias_corridos": 0,
        }

    dias_corridos = int((dt_fim - dt_ini).days)
    idx_code = str(lote.get("indexador") or "CDI").strip()
    taxa = float(lote.get("taxa") if lote.get("taxa") is not None else 100.0)
    fator = 1.0

    if idx_code == "CDI":
        pct_cdi = max(0.0, taxa) / 100.0
        if not serie_cdi.empty:
            sub = serie_cdi[(serie_cdi.index >= dt_ini) & (serie_cdi.index < dt_fim)]
            if not sub.empty:
                fator = float((1.0 + (sub / 100.0) * pct_cdi).prod())
        elif cdi_aa and cdi_aa > 0:
            du = _contar_dias_uteis_aprox(dt_ini.date(), dt_fim.date())
            fator = (1.0 + (cdi_aa / 100.0) * pct_cdi) ** (du / 252.0)
    elif idx_code == "CDI+":
        spread_aa = max(0.0, taxa) / 100.0
        fator_dia_sp = (1.0 + spread_aa) ** (1.0 / 252.0)
        if not serie_cdi.empty:
            sub = serie_cdi[(serie_cdi.index >= dt_ini) & (serie_cdi.index < dt_fim)]
            if not sub.empty:
                fator = float(((1.0 + (sub / 100.0)) * fator_dia_sp).prod())
        elif cdi_aa and cdi_aa > 0:
            du = _contar_dias_uteis_aprox(dt_ini.date(), dt_fim.date())
            fator = ((1.0 + cdi_aa / 100.0) * (1.0 + spread_aa)) ** (du / 252.0)
    elif idx_code == "Prefixado":
        du = _contar_dias_uteis_aprox(dt_ini.date(), dt_fim.date(), serie_cdi)
        fator = (1.0 + max(0.0, taxa) / 100.0) ** (du / 252.0)
    elif idx_code == "IPCA+":
        du = _contar_dias_uteis_aprox(dt_ini.date(), dt_fim.date(), serie_cdi)
        fator_juros = (1.0 + max(0.0, taxa) / 100.0) ** (du / 252.0)
        fator_ipca = 1.0
        if serie_ipca is not None and not serie_ipca.empty:
            for dt_m, val_m in serie_ipca.items():
                ini_m = pd.Timestamp(year=dt_m.year, month=dt_m.month, day=1)
                fim_m = ini_m + pd.offsets.MonthEnd(1) + pd.Timedelta(days=1)
                ov_ini = max(dt_ini, ini_m)
                ov_fim = min(dt_fim, fim_m)
                if ov_fim > ov_ini:
                    dias_tot_m = max(1, int((fim_m - ini_m).days))
                    dias_ov = int((ov_fim - ov_ini).days)
                    fator_ipca *= (1.0 + (float(val_m) / 100.0)) ** (dias_ov / dias_tot_m)
        fator = fator_ipca * fator_juros

    valor_bruto = val_ap * fator
    if taxa <= 0.0 and float(lote.get("valor_atual_ref") or 0.0) > 0.0 and dt_fim >= pd.Timestamp.now().tz_localize(None).normalize():
        valor_bruto = float(lote["valor_atual_ref"])

    ganho_bruto = max(0.0, valor_bruto - val_ap)
    if isento:
        iof_v, ir_v, al_iof, al_ir, imp_tot = 0.0, 0.0, 0.0, 0.0, 0.0
    else:
        iof_v, ir_v, al_iof, al_ir, imp_tot = _calc_impostos_renda_fixa(ganho_bruto, dias_corridos)
    valor_liq = max(0.0, valor_bruto - imp_tot)
    ganho_liq = valor_liq - val_ap
    rent_liq = ((valor_liq / val_ap) - 1.0) * 100.0 if val_ap > 0.0 else 0.0
    return {
        "valor_aplicado": val_ap,
        "valor_bruto": valor_bruto,
        "ganho_bruto": ganho_bruto,
        "iof": iof_v,
        "ir": ir_v,
        "aliq_iof": al_iof,
        "aliq_ir": al_ir,
        "valor_liquido": valor_liq,
        "ganho_liquido": ganho_liq,
        "rent_liq_pct": rent_liq,
        "dias_corridos": dias_corridos,
    }

def _parse_num_import(val) -> float | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    if isinstance(val, (int, float)):
        v = float(val)
        return v if math.isfinite(v) else None
    s = str(val).strip()
    if not s or s in ("-", "--", "—", "N/D", "N/A", "nan", "None"):
        return None
    s = s.replace("R$", "").replace("US$", "").replace("%", "").replace("\xa0", "").strip()
    m = re.search(r"[-+]?\d[\d.,]*", s)
    if not m:
        return None
    num_s = m.group(0)
    if "," in num_s and "." in num_s:
        if num_s.rfind(",") > num_s.rfind("."):
            num_s = num_s.replace(".", "").replace(",", ".")
        else:
            num_s = num_s.replace(",", "")
    elif "," in num_s:
        num_s = num_s.replace(",", ".")
    elif "." in num_s and re.match(r"^[-+]?\d{1,3}(?:\.\d{3})+$", num_s):
        num_s = num_s.replace(".", "")
    try:
        v = float(num_s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None

def _parse_data_import(val) -> str | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    if isinstance(val, (datetime, date, pd.Timestamp)):
        return pd.Timestamp(val).strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s or s in ("-", "—", "N/D"):
        return None
    m_br = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})", s)
    if m_br:
        d_i, m_i, y_i = int(m_br.group(1)), int(m_br.group(2)), int(m_br.group(3))
        if y_i < 100:
            y_i += 2000
        try:
            return date(y_i, m_i, d_i).strftime("%Y-%m-%d")
        except ValueError:
            return None
    dt = pd.to_datetime(s, dayfirst=False, errors="coerce")
    if pd.notna(dt):
        return dt.strftime("%Y-%m-%d")
    return None

_ETFS_B3_COMUNS = {
    "BOVA11", "BOVV11", "BOVB11", "SMAL11", "IVVB11", "SPXI11", "HASH11", "QBTC11",
    "NASD11", "DIVO11", "MATB11", "FIND11", "ISUS11", "ECOO11", "XINA11", "EURP11",
    "ACWI11", "WRLD11", "USTK11", "TECK11", "GOLD11", "FIXA11", "IMAB11", "IRFM11",
    "B5P211", "IB5M11", "LFTS11", "LFTB11", "DEBB11", "AUPO11", "SPXB11", "TRIG11",
}

def _inferir_tipo_ativo_b3(ticker: str, sheet_norm: str = "", produto_norm: str = "", set_acoes: set[str] | None = None) -> str:
    tk = ticker.upper()
    if "etf" in sheet_norm or tk in _ETFS_B3_COMUNS or "etf " in produto_norm:
        return "ETFs"
    if "bdr" in sheet_norm or tk.endswith(("32", "33", "34", "35")):
        return "BDRs"
    if "fundo" in sheet_norm or "fii" in sheet_norm or "imobiliario" in produto_norm:
        return "FIIs"
    if set_acoes and tk in set_acoes:
        return "Ações"
    if tk.endswith("11"):
        return "FIIs"
    return "Ações"

def _extrair_ticker_b3(texto: str) -> str:
    s = str(texto or "").strip().upper()
    if not s:
        return ""
    parte_0 = re.split(r"\s+[-–]\s+", s, maxsplit=1)[0].strip()
    m = re.search(r"\b([A-Z]{4}\d{1,2}F?)\b", parte_0) or re.search(r"\b([A-Z]{4}\d{1,2}F?)\b", s)
    if not m:
        return ""
    tk = m.group(1)
    if len(tk) >= 6 and tk.endswith("F"):
        tk = tk[:-1]
    return tk

def _importar_arquivo_carteira(raw_bytes: bytes, nome_arquivo: str, set_acoes_b3: set[str]) -> tuple[list[dict], list[str]]:
    nome_low = str(nome_arquivo or "").lower()
    if nome_low.endswith(".csv"):
        df_imp = pd.read_csv(io.BytesIO(raw_bytes))
        if not {"ticker", "qtd"}.issubset(df_imp.columns):
            raise ValueError("CSV inválido: são obrigatórias pelo menos as colunas 'ticker' e 'qtd'.")
        lista_imp: list[dict] = []
        hoje_iso = datetime.now(BRT).strftime("%Y-%m-%d")
        for _, row in df_imp.iterrows():
            ta_val = str(row["tipo_ativo"]).strip() if "tipo_ativo" in df_imp.columns and pd.notna(row["tipo_ativo"]) else "Ações"
            eh_rf = _eh_renda_fixa(ta_val)
            t_raw = str(row["ticker"]).strip()
            t = t_raw if eh_rf else t_raw.upper().replace(".SA", "")
            if not t:
                continue
            qtd_v = float(row["qtd"])
            px_val = float(row["preco"]) if "preco" in df_imp.columns and pd.notna(row["preco"]) else float(row.get("pm", 0) or 0)
            ct_val = float(row["custos"]) if "custos" in df_imp.columns and pd.notna(row["custos"]) else 0.0
            dt_val = _parse_data_import(row["data"]) if "data" in df_imp.columns and pd.notna(row["data"]) else hoje_iso
            tp_val = str(row["tipo"]).strip().upper() if "tipo" in df_imp.columns and str(row["tipo"]).strip().upper() in ("C", "V") else "C"
            item = {
                "ticker": t,
                "tipo_ativo": ta_val,
                "qtd": qtd_v,
                "preco": px_val,
                "custos": ct_val,
                "data": dt_val or hoje_iso,
                "tipo": tp_val,
            }
            if eh_rf:
                item["instituicao"] = str(row["instituicao"]).strip() if "instituicao" in df_imp.columns and pd.notna(row["instituicao"]) else ""
                item["indexador"] = str(row["indexador"]).strip() if "indexador" in df_imp.columns and pd.notna(row["indexador"]) else "CDI"
                item["taxa"] = float(row["taxa"]) if "taxa" in df_imp.columns and pd.notna(row["taxa"]) else 100.0
                item["vencimento"] = (_parse_data_import(row["vencimento"]) or "") if "vencimento" in df_imp.columns and pd.notna(row["vencimento"]) else ""
                item["isento_ir"] = bool(row["isento_ir"]) if "isento_ir" in df_imp.columns and pd.notna(row["isento_ir"]) else ("lci" in ta_val.lower() or "lca" in ta_val.lower())
            lista_imp.append(item)
        return lista_imp, [f"CSV de backup: {len(lista_imp)} lançamento(s) lido(s)."]

    if not nome_low.endswith((".xlsx", ".xls")):
        raise ValueError("Formato não suportado. Envie um arquivo .xlsx (B3) ou .csv.")

    xl = pd.ExcelFile(io.BytesIO(raw_bytes), engine="openpyxl")
    hoje_iso = datetime.now(BRT).strftime("%Y-%m-%d")
    importados: list[dict] = []
    avisos: list[str] = []
    cnt_rv_neg = 0
    cnt_rv_pos = 0
    cnt_rf = 0

    for sh in xl.sheet_names:
        sh_norm = _norm_txt(sh)
        df_raw = pd.read_excel(xl, sheet_name=sh, header=None, dtype=object)
        if df_raw is None or df_raw.empty:
            continue

        hdr_idx = None
        cols_norm: list[str] = []
        for r_i in range(min(15, len(df_raw))):
            cand = [_norm_txt(" ".join(str(c if pd.notna(c) else "").split())) for c in df_raw.iloc[r_i].tolist()]
            cand_set = set(cand)
            if (
                ("codigo de negociacao" in cand_set and "data do negocio" in cand_set)
                or ("movimentacao" in cand_set and "produto" in cand_set and "data" in cand_set)
                or ("produto" in cand_set and any("quantidade" in c or "valor aplicado" in c or "valor atualizado" in c for c in cand))
                or ("codigo de negociacao" in cand_set and any("quantidade" in c for c in cand))
            ):
                hdr_idx = r_i
                cols_norm = cand
                break
        if hdr_idx is None:
            continue

        df_sh = df_raw.iloc[hdr_idx + 1 :].copy()
        df_sh.columns = cols_norm

        def _col(*opcoes: str) -> str | None:
            for op in opcoes:
                for c in cols_norm:
                    if c == op:
                        return c
            for op in opcoes:
                for c in cols_norm:
                    if op in c:
                        return c
            return None

        c_dt_neg = _col("data do negocio")
        c_tp_mov = _col("tipo de movimentacao")
        c_cod = _col("codigo de negociacao", "codigo")
        c_prod = _col("produto")
        c_inst = _col("instituicao")
        c_emissor = _col("emissor")
        c_qtd = _col("quantidade", "quantidade total", "quantidade disponivel")
        c_px = _col("preco unitario", "preco de fechamento", "preco")
        c_val = _col("valor da operacao", "valor liquido", "valor atualizado", "valor bruto", "valor")
        c_val_ap = _col("valor aplicado")
        c_val_at = _col("valor atualizado", "valor bruto")
        c_idx = _col("indexador")
        c_taxa = _col("taxa", "remuneracao")
        c_dt_em = _col("data de emissao", "data da aplicacao", "data de compra", "data compra")
        c_venc = _col("data de vencimento", "vencimento")
        c_mov = _col("movimentacao")
        c_es = _col("entrada/saida")
        c_dt_mov = _col("data")

        # 1) B3 Negociação
        if c_dt_neg and c_tp_mov and c_cod and c_qtd:
            for _, row in df_sh.iterrows():
                tk = _extrair_ticker_b3(row.get(c_cod))
                if not tk:
                    continue
                tp_s = _norm_txt(str(row.get(c_tp_mov) or ""))
                if "compra" in tp_s:
                    tp = "C"
                elif "venda" in tp_s:
                    tp = "V"
                else:
                    continue
                dt_s = _parse_data_import(row.get(c_dt_neg))
                qtd_v = _parse_num_import(row.get(c_qtd))
                px_v = _parse_num_import(row.get(c_px)) if c_px else None
                if (px_v is None or px_v <= 0) and c_val and qtd_v and qtd_v > 0:
                    val_v = _parse_num_import(row.get(c_val))
                    if val_v and val_v > 0:
                        px_v = val_v / qtd_v
                if not dt_s or not qtd_v or qtd_v <= 0 or not px_v or px_v <= 0:
                    continue
                importados.append({
                    "ticker": tk,
                    "tipo_ativo": _inferir_tipo_ativo_b3(tk, sh_norm, "", set_acoes_b3),
                    "qtd": float(qtd_v),
                    "preco": float(px_v),
                    "custos": 0.0,
                    "data": dt_s,
                    "tipo": tp,
                })
                cnt_rv_neg += 1
            continue

        # 2) B3 Movimentação (fallback para compras/vendas)
        if c_mov and c_es and c_prod and c_dt_mov and c_qtd:
            for _, row in df_sh.iterrows():
                mov_s = _norm_txt(str(row.get(c_mov) or ""))
                if not any(k in mov_s for k in ("compra", "venda", "transferencia - liquidacao", "bonificacao")):
                    continue
                prod_raw = str(row.get(c_prod) or "")
                tk = _extrair_ticker_b3(prod_raw)
                if not tk:
                    continue
                es_s = _norm_txt(str(row.get(c_es) or ""))
                if "venda" in mov_s or "debito" in es_s:
                    tp = "V"
                elif "compra" in mov_s or "credito" in es_s:
                    tp = "C"
                else:
                    continue
                dt_s = _parse_data_import(row.get(c_dt_mov))
                qtd_v = _parse_num_import(row.get(c_qtd))
                px_v = _parse_num_import(row.get(c_px)) if c_px else None
                if (px_v is None or px_v <= 0) and c_val and qtd_v and qtd_v > 0:
                    val_v = _parse_num_import(row.get(c_val))
                    if val_v and val_v > 0:
                        px_v = val_v / qtd_v
                if not dt_s or not qtd_v or qtd_v <= 0 or px_v is None or px_v <= 0:
                    continue
                importados.append({
                    "ticker": tk,
                    "tipo_ativo": _inferir_tipo_ativo_b3(tk, sh_norm, _norm_txt(prod_raw), set_acoes_b3),
                    "qtd": float(qtd_v),
                    "preco": float(px_v),
                    "custos": 0.0,
                    "data": dt_s,
                    "tipo": tp,
                })
                cnt_rv_neg += 1
            continue

        # 3) B3 Posição - Renda Fixa / Tesouro Direto
        eh_aba_rf = any(k in sh_norm for k in ("renda fixa", "tesouro")) or (c_emissor is not None) or (c_idx is not None)
        if eh_aba_rf and c_prod:
            eh_tesouro = "tesouro" in sh_norm
            for _, row in df_sh.iterrows():
                prod_raw = " ".join(str(row.get(c_prod) or "").split())
                prod_n = _norm_txt(prod_raw)
                if not prod_raw or prod_n in ("nan", "none") or prod_n.startswith("total"):
                    continue
                if not eh_tesouro and not any(k in prod_n for k in ("cdb", "lci", "lca", "rdb", "lc", "cri", "cra", "debent", "tesouro")):
                    continue
                inst_raw = " ".join(str(row.get(c_inst) or "").split()) if c_inst else ""
                emiss_raw = " ".join(str(row.get(c_emissor) or "").split()) if c_emissor else ""
                inst_clean = inst_raw if inst_raw and inst_raw.lower() != "nan" else (emiss_raw if emiss_raw.lower() != "nan" else "")
                val_ap = _parse_num_import(row.get(c_val_ap)) if c_val_ap else None
                val_at = _parse_num_import(row.get(c_val_at)) if c_val_at else None
                if (val_ap is None or val_ap <= 0) and c_val:
                    val_ap = _parse_num_import(row.get(c_val))
                if (val_ap is None or val_ap <= 0) and val_at and val_at > 0:
                    val_ap = val_at
                if not val_ap or val_ap <= 0:
                    continue

                idx_raw = str(row.get(c_idx) or "") if c_idx else ""
                taxa_raw = row.get(c_taxa) if c_taxa else None
                idx_txt = _norm_txt(f"{idx_raw} {taxa_raw or ''} {prod_raw}")
                if "ipca" in idx_txt:
                    idx_code = "IPCA+"
                elif "pre" in idx_txt:
                    idx_code = "Prefixado"
                elif "+" in str(taxa_raw or "") and any(k in idx_txt for k in ("cdi", "di", "selic")):
                    idx_code = "CDI+"
                else:
                    idx_code = "CDI"

                taxa_val = _parse_num_import(taxa_raw)
                if taxa_val is None:
                    m_tx_p = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(prod_raw))
                    taxa_val = _parse_num_import(m_tx_p.group(1)) if m_tx_p else (100.0 if idx_code == "CDI" else 0.0)
                elif isinstance(taxa_raw, (int, float)):
                    if idx_code == "CDI" and 0.0 < taxa_val <= 3.0:
                        taxa_val *= 100.0
                    elif idx_code in ("Prefixado", "CDI+", "IPCA+") and 0.0 < taxa_val < 0.6:
                        taxa_val *= 100.0

                dt_s = (_parse_data_import(row.get(c_dt_em)) if c_dt_em else None) or hoje_iso
                venc_s = (_parse_data_import(row.get(c_venc)) if c_venc else None) or ""
                isento = any(k in prod_n for k in ("lci", "lca", "cri", "cra"))
                tipo_at = "Renda Fixa (Tesouro)" if eh_tesouro else ("Renda Fixa (LCI/LCA)" if isento else "Renda Fixa (CDB)")
                cod_rf = " ".join(str(row.get(c_cod) or "").split()) if c_cod else ""
                if cod_rf.lower() in ("nan", "none", "-"):
                    cod_rf = ""
                taxa_lbl = (
                    f"{fmt_num(taxa_val, 0)}% CDI" if idx_code == "CDI"
                    else (f"CDI+{fmt_num(taxa_val, 1)}%" if idx_code == "CDI+" else (f"IPCA+{fmt_num(taxa_val, 1)}%" if idx_code == "IPCA+" else f"Pre {fmt_num(taxa_val, 1)}%"))
                )
                inst_curta = inst_clean.split(" - ")[0][:22] if inst_clean else ""
                nome_rf = prod_raw if eh_tesouro else " ".join(p for p in (prod_raw.split()[0].upper(), inst_curta, taxa_lbl, cod_rf[:8]) if p)
                importados.append({
                    "ticker": nome_rf,
                    "tipo_ativo": tipo_at,
                    "qtd": float(val_ap),
                    "preco": 1.0,
                    "custos": 0.0,
                    "data": dt_s,
                    "tipo": "C",
                    "instituicao": inst_clean,
                    "indexador": idx_code,
                    "taxa": float(taxa_val),
                    "vencimento": venc_s,
                    "isento_ir": isento,
                    "valor_atual_ref": float(val_at) if (val_at and val_at > 0) else 0.0,
                })
                cnt_rf += 1
            continue

        # 4) B3 Posição - Renda Variável (Ações, FIIs, ETFs, BDRs)
        c_ident = c_cod or c_prod
        if c_ident and c_qtd:
            for _, row in df_sh.iterrows():
                ident_raw = str(row.get(c_ident) or "")
                if _norm_txt(ident_raw).startswith("total"):
                    continue
                tk = _extrair_ticker_b3(ident_raw)
                if not tk:
                    continue
                qtd_v = _parse_num_import(row.get(c_qtd))
                if not qtd_v or qtd_v <= 0:
                    continue
                px_v = _parse_num_import(row.get(c_px)) if c_px else None
                if (px_v is None or px_v <= 0) and c_val:
                    val_v = _parse_num_import(row.get(c_val))
                    if val_v and val_v > 0:
                        px_v = val_v / qtd_v
                if not px_v or px_v <= 0:
                    continue
                importados.append({
                    "ticker": tk,
                    "tipo_ativo": _inferir_tipo_ativo_b3(tk, sh_norm, _norm_txt(ident_raw), set_acoes_b3),
                    "qtd": float(qtd_v),
                    "preco": float(px_v),
                    "custos": 0.0,
                    "data": hoje_iso,
                    "tipo": "C",
                })
                cnt_rv_pos += 1

    if not importados:
        raise ValueError(
            "Não foram encontrados lançamentos reconhecíveis no Excel. "
            "Na Área do Investidor da B3 (investidor.b3.com.br), baixe o 'Extrato de Negociação' ou 'Posição' em .xlsx."
        )

    if cnt_rv_neg > 0:
        avisos.append(f"📈 {cnt_rv_neg} negociação(ões) de Renda Variável importadas com preço e data originais.")
    if cnt_rv_pos > 0:
        avisos.append(
            f"📌 {cnt_rv_pos} posição(ões) de Renda Variável importadas pelo Extrato de Posição (usando preço de fechamento como referência; "
            "para Preço Médio histórico exato, use o Extrato de Negociação)."
        )
    if cnt_rf > 0:
        avisos.append(f"🏦 {cnt_rf} título(s) de Renda Fixa (CDB/LCI/LCA/Tesouro) importados.")
    return importados, avisos

def _mesclar_lancamentos(atuais: list[dict], novos: list[dict]) -> tuple[list[dict], int, int]:
    def _chave_dedup(l: dict) -> tuple:
        return (
            str(l.get("ticker") or "").strip().upper(),
            str(l.get("data") or ""),
            str(l.get("tipo") or "C").upper(),
            round(float(l.get("qtd") or 0.0), 4),
            round(float(l.get("preco") or 0.0), 4),
        )

    cont_exist = Counter(_chave_dedup(x) for x in atuais)
    resultado = list(atuais)
    adicionados = 0
    ignorados = 0
    for item in novos:
        ch = _chave_dedup(item)
        if cont_exist[ch] > 0:
            cont_exist[ch] -= 1
            ignorados += 1
        else:
            resultado.append(item)
            adicionados += 1
    return resultado, adicionados, ignorados


@st.cache_data(ttl=43200, show_spinner=False, max_entries=60)
def calcular_selic_calculadora_cidadao(dt_ini_str: str, dt_fim_str: str, valor: float) -> float | None:
    """Consulta exatamente a Calculadora do Cidadão do BCB (Correção pela Taxa Selic)."""
    soup = None
    try:
        url = "https://www3.bcb.gov.br/CALCIDADAO/publico/corrigirPelaSelic.do?method=corrigirPelaSelic"
        payload = {
            "aba": "4",
            "dataInicial": dt_ini_str,
            "dataFinal": dt_fim_str,
            "valorCorrecao": f"{valor:.2f}".replace(".", ","),
        }
        with requests.post(
            url,
            data=payload,
            headers={
                **HEADERS,
                "Referer": "https://www3.bcb.gov.br/CALCIDADAO/publico/exibirFormCorrecaoValores.do?method=exibirFormCorrecaoValores&aba=4",
            },
            timeout=2.5,
        ) as resp:
            if resp.status_code != 200:
                return None
            soup = BeautifulSoup(resp.text, "lxml")
        txt = " ".join(soup.get_text(" ", strip=True).split())
        m = re.search(r"Valor corrigido na data final\s*:?\s*R\$\s*([\d.]+,\d{2})", txt, flags=re.IGNORECASE)
        if m:
            return parse_br_num(m.group(1))
        m_idx = re.search(r"[ÍI]ndice de corre[çc][ãa]o no per[íi]odo\s*:?\s*([\d.]+,\d+)", txt, flags=re.IGNORECASE)
        if m_idx:
            fator = parse_br_num(m_idx.group(1))
            if fator and fator > 0:
                return valor * fator
    except Exception:
        pass
    finally:
        if soup is not None:
            soup.decompose()
    return None


def _calc_tesouro_selic_capital_mensal(meta_mensal: float, selic_aa_pct: float, aliq_ir: float) -> float:
    """Calcula capital necessário hoje no Tesouro Selic para gerar meta_mensal líquida (com IR e Custódia B3 0,20% a.a. > R$ 10k)."""
    if meta_mensal <= 0.0 or selic_aa_pct <= 0.0:
        return 0.0
    selic_am_bruto = ((1.0 + (selic_aa_pct / 100.0)) ** (1.0 / 12.0)) - 1.0
    taxa_liq_sem_b3 = selic_am_bruto * (1.0 - aliq_ir)
    if taxa_liq_sem_b3 <= 0.0:
        return 0.0
    cap_0 = meta_mensal / taxa_liq_sem_b3
    if cap_0 <= 10_000.0:
        return cap_0
    taxa_b3_am = ((1.0 + 0.002) ** (1.0 / 12.0)) - 1.0
    denom = taxa_liq_sem_b3 - taxa_b3_am
    if denom <= 0.0:
        return cap_0
    return (meta_mensal - (10_000.0 * taxa_b3_am)) / denom


def _calc_cdb_di_capital_mensal(meta_mensal: float, taxa_di_aa_pct: float, aliq_ir: float) -> float:
    """Calcula capital necessário em CDB 100% DI (base 30/365 dias, padrão rendafixa.github.io) para gerar meta_mensal líquida."""
    if meta_mensal <= 0.0 or taxa_di_aa_pct <= 0.0:
        return 0.0
    taxa_1m_bruta = ((1.0 + (taxa_di_aa_pct / 100.0)) ** (30.0 / 365.0)) - 1.0
    taxa_1m_liq = taxa_1m_bruta * (1.0 - aliq_ir)
    if taxa_1m_liq <= 0.0:
        return 0.0
    return meta_mensal / taxa_1m_liq


def _idx_para_brt_naive(idx) -> pd.DatetimeIndex:
    dt_idx = pd.to_datetime(idx)
    if dt_idx.tz is not None:
        return dt_idx.tz_convert(BRT).tz_localize(None)
    return dt_idx


def _fetch_google_finance_ibov() -> dict:
    """Lê cotação e resumo oficiais do Ibovespa diretamente do Google Finance."""
    out: dict = {}
    soup = None
    try:
        url_gf = "https://www.google.com/finance/quote/IBOV:INDEXBVMF?hl=pt"
        hdrs_gf = {
            **HEADERS,
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
        }
        with requests.get(url_gf, headers=hdrs_gf, timeout=5) as resp:
            if resp.status_code != 200:
                return out
            html_gf = resp.text
        soup = BeautifulSoup(html_gf, "lxml")

        def _parse_gf_num(s_val: str, min_val: float = 100.0) -> float | None:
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
                s_c = s_c.replace(",", ".")
            try:
                v = float(s_c)
                return v if abs(v) >= min_val else None
            except ValueError:
                return None

        m_af = re.search(
            r'\["IBOV"\s*,\s*"INDEXBVMF"\].{0,260}?\[(\d{5,7}(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)',
            html_gf,
        )
        if m_af:
            try:
                lp_af = float(m_af.group(1))
                chg_af = float(m_af.group(2))
                if lp_af > 10000.0 and abs(chg_af) < lp_af * 0.25:
                    out["last_price"] = lp_af
                    out["prev_close"] = lp_af - chg_af
            except (TypeError, ValueError):
                pass

        el_px = soup.find(attrs={"data-source": "IBOV", "data-last-price": True}) or soup.find(attrs={"data-last-price": True})
        if el_px:
            if "last_price" not in out:
                try:
                    lp = float(el_px["data-last-price"])
                    if lp > 10000.0:
                        out["last_price"] = lp
                except (TypeError, ValueError):
                    pass
            ts_raw = el_px.get("data-last-normal-market-timestamp") or el_px.get("data-last-timestamp")
            if ts_raw:
                try:
                    dt_u = datetime.fromtimestamp(float(ts_raw), tz=timezone.utc).astimezone(BRT).replace(tzinfo=None)
                    out["dt_ult"] = dt_u
                except Exception:
                    pass
            pc_attr = el_px.get("data-previous-close")
            if pc_attr and "prev_close" not in out:
                try:
                    pc_v = float(pc_attr)
                    if pc_v > 10000.0:
                        out["prev_close"] = pc_v
                except (TypeError, ValueError):
                    pass

        el_main_px = soup.select_one("main div.YMlKec.fxKbKc") or soup.select_one("div.YMlKec.fxKbKc")
        if el_main_px and "last_price" not in out:
            lp_txt = _parse_gf_num(el_main_px.get_text(" ", strip=True), min_val=10000.0)
            if lp_txt:
                out["last_price"] = lp_txt

        if "dt_ult" not in out:
            el_dt = soup.select_one("div.ygUjEc")
            if el_dt:
                m_dt = re.search(r"(\d{1,2})\s+de\s+([a-zç.]+),\s+(\d{1,2}):(\d{2})", el_dt.get_text(" ", strip=True).lower())
                if m_dt:
                    meses_inv = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}
                    m_k = _norm_txt(m_dt.group(2)).strip(".")[:3]
                    if m_k in meses_inv:
                        ano_ref = datetime.now(BRT).year
                        try:
                            out["dt_ult"] = datetime(ano_ref, meses_inv[m_k], int(m_dt.group(1)), int(m_dt.group(3)), int(m_dt.group(4)))
                        except ValueError:
                            pass

        def _aplicar_par_gf(lbl_raw: str, val_raw: str):
            tn = _norm_txt(lbl_raw)
            if any(k in tn for k in ("fechamento anterior", "fech. ant", "previous close", "prev close")) and "prev_close" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["prev_close"] = v
            elif tn in ("abrir", "abertura", "open") and "abertura" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["abertura"] = v
            elif tn in ("alta", "high") and "alta" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["alta"] = v
            elif tn in ("baixa", "low") and "baixa" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["baixa"] = v
            elif ("52" in tn and any(k in tn for k in ("alto", "alt", "high", "max"))) and ("intervalo" not in tn and "range" not in tn) and "alt_52s" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["alt_52s"] = v
            elif ("52" in tn and any(k in tn for k in ("baixo", "bai", "low", "min"))) and ("intervalo" not in tn and "range" not in tn) and "bai_52s" not in out:
                v = _parse_gf_num(val_raw, min_val=10000.0)
                if v:
                    out["bai_52s"] = v
            elif any(k in tn for k in ("intervalo do dia", "day range")) and ("baixa" not in out or "alta" not in out):
                partes = re.split(r"\s*[-–—]\s*", val_raw)
                if len(partes) == 2:
                    v_lo, v_hi = _parse_gf_num(partes[0], min_val=10000.0), _parse_gf_num(partes[1], min_val=10000.0)
                    if v_lo and v_hi:
                        out.setdefault("baixa", min(v_lo, v_hi))
                        out.setdefault("alta", max(v_lo, v_hi))
            elif ("52" in tn or "year range" in tn) and any(k in tn for k in ("intervalo", "range")) and ("bai_52s" not in out or "alt_52s" not in out):
                partes = re.split(r"\s*[-–—]\s*", val_raw)
                if len(partes) == 2:
                    v_lo, v_hi = _parse_gf_num(partes[0], min_val=10000.0), _parse_gf_num(partes[1], min_val=10000.0)
                    if v_lo and v_hi:
                        out.setdefault("bai_52s", min(v_lo, v_hi))
                        out.setdefault("alt_52s", max(v_lo, v_hi))

        for row_gf in soup.select("div.gyFHrc"):
            lbl_el = row_gf.select_one("div.mfs7Fc")
            val_el = row_gf.select_one("div.P6K39c")
            if lbl_el and val_el:
                _aplicar_par_gf(lbl_el.get_text(" ", strip=True), val_el.get_text(" ", strip=True))

        txts = [" ".join(s.split()) for s in soup.stripped_strings]
        txts = [t for t in txts if t]
        if "last_price" not in out or "prev_close" not in out:
            for idx, t in enumerate(txts):
                if _norm_txt(t) == "ibovespa" and idx + 4 < len(txts):
                    jan = txts[idx + 1 : idx + 8]
                    cand_lp = next((_parse_gf_num(x, min_val=50000.0) for x in jan if re.search(r"\d{2,3}\.\d{3},\d{2}", x)), None)
                    cand_chg = next((_parse_gf_num(x, min_val=0.01) for x in jan if "(" in x and "," in x and "%" not in x), None)
                    cand_pct = next((_parse_gf_num(x, min_val=0.001) for x in jan if "%" in x), None)
                    if cand_lp:
                        out.setdefault("last_price", cand_lp)
                        if cand_chg is not None and abs(cand_chg) < cand_lp * 0.25:
                            if cand_pct is not None and cand_pct < 0 and cand_chg > 0:
                                cand_chg = -cand_chg
                            out.setdefault("prev_close", cand_lp - cand_chg)
                        break

        for idx, t in enumerate(txts):
            if len(t) > 45 or idx + 1 >= len(txts):
                continue
            cand_1 = txts[idx + 1]
            if re.search(r"[A-Za-zÀ-ÿ]{3,}", cand_1):
                continue
            if idx + 3 < len(txts) and txts[idx + 2] in ("-", "–", "—") and re.search(r"\d", cand_1) and re.search(r"\d", txts[idx + 3]):
                _aplicar_par_gf(t, f"{cand_1} - {txts[idx + 3]}")
            elif re.search(r"\d", cand_1):
                _aplicar_par_gf(t, cand_1)

        if "last_price" in out and "prev_close" not in out:
            el_chg_pts = soup.select_one("span.P2Luy.Ez2Ioe") or soup.select_one("span.P2Luy")
            if el_chg_pts:
                chg_v = _parse_gf_num(el_chg_pts.get_text(" ", strip=True), min_val=0.01)
                if chg_v is not None and abs(chg_v) < out["last_price"] * 0.25:
                    out["prev_close"] = out["last_price"] - chg_v
            if "prev_close" not in out:
                el_pct = soup.select_one("[jsname='Fe7oBc']") or soup.select_one("div.JwB6zf")
                if el_pct:
                    aria_p = _norm_txt(el_pct.get("aria-label") or "")
                    pct_v = _parse_gf_num(el_pct.get_text(" ", strip=True), min_val=0.001)
                    if pct_v is not None:
                        if any(k in aria_p for k in ("baixa", "queda", "down", "caiu", "menos")):
                            pct_v = -abs(pct_v)
                        elif any(k in aria_p for k in ("alta", "subiu", "up", "mais")):
                            pct_v = abs(pct_v)
                        if (1.0 + pct_v / 100.0) > 0:
                            out["prev_close"] = out["last_price"] / (1.0 + pct_v / 100.0)
    except Exception:
        pass
    finally:
        if soup is not None:
            soup.decompose()
    return out


@st.cache_data(ttl=120, show_spinner=False, max_entries=10)
def buscar_dados_ibov_google(periodo: str, _v: int = 4) -> dict:
    tk = yf.Ticker("^BVSP")
    gf = _fetch_google_finance_ibov()
    last_price = gf.get("last_price")
    prev_close = gf.get("prev_close")
    abertura = gf.get("abertura")
    alta = gf.get("alta")
    baixa = gf.get("baixa")
    alt_52s = gf.get("alt_52s")
    bai_52s = gf.get("bai_52s")
    dt_ult = gf.get("dt_ult")
    serie = pd.Series(dtype=float)

    try:
        try:
            fi = tk.fast_info
            if fi:
                last_price = last_price or fi.get("lastPrice") or fi.get("regularMarketPrice")
                prev_close = prev_close or fi.get("previousClose") or fi.get("regularMarketPreviousClose")
                abertura = abertura or fi.get("open")
                alta = alta or fi.get("dayHigh")
                baixa = baixa or fi.get("dayLow")
                alt_52s = alt_52s or fi.get("yearHigh")
                bai_52s = bai_52s or fi.get("yearLow")
        except Exception:
            pass

        if any(v is None for v in (last_price, prev_close, abertura, alta, baixa, alt_52s, bai_52s, dt_ult)):
            try:
                info_ib = tk.info or {}
                last_price = last_price or info_ib.get("regularMarketPrice") or info_ib.get("currentPrice")
                prev_close = prev_close or info_ib.get("previousClose") or info_ib.get("regularMarketPreviousClose")
                abertura = abertura or info_ib.get("regularMarketOpen") or info_ib.get("open")
                alta = alta or info_ib.get("regularMarketDayHigh") or info_ib.get("dayHigh")
                baixa = baixa or info_ib.get("regularMarketDayLow") or info_ib.get("dayLow")
                alt_52s = alt_52s or info_ib.get("fiftyTwoWeekHigh")
                bai_52s = bai_52s or info_ib.get("fiftyTwoWeekLow")
                if dt_ult is None and info_ib.get("regularMarketTime"):
                    dt_ult = datetime.fromtimestamp(float(info_ib["regularMarketTime"]), tz=timezone.utc).astimezone(BRT).replace(tzinfo=None)
            except Exception:
                pass

        h1y = tk.history(period="1y", interval="1d", auto_adjust=False)
        if h1y is not None and not h1y.empty:
            h1y.index = _idx_para_brt_naive(h1y.index)

        h5d = None
        if periodo in ("1 D", "5 D") or h1y is None or h1y.empty:
            h5d = tk.history(period="2d" if periodo == "1 D" else "5d", interval="1m" if periodo == "1 D" else "5m", auto_adjust=False)
            if (h5d is None or h5d.empty) and periodo == "1 D":
                h5d = tk.history(period="5d", interval="5m", auto_adjust=False)
            if h5d is not None and not h5d.empty:
                h5d.index = _idx_para_brt_naive(h5d.index)

        if h1y is not None and not h1y.empty:
            ult = h1y.iloc[-1]
            if abertura is None and pd.notna(ult.get("Open")):
                abertura = float(ult["Open"])
            if alta is None and pd.notna(ult.get("High")):
                alta = float(ult["High"])
            if baixa is None and pd.notna(ult.get("Low")):
                baixa = float(ult["Low"])
            if prev_close is None and len(h1y) >= 2:
                prev_close = float(h1y["Close"].dropna().iloc[-2])
            if alt_52s is None and "High" in h1y.columns:
                alt_52s = float(h1y["High"].dropna().max())
            if bai_52s is None and "Low" in h1y.columns:
                bai_52s = float(h1y["Low"].dropna().min())
            if alta and alt_52s:
                alt_52s = max(float(alt_52s), float(alta))
            if baixa and bai_52s:
                bai_52s = min(float(bai_52s), float(baixa))

        if periodo == "1 D":
            if h5d is not None and not h5d.empty and "Close" in h5d.columns:
                c5 = h5d["Close"].dropna()
                if not c5.empty:
                    ult_d = dt_ult.date() if (dt_ult is not None and dt_ult.date() in set(c5.index.date)) else c5.index.date[-1]
                    serie = c5[c5.index.date == ult_d].copy()
                    ant = c5[c5.index.date < ult_d]
                    if not ant.empty and not prev_close:
                        prev_close = float(ant.iloc[-1])
            elif h1y is not None and not h1y.empty:
                serie = h1y["Close"].dropna().tail(1).copy()
            if last_price and float(last_price) > 0:
                lp_f = float(last_price)
                if serie.empty:
                    ts_add = pd.Timestamp(dt_ult) if dt_ult is not None else pd.Timestamp.now(BRT).tz_localize(None)
                    serie = pd.Series([lp_f], index=pd.DatetimeIndex([ts_add]))
                else:
                    ts_fim = pd.Timestamp(dt_ult) if (dt_ult is not None and dt_ult.date() == serie.index[-1].date()) else serie.index[-1]
                    if ts_fim > serie.index[-1]:
                        serie.loc[ts_fim] = lp_f
                    else:
                        serie.iloc[-1] = lp_f
                    serie = serie.sort_index()
        elif periodo == "5 D":
            if h5d is not None and not h5d.empty and "Close" in h5d.columns:
                serie = h5d["Close"].dropna().copy()
                if last_price and float(last_price) > 0 and not serie.empty:
                    ts_fim = pd.Timestamp(dt_ult) if (dt_ult is not None and dt_ult.date() == serie.index[-1].date()) else serie.index[-1]
                    if ts_fim > serie.index[-1]:
                        serie.loc[ts_fim] = float(last_price)
                    else:
                        serie.iloc[-1] = float(last_price)
                    serie = serie.sort_index()
        else:
            mapa_per = {
                "1 M": ("1mo", "1d"),
                "6 M": ("6mo", "1d"),
                "YTD": ("ytd", "1d"),
                "1 A": ("1y", "1d"),
                "5 A": ("5y", "1wk"),
                "Máx": ("max", "1wk"),
            }
            per_yf, int_yf = mapa_per.get(periodo, ("1mo", "1d"))
            df_p = h1y if periodo == "1 A" else tk.history(period=per_yf, interval=int_yf, auto_adjust=False)
            if df_p is not None and not df_p.empty and "Close" in df_p.columns:
                if periodo != "1 A":
                    df_p.index = _idx_para_brt_naive(df_p.index)
                serie = df_p["Close"].dropna().copy()
                if last_price and float(last_price) > 0 and not serie.empty:
                    d_lp = dt_ult.date() if dt_ult is not None else serie.index[-1].date()
                    ts_lp = pd.Timestamp(d_lp)
                    if ts_lp > serie.index[-1].normalize():
                        serie.loc[ts_lp] = float(last_price)
                    elif ts_lp == serie.index[-1].normalize():
                        serie.iloc[-1] = float(last_price)
                    serie = serie.sort_index()

        if dt_ult is None and not serie.empty:
            dt_ult = serie.index[-1].to_pydatetime()
    except Exception:
        pass

    ref_px = float(prev_close) if (periodo == "1 D" and prev_close) else (float(serie.iloc[0]) if not serie.empty else None)
    return {
        "serie": serie,
        "ref_px": ref_px,
        "dt_ult": dt_ult,
        "prev_close": float(prev_close) if prev_close else None,
        "abertura": float(abertura) if abertura else None,
        "alta": float(alta) if alta else None,
        "baixa": float(baixa) if baixa else None,
        "alt_52s": float(alt_52s) if alt_52s else None,
        "bai_52s": float(bai_52s) if bai_52s else None,
    }

@st.fragment
def render_widget_ibov_google():
    meses_pt = {
        1: "jan.", 2: "fev.", 3: "mar.", 4: "abr.", 5: "mai.", 6: "jun.",
        7: "jul.", 8: "ago.", 9: "set.", 10: "out.", 11: "nov.", 12: "dez.",
    }
    periodos_g = ["1 D", "5 D", "1 M", "6 M", "YTD", "1 A", "5 A", "Máx"]
    mapa_sub_ib = {
        "1 D": "Pregão de hoje",
        "5 D": "Últimos 5 dias",
        "1 M": "Últimos 30 dias",
        "6 M": "Últimos 6 meses",
        "YTD": "Acumulado no ano (YTD)",
        "1 A": "Últimos 12 meses",
        "5 A": "Últimos 5 anos",
        "Máx": "Histórico completo",
    }

    with st.container(border=True):
        st.markdown(
            "<span class='ibov-google-anchor' style='display:none;'></span>"
            "<style>"
            "div[data-testid='stElementContainer']:has(.ibov-google-anchor),"
            "div.element-container:has(.ibov-google-anchor),"
            "div[data-testid='stElementContainer']:has(.ibov-chart-inner-host),"
            "div.element-container:has(.ibov-chart-inner-host){display:none!important;margin:0!important;padding:0!important;height:0!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor){"
            "padding:14px 16px!important;"
            "background:linear-gradient(145deg, rgba(16,32,68,0.28) 0%, rgba(10,16,30,0.96) 100%)!important;"
            "border:1px solid rgba(59,130,246,0.34)!important;border-radius:14px!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) > div,"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) [data-testid='stVerticalBlock']{"
            "padding-top:0!important;padding-bottom:0!important;margin-top:0!important;margin-bottom:0!important;gap:10px!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) [data-testid='stElementContainer']{margin-bottom:0!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) [data-testid='stMarkdown'],"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) [data-testid='stMarkdownContainer'],"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) .stMarkdown{margin-bottom:0!important;padding-bottom:0!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) [data-testid='stButtonGroup'] button,"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-google-anchor) div[role='radiogroup'] label{"
            "padding:4px 7px!important;min-height:32px!important;font-size:12px!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-chart-inner-host){"
            "padding:12px 14px!important;background:rgba(0,0,0,0.22)!important;border:1px solid rgba(59,130,246,0.24)!important;border-radius:12px!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.ibov-chart-inner-host) [data-testid='stCaptionContainer'] p{margin-bottom:0!important;}"
            "</style>",
            unsafe_allow_html=True,
        )

        if hasattr(st, "segmented_control"):
            periodo_sel = st.session_state.get("ibov_google_per", "1 D") or "1 D"
        else:
            periodo_sel = st.session_state.get("ibov_google_per_rad", "1 D")

        dados_ib = buscar_dados_ibov_google(periodo_sel)
        serie = dados_ib["serie"]
        ref_px = dados_ib["ref_px"]
        dt_ult = dados_ib["dt_ult"]

        if serie.empty:
            st.markdown(
                "<div style='display:flex; align-items:center; gap:10px; margin-bottom:6px;'>"
                "<span style='display:inline-flex; align-items:center; justify-content:center; width:38px; height:38px; "
                "border-radius:9px; background:#1a73e8; color:#fff; font-weight:800; font-size:11px;'>IBOV</span>"
                "<div><div style='font-size:15px; font-weight:800; line-height:1.15;'>Ibovespa</div>"
                "<div style='font-size:11px; opacity:0.7;'>INDEXBVMF: IBOV</div></div></div>",
                unsafe_allow_html=True,
            )
            st.caption("Cotação do Ibovespa temporariamente indisponível.")
            return

        p_fim = float(serie.iloc[-1])
        ref_val = float(ref_px) if (ref_px is not None and ref_px > 0) else float(serie.iloc[0])
        diff_val = p_fim - ref_val
        diff_pct = (diff_val / ref_val) * 100.0 if ref_val > 0 else 0.0

        if abs(diff_pct) < 0.005:
            cor_ln = "#9aa0a6"
            fill_ln = "rgba(154,160,166,0.15)"
            pill_bg = "rgba(154,160,166,0.20)"
            pill_bd = "rgba(154,160,166,0.40)"
            pill_fg = "#e5e7eb"
            seta_txt = ""
        elif diff_val > 0:
            cor_ln = "#22c55e"
            fill_ln = "rgba(34,197,94,0.17)"
            pill_bg = "rgba(34,197,94,0.16)"
            pill_bd = "rgba(34,197,94,0.42)"
            pill_fg = "#4ade80"
            seta_txt = "↑ "
        else:
            cor_ln = "#ef4444"
            fill_ln = "rgba(239,68,68,0.19)"
            pill_bg = "rgba(239,68,68,0.18)"
            pill_bd = "rgba(239,68,68,0.44)"
            pill_fg = "#f87171"
            seta_txt = "↓ "

        sinal_abs = "+" if diff_val > 0.004 else ""
        lbl_jan = "hoje" if periodo_sel == "1 D" else f"({periodo_sel})"
        if dt_ult is not None:
            dt_str = f"{dt_ult.day} de {meses_pt.get(dt_ult.month, '')}, {dt_ult.strftime('%H:%M')} BRT"
        else:
            dt_str = datetime.now(BRT).strftime("%d/%m/%Y %H:%M BRT")

        st.markdown(
            "<div style='display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:6px;'>"
            "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.11); border-radius:11px; "
            "padding:8px 12px; display:flex; align-items:center; gap:11px;'>"
            "<span style='display:inline-flex; align-items:center; justify-content:center; width:38px; height:38px; "
            "border-radius:9px; background:#1a73e8; color:#ffffff; font-weight:800; font-size:11px; flex-shrink:0;'>IBOV</span>"
            "<div>"
            "<div style='font-size:15.5px; font-weight:800; color:#f8fafc; line-height:1.15;'>Ibovespa</div>"
            "<div style='font-size:11px; opacity:0.70; margin-top:2px;'>INDEXBVMF: IBOV</div>"
            "</div>"
            "</div>"
            "<div style='text-align:right;'>"
            f"<div style='font-size:11px; opacity:0.68; letter-spacing:0.3px;'>INDEXBVMF • IBOV · {html.escape(dt_str)}</div>"
            "<div style='display:flex; align-items:center; justify-content:flex-end; gap:8px; flex-wrap:wrap; margin-top:2px;'>"
            f"<span style='font-size:24px; font-weight:800; color:#f8fafc; line-height:1.1;'>{fmt_num(p_fim)}</span>"
            "<span style='font-size:11px; opacity:0.70;'>pts</span>"
            f"<span style='padding:2px 9px; border-radius:999px; font-size:11.5px; font-weight:700; "
            f"background:{pill_bg}; color:{pill_fg}; border:1px solid {pill_bd};'>{seta_txt}{fmt_num(abs(diff_pct) if diff_pct < 0 else diff_pct)}%</span>"
            f"<span style='font-size:12px; font-weight:700; color:{pill_fg};'>{sinal_abs}{fmt_num(diff_val)} {lbl_jan}</span>"
            "</div>"
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )

        if hasattr(st, "segmented_control"):
            periodo_sel_new = st.segmented_control(
                "Período IBOV:",
                options=periodos_g,
                default=periodo_sel,
                label_visibility="collapsed",
                key="ibov_google_per",
                width="stretch",
            )
            if not periodo_sel_new:
                periodo_sel_new = periodo_sel
        else:
            periodo_sel_new = st.radio(
                "Período IBOV:",
                options=periodos_g,
                index=periodos_g.index(periodo_sel) if periodo_sel in periodos_g else 0,
                horizontal=True,
                label_visibility="collapsed",
                key="ibov_google_per_rad",
            )

        if periodo_sel_new != periodo_sel:
            st.rerun()

        with st.container(border=True):
            st.markdown(
                "<span class='ibov-chart-inner-host' style='display:none;'></span>"
                "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:2px;'>"
                "<div style='display:flex; align-items:center; gap:9px;'>"
                "<div style='width:30px; height:30px; border-radius:7px; background:rgba(148,163,184,0.12); border:1px solid rgba(148,163,184,0.24); "
                "display:flex; align-items:center; justify-content:center; font-size:14px; flex-shrink:0;'>📈</div>"
                "<div>"
                "<div style='font-size:13.5px; font-weight:700; color:#f8fafc; line-height:1.15;'>Desempenho no Período</div>"
                f"<div style='font-size:11px; opacity:0.68;'>{mapa_sub_ib.get(periodo_sel, periodo_sel)}</div>"
                "</div>"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )

            fig_ib = go.Figure()
            fmt_hv = "%{x|%d/%m %H:%M}" if periodo_sel in ("1 D", "5 D") else "%{x|%d/%m/%Y}"
            fig_ib.add_trace(
                go.Scatter(
                    x=serie.index,
                    y=serie.values,
                    mode="lines",
                    name="IBOV",
                    line=dict(color=cor_ln, width=2.2),
                    fill="tozeroy",
                    fillcolor=fill_ln,
                    hovertemplate=f"{fmt_hv}<br><b>%{{y:,.2f}} pts</b><extra></extra>",
                )
            )
            fig_ib.add_trace(
                go.Scatter(
                    x=[serie.index[-1]],
                    y=[p_fim],
                    mode="markers",
                    marker=dict(color=cor_ln, size=8, line=dict(color="#ffffff", width=2)),
                    hoverinfo="skip",
                )
            )

            y_vals_all = list(serie.values) + [ref_val]
            y_min = min(y_vals_all)
            y_max = max(y_vals_all)
            pad_y = (y_max - y_min) * 0.14 if y_max > y_min else max(50.0, p_fim * 0.01)
            y_lo = max(0.0, y_min - pad_y)
            y_hi = y_max + pad_y
            ticks_ib = _calc_ticks_y_i10(y_lo, y_hi)
            ref_lbl = f"Pré-fechamento<br><b>{fmt_num(ref_val)}</b>" if periodo_sel == "1 D" else f"Início<br><b>{fmt_num(ref_val)}</b>"

            fig_ib.add_hline(
                y=ref_val,
                line_dash="dot",
                line_width=1.3,
                line_color="rgba(154,160,166,0.65)",
            )
            fig_ib.update_layout(
                height=195,
                margin=dict(l=62, r=70, t=12, b=24),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                separators=",.",
                showlegend=False,
                hovermode="x unified",
                dragmode="pan",
                xaxis=dict(
                    showgrid=False,
                    zeroline=False,
                    showline=True,
                    linecolor="rgba(148,163,184,0.28)",
                    tickfont=dict(size=10),
                    tickformat="%H:%M" if periodo_sel == "1 D" else ("%d/%m" if periodo_sel in ("5 D", "1 M", "6 M", "YTD") else "%m/%Y"),
                    nticks=5,
                    showspikes=True,
                    spikemode="across",
                    spikesnap="cursor",
                    spikethickness=1,
                    spikecolor="rgba(148,163,184,0.55)",
                    spikedash="dash",
                ),
                yaxis=dict(
                    side="left",
                    showgrid=True,
                    gridcolor="rgba(255,255,255,0.08)",
                    zeroline=False,
                    tickfont=dict(size=10),
                    range=[y_lo, y_hi],
                    tickmode="array",
                    tickvals=ticks_ib,
                    ticktext=[fmt_num(tv, 0) for tv in ticks_ib],
                    showspikes=True,
                    spikemode="across",
                    spikesnap="cursor",
                    spikethickness=1,
                    spikecolor="rgba(148,163,184,0.55)",
                    spikedash="dash",
                ),
                annotations=[
                    dict(
                        xref="paper",
                        x=0.99,
                        y=ref_val,
                        xanchor="right",
                        yanchor="bottom",
                        text=ref_lbl,
                        showarrow=False,
                        align="right",
                        font=dict(size=9.5, color="rgba(200,205,213,0.88)"),
                    ),
                    dict(
                        xref="paper",
                        x=1.01,
                        y=p_fim,
                        xanchor="left",
                        yanchor="middle",
                        text=f"<b>{fmt_num(p_fim)}</b>",
                        showarrow=False,
                        font=dict(color="white", size=10),
                        bgcolor=cor_ln,
                        borderpad=3,
                    ),
                ],
            )
            st.plotly_chart(
                fig_ib,
                use_container_width=True,
                config={"scrollZoom": True, "displaylogo": False, "modeBarButtonsToRemove": ["zoom2d", "zoomIn2d", "zoomOut2d", "lasso2d", "select2d"]},
                key="ibov_google_chart",
            )
            st.caption("💡 DEXTools: Segure **Shift + Botão Esquerdo e arraste** (ou clique em **📏 Medir**) para medir % · Scroll para zoom")

        pf_s = fmt_num(dados_ib["prev_close"]) if dados_ib.get("prev_close") is not None else "—"
        ab_s = fmt_num(dados_ib["abertura"]) if dados_ib.get("abertura") is not None else "—"
        al_s = fmt_num(dados_ib["alta"]) if dados_ib.get("alta") is not None else "—"
        bx_s = fmt_num(dados_ib["baixa"]) if dados_ib.get("baixa") is not None else "—"
        a52_s = fmt_num(dados_ib["alt_52s"]) if dados_ib.get("alt_52s") is not None else "—"
        b52_s = fmt_num(dados_ib["bai_52s"]) if dados_ib.get("bai_52s") is not None else "—"

        st.markdown(
            "<div class='ibov-cards-bot' style='display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin:0 0 15px 0;'>"
            "<div style='background:linear-gradient(145deg, rgba(59,130,246,0.12) 0%, rgba(13,20,36,0.94) 100%); border:1px solid rgba(59,130,246,0.34); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(59,130,246,0.20); border:1px solid rgba(96,165,250,0.55); color:#60a5fa; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>↗</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Abertura</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{ab_s}</div></div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(34,197,94,0.12) 0%, rgba(11,26,18,0.94) 100%); border:1px solid rgba(34,197,94,0.34); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(34,197,94,0.20); border:1px solid rgba(74,222,128,0.55); color:#4ade80; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>↑</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Alta</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{al_s}</div></div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(168,85,247,0.12) 0%, rgba(20,14,34,0.94) 100%); border:1px solid rgba(168,85,247,0.34); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(168,85,247,0.20); border:1px solid rgba(192,132,252,0.55); color:#c084fc; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>★</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Alt 52 sem</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{a52_s}</div></div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(148,163,184,0.12) 0%, rgba(15,23,38,0.94) 100%); border:1px solid rgba(148,163,184,0.32); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(148,163,184,0.18); border:1px solid rgba(148,163,184,0.48); color:#cbd5e1; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>●</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Fech. ant.</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{pf_s}</div></div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(239,68,68,0.12) 0%, rgba(28,13,16,0.94) 100%); border:1px solid rgba(239,68,68,0.34); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(239,68,68,0.20); border:1px solid rgba(248,113,113,0.55); color:#f87171; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>↓</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Baixa</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{bx_s}</div></div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(245,158,11,0.12) 0%, rgba(26,20,10,0.94) 100%); border:1px solid rgba(245,158,11,0.34); border-radius:10px; padding:8px 10px; display:flex; align-items:center; gap:9px;'>"
            "<span style='width:26px; height:26px; border-radius:50%; background:rgba(245,158,11,0.20); border:1px solid rgba(251,191,36,0.55); color:#fbbf24; font-size:12px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>▼</span>"
            "<div style='min-width:0;'><div style='font-size:10.5px; opacity:0.72;'>Bai 52 sem</div>"
            f"<div style='font-size:13.5px; font-weight:800; color:#f8fafc; margin-top:1px;'>{b52_s}</div></div>"
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )


def _yf_sym(t: str) -> str:
    """Símbolo no Yahoo Finance: cripto já vem como 'BTC-BRL'; ativos da B3 recebem '.SA'."""
    return t if "-" in t else f"{t}.SA"


def buscar_divs_e_precos_carteira(tickers_tuple: tuple[str, ...]) -> dict[str, dict]:
    if not tickers_tuple:
        return {}

    def _one(t: str):
        px = pd.Series(dtype=float)
        divs = pd.Series(dtype=float)
        try:
            tk = yf.Ticker(_yf_sym(t))
            try:
                hist = tk.history(period="5y", interval="1d", auto_adjust=False)
                if hist is not None and not hist.empty and "Close" in hist.columns:
                    px = hist["Close"].dropna()
                    if not px.empty:
                        px.index = _idx_para_brt_naive(px.index)
            except Exception:
                pass
            try:
                d_raw = tk.dividends
                if d_raw is not None and not d_raw.empty:
                    d_raw = d_raw[d_raw > 0].dropna()
                    if not d_raw.empty:
                        d_raw.index = _idx_para_brt_naive(d_raw.index)
                        divs = d_raw.sort_index()
            except Exception:
                pass
        except Exception:
            pass
        return t, {"px": px, "divs": divs}

    out: dict[str, dict] = {}
    faltantes: list[str] = []
    vistos: set[str] = set()
    for t in tickers_tuple:
        if t in vistos:
            continue
        vistos.add(t)
        cached = _CACHE_DIVS_CART.get(t)
        if cached is not _CACHE_MISS:
            out[t] = cached
        else:
            faltantes.append(t)

    if faltantes:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for t, res in ex.map(_one, faltantes):
                ttl_res = None if (not res["px"].empty or not res["divs"].empty) else 120
                _CACHE_DIVS_CART.set(t, res, ttl=ttl_res)
                out[t] = res
        gc.collect()
    return out


def _pick_row(df: pd.DataFrame, candidatos: list[str], col) -> float | None:
    if df is None or df.empty or col not in df.columns:
        return None
    idx_map = {str(i).strip().lower(): i for i in df.index}
    for cand in candidatos:
        key = cand.lower()
        if key in idx_map:
            val = df.loc[idx_map[key], col]
            if pd.notna(val):
                return float(val)
    return None


def _buscar_historico_fundamentalista_base(ticker: str) -> tuple[list[dict], bool, str, str, dict]:
    tk_up = str(ticker or "").strip().upper()
    cached = _CACHE_HIST_FUND.get(tk_up)
    if cached is not _CACHE_MISS:
        return cached

    tk = yf.Ticker(f"{tk_up}.SA")
    with ThreadPoolExecutor(max_workers=3) as ex_hf:
        fut_det = ex_hf.submit(buscar_detalhes_fundamentus, tk_up)
        fut_px = ex_hf.submit(lambda: tk.history(period="7y", interval="1d", auto_adjust=False))
        fut_info = ex_hf.submit(lambda: tk.info or {})
        det_fund = fut_det.result()
        hist_px = fut_px.result()
        info = fut_info.result()

    setor_str = det_fund.get("Setor", "").lower()
    eh_banco_seg = any(k in setor_str for k in ("intermediários financeiros", "bancos", "previdência e seguros"))

    if hist_px is not None and not hist_px.empty:
        hist_px.index = pd.to_datetime(hist_px.index).tz_localize(None)
    else:
        hist_px = pd.DataFrame()

    acoes_fund = parse_br_num(det_fund.get("Nro. Ações"))
    cot_fund = parse_br_num(det_fund.get("Cotação"))
    val_merc_fd_chk = parse_br_num(det_fund.get("Valor de mercado"))
    if acoes_fund and val_merc_fd_chk and cot_fund and cot_fund > 0:
        acoes_equiv = val_merc_fd_chk / cot_fund
        razao_unit = acoes_fund / acoes_equiv if acoes_equiv > 0 else 1.0
        if 1.8 <= razao_unit <= 10.2 and abs(razao_unit - round(razao_unit)) < 0.15:
            acoes_info = acoes_fund / round(razao_unit)
        else:
            acoes_info = acoes_fund
    elif val_merc_fd_chk and cot_fund and cot_fund > 0:
        acoes_info = val_merc_fd_chk / cot_fund
    else:
        acoes_info = acoes_fund or info.get("sharesOutstanding")

    cot_yf_live = None
    try:
        fi_h = tk.fast_info
        if fi_h:
            cot_yf_live = fi_h.get("lastPrice") or fi_h.get("regularMarketPrice")
    except Exception:
        pass
    cot_atual = cot_yf_live or info.get("currentPrice") or info.get("regularMarketPrice") or cot_fund
    if not cot_atual and not hist_px.empty:
        cot_atual = float(hist_px["Close"].iloc[-1])

    # 1) Tenta buscar histórico oficial da CVM (DFP + ITR) em Reais (R$)
    cvm_anuais, cvm_ttm = buscar_dados_cvm_empresa(ticker, det_fund)
    linhas: list[dict] = []
    fonte_anual = "CVM" if cvm_anuais else "Yahoo"
    fin_curr = "BRL"

    if cvm_anuais:
        anos_exibir = sorted(cvm_anuais.keys())[-4:]
        for ano in anos_exibir:
            met = cvm_anuais[ano]
            rec = met.get("rec")
            lbr = met.get("lbr")
            lliq = met.get("lliq")
            patr = met.get("patr")
            div_liq = None if eh_banco_seg else met.get("div_liq")
            ebitda = None if eh_banco_seg else met.get("ebitda")

            px_ano = None
            if not hist_px.empty:
                sub = hist_px[hist_px.index.year == ano]
                if not sub.empty:
                    px_ano = float(sub["Close"].iloc[-1])

            vpa = (patr / acoes_info) if (patr and acoes_info and acoes_info > 0) else None
            val_merc = (px_ano * acoes_info) if (px_ano and acoes_info and acoes_info > 0) else None
            pl = (val_merc / lliq) if (val_merc and lliq and lliq != 0) else None
            pvp = (val_merc / patr) if (val_merc and patr and patr != 0) else None
            pebitda = (val_merc / ebitda) if (not eh_banco_seg and val_merc and ebitda and ebitda != 0) else None
            marg_liq = (lliq / rec * 100.0) if (lliq is not None and rec and rec != 0) else None

            linhas.append({
                "ano": str(ano), "pl": pl, "pvp": pvp, "vpa": vpa, "div_liq": div_liq,
                "marg_liq": marg_liq, "ebitda": ebitda, "pebitda": pebitda,
                "val_merc": val_merc, "lliq": lliq, "lbr": lbr, "rec": rec, "is_atual": False,
            })
    else:
        # Fallback Yahoo Finance com auto-detecção de balanço em USD (mesmo quando info["financialCurrency"] diz "BRL")
        fin = tk.financials
        bal = tk.balance_sheet
        fin_curr = (info.get("financialCurrency") or "BRL").upper()

        if fin_curr == "BRL" and fin is not None and not fin.empty:
            cols_f_chk = sorted(list(fin.columns), key=lambda c: pd.to_datetime(c))
            rec_yf_chk = _pick_row(fin, ["Total Revenue", "Operating Revenue"], cols_f_chk[-1])
            rec_fd_chk = parse_br_num(det_fund.get("Receita Líquida"))
            if rec_yf_chk and rec_fd_chk and 3.5 <= (rec_fd_chk / rec_yf_chk) <= 8.0:
                fin_curr = "USD"
            elif bal is not None and not bal.empty:
                cols_b_chk = sorted(list(bal.columns), key=lambda c: pd.to_datetime(c))
                pl_yf_chk = _pick_row(bal, ["Stockholders Equity", "Total Equity Gross Minority Interest", "Common Stock Equity"], cols_b_chk[-1])
                pl_fd_chk = parse_br_num(det_fund.get("Patrim. Líq"))
                if pl_yf_chk and pl_fd_chk and 3.5 <= (pl_fd_chk / pl_yf_chk) <= 8.0:
                    fin_curr = "USD"

        fx_series = buscar_cambio_brl(fin_curr) if fin_curr != "BRL" else pd.Series(dtype=float)

        if fin is not None and not fin.empty:
            cols_fin = sorted(list(fin.columns), key=lambda c: pd.to_datetime(c))
            cols_bal = list(bal.columns) if (bal is not None and not bal.empty) else []

            for col_f in cols_fin[-4:]:
                ano = pd.to_datetime(col_f).year
                col_b = next((cb for cb in cols_bal if pd.to_datetime(cb).year == ano), None)

                fx_med, fx_fim = 1.0, 1.0
                if fin_curr != "BRL" and not fx_series.empty:
                    sub_fx = fx_series[fx_series.index.year == ano]
                    if not sub_fx.empty:
                        fx_med = float(sub_fx.mean())
                        fx_fim = float(sub_fx.iloc[-1])
                    else:
                        fx_med = float(fx_series.iloc[-1])
                        fx_fim = fx_med

                rec = _pick_row(fin, ["Total Revenue", "Operating Revenue"], col_f)
                lbr = _pick_row(fin, ["Gross Profit"], col_f)
                lliq = _pick_row(fin, ["Net Income", "Net Income Common Stockholders"], col_f)
                ebitda = None
                if not eh_banco_seg:
                    ebitda = _pick_row(fin, ["EBITDA", "Normalized EBITDA"], col_f)
                    if ebitda is None:
                        ebit = _pick_row(fin, ["Operating Income", "EBIT"], col_f)
                        dep = _pick_row(fin, ["Reconciled Depreciation", "Depreciation And Amortization"], col_f)
                        if ebit is not None and dep is not None:
                            ebitda = ebit + dep

                if rec is None and lliq is None and ebitda is None:
                    continue

                if rec is not None:
                    rec *= fx_med
                if lbr is not None:
                    lbr *= fx_med
                if lliq is not None:
                    lliq *= fx_med
                if ebitda is not None:
                    ebitda *= fx_med

                patr = _pick_row(bal, ["Stockholders Equity", "Total Equity Gross Minority Interest", "Common Stock Equity"], col_b) if col_b is not None else None
                if patr is not None:
                    patr *= fx_fim

                div_liq = None
                if not eh_banco_seg and col_b is not None:
                    div_liq = _pick_row(bal, ["Net Debt"], col_b)
                    if div_liq is None:
                        div_tot = _pick_row(bal, ["Total Debt"], col_b)
                        caixa = _pick_row(bal, ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"], col_b)
                        if div_tot is not None and caixa is not None:
                            div_liq = div_tot - caixa
                    if div_liq is not None:
                        div_liq *= fx_fim

                acoes = acoes_fund or (_pick_row(bal, ["Ordinary Shares Number", "Share Issued"], col_b) if col_b is not None else None) or acoes_info
                px_ano = None
                if not hist_px.empty:
                    sub = hist_px[hist_px.index.year == ano]
                    if not sub.empty:
                        px_ano = float(sub["Close"].iloc[-1])

                vpa = (patr / acoes) if (patr and acoes and acoes > 0) else None
                val_merc = (px_ano * acoes) if (px_ano and acoes and acoes > 0) else None
                pl = (val_merc / lliq) if (val_merc and lliq and lliq != 0) else None
                pvp = (val_merc / patr) if (val_merc and patr and patr != 0) else None
                pebitda = (val_merc / ebitda) if (not eh_banco_seg and val_merc and ebitda and ebitda != 0) else None
                marg_liq = (lliq / rec * 100) if (lliq is not None and rec and rec != 0) else None

                linhas.append({
                    "ano": str(ano), "pl": pl, "pvp": pvp, "vpa": vpa, "div_liq": div_liq,
                    "marg_liq": marg_liq, "ebitda": ebitda, "pebitda": pebitda,
                    "val_merc": val_merc, "lliq": lliq, "lbr": lbr, "rec": rec, "is_atual": False,
                })

    # 2) Linha ÚLT. 12M (combina CVM TTM + Fundamentus para precisão máxima em bancos e não bancos)
    fx_atual = 1.0
    if fin_curr != "BRL":
        fx_s = buscar_cambio_brl(fin_curr)
        if not fx_s.empty:
            fx_atual = float(fx_s.iloc[-1])

    rec_fund_12 = parse_br_num(det_fund.get("Receita Líquida"))
    lliq_fund_12 = parse_br_num(det_fund.get("Lucro Líquido"))
    marg_br_pct = parse_br_num(det_fund.get("Marg. Bruta"))
    lbr_fund_12 = (rec_fund_12 * marg_br_pct / 100.0) if (rec_fund_12 is not None and marg_br_pct is not None) else None

    if eh_banco_seg and cvm_ttm:
        rec_12 = cvm_ttm.get("rec") or rec_fund_12
        lbr_12 = cvm_ttm.get("lbr") or lbr_fund_12
        lliq_12 = cvm_ttm.get("lliq") or lliq_fund_12
    else:
        rec_12 = rec_fund_12 or (cvm_ttm.get("rec") if cvm_ttm else None) or (info.get("totalRevenue") * fx_atual if info.get("totalRevenue") else None)
        lbr_12 = lbr_fund_12 or (cvm_ttm.get("lbr") if cvm_ttm else None) or (info.get("grossProfits") * fx_atual if info.get("grossProfits") else None)
        lliq_12 = lliq_fund_12 or (cvm_ttm.get("lliq") if cvm_ttm else None) or (info.get("netIncomeToCommon") * fx_atual if info.get("netIncomeToCommon") else None)

    marg_12 = parse_br_num(det_fund.get("Marg. Líquida"))
    if (marg_12 is None or (eh_banco_seg and marg_12 == 0.0)) and lliq_12 is not None and rec_12 and rec_12 != 0:
        marg_12 = (lliq_12 / rec_12) * 100.0

    val_merc_fund = parse_br_num(det_fund.get("Valor de mercado"))
    val_firma_fund = parse_br_num(det_fund.get("Valor da firma"))
    ev_ebitda_fund = parse_br_num(det_fund.get("EV / EBITDA"))
    div_liq_12 = None if eh_banco_seg else (parse_br_num(det_fund.get("Dív. Líquida")) if det_fund.get("Dív. Líquida") is not None else (cvm_ttm.get("div_liq") if cvm_ttm else None))

    ebitda_12 = None
    if not eh_banco_seg:
        if val_firma_fund and ev_ebitda_fund and ev_ebitda_fund != 0:
            ebitda_12 = val_firma_fund / ev_ebitda_fund
        elif cvm_ttm and cvm_ttm.get("ebitda") is not None:
            ebitda_12 = cvm_ttm.get("ebitda")
        elif info.get("ebitda"):
            ebitda_12 = info.get("ebitda") * fx_atual

    vpa_12 = parse_br_num(det_fund.get("VPA"))
    val_merc_12 = val_merc_fund or ((cot_atual * acoes_info) if (cot_atual and acoes_info) else info.get("marketCap"))
    patr_12 = parse_br_num(det_fund.get("Patrim. Líq")) or ((vpa_12 * acoes_info) if (vpa_12 and acoes_info) else None)
    pl_12 = (val_merc_12 / lliq_12) if (val_merc_12 and lliq_12 and lliq_12 != 0) else parse_br_num(det_fund.get("P/L"))
    pvp_12 = (val_merc_12 / patr_12) if (val_merc_12 and patr_12 and patr_12 != 0) else parse_br_num(det_fund.get("P/VP"))
    pebitda_12 = (val_merc_12 / ebitda_12) if (not eh_banco_seg and val_merc_12 and ebitda_12 and ebitda_12 != 0) else None

    linhas.append({
        "ano": "ÚLT. 12M", "pl": pl_12, "pvp": pvp_12, "vpa": vpa_12, "div_liq": div_liq_12,
        "marg_liq": marg_12, "ebitda": ebitda_12, "pebitda": pebitda_12,
        "val_merc": val_merc_12, "lliq": lliq_12, "lbr": lbr_12, "rec": rec_12, "is_atual": False,
    })

    patr_atual = parse_br_num(det_fund.get("Patrim. Líq")) or ((vpa_12 * acoes_info) if (vpa_12 and acoes_info) else None)

    # 2.5) Linha MÉDIA (anos inteiros + meses inéditos do ano atual, sem repetir meses do ano anterior em ÚLT. 12M)
    linhas_anuais = [x for x in linhas if x["ano"] != "ÚLT. 12M"]
    linha_12m = next((x for x in linhas if x["ano"] == "ÚLT. 12M"), None)
    if linhas_anuais:
        ult_ano_dfp = max(int(x["ano"]) for x in linhas_anuais)
        mes_atual_bal = 0
        ano_bal = ult_ano_dfp
        if cvm_ttm and cvm_ttm.get("dt_ref"):
            try:
                dt_parts = str(cvm_ttm["dt_ref"]).split("-")
                ano_bal = int(dt_parts[0])
                mes_atual_bal = int(dt_parts[1])
            except Exception:
                pass
        if ano_bal <= ult_ano_dfp:
            dt_ult_str = (det_fund.get("Últ balanço processado") or "").strip()
            m_dt = re.match(r"^\d{2}/(\d{2})/(\d{4})$", dt_ult_str)
            if m_dt:
                mes_f, ano_f = int(m_dt.group(1)), int(m_dt.group(2))
                if ano_f > ult_ano_dfp:
                    ano_bal, mes_atual_bal = ano_f, mes_f

        meses_novos = mes_atual_bal if (ano_bal > ult_ano_dfp and 1 <= mes_atual_bal <= 12) else 0
        total_meses = len(linhas_anuais) * 12 + meses_novos
        total_anos_eq = total_meses / 12.0

        def _media_ponderada_meses(campo: str) -> float | None:
            pares = [(float(x[campo]), 12) for x in linhas_anuais if x.get(campo) is not None]
            if meses_novos > 0 and linha_12m and linha_12m.get(campo) is not None:
                pares.append((float(linha_12m[campo]), meses_novos))
            if not pares:
                return None
            soma_p = sum(p for _, p in pares)
            return sum(v * p for v, p in pares) / soma_p if soma_p > 0 else None

        def _media_fluxo_anualizado(campo: str, ytd_key: str | None) -> float | None:
            vals_dfp = [float(x[campo]) for x in linhas_anuais if x.get(campo) is not None]
            if len(vals_dfp) != len(linhas_anuais) or not vals_dfp:
                return _media_ponderada_meses(campo)
            soma_total = sum(vals_dfp)
            if meses_novos == 0:
                return soma_total / len(vals_dfp)
            ytd_val = cvm_ttm.get(ytd_key) if (cvm_ttm and ytd_key) else None
            if ytd_val is not None:
                return (soma_total + float(ytd_val)) / total_anos_eq
            val_12m = linha_12m.get(campo) if linha_12m else None
            val_ult_dfp = next((x.get(campo) for x in linhas_anuais if int(x["ano"]) == ult_ano_dfp), None)
            if val_12m is not None and val_ult_dfp is not None:
                frac_rep = (12 - meses_novos) / 12.0
                return (soma_total + float(val_12m) - frac_rep * float(val_ult_dfp)) / total_anos_eq
            return soma_total / len(vals_dfp)

        rec_med = _media_fluxo_anualizado("rec", "ytd_rec")
        lbr_med = _media_fluxo_anualizado("lbr", "ytd_lbr")
        lliq_med = _media_fluxo_anualizado("lliq", "ytd_lliq")
        ebitda_med = None if eh_banco_seg else _media_fluxo_anualizado("ebitda", "ytd_ebitda")
        if lliq_med is not None and rec_med and rec_med != 0:
            marg_med = (lliq_med / rec_med) * 100.0
        else:
            marg_med = _media_ponderada_meses("marg_liq")

        if meses_novos > 0:
            media_info = (
                f" Linha MÉDIA: {len(linhas_anuais)} ano(s) completo(s) + {meses_novos} meses de {ano_bal} "
                f"(descontando os {12 - meses_novos} meses de {ult_ano_dfp} presentes em ÚLT. 12M)."
            )
        else:
            media_info = f" Linha MÉDIA: média dos {len(linhas_anuais)} ano(s) completo(s) acima."

        linhas.append({
            "ano": "MÉDIA",
            "pl": _media_ponderada_meses("pl"),
            "pvp": _media_ponderada_meses("pvp"),
            "vpa": _media_ponderada_meses("vpa"),
            "div_liq": None if eh_banco_seg else _media_ponderada_meses("div_liq"),
            "marg_liq": marg_med,
            "ebitda": ebitda_med,
            "pebitda": None if eh_banco_seg else _media_ponderada_meses("pebitda"),
            "val_merc": _media_ponderada_meses("val_merc"),
            "lliq": lliq_med,
            "lbr": lbr_med,
            "rec": rec_med,
            "is_atual": False,
            "is_media": True,
            "media_info": media_info,
        })

    meta_base = {
        "cot_base_fb": cot_atual,
        "acoes_info": acoes_info,
        "patr_atual": patr_atual,
        "vpa_12": vpa_12,
        "val_merc_12": val_merc_12,
        "pl_12": pl_12,
        "pvp_12": pvp_12,
        "pebitda_12": pebitda_12,
        "div_liq_12": div_liq_12,
        "marg_12": marg_12,
        "ebitda_12": ebitda_12,
        "lliq_12": lliq_12,
        "lbr_12": lbr_12,
        "rec_12": rec_12,
    }
    res_base = (linhas, eh_banco_seg, fin_curr, fonte_anual, meta_base)
    _CACHE_HIST_FUND.set(tk_up, res_base)
    del hist_px, info, tk
    gc.collect()
    return res_base


def buscar_historico_fundamentalista(
    ticker: str,
    cot_live: float | None = None,
    pl_live: float | None = None,
    pvp_live: float | None = None,
    vpa_live: float | None = None,
) -> tuple[list[dict], bool, str, str]:
    linhas_base, eh_banco_seg, fin_curr, fonte_anual, m = _buscar_historico_fundamentalista_base(ticker)
    linhas = [dict(x) for x in linhas_base]
    if not linhas:
        return linhas, eh_banco_seg, fin_curr, fonte_anual

    cot_atual = cot_live or m["cot_base_fb"]
    acoes_info = m["acoes_info"]
    val_merc_12 = m["val_merc_12"]
    lliq_12 = m["lliq_12"]
    patr_atual = m["patr_atual"]
    ebitda_12 = m["ebitda_12"]
    vpa_12 = m["vpa_12"]
    pl_12 = m["pl_12"]
    pvp_12 = m["pvp_12"]
    pebitda_12 = m["pebitda_12"]

    cot_txt = f" (R$ {fmt_num(cot_atual)})" if cot_atual else ""
    val_merc_atual = ((cot_atual * acoes_info) if (cot_atual and acoes_info) else val_merc_12)
    pl_atual = pl_live if pl_live is not None else ((val_merc_atual / lliq_12) if (val_merc_atual and lliq_12 and lliq_12 != 0) else pl_12)
    pvp_atual = pvp_live if pvp_live is not None else ((val_merc_atual / patr_atual) if (val_merc_atual and patr_atual and patr_atual != 0) else pvp_12)
    pebitda_atual = (val_merc_atual / ebitda_12) if (not eh_banco_seg and val_merc_atual and ebitda_12 and ebitda_12 != 0) else pebitda_12

    linhas.append({
        "ano": f"ATUAL{cot_txt}",
        "pl": pl_atual,
        "pvp": pvp_atual,
        "vpa": vpa_live if vpa_live is not None else vpa_12,
        "div_liq": m["div_liq_12"], "marg_liq": m["marg_12"], "ebitda": ebitda_12,
        "pebitda": pebitda_atual, "val_merc": val_merc_atual,
        "lliq": lliq_12, "lbr": m["lbr_12"], "rec": m["rec_12"], "is_atual": True,
    })

    return linhas, eh_banco_seg, fin_curr, fonte_anual


def toggle_favorito(ticker: str):
    favs = list(st.session_state["favoritos"])
    if ticker in favs:
        favs.remove(ticker)
    else:
        favs.append(ticker)
    st.session_state["favoritos"] = favs
    st.session_state["ms_favs"] = favs
    salvar_dados_usuario_nuvem()


DICIONARIO_TERMOS = {
    "IFR (14) / RSI": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Índice de Força Relativa (14 dias) / Relative Strength Index",
        "o_que_e": "Um termômetro de 0 a 100 que mede a velocidade e a intensidade das altas e quedas recentes de uma ação nos últimos 14 pregões.",
        "como_interpretar": "Abaixo de 30 indica ativo muito descontado (sobrevendido). Entre 30 e 48 costuma ser uma excelente região de entrada após respiro. Acima de 70 sinaliza euforia/sobrecompra, com maior risco de correção no curto prazo.",
    },
    "MM20": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Média Móvel Simples de 20 Dias",
        "o_que_e": "É o preço médio de fechamento da ação nos últimos 20 dias úteis (cerca de 1 mês), indicando a tendência de curtíssimo prazo.",
        "como_interpretar": "Quando a cotação trabalha acima da MM20, há força compradora imediata. Se cair muito rápido abaixo dela, pode indicar perda de fôlego no curto prazo.",
    },
    "MM50": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Média Móvel Simples de 50 Dias",
        "o_que_e": "É a média dos preços de fechamento dos últimos 50 pregões (cerca de 2 meses e meio), funcionando como referência de tendência intermediária.",
        "como_interpretar": "Muitas vezes atua como suporte ou resistência natural. Aproximações próximas da MM50 em empresas lucrativas costumam oferecer pontos equilibrados de compra.",
    },
    "MM200": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Média Móvel Simples de 200 Dias",
        "o_que_e": "É a grande média de longo prazo do mercado (cerca de 10 meses de pregões), muito usada por investidores institucionais para definir a tendência principal.",
        "como_interpretar": "Preço acima da MM200 indica tendência primária de alta. Preço muito acima (+25% ou mais) pode significar esticamento; abaixo dela indica tendência de baixa ou fase corretiva.",
    },
    "Razão de Volume": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Razão entre Volume Médio de 5 Dias e 60 Dias",
        "o_que_e": "Compara quanto dinheiro/ações foram negociados nos últimos 5 dias em relação à média dos últimos 60 dias.",
        "como_interpretar": "Valores acima de 1,3x mostram entrada incomum de fluxo (interesse forte do mercado). Em altas, confirma força compradora; em quedas bruscas, indica pressão vendedora.",
    },
    "Distância da Máxima 52 Semanas": {
        "categoria": "📊 Análise Técnica",
        "nome_completo": "Variação Percentual em Relação ao Topo de 1 Ano",
        "o_que_e": "Mostra quantos porcento a cotação atual está abaixo (ou próxima) do maior preço atingido pela ação nos últimos 12 meses.",
        "como_interpretar": "Descontos moderados entre -10% e -25% em empresas boas costumam abrir boas janelas de compra. Perto de 0% indica que o papel está nas máximas do ano.",
    },
    "P/L": {
        "categoria": "💰 Valuation",
        "nome_completo": "Preço sobre Lucro",
        "o_que_e": "Divide o preço da ação pelo lucro anual por ação. Na prática, estima em quantos anos o lucro da empresa pagaria o valor investido, se tudo fosse distribuído.",
        "como_interpretar": "Quanto menor (desde que positivo), mais barata a ação tende a estar (ex: abaixo de 8x a 10x costuma ser descontado na B3). P/L negativo significa que a empresa teve prejuízo nos últimos 12 meses.",
    },
    "P/VP": {
        "categoria": "💰 Valuation",
        "nome_completo": "Preço sobre Valor Patrimonial",
        "o_que_e": "Compara o preço da ação na Bolsa com o valor contábil líquido dos bens e direitos da empresa (Patrimônio Líquido por ação).",
        "como_interpretar": "Abaixo de 1,0 significa que você está pagando menos pelo papel do que vale o patrimônio líquido da empresa no balanço. Acima de 2,0 exige rentabilidade muito alta para se justificar.",
    },
    "LPA": {
        "categoria": "💰 Valuation",
        "nome_completo": "Lucro por Ação",
        "o_que_e": "É o lucro líquido dos últimos 12 meses dividido pela quantidade total de ações da empresa.",
        "como_interpretar": "Mostra quanto lucro cada ação individual gera. Quanto maior e mais crescente ao longo dos anos, mais saudável tende a ser o negócio.",
    },
    "VPA": {
        "categoria": "💰 Valuation",
        "nome_completo": "Valor Patrimonial por Ação",
        "o_que_e": "É o Patrimônio Líquido da empresa (ativos menos dívidas) dividido pelo número de ações.",
        "como_interpretar": "Funciona como um piso contábil de referência. Quando a cotação está abaixo do VPA, o P/VP fica menor que 1,0.",
    },
    "EV/EBITDA": {
        "categoria": "💰 Valuation",
        "nome_completo": "Enterprise Value sobre EBITDA",
        "o_que_e": "Compara o valor total da firma (valor de mercado + dívida líquida) com a geração de caixa operacional anual antes de juros, impostos e depreciação.",
        "como_interpretar": "Muito útil para comparar empresas com diferentes níveis de dívida. Valores baixos (ex: abaixo de 6x a 8x) sugerem geração de caixa barata. Não se aplica a bancos e seguradoras.",
    },
    "DY (Dividend Yield)": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Rendimento de Dividendos (12 meses)",
        "o_que_e": "Mostra o percentual pago em dividendos e JCP nos últimos 12 meses em relação ao preço atual da ação.",
        "como_interpretar": "Para carteiras de renda passiva, yields acima de 6% ao ano costumam ser considerados atrativos. Cuidado apenas com yields pontuais altíssimos vindos de lucros não recorrentes.",
    },
    "DPA (Dividendo por Ação)": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Dividendo por Ação (12m, Médio 6a e Projetivo)",
        "o_que_e": "Valor em reais (R$) que cada ação pagou de proventos nos últimos 12 meses, na média anual dos últimos 6 anos ou na estimativa projetada.",
        "como_interpretar": "Serve de base direta para calcular os Preços-Teto de dividendos. Comparar o DPA de 12 meses com a média de 6 anos ajuda a ver se o pagamento atual é sustentável.",
    },
    "Preço-Teto Bazin": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Preço-Teto pelo Método Décio Bazin (12 meses)",
        "o_que_e": "Calcula o preço máximo que você deveria pagar por uma ação para garantir pelo menos 6% ao ano em dividendos (DPA 12m ÷ 0,06).",
        "como_interpretar": "Se a cotação atual estiver abaixo do Preço-Teto Bazin, há margem de segurança positiva para renda passiva.",
    },
    "Preço Justo Graham": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Valor Intrínseco de Benjamin Graham Ajustado pelo ROE",
        "o_que_e": "Adaptação da fórmula clássica √(22,5 × LPA × VPA_efetivo), onde VPA_efetivo = VPA × clamp(ROE / 14%, 0,40, 1,15; cíclicas 1,00), ajustando o valor patrimonial ao custo de capital no Brasil.",
        "como_interpretar": "Evita superestimar empresas com ROE muito baixo abaixo do custo de capital (~14%). Comprar abaixo do Graham Ajustado aumenta a margem de segurança real.",
    },
    "Preço-Teto Médio (6 anos)": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Preço-Teto pela Mediana de Dividendos de 6 Anos",
        "o_que_e": "Divide a mediana anual de dividendos pagos nos últimos 6 anos por 6% (0,06), evitando que um único ano extraordinário (como picos de commodities) infle o teto.",
        "como_interpretar": "É uma régua mais estável e rigorosa que o Bazin de 12 meses, ideal para empresas cíclicas ou pagadoras tradicionais de longo prazo.",
    },
    "Preço-Teto Projetivo": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Preço-Teto pelo Dividendo Projetado",
        "o_que_e": "Estima o preço máximo para 6% de yield considerando o dividendo projetado com base no lucro recente e histórico de distribuição (payout).",
        "como_interpretar": "Quando difere menos de 10% do Bazin 12m, o modelo funde ambos em um único método de Dividendos Sustentáveis para evitar dupla contagem no score.",
    },
    "Faixa de Preço do Modelo": {
        "categoria": "💵 Dividendos & Preços-Teto",
        "nome_completo": "Teto com Margem de Segurança vs Zona de Sobrepreço",
        "o_que_e": "Duas faixas calculadas sobre o Preço Justo Consolidado, o mesmo da Margem de Segurança: Teto com Margem = 85% do justo e Sobrepreço = 115% do justo. Em empresas cíclicas: 75% e 105%.",
        "como_interpretar": "Abaixo do Teto com Margem o ativo oferece ótimo desconto; entre o Teto e o Sobrepreço está em faixa intermediária; acima da Zona de Sobrepreço dispara alerta de esticamento.",
    },
    "ROE": {
        "categoria": "🏛️ Eficiência & Dívida",
        "nome_completo": "Return on Equity (Retorno sobre o Patrimônio Líquido)",
        "o_que_e": "Mede quanto de lucro líquido a empresa consegue gerar em relação ao dinheiro próprio dos acionistas (Patrimônio Líquido).",
        "como_interpretar": "Acima de 15% ao ano costuma indicar empresa muito eficiente e com vantagens competitivas. Abaixo de 8% indica baixa rentabilidade; negativo indica prejuízo.",
    },
    "ROIC": {
        "categoria": "🏛️ Eficiência & Dívida",
        "nome_completo": "Return on Invested Capital (Retorno sobre Capital Investido)",
        "o_que_e": "Mede o retorno operacional que a empresa gera usando todo o capital investido no negócio (dinheiro dos sócios + dívidas).",
        "como_interpretar": "Complementa o ROE evitando distorções por excesso de dívida. ROIC acima de 12% a 15% costuma apontar negócios excelentes (não aplicado a bancos).",
    },
    "Margem Líquida": {
        "categoria": "🏛️ Eficiência & Dívida",
        "nome_completo": "Lucro Líquido dividido pela Receita Líquida",
        "o_que_e": "Mostra quantos centavos sobram de lucro limpo para cada R$ 1,00 vendido pela empresa após pagar todos os custos, despesas, juros e impostos.",
        "como_interpretar": "Margens acima de 10% indicam boa folga operacional. Margem negativa significa prejuízo e aciona alerta de risco no painel.",
    },
    "Dívida Líquida / EBITDA & Dív/PL": {
        "categoria": "🏛️ Eficiência & Dívida",
        "nome_completo": "Alavancagem Operacional (Dív. Líquida / EBITDA) e Patrimonial",
        "o_que_e": "Mede quantos anos de geração de caixa operacional (EBITDA) seriam necessários para quitar a dívida líquida da empresa, critério principal em Utilities e Commodities.",
        "como_interpretar": "Em Commodities, < 1,5x é fortaleza balançária; em Energia/Saneamento, < 2,5x é ideal e até 3,5x aceitável. Acima de 4,5x aciona a trava de risco crítico.",
    },
    "Liquidez Corrente": {
        "categoria": "🏛️ Eficiência & Dívida",
        "nome_completo": "Ativo Circulante dividido pelo Passivo Circulante",
        "o_que_e": "Mede a capacidade da empresa de pagar suas contas e dívidas que vencem nos próximos 12 meses usando seu caixa e recebíveis de curto prazo.",
        "como_interpretar": "Acima de 1,2x já é saudável em Utilities (e 0,85x em empresas de giro rápido/commodities). Abaixo de 1,0 em geral exige atenção.",
    },
    "Score Geral": {
        "categoria": "🎯 Conceitos do Painel",
        "nome_completo": "Pontuação Combinada do Painel (0 a 100)",
        "o_que_e": "Nota principal com foco em valuation e dividendos: 80% Score Longo Prazo + 20% Score Curto Prazo (com ajuste gradual até ×0,95 abaixo da MM200), além de trava de coerência (LP fraco limita o Geral a LP + 8, abrindo gradualmente entre LP 55 e 60; em value trap, Geral ≤ LP).",
        "como_interpretar": "Acima de 72 pontos (com LP ≥ 70, CP ≥ 50 e MS > 10%) indica forte alinhamento entre qualidade/desconto e bom momento. A trava impede que timing inflado mascare fundamentos fracos.",
    },
    "Score Longo Prazo (LP)": {
        "categoria": "🎯 Conceitos do Painel",
        "nome_completo": "Pontuação de Fundamentos por Trilha Setorial (0 a 100)",
        "o_que_e": "Avalia Valuation com métodos independentes (55 pts), Rentabilidade adaptada ao setor (20 pts), Saúde Financeira/Dív.Líq÷EBITDA/Proventos (20 pts) e Notícias LP (5 pts), nas 5 trilhas setoriais.",
        "como_interpretar": "Possui trava anti-armadilha no teto de 50 pts caso haja prejuízo, alavancagem crítica (Dív.Líq/EBITDA > 4,5x) ou recuperação judicial.",
    },
    "Score Curto Prazo (CP)": {
        "categoria": "🎯 Conceitos do Painel",
        "nome_completo": "Pontuação de Timing Técnico & Catalisadores (0 a 100)",
        "o_que_e": "Avalia IFR 14d contextualizado com trava de MM200 para evitar 'faca caindo' (45 pts), Médias Móveis anti-esticamento MM20/MM50/MM200 (20 pts), Volume Direcional 5d/60d (15 pts), Notícias (15 pts) e Força Relativa vs IBOV 30d (5 pts).",
        "como_interpretar": "Prioriza respiro técnico (IFR 30–50) e suporte construtivo sem premiar ativos já muito esticados acima da MM200.",
    },
    "News Score (Notícias)": {
        "categoria": "🎯 Conceitos do Painel",
        "nome_completo": "Analisador Direcional de Sentimento de Notícias (30 dias, -10 a +10)",
        "o_que_e": "Lê manchetes dos últimos 30 dias (peso 2x nos últimos 7 dias), filtrando páginas estáticas de SEO e trimestres defasados, com bloqueio de falsos positivos quando há termos negativos ('cai', 'corta', 'recua').",
        "como_interpretar": "Valores positivos (+2 a +10) indicam catalisadores como aprovação de proventos ou lucros em alta; negativos (-2 a -10) alertam sobre cortes ou quedas.",
    },
    "Vereditos do Modelo": {
        "categoria": "🎯 Conceitos do Painel",
        "nome_completo": "Selos Quantitativos de Classificação (Excelente, Bom, Regular, Indeciso, Esticado, Crítico)",
        "o_que_e": "Resumo visual automático que cruza fundamentos, descontos patrimoniais (P/VP ≤ 1,05), faixa de preço, divergência LP/CP, técnica e notícias.",
        "como_interpretar": "🟢 Excelente: Geral ≥ 72, LP ≥ 70, cotação até o Teto com Margem, os 3 métodos de preço justo sem divergência acima de 5x, ROE ≥ 10% e nenhum alerta. 🔵 Bom: Geral e LP ≥ 60. 🟠 Indeciso: dados atípicos a verificar, técnica fraca, rali sem fundamento ou notícias negativas. 🟣 Esticado: IFR ≥ 70 ou cotação acima do sobrepreço perto da máxima. 🔴 Crítico: prejuízo, alavancagem crítica ou RJ.",
    },
}


@st.dialog("📖 Dicionário & Guia de Indicadores da B3")
def modal_dicionario():
    st.caption("Entenda de forma simples e prática o significado de cada sigla, indicador e regra do painel.")
    c_db1, c_db2 = st.columns([2.2, 1.3])
    with c_db1:
        busca_dic = st.text_input(
            "🔍 Pesquisar termo ou conceito...",
            placeholder="Ex: P/L, IFR, Graham, ROE, Dividendos, Esticado...",
            key="dic_busca_input",
        )
    with c_db2:
        cats_dic = ["Todas as categorias"] + list(dict.fromkeys(v["categoria"] for v in DICIONARIO_TERMOS.values()))
        cat_sel = st.selectbox("Tema:", options=cats_dic, key="dic_cat_sel")

    termo_norm = _norm_txt(busca_dic.strip()) if busca_dic else ""
    filtrados = []
    for sigla, info_d in DICIONARIO_TERMOS.items():
        if cat_sel != "Todas as categorias" and info_d["categoria"] != cat_sel:
            continue
        if termo_norm:
            alvo_txt = _norm_txt(
                f"{sigla} {info_d['nome_completo']} {info_d['categoria']} {info_d['o_que_e']} {info_d['como_interpretar']}"
            )
            if termo_norm not in alvo_txt:
                continue
        filtrados.append((sigla, info_d))

    st.caption(f"Mostrando **{len(filtrados)}** de **{len(DICIONARIO_TERMOS)}** termos.")

    if not filtrados:
        st.info("Nenhum termo encontrado para essa pesquisa. Tente palavras como 'lucro', 'IFR', 'dívida' ou 'Graham'.")
    else:
        for sigla, info_d in filtrados:
            with st.expander(f"**{sigla}** — {info_d['nome_completo']}  `{info_d['categoria']}`", expanded=bool(termo_norm)):
                st.markdown(
                    f"<div style='background:rgba(59,130,246,0.10); border-left:4px solid #3b82f6; "
                    f"padding:10px 12px; border-radius:6px; margin-bottom:8px; line-height:1.45;'>"
                    f"<strong>💡 O que é?</strong><br>{html.escape(info_d['o_que_e'])}"
                    f"</div>"
                    f"<div style='background:rgba(34,197,94,0.10); border-left:4px solid #22c55e; "
                    f"padding:10px 12px; border-radius:6px; line-height:1.45;'>"
                    f"<strong>🧭 Como interpretar?</strong><br>{html.escape(info_d['como_interpretar'])}"
                    f"</div>",
                    unsafe_allow_html=True,
                )

    st.divider()
    if st.button("✖️ Fechar Dicionário", type="primary", use_container_width=True, key="btn_fechar_dic"):
        st.rerun()


def html_logo_ativo(
    ticker: str,
    logo_fb: str = "",
    size: int = 36,
    radius: int = 8,
    bg_monogram: str = "rgba(59,130,246,0.22)",
) -> str:
    tk_esc = html.escape(ticker)
    src_prim = f"https://icons.brapi.dev/icons/{tk_esc}.svg"
    if logo_fb:
        fb_esc = html.escape(logo_fb, quote=True)
        onerror_js = (
            f"if(!this.dataset.triedFb){{this.dataset.triedFb='1';this.src='{fb_esc}';}}"
            "else{this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline-flex';}"
        )
    else:
        onerror_js = "this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline-flex';"
    fs_mono = max(9, int(size * 0.27))
    return (
        f"<span style='display:inline-flex; align-items:center; justify-content:center; width:{size}px; height:{size}px; flex-shrink:0;'>"
        f"<img src='{src_prim}' alt='{tk_esc}' loading='lazy' onerror=\"{onerror_js}\" "
        f"style='width:{size}px; height:{size}px; object-fit:contain; border-radius:{radius}px; background:rgba(255,255,255,0.04); padding:2px;' />"
        f"<span style='display:none; align-items:center; justify-content:center; width:{size}px; height:{size}px; "
        f"border-radius:{radius}px; background:{bg_monogram}; border:1px solid rgba(148,163,184,0.35); "
        f"font-size:{fs_mono}px; font-weight:800; color:#e2e8f0; letter-spacing:0.3px;'>{html.escape(ticker[:4])}</span>"
        "</span>"
    )


def badge_veredito_html(veredito: str) -> str:
    estilos = {
        "🟢 Excelente": ("rgba(34,197,94,0.18)", "#22c55e", "rgba(34,197,94,0.45)", "🟢 Excelente"),
        "🔵 Bom (Desconto": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)", "🔵 Desc. Patr."),
        "🔵 Bom (Foco": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)", "🔵 Renda Passiva"),
        "🔵 Bom (Empresa": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)", "🔵 Alta Eficiência"),
        "🔵 Bom (Retorno": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)", "🔵 Ret. Equilibrado"),
        "🔵 Bom": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)", "🔵 Bom (LP)"),
        "🟣 Esticado": ("rgba(168,85,247,0.18)", "#c084fc", "rgba(168,85,247,0.45)", "🟣 Esticado"),
        "🟠 Indeciso": ("rgba(249,115,22,0.18)", "#fb923c", "rgba(249,115,22,0.45)", "🟠 Indeciso"),
        "🟡 Regular (Yield": ("rgba(234,179,8,0.18)", "#facc15", "rgba(234,179,8,0.45)", "🟡 Yield Baixo"),
        "🟡 Regular": ("rgba(234,179,8,0.18)", "#facc15", "rgba(234,179,8,0.45)", "🟡 Regular"),
        "🔴 Crítico": ("rgba(239,68,68,0.18)", "#f87171", "rgba(239,68,68,0.45)", "🔴 Crítico"),
    }
    bg, fg, bd, lbl = ("rgba(148,163,184,0.18)", "#94a3b8", "rgba(148,163,184,0.4)", veredito)
    for pref, cfg in estilos.items():
        if veredito.startswith(pref):
            bg, fg, bd, lbl = cfg
            break
    return (
        f"<span title='{html.escape(veredito)}' style='display:inline-block; padding:1px 6px; "
        f"border-radius:10px; font-size:11px; font-weight:700; background:{bg}; color:{fg}; "
        f"border:1px solid {bd}; white-space:nowrap; margin:2px 0;'>{html.escape(lbl)}</span>"
    )


def _estilo_linha_veredito(veredito: str) -> tuple[str, str]:
    v = str(veredito or "")
    if v.startswith("🟢"):
        return (
            "linear-gradient(135deg, rgba(34,197,94,0.20) 0%, rgba(10,28,20,0.94) 60%, rgba(12,20,17,0.98) 100%)",
            "rgba(34,197,94,0.46)",
        )
    if v.startswith("🔵"):
        return (
            "linear-gradient(135deg, rgba(59,130,246,0.20) 0%, rgba(12,22,42,0.94) 60%, rgba(11,17,32,0.98) 100%)",
            "rgba(59,130,246,0.48)",
        )
    if v.startswith("🟣"):
        return (
            "linear-gradient(135deg, rgba(168,85,247,0.20) 0%, rgba(24,14,40,0.94) 60%, rgba(17,11,28,0.98) 100%)",
            "rgba(168,85,247,0.48)",
        )
    if v.startswith("🟠"):
        return (
            "linear-gradient(135deg, rgba(249,115,22,0.20) 0%, rgba(34,19,10,0.94) 60%, rgba(24,15,10,0.98) 100%)",
            "rgba(249,115,22,0.48)",
        )
    if v.startswith("🟡"):
        return (
            "linear-gradient(135deg, rgba(234,179,8,0.19) 0%, rgba(28,22,10,0.94) 60%, rgba(20,17,12,0.98) 100%)",
            "rgba(234,179,8,0.46)",
        )
    if v.startswith("🔴"):
        return (
            "linear-gradient(135deg, rgba(239,68,68,0.20) 0%, rgba(30,12,15,0.94) 60%, rgba(22,13,15,0.98) 100%)",
            "rgba(239,68,68,0.48)",
        )
    return (
        "linear-gradient(135deg, rgba(148,163,184,0.14) 0%, rgba(15,23,42,0.92) 60%, rgba(17,24,39,0.98) 100%)",
        "rgba(148,163,184,0.35)",
    )


def _dados_faixa_preco(r: dict) -> dict:
    cot = float(r.get("cotacao") or 0.0)
    teto_m = r.get("preco_teto_modelo")
    sobre_m = r.get("preco_sobrepreco")
    teto_f = float(teto_m) if (teto_m and float(teto_m) > 0.0) else None
    sobre_f = float(sobre_m) if (sobre_m and float(sobre_m) > 0.0) else None

    if teto_f is not None and sobre_f is not None:
        neutro_ini = teto_f + 0.01
        neutro_fim = max(neutro_ini, sobre_f - 0.01)
        z_desc = f"Até R$ {fmt_num(teto_f)}"
        z_neutro = f"De R$ {fmt_num(neutro_ini)} até R$ {fmt_num(neutro_fim)}"
        z_sobre = f"Acima de R$ {fmt_num(sobre_f)}"
    elif teto_f is not None:
        z_desc = f"Até R$ {fmt_num(teto_f)}"
        z_neutro = f"Acima de R$ {fmt_num(teto_f + 0.01)}"
        z_sobre = "Sem referência definida"
    elif sobre_f is not None:
        z_desc = "Sem teto conservador definido"
        z_neutro = f"Até R$ {fmt_num(sobre_f)}"
        z_sobre = f"Acima de R$ {fmt_num(sobre_f)}"
    else:
        z_desc = "Indisponível"
        z_neutro = "Indisponível"
        z_sobre = "Indisponível"

    if teto_f is not None and cot > 0.0 and cot <= teto_f:
        desconto_pct = ((teto_f - cot) / teto_f) * 100.0
        veredito_px = (
            f"Ação com **{fmt_num(desconto_pct, 1)}% de desconto** frente ao teto "
            "(dentro da Zona de Oportunidade 🟢)."
        )
        veredito_px_html = (
            f"Ação com <strong>{fmt_num(desconto_pct, 1)}% de desconto</strong> frente ao teto "
            "(dentro da Zona de Oportunidade 🟢)."
        )
        cor_ver = "#22c55e"
    elif sobre_f is not None and cot > 0.0 and cot > sobre_f:
        sobre_pct = ((cot - sobre_f) / sobre_f) * 100.0
        veredito_px = (
            f"Ação **{fmt_num(sobre_pct, 1)}% acima** da zona segura "
            "(em Zona de Sobrepreço 🔴)."
        )
        veredito_px_html = (
            f"Ação <strong>{fmt_num(sobre_pct, 1)}% acima</strong> da zona segura "
            "(em Zona de Sobrepreço 🔴)."
        )
        cor_ver = "#ef4444"
    elif teto_f is not None or sobre_f is not None:
        veredito_px = "Ação negociada próxima ao valor justo (Zona Neutra 🟡)."
        veredito_px_html = veredito_px
        cor_ver = "#eab308"
    else:
        veredito_px = "Sem dados suficientes de lucro ou dividendos para estimar faixas de preço."
        veredito_px_html = veredito_px
        cor_ver = "#94a3b8"

    setor_norm_fp = _norm_txt(str(r.get("setor_nome") or r.get("setor") or ""))
    eh_banco_seg_fp = bool(r.get("eh_banco_seg", False)) or any(
        k in setor_norm_fp for k in ("banco", "intermediarios financeiros", "seguro", "previdencia")
    )
    eh_ciclica_fp = bool(r.get("eh_ciclica", False))
    regra_sp_lbl = "Preço Justo Consolidado: teto 75% / sobrepreço 105% (cíclica)" if eh_ciclica_fp else "Preço Justo Consolidado: teto 85% / sobrepreço 115%"

    return {
        "tem_dados": (teto_f is not None or sobre_f is not None),
        "z_desc": z_desc,
        "z_neutro": z_neutro,
        "z_sobre": z_sobre,
        "veredito_px": veredito_px,
        "veredito_px_html": veredito_px_html,
        "cor_ver": cor_ver,
        "eh_banco_seg": eh_banco_seg_fp,
        "regra_sp_lbl": regra_sp_lbl,
    }


def fmt_faixa_preco_modelo(r: dict) -> str:
    d_fp = _dados_faixa_preco(r)
    if not d_fp["tem_dados"]:
        return "🎯 **Faixa de Preço do Modelo:** Indisponível (sem lucro positivo ou histórico suficiente de dividendos)."
    return (
        "🎯 **Faixa de Preço do Modelo:**  \n"
        f"- 🟢 **Zona de Desconto / Oportunidade:** {d_fp['z_desc']} _(Preço sugerido de entrada com margem de segurança)_  \n"
        f"- 🟡 **Zona Neutra / Preço Justo:** {d_fp['z_neutro']}  \n"
        f"- 🔴 **Zona de Sobrepreço / Alerta:** {d_fp['z_sobre']} _(Região de esticamento · {d_fp['regra_sp_lbl']})_  \n"
        f"- 📌 **Veredito do Preço:** {d_fp['veredito_px']}"
    )


def fmt_faixa_preco_html(r: dict, margin_css: str = "8px 0 10px 0") -> str:
    d_fp = _dados_faixa_preco(r)
    if not d_fp["tem_dados"]:
        return (
            "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.24); "
            f"border-radius:12px; padding:12px 16px; margin:{margin_css}; font-size:13px; box-sizing:border-box;'>"
            "🎯 <strong>Faixa de Preço do Modelo:</strong> "
            "<span style='opacity:0.8;'>Indisponível (sem lucro positivo ou histórico suficiente de dividendos).</span>"
            "</div>"
        )
    cor_v = d_fp["cor_ver"]
    if cor_v == "#22c55e":
        ver_bg = "linear-gradient(90deg, rgba(34,197,94,0.22) 0%, rgba(16,185,129,0.08) 100%)"
        ver_bd = "rgba(34,197,94,0.46)"
        ver_tag = "OPORTUNIDADE"
        ver_tag_bg = "rgba(34,197,94,0.22)"
        ver_tag_fg = "#4ade80"
    elif cor_v == "#ef4444":
        ver_bg = "linear-gradient(90deg, rgba(239,68,68,0.22) 0%, rgba(239,68,68,0.08) 100%)"
        ver_bd = "rgba(239,68,68,0.48)"
        ver_tag = "SOBREPREÇO"
        ver_tag_bg = "rgba(239,68,68,0.22)"
        ver_tag_fg = "#f87171"
    else:
        ver_bg = "linear-gradient(90deg, rgba(234,179,8,0.20) 0%, rgba(234,179,8,0.07) 100%)"
        ver_bd = "rgba(234,179,8,0.46)"
        ver_tag = "ZONA NEUTRA"
        ver_tag_bg = "rgba(234,179,8,0.22)"
        ver_tag_fg = "#facc15"

    return (
        "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.24); "
        f"border-radius:12px; padding:14px 16px; margin:{margin_css}; box-sizing:border-box;'>"
        "<div style='display:flex; align-items:center; gap:8px; font-weight:700; font-size:14px; color:#f8fafc; margin-bottom:10px;'>"
        "<span>🎯</span><span>Faixa de Preço do Modelo</span>"
        "</div>"
        "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; align-items:stretch; margin-bottom:10px;'>"
        "<div style='background:linear-gradient(145deg, rgba(34,197,94,0.16) 0%, rgba(10,28,20,0.92) 100%); "
        "border:1px solid rgba(34,197,94,0.44); border-left:4px solid #22c55e; border-radius:10px; padding:11px 13px; "
        "display:flex; flex-direction:column; justify-content:space-between; min-height:92px; box-sizing:border-box;'>"
        "<div style='display:flex; justify-content:space-between; align-items:center; gap:6px;'>"
        "<span style='font-size:11.5px; font-weight:700; color:#4ade80; line-height:1.3;'>🟢 Zona de Desconto / Oportunidade</span>"
        "<span style='font-size:14px; opacity:0.8;'>↗️</span>"
        "</div>"
        f"<div style='font-size:17px; font-weight:800; color:#f8fafc; margin:5px 0; line-height:1.2;'>{html.escape(d_fp['z_desc'])}</div>"
        "<div style='font-size:11px; opacity:0.78; line-height:1.3;'>Preço sugerido de entrada com margem de segurança</div>"
        "</div>"
        "<div style='background:linear-gradient(145deg, rgba(234,179,8,0.15) 0%, rgba(28,22,10,0.92) 100%); "
        "border:1px solid rgba(234,179,8,0.44); border-left:4px solid #eab308; border-radius:10px; padding:11px 13px; "
        "display:flex; flex-direction:column; justify-content:space-between; min-height:92px; box-sizing:border-box;'>"
        "<div style='display:flex; justify-content:space-between; align-items:center; gap:6px;'>"
        "<span style='font-size:11.5px; font-weight:700; color:#facc15; line-height:1.3;'>🟡 Zona Neutra / Preço Justo</span>"
        "<span style='font-size:14px; opacity:0.8;'>⚖️</span>"
        "</div>"
        f"<div style='font-size:17px; font-weight:800; color:#f8fafc; margin:5px 0; line-height:1.2;'>{html.escape(d_fp['z_neutro'])}</div>"
        "<div style='font-size:11px; opacity:0.78; line-height:1.3;'>Faixa intermediária próxima ao valor justo</div>"
        "</div>"
        "<div style='background:linear-gradient(145deg, rgba(239,68,68,0.16) 0%, rgba(30,12,15,0.92) 100%); "
        "border:1px solid rgba(239,68,68,0.44); border-left:4px solid #ef4444; border-radius:10px; padding:11px 13px; "
        "display:flex; flex-direction:column; justify-content:space-between; min-height:92px; box-sizing:border-box;'>"
        "<div style='display:flex; justify-content:space-between; align-items:center; gap:6px;'>"
        "<span style='font-size:11.5px; font-weight:700; color:#f87171; line-height:1.3;'>🔴 Zona de Sobrepreço / Alerta</span>"
        "<span style='font-size:14px; opacity:0.8;'>⚠️</span>"
        "</div>"
        f"<div style='font-size:17px; font-weight:800; color:#f8fafc; margin:5px 0; line-height:1.2;'>{html.escape(d_fp['z_sobre'])}</div>"
        f"<div style='font-size:11px; opacity:0.78; line-height:1.3;'>Região de esticamento ({html.escape(d_fp['regra_sp_lbl'])})</div>"
        "</div>"
        "</div>"
        f"<div style='display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; "
        f"font-size:13.5px; padding:10px 14px; border-radius:9px; background:{ver_bg}; border:1px solid {ver_bd}; border-left:4px solid {cor_v}; box-shadow:0 2px 10px rgba(0,0,0,0.18);'>"
        f"<div style='color:#f8fafc; line-height:1.4;'>📌 <strong>Veredito do Preço:</strong> {d_fp['veredito_px_html']}</div>"
        f"<span style='padding:3px 10px; border-radius:999px; font-size:10.5px; font-weight:800; letter-spacing:0.4px; background:{ver_tag_bg}; color:{ver_tag_fg}; border:1px solid {ver_bd}; white-space:nowrap;'>{ver_tag}</span>"
        "</div>"
        "</div>"
    )


def gerar_justificativa_detalhada(r: dict, modo: str = "score_geral") -> str:
    m_low = str(modo or "score_geral").lower()
    eh_lp = ("lp" in m_low) or ("longo" in m_low)
    eh_cp = ("cp" in m_low) or ("curto" in m_low)

    cot = float(r.get("cotacao") or 0.0)
    eh_banco_seg = bool(r.get("eh_banco_seg", False))
    eh_utilities = bool(r.get("eh_utilities", False))
    eh_ciclica = bool(r.get("eh_ciclica", False))
    eh_value_trap = bool(r.get("eh_value_trap", False))

    score_lp = float(r.get("score_lp") or 0.0)
    score_cp = float(r.get("score_cp") or 0.0)

    pl = r.get("pl")
    pvp = r.get("pvp")
    roe = r.get("roe")
    roic = r.get("roic")
    marg_liq = r.get("marg_liq")
    div_brut_patrim = r.get("div_brut_patrim")
    div_liq_ebitda = r.get("div_liq_ebitda")
    dy_12m = float(r.get("dy_12m") or 0.0)

    avg_ms = r.get("avg_ms")
    pj_cons_j = r.get("pt_justo_consolidado")
    acima_justo_pct = (
        ((cot / float(pj_cons_j)) - 1.0) * 100.0
        if (pj_cons_j and float(pj_cons_j) > 0.0 and cot > 0.0)
        else (abs(avg_ms) if avg_ms is not None else 0.0)
    )
    graham = r.get("graham")
    detalhes = r.get("detalhes_score") or {}
    n_metodos = int(detalhes.get("n_metodos") or 0)

    ifr_14 = r.get("ifr_14")
    dist_mm200 = r.get("dist_mm200_pct")
    dist_52s = r.get("dist_max_52s_pct")
    razao_vol = r.get("razao_volume")
    forca_rel = r.get("forca_rel_ibov_30d")

    news_score = float(r.get("news_score") or 0.0)
    news_resumo = str(r.get("news_resumo") or "⚪ Neutro")
    news_tem_rj = bool(r.get("news_tem_rj", False))
    top_neg = r.get("top_noticia_neg")
    top_pos = r.get("top_noticia_pos")

    def _fmt_meta_noticia(n: dict) -> str:
        fonte = str(n.get("fonte") or "").strip()
        data_s = str(n.get("data_str") or "").strip()
        if fonte and data_s:
            return f" ({fonte} · {data_s})"
        if fonte:
            return f" ({fonte})"
        if data_s:
            return f" ({data_s})"
        return ""

    def _fmt_item_noticia_html(icone: str, rotulo: str, n: dict) -> str:
        titulo_n = html.escape(str(n.get("titulo") or "").strip())
        meta_n = html.escape(_fmt_meta_noticia(n))
        link_n = str(n.get("link") or "").strip()
        if link_n.startswith(("http://", "https://")):
            href_n = html.escape(link_n, quote=True)
            tit_html = (
                f"<a href='{href_n}' target='_blank' rel='noopener noreferrer' "
                f"style='color:#93c5fd; text-decoration:underline; text-decoration-style:dotted;' "
                f"title='Abrir notícia em nova aba'>'{titulo_n}' ↗</a>"
            )
        else:
            tit_html = f"'{titulo_n}'"
        return f"<div style='margin:2px 0;'>{icone} <strong>{html.escape(rotulo)}:</strong> {tit_html}{meta_n}</div>"

    linhas_news = []
    if top_neg and top_neg.get("titulo"):
        linhas_news.append(
            _fmt_item_noticia_html("🔴", "Notícia Negativa Recente (Pressão de Queda)", top_neg)
        )
    if top_pos and top_pos.get("titulo"):
        linhas_news.append(
            _fmt_item_noticia_html("🟢", "Notícia Positiva Recente (Catalisador de Alta)", top_pos)
        )
    if not linhas_news:
        linhas_news.append(
            "<div>⚪ <strong>Notícias Recentes:</strong> Sem manchetes de forte impacto nos últimos 30 dias.</div>"
        )
    bloco_news_linhas = "".join(linhas_news)

    riscos_trap = []
    if (not eh_banco_seg) and marg_liq is not None and marg_liq < 0:
        riscos_trap.append(f"margem líquida negativa ({fmt_num(marg_liq, 1)}%)")
    if roe is not None and roe < 0:
        riscos_trap.append(f"ROE negativo ({fmt_num(roe, 1)}%)")
    if (not eh_banco_seg) and (div_liq_ebitda is not None) and div_liq_ebitda > 4.5:
        riscos_trap.append(f"alavancagem crítica (Dív.Líq/EBITDA de {fmt_num(div_liq_ebitda)}x)")
    elif (not eh_banco_seg) and (not eh_utilities) and (div_brut_patrim is not None) and div_brut_patrim > 3.0 and (div_liq_ebitda is None or div_liq_ebitda > 3.5):
        riscos_trap.append(f"endividamento elevado (Dívida/PL de {fmt_num(div_brut_patrim)}x)")
    if news_tem_rj:
        riscos_trap.append("menção recente a recuperação judicial ou falência nas notícias")

    tem_desc_patr = (pvp is not None and 0.0 < pvp <= 1.05 and (roe is None or roe >= 8.0))

    if eh_lp:
        partes = []
        if eh_value_trap and riscos_trap:
            partes.append(
                "⚠️ Atenção nos fundamentos: o ativo acionou a trava anti-armadilha (score de longo prazo limitado a 50 pontos) "
                f"em razão de {', '.join(riscos_trap)}."
            )
        else:
            if roe is not None and roe >= 18.0:
                frase_rent = f"Empresa de altíssima rentabilidade, entregando ROE de {fmt_num(roe, 1)}%"
            elif roe is not None and roe >= 12.0:
                frase_rent = f"Negócio sólido e rentável, com ROE consistente de {fmt_num(roe, 1)}%"
            elif roe is not None and roe >= 6.0:
                frase_rent = f"Empresa de rentabilidade moderada, com ROE de {fmt_num(roe, 1)}%"
            elif roe is not None:
                frase_rent = f"Rentabilidade ainda comprimida no momento (ROE de {fmt_num(roe, 1)}%)"
            else:
                frase_rent = "Rentabilidade em acompanhamento pelos múltiplos disponíveis"

            if (not eh_banco_seg) and roic is not None and roic >= 12.0 and marg_liq is not None and marg_liq >= 10.0:
                frase_rent += f", ROIC de {fmt_num(roic, 1)}% e margem líquida saudável de {fmt_num(marg_liq, 1)}%"
            elif (not eh_banco_seg) and roic is not None and roic >= 9.0:
                frase_rent += f" e ROIC operacional consistente de {fmt_num(roic, 1)}%"
            elif marg_liq is not None and marg_liq > 60.0 and not eh_banco_seg:
                frase_rent += f", com margem líquida de {fmt_num(marg_liq, 1)}% (fora do padrão: provável ganho não recorrente)"
            elif marg_liq is not None and marg_liq >= 10.0 and not (eh_banco_seg and marg_liq == 0.0):
                frase_rent += f" e margem líquida saudável de {fmt_num(marg_liq, 1)}%"
            elif marg_liq is not None and 0.0 < marg_liq < 5.0 and not eh_banco_seg:
                frase_rent += f", porém com margem líquida mais apertada ({fmt_num(marg_liq, 1)}%)"

            if (not eh_banco_seg):
                if div_liq_ebitda is not None:
                    lim_div_ok = 2.5 if eh_utilities else 1.5
                    lim_div_mod = 3.5 if eh_utilities else 3.0
                    if div_liq_ebitda < 0.0:
                        frase_rent += ", aliada a caixa líquido (sem dívida líquida)"
                    elif div_liq_ebitda <= lim_div_ok:
                        frase_rent += f", aliada a alavancagem saudável (Dív.Líq/EBITDA de {fmt_num(div_liq_ebitda)}x)"
                    elif div_liq_ebitda <= lim_div_mod:
                        frase_rent += f" e Dív.Líq/EBITDA sob controle ({fmt_num(div_liq_ebitda)}x)"
                    else:
                        frase_rent += f", embora peça atenção à dívida (Dív.Líq/EBITDA de {fmt_num(div_liq_ebitda)}x)"
                elif div_brut_patrim is not None:
                    if div_brut_patrim <= 0.8:
                        frase_rent += ", aliada a balanço conservador e baixo endividamento"
                    elif div_brut_patrim <= 2.0:
                        frase_rent += " e dívida sob controle"
                    else:
                        frase_rent += f", embora peça atenção à alavancagem (Dív/PL de {fmt_num(div_brut_patrim)}x)"
            partes.append(frase_rent + ".")

        if avg_ms is not None and avg_ms >= 15.0:
            frase_val = f"Negocia com ampla margem de segurança consolidada de {avg_ms:+.1f}% abaixo do valor justo"
        elif avg_ms is not None and avg_ms > 0.0:
            frase_val = f"Negocia com desconto moderado ({avg_ms:+.1f}%) frente aos métodos de valuation"
        elif tem_desc_patr:
            det_p = [f"P/VP de {fmt_num(pvp)}x"]
            if graham is not None and graham > 0.0 and cot > 0.0 and cot <= float(graham):
                det_p.append(f"abaixo do Graham Ajustado (R$ {fmt_num(graham)})")
            frase_val = f"Apresenta desconto patrimonial relevante ({', '.join(det_p)})"
        elif avg_ms is not None:
            frase_val = f"Cotação negocia {acima_justo_pct:.1f}% acima do preço justo consolidado do modelo"
        else:
            frase_val = "Cobertura parcial de preços-teto pelos dados atuais"

        if n_metodos == 1:
            frase_val += " (nota: cobertura de apenas 1 método independente, aplicando trava de confiança)"
        elif n_metodos == 2:
            frase_val += " (cobertura de 2 métodos independentes)"
        partes.append(frase_val + ".")

        if r.get("alertas"):
            partes.append(f"⚠️ Antes de decidir, confirme: {'; '.join(r['alertas'])}.")
        elif eh_value_trap:
            partes.append(f"DY de {fmt_num(dy_12m, 1)}% em 12 meses, que não compensa o risco apontado pela trava.")
        elif float(detalhes.get("dy_recorrente") or 0.0) >= 6.0:
            partes.append(f"Excelente perfil para acúmulo e renda passiva com dividendos de {fmt_num(dy_12m, 1)}% em 12 meses.")
        elif dy_12m >= 3.5:
            partes.append(f"Entrega retorno intermediário em proventos (DY de {fmt_num(dy_12m, 1)}%), equilibrando renda e crescimento.")
        elif dy_12m > 0.0:
            partes.append(f"Dividend yield ainda modesto ({fmt_num(dy_12m, 1)}%), com tese mais apoiada em valor/lucro do que em renda imediata.")
        else:
            partes.append("Não distribui dividendos no momento (DY de 0%), zerando a parcela de renda na nota.")

        texto_fundamentos = " ".join(partes)
        return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"

    if eh_cp:
        partes = []
        trava_ifr_mm200 = bool(detalhes.get("trava_ifr_mm200", False))
        if ifr_14 is not None:
            if trava_ifr_mm200:
                partes.append(
                    f"IFR em {fmt_num(ifr_14, 1)}, porém com trava de tendência acionada (preço >10% abaixo da MM200), "
                    "evitando sinal falso de compra em queda."
                )
            elif 35.0 <= ifr_14 <= 48.0 and eh_value_trap:
                partes.append(
                    f"IFR em {fmt_num(ifr_14, 1)}: o sinal técnico não anula o risco apontado pela trava anti-armadilha."
                )
            elif 35.0 <= ifr_14 <= 48.0:
                partes.append(
                    f"Em excelente ponto de entrada técnico: o IFR está em {fmt_num(ifr_14, 1)} "
                    "(região de respiro favorável para retomada)."
                )
            elif ifr_14 < 35.0:
                partes.append(
                    f"IFR pressionado em {fmt_num(ifr_14, 1)} (sobrevenda), sugerindo exaustão vendedora, "
                    "mas exigindo confirmação de piso."
                )
            elif ifr_14 < 70.0:
                partes.append(f"O IFR opera em {fmt_num(ifr_14, 1)}, em zona neutra/construtiva.")
            else:
                partes.append(
                    f"Alerta de esticamento no curto prazo: o IFR já marca {fmt_num(ifr_14, 1)} (sobrecompra ≥ 70), "
                    "elevando o risco de realização técnica."
                )
        else:
            partes.append("Leitura de IFR indisponível para este ativo no momento.")

        if dist_mm200 is not None:
            if dist_mm200 >= 0.0 and dist_mm200 <= 18.0:
                tr_txt = f"O preço segue {dist_mm200:+.1f}% acima da MM200 (tendência primária construtiva)"
            elif dist_mm200 > 18.0:
                tr_txt = f"O preço negocia bem esticado acima da MM200 ({dist_mm200:+.1f}%)"
            elif dist_mm200 >= -10.0:
                tr_txt = f"A cotação testa região próxima abaixo da MM200 ({dist_mm200:+.1f}%)"
            else:
                tr_txt = f"O papel segue {abs(dist_mm200):.1f}% abaixo da MM200, ainda em tendência corretiva forte"
            if dist_52s is not None:
                if -25.0 <= dist_52s <= -5.0:
                    tr_txt += f", com desconto de {abs(dist_52s):.1f}% frente à máxima de 52 semanas."
                elif dist_52s > -5.0:
                    tr_txt += ", encostado na máxima de 52 semanas."
                else:
                    tr_txt += f" e {abs(dist_52s):.1f}% distante do topo de 52 semanas."
            else:
                tr_txt += "."
            partes.append(tr_txt)

        if forca_rel is not None:
            partes.append(f"Força relativa de {forca_rel:+.1f} p.p. frente ao Ibovespa em 30 dias.")

        if razao_vol is not None and razao_vol >= 1.25:
            if detalhes.get("trava_vol_dist"):
                partes.append(f"Volume elevado ({fmt_num(razao_vol, 2)}x) acompanhado de queda recente, acionando trava de distribuição.")
            else:
                partes.append(f"O volume de negócios acelerou ({fmt_num(razao_vol, 2)}x a média de 60 dias) em direção positiva.")

        texto_fundamentos = " ".join(partes)
        return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"

    # Modo Geral (Combinado: 70% Longo Prazo + 30% Curto Prazo)
    if eh_value_trap and riscos_trap:
        base_lp = (
            "⚠️ A tese exige cautela máxima nos fundamentos: a trava anti-armadilha foi acionada devido a "
            f"{', '.join(riscos_trap)}"
        )
    else:
        if score_lp >= 72.0:
            abertura = "Combina números muito fortes de longo prazo"
        elif score_lp >= 58.0 and not (roe is not None and roe < 8.0):
            abertura = "Apresenta boa consistência fundamentalista"
        else:
            abertura = "Mostra fundamentos mais moderados nesta leitura"

        det_lp = []
        if pl is not None and pl > 0:
            det_lp.append(f"P/L de {fmt_num(pl)}x")
        if roe is not None:
            det_lp.append(f"ROE de {fmt_num(roe, 1)}%")
        if pvp is not None and pvp > 0:
            det_lp.append(f"P/VP de {fmt_num(pvp)}x")
        if dy_12m >= 4.0:
            det_lp.append(f"DY de {fmt_num(dy_12m, 1)}%")

        base_lp = abertura + (f" com {', '.join(det_lp)}" if det_lp else "")
        if avg_ms is not None and avg_ms > 5.0:
            base_lp += f" e margem de segurança consolidada de {avg_ms:+.1f}%"
        elif tem_desc_patr:
            base_lp += " e negocia com desconto patrimonial"
        elif avg_ms is not None and avg_ms < -5.0:
            base_lp += f", embora negocie {acima_justo_pct:.1f}% acima do valor justo consolidado"

    sinais_alerta_cp = []
    if r.get("news_indisponivel"):
        news_resumo = "não verificado (falha ao consultar notícias)"
    if r.get("alertas"):
        base_lp += f" (⚠️ verificar: {'; '.join(r['alertas'])})"
    if ifr_14 is not None and ifr_14 >= 70.0:
        sinais_alerta_cp.append(f"IFR esticado em {fmt_num(ifr_14, 1)} (sobrecompra)")
    elif ifr_14 is not None and ifr_14 < 30.0:
        sinais_alerta_cp.append(f"IFR fortemente sobrevendido ({fmt_num(ifr_14, 1)})")
    if news_score <= -2.0:
        sinais_alerta_cp.append(f"pressão de notícias negativas recentes ({news_score:+.1f} — {news_resumo})")
    if dist_mm200 is not None and dist_mm200 < -10.0:
        sinais_alerta_cp.append(f"preço {abs(dist_mm200):.1f}% abaixo da MM200")
    if abs(score_lp - score_cp) >= 20.0 and min(score_lp, score_cp) < 55.0:
        sinais_alerta_cp.append(f"forte divergência entre LP ({score_lp}) e CP ({score_cp})")

    sinais_pos_cp = []
    if ifr_14 is not None and 35.0 <= ifr_14 <= 48.0 and not detalhes.get("trava_ifr_mm200"):
        sinais_pos_cp.append(f"IFR em ponto técnico atrativo ({fmt_num(ifr_14, 1)})")
    if news_score >= 2.0:
        sinais_pos_cp.append(f"notícias recentes positivas ({news_score:+.1f} — {news_resumo})")
    if razao_vol is not None and razao_vol >= 1.25 and not detalhes.get("trava_vol_dist"):
        sinais_pos_cp.append(f"volume em aceleração ({fmt_num(razao_vol, 2)}x)")

    if (not eh_value_trap) and score_lp >= 58.0 and sinais_alerta_cp:
        texto_fundamentos = f"{base_lp}, mas sinaliza cautela no curto prazo devido a {' e '.join(sinais_alerta_cp)}."
    elif sinais_pos_cp and not sinais_alerta_cp:
        texto_fundamentos = f"{base_lp}, somando bom momento no curto prazo com {' e '.join(sinais_pos_cp)}."
    elif sinais_alerta_cp:
        texto_fundamentos = f"{base_lp}, além de registrar {' e '.join(sinais_alerta_cp)}."
    elif ifr_14 is not None:
        texto_fundamentos = f"{base_lp}, mantendo quadro técnico equilibrado (IFR em {fmt_num(ifr_14, 1)}) e sentimento de mercado {news_resumo.lower()}."
    else:
        texto_fundamentos = f"{base_lp}, com sentimento de mercado {news_resumo.lower()}."

    return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"

def gerar_relatorio_auditoria_ia_v2(itens: list[dict], ctx: dict) -> str:
    def _num(x, padrao=0.0):
        try:
            if x is None or pd.isna(x):
                return padrao
            return float(x)
        except (TypeError, ValueError):
            return padrao

    def _f(v, casas=2, suf=""):
        if v is None or pd.isna(v):
            return "N/D"
        return fmt_num(float(v), casas) + suf

    def _rs(v):
        if v is None or pd.isna(v) or float(v) <= 0:
            return "N/D"
        return "R$ " + fmt_num(float(v))

    def _quantil(vals, q):
        if not vals:
            return 0.0
        k = (len(vals) - 1) * q
        lo, hi = int(math.floor(k)), int(math.ceil(k))
        return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)

    def _dist(chave):
        vals = sorted(_num(r.get(chave)) for r in itens)
        if not vals:
            return "N/D"
        return " | ".join([
            "mín " + fmt_num(vals[0], 1),
            "P25 " + fmt_num(_quantil(vals, 0.25), 1),
            "mediana " + fmt_num(_quantil(vals, 0.50), 1),
            "P75 " + fmt_num(_quantil(vals, 0.75), 1),
            "máx " + fmt_num(vals[-1], 1),
            "média " + fmt_num(sum(vals) / len(vals), 1),
        ])

    def _anomalias(r):
        out = []
        det = r.get("detalhes_score") or {}
        cot = _num(r.get("cotacao"))
        dy = _num(r.get("dy_12m"))
        lpa = r.get("lpa")
        dpa = _num(r.get("dpa_12m"))
        eh_bco = bool(r.get("eh_banco_seg"))
        if dy > 25.0:
            out.append(("DY>25%", "DY 12m de " + _f(dy, 1, "%")))
        if lpa is not None and _num(lpa) > 0.0 and dpa > _num(lpa) * 1.10 and dy > 3.0:
            out.append(("PAYOUT>110%", "DPA 12m " + _rs(dpa) + " > LPA " + _rs(lpa) + " (payout " + _f(dpa / _num(lpa) * 100.0, 0, "%") + ")"))
        ml = r.get("marg_liq")
        if (not eh_bco) and ml is not None and _num(ml) > 100.0:
            out.append(("MARGEM>100%", "Margem líquida de " + _f(ml, 1, "%")))
        for al_txt in (r.get("alertas") or []):
            if "lucro acima do resultado operacional" in str(al_txt):
                out.append(("LUCRO_NAO_RECORRENTE", str(al_txt)))
                break
        dle = r.get("div_liq_ebitda")
        if (not eh_bco) and dle is not None and _num(dle) > 15.0:
            out.append(("DIVIDA>15x", "Dív.Líq/EBITDA de " + _f(dle, 1, "x")))
        disp = _num(det.get("dispersao"), 1.0)
        if disp > 5.0:
            out.append(("DISPERSAO>5x", "métodos de preço justo divergem " + _f(disp, 1, "x")))
        refs_roe = [x for x in (r.get("roe_fund"), r.get("roe_i10"), r.get("roe_yf")) if x is not None]
        if len(refs_roe) >= 2 and (max(refs_roe) - min(refs_roe)) > 8.0:
            out.append((
                "ROE_FONTES",
                "ROE Fund=" + _f(r.get("roe_fund"), 1, "%") + " / I10=" + _f(r.get("roe_i10"), 1, "%") + " / Yahoo=" + _f(r.get("roe_yf"), 1, "%"),
            ))
        dyf = r.get("dy_fund")
        if dyf is not None and dy > 2.0 and abs(dy - _num(dyf)) / max(dy, 0.01) > 0.40:
            out.append(("DY_FONTES", "DY usado " + _f(dy, 2, "%") + " vs Fundamentus " + _f(dyf, 2, "%")))
        nq = int(r.get("news_qtd_30d") or 0)
        nt_itens = r.get("noticias_itens") or []
        teve_pontuada = any(abs(_num(nt.get("sentimento_pts"))) >= 0.1 for nt in nt_itens)
        if nq >= 5 and abs(_num(r.get("news_score"))) < 0.05 and not teve_pontuada:
            out.append(("NEWS_ZERO", str(nq) + " manchetes em 30d e nenhuma pontuou no léxico"))
        dbp = r.get("div_brut_patrim")
        if dbp is not None and _num(dbp) < 0.0:
            out.append(("DIV_BRUT_NEG", "Dív.Brut/PL negativa (" + _f(dbp) + "x)"))
        vd = r.get("var_dia_pct")
        if vd is not None and abs(_num(vd)) >= 9.0:
            out.append(("VAR_DIA>=9%", "variação do dia de " + _f(vd, 2, "%") + " (evento, split ou dado atrasado?)"))
        pp = r.get("pt_proj")
        if pp is not None and cot > 0.0 and _num(pp) > cot * 3.0:
            out.append(("PTPROJ>3x", "PT Projetivo " + _rs(pp) + " > 3x a cotação"))
        d52 = r.get("dist_max_52s_pct")
        if d52 is not None and _num(d52) <= -60.0:
            out.append(("QUEDA52>=60%", "a " + _f(d52, 1, "%") + " da máxima de 52s (queda por provento/evento?)"))
        if abs(_num(r.get("score_lp")) - _num(r.get("score_cp"))) >= 30.0:
            out.append(("GAP_LP_CP>=30", "LP " + _f(r.get("score_lp"), 1) + " vs CP " + _f(r.get("score_cp"), 1)))
        if r.get("_rankeado") and r.get("fonte_yf") != "completo":
            out.append(("SEM_YAHOO_COMPLETO", "ranqueado sem dados Yahoo completos"))
        return out

    agora_s = datetime.now(BRT).strftime("%d/%m/%Y %H:%M:%S BRT")
    n = len(itens)
    L: list[str] = [
        "# AUDITORIA COMPLETA DO RANKING DE ATRATIVIDADE — PAINEL VALUATION B3 (modelo v2)",
        f"Gerado em: {agora_s}",
        f"Ativos neste relatório: {n} | Universo B3 carregado: {ctx.get('universo_total', 'N/D')} | No filtro atual: {ctx.get('filtrados_total', 'N/D')} | Rankeados: {ctx.get('rankeados_total', 'N/D')}",
        "Como usar: cole este relatório inteiro na conversa e peça a auditoria. A seção 5 traz as anomalias detectadas automaticamente e a seção 7 traz as manchetes lidas com a nota de cada uma.",
        "",
    ]

    if not itens:
        L.append("Nenhum ativo encontrado no filtro atual.")
        return "\n".join(L)

    snap = ctx.get("bg_snap")
    if snap:
        elapsed = max(0.0, time.monotonic() - snap["inicio"])
        pct_job = 100.0 * snap["peso_feito"] / snap["total_peso"] if snap["total_peso"] else 0.0
        estado_job = (
            f"{ctx.get('bg_estado', 'idle')} — {fmt_num(pct_job, 1)}% (etapa: {snap['etapa'] or 'nenhuma'} "
            f"{snap['etapa_feitos']}/{snap['etapa_total']}); concluído={snap['done']}; cancelado={snap['cancelled']}; "
            f"decorrido={_ProgressoLote._fmt_decorrido(elapsed)}"
        )
    else:
        estado_job = f"{ctx.get('bg_estado', 'idle')} (sem job ativo)"

    cov_full = sum(1 for r in itens if r.get("fonte_yf") == "completo")
    cov_leve = sum(1 for r in itens if r.get("fonte_yf") == "leve")
    cov_aus = sum(1 for r in itens if r.get("fonte_yf") == "ausente")
    cov_i10 = sum(1 for r in itens if r.get("tem_i10"))
    news_fail = sum(1 for r in itens if r.get("news_indisponivel"))
    cov_news = sum(1 for r in itens if r.get("tem_news") and not r.get("news_indisponivel"))
    n_rank = sum(1 for r in itens if r.get("_rankeado"))
    sem_setor = [r["ticker"] for r in itens if not r.get("setor_oficial")]

    L.extend([
        "## 1. PIPELINE EXECUTADO PARA GERAR O RANKING (o que foi feito, na ordem)",
        "1) Lista B3 e indicadores base: Fundamentus (resultado.php) — cotação, P/L, P/VP, ROE, DY, liquidez 2m, EV/EBITDA, ROIC, margens, Liq.Corr., Dív.Bruta/PL, Cresc.Rec.5a. Cache de 15 min.",
        "2) Setores: CVM (cad_cia_aberta + FCA) → Fundamentus por setor (em segundo plano) → detalhe individual (poucos ativos). Classes da mesma empresa herdam o setor (BBDC3→BBDC4). O setor define a TRILHA do score.",
        "3) Score preliminar (só Fundamentus) ordena a tabela antes do ranking; ativos não rankeados NÃO entram em Ranking/Radar.",
        "4) Ao clicar em 🏆 Rankear (segundo plano): (a) Yahoo leve (preço 5a + dividendos) para não rankeados; (b) Yahoo completo: info/fast_info, histórico 1a (IFR14 de Wilder, MM20/50/200, volume 5d/60d, retornos 5d/30d, máxima 52s), dividendos (DPA 12m, média aparada 5a, anos consecutivos, meses), Dív.Líq/EBITDA e FCF; (c) Investidor10 (cotação, var. dia, P/L, P/VP, LPA, VPA, ROE, ROIC, DY, margens, EV/EBITDA, liquidez, dívida, CAGRs); (d) Google News RSS (janela de 30d; 2 consultas por ativo + 1 reserva, até 30 manchetes, priorizando as pontuáveis) → classificador léxico (assunto × direção × intensidade) → News Score -10..+10 (janela 30d, peso 2x nos últimos 7d, ×0,7 por manchete repetida da mesma polaridade).",
        "5) Fusão por ativo (montar_item_completo). Prioridades: cotação = Yahoo > Investidor10 > Fundamentus; LPA/VPA/ROE = Investidor10 > Fundamentus > Yahoo; P/L e P/VP recalculados ao vivo (cotação ÷ LPA/VPA; vazio se ≤ 0); DY/DPA 12m = Investidor10 (DY × cotação) > Yahoo (se coerente com o Fundamentus, tolerância 40%) > Fundamentus; Dív.Líq/EBITDA = Investidor10 > Yahoo.",
        "6) Preço justo: tripé {Bazin dinâmico (DPA base ÷ yield exigido; exige 3+ anos de dividendos), Graham ajustado por ROE (Ke 14%; fora do tripé se ROE < 4%), Múltiplo Justo setorial (P/L justo ponderado pelo ROE; EV/EBITDA para utilities/commodities; P/VP Gordon para bancos)}; mediana → Preço Justo Consolidado → Margem de Segurança, Teto e Sobrepreço.",
        "7) calcular_score → LP / CP / Geral, travas (anti-armadilha, alertas, dispersão, cobertura × liquidez) → veredito (árvore de decisão) → ordenação (rankeados primeiro).",
        f"- Yield exigido Bazin dinâmico: {_f(ctx.get('yield_bazin'), 2, '%')} | Retorno IBOV 30d: {_f(ctx.get('ibov_30d'), 2, '%')}",
        f"- Estado do processamento em segundo plano: {estado_job}",
        f"- Cobertura nos {n} ativos deste relatório: Yahoo completo={cov_full} | Yahoo leve={cov_leve} | Yahoo ausente={cov_aus} | Investidor10={cov_i10} | Notícias OK={cov_news} | Notícias com falha={news_fail} | Rankeados={n_rank}",
        f"- Sem setor identificado ({len(sem_setor)}): " + (", ".join(sem_setor[:30]) + (" ..." if len(sem_setor) > 30 else "") if sem_setor else "nenhum"),
        "",
        "## 2. FILTROS ATIVOS E CONTEXTO",
        f"- Modo de Análise: {ctx.get('modo_ativo', 'Geral')}",
        f"- Listas rápidas: {', '.join(ctx.get('listas') or []) or 'Nenhuma (Todas)'}",
        f"- Setores específicos: {', '.join(ctx.get('setores') or []) or 'Todos'}",
        f"- Liquidez mínima (2m): {ctx.get('liq', 'N/D')}",
        f"- Filtro de vereditos: {', '.join(ctx.get('vereditos') or []) or 'Todos'}",
        f"- Busca código/tabela: {ctx.get('busca') or 'Nenhuma'}",
        "",
        "## 3. METODOLOGIA, FÓRMULAS E REGRAS (modelo v4.2)",
        "- Score Geral = 0,80 × LP + 0,20 × CP (ajuste gradual até ×0,95 abaixo da MM200; Geral ≤ LP + 8 se LP ≤ 55, abrindo até LP 60; se ValueTrap: Geral ≤ LP). Tetos por selo (Crítico 45, Esticado 64, Acima do justo 66, Indeciso 71) comprimem sem empatar.",
        "- LP (0–100): Valuation até 55 [MS pontuada 0–32 (MS -40%..+60%; cíclicas até +35%) × confiança (1 método 0,65; 2 métodos 0,85; 3 métodos 1,0; dispersão > 3x → 0,70; > 5x → 0,55; > 8x → 0,40) + Múltiplos 15 × fator ROE + Dividendos/FCF 8 (teto 3,2 se DY > 14%)] + Rentabilidade 30 + Saúde 30 + Notícias 5; soma bruta máx. 120, comprimida acima de 85.",
        "- Rentabilidade por trilha: Financeiro (ROE 20 + estabilidade/crescimento 10); Utilities (ROIC 12, ROE 10, Marg.EBIT 8); Commodities (ROIC 16, Marg.EBIT 8, ROE 6); Real Estate (ROE 14, Marg.Bruta 8, ROIC/Marg.Líq 8); Geral (ROE 12, ROIC 10, Marg.Líq 8).",
        "- Saúde por trilha: Financeiro (proventos 0,7×10 + cresc. 1,15×10 + payout 0,85×10, ponderados por ROE/18); Utilities (Dív.Líq/EBITDA 14 [transmissoras -1,5x], Liq.Corr 4, Marg.EBIT/ROIC 7, crescimento 5); Commodities (Dív.Líq/EBITDA 16, FCF Yield 10, Liq.Corr 4); Real Estate (Dív/PL 15 com desconto se Dív.Líq/EBITDA > 2,5x, Liq.Corr 8, crescimento 7); Geral (Dív.Líq/EBITDA ou Dív/PL 12, Liq.Corr 8, crescimento 10).",
        "- Higiene e robustez v4.2: regras de corte interpoladas (sem degraus; os limiares citados são o centro da transição); fator ROE só nos Múltiplos; tetos por veredito comprimem sem empatar; anula ROE positivo se VPA ≤ 0 ou LPA ≤ 0; Dív.Brut/PL negativa sanitizada; Dív.Líq/EBITDA incompatível com EV/EBITDA usa teto estimado por estrutura de capital na trava; herança de histórico de dividendos entre classes da mesma empresa; concessões de transporte vs logística separadas na trilha; Múltiplo Justo EV/EBITDA com fallback para P/L justo; 2 métodos divergentes (>1,5x) usam média conservadora; notícias filtradas por atribuição ao ticker/empresa, clustering 21d com números e shrinkage.",
        "- Trava anti-armadilha: LP ≤ 50 se Marg.Líq < 0 (não-bancos), ROE ≤ 0, VPA ≤ 0, Dív.Líq/EBITDA > 4,5x (ou Real Estate crítico, ou Dív/PL > 3x não-utilities) ou RJ/falência. Alertas graves: LP × 0,92 (um) ou × 0,85 (dois ou mais).",
        "- CP (0–100): IFR 14d 45 (trava contínua entre 0,95× e 0,85×MM200 até máx. 18) + Médias 20 (MM200 8, MM50 6, MM20 6) + Volume direcional 15 (limitado a 7,5 em follow-on) + News 15 + Força relativa vs IBOV 5. Cobertura (0,78 + 0,22 × cob.) × liquidez (log 100k..5M) multiplicam LP e CP.",
        "- Faixa de preço: Teto = 0,85 × Justo; Sobrepreço = 1,15 × Justo (cíclicas: 0,75 e 1,05).",
        "- Vereditos (ordem): Crítico → Esticado (IFR ≥ 70 ou sobrepreço com IFR ≥ 58 próximo da máxima 52s) → Regular 'Acima do Valor Justo' → Indeciso (LP≥70 e [CP<40 ou trava MM200 com CP<50] | LP<50 e CP≥70 | News ≤ -4) → Indeciso 'Dados Atípicos' → Excelente (Geral≥72, LP≥70, CP≥50, sem trava MM200, 3 métodos com dispersão ≤ 5x, ROE≥10%, cotação ≤ Teto) → Bom → Regular.",
        "- LIMITAÇÃO: o modelo NÃO passou por backtest; a nota ordena critérios quantitativos e não prevê retorno.",
        "",
    ])

    rank_geral = sorted(itens, key=lambda x: _num(x.get("score_geral")), reverse=True)
    rank_lp = sorted(itens, key=lambda x: _num(x.get("score_lp")), reverse=True)
    rank_cp = sorted(itens, key=lambda x: _num(x.get("score_cp")), reverse=True)
    pos_g = {r["ticker"]: i for i, r in enumerate(rank_geral, 1)}
    pos_lp = {r["ticker"]: i for i, r in enumerate(rank_lp, 1)}
    pos_cp = {r["ticker"]: i for i, r in enumerate(rank_cp, 1)}
    anom = {r["ticker"]: _anomalias(r) for r in itens}

    # --- 4. Estatísticas agregadas ---
    def _det(r, k, padrao=0.0):
        return _num((r.get("detalhes_score") or {}).get(k), padrao)

    ver_cont: dict[str, int] = {}
    trilha_cont: dict[str, list[float]] = {}
    for r in itens:
        v_lbl = " ".join(str(r.get("veredito", "")).split()[:2]) or "N/D"
        ver_cont[v_lbl] = ver_cont.get(v_lbl, 0) + 1
        tr_lbl = (r.get("detalhes_score") or {}).get("trilha") or r.get("trilha") or "N/D"
        trilha_cont.setdefault(tr_lbl, []).append(_num(r.get("score_lp")))
    sat_val = sum(1 for r in itens if _det(r, "pts_val_lp") >= 54.5)
    sat_saude = sum(1 for r in itens if _det(r, "pts_saude_lp") >= 29.5)
    sat_rent = sum(1 for r in itens if _det(r, "pts_rent_lp") >= 29.5)
    lp90 = sum(1 for r in itens if _num(r.get("score_lp")) >= 90.0)
    g85 = sum(1 for r in itens if _num(r.get("score_geral")) >= 85.0)
    teto_ativo = sum(1 for r in itens if (r.get("detalhes_score") or {}).get("teto_lp_instavel"))
    cats_news: dict[str, int] = {}
    for r in itens:
        for nt in (r.get("noticias_itens") or []):
            c_n = str(nt.get("sentimento_cat", "?"))
            cats_news[c_n] = cats_news.get(c_n, 0) + 1
    tot_nt = sum(cats_news.values())

    L.extend([
        "## 4. ESTATÍSTICAS AGREGADAS DO MODELO",
        "- Score Geral: " + _dist("score_geral"),
        "- Score LP: " + _dist("score_lp"),
        "- Score CP: " + _dist("score_cp"),
        f"- Saturação (poder de discriminação): Valuation 55/55 em {sat_val} ativos | Rentabilidade 30/30 em {sat_rent} | Saúde 30/30 em {sat_saude} | LP ≥ 90 em {lp90} | Geral ≥ 85 em {g85} | LP limitado por teto de instabilidade em {teto_ativo}",
        "- Vereditos: " + " | ".join(f"{k}: {v}" for k, v in sorted(ver_cont.items(), key=lambda kv: -kv[1])),
        "- Trilhas (n | LP médio): " + " | ".join(f"{k}: {len(v)} | {fmt_num(sum(v) / len(v), 1)}" for k, v in sorted(trilha_cont.items())),
        "- Manchetes lidas por categoria do classificador: "
        + (" | ".join(f"{k}: {v} ({fmt_num(100.0 * v / tot_nt, 0)}%)" for k, v in sorted(cats_news.items(), key=lambda kv: -kv[1])) if tot_nt else "nenhuma"),
        "",
    ])

    # --- 5. Anomalias ---
    cont_cat: dict[str, int] = {}
    for lst in anom.values():
        for cat, _ in lst:
            cont_cat[cat] = cont_cat.get(cat, 0) + 1
    L.append("## 5. ANOMALIAS DETECTADAS AUTOMATICAMENTE (candidatas a erro de dado ou de regra)")
    if cont_cat:
        L.append("- Contagem por tipo: " + " | ".join(f"{k}: {v}" for k, v in sorted(cont_cat.items(), key=lambda kv: -kv[1])))
        com_anom = sorted([r for r in itens if anom[r["ticker"]]], key=lambda x: len(anom[x["ticker"]]), reverse=True)
        for r in com_anom[:60]:
            L.append(f"- {r['ticker']} ({len(anom[r['ticker']])}): " + "; ".join(f"[{c}] {m}" for c, m in anom[r["ticker"]]))
        if len(com_anom) > 60:
            L.append(f"- ... e mais {len(com_anom) - 60} ativos com anomalias.")
    else:
        L.append("- Nenhuma anomalia detectada.")
    L.append("")

    # --- 6. Rankings compactos ---
    lim = n if n <= 40 else 40
    L.append("## 6. RANKINGS")
    L.append(f"### 6.1 Geral (80% LP + 20% CP) — top {lim}")
    for i, r in enumerate(rank_geral[:lim], 1):
        L.append(f"{i}º {r['ticker']} ({r.get('nome', '')}) | Geral {r['score_geral']} (LP {r['score_lp']} | CP {r['score_cp']} | News {_num(r.get('news_score')):+.1f}) | {r.get('veredito', '')}")
    L.append(f"### 6.2 Longo Prazo — top {min(lim, 20)}")
    for i, r in enumerate(rank_lp[:min(lim, 20)], 1):
        L.append(f"{i}º {r['ticker']} | LP {r['score_lp']} (Geral {r['score_geral']} | CP {r['score_cp']}) | {r.get('veredito', '')}")
    L.append(f"### 6.3 Curto Prazo — top {min(lim, 20)}")
    for i, r in enumerate(rank_cp[:min(lim, 20)], 1):
        L.append(f"{i}º {r['ticker']} | CP {r['score_cp']} (Geral {r['score_geral']} | LP {r['score_lp']}) | IFR {_f(r.get('ifr_14'), 1)} | News {_num(r.get('news_score')):+.1f}")
    L.append("")

    # --- 7. Detalhe por ativo ---
    if n <= 25:
        sel = list(rank_geral)
        nota_sel = "todos os ativos"
    else:
        cand = rank_geral[:12] + rank_lp[:4] + rank_cp[:4] + rank_geral[-3:]
        cand += sorted(itens, key=lambda x: len(anom[x["ticker"]]), reverse=True)[:4]
        sel, vistos = [], set()
        for r_s in cand:
            if r_s["ticker"] not in vistos:
                vistos.add(r_s["ticker"])
                sel.append(r_s)
        nota_sel = "top 12 Geral + top 4 LP + top 4 CP + 3 piores + 4 mais anômalos"
    L.append(f"## 7. ANÁLISE DETALHADA ({len(sel)} ativos: {nota_sel})")

    for r in sel:
        tk = r["ticker"]
        det = r.get("detalhes_score") or {}
        mp = det.get("metodos_precos") or {}
        dfp = _dados_faixa_preco(r)
        top_p = r.get("top_noticia_pos")
        top_n = r.get("top_noticia_neg")
        j_g = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_geral").split("\n\n")[0])
        j_lp = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_lp").split("\n\n")[0])
        j_cp = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_cp").split("\n\n")[0])
        graham_obs = " (EXCLUÍDO do tripé: lucro deprimido)" if det.get("graham_fora_tripe") else ""
        L.extend([
            f"### {tk} — {r.get('nome', tk)} | Setor: {r.get('setor_oficial') or 'N/D'} | Trilha: {det.get('trilha', '?')} | Posições: Geral {pos_g[tk]}º · LP {pos_lp[tk]}º · CP {pos_cp[tk]}º",
            f"- Cotação: R$ {fmt_num(_num(r.get('cotacao')))} | Var. dia: {_f(r.get('var_dia_pct'), 2, '%')} | Liquidez 2m: R$ {fmt_bi_mi(r.get('liq_2m'))}",
            f"- Scores: Geral={r['score_geral']} | LP={r['score_lp']} [Val={det.get('pts_val_lp', 0)}/55 (MS pts={det.get('pts_ms', 0)}/32 × conf {det.get('fator_confianca', 1)}, Múltiplos={det.get('pts_mult', 0)}/15, Div={det.get('pts_div', 0)}/8), Rent={det.get('pts_rent_lp', 0)}/30, Saúde={det.get('pts_saude_lp', 0)}/30, NewsLP={det.get('pts_news_lp', 0)}/5, teto LP={det.get('teto_lp_instavel') or 'não'}, ValueTrap={r.get('eh_value_trap', False)}] | CP={r['score_cp']} [Médias={det.get('pts_medias_cp', 0)}/20, IFR={det.get('pts_ifr_cp', 0)}/45, Vol={det.get('pts_vol_cp', 0)}/15, IBOV={det.get('pts_ibov_cp', 0)}/5, News={det.get('pts_news_cp', 0)}/15, trava IFR×MM200={det.get('trava_ifr_mm200')}, trava volume={det.get('trava_vol_dist')}] | Cobertura×Liquidez={det.get('fator_cobertura', 1)}×{det.get('fator_liquidez', 1)}",
            f"- Veredito: {r.get('veredito', '')} | Motivos: {'; '.join(r.get('motivos') or []) or 'Nenhum'}",
            f"- Preço justo: Bazin={_rs(mp.get('bazin'))} | Graham Adj={_rs(r.get('graham'))}{graham_obs} | Múlt. Justo={_rs(mp.get('mult_justo'))} | métodos usados={det.get('n_metodos', 0)} | dispersão={det.get('dispersao', 'N/D')}x | Justo Consolidado={_rs(r.get('pt_justo_consolidado'))} | MS bruta={_f(det.get('ms_bruta'), 1, '%')} (MS pontuada={_f(r.get('avg_ms'), 1, '%')})",
            f"- Faixa de preço ({dfp['regra_sp_lbl']}): Desconto={dfp['z_desc']} | Neutra={dfp['z_neutro']} | Sobrepreço={dfp['z_sobre']} | {re.sub(r'[*]+', '', dfp['veredito_px'])}",
            f"- Fundamentalistas: P/L={_f(r.get('pl'))} | P/VP={_f(r.get('pvp'))} | ROE={_f(r.get('roe'), 1, '%')} | ROIC={_f(r.get('roic'), 1, '%')} | Marg.Líq={_f(r.get('marg_liq'), 1, '%')} | Marg.EBIT={_f(r.get('marg_ebit'), 1, '%')} | EV/EBITDA={_f(r.get('ev_ebitda'))} | Liq.Corr={_f(r.get('liq_corr'))} | Dív.Líq/EBITDA={_f(r.get('div_liq_ebitda'))} | Dív.Brut/PL={_f(r.get('div_brut_patrim'))} | Cresc.Rec.5a={_f(r.get('cresc_rec_5a'), 1, '%')} | LPA={_rs(r.get('lpa'))} | VPA={_rs(r.get('vpa'))}",
            f"- Dividendos: DY 12m={_f(r.get('dy_12m'), 2, '%')} (recorrente usado no score={_f(det.get('dy_recorrente'), 2, '%')}) | DPA 12m={_rs(r.get('dpa_12m'))} | payout 12m={_f(None if det.get('payout_12m') is None else det.get('payout_12m') * 100.0, 0, '%')} | DPA média aparada 5a={_rs(r.get('dpa_med_6a'))} ({r.get('anos_hist', 0)}a, {r.get('anos_divs_consec', 0)} consec.) | DPA Proj={_rs(r.get('dpa_proj'))} | PT Méd 5a={_rs(r.get('pt_med'))} | PT Proj={_rs(r.get('pt_proj'))} | PT Bazin={_rs(r.get('pt_bazin'))}",
            f"- Técnicos: IFR(14)={_f(r.get('ifr_14'), 1)} | MM20={_rs(r.get('mm20'))} | MM50={_rs(r.get('mm50'))} (dist {_f(r.get('dist_mm50_pct'), 1, '%')}) | MM200={_rs(r.get('mm200'))} (dist {_f(r.get('dist_mm200_pct'), 1, '%')}) | Máx 52s dist={_f(r.get('dist_max_52s_pct'), 1, '%')} | Vol 5d/60d={_f(r.get('razao_volume'), 2, 'x')} | Força rel. IBOV 30d={_f(r.get('forca_rel_ibov_30d'), 1, ' p.p.')}",
            f"- Fontes e consistência: cotação Yahoo={_rs(r.get('cot_yf'))} | I10={_rs(r.get('cotacao_i10'))} | Fundamentus={_rs(r.get('cot_fund'))} → usada={_rs(r.get('cotacao'))} | ROE Fund={_f(r.get('roe_fund'), 1, '%')} / I10={_f(r.get('roe_i10'), 1, '%')} / Yahoo={_f(r.get('roe_yf'), 1, '%')} → usado={_f(r.get('roe'), 1, '%')} | DY Fund={_f(r.get('dy_fund'), 2, '%')} / I10={_f(r.get('dy_i10'), 2, '%')} → usado={_f(r.get('dy_12m'), 2, '%')} | Yahoo={r.get('fonte_yf')} | I10={'sim' if r.get('tem_i10') else 'não'}",
            f"- Notícias 30d: Score={_num(r.get('news_score')):+.1f} | Resumo={r.get('news_resumo', '')} | Qtd 7d={r.get('news_qtd_7d', 0)} / 30d={r.get('news_qtd_30d', 0)} | RJ={r.get('news_tem_rj', False)}"
            + (f" | Top+: '{top_p.get('titulo', '')}'" if top_p else "")
            + (f" | Top-: '{top_n.get('titulo', '')}'" if top_n else ""),
        ])
        for nt in (r.get("noticias_itens") or [])[:8]:
            L.append(
                f"    · [{nt.get('tag', '')}] {_num(nt.get('sentimento_pts')):+.1f} | {nt.get('data_str', '')} | "
                f"{str(nt.get('titulo', ''))[:130]} ({nt.get('fonte', '')})"
            )
        L.append("- Anomalias: " + ("; ".join(f"[{c}] {m}" for c, m in anom[tk]) if anom[tk] else "nenhuma"))
        L.extend([
            f"- Diagnóstico Geral: {j_g}",
            f"- Diagnóstico LP: {j_lp}",
            f"- Diagnóstico CP: {j_cp}",
            "",
        ])

    # --- 8. Demais ativos (linha única) ---
    vistos_det = {r["ticker"] for r in sel}
    restantes = [r for r in rank_geral if r["ticker"] not in vistos_det]
    if restantes:
        L.append(f"## 8. DEMAIS ATIVOS (uma linha por ativo, {min(len(restantes), 300)} de {len(restantes)})")
        for r in restantes[:300]:
            tk = r["ticker"]
            codigos = ",".join(c for c, _ in anom[tk])
            L.append(
                f"{pos_g[tk]}º {tk} | {r.get('setor_oficial') or 'N/D'} | R$ {fmt_num(_num(r.get('cotacao')))} | "
                f"G {r['score_geral']} LP {r['score_lp']} CP {r['score_cp']} | News {_num(r.get('news_score')):+.1f} | "
                f"{r.get('veredito', '')} | DY {_f(r.get('dy_12m'), 1, '%')} | P/L {_f(r.get('pl'), 1)} | P/VP {_f(r.get('pvp'), 2)} | "
                f"ROE {_f(r.get('roe'), 1, '%')} | MS {_f((r.get('detalhes_score') or {}).get('ms_bruta'), 0, '%')} | "
                f"IFR {_f(r.get('ifr_14'), 0)} | alertas {int(_det(r, 'n_alertas'))} | {codigos}"
            )
        L.append("")

    L.extend([
        "## 9. PEDIDO DE AUDITORIA PARA A IA",
        "Com base nos dados, sub-scores, fórmulas, pesos, anomalias e manchetes acima:",
        "1. Dê uma nota de 0 a 10 para o ranking (coerência, discriminação, robustez a dados ruins) e justifique.",
        "2. A ordem dos ativos está coerente com fundamentos e momento técnico? Quais posições parecem erradas e por quê?",
        "3. Há viés por setor/trilha, dado ruim distorcendo nota, saturação de pontos ou regra de veredito a calibrar?",
        "4. O léxico de notícias está classificando bem? Aponte manchetes mal classificadas e proponha novas regras.",
        "5. Entregue as correções como patch de código, com a justificativa numérica de cada uma.",
    ])
    return "\n".join(L)


def render_grafico_e_tabela_ativo(
    ticker: str,
    nome: str = "",
    base_ativo: dict | None = None,
    key_prefix: str = "raiox",
    modo_score_chave: str = "score_geral",
    mostrar_cabecalho: bool = True,
    expandir_padrao: bool = True,
):
    logo_fb_rx = (base_ativo or {}).get("logo_i10", "")
    if mostrar_cabecalho:
        c_tit, c_fav = st.columns([4, 1.3], vertical_alignment="center")
        eh_fav = ticker in st.session_state["favoritos"]
        with c_tit:
            logo_top_rx = html_logo_ativo(ticker, logo_fb_rx, size=28, radius=6)
            sub_nm = f" — {html.escape(nome)}" if (nome and nome != ticker) else ""
            st.markdown(
                f"<div style='display:flex; align-items:center; gap:9px; font-size:22px; font-weight:700; margin:6px 0;'>"
                f"{logo_top_rx}<span>COTAÇÃO {html.escape(ticker)}{sub_nm}</span></div>",
                unsafe_allow_html=True,
            )
        with c_fav:
            lbl_fav = "★ Remover dos Favoritos" if eh_fav else "⭐ Adicionar aos Favoritos"
            if st.button(lbl_fav, key=f"{key_prefix}_favbtn_{ticker}", use_container_width=True):
                toggle_favorito(ticker)
                st.rerun(scope="app")

    serie = pd.Series(dtype=float)
    opcoes_per_i10 = ["1 D", "7 D", "30 D", "6 M", "YTD", "1 A", "5 A", "10 A", "15 A"]
    k_candles = f"{key_prefix}_candles_i10_{ticker}"
    k_marcos = f"{key_prefix}_marcos_i10_{ticker}"
    k_provs = f"{key_prefix}_provs_i10_{ticker}"
    k_comp_ativos = f"{key_prefix}_comp_i10_{ticker}"
    k_comp_ibov = f"{key_prefix}_comp_ibov_i10_{ticker}"
    k_comp_selic = f"{key_prefix}_comp_selic_i10_{ticker}"
    if k_candles not in st.session_state:
        st.session_state[k_candles] = False
    if k_marcos not in st.session_state:
        st.session_state[k_marcos] = False
    if k_provs not in st.session_state:
        st.session_state[k_provs] = False

    st.markdown(
        "<span class='raiox-blocks-host' style='display:none;'></span>"
        "<style>"
        "div[data-testid='stElementContainer']:has(.raiox-blocks-host),"
        "div.element-container:has(.raiox-blocks-host),"
        "div[data-testid='stElementContainer']:has(.raiox-indent-host),"
        "div.element-container:has(.raiox-indent-host){"
        "display:none!important;margin:0!important;padding:0!important;height:0!important;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-blocks-host),"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-blocks-host){"
        "gap:0!important;margin:0!important;padding:0!important;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-blocks-host) > div[data-testid='stElementContainer'],"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-blocks-host) > div.element-container{"
        "margin:0!important;padding:0!important;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-blocks-host) > div[data-testid='stExpander'],"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-blocks-host) > div > div[data-testid='stExpander']{"
        "border:1px solid rgba(59,130,246,0.42)!important;"
        "border-left:4px solid #3b82f6!important;"
        "border-radius:0!important;"
        "margin-top:-1px!important;"
        "margin-bottom:0!important;"
        "overflow:hidden;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-indent-host) > div[data-testid='stExpander'],"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-indent-host) > div > div[data-testid='stExpander']{"
        "margin-left:16px!important;width:calc(100% - 16px)!important;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-blocks-host) > div[data-testid='stExpander'] details > summary,"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-blocks-host) > div > div[data-testid='stExpander'] details > summary{"
        "background:linear-gradient(90deg, rgba(59,130,246,0.22) 0%, rgba(59,130,246,0.08) 100%)!important;"
        "font-weight:600!important;}"
        "div[data-testid='stVerticalBlock']:has(> div .raiox-blocks-host) > div[data-testid='stExpander'] details > summary:hover,"
        "div[data-testid='stVerticalBlock']:has(> div > div .raiox-blocks-host) > div > div[data-testid='stExpander'] details > summary:hover{"
        "background:linear-gradient(90deg, rgba(59,130,246,0.32) 0%, rgba(59,130,246,0.14) 100%)!important;}"
        "div[data-testid='stExpander']:has(.cot-hdr-host) div[data-testid='stExpanderDetails'] > div[data-testid='stVerticalBlock'],"
        "div[data-testid='stExpander']:has(.rp-gap-host) div[data-testid='stExpanderDetails'] > div[data-testid='stVerticalBlock']{"
        "gap:22px!important;row-gap:22px!important;}"
        "</style>",
        unsafe_allow_html=True,
    )

    k_chart_open = f"{key_prefix}_chart_open_{ticker}"

    def _marcar_chart_aberto():
        st.session_state[k_chart_open] = True

    @st.fragment
    def _frag_cotacao_sim():
        st.markdown(
            "<span class='cot-hdr-host' style='display:none;'></span>"
            "<style>"
            "div[data-testid='stElementContainer']:has(.cot-hdr-host),"
            "div.element-container:has(.cot-hdr-host),"
            "div[data-testid='stElementContainer']:has(.cot-chart-box-host),"
            "div.element-container:has(.cot-chart-box-host){display:none!important;margin:0!important;padding:0!important;height:0!important;}"
            "div[data-testid='stHorizontalBlock']:has(.cot-hdr-host) [data-testid='stColumn']{"
            "display:flex!important;flex-direction:column!important;justify-content:center!important;}"
            "div[data-testid='stHorizontalBlock']:has(.cot-hdr-host) [data-testid='stMarkdownContainer']{"
            "margin-bottom:0!important;}"
            "div[data-testid='stHorizontalBlock']:has(.cot-hdr-host) [data-testid='stElementContainer']{"
            "margin-bottom:0!important;}"
            "div[data-testid='stHorizontalBlock']:has(.cot-hdr-host) [data-testid='stButtonGroup'] button,"
            "div[data-testid='stHorizontalBlock']:has(.cot-hdr-host) div[role='radiogroup'] label{"
            "padding:4px 7px!important;min-height:34px!important;font-size:12px!important;}"
            "div[data-testid='stVerticalBlockBorderWrapper']:has(.cot-chart-box-host){margin-top:10px!important;}"
            "</style>",
            unsafe_allow_html=True,
        )
        c_hdr_card, c_hdr_px, c_hdr_per, c_hdr_cal = st.columns([1.42, 1.58, 2.65, 0.35], vertical_alignment="center")
        with c_hdr_card:
            st.markdown("<span class='cot-hdr-host' style='display:none;'></span>", unsafe_allow_html=True)
            logo_hdr_g = html_logo_ativo(ticker, logo_fb_rx, size=44, radius=9)
            sub_emp_hdr = f"<div style='font-size:12px; opacity:0.72; margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;'>{html.escape(nome)}</div>" if (nome and nome != ticker) else ""
            st.markdown(
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.11); border-radius:12px; "
                "padding:10px 14px; display:flex; align-items:center; gap:12px; min-width:0;'>"
                f"{logo_hdr_g}"
                "<div style='min-width:0;'>"
                f"<div style='font-size:16.5px; font-weight:800; color:#f8fafc; line-height:1.15; white-space:nowrap;'>COTAÇÃO {html.escape(ticker)}</div>"
                f"{sub_emp_hdr}"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )
        with c_hdr_per:
            if hasattr(st, "segmented_control"):
                periodo = st.segmented_control(
                    "Período:",
                    options=opcoes_per_i10,
                    default="1 A",
                    label_visibility="collapsed",
                    key=f"{key_prefix}_per_seg_{ticker}",
                    on_change=_marcar_chart_aberto,
                    width="stretch",
                )
                if not periodo:
                    periodo = "1 A"
            else:
                periodo = st.radio(
                    "Período:",
                    opcoes_per_i10,
                    index=5,
                    horizontal=True,
                    label_visibility="collapsed",
                    key=f"{key_prefix}_per_{ticker}",
                    on_change=_marcar_chart_aberto,
                )
        with c_hdr_cal:
            dt_custom_ini = None
            dt_custom_fim = None
            if hasattr(st, "popover"):
                with st.popover("📅", help="Filtrar intervalo personalizado de datas"):
                    usar_custom_dt = st.checkbox("Usar datas personalizadas", key=f"{key_prefix}_use_dt_{ticker}", on_change=_marcar_chart_aberto)
                    if usar_custom_dt:
                        hoje_d_i10 = datetime.now(BRT).date()
                        dt_custom_ini = st.date_input("De:", value=hoje_d_i10 - timedelta(days=365), format="DD/MM/YYYY", key=f"{key_prefix}_dt_i_{ticker}")
                        dt_custom_fim = st.date_input("Até:", value=hoje_d_i10, format="DD/MM/YYYY", key=f"{key_prefix}_dt_f_{ticker}")

        usar_custom_range = (dt_custom_ini is not None and dt_custom_fim is not None and dt_custom_ini < dt_custom_fim)
        mapa_sub_per = {
            "1 D": ("Pregão de hoje", "no dia"),
            "7 D": ("Últimos 7 dias", "em 7 dias"),
            "30 D": ("Últimos 30 dias", "em 30 dias"),
            "6 M": ("Últimos 6 meses", "em 6 meses"),
            "YTD": ("Acumulado no ano (YTD)", "no ano"),
            "1 A": ("Últimos 12 meses", "em 12 meses"),
            "5 A": ("Últimos 5 anos", "em 5 anos"),
            "10 A": ("Últimos 10 anos", "em 10 anos"),
            "15 A": ("Últimos 15 anos", "em 15 anos"),
        }
        if usar_custom_range:
            sub_per_desc = f"De {dt_custom_ini.strftime('%d/%m/%Y')} a {dt_custom_fim.strftime('%d/%m/%Y')}"
            span_kpi_lbl = "no período"
        else:
            sub_per_desc, span_kpi_lbl = mapa_sub_per.get(periodo, (f"Período {periodo}", "no período"))

        cot_ref_live = float(base_ativo.get("cotacao") or 0.0) if base_ativo else None
        chart_box = st.container(border=True)
        with chart_box:
            st.markdown("<span class='cot-chart-box-host' style='display:none;'></span>", unsafe_allow_html=True)
            c_ch_tit, c_tb_b1, c_tb_b2, c_tb_b3, c_tb_moeda, c_tb_tipo, c_tb_cmp = st.columns(
                [2.05, 0.42, 0.42, 0.42, 0.85, 1.25, 0.95],
                vertical_alignment="center",
            )
            with c_ch_tit:
                st.markdown(
                    "<div style='display:flex; align-items:center; gap:10px;'>"
                    "<div style='width:34px; height:34px; border-radius:8px; background:rgba(148,163,184,0.12); border:1px solid rgba(148,163,184,0.24); display:flex; align-items:center; justify-content:center; font-size:16px; flex-shrink:0;'>📈</div>"
                    "<div>"
                    "<div style='font-size:15px; font-weight:700; color:#f8fafc; line-height:1.15;'>Desempenho no Período</div>"
                    f"<div style='font-size:11.5px; opacity:0.68; margin-top:2px;'>{html.escape(sub_per_desc)}</div>"
                    "</div>"
                    "</div>",
                    unsafe_allow_html=True,
                )
            with c_tb_b1:
                if st.button("🎯", key=f"{key_prefix}_btn_m_{ticker}", type="primary" if st.session_state[k_marcos] else "secondary", help="Mostrar/ocultar Máxima, Mínima do período e seu Preço Médio", use_container_width=True):
                    st.session_state[k_chart_open] = True
                    st.session_state[k_marcos] = not st.session_state[k_marcos]
                    st.rerun()
            with c_tb_b2:
                if st.button("🕯️", key=f"{key_prefix}_btn_c_{ticker}", type="primary" if st.session_state[k_candles] else "secondary", help="Alternar entre Área e Candles (DEXTools)", use_container_width=True):
                    st.session_state[k_chart_open] = True
                    st.session_state[k_candles] = not st.session_state[k_candles]
                    st.rerun()
            with c_tb_b3:
                if st.button("🐷", key=f"{key_prefix}_btn_p_{ticker}", type="primary" if st.session_state[k_provs] else "secondary", help="Mostrar/ocultar dividendos e JCP pagos no período", use_container_width=True):
                    st.session_state[k_chart_open] = True
                    st.session_state[k_provs] = not st.session_state[k_provs]
                    st.rerun()
            with c_tb_moeda:
                moeda_graf = st.selectbox("Moeda:", ["Real", "Dólar"], index=0, label_visibility="collapsed", key=f"{key_prefix}_moeda_{ticker}", on_change=_marcar_chart_aberto)
            with c_tb_tipo:
                tipo_cot = st.selectbox("Tipo:", ["Cotação ajustada", "Cotação simples"], index=0, label_visibility="collapsed", key=f"{key_prefix}_tipo_{ticker}", on_change=_marcar_chart_aberto)
            with c_tb_cmp:
                if hasattr(st, "popover"):
                    with st.popover("⇄ Comparar", use_container_width=True):
                        st.checkbox("IBOV (Ibovespa)", key=k_comp_ibov)
                        st.checkbox("Tesouro Selic", key=k_comp_selic)
                        opcs_cmp_i10 = sorted({t_c for t_c in ([ticker] + st.session_state.get("favoritos", []) + ["BBAS3", "BBDC3", "ITUB4", "PETR4", "VALE3", "WEGE3", "TAEE11", "SANB11"]) if t_c != ticker})
                        st.multiselect("Outros ativos B3:", options=opcs_cmp_i10, key=k_comp_ativos, placeholder="Ex: PETR4, ITUB4")

        ajustada = tipo_cot == "Cotação ajustada"
        eh_candles_req = bool(st.session_state[k_candles])

        usou_i10_graf = False
        diag_i10_graf = ""
        ajustada_alt = not ajustada
        if usar_custom_range:
            with ThreadPoolExecutor(max_workers=2) as ex_gc:
                f_main = ex_gc.submit(buscar_ohlcv_preco, ticker, "15 A", ajustada, cot_ref_live)
                f_alt = ex_gc.submit(buscar_ohlcv_preco, ticker, "15 A", ajustada_alt, cot_ref_live)
                df_ohlcv = f_main.result()
                df_alt = f_alt.result()
            if df_ohlcv is not None and not df_ohlcv.empty:
                df_ohlcv = df_ohlcv[(df_ohlcv.index.date >= dt_custom_ini) & (df_ohlcv.index.date <= dt_custom_fim)]
            serie = df_ohlcv["Close"].dropna() if (df_ohlcv is not None and not df_ohlcv.empty and "Close" in df_ohlcv.columns) else pd.Series(dtype=float)
            serie_alt = pd.Series(dtype=float)
            if df_alt is not None and not df_alt.empty and "Close" in df_alt.columns:
                df_alt = df_alt[(df_alt.index.date >= dt_custom_ini) & (df_alt.index.date <= dt_custom_fim)]
                serie_alt = df_alt["Close"].dropna()
            lbl_per_exib = f"{dt_custom_ini.strftime('%d/%m/%y')}–{dt_custom_fim.strftime('%d/%m/%y')}"
        else:
            lbl_per_exib = periodo
            with ThreadPoolExecutor(max_workers=3) as ex_g:
                f_i10 = ex_g.submit(buscar_serie_investidor10_chart_com_info, ticker, periodo, ajustada, cot_ref_live) if not eh_candles_req else None
                f_yh = ex_g.submit(buscar_ohlcv_preco, ticker, periodo, ajustada, cot_ref_live) if eh_candles_req else None
                f_alt_yh = None

                serie_i10_c, diag_i10_graf = f_i10.result() if f_i10 is not None else (pd.Series(dtype=float), "")
                i10_eh_diaria_7d = (periodo == "7 D") and ("diária 7 D" in diag_i10_graf)
                if f_yh is not None:
                    df_ohlcv = f_yh.result()
                elif serie_i10_c.empty or i10_eh_diaria_7d:
                    df_ohlcv = buscar_ohlcv_preco(ticker, periodo, ajustada, cot_ref_live)
                else:
                    df_ohlcv = pd.DataFrame()
                if not serie_i10_c.empty and not i10_eh_diaria_7d:
                    serie = serie_i10_c
                    usou_i10_graf = True
                elif i10_eh_diaria_7d and df_ohlcv is not None and not df_ohlcv.empty and "Close" in df_ohlcv.columns:
                    # Usa a curva intradiária 15m do Yahoo ancorada aos fechamentos diários oficiais do Investidor10
                    serie_yh_15m = df_ohlcv["Close"].dropna().copy()
                    for dt_i10, vl_i10 in serie_i10_c.items():
                        d_i10 = dt_i10.date()
                        mask_d = serie_yh_15m.index.date == d_i10
                        if mask_d.any():
                            v_yh_fim = float(serie_yh_15m[mask_d].iloc[-1])
                            if v_yh_fim > 0:
                                serie_yh_15m.loc[mask_d] = serie_yh_15m.loc[mask_d] * (float(vl_i10) / v_yh_fim)
                    serie = serie_yh_15m
                    usou_i10_graf = True
                elif not serie_i10_c.empty:
                    serie = serie_i10_c
                    usou_i10_graf = True
                else:
                    serie = df_ohlcv["Close"].dropna() if (df_ohlcv is not None and not df_ohlcv.empty and "Close" in df_ohlcv.columns) else pd.Series(dtype=float)

                serie_alt = pd.Series(dtype=float)
                if not serie.empty and periodo != "1 D":
                    if usou_i10_graf and not eh_candles_req:
                        serie_alt = buscar_serie_investidor10_chart(ticker, periodo, ajustada_alt, cot_live=cot_ref_live)
                    if serie_alt.empty and not usou_i10_graf:
                        serie_alt = buscar_historico_preco(ticker, periodo, ajustada_alt, cot_ref_live)
            if not serie_alt.empty and serie_alt.index[0].normalize() < serie.index[0].normalize():
                sub_alt = serie_alt[serie_alt.index.normalize() >= serie.index[0].normalize()]
                if not sub_alt.empty:
                    serie_alt = sub_alt

        simb_moeda = "R$"
        if moeda_graf == "Dólar" and not serie.empty:
            fx_usd = buscar_cambio_brl("USD")
            if not fx_usd.empty:
                simb_moeda = "US$"
                fx_alinhado = fx_usd.reindex(serie.index.normalize(), method="ffill").bfill()
                fx_vals = pd.Series(fx_alinhado.values, index=serie.index)
                serie = (serie / fx_vals).dropna()
                if not serie_alt.empty:
                    fx_alt = fx_usd.reindex(serie_alt.index.normalize(), method="ffill").bfill()
                    serie_alt = (serie_alt / pd.Series(fx_alt.values, index=serie_alt.index)).dropna()
                if not df_ohlcv.empty:
                    df_ohlcv = df_ohlcv.loc[serie.index].copy()
                    fx_df = fx_usd.reindex(df_ohlcv.index.normalize(), method="ffill").bfill()
                    for col_px in ("Open", "High", "Low", "Close"):
                        if col_px in df_ohlcv.columns:
                            df_ohlcv[col_px] = df_ohlcv[col_px] / fx_df.values

        comp_ibov_on = bool(st.session_state.get(k_comp_ibov, False))
        comp_selic_on = bool(st.session_state.get(k_comp_selic, False))
        comp_tks = list(st.session_state.get(k_comp_ativos, []))
        modo_comparar = (comp_ibov_on or comp_selic_on or len(comp_tks) > 0) and not serie.empty

        if serie.empty:
            with c_hdr_px:
                st.markdown(f"<div style='font-size:11px; opacity:0.65;'>BVMF • {ticker}</div><strong>Indisponível</strong>", unsafe_allow_html=True)
            with chart_box:
                st.warning(f"Não foi possível carregar o gráfico de {ticker} para o período {lbl_per_exib}.")
        else:
            p_ini, p_fim = float(serie.iloc[0]), float(serie.iloc[-1])
            p_ref_var = p_ini
            var_pct_forcado = None
            if not usar_custom_range and periodo == "1 D" and moeda_graf == "Real":
                prev_i10_1d = buscar_prev_close_investidor10(
                    ticker,
                    serie.index[-1].strftime("%Y-%m-%d"),
                    p_ini_1d=p_ini,
                    p_fim_1d=p_fim,
                    n_pts_1d=len(serie),
                ) if usou_i10_graf else None
                var_i10_ref = (base_ativo or {}).get("var_dia_i10")
                if var_i10_ref is None:
                    var_i10_ref = dados_i10.get(ticker, {}).get("var_dia_i10")
                if var_i10_ref is not None:
                    var_pct_forcado = float(var_i10_ref)
                cot_i10_ref = (base_ativo or {}).get("cotacao_i10")
                prev_card_i10 = (
                    float(cot_i10_ref) / (1.0 + float(var_i10_ref) / 100.0)
                    if (var_i10_ref is not None and cot_i10_ref and float(cot_i10_ref) > 0 and (1.0 + float(var_i10_ref) / 100.0) > 0)
                    else None
                )
                var_dia_ref = (base_ativo or {}).get("var_dia_pct")
                if var_pct_forcado is None and var_dia_ref is not None:
                    var_pct_forcado = float(var_dia_ref)
                if prev_card_i10 and prev_card_i10 > 0 and (not prev_i10_1d or abs(prev_card_i10 - prev_i10_1d) / prev_i10_1d <= 0.005):
                    p_ref_var = prev_card_i10
                elif prev_i10_1d and prev_i10_1d > 0:
                    p_ref_var = prev_i10_1d
                elif var_dia_ref is not None and p_fim > 0 and (1.0 + float(var_dia_ref) / 100.0) > 0:
                    p_ref_var = p_fim / (1.0 + float(var_dia_ref) / 100.0)
                else:
                    prev_c_1d = buscar_prev_close_ativo(ticker, serie.index[-1].date(), ajustada=False)
                    if prev_c_1d and prev_c_1d > 0:
                        p_ref_var = prev_c_1d
            elif not usar_custom_range and periodo == "7 D" and moeda_graf == "Real":
                if not usou_i10_graf:
                    prev_c_7d = buscar_prev_close_ativo(ticker, serie.index[0].date(), ajustada=ajustada)
                    if prev_c_7d and prev_c_7d > 0:
                        p_ref_var = prev_c_7d
                elif i10_eh_diaria_7d and not serie_i10_c.empty:
                    p_ref_var = float(serie_i10_c.iloc[0])
            var_pct = ((p_fim - p_ref_var) / p_ref_var) * 100.0 if p_ref_var > 0 else 0.0
            if (not usar_custom_range) and periodo == "1 D" and moeda_graf == "Real":
                var_1d_tabela = (base_ativo or {}).get("var_dia_pct")
                if var_1d_tabela is None:
                    var_1d_tabela = dados_i10.get(ticker, {}).get("var_dia_i10")
                if var_1d_tabela is not None:
                    var_pct = float(var_1d_tabela)
            cor = "#22c55e" if var_pct >= 0 else "#ef4444"
            fill_cor = "rgba(34, 197, 94, 0.17)" if var_pct >= 0 else "rgba(239, 68, 68, 0.19)"
            pill_bg = "rgba(34, 197, 94, 0.16)" if var_pct >= 0 else "rgba(239, 68, 68, 0.18)"
            pill_bd = "rgba(34, 197, 94, 0.40)" if var_pct >= 0 else "rgba(239, 68, 68, 0.42)"
            sinal = "+" if var_pct >= 0 else ""

            sub_px_html = "<div style='font-size:12px; margin-top:3px; visibility:hidden;'>&nbsp;</div>"
            if not serie_alt.empty and float(serie_alt.iloc[0]) > 0:
                pa_ini, pa_fim = float(serie_alt.iloc[0]), float(serie_alt.iloc[-1])
                var_alt_pct = ((pa_fim - pa_ini) / pa_ini) * 100.0
                diff_alt_abs = pa_fim - pa_ini
                cor_alt = "#4ade80" if var_alt_pct >= 0 else "#f87171"
                sinal_alt = "+" if var_alt_pct >= 0 else ""
                sinal_abs_alt = "+" if diff_alt_abs >= 0 else "-"
                if ajustada:
                    sub_px_html = (
                        f"<div style='font-size:12px; opacity:0.88; margin-top:3px;'>"
                        f"Só valor da ação (sem div.): <strong style='color:{cor_alt};'>{sinal_alt}{fmt_num(var_alt_pct)}% ({sinal_abs_alt}{simb_moeda} {fmt_num(abs(diff_alt_abs))})</strong>"
                        f"</div>"
                    )
                else:
                    sub_px_html = (
                        f"<div style='font-size:12px; opacity:0.88; margin-top:3px;'>"
                        f"Com dividendos (ajustada): <strong style='color:{cor_alt};'>{sinal_alt}{fmt_num(var_alt_pct)}%</strong>"
                        f"</div>"
                    )

            with c_hdr_px:
                st.markdown(
                    f"<div style='font-size:11.5px; opacity:0.68; letter-spacing:0.4px;'>BVMF • {ticker}</div>"
                    "<div style='display:flex; align-items:center; gap:9px; flex-wrap:wrap; margin-top:2px;'>"
                    f"<span style='font-size:29px; font-weight:800; line-height:1.08; color:#f8fafc;'>{simb_moeda} {fmt_num(p_fim)}</span>"
                    f"<span style='padding:3px 10px; border-radius:999px; font-size:12.5px; font-weight:700; background:{pill_bg}; color:{cor}; border:1px solid {pill_bd};'>{sinal}{fmt_num(var_pct)}% ({lbl_per_exib})</span>"
                    "</div>"
                    f"{sub_px_html}",
                    unsafe_allow_html=True,
                )

            fig = go.Figure()
            fmt_hover = "%{x|%d/%m/%Y %H:%M}" if (not usar_custom_range and periodo in ("1 D", "7 D")) else "%{x|%d/%m/%Y}"
            eh_candles = (not modo_comparar) and eh_candles_req and (not df_ohlcv.empty) and all(c in df_ohlcv.columns for c in ("Open", "High", "Low", "Close"))

            if modo_comparar:
                pct_base = ((serie / p_ini) - 1.0) * 100.0 if p_ini > 0 else serie * 0.0
                fig.add_trace(
                    go.Scatter(
                        x=pct_base.index, y=pct_base.values, mode="lines",
                        name=f"{ticker} ({sinal}{fmt_num(var_pct)}%)",
                        line=dict(color=cor, width=2.2),
                        hovertemplate=f"<b>{ticker}</b><br>{fmt_hover}: %{{y:+.2f}}%<extra></extra>",
                    )
                )
                y_all_vals = list(pct_base.values)
                if comp_ibov_on:
                    df_ib_c = buscar_ohlcv_preco("^BVSP".replace("^", ""), periodo, False) if False else None
                    try:
                        d_ib_g = buscar_dados_ibov_google({"30 D": "1 M", "6 M": "6 M", "YTD": "YTD", "1 A": "1 A", "5 A": "5 A", "10 A": "Máx", "15 A": "Máx"}.get(periodo, "1 A"))
                        s_ib = d_ib_g["serie"]
                        if not s_ib.empty:
                            s_ib = s_ib[s_ib.index >= serie.index[0]]
                            if not s_ib.empty and float(s_ib.iloc[0]) > 0:
                                pct_ib = ((s_ib / float(s_ib.iloc[0])) - 1.0) * 100.0
                                fig.add_trace(
                                    go.Scatter(
                                        x=pct_ib.index, y=pct_ib.values, mode="lines",
                                        name=f"IBOV ({pct_ib.iloc[-1]:+.2f}%)",
                                        line=dict(color="#60a5fa", width=1.8),
                                        hovertemplate=f"<b>IBOV</b><br>{fmt_hover}: %{{y:+.2f}}%<extra></extra>",
                                    )
                                )
                                y_all_vals.extend(list(pct_ib.values))
                    except Exception:
                        pass
                if comp_selic_on:
                    s_sel_c, _ = buscar_historico_selic_bcb()
                    if not s_sel_c.empty:
                        sub_sc = s_sel_c[(s_sel_c.index >= serie.index[0].normalize()) & (s_sel_c.index < serie.index[-1].normalize())]
                        if not sub_sc.empty:
                            fator_ac = ((1.0 + (sub_sc / 100.0)).cumprod() - 1.0) * 100.0
                            fig.add_trace(
                                go.Scatter(
                                    x=fator_ac.index, y=fator_ac.values, mode="lines",
                                    name=f"Tesouro Selic ({fator_ac.iloc[-1]:+.2f}%)",
                                    line=dict(color="#fbbf24", width=1.8, dash="dot"),
                                    hovertemplate=f"<b>Selic</b><br>{fmt_hover}: %{{y:+.2f}}%<extra></extra>",
                                )
                            )
                            y_all_vals.extend(list(fator_ac.values))
                cores_cmp = ["#a78bfa", "#38bdf8", "#f472b6", "#fb923c"]
                for idx_c, tk_c in enumerate(comp_tks[:4]):
                    s_cmp = buscar_serie_investidor10_chart(tk_c, periodo, ajustada) if (not usar_custom_range and periodo != "1 D") else pd.Series(dtype=float)
                    if s_cmp.empty:
                        s_cmp = buscar_historico_preco(tk_c, periodo if not usar_custom_range else "15 A", ajustada)
                        if usar_custom_range and not s_cmp.empty:
                            s_cmp = s_cmp[(s_cmp.index.date >= dt_custom_ini) & (s_cmp.index.date <= dt_custom_fim)]
                    if not s_cmp.empty and float(s_cmp.iloc[0]) > 0:
                        pct_c = ((s_cmp / float(s_cmp.iloc[0])) - 1.0) * 100.0
                        fig.add_trace(
                            go.Scatter(
                                x=pct_c.index, y=pct_c.values, mode="lines",
                                name=f"{tk_c} ({pct_c.iloc[-1]:+.2f}%)",
                                line=dict(color=cores_cmp[idx_c % len(cores_cmp)], width=1.8),
                                hovertemplate=f"<b>{tk_c}</b><br>{fmt_hover}: %{{y:+.2f}}%<extra></extra>",
                            )
                        )
                        y_all_vals.extend(list(pct_c.values))
                y_min, y_max = min(y_all_vals), max(y_all_vals)
            elif eh_candles:
                x_ohlcv = list(range(len(df_ohlcv)))
                dt_fmt_c = "%d/%m/%Y %H:%M" if (not usar_custom_range and periodo in ("1 D", "7 D")) else "%d/%m/%Y"
                dt_lbls_c = [dt.strftime(dt_fmt_c) for dt in df_ohlcv.index]
                fig.add_trace(
                    go.Candlestick(
                        x=x_ohlcv,
                        open=df_ohlcv["Open"], high=df_ohlcv["High"],
                        low=df_ohlcv["Low"], close=df_ohlcv["Close"],
                        text=dt_lbls_c,
                        name=ticker,
                        increasing_line_color="#22c55e", decreasing_line_color="#dc2626",
                        increasing_fillcolor="#22c55e", decreasing_fillcolor="#dc2626",
                    )
                )
                if "Volume" in df_ohlcv.columns and df_ohlcv["Volume"].sum() > 0:
                    cores_vol = [
                        "rgba(34,197,94,0.35)" if float(c) >= float(o) else "rgba(220,38,38,0.35)"
                        for o, c in zip(df_ohlcv["Open"], df_ohlcv["Close"])
                    ]
                    fig.add_trace(
                        go.Bar(
                            x=x_ohlcv, y=df_ohlcv["Volume"], name="Volume",
                            marker_color=cores_vol, yaxis="y2",
                            customdata=[[lbl] for lbl in dt_lbls_c],
                            hovertemplate="%{customdata[0]}<br>Vol: %{y:,.0f}<extra></extra>",
                        )
                    )
                y_min = float(df_ohlcv["Low"].min())
                y_max = float(df_ohlcv["High"].max())
            else:
                x_idx = list(range(len(serie)))
                dt_fmt_s = "%d/%m/%Y %H:%M" if (not usar_custom_range and periodo in ("1 D", "7 D")) else "%d/%m/%Y"
                dt_lbls_s = [dt.strftime(dt_fmt_s) for dt in serie.index]
                ts_ms_s = [int(dt.timestamp() * 1000) for dt in serie.index]
                pct_hover = [((float(v) / p_ini) - 1.0) * 100.0 if p_ini > 0 else 0.0 for v in serie.values]
                custom_s = [[lbl, pct, ts_m] for lbl, pct, ts_m in zip(dt_lbls_s, pct_hover, ts_ms_s)]
                fig.add_trace(
                    go.Scatter(
                        x=x_idx, y=serie.values, mode="lines", name=ticker,
                        customdata=custom_s,
                        line=dict(color=cor, width=2.1), fill="tozeroy", fillcolor=fill_cor,
                        hovertemplate=f"%{{customdata[0]}}<br><b>{simb_moeda} %{{y:,.2f}}</b> (%{{customdata[1]:+.2f}}%)<extra></extra>",
                    )
                )
                fig.add_trace(
                    go.Scatter(
                        x=[x_idx[-1]], y=[p_fim], mode="markers",
                        marker=dict(color=cor, size=8, line=dict(color="#ffffff", width=2)), hoverinfo="skip", showlegend=False,
                    )
                )
                y_min, y_max = float(serie.min()), float(serie.max())

            if not modo_comparar and st.session_state[k_marcos]:
                pos_max = int(serie.values.argmax())
                pos_min = int(serie.values.argmin())
                v_max_m = float(serie.iloc[pos_max])
                v_min_m = float(serie.iloc[pos_min])
                fig.add_trace(
                    go.Scatter(
                        x=[pos_max, pos_min], y=[v_max_m, v_min_m],
                        mode="markers+text", text=[f"Máx {simb_moeda} {fmt_num(v_max_m)}", f"Mín {simb_moeda} {fmt_num(v_min_m)}"],
                        textposition=["top center", "bottom center"],
                        marker=dict(color=["#22c55e", "#f59e0b"], size=8, symbol="circle"),
                        textfont=dict(size=10.5), showlegend=False, hoverinfo="skip",
                    )
                )
                if st.session_state.get("usuario_email") and st.session_state.get("lancamentos"):
                    pos_m_usr = consolidar_carteira_por_ativo(st.session_state["lancamentos"])
                    if ticker in pos_m_usr and pos_m_usr[ticker]["pm"] > 0 and moeda_graf == "Real":
                        pm_u = float(pos_m_usr[ticker]["pm"])
                        fig.add_hline(y=pm_u, line_dash="dot", line_color="#60a5fa", line_width=1.4, annotation_text=f"Seu PM: R$ {fmt_num(pm_u)}", annotation_position="top left")

            if not modo_comparar and st.session_state[k_provs] and moeda_graf == "Real":
                divs_p = buscar_dividendos_ativo(ticker)
                if not divs_p.empty:
                    divs_win = divs_p[(divs_p.index >= serie.index[0]) & (divs_p.index <= serie.index[-1])]
                    if not divs_win.empty:
                        xs_d, ys_d, txts_d = [], [], []
                        for dt_d, vl_d in divs_win.items():
                            idx_near = int(serie.index.get_indexer([dt_d], method="nearest")[0])
                            xs_d.append(idx_near)
                            ys_d.append(float(serie.iloc[idx_near]))
                            txts_d.append(f"💰 Provento: R$ {fmt_num(float(vl_d))} ({dt_d.strftime('%d/%m/%Y')})")
                        fig.add_trace(
                            go.Scatter(
                                x=xs_d, y=ys_d, mode="markers", name="Proventos",
                                marker=dict(color="#fbbf24", size=9, symbol="diamond", line=dict(color="#ffffff", width=1)),
                                text=txts_d, hovertemplate="%{text}<extra></extra>", showlegend=False,
                            )
                        )

            margem_y = (y_max - y_min) * 0.06 if y_max > y_min else max(0.5, abs(y_max) * 0.05)
            if not modo_comparar and not eh_candles and y_min > 0:
                if not usar_custom_range and periodo == "1 D":
                    span_1d = y_max - y_min
                    pad_1d = (span_1d * 0.10) if span_1d > 0 else max(0.02, y_max * 0.005)
                    y_rng_lo = max(0.0, round(y_min - pad_1d, 2))
                    y_rng_hi = round(y_max + pad_1d, 2)
                    if y_rng_hi <= y_rng_lo:
                        y_rng_hi = round(y_rng_lo + 0.04, 2)
                else:
                    y_rng_lo = max(0.0, round(y_min * 0.98, 2))
                    y_rng_hi = round(y_max * 1.02, 2)
            else:
                y_rng_lo = y_min - (margem_y * (2.4 if eh_candles else 0.7))
                if not modo_comparar:
                    y_rng_lo = max(0.0, y_rng_lo)
                y_rng_hi = y_max + (margem_y * 0.7)

            yaxis_cfg = dict(
                side="left",
                showgrid=True,
                gridcolor="rgba(255,255,255,0.09)",
                gridwidth=1,
                zeroline=modo_comparar,
                zerolinecolor="rgba(148,163,184,0.35)",
                tickprefix="" if modo_comparar else f"{simb_moeda} ",
                ticksuffix="%" if modo_comparar else "",
                tickformat=",.2f",
                tickfont=dict(size=11),
                range=[y_rng_lo, y_rng_hi],
                showspikes=True,
                spikemode="across",
                spikesnap="cursor",
                spikethickness=1,
                spikecolor="rgba(148,163,184,0.55)",
                spikedash="dash",
            )
            if not modo_comparar and not eh_candles:
                if not usar_custom_range and periodo == "1 D" and y_rng_hi > y_rng_lo:
                    ticks_y = sorted({round(y_rng_lo + i * (y_rng_hi - y_rng_lo) / 6.0, 2) for i in range(7)})
                else:
                    ticks_y = _calc_ticks_y_i10(y_rng_lo, y_rng_hi)
                yaxis_cfg["tickmode"] = "array"
                yaxis_cfg["tickvals"] = ticks_y
                yaxis_cfg["ticktext"] = [f"{simb_moeda} {fmt_num(tv)}" for tv in ticks_y]

            annots = []
            if not modo_comparar:
                annots.append(
                    dict(
                        xref="paper", x=1.006, y=p_fim, xanchor="left", yanchor="middle",
                        text=f"<b>{fmt_num(p_fim)}</b>", showarrow=False,
                        font=dict(color="white", size=11.5), bgcolor=cor, borderpad=4,
                    )
                )

            tickfmt_x = "%H:%M" if (not usar_custom_range and periodo == "1 D") else ("%d/%m %H:%M" if (not usar_custom_range and periodo == "7 D") else "%d/%m/%y")
            xaxis_cfg = dict(
                showgrid=False,
                zeroline=False,
                showline=True,
                linecolor="rgba(148,163,184,0.35)",
                linewidth=1,
                ticks="outside",
                ticklen=4,
                tickcolor="rgba(148,163,184,0.35)",
                tickfont=dict(size=11),
                tickformat=tickfmt_x,
                nticks=12,
                range=[serie.index[0], serie.index[-1]],
                rangeslider=dict(visible=False),
                showspikes=True,
                spikemode="across",
                spikesnap="cursor",
                spikethickness=1,
                spikecolor="rgba(148,163,184,0.55)",
                spikedash="dash",
            )
            if not modo_comparar:
                idx_ref_x = df_ohlcv.index if eh_candles else serie.index
                n_pts_x = len(idx_ref_x)
                xaxis_cfg["range"] = [-0.25, max(0.25, n_pts_x - 1 + 0.25)]
                xaxis_cfg.pop("tickformat", None)
                if not usar_custom_range and periodo == "1 D":
                    idxs_x = sorted({round(i * (n_pts_x - 1) / min(10, max(1, n_pts_x - 1))) for i in range(min(11, n_pts_x))})
                    if len(idxs_x) >= 3 and (idxs_x[-1] - idxs_x[-2]) < max(2, n_pts_x // 18):
                        idxs_x.pop(-2)
                    xaxis_cfg["tickmode"] = "array"
                    xaxis_cfg["tickvals"] = idxs_x
                    xaxis_cfg["ticktext"] = [idx_ref_x[i].strftime("%H:%M") for i in idxs_x]
                elif not usar_custom_range and periodo == "7 D":
                    dias_dist = sorted({dt.date() for dt in idx_ref_x})
                    if len(dias_dist) >= 2 and n_pts_x >= 12:
                        idxs_x = []
                        vistos_d = set()
                        for pos_i, dt_i in enumerate(idx_ref_x):
                            d_i = dt_i.date()
                            if d_i not in vistos_d:
                                vistos_d.add(d_i)
                                idxs_x.append(pos_i)
                        xaxis_cfg["tickmode"] = "array"
                        xaxis_cfg["tickvals"] = idxs_x
                        xaxis_cfg["ticktext"] = [idx_ref_x[i].strftime("%d/%m") for i in idxs_x]
                    else:
                        idxs_x = list(range(n_pts_x))
                        xaxis_cfg["tickmode"] = "array"
                        xaxis_cfg["tickvals"] = idxs_x
                        xaxis_cfg["ticktext"] = [idx_ref_x[i].strftime("%d/%m") for i in idxs_x]
                elif n_pts_x >= 2:
                    n_ticks_alvo = min(11, n_pts_x)
                    idxs_x = sorted({round(i * (n_pts_x - 1) / max(1, n_ticks_alvo - 1)) for i in range(n_ticks_alvo)})
                    if len(idxs_x) >= 3 and (idxs_x[-1] - idxs_x[-2]) < max(2, n_pts_x // 22):
                        idxs_x.pop(-2)
                    xaxis_cfg["tickmode"] = "array"
                    xaxis_cfg["tickvals"] = idxs_x
                    xaxis_cfg["ticktext"] = [idx_ref_x[i].strftime("%d/%m/%y") for i in idxs_x]

            layout_kw = dict(
                height=370 if eh_candles else 345,
                margin=dict(l=76, r=66, t=24 if modo_comparar else 14, b=42),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                separators=",.",
                showlegend=modo_comparar,
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
                hovermode="x unified",
                dragmode="pan",
                xaxis=xaxis_cfg,
                yaxis=yaxis_cfg,
                annotations=annots,
            )
            if eh_candles and "Volume" in df_ohlcv.columns and df_ohlcv["Volume"].sum() > 0:
                v_max = float(df_ohlcv["Volume"].max())
                layout_kw["yaxis2"] = dict(
                    overlaying="y", side="right", showgrid=False, showticklabels=False,
                    range=[0, v_max * 5.0 if v_max > 0 else 1],
                )
            fig.update_layout(**layout_kw)
            with chart_box:
                st.plotly_chart(
                    fig,
                    use_container_width=True,
                    config={"scrollZoom": True, "displaylogo": False, "modeBarButtonsToRemove": ["zoom2d", "zoomIn2d", "zoomOut2d", "lasso2d", "select2d"]},
                    key=f"{key_prefix}_plot_{ticker}",
                )
                fonte_graf_lbl = (
                    f"🟢 Fonte dos pontos: {diag_i10_graf or 'Investidor10'} · {len(serie)} pts · 1º {serie.index[0].strftime('%d/%m/%y %H:%M')} = {fmt_num(float(serie.iloc[0]))} · base da variação = {fmt_num(p_ref_var)}"
                    if usou_i10_graf
                    else (
                        f"🟡 Fonte dos pontos: Yahoo Finance (Investidor10: {diag_i10_graf})"
                        if diag_i10_graf
                        else "🟡 Fonte dos pontos: Yahoo Finance"
                    )
                )
                st.caption(f"💡 DEXTools: Segure **Shift + Botão Esquerdo e arraste** (ou clique em **📏 Medir**) para medir a variação (%) · Role o mouse para zoom · Arraste para mover. · {fonte_graf_lbl}")

            if eh_candles and not df_ohlcv.empty and "High" in df_ohlcv.columns and "Low" in df_ohlcv.columns:
                s_hi_k = df_ohlcv["High"].dropna()
                s_lo_k = df_ohlcv["Low"].dropna()
                v_max_kpi = float(s_hi_k.max())
                dt_max_kpi = s_hi_k.idxmax()
                v_min_kpi = float(s_lo_k.min())
                dt_min_kpi = s_lo_k.idxmin()
            else:
                v_max_kpi = float(serie.max())
                dt_max_kpi = serie.idxmax()
                v_min_kpi = float(serie.min())
                dt_min_kpi = serie.idxmin()
            fmt_dt_kpi = "%d/%m/%Y %H:%M" if (not usar_custom_range and periodo in ("1 D", "7 D")) else "%d/%m/%Y"
            dt_max_str = dt_max_kpi.strftime(fmt_dt_kpi)
            dt_min_str = dt_min_kpi.strftime(fmt_dt_kpi)
            seta_kpi = "↑" if var_pct >= 0 else "↓"
            cor_var_kpi = "#4ade80" if var_pct >= 0 else "#f87171"

            st.markdown(
                "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:0;'>"
                f"<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.09); border-left:3px solid {cor}; border-radius:10px; padding:12px 14px;'>"
                "<div style='display:flex; align-items:center; gap:8px; font-size:12px; opacity:0.78;'><span>📈</span><span>Preço Atual</span></div>"
                f"<div style='font-size:21px; font-weight:800; color:#f8fafc; margin:6px 0 6px 0; line-height:1.15;'>{simb_moeda} {fmt_num(p_fim)}</div>"
                f"<div><span style='display:inline-block; padding:2px 9px; border-radius:999px; font-size:11.5px; font-weight:700; background:{pill_bg}; color:{cor_var_kpi}; border:1px solid {pill_bd};'>{sinal}{fmt_num(var_pct)}% ({lbl_per_exib})</span></div>"
                "</div>"
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.09); border-left:3px solid #3b82f6; border-radius:10px; padding:12px 14px;'>"
                f"<div style='display:flex; align-items:center; gap:8px; font-size:12px; opacity:0.78;'><span>↘️</span><span>Máxima {html.escape(span_kpi_lbl)}</span></div>"
                f"<div style='font-size:21px; font-weight:800; color:#f8fafc; margin:6px 0 4px 0; line-height:1.15;'>{simb_moeda} {fmt_num(v_max_kpi)}</div>"
                f"<div style='font-size:12px; opacity:0.68;'>({dt_max_str})</div>"
                "</div>"
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.09); border-left:3px solid #22c55e; border-radius:10px; padding:12px 14px;'>"
                f"<div style='display:flex; align-items:center; gap:8px; font-size:12px; opacity:0.78;'><span>↗️</span><span>Mínima {html.escape(span_kpi_lbl)}</span></div>"
                f"<div style='font-size:21px; font-weight:800; color:#f8fafc; margin:6px 0 4px 0; line-height:1.15;'>{simb_moeda} {fmt_num(v_min_kpi)}</div>"
                f"<div style='font-size:12px; opacity:0.68;'>({dt_min_str})</div>"
                "</div>"
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.09); border-left:3px solid #a855f7; border-radius:10px; padding:12px 14px;'>"
                "<div style='display:flex; align-items:center; gap:8px; font-size:12px; opacity:0.78;'><span>📊</span><span>Variação no Período</span></div>"
                "<div style='display:flex; align-items:center; gap:8px; margin-top:8px;'>"
                f"<span style='font-size:22px; font-weight:800; color:{cor_var_kpi}; line-height:1.1;'>{sinal}{fmt_num(var_pct)}%</span>"
                f"<span style='display:inline-flex; align-items:center; justify-content:center; width:22px; height:22px; border-radius:50%; background:{pill_bg}; color:{cor_var_kpi}; font-size:12px; font-weight:800;'>{seta_kpi}</span>"
                "</div>"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )

        st.markdown("<div style='margin:16px 0 12px 0; border-top:1px solid rgba(128,128,128,0.22);'></div>", unsafe_allow_html=True)
        s1, s2 = st.columns(2, gap="small", vertical_alignment="bottom")
        with s1:
            valor_inv = st.number_input("Se você tivesse investido (R$):", min_value=10.0, value=1000.0, step=100.0, key=f"{key_prefix}_val_{ticker}")
        with s2:
            janela_sim = st.selectbox("Há:", ["1 mês", "6 meses", "1 ano", "5 anos", "10 anos", "15 anos"], index=2, key=f"{key_prefix}_jan_{ticker}")

        mapa_jan_per = {
            "1 mês": "30 D", "6 meses": "6 M", "1 ano": "1 A",
            "5 anos": "5 A", "10 anos": "10 A", "15 anos": "15 A",
        }
        per_sim_key = mapa_jan_per[janela_sim]
        reusa_adj = (not usar_custom_range) and (moeda_graf == "Real") and (per_sim_key == periodo)

        with ThreadPoolExecutor(max_workers=4) as ex_sim:
            f_selic = ex_sim.submit(buscar_historico_selic_bcb)
            f_divs = ex_sim.submit(buscar_dividendos_ativo, ticker)
            if reusa_adj and ajustada and not serie.empty:
                serie_sim = serie
                f_sim_adj_i10, f_sim_adj_yh = None, None
            elif reusa_adj and (not ajustada) and not serie_alt.empty:
                serie_sim = serie_alt
                f_sim_adj_i10, f_sim_adj_yh = None, None
            else:
                f_sim_adj_i10 = ex_sim.submit(buscar_serie_investidor10_chart, ticker, per_sim_key, True, cot_ref_live)
                f_sim_adj_yh = ex_sim.submit(buscar_historico_preco, ticker, per_sim_key, True, cot_ref_live)
                serie_sim = pd.Series(dtype=float)

            if reusa_adj and (not ajustada) and not serie.empty:
                serie_sim_simples = serie
                f_sim_smp_i10, f_sim_smp_yh = None, None
            elif reusa_adj and ajustada and not serie_alt.empty:
                serie_sim_simples = serie_alt
                f_sim_smp_i10, f_sim_smp_yh = None, None
            else:
                f_sim_smp_i10 = ex_sim.submit(buscar_serie_investidor10_chart, ticker, per_sim_key, False, cot_ref_live)
                f_sim_smp_yh = ex_sim.submit(buscar_historico_preco, ticker, per_sim_key, False, cot_ref_live)
                serie_sim_simples = pd.Series(dtype=float)

            serie_selic_bcb, _ = f_selic.result()
            divs_sim_s = f_divs.result()
            if serie_sim.empty:
                if f_sim_adj_i10 is not None:
                    serie_sim = f_sim_adj_i10.result()
                if serie_sim.empty and f_sim_adj_yh is not None:
                    serie_sim = f_sim_adj_yh.result()
            if serie_sim_simples.empty:
                if f_sim_smp_i10 is not None:
                    serie_sim_simples = f_sim_smp_i10.result()
                if serie_sim_simples.empty and f_sim_smp_yh is not None:
                    serie_sim_simples = f_sim_smp_yh.result()

        if serie_sim.empty:
            serie_max_fb = buscar_serie_max_ajustada(ticker)
            if not serie_max_fb.empty:
                deltas = {
                    "1 mês": pd.DateOffset(months=1), "6 meses": pd.DateOffset(months=6),
                    "1 ano": pd.DateOffset(years=1), "5 anos": pd.DateOffset(years=5),
                    "10 anos": pd.DateOffset(years=10), "15 anos": pd.DateOffset(years=15),
                }
                ref_fb = max(serie_max_fb.index.max().normalize(), pd.Timestamp(datetime.now(BRT).date()))
                serie_sim = serie_max_fb[serie_max_fb.index.normalize() >= (ref_fb - deltas[janela_sim])]

        if not serie_sim.empty:
            dt_base_ts = serie_sim.index[0].normalize()
            dt_fim_ts = serie_sim.index[-1].normalize()
            dias_corridos_sim = max(1, int((dt_fim_ts - dt_base_ts).days))
            data_efetiva = dt_base_ts.strftime("%d/%m/%Y")
            data_final_str = dt_fim_ts.strftime("%d/%m/%Y")

            p_base = float(serie_sim.iloc[0])
            p_hoje = float(serie_sim.iloc[-1])
            valor_acao_bruto = valor_inv * (p_hoje / p_base) if p_base > 0 else valor_inv
            ganho_acao = valor_acao_bruto - valor_inv
            if ganho_acao > 0.0 and valor_acao_bruto > 20_000.0:
                ir_acao = ganho_acao * 0.15
                valor_acao_liq = valor_acao_bruto - ir_acao
                ir_acao_sub = "15% sobre o ganho (venda &gt; R$ 20k/mês) · com reinvestimento"
                ir_acao_badge = f"-R$ {fmt_num(ir_acao)}"
                ir_acao_badge_css = "background:rgba(239,68,68,0.18); color:#f87171; border:1px solid rgba(239,68,68,0.40);"
            elif ganho_acao > 0.0:
                ir_acao = 0.0
                valor_acao_liq = valor_acao_bruto
                ir_acao_sub = "Isento — venda ≤ R$ 20k/mês com reinvestimento"
                ir_acao_badge = "Isento"
                ir_acao_badge_css = "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.40);"
            else:
                ir_acao = 0.0
                valor_acao_liq = valor_acao_bruto
                ir_acao_sub = "Isento — sem lucro tributável com reinvestimento"
                ir_acao_badge = "Isento"
                ir_acao_badge_css = "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.40);"

            ret_acao_pct = ((valor_acao_liq / valor_inv) - 1.0) * 100.0 if valor_inv > 0 else 0.0
            s_acao_liq = f"{'+' if ret_acao_pct >= 0 else ''}{fmt_num(ret_acao_pct, 2)}%"
            diff_acao_liq = valor_acao_liq - valor_inv
            s_diff_acao_rs = f"({'+' if diff_acao_liq >= 0 else '-'}R$ {fmt_num(abs(diff_acao_liq))})"
            cor_acao_val = "#4ade80" if ret_acao_pct >= 0 else "#f87171"

            if not serie_sim_simples.empty:
                sub_ss = serie_sim_simples[serie_sim_simples.index.normalize() >= dt_base_ts]
                if not sub_ss.empty:
                    serie_sim_simples = sub_ss
            divs_win_sim = (
                divs_sim_s[(divs_sim_s.index.normalize() > dt_base_ts) & (divs_sim_s.index.normalize() <= dt_fim_ts)]
                if not divs_sim_s.empty else pd.Series(dtype=float)
            )

            tem_sem_reinv = False
            valor_sem_reinv_liq = None
            s_sem_reinv = "—"
            sem_reinv_top_rs = ""
            cor_sem_reinv = "#94a3b8"
            valor_so_acao = None
            s_so_acao = "—"
            cor_so_acao = "#94a3b8"
            divs_caixa_sim = 0.0
            if not serie_sim_simples.empty and float(serie_sim_simples.iloc[0]) > 0:
                tem_sem_reinv = True
                p_base_s = float(serie_sim_simples.iloc[0])
                p_hoje_s = float(serie_sim_simples.iloc[-1])
                qtd_acoes_sim = valor_inv / p_base_s
                valor_so_acao = qtd_acoes_sim * p_hoje_s
                ret_so_acao_pct = ((valor_so_acao / valor_inv) - 1.0) * 100.0 if valor_inv > 0 else 0.0
                divs_caixa_sim = qtd_acoes_sim * float(divs_win_sim.sum()) if not divs_win_sim.empty else 0.0
                valor_sem_reinv_bruto = valor_so_acao + divs_caixa_sim
                ganho_so_acao = valor_so_acao - valor_inv
                if ganho_so_acao > 0.0 and valor_so_acao > 20_000.0:
                    valor_sem_reinv_liq = valor_sem_reinv_bruto - (ganho_so_acao * 0.15)
                else:
                    valor_sem_reinv_liq = valor_sem_reinv_bruto
                ret_sem_reinv_pct = ((valor_sem_reinv_liq / valor_inv) - 1.0) * 100.0 if valor_inv > 0 else 0.0
                diff_sem_reinv_liq = valor_sem_reinv_liq - valor_inv
                s_so_acao = f"{'+' if ret_so_acao_pct >= 0 else ''}{fmt_num(ret_so_acao_pct, 2)}%"
                s_sem_reinv = f"{'+' if ret_sem_reinv_pct >= 0 else ''}{fmt_num(ret_sem_reinv_pct, 2)}%"
                sem_reinv_top_rs = f"({'+' if diff_sem_reinv_liq >= 0 else '-'}R$ {fmt_num(abs(diff_sem_reinv_liq))})"
                cor_sem_reinv = "#4ade80" if valor_sem_reinv_liq >= valor_inv else "#f87171"
                cor_so_acao = "#4ade80" if valor_so_acao >= valor_inv else "#f87171"

            valor_selic_bruto = calcular_selic_calculadora_cidadao(data_efetiva, data_final_str, valor_inv)
            if valor_selic_bruto is None and not serie_selic_bcb.empty:
                # Convenção oficial da Calculadora do Cidadão: data inicial inclusive, data final exclusive
                sub_selic = serie_selic_bcb[(serie_selic_bcb.index >= dt_base_ts) & (serie_selic_bcb.index < dt_fim_ts)]
                fator_selic = float((1.0 + (sub_selic / 100.0)).prod()) if not sub_selic.empty else 1.0
                valor_selic_bruto = valor_inv * fator_selic

            card_win_style = (
                "background:linear-gradient(145deg, rgba(16,185,129,0.16) 0%, rgba(10,29,21,0.96) 100%); "
                "border:1px solid rgba(34,197,94,0.48); border-radius:12px; padding:16px 18px; "
                "display:flex; flex-direction:column; justify-content:space-between; gap:12px; height:100%; box-sizing:border-box;"
            )
            card_lose_style = (
                "background:linear-gradient(145deg, rgba(239,68,68,0.14) 0%, rgba(30,12,15,0.96) 100%); "
                "border:1px solid rgba(239,68,68,0.46); border-radius:12px; padding:16px 18px; "
                "display:flex; flex-direction:column; justify-content:space-between; gap:12px; height:100%; box-sizing:border-box;"
            )
            card_neutral_style = (
                "background:rgba(128,128,128,0.10); border:1px solid rgba(128,128,128,0.28); border-radius:12px; padding:16px 18px; "
                "display:flex; flex-direction:column; justify-content:space-between; gap:12px; height:100%; box-sizing:border-box;"
            )
            sub_box_style = "background:rgba(0,0,0,0.24); border:1px solid rgba(255,255,255,0.09); border-radius:8px; padding:10px 12px;"

            acao_venceu = False
            selic_venceu = False
            vantagem_acao_html = ""
            vantagem_selic_html = ""

            if valor_selic_bruto is not None:
                ganho_selic_bruto = max(0.0, valor_selic_bruto - valor_inv)
                iof_selic, ir_selic, aliq_iof_selic, aliq_ir_selic, imp_selic = _calc_impostos_renda_fixa(ganho_selic_bruto, dias_corridos_sim)
                excedente_b3 = max(0.0, ((valor_inv + valor_selic_bruto) / 2.0) - 10_000.0)
                custodia_b3 = excedente_b3 * (((1.0 + 0.002) ** (dias_corridos_sim / 365.0)) - 1.0) if excedente_b3 > 0.0 else 0.0
                valor_selic_liq = max(0.0, valor_selic_bruto - imp_selic - custodia_b3)
                ret_selic_pct = ((valor_selic_liq / valor_inv) - 1.0) * 100.0 if valor_inv > 0 else 0.0
                ret_selic_bruto_pct = ((valor_selic_bruto / valor_inv) - 1.0) * 100.0 if valor_inv > 0 else 0.0
                s_selic_liq = f"{'+' if ret_selic_pct >= 0 else ''}{fmt_num(ret_selic_pct, 2)}%"
                diff_selic_liq = valor_selic_liq - valor_inv
                s_diff_selic_rs = f"({'+' if diff_selic_liq >= 0 else '-'}R$ {fmt_num(abs(diff_selic_liq))})"
                s_selic_bruto = f"{'+' if ret_selic_bruto_pct >= 0 else ''}{fmt_num(ret_selic_bruto_pct, 2)}%"
                cor_selic_val = "#4ade80" if ret_selic_pct >= 0 else "#f87171"
                cor_selic_bruto = "#4ade80" if ret_selic_bruto_pct >= 0 else "#f87171"

                diff_sim = valor_acao_liq - valor_selic_liq
                diff_pp = ret_acao_pct - ret_selic_pct
                acao_venceu = diff_sim >= 0.0
                selic_venceu = not acao_venceu

                if acao_venceu:
                    vantagem_acao_html = (
                        "<div style='background:rgba(16,185,129,0.18); border:1px solid rgba(52,211,153,0.45); border-radius:8px; padding:10px 12px;'>"
                        "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;'>"
                        f"<span style='font-size:11px; font-weight:700; letter-spacing:0.4px; color:#4ade80;'>🏆 VANTAGEM DE {html.escape(ticker)}</span>"
                        f"<span style='font-size:16px; font-weight:800; color:#4ade80;'>+ R$ {fmt_num(abs(diff_sim))}</span>"
                        "</div>"
                        f"<div style='font-size:12px; color:rgba(236,253,245,0.92); margin-top:4px; line-height:1.4;'>"
                        f"<strong>{html.escape(ticker)}</strong> entregou <strong>R$ {fmt_num(abs(diff_sim))}</strong> ({fmt_num(abs(diff_pp), 2)} p.p.) a mais que o Tesouro Selic (Calculadora do Cidadão) no período (já descontando impostos e custódia nos dois casos)."
                        "</div>"
                        "</div>"
                    )
                else:
                    vantagem_selic_html = (
                        "<div style='background:rgba(16,185,129,0.18); border:1px solid rgba(52,211,153,0.45); border-radius:8px; padding:10px 12px;'>"
                        "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;'>"
                        "<span style='font-size:11px; font-weight:700; letter-spacing:0.4px; color:#4ade80;'>🏆 VANTAGEM DO TESOURO SELIC</span>"
                        f"<span style='font-size:16px; font-weight:800; color:#4ade80;'>+ R$ {fmt_num(abs(diff_sim))}</span>"
                        "</div>"
                        f"<div style='font-size:12px; color:rgba(236,253,245,0.92); margin-top:4px; line-height:1.4;'>"
                        f"O <strong>Tesouro Selic (Calculadora do Cidadão)</strong> entregou <strong>R$ {fmt_num(abs(diff_sim))}</strong> ({fmt_num(abs(diff_pp), 2)} p.p.) a mais que {html.escape(ticker)} no período (já descontando impostos e custódia nos dois casos)."
                        "</div>"
                        "</div>"
                    )

                selic_badge_txt = "Rentabilidade positiva" if ret_selic_pct >= 0 else "Rentabilidade negativa"
                selic_badge_css = (
                    "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.42);"
                    if ret_selic_pct >= 0
                    else "background:rgba(239,68,68,0.18); color:#f87171; border:1px solid rgba(239,68,68,0.42);"
                )
                iof_selic_linha = (
                    f"<div style='font-size:11px; opacity:0.80; margin-top:2px;'>IOF ({fmt_num(aliq_iof_selic, 0)}%): R$ {fmt_num(iof_selic)}</div>"
                    if iof_selic > 0.0
                    else ""
                )
                if custodia_b3 > 0.0:
                    custodia_val_html = f"<div style='font-size:14.5px; font-weight:700; color:#f87171; margin-top:4px;'>R$ {fmt_num(custodia_b3)}</div>"
                    custodia_sub_html = "<div style='font-size:11px; opacity:0.74; margin-top:2px;'>0,20% a.a. sobre excedente &gt; R$ 10 mil</div>"
                else:
                    custodia_val_html = "<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>Isento <span style='color:#4ade80;'>✓</span></div>"
                    custodia_sub_html = "<div style='font-size:11px; opacity:0.74; margin-top:2px;'>Aplicação até R$ 10 mil</div>"

                selic_card_style = card_win_style if selic_venceu else card_lose_style
                card_selic_html = (
                    f"<div style='{selic_card_style}'>"
                    "<div>"
                    "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; padding-bottom:10px; border-bottom:1px solid rgba(255,255,255,0.10);'>"
                    "<div style='display:flex; align-items:center; gap:10px;'>"
                    "<div style='width:32px; height:32px; border-radius:8px; background:rgba(245,158,11,0.16); border:1px solid rgba(245,158,11,0.35); display:flex; align-items:center; justify-content:center; font-size:16px;'>🏛️</div>"
                    "<div>"
                    "<div style='font-size:14.5px; font-weight:700; color:#f8fafc; line-height:1.15;'>Tesouro Selic</div>"
                    f"<div style='font-size:11.5px; opacity:0.72; margin-top:2px;'>{data_efetiva} — {data_final_str}</div>"
                    "</div>"
                    "</div>"
                    f"<span style='padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; {selic_badge_css}'>{selic_badge_txt}</span>"
                    "</div>"
                    "<div style='padding:12px 0; border-bottom:1px solid rgba(255,255,255,0.10);'>"
                    "<div style='font-size:10.5px; font-weight:700; letter-spacing:0.4px; opacity:0.74;'>VALOR FINAL LÍQUIDO</div>"
                    "<div style='display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; margin:4px 0 2px 0;'>"
                    f"<span style='font-size:24px; font-weight:800; color:{cor_selic_val}; line-height:1.1;'>R$ {fmt_num(valor_selic_liq)}</span>"
                    f"<span style='font-size:14px; font-weight:700; color:{cor_selic_val}; white-space:nowrap;'>{s_selic_liq} {s_diff_selic_rs}</span>"
                    "</div>"
                    "<div style='font-size:11.5px; opacity:0.74;'>Rentabilidade após impostos e custos (Calculadora do Cidadão)</div>"
                    "</div>"
                    "<div style='padding-top:12px;'>"
                    "<div style='font-size:12.5px; font-weight:700; margin-bottom:8px; color:#f8fafc;'>Detalhamento do rendimento</div>"
                    f"<div style='{sub_box_style} margin-bottom:8px;'>"
                    "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px;'>"
                    "<span style='font-size:12px; opacity:0.78;'>Valor bruto</span>"
                    f"<strong style='font-size:14px; color:#f8fafc;'>R$ {fmt_num(valor_selic_bruto)}</strong>"
                    "</div>"
                    "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:6px;'>"
                    "<span style='font-size:12px; opacity:0.78;'>Rentabilidade bruta</span>"
                    f"<strong style='font-size:13.5px; color:{cor_selic_bruto};'>{s_selic_bruto}</strong>"
                    "</div>"
                    "</div>"
                    "<div style='display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px;'>"
                    f"<div style='{sub_box_style}'>"
                    f"<div style='font-size:11.5px; opacity:0.78;'>Imposto de renda ({fmt_num(aliq_ir_selic, 1)}%)</div>"
                    f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>R$ {fmt_num(ir_selic)}</div>"
                    f"{iof_selic_linha}"
                    "</div>"
                    f"<div style='{sub_box_style}'>"
                    "<div style='font-size:11.5px; opacity:0.78;'>Custódia B3</div>"
                    f"{custodia_val_html}"
                    f"{custodia_sub_html}"
                    "</div>"
                    "</div>"
                    "</div>"
                    "</div>"
                    f"{vantagem_selic_html}"
                    "</div>"
                )
            else:
                card_selic_html = (
                    f"<div style='{card_neutral_style} justify-content:center; align-items:center; text-align:center;'>"
                    "<div style='font-size:13px; font-weight:700;'>🏛️ Tesouro Selic</div>"
                    "<div style='font-size:13px; opacity:0.75;'>Indisponível no momento</div>"
                    "<div style='font-size:11.5px; opacity:0.7;'>API do Banco Central temporariamente indisponível.</div>"
                    "</div>"
                )

            acao_badge_txt = "Rentabilidade positiva" if ret_acao_pct >= 0 else "Rentabilidade negativa"
            acao_badge_css = (
                "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.42);"
                if ret_acao_pct >= 0
                else "background:rgba(239,68,68,0.18); color:#f87171; border:1px solid rgba(239,68,68,0.42);"
            )
            sem_reinv_top_val = f"R$ {fmt_num(valor_sem_reinv_liq)}" if tem_sem_reinv else "—"
            sem_reinv_top_pct = s_sem_reinv if tem_sem_reinv else ""
            so_acao_box_val = f"R$ {fmt_num(valor_so_acao)}" if tem_sem_reinv else "—"
            divs_cx_box_val = f"R$ {fmt_num(divs_caixa_sim)}" if tem_sem_reinv else "—"

            acao_card_style = card_win_style if acao_venceu else (card_lose_style if selic_venceu else card_neutral_style)
            card_acao_html = (
                f"<div style='{acao_card_style}'>"
                "<div>"
                "<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; padding-bottom:10px; border-bottom:1px solid rgba(255,255,255,0.10);'>"
                "<div style='display:flex; align-items:center; gap:10px;'>"
                f"{html_logo_ativo(ticker, logo_fb_rx, size=32, radius=8)}"
                "<div>"
                f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; line-height:1.15;'>{html.escape(ticker)}</div>"
                f"<div style='font-size:11.5px; opacity:0.72; margin-top:2px;'>{data_efetiva} — {data_final_str}</div>"
                "</div>"
                "</div>"
                f"<span style='padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; {acao_badge_css}'>{acao_badge_txt}</span>"
                "</div>"
                "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(185px,1fr)); gap:12px; padding:12px 0; border-bottom:1px solid rgba(255,255,255,0.10);'>"
                "<div>"
                "<div style='font-size:10.5px; font-weight:700; letter-spacing:0.4px; opacity:0.74;'>VALOR FINAL DO INVESTIMENTO COM REINVESTIMENTO</div>"
                "<div style='display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; margin:4px 0 2px 0;'>"
                f"<span style='font-size:24px; font-weight:800; color:{cor_acao_val}; line-height:1.1;'>R$ {fmt_num(valor_acao_liq)}</span>"
                f"<span style='font-size:14px; font-weight:700; color:{cor_acao_val}; white-space:nowrap;'>{s_acao_liq} {s_diff_acao_rs}</span>"
                "</div>"
                "<div style='font-size:11.5px; opacity:0.74;'>Com reinvestimento dos dividendos · Rentabilidade líquida</div>"
                "</div>"
                "<div>"
                "<div style='font-size:10.5px; font-weight:700; letter-spacing:0.4px; opacity:0.74;'>VALOR FINAL DO INVESTIMENTO SEM REINVESTIMENTO</div>"
                "<div style='display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; margin:4px 0 2px 0;'>"
                f"<span style='font-size:24px; font-weight:800; color:{cor_sem_reinv}; line-height:1.1;'>{sem_reinv_top_val}</span>"
                f"<span style='font-size:14px; font-weight:700; color:{cor_sem_reinv}; white-space:nowrap;'>{sem_reinv_top_pct}{(' ' + sem_reinv_top_rs) if sem_reinv_top_rs else ''}</span>"
                "</div>"
                "<div style='font-size:11.5px; opacity:0.74;'>Sem reinvestimento dos dividendos</div>"
                "</div>"
                "</div>"
                "<div style='padding-top:12px;'>"
                "<div style='font-size:12.5px; font-weight:700; margin-bottom:8px; color:#f8fafc;'>Detalhamento do desempenho</div>"
                "<div style='display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px;'>"
                f"<div style='{sub_box_style}'>"
                "<div style='font-size:11.5px; opacity:0.78;'>Com reinvestimento</div>"
                f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>R$ {fmt_num(valor_acao_liq)}</div>"
                f"<div style='font-size:11.5px; font-weight:600; color:{cor_acao_val}; margin-top:2px;'>{s_acao_liq}</div>"
                "</div>"
                f"<div style='{sub_box_style}'>"
                "<div style='font-size:11.5px; opacity:0.78;'>Sem reinvestimento</div>"
                f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>{sem_reinv_top_val}</div>"
                f"<div style='font-size:11.5px; font-weight:600; color:{cor_sem_reinv}; margin-top:2px;'>{s_sem_reinv}</div>"
                "</div>"
                f"<div style='{sub_box_style}'>"
                "<div style='font-size:11.5px; opacity:0.78;'>Somente ações</div>"
                f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>{so_acao_box_val}</div>"
                f"<div style='font-size:11.5px; font-weight:600; color:{cor_so_acao}; margin-top:2px;'>{s_so_acao}</div>"
                "</div>"
                f"<div style='{sub_box_style}'>"
                "<div style='font-size:11.5px; opacity:0.78;'>Dividendos em caixa</div>"
                f"<div style='font-size:14.5px; font-weight:700; color:#f8fafc; margin-top:4px;'>{divs_cx_box_val}</div>"
                "<div style='font-size:11px; opacity:0.72; margin-top:2px;'>Recebidos no período</div>"
                "</div>"
                "</div>"
                f"<div style='{sub_box_style} margin-top:8px; display:flex; justify-content:space-between; align-items:center; gap:10px;'>"
                "<div>"
                "<div style='font-size:12px; font-weight:700; color:#f8fafc;'>🛡️ Imposto de renda</div>"
                f"<div style='font-size:11px; opacity:0.76; margin-top:2px;'>{ir_acao_sub}</div>"
                "</div>"
                f"<span style='padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; white-space:nowrap; {ir_acao_badge_css}'>{ir_acao_badge}</span>"
                "</div>"
                "</div>"
                "</div>"
                f"{vantagem_acao_html}"
                "</div>"
            )

            st.markdown(
                "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:16px; align-items:stretch; margin:8px 0 16px 0;'>"
                f"{card_acao_html}"
                f"{card_selic_html}"
                "</div>",
                unsafe_allow_html=True,
            )

    with st.expander(f"📈 :blue-background[**{ticker}**] — Cotação & Simulador de Rentabilidade · clique para minimizar/maximizar", expanded=st.session_state.get(k_chart_open, expandir_padrao)):
        _frag_cotacao_sim()

    # --- BLOCO 2: HISTÓRICO FUNDAMENTALISTA ---
    with st.expander(f"📑 :blue-background[**{ticker}**] — Histórico Fundamentalista · clique para minimizar/maximizar", expanded=expandir_padrao):
        with st.spinner(f"Carregando balanços oficiais da CVM (DFP/ITR) para {ticker}..."):
            hist_fund, eh_banco, fin_curr, fonte_anual = buscar_historico_fundamentalista(
                ticker,
                cot_live=base_ativo.get("cotacao") if base_ativo else None,
                pl_live=base_ativo.get("pl") if base_ativo else None,
                pvp_live=base_ativo.get("pvp") if base_ativo else None,
                vpa_live=base_ativo.get("vpa") if base_ativo else None,
            )
        if not hist_fund:
            st.info("Histórico anual detalhado indisponível para este ativo.")
        else:
            rows_h = []
            media_info_txt = ""
            for h in hist_fund:
                pl_s = fmt_num(h["pl"]) if h["pl"] is not None else "—"
                pvp_s = fmt_num(h["pvp"]) if h["pvp"] is not None else "—"
                vpa_s = fmt_num(h["vpa"]) if h["vpa"] is not None else "—"
                ml_s = f"{fmt_num(h['marg_liq'])}%" if h["marg_liq"] is not None else "—"
                peb_s = fmt_num(h["pebitda"]) if h["pebitda"] is not None else "—"
                if h.get("is_atual"):
                    estilo_row = "background-color:rgba(96,165,250,0.14); font-weight:700;"
                elif h.get("is_media"):
                    estilo_row = "background-color:rgba(250,204,21,0.12); font-weight:700; border-top:1px dashed rgba(250,204,21,0.45);"
                    media_info_txt = h.get("media_info", "")
                else:
                    estilo_row = ""
                rows_h.append(
                    f"<tr style='{estilo_row}'>"
                    f"<td style='font-weight:700;'>{html.escape(h['ano'])}</td>"
                    f"<td>{pl_s}</td><td>{pvp_s}</td><td>{vpa_s}</td>"
                    f"<td>{fmt_bi_mi(h['div_liq'])}</td><td>{ml_s}</td>"
                    f"<td>{fmt_bi_mi(h['ebitda'])}</td><td>{peb_s}</td>"
                    f"<td>{fmt_bi_mi(h['val_merc'])}</td><td>{fmt_bi_mi(h['lliq'])}</td>"
                    f"<td>{fmt_bi_mi(h['lbr'])}</td><td>{fmt_bi_mi(h['rec'])}</td>"
                    "</tr>"
                )

            logo_hf = html_logo_ativo(ticker, logo_fb_rx, size=44, radius=9)
            setor_hf = (base_ativo or {}).get("setor_nome") or (base_ativo or {}).get("setor_oficial") or ""
            sub_hf_parts = [p for p in (nome if (nome and nome != ticker) else "", setor_hf) if p]
            sub_hf_txt = " · ".join(sub_hf_parts)
            sub_hf_html = f"<div style='font-size:12px; opacity:0.72; margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;'>{html.escape(sub_hf_txt)}</div>" if sub_hf_txt else ""
            cot_hf = float((base_ativo or {}).get("cotacao") or 0.0)
            pl_hf = (base_ativo or {}).get("pl")
            pvp_hf = (base_ativo or {}).get("pvp")
            roe_hf = (base_ativo or {}).get("roe")
            fonte_lbl_hf = "CVM (DFP/ITR)" if fonte_anual == "CVM" else "Yahoo Finance"
            pills_hf = []
            if pl_hf is not None:
                pills_hf.append(f"<span style='padding:2px 8px; border-radius:999px; font-size:11.5px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);'>P/L: <strong>{fmt_num(pl_hf)}</strong></span>")
            if pvp_hf is not None:
                pills_hf.append(f"<span style='padding:2px 8px; border-radius:999px; font-size:11.5px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);'>P/VP: <strong>{fmt_num(pvp_hf)}</strong></span>")
            if roe_hf is not None:
                pills_hf.append(f"<span style='padding:2px 8px; border-radius:999px; font-size:11.5px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);'>ROE: <strong>{fmt_num(roe_hf, 1)}%</strong></span>")
            cot_hf_html = f"<span style='font-size:22px; font-weight:800; color:#f8fafc; line-height:1.1;'>R$ {fmt_num(cot_hf)}</span>" if cot_hf > 0 else ""

            hdr_hf_html = (
                "<div style='display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:14px; margin:2px 0 12px 0;'>"
                "<div style='display:flex; align-items:center; gap:16px; flex-wrap:wrap;'>"
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.11); border-radius:12px; "
                "padding:10px 14px; display:flex; align-items:center; gap:12px; min-width:0;'>"
                f"{logo_hf}"
                "<div style='min-width:0;'>"
                f"<div style='font-size:16px; font-weight:800; color:#f8fafc; line-height:1.15; white-space:nowrap;'>HISTÓRICO {html.escape(ticker)}</div>"
                f"{sub_hf_html}"
                "</div>"
                "</div>"
                "<div>"
                f"<div style='font-size:11.5px; opacity:0.68; letter-spacing:0.4px;'>BVMF • {html.escape(ticker)} · Fonte: {html.escape(fonte_lbl_hf)}</div>"
                "<div style='display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin-top:3px;'>"
                f"{cot_hf_html}"
                f"{''.join(pills_hf)}"
                "</div>"
                "</div>"
                "</div>"
                "</div>"
            )

            css_h = (
                "<style>"
                ".hist-wrap{width:100%;overflow-x:auto;overflow-y:hidden;margin:0 0 10px 0;}"
                ".hist-table{width:100%;border-collapse:collapse;font-size:13px;text-align:center;}"
                ".hist-table th{background-color:rgba(128,128,128,0.18);padding:10px 8px;border-bottom:2px solid rgba(128,128,128,0.35);font-weight:600;white-space:nowrap;}"
                ".hist-table td{padding:9px 8px;border-bottom:1px solid rgba(128,128,128,0.2);white-space:nowrap;}"
                ".hist-table tr:hover td{background-color:rgba(128,128,128,0.08);}"
                "</style>"
            )
            html_h = (
                f"{css_h}{hdr_hf_html}<div class='hist-wrap'><table class='hist-table'><thead><tr>"
                "<th title='Ano do exercício fiscal, ÚLT. 12M (acumulado 12 meses), MÉDIA histórica e ATUAL'>Ano</th>"
                "<th title='Preço sobre Lucro: quantos anos o lucro do período levaria para pagar o valor de mercado'>P/L</th>"
                "<th title='Preço sobre Valor Patrimonial: valor de mercado dividido pelo patrimônio líquido'>P/VP</th>"
                "<th title='Valor Patrimonial por Ação: patrimônio líquido dividido pelo número de ações'>VPA</th>"
                "<th title='Dívida Líquida: empréstimos e financiamentos menos caixa e aplicações financeiras'>Dívida líquida</th>"
                "<th title='Margem Líquida: percentual da receita líquida que vira lucro líquido'>Margem líquida</th>"
                "<th title='EBITDA: geração de caixa operacional antes de juros, impostos, depreciação e amortização'>EBITDA</th>"
                "<th title='Preço sobre EBITDA: valor de mercado dividido pela geração de caixa operacional'>P/EBITDA</th>"
                "<th title='Valor de Mercado: cotação multiplicada pelo total de ações'>Valor de mercado</th>"
                "<th title='Lucro Líquido atribuído aos controladores no período'>Lucro Líq.</th>"
                "<th title='Lucro Bruto: receita líquida menos o custo dos bens ou serviços vendidos'>Lucro Br.</th>"
                "<th title='Receita Líquida: faturamento total descontando impostos sobre vendas e devoluções'>Receita Líq.</th>"
                f"</tr></thead><tbody>{''.join(rows_h)}</tbody></table></div>"
            )
            st.markdown(html_h, unsafe_allow_html=True)
            if fonte_anual == "CVM":
                nota_src = "Dados anuais oficiais da CVM (DFP/ITR) em R$, com VPA e Valor de mercado históricos ajustados por desdobramentos."
            else:
                nota_fx = f" Balanço anual reportado em {fin_curr} convertido para R$ pelo câmbio histórico." if fin_curr != "BRL" else ""
                nota_src = f"VPA histórico ajustado por desdobramentos.{nota_fx}"
            nota_b = " Para bancos/seguradoras, Dívida Líquida e EBITDA não se aplicam (`—`)." if eh_banco else ""
            st.caption(f"Nota: {nota_src}{media_info_txt}{nota_b}")

    # --- BLOCO 3: SCORE, FAIXA DE PREÇO & DIAGNÓSTICO ---
    if base_ativo and "veredito" in base_ativo:
        pos_r = base_ativo.get("pos_ranking")
        pos_lbl_r = f"{pos_r}º Lugar — " if pos_r else ""
        cot_r = float(base_ativo.get("cotacao") or 0.0)
        score_at_r = base_ativo.get("score_ativo", base_ativo.get(modo_score_chave, base_ativo.get("score_geral", 0.0)))
        score_lp_r = base_ativo.get("score_lp", 0.0)
        score_cp_r = base_ativo.get("score_cp", 0.0)
        news_sc_r = float(base_ativo.get("news_score") or 0.0)
        news_res_r = base_ativo.get("news_resumo", "⚪ Neutro")
        veredito_r = base_ativo.get("veredito", "🟡 Regular (Neutro)")
        ifr_r = base_ativo.get("ifr_14")
        dist_200_r = base_ativo.get("dist_mm200_pct")
        dist_52_r = base_ativo.get("dist_max_52s_pct")
        just_r = gerar_justificativa_detalhada(base_ativo, modo_score_chave)
        ifr_txt_r = fmt_num(ifr_r, 1) if ifr_r is not None else "—"
        d200_txt_r = f"{dist_200_r:+.1f}%" if dist_200_r is not None else "—"
        d52_txt_r = f"{dist_52_r:+.1f}%" if dist_52_r is not None else "—"

        pl_r = base_ativo.get("pl")
        pvp_r = base_ativo.get("pvp")
        roe_r = base_ativo.get("roe")
        dy_r = base_ativo.get("dy_12m")
        graham_r = base_ativo.get("graham")
        bazin_r = base_ativo.get("pt_bazin")

        pl_txt_r = fmt_num(pl_r) if pl_r is not None else "—"
        pvp_txt_r = fmt_num(pvp_r) if pvp_r is not None else "—"
        roe_txt_r = f"{fmt_num(roe_r, 1)}%" if roe_r is not None else "—"
        dy_txt_r = f"{fmt_num(dy_r, 1)}%" if dy_r is not None else "—"
        gr_txt_r = f"R$ {fmt_num(graham_r)}" if (graham_r and graham_r > 0) else "—"
        bz_txt_r = f"R$ {fmt_num(bazin_r)}" if (bazin_r and bazin_r > 0) else "—"

        with st.expander(f"📊 :blue-background[**{ticker}**] — Score, Faixa de Preço & Diagnóstico · clique para minimizar/maximizar", expanded=expandir_padrao):
            lp_pct_rx = max(0.0, min(100.0, float(score_lp_r or 0.0)))
            cp_pct_rx = max(0.0, min(100.0, float(score_cp_r or 0.0)))
            _ver_estilos = {
                "🟢": ("rgba(34,197,94,0.18)", "#4ade80", "rgba(34,197,94,0.45)"),
                "🔵": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)"),
                "🟣": ("rgba(168,85,247,0.18)", "#c084fc", "rgba(168,85,247,0.45)"),
                "🟠": ("rgba(249,115,22,0.18)", "#fb923c", "rgba(249,115,22,0.45)"),
                "🟡": ("rgba(234,179,8,0.18)", "#facc15", "rgba(234,179,8,0.45)"),
                "🔴": ("rgba(239,68,68,0.18)", "#f87171", "rgba(239,68,68,0.45)"),
            }
            v_bg, v_fg, v_bd = ("rgba(148,163,184,0.18)", "#cbd5e1", "rgba(148,163,184,0.40)")
            for _ic_v, _cfg_v in _ver_estilos.items():
                if veredito_r.startswith(_ic_v):
                    v_bg, v_fg, v_bd = _cfg_v
                    break

            partes_just_rx = just_r.split("\n\n", 1)
            diag_txt_rx = re.sub(r"^📝\s*\*\*Diagnóstico Técnico & Fundamentalista:\*\*\s*", "", partes_just_rx[0].strip()).strip()
            news_html_rx = partes_just_rx[1].strip() if len(partes_just_rx) > 1 else ""
            logo_hero_rx = html_logo_ativo(ticker, logo_fb_rx, size=48, radius=10)
            faixa_rx_html = fmt_faixa_preco_html(base_ativo, margin_css="0")
            hero_bg, hero_bd = _estilo_linha_veredito(veredito_r)
            d_fp_hero = _dados_faixa_preco(base_ativo)
            if d_fp_hero["tem_dados"] and d_fp_hero["cor_ver"] == "#22c55e":
                hero_tag_lbl = "OPORTUNIDADE"
                hero_tag_bg = "rgba(34,197,94,0.20)"
                hero_tag_fg = "#4ade80"
                hero_tag_bd = "rgba(34,197,94,0.46)"
            elif d_fp_hero["tem_dados"] and d_fp_hero["cor_ver"] == "#ef4444":
                hero_tag_lbl = "SOBREPREÇO"
                hero_tag_bg = "rgba(239,68,68,0.20)"
                hero_tag_fg = "#f87171"
                hero_tag_bd = "rgba(239,68,68,0.48)"
            elif d_fp_hero["tem_dados"]:
                hero_tag_lbl = "ZONA NEUTRA"
                hero_tag_bg = "rgba(234,179,8,0.20)"
                hero_tag_fg = "#facc15"
                hero_tag_bd = "rgba(234,179,8,0.46)"
            else:
                hero_tag_lbl = "INDISPONÍVEL"
                hero_tag_bg = "rgba(148,163,184,0.16)"
                hero_tag_fg = "#cbd5e1"
                hero_tag_bd = "rgba(148,163,184,0.38)"

            bloco_news_card_html = (
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.22); "
                "border-radius:12px; padding:13px 16px; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:8px; font-size:13.5px; font-weight:700; color:#f8fafc; margin-bottom:7px;'>"
                "<span>🔔</span><span>Notícias</span>"
                "</div>"
                f"<div style='font-size:13px; line-height:1.55;'>{news_html_rx}</div>"
                "</div>"
                if news_html_rx
                else ""
            )

            st.markdown(
                "<details class='rk-asset-card' open>"
                "<summary class='rk-asset-summary' title='Clique para minimizar ou maximizar'>"
                f"<div style='background:{hero_bg}; "
                f"border:1px solid {hero_bd}; border-radius:12px; padding:13px 18px; "
                "display:flex; justify-content:space-between; align-items:center; gap:14px; flex-wrap:wrap; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:14px; min-width:0; flex:1 1 320px;'>"
                "<div style='width:42px; height:42px; border-radius:10px; background:rgba(250,204,21,0.14); border:1px solid rgba(250,204,21,0.35); "
                "display:flex; align-items:center; justify-content:center; font-size:21px; flex-shrink:0;'>🏆</div>"
                "<div style='min-width:0;'>"
                "<div style='font-size:18px; font-weight:800; color:#f8fafc; line-height:1.2;'>"
                f"{html.escape(pos_lbl_r)}<span style='color:#facc15;'>{html.escape(ticker)}</span> "
                f"<span style='font-weight:500; opacity:0.85;'>({html.escape(nome or ticker)})</span>"
                "</div>"
                "<div style='display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; font-size:12.5px; color:rgba(226,232,240,0.88); margin-top:6px;'>"
                f"<span>🏷️ Cotação: <strong style='color:#f8fafc;'>R$ {fmt_num(cot_r)}</strong></span>"
                "<span style='opacity:0.35;'>|</span>"
                f"<span>⭐ Score Ativo: <strong style='color:#f8fafc;'>{score_at_r}/100</strong></span>"
                "<span style='opacity:0.35;'>|</span>"
                f"<span>🏛️ LP: <strong style='color:#60a5fa;'>{score_lp_r}</strong></span>"
                "<span style='opacity:0.35;'>|</span>"
                f"<span>⚡ CP: <strong style='color:#c084fc;'>{score_cp_r}</strong></span>"
                "<span style='opacity:0.35;'>|</span>"
                f"<span>📰 News: <strong style='color:#f8fafc;'>{news_sc_r:+.1f}</strong></span>"
                f"<span style='padding:2px 10px; border-radius:999px; font-size:11.5px; font-weight:700; background:{v_bg}; color:{v_fg}; border:1px solid {v_bd}; white-space:nowrap;'>{html.escape(veredito_r)}</span>"
                "</div>"
                "</div>"
                "</div>"
                "<div style='display:flex; align-items:center; gap:10px; flex-shrink:0;'>"
                f"<span style='height:48px; box-sizing:border-box; display:inline-flex; align-items:center; justify-content:center; padding:0 16px; border-radius:10px; font-size:12px; font-weight:800; letter-spacing:0.5px; background:{hero_tag_bg}; color:{hero_tag_fg}; border:1px solid {hero_tag_bd}; white-space:nowrap;'>{hero_tag_lbl}</span>"
                f"{logo_hero_rx}"
                "<span class='rk-chev' style='font-size:14px; opacity:0.65; margin-left:2px;'>▾</span>"
                "</div>"
                "</div>"
                "</summary>"
                "<div style='display:flex; flex-direction:column; gap:12px; margin-top:12px; width:100%; box-sizing:border-box;'>"
                "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px; align-items:stretch;'>"
                f"<div title='Score de Longo Prazo (0 a 100): avalia Valuation com trava de confiança, Rentabilidade, Saúde Financeira e Notícias.' "
                "style='background:linear-gradient(145deg, rgba(59,130,246,0.16) 0%, rgba(13,21,38,0.95) 100%); border:1px solid rgba(59,130,246,0.42); "
                "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                "<span>🏛️</span><span>Longo Prazo (LP) ⓘ</span>"
                "</div>"
                f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{score_lp_r}<span style='font-size:14px; font-weight:600; opacity:0.65;'>/100</span></div>"
                "<div style='width:100%; height:6px; border-radius:999px; background:rgba(255,255,255,0.10); overflow:hidden; margin-bottom:6px;'>"
                f"<div style='width:{lp_pct_rx:.1f}%; height:100%; background:linear-gradient(90deg,#2563eb,#60a5fa); border-radius:999px;'></div>"
                "</div>"
                "<div style='font-size:11.5px; opacity:0.74;'>Fundamentos &amp; Valuation</div>"
                "</div>"
                f"<div title='Score de Curto Prazo (0 a 100): avalia ponto técnico (IFR), Médias Móveis, Volume e Notícias recentes.' "
                "style='background:linear-gradient(145deg, rgba(168,85,247,0.16) 0%, rgba(20,14,36,0.95) 100%); border:1px solid rgba(168,85,247,0.42); "
                "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                "<span>⏱️</span><span>Curto Prazo (CP) ⓘ</span>"
                "</div>"
                f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{score_cp_r}<span style='font-size:14px; font-weight:600; opacity:0.65;'>/100</span></div>"
                "<div style='width:100%; height:6px; border-radius:999px; background:rgba(255,255,255,0.10); overflow:hidden; margin-bottom:6px;'>"
                f"<div style='width:{cp_pct_rx:.1f}%; height:100%; background:linear-gradient(90deg,#7c3aed,#c084fc); border-radius:999px;'></div>"
                "</div>"
                "<div style='font-size:11.5px; opacity:0.74;'>Timing &amp; Catalisadores</div>"
                "</div>"
                f"<div title='News Score (-10 a +10): sentimento das manchetes dos últimos 30 dias com peso dobrado nos últimos 7 dias.' "
                "style='background:linear-gradient(145deg, rgba(20,184,166,0.15) 0%, rgba(11,26,28,0.95) 100%); border:1px solid rgba(20,184,166,0.40); "
                "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                "<span>📰</span><span>Notícias (30d) ⓘ</span>"
                "</div>"
                f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{news_sc_r:+.1f}</div>"
                "<div style='background:rgba(0,0,0,0.28); border:1px solid rgba(255,255,255,0.10); border-radius:8px; padding:5px 9px; font-size:11.5px; color:rgba(241,245,249,0.90);'>"
                f"{html.escape(news_res_r)}"
                "</div>"
                "</div>"
                f"<div title='IFR 14 dias (RSI): mede força compradora/vendedora (0 a 100). Entre 30 e 48 indica bom ponto de entrada; acima de 70 indica sobrecompra.' "
                "style='background:linear-gradient(145deg, rgba(245,158,11,0.13) 0%, rgba(24,20,14,0.95) 100%); border:1px solid rgba(245,158,11,0.38); "
                "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                "<span>📊</span><span>IFR (14d) ⓘ</span>"
                "</div>"
                f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{ifr_txt_r}</div>"
                "<div style='background:rgba(0,0,0,0.28); border:1px solid rgba(255,255,255,0.10); border-radius:8px; padding:5px 9px; font-size:11.5px; color:rgba(241,245,249,0.90);'>"
                f"<span title='Distância da Média Móvel de 200 dias: indica tendência principal de longo prazo.'>MM200: {d200_txt_r}</span> | "
                f"<span title='Distância da Máxima de 52 semanas: quanto o preço atual está abaixo do topo de 1 ano.'>52s: {d52_txt_r}</span>"
                "</div>"
                "</div>"
                "</div>"
                "<div style='background:rgba(255,255,255,0.035); border:1px solid rgba(148,163,184,0.22); border-radius:10px; "
                "padding:10px 18px; display:flex; justify-content:space-around; align-items:center; flex-wrap:wrap; gap:8px 16px; font-size:13.5px; box-sizing:border-box;'>"
                f"<span title='Preço sobre Lucro: quantos anos o lucro atual levaria para pagar o investimento.' style='cursor:help;'>P/L: <strong style='color:#f8fafc;'>{pl_txt_r}</strong></span>"
                "<span style='opacity:0.28;'>|</span>"
                f"<span title='Preço sobre Valor Patrimonial: compara preço de tela com o patrimônio contábil. Abaixo de 1,0 indica desconto.' style='cursor:help;'>P/VP: <strong style='color:#f8fafc;'>{pvp_txt_r}</strong></span>"
                "<span style='opacity:0.28;'>|</span>"
                f"<span title='Retorno sobre Patrimônio Líquido: eficiência da empresa em gerar lucro com capital próprio.' style='cursor:help;'>ROE: <strong style='color:#f8fafc;'>{roe_txt_r}</strong></span>"
                "<span style='opacity:0.28;'>|</span>"
                f"<span title='Dividend Yield (12m): percentual pago em dividendos e JCP sobre a cotação atual.' style='cursor:help;'>DY 12m: <strong style='color:#f8fafc;'>{dy_txt_r}</strong></span>"
                "<span style='opacity:0.28;'>|</span>"
                f"<span title='Preço-Teto Bazin (12m): DPA de 12 meses dividido por 6%, referência para renda passiva.' style='cursor:help;'>Bazin: <strong style='color:#f8fafc;'>{bz_txt_r}</strong></span>"
                "<span style='opacity:0.28;'>|</span>"
                f"<span title='Preço Justo de Benjamin Graham: valor intrínseco estimado por √(22,5 × LPA × VPA).' style='cursor:help;'>Graham: <strong style='color:#f8fafc;'>{gr_txt_r}</strong></span>"
                "</div>"
                f"{faixa_rx_html}"
                "<div style='background:linear-gradient(135deg, rgba(59,130,246,0.13) 0%, rgba(15,23,42,0.92) 100%); "
                "border:1px solid rgba(59,130,246,0.36); border-radius:12px; padding:13px 16px; display:flex; align-items:flex-start; gap:13px; box-sizing:border-box;'>"
                "<div style='width:40px; height:40px; border-radius:10px; background:rgba(59,130,246,0.16); border:1px solid rgba(59,130,246,0.35); "
                "display:flex; align-items:center; justify-content:center; font-size:18px; flex-shrink:0;'>📈</div>"
                "<div style='min-width:0;'>"
                "<div style='font-size:13.5px; font-weight:700; color:#f8fafc; margin-bottom:4px;'>💡 Diagnóstico Técnico &amp; Fundamentalista</div>"
                f"<div style='font-size:13px; line-height:1.5; color:rgba(226,232,240,0.92);'>{html.escape(diag_txt_rx)}</div>"
                "</div>"
                "</div>"
                f"{bloco_news_card_html}"
                "</div>"
                "</details>",
                unsafe_allow_html=True,
            )

    # --- BLOCO 4 E 5: SIMULADOR DE RENDA PASSIVA, SAZONALIDADE DE DIVIDENDOS & CHECKLIST BUY & HOLD ---
    if base_ativo:
        _, selic_aa_atual = buscar_historico_selic_bcb()
        cot_sim = float(base_ativo.get("cotacao") or 0.0)
        if cot_sim <= 0.0 and not serie.empty:
            cot_sim = float(serie.iloc[-1])
        if cot_sim <= 0.0:
            s_fb_c = buscar_historico_preco(ticker, "30 D", True)
            if not s_fb_c.empty:
                cot_sim = float(s_fb_c.iloc[-1])

        with st.expander(f"💰 :blue-background[**{ticker}**] — Simulador de Renda Passiva · clique para minimizar/maximizar", expanded=expandir_padrao):
            logo_rp_hdr = html_logo_ativo(ticker, logo_fb_rx, size=44, radius=9)
            setor_rp_hdr = base_ativo.get("setor_nome") or base_ativo.get("setor_oficial") or ""
            sub_rp_parts = [p for p in (nome if (nome and nome != ticker) else "", setor_rp_hdr) if p]
            sub_rp_txt = " · ".join(sub_rp_parts)
            sub_rp_html = f"<div style='font-size:12px; opacity:0.72; margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;'>{html.escape(sub_rp_txt)}</div>" if sub_rp_txt else ""
            dpa_rp_hdr = float(base_ativo.get("dpa_proj") or base_ativo.get("dpa_12m") or (cot_sim * (float(base_ativo.get("dy_12m") or 0.0) / 100.0)) or 0.0)
            dy_rp_hdr = (dpa_rp_hdr / cot_sim) * 100.0 if (dpa_rp_hdr > 0.0 and cot_sim > 0.0) else float(base_ativo.get("dy_12m") or 0.0)
            pills_rp_hdr = []
            if dpa_rp_hdr > 0.0:
                pills_rp_hdr.append(f"<span style='padding:2px 8px; border-radius:999px; font-size:11.5px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);'>DPA bruto: <strong>R$ {fmt_num(dpa_rp_hdr)}</strong></span>")
            if dy_rp_hdr > 0.0:
                pills_rp_hdr.append(f"<span style='padding:2px 8px; border-radius:999px; font-size:11.5px; background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.12);'>Yield bruto: <strong>{fmt_num(dy_rp_hdr, 2)}%</strong></span>")
            cot_rp_hdr_html = f"<span style='font-size:22px; font-weight:800; color:#f8fafc; line-height:1.1;'>R$ {fmt_num(cot_sim)}</span>" if cot_sim > 0.0 else ""

            st.markdown(
                "<span class='rp-gap-host' style='display:none;'></span>"
                "<div style='display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:14px; margin:2px 0 12px 0;'>"
                "<div style='display:flex; align-items:center; gap:16px; flex-wrap:wrap;'>"
                "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.11); border-radius:12px; "
                "padding:10px 14px; display:flex; align-items:center; gap:12px; min-width:0;'>"
                f"{logo_rp_hdr}"
                "<div style='min-width:0;'>"
                f"<div style='font-size:16px; font-weight:800; color:#f8fafc; line-height:1.15; white-space:nowrap;'>RENDA PASSIVA {html.escape(ticker)}</div>"
                f"{sub_rp_html}"
                "</div>"
                "</div>"
                "<div>"
                f"<div style='font-size:11.5px; opacity:0.68; letter-spacing:0.4px;'>BVMF • {html.escape(ticker)} · Simulador de Renda Passiva</div>"
                "<div style='display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin-top:3px;'>"
                f"{cot_rp_hdr_html}"
                f"{''.join(pills_rp_hdr)}"
                "</div>"
                "</div>"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )

            sr_in1, sr_in2, sr_in3 = st.columns(3, gap="small", vertical_alignment="bottom")
            with sr_in1:
                meta_mensal = st.number_input(
                    "🎯 Meta de Proventos Mensal desejada com este ativo (R$):",
                    min_value=10.0,
                    value=1000.0,
                    step=100.0,
                    format="%.2f",
                    key=f"{key_prefix}_meta_renda_{ticker}",
                )
            jcp_info = buscar_proporcao_jcp_ativo(ticker)
            tem_jcp_det = bool(jcp_info.get("tem_dados"))
            fonte_jcp_det = str(jcp_info.get("fonte") or "")
            n_evs_jcp = int(jcp_info.get("n_eventos") or 0)
            frac_jcp = float(jcp_info.get("frac_jcp") or 0.0)
            frac_div = max(0.0, 1.0 - frac_jcp)
            fator_liq_isento = (frac_jcp * (1.0 - 0.175)) + (frac_div * 1.0)
            bruto_mensal_est = (meta_mensal / fator_liq_isento) if fator_liq_isento > 0.0 else meta_mensal
            aplica_ir_div_50k = (frac_div > 0.0) and ((bruto_mensal_est * frac_div) > 50_000.0)
            fator_liq_eff = ((frac_jcp * (1.0 - 0.175)) + (frac_div * 0.90)) if aplica_ir_div_50k else fator_liq_isento

            selic_badge_txt = f"Taxa DI / Selic Efetiva (BCB): {fmt_num(selic_aa_atual, 2)}% a.a." if selic_aa_atual else "Taxa DI / Selic: indisponível"
            if frac_jcp >= 0.995:
                regra_div_txt = "100% JCP: sempre 17,5% IRRF na fonte (LC 224/2025)"
            elif frac_jcp > 0.005:
                regra_div_txt = (
                    f"Misto: {fmt_num(frac_jcp * 100.0, 0)}% JCP (17,5% IRRF) · "
                    f"{fmt_num(frac_div * 100.0, 0)}% Div. ({'10% IRRF > R$50k/mês' if aplica_ir_div_50k else 'isento ≤ R$50k/mês'})"
                )
            elif tem_jcp_det:
                regra_div_txt = (
                    "100% Dividendos: 10% IRRF (> R$ 50 mil/mês, Lei 15.270/2025)"
                    if aplica_ir_div_50k
                    else "100% Dividendos: isento de IR até R$ 50 mil/mês por empresa"
                )
            else:
                regra_div_txt = (
                    "Acima de R$ 50 mil/mês por empresa aplica 10% IRRF (Lei 15.270/2025)"
                    if aplica_ir_div_50k
                    else "Dividendos isentos de IR até R$ 50 mil/mês por empresa"
                )

            with sr_in2:
                st.markdown(
                    "<style>"
                    "div[data-testid='stElementContainer']:has(.selic-info-pill),"
                    "div[data-testid='stMarkdownContainer']:has(.selic-info-pill){margin:0!important;padding:0!important;}"
                    "</style>"
                    "<div class='selic-info-pill' title='Taxa básica DI/Selic anualizada obtida do Banco Central (BCB) usada como referência para o CDB 100% DI.' "
                    "style='background:linear-gradient(135deg, rgba(30,58,138,0.18) 0%, rgba(15,23,42,0.92) 100%); "
                    "border:1px solid rgba(59,130,246,0.34); border-radius:10px; padding:8px 12px; min-height:42px; box-sizing:border-box; "
                    "display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12px; cursor:help;'>"
                    f"<span style='display:flex; align-items:center; gap:8px; color:#e2e8f0;'><span>🧮</span><span><strong>{html.escape(selic_badge_txt)}</strong></span></span>"
                    "<span style='opacity:0.68; font-size:12px; flex-shrink:0;'>ⓘ</span>"
                    "</div>",
                    unsafe_allow_html=True,
                )
            with sr_in3:
                st.markdown(
                    "<div class='selic-info-pill' title='Regra tributária aplicada: JCP sofre 17,5% de IRRF na fonte (LC 224/2025) e Dividendos são isentos até R$ 50 mil/mês por empresa (10% IRRF acima disso, Lei 15.270/2025).' "
                    "style='background:linear-gradient(135deg, rgba(30,58,138,0.18) 0%, rgba(15,23,42,0.92) 100%); "
                    "border:1px solid rgba(59,130,246,0.34); border-radius:10px; padding:8px 12px; min-height:42px; box-sizing:border-box; "
                    "display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12px; cursor:help;'>"
                    f"<span style='display:flex; align-items:center; gap:8px; color:#e2e8f0;'><span>🪙</span><span><strong>{html.escape(regra_div_txt)}</strong></span></span>"
                    "<span style='opacity:0.68; font-size:12px; flex-shrink:0;'>ⓘ</span>"
                    "</div>",
                    unsafe_allow_html=True,
                )

            dpa_proj_s = base_ativo.get("dpa_proj")
            dpa_12m_s = base_ativo.get("dpa_12m")
            dy_s = float(base_ativo.get("dy_12m") or 0.0)
            if dpa_proj_s and float(dpa_proj_s) > 0:
                dpa_base_sim = float(dpa_proj_s)
            elif dpa_12m_s and float(dpa_12m_s) > 0:
                dpa_base_sim = float(dpa_12m_s)
            elif cot_sim > 0 and dy_s > 0:
                dpa_base_sim = cot_sim * (dy_s / 100.0)
            else:
                dpa_base_sim = 0.0

            acao_inv_bg = "linear-gradient(145deg, rgba(34,197,94,0.20) 0%, rgba(10,29,20,0.95) 100%)"
            acao_inv_bd, acao_inv_fg = "rgba(34,197,94,0.52)", "#4ade80"
            acao_ic_bg, acao_ic_bd, acao_ic_sh = "rgba(34,197,94,0.18)", "rgba(74,222,128,0.65)", "rgba(34,197,94,0.26)"

            cdb_bg = "linear-gradient(145deg, rgba(245,158,11,0.18) 0%, rgba(28,20,9,0.95) 100%)"
            cdb_bd, cdb_fg = "rgba(245,158,11,0.48)", "#fbbf24"
            cdb_ic_bg, cdb_ic_bd, cdb_ic_sh = "rgba(245,158,11,0.18)", "rgba(251,191,36,0.65)", "rgba(245,158,11,0.24)"

            if selic_aa_atual and selic_aa_atual > 0:
                cap_cdb_225 = _calc_cdb_di_capital_mensal(meta_mensal, selic_aa_atual, 0.225)
                cap_cdb_15 = _calc_cdb_di_capital_mensal(meta_mensal, selic_aa_atual, 0.15)
                total_mes_225 = cap_cdb_225 + meta_mensal
                if dpa_base_sim > 0.0 and cot_sim > 0.0 and cap_cdb_225 > 0.0:
                    _dpa_liq_cmp = dpa_base_sim * fator_liq_eff
                    if _dpa_liq_cmp > 0.0:
                        _custo_acao_cmp = math.ceil((meta_mensal * 12.0) / _dpa_liq_cmp) * cot_sim
                        if _custo_acao_cmp <= cap_cdb_225:
                            acao_inv_bg = "linear-gradient(145deg, rgba(34,197,94,0.20) 0%, rgba(10,29,20,0.95) 100%)"
                            acao_inv_bd, acao_inv_fg = "rgba(34,197,94,0.52)", "#4ade80"
                            acao_ic_bg, acao_ic_bd, acao_ic_sh = "rgba(34,197,94,0.18)", "rgba(74,222,128,0.65)", "rgba(34,197,94,0.26)"
                            cdb_bg = "linear-gradient(145deg, rgba(239,68,68,0.20) 0%, rgba(32,12,15,0.95) 100%)"
                            cdb_bd, cdb_fg = "rgba(239,68,68,0.52)", "#f87171"
                            cdb_ic_bg, cdb_ic_bd, cdb_ic_sh = "rgba(239,68,68,0.18)", "rgba(248,113,113,0.65)", "rgba(239,68,68,0.26)"
                        else:
                            acao_inv_bg = "linear-gradient(145deg, rgba(239,68,68,0.20) 0%, rgba(32,12,15,0.95) 100%)"
                            acao_inv_bd, acao_inv_fg = "rgba(239,68,68,0.52)", "#f87171"
                            acao_ic_bg, acao_ic_bd, acao_ic_sh = "rgba(239,68,68,0.18)", "rgba(248,113,113,0.65)", "rgba(239,68,68,0.26)"
                            cdb_bg = "linear-gradient(145deg, rgba(34,197,94,0.20) 0%, rgba(10,29,20,0.95) 100%)"
                            cdb_bd, cdb_fg = "rgba(34,197,94,0.52)", "#4ade80"
                            cdb_ic_bg, cdb_ic_bd, cdb_ic_sh = "rgba(34,197,94,0.18)", "rgba(74,222,128,0.65)", "rgba(34,197,94,0.26)"
                card_selic_rp = (
                    f"<div style='background:{cdb_bg}; border:1px solid {cdb_bd}; border-radius:12px; padding:15px 17px; "
                    "display:flex; flex-direction:column; justify-content:space-between; height:100%; box-sizing:border-box;'>"
                    "<div style='display:flex; align-items:center; gap:14px;'>"
                    f"<div style='width:52px; height:52px; border-radius:50%; background:{cdb_ic_bg}; border:1.5px solid {cdb_ic_bd}; "
                    f"box-shadow:0 0 14px {cdb_ic_sh}; display:flex; align-items:center; justify-content:center; font-size:24px; flex-shrink:0;'>💰</div>"
                    "<div style='min-width:0;'>"
                    "<div style='font-size:13px; font-weight:600; color:rgba(226,232,240,0.88);'>Capital em CDB 100% DI Hoje</div>"
                    f"<div style='font-size:26px; font-weight:800; color:{cdb_fg}; line-height:1.15; margin-top:2px;'>R$ {fmt_num(cap_cdb_225)}</div>"
                    "</div>"
                    "</div>"
                    "<div style='border-top:1px solid rgba(255,255,255,0.10); margin:10px 0 8px 0;'></div>"
                    "<div style='font-size:11.5px; opacity:0.84; text-align:center; line-height:1.35;'>"
                    f"Total líq. no mês: R$ {fmt_num(total_mes_225)} (22,5% IR · 30/365d) · c/ 15% IR (&gt;2a): R$ {fmt_num(cap_cdb_15)}"
                    "</div>"
                    "</div>"
                )
            else:
                cap_cdb_225 = None
                card_selic_rp = (
                    "<div style='background:rgba(128,128,128,0.10); border:1px solid rgba(128,128,128,0.28); border-radius:12px; padding:15px 17px; "
                    "display:flex; flex-direction:column; justify-content:center; align-items:center; text-align:center; height:100%; box-sizing:border-box;'>"
                    "<div style='font-size:13px; font-weight:600; opacity:0.88;'>🏦 Capital em CDB 100% DI Hoje</div>"
                    "<div style='font-size:16px; font-weight:700; opacity:0.75; margin:6px 0;'>Indisponível</div>"
                    "<div style='font-size:11.5px; opacity:0.7;'>Taxa DI/Selic do BCB indisponível.</div>"
                    "</div>"
                )

            if dpa_base_sim <= 0.0 or cot_sim <= 0.0:
                qtd_acoes_nec = 0
                st.markdown(
                    "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:16px; align-items:stretch; margin:4px 0 14px 0;'>"
                    "<div style='background:linear-gradient(145deg, rgba(37,99,235,0.20) 0%, rgba(11,22,46,0.95) 100%); border:1px solid rgba(59,130,246,0.48); border-radius:12px; padding:15px 17px; "
                    "display:flex; flex-direction:column; justify-content:center; align-items:center; text-align:center; height:100%; box-sizing:border-box;'>"
                    f"<div style='font-size:13px; font-weight:600; color:#e2e8f0;'>📌 Em {html.escape(ticker)}</div>"
                    "<div style='font-size:16px; font-weight:700; opacity:0.85; margin:6px 0;'>Sem proventos base</div>"
                    f"<div style='font-size:11.5px; opacity:0.75;'>{html.escape(ticker)} não possui histórico ou projeção de proventos positivos.</div>"
                    "</div>"
                    f"{card_selic_rp}"
                    "</div>",
                    unsafe_allow_html=True,
                )
            else:
                meta_anual_liq = meta_mensal * 12.0
                dpa_liq_sim = dpa_base_sim * fator_liq_eff
                qtd_acoes_nec = math.ceil(meta_anual_liq / dpa_liq_sim) if dpa_liq_sim > 0.0 else 0
                custo_total_nec = qtd_acoes_nec * cot_sim
                dy_bruto_sim = (dpa_base_sim / cot_sim) * 100.0
                dy_liq_sim = (dpa_liq_sim / cot_sim) * 100.0
                bruto_anual_sim = qtd_acoes_nec * dpa_base_sim
                ir_jcp_anual_sim = bruto_anual_sim * frac_jcp * 0.175
                ir_div_anual_sim = bruto_anual_sim * frac_div * (0.10 if aplica_ir_div_50k else 0.0)
                ir_total_anual_sim = ir_jcp_anual_sim + ir_div_anual_sim
                liq_anual_sim = bruto_anual_sim - ir_total_anual_sim

                if frac_jcp > 0.005:
                    sub_acoes_rp = f"Meta anual líq.: R$ {fmt_num(meta_anual_liq)} · DPA bruto: R$ {fmt_num(dpa_base_sim)} · líq.: R$ {fmt_num(dpa_liq_sim)}"
                    nota_ir_acao_rp = (
                        f"IR JCP 17,5% ({fmt_num(frac_jcp * 100.0, 0)}% JCP)"
                        + (" + 10% Div." if aplica_ir_div_50k else "")
                    )
                    yield_rp_txt = f"Yield líq.: {fmt_num(dy_liq_sim, 2)}% (bruto {fmt_num(dy_bruto_sim, 2)}%)"
                else:
                    sub_acoes_rp = f"Meta anual líq.: R$ {fmt_num(meta_anual_liq)} · DPA: R$ {fmt_num(dpa_base_sim)}"
                    nota_ir_acao_rp = "Já c/ 10% IRRF (&gt;R$50k/mês)" if aplica_ir_div_50k else "Isento IR (≤R$50k/mês)"
                    yield_rp_txt = f"Yield: {fmt_num(dy_liq_sim, 2)}%"

                bruto_jcp_ano = bruto_anual_sim * frac_jcp
                bruto_div_ano = bruto_anual_sim * frac_div
                liq_jcp_ano = bruto_jcp_ano - ir_jcp_anual_sim
                liq_div_ano = bruto_div_ano - ir_div_anual_sim

                if frac_jcp >= 0.995:
                    perfil_badge_lbl = "✓ 100% JCP (17,5% IRRF)"
                    perfil_badge_css = "background:rgba(59,130,246,0.18); color:#60a5fa; border:1px solid rgba(59,130,246,0.45);"
                elif frac_jcp > 0.005:
                    perfil_badge_lbl = f"✓ Misto ({fmt_num(frac_jcp * 100.0, 0)}% JCP · {fmt_num(frac_div * 100.0, 0)}% Div.)"
                    perfil_badge_css = "background:rgba(168,85,247,0.18); color:#c084fc; border:1px solid rgba(168,85,247,0.45);"
                elif tem_jcp_det:
                    perfil_badge_lbl = "✓ 100% Dividendos"
                    perfil_badge_css = "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.45);"
                else:
                    perfil_badge_lbl = "Composição detalhada indisponível"
                    perfil_badge_css = "background:rgba(148,163,184,0.16); color:#cbd5e1; border:1px solid rgba(148,163,184,0.38);"

                fonte_det_txt = f" · Fonte: {html.escape(fonte_jcp_det)} ({n_evs_jcp} proventos)" if tem_jcp_det else ""
                col_jcp_det = (
                    "<div style='padding:2px 14px; border-right:1px solid rgba(255,255,255,0.09);'>"
                    f"<div style='font-size:12px; font-weight:600; color:rgba(226,232,240,0.85); display:flex; align-items:center; gap:6px;'><span style='color:#a855f7;'>●</span><span>JCP ({fmt_num(frac_jcp * 100.0, 1)}%) · 17,5% IRRF</span></div>"
                    f"<div style='font-size:17px; font-weight:800; color:#f8fafc; margin-top:4px;'>Líq. R$ {fmt_num(liq_jcp_ano)}/ano</div>"
                    f"<div style='font-size:11.5px; opacity:0.75; margin-top:3px;'>Bruto: R$ {fmt_num(bruto_jcp_ano)} · IR: R$ {fmt_num(ir_jcp_anual_sim)}</div>"
                    "</div>"
                    if frac_jcp > 0.005
                    else ""
                )
                div_ir_desc = f"IR 10%: R$ {fmt_num(ir_div_anual_sim)}" if aplica_ir_div_50k else "Isento (≤ R$ 50k/mês)"
                col_div_det = (
                    "<div style='padding:2px 14px; border-right:1px solid rgba(255,255,255,0.09);'>"
                    f"<div style='font-size:12px; font-weight:600; color:rgba(226,232,240,0.85); display:flex; align-items:center; gap:6px;'><span style='color:#22c55e;'>●</span><span>Dividendos ({fmt_num(frac_div * 100.0, 1)}%)</span></div>"
                    f"<div style='font-size:17px; font-weight:800; color:#4ade80; margin-top:4px;'>Líq. R$ {fmt_num(liq_div_ano)}/ano</div>"
                    f"<div style='font-size:11.5px; opacity:0.75; margin-top:3px;'>Bruto: R$ {fmt_num(bruto_div_ano)} · {div_ir_desc}</div>"
                    "</div>"
                    if frac_div > 0.005
                    else ""
                )

                banner_cdb_rp = ""
                if cap_cdb_225 and cap_cdb_225 > 0:
                    diff_cap_rp = custo_total_nec - cap_cdb_225
                    if diff_cap_rp <= 0:
                        banner_cdb_rp = (
                            "<div style='background:linear-gradient(90deg, rgba(34,197,94,0.18) 0%, rgba(11,29,21,0.94) 65%, rgba(34,197,94,0.14) 100%); "
                            "border:1px solid rgba(34,197,94,0.46); border-radius:12px; padding:12px 16px; display:flex; align-items:center; gap:14px; box-sizing:border-box;'>"
                            "<div style='width:38px; height:38px; border-radius:50%; background:rgba(34,197,94,0.18); border:1px solid rgba(74,222,128,0.50); "
                            "display:flex; align-items:center; justify-content:center; font-size:18px; flex-shrink:0;'>💡</div>"
                            "<div style='width:2px; height:24px; background:rgba(74,222,128,0.55); border-radius:2px; flex-shrink:0;'></div>"
                            f"<div style='font-size:13px; line-height:1.45; color:#ecfdf5;'>Pelo yield líquido atual de <strong>{html.escape(ticker)}</strong>, você precisa de "
                            f"<strong style='color:#4ade80;'>R$ {fmt_num(abs(diff_cap_rp))} a menos</strong> que em um CDB 100% DI (1 mês, IR de 22,5%, base 30/365d) para receber R$ {fmt_num(meta_mensal)}/mês líquidos.</div>"
                            "</div>"
                        )
                    else:
                        banner_cdb_rp = (
                            "<div style='background:linear-gradient(90deg, rgba(245,158,11,0.18) 0%, rgba(28,20,8,0.94) 65%, rgba(245,158,11,0.14) 100%); "
                            "border:1px solid rgba(245,158,11,0.48); border-radius:12px; padding:12px 16px; display:flex; align-items:center; gap:14px; box-sizing:border-box;'>"
                            "<div style='width:38px; height:38px; border-radius:50%; background:rgba(245,158,11,0.18); border:1px solid rgba(251,191,36,0.50); "
                            "display:flex; align-items:center; justify-content:center; font-size:18px; flex-shrink:0;'>💡</div>"
                            "<div style='width:2px; height:24px; background:rgba(251,191,36,0.55); border-radius:2px; flex-shrink:0;'></div>"
                            f"<div style='font-size:13px; line-height:1.45; color:#fef3c7;'>Hoje, um <strong>CDB 100% DI</strong> exige "
                            f"<strong style='color:#fbbf24;'>R$ {fmt_num(diff_cap_rp)} a menos</strong> de capital inicial que <strong>{html.escape(ticker)}</strong> "
                            "(1 mês, já descontando 22,5% de IR, base 30/365d); porém ações tendem a reajustar proventos pela inflação no longo prazo.</div>"
                            "</div>"
                        )

                st.markdown(
                    "<div style='display:flex; flex-direction:column; gap:12px; margin:4px 0 14px 0; width:100%; box-sizing:border-box;'>"
                    "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:16px; align-items:stretch;'>"
                    "<div style='background:linear-gradient(145deg, rgba(37,99,235,0.22) 0%, rgba(11,22,46,0.95) 100%); border:1px solid rgba(59,130,246,0.52); "
                    "border-radius:12px; padding:15px 17px; box-shadow:0 4px 16px rgba(37,99,235,0.10); display:flex; flex-direction:column; justify-content:space-between; height:100%; box-sizing:border-box;'>"
                    "<div style='display:flex; align-items:center; gap:14px;'>"
                    "<div style='width:52px; height:52px; border-radius:50%; background:rgba(59,130,246,0.18); border:1.5px solid rgba(96,165,250,0.65); "
                    "box-shadow:0 0 14px rgba(59,130,246,0.25); display:flex; align-items:center; justify-content:center; font-size:24px; flex-shrink:0;'>📈</div>"
                    "<div style='min-width:0;'>"
                    "<div style='font-size:13px; font-weight:600; color:rgba(226,232,240,0.88);'>Ações Necessárias</div>"
                    f"<div style='font-size:26px; font-weight:800; color:#38bdf8; line-height:1.15; margin-top:2px;'>{fmt_num(qtd_acoes_nec, 0)} ações</div>"
                    "</div>"
                    "</div>"
                    "<div style='border-top:1px solid rgba(255,255,255,0.10); margin:10px 0 8px 0;'></div>"
                    f"<div style='font-size:11.5px; opacity:0.84; text-align:center; line-height:1.35;'>{sub_acoes_rp}</div>"
                    "</div>"
                    f"<div style='background:{acao_inv_bg}; border:1px solid {acao_inv_bd}; border-radius:12px; padding:15px 17px; "
                    "display:flex; flex-direction:column; justify-content:space-between; height:100%; box-sizing:border-box;'>"
                    "<div style='display:flex; align-items:center; gap:14px;'>"
                    f"<div style='width:52px; height:52px; border-radius:50%; background:{acao_ic_bg}; border:1.5px solid {acao_ic_bd}; "
                    f"box-shadow:0 0 14px {acao_ic_sh}; display:flex; align-items:center; justify-content:center; font-size:24px; flex-shrink:0;'>🪙</div>"
                    "<div style='min-width:0;'>"
                    "<div style='font-size:13px; font-weight:600; color:rgba(226,232,240,0.88);'>Total a Investir na Ação</div>"
                    f"<div style='font-size:26px; font-weight:800; color:{acao_inv_fg}; line-height:1.15; margin-top:2px;'>R$ {fmt_num(custo_total_nec)}</div>"
                    "</div>"
                    "</div>"
                    "<div style='border-top:1px solid rgba(255,255,255,0.10); margin:10px 0 8px 0;'></div>"
                    f"<div style='font-size:11.5px; opacity:0.84; text-align:center; line-height:1.35;'>Cotação: R$ {fmt_num(cot_sim)} · {yield_rp_txt} · {nota_ir_acao_rp}</div>"
                    "</div>"
                    f"{card_selic_rp}"
                    "</div>"
                    "<div style='background:linear-gradient(135deg, rgba(30,58,138,0.15) 0%, rgba(13,20,36,0.95) 100%); border:1px solid rgba(59,130,246,0.34); border-radius:12px; padding:14px 18px; box-sizing:border-box;'>"
                    "<div style='display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; padding-bottom:10px; border-bottom:1px solid rgba(255,255,255,0.09); margin-bottom:12px;'>"
                    f"<div style='font-size:13.5px; font-weight:700; color:#f8fafc;'>⚖️ Detalhamento Tributário — {html.escape(ticker)}<span style='font-size:12px; font-weight:500; opacity:0.68;'>{fonte_det_txt}</span></div>"
                    f"<span style='padding:3px 11px; border-radius:999px; font-size:11.5px; font-weight:700; {perfil_badge_css}'>{perfil_badge_lbl}</span>"
                    "</div>"
                    "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:8px; align-items:center;'>"
                    "<div style='padding:2px 14px 2px 2px; border-right:1px solid rgba(255,255,255,0.09);'>"
                    "<div style='font-size:12px; font-weight:600; color:rgba(226,232,240,0.85); display:flex; align-items:center; gap:6px;'><span style='color:#3b82f6;'>●</span><span>Bruto no ano</span></div>"
                    f"<div style='font-size:17px; font-weight:800; color:#f8fafc; margin-top:4px;'>R$ {fmt_num(bruto_anual_sim)}/ano</div>"
                    f"<div style='font-size:11.5px; opacity:0.75; margin-top:3px;'>{fmt_num(qtd_acoes_nec, 0)} ações × R$ {fmt_num(dpa_base_sim, 4)}</div>"
                    "</div>"
                    f"{col_jcp_det}"
                    f"{col_div_det}"
                    "<div style='padding:2px 2px 2px 14px;'>"
                    "<div style='font-size:12px; font-weight:600; color:#4ade80; display:flex; align-items:center; gap:6px;'><span>✅</span><span>Líquido que cai na conta</span></div>"
                    f"<div style='font-size:18px; font-weight:800; color:#4ade80; margin-top:4px;'>R$ {fmt_num(liq_anual_sim / 12.0)}/mês</div>"
                    f"<div style='font-size:11.5px; opacity:0.80; margin-top:3px;'>R$ {fmt_num(liq_anual_sim)}/ano · IR total: R$ {fmt_num(ir_total_anual_sim)}</div>"
                    "</div>"
                    "</div>"
                    "</div>"
                    f"{banner_cdb_rp}"
                    "</div>",
                    unsafe_allow_html=True,
                )

            if dpa_base_sim > 0.0 and st.session_state.get("usuario_email") and st.session_state.get("lancamentos"):
                pos_usr_rx = consolidar_carteira_por_ativo(st.session_state["lancamentos"])
                if ticker in pos_usr_rx and pos_usr_rx[ticker]["qtd"] > 0:
                    qtd_pos_rx = float(pos_usr_rx[ticker]["qtd"])
                    pct_meta_rx = (qtd_pos_rx / qtd_acoes_nec) * 100.0 if qtd_acoes_nec > 0 else 0.0
                    qtd_pos_fmt = int(qtd_pos_rx) if qtd_pos_rx.is_integer() else qtd_pos_rx
                    st.progress(min(1.0, max(0.0, pct_meta_rx / 100.0)))
                    st.markdown(
                        f"🎯 Você já possui **{fmt_num(qtd_pos_fmt, 0)} ações** "
                        f"(**{fmt_num(pct_meta_rx, 1)}%** da sua meta alcançada nesta empresa!)."
                    )

        with st.expander(f"📅 :blue-background[**{ticker}**] — Sazonalidade de Proventos & 🛡️ Checklist Buy & Hold · clique para minimizar/maximizar", expanded=expandir_padrao):
            meses_nomes = ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"]
            meses_pag = set(base_ativo.get("meses_dividendos") or [])
            pilulas_meses = []
            for idx_m, nome_m in enumerate(meses_nomes, start=1):
                if idx_m in meses_pag:
                    pilulas_meses.append(
                        "<div style='padding:9px 6px; border-radius:8px; font-size:12.5px; font-weight:700; "
                        "background:linear-gradient(145deg, rgba(22,163,74,0.28) 0%, rgba(11,34,21,0.92) 100%); "
                        "border:1px solid rgba(34,197,94,0.55); color:#e2e8f0; display:flex; align-items:center; justify-content:center; gap:7px;'>"
                        "<span style='width:8px; height:8px; border-radius:50%; background:#22c55e; box-shadow:0 0 6px #22c55e; flex-shrink:0;'></span>"
                        f"<span>{nome_m}</span>"
                        "</div>"
                    )
                else:
                    pilulas_meses.append(
                        "<div style='padding:9px 6px; border-radius:8px; font-size:12.5px; font-weight:600; "
                        "background:rgba(255,255,255,0.035); border:1px solid rgba(148,163,184,0.16); color:rgba(203,213,225,0.72); "
                        "display:flex; align-items:center; justify-content:center; gap:7px;'>"
                        "<span style='width:8px; height:8px; border-radius:50%; background:rgba(148,163,184,0.55); flex-shrink:0;'></span>"
                        f"<span>{nome_m}</span>"
                        "</div>"
                    )
            saz_nota_txt = (
                "Meses em que a empresa historicamente costuma pagar proventos (últimos 4 anos)."
                if meses_pag
                else "Meses em que a empresa historicamente costuma pagar proventos (sem registros recentes no Yahoo Finance)."
            )
            logo_saz_bh = html_logo_ativo(ticker, logo_fb_rx, size=34, radius=8)

            eh_bco_bh = bool(base_ativo.get("eh_banco_seg", False))
            roe_bh = base_ativo.get("roe")
            ml_bh = base_ativo.get("marg_liq")
            div_bh = base_ativo.get("div_brut_patrim")
            pl_bh = base_ativo.get("pl")
            liq2m_bh = float(base_ativo.get("liq_2m") or 0.0)
            consec_bh = int(base_ativo.get("anos_divs_consec") or base_ativo.get("anos_hist") or 0)
            graham_bh = base_ativo.get("graham")
            bazin_bh = base_ativo.get("pt_bazin")

            c1_ok = (roe_bh is not None and roe_bh >= 10.0) if eh_bco_bh else (roe_bh is not None and roe_bh >= 12.0)
            c1_det = f"ROE: {fmt_num(roe_bh, 1)}%" if roe_bh is not None else "ROE: N/D"

            c2_ok = (
                (ml_bh is not None and ml_bh >= 10.0)
                or (eh_bco_bh and (ml_bh is None or ml_bh == 0.0 or ml_bh >= 5.0) and (roe_bh is not None and roe_bh >= 10.0) and (pl_bh is None or pl_bh > 0.0) and liq2m_bh >= 1_000_000)
            )
            c2_det = "Banco grande" if (eh_bco_bh and (ml_bh is None or ml_bh == 0.0)) else (f"Margem Líq: {fmt_num(ml_bh, 1)}%" if ml_bh is not None else "Margem: N/D")

            c3_ok = True if eh_bco_bh else (div_bh is not None and div_bh <= 1.5)
            c3_det = "OK" if eh_bco_bh else (f"Dív/PL: {fmt_num(div_bh)}x" if div_bh is not None else "Dívida: N/D")

            c4_ok = consec_bh > 3
            c4_det = f"{consec_bh} ano" if consec_bh == 1 else f"{consec_bh} anos"

            abaixo_gr = cot_sim > 0 and graham_bh is not None and graham_bh > 0 and cot_sim < float(graham_bh)
            abaixo_bz = cot_sim > 0 and bazin_bh is not None and bazin_bh > 0 and cot_sim < float(bazin_bh)
            c5_ok = abaixo_gr or abaixo_bz
            tetos_ok = [x for x in ("Graham" if abaixo_gr else "", "Bazin" if abaixo_bz else "") if x]
            c5_det = f"Abaixo de {', '.join(tetos_ok)}" if tetos_ok else "Acima dos tetos"

            criterios_bh = [
                ("Lucratividade", "ROE ≥ 12% ou ≥ 10% bancos", c1_ok, c1_det),
                ("Margem Líquida Saudável", "≥ 10% ou Banco grande", c2_ok, c2_det),
                ("Dívida Sob Controle", "Dív/PL ≤ 1,5x ou Banco", c3_ok, c3_det),
                ("Histórico de Dividendos", "> 3 anos consecutivos", c4_ok, c4_det),
                ("Margem de Segurança", "< Graham ou Bazin", c5_ok, c5_det),
            ]
            nota_bh = sum(1 for _, _, ok_c, _ in criterios_bh if ok_c)
            stars_html = (
                "<span style='display:inline-flex; align-items:center; gap:2px; font-size:19px; line-height:1;'>"
                + ("<span style='color:#fbbf24; text-shadow:0 0 8px rgba(251,191,36,0.35);'>★</span>" * nota_bh)
                + ("<span style='color:rgba(148,163,184,0.45);'>☆</span>" * (5 - nota_bh))
                + "</span>"
            )
            selos_bh = {
                5: "Empresa Fortaleza / Grau de Investimento",
                4: "Ótima Qualidade Buy & Hold",
                3: "Qualidade Intermediária (Acompanhar)",
                2: "Atenção aos Fundamentos",
                1: "Perfil Frágil para Buy & Hold",
                0: "Alto Risco / Fora dos Critérios",
            }
            linhas_bh_html = []
            for idx_bh, (tit_c, regra_c, ok_c, det_c) in enumerate(criterios_bh):
                ic_bg = "#16a34a" if ok_c else "#dc2626"
                ic_sym = "✓" if ok_c else "✕"
                pill_css = (
                    "background:rgba(34,197,94,0.18); color:#4ade80; border:1px solid rgba(34,197,94,0.38);"
                    if ok_c
                    else "background:rgba(239,68,68,0.18); color:#f87171; border:1px solid rgba(239,68,68,0.38);"
                )
                row_bd = "border-bottom:1px solid rgba(255,255,255,0.06);" if idx_bh < len(criterios_bh) - 1 else ""
                linhas_bh_html.append(
                    f"<div style='display:flex; justify-content:space-between; align-items:center; gap:10px; padding:7px 0; {row_bd}'>"
                    "<div style='display:flex; align-items:center; gap:9px; min-width:0; font-size:13px; line-height:1.3;'>"
                    f"<span style='width:20px; height:20px; border-radius:50%; background:{ic_bg}; color:#ffffff; font-size:11.5px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>{ic_sym}</span>"
                    f"<span style='color:#f1f5f9;'><strong>{html.escape(tit_c)}</strong> <span style='opacity:0.72; font-size:12px;'>({html.escape(regra_c)})</span></span>"
                    "</div>"
                    f"<span style='padding:3px 10px; border-radius:6px; font-size:11.5px; font-weight:700; white-space:nowrap; flex-shrink:0; {pill_css}'>{html.escape(det_c)}</span>"
                    "</div>"
                )

            card_bh_saz_style = (
                "background:linear-gradient(145deg, rgba(30,58,138,0.16) 0%, rgba(12,19,34,0.95) 100%); "
                "border:1px solid rgba(59,130,246,0.36); border-radius:12px; padding:16px 18px; "
                "display:flex; flex-direction:column; justify-content:space-between; height:100%; box-sizing:border-box;"
            )
            st.markdown(
                "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:16px; align-items:stretch; margin:2px 0 14px 0;'>"
                f"<div style='{card_bh_saz_style}'>"
                "<div>"
                "<div style='display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:14px;'>"
                "<div style='display:flex; align-items:center; gap:10px; min-width:0;'>"
                f"{logo_saz_bh}"
                f"<div style='font-size:16.5px; font-weight:800; color:#f8fafc; line-height:1.2;'>Sazonalidade de Proventos — <span style='color:#facc15;'>{html.escape(ticker)}</span></div>"
                "</div>"
                "<span style='font-size:20px; opacity:0.85; flex-shrink:0;'>📅</span>"
                "</div>"
                "<div style='display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin-bottom:14px;'>"
                + "".join(pilulas_meses)
                + "</div>"
                "</div>"
                "<div style='background:rgba(30,58,138,0.15); border:1px solid rgba(59,130,246,0.30); border-radius:9px; padding:9px 12px; "
                "display:flex; align-items:center; gap:10px; font-size:12px; color:rgba(226,232,240,0.90); line-height:1.35;'>"
                "<span style='width:20px; height:20px; border-radius:50%; background:#2563eb; color:#ffffff; font-size:11.5px; font-weight:800; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;'>i</span>"
                f"<span>{html.escape(saz_nota_txt)}</span>"
                "</div>"
                "</div>"
                f"<div style='{card_bh_saz_style}'>"
                "<div>"
                "<div style='display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:10px;'>"
                "<div style='display:flex; align-items:center; gap:9px; min-width:0;'>"
                "<span style='font-size:20px; flex-shrink:0;'>🛡️</span>"
                f"<div style='font-size:16.5px; font-weight:800; color:#f8fafc; line-height:1.2;'>Checklist Buy &amp; Hold — <span style='color:#facc15;'>{html.escape(ticker)}</span></div>"
                "</div>"
                "<span style='font-size:18px; opacity:0.85; flex-shrink:0;'>📈</span>"
                "</div>"
                "<div style='display:flex; align-items:center; flex-wrap:wrap; gap:10px; padding-bottom:10px; margin-bottom:6px; border-bottom:1px solid rgba(255,255,255,0.10);'>"
                f"{stars_html}"
                "<span style='opacity:0.28;'>|</span>"
                f"<span style='font-size:14px; color:#f1f5f9;'><strong>{nota_bh}/5</strong> — <span style='opacity:0.90;'>{html.escape(selos_bh[nota_bh])}</span></span>"
                "</div>"
                + "".join(linhas_bh_html)
                + "</div>"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )


def calcular_graham(lpa, vpa, roe, eh_ciclica: bool = False) -> float | None:
    """Graham ajustado pelo ROE (Ke 14%). ROE alto não infla o justo (o VPA já está na raiz);
    ROE baixo continua penalizando. Cíclicas: teto 1,0 (sem prêmio por lucro de pico)."""
    if lpa is None or vpa is None or float(lpa) <= 0 or float(vpa) <= 0:
        return None
    teto = 1.0 if eh_ciclica else 1.15
    f = max(0.40, min(teto, float(roe) / 14.0)) if roe is not None else 1.0
    return math.sqrt(22.5 * float(lpa) * float(vpa) * f)


def calc_ms(preco_calc: float | None, cotacao: float) -> float | None:
    if preco_calc is None or preco_calc <= 0:
        return None
    return ((preco_calc - cotacao) / preco_calc) * 100


def html_preco_ms(preco_calc: float | None, cotacao: float, sufixo: str = "") -> str:
    if preco_calc is None or preco_calc <= 0:
        return "<span style='opacity:0.55;'>—</span>"
    ms = calc_ms(preco_calc, cotacao)
    ms_rnd = round(float(ms), 1)
    if ms_rnd > 0:
        sinal, cor, status = "+", "#22c55e", "🟢 (abaixo)"
    elif ms_rnd < 0:
        sinal, cor, status = "", "#ef4444", "🔴 (acima)"
    else:
        sinal, cor, status = "", "#ffffff", "⚪ (no teto)"
    return (
        f"<strong>R$ {fmt_num(preco_calc)}{sufixo}</strong><br>"
        f"<span style='color:{cor}; font-weight:600; white-space:nowrap;'>"
        f"{sinal}{fmt_num(ms, 1)}% {status}</span>"
    )


_CONCESSOES_TRANSP_RAIZ = {"ECOR", "RAIL", "MOTV", "CCRO", "STBP", "TPIS", "HBSA"}


def mapear_trilha(setor: str, subsetor: str = "", segmento: str = "", ticker: str = "") -> str:
    s = _norm_txt(f"{setor} {subsetor} {segmento}")
    tk4 = str(ticker or "").strip().upper()[:4]
    if any(b in s for b in ("banco", "intermediarios financeiros", "previdencia", "seguro", "servicos financeiros")):
        return "FINANCEIRO"
    if any(u in s for u in ("utilidade publica", "energia", "eletric", "saneamento", "agua", "transmiss", "rodovia", "porto", "ferrovia", "concess")) or (re.search(r"\bgas\b", s) and "petroleo" not in s):
        return "CONCESSOES_UTILITIES"
    if "transporte" in s:
        return "CONCESSOES_UTILITIES" if tk4 in _CONCESSOES_TRANSP_RAIZ else "GERAL_VAREJO_TECH_IND"
    if any(c in s for c in ("petroleo", "biocombustiveis", "mineracao", "siderurgia", "metalurgia", "madeira e papel", "papel e celulose", "celulose", "agropecuaria", "commodit")):
        return "COMMODITIES_CICLICAS"
    if any(r in s for r in ("construcao civil", "incorporac", "exploracao de imoveis", "imobiliari")):
        return "REAL_ESTATE"
    return "GERAL_VAREJO_TECH_IND"


MIN_ANOS_DIVIDENDOS = 3


def _interp(x, pontos) -> float:
    """Interpolação linear por pontos (x, y) com x crescente. Substitui degraus: evita que o ranking salte por centavos."""
    x = float(x)
    if x <= pontos[0][0]:
        return float(pontos[0][1])
    for (x0, y0), (x1, y1) in zip(pontos, pontos[1:]):
        if x <= x1:
            return float(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
    return float(pontos[-1][1])


def _teto_suave(score: float, teto: float, faixa: float = 8.0) -> float:
    """Limita o score ao teto do selo sem criar empates: comprime [teto-faixa, 100] em [teto-faixa, teto]."""
    piso = teto - faixa
    if score <= piso:
        return score
    return piso + (score - piso) * faixa / (100.0 - piso)


def calcular_score(d: dict, pt_med: float | None, pt_proj: float | None, pt_bazin: float | None, graham: float | None) -> dict:
    cot = float(d.get("cotacao") or 0.0)
    setor_str = str(d.get("setor_oficial") or d.get("setor_nome") or d.get("setor") or "")
    trilha = d.get("trilha") or mapear_trilha(setor_str, str(d.get("subsetor") or ""), str(d.get("segmento") or ""), ticker=str(d.get("ticker") or ""))
    eh_banco_seg = (trilha == "FINANCEIRO") or bool(d.get("eh_banco_seg", False))
    eh_utilities = (trilha == "CONCESSOES_UTILITIES")
    eh_ciclica = (trilha == "COMMODITIES_CICLICAS")
    eh_real_estate = (trilha == "REAL_ESTATE")
    eh_transmissora = bool(d.get("eh_transmissora", False))

    pl = d.get("pl")
    pvp = d.get("pvp")
    lpa = d.get("lpa")
    vpa = d.get("vpa")
    roe = d.get("roe")
    roic = d.get("roic")
    marg_liq = d.get("marg_liq")
    marg_ebit = d.get("marg_ebit")
    marg_bruta = d.get("marg_bruta")
    ev_ebitda = d.get("ev_ebitda")
    liq_corr = d.get("liq_corr")
    div_brut_patrim = d.get("div_brut_patrim")
    div_liq_ebitda = d.get("div_liq_ebitda")
    div_liq_fco = d.get("div_liq_fco")
    cresc_rec_5a = d.get("cresc_rec_5a")
    cresc_lucro_5a = d.get("cresc_lucro_5a")
    fcf_yield = d.get("fcf_yield")

    dy_12m = float(d.get("dy_12m") or 0.0)
    dpa_12m_v = float(d.get("dpa_12m") or 0.0)
    dpa_med_5a = float(d.get("dpa_med_6a") or 0.0)
    dpa_base = float(d.get("dpa_base") or (min(dpa_12m_v, dpa_med_5a * 1.25) if (dpa_12m_v > 0 and dpa_med_5a > 0) else dpa_12m_v))
    anos_hist = int(d.get("anos_hist") or 0)
    anos_divs_consec = int(d.get("anos_divs_consec") or anos_hist or 0)
    pt_mult_justo = d.get("pt_mult_justo")

    ifr_14 = d.get("ifr_14")
    mm20 = d.get("mm20")
    mm50 = d.get("mm50")
    mm200 = d.get("mm200")
    mm20_incl_pos = d.get("mm20_incl_pos")
    dist_mm20_pct = d.get("dist_mm20_pct")
    dist_mm50_pct = d.get("dist_mm50_pct")
    dist_mm200_pct = d.get("dist_mm200_pct")
    dist_max_52s_pct = d.get("dist_max_52s_pct")
    razao_volume = d.get("razao_volume")
    ret_5d_pct = d.get("ret_5d_pct")
    var_dia_pct = d.get("var_dia_pct")
    forca_rel_ibov = d.get("forca_rel_ibov_30d")

    news_score = float(d.get("news_score") or 0.0)
    news_resumo = str(d.get("news_resumo") or "⚪ Neutro")
    news_tem_rj = bool(d.get("news_tem_rj", False)) or ("/ RJ" in news_resumo)

    # Transmissoras elétricas: prioriza FCO/EBITDA regulatório para endividamento
    div_liq_efetiva = div_liq_ebitda
    if eh_transmissora and div_liq_fco is not None and div_liq_fco >= 0:
        div_liq_efetiva = min(div_liq_ebitda, div_liq_fco) if div_liq_ebitda is not None else div_liq_fco
    if eh_transmissora and div_liq_efetiva is not None:
        # EBITDA contábil de transmissoras é subestimado (ativo de contrato da receita regulada): desconta 1,5x
        div_liq_efetiva = max(0.0, float(div_liq_efetiva) - 1.5)

    # Se Dív.Líq/EBITDA diverge fisicamente do EV/EBITDA (erro entre fontes/trimestre), estima teto coerente p/ trava
    div_liq_para_trava = div_liq_efetiva
    if (
        (not eh_banco_seg)
        and div_liq_efetiva is not None
        and ev_ebitda is not None
        and float(ev_ebitda) > 0.0
        and float(div_liq_efetiva) > 1.1 * float(ev_ebitda) + 0.5
    ):
        if pvp is not None and float(pvp) > 0.0 and div_brut_patrim is not None and float(div_brut_patrim) >= 0.0:
            div_est = float(ev_ebitda) * (float(div_brut_patrim) / (float(pvp) + float(div_brut_patrim)))
            div_liq_para_trava = min(float(div_liq_efetiva), div_est * 1.25)
        else:
            div_liq_para_trava = None
    # Dív.Bruta/PL > 3x só é crítica quando o Dív.Líq/EBITDA não a desmente (arrendadoras, varejo IFRS 16 e concessões têm PL pequeno)
    alav_dpl_critica = bool(
        (not eh_banco_seg)
        and (not eh_utilities)
        and div_brut_patrim is not None
        and float(div_brut_patrim) > 3.0
        and (
            float(div_liq_para_trava) > 3.5
            if div_liq_para_trava is not None
            else (roe is None or float(roe) < 12.0)
        )
    )

    # === 0.1) DIVIDENDO RECORRENTE ===
    historico_div_ok = anos_hist >= MIN_ANOS_DIVIDENDOS
    if historico_div_ok and dpa_med_5a > 0 and cot > 0:
        dy_rec = min(dy_12m, (dpa_base / cot) * 100.0)
    else:
        # Sem 3 anos de histórico não há como saber se o provento se repete
        dy_rec = min(dy_12m, 12.0) * 0.6

    # === 1) VALUATION ROBUSTO: TRIPÉ DE MÉTODOS INDEPENDENTES + MS ===
    bazin_no_tripe = (
        pt_bazin
        if (
            historico_div_ok
            and pt_bazin is not None
            and (roe is None or roe > 0.0)
            and not (cot > 0.0 and float(pt_bazin) < cot * 0.15 and dy_12m < 1.5)
        )
        else None
    )
    # Graham com lucro deprimido (ROE < 4%) gera preço justo irreal: fica fora do tripé
    graham_no_tripe = None if (roe is not None and roe < 4.0) else graham
    ms_bruta = None
    pts_tripe = [float(x) for x in (bazin_no_tripe, graham_no_tripe, pt_mult_justo) if x is not None and float(x) > 0]
    n_metodos = len(pts_tripe)
    fator_confianca = 0.65 if n_metodos == 1 else (0.85 if n_metodos == 2 else 1.0)
    # Métodos muito divergentes indicam dado inconsistente (split, unidade, lucro ou provento atípico): reduz a confiança
    dispersao = (max(pts_tripe) / min(pts_tripe)) if n_metodos >= 2 else 1.0
    fator_confianca = min(
        fator_confianca,
        _interp(dispersao, ((2.5, 1.0), (3.5, 0.70), (4.5, 0.70), (5.5, 0.55), (7.5, 0.55), (8.5, 0.40))),
    )

    if pts_tripe and cot > 0:
        pts_ord = sorted(pts_tripe)
        if len(pts_ord) == 3:
            pt_justo_consolidado = pts_ord[1]
        elif len(pts_ord) == 2:
            m_lo, m_hi = pts_ord[0], pts_ord[1]
            # Média simples até 1,5x; o peso do método maior cai gradualmente até 35% em 2x
            peso_hi = _interp(m_hi / m_lo, ((1.5, 0.50), (2.0, 0.35)))
            pt_justo_consolidado = min((1.0 - peso_hi) * m_lo + peso_hi * m_hi, 1.50 * m_lo)
        else:
            pt_justo_consolidado = pts_ord[0]
        if eh_ciclica and bazin_no_tripe:
            # lucro de pico infla Graham/múltiplos: o justo não passa de 1,5x o que os dividendos sustentam
            pt_justo_consolidado = min(pt_justo_consolidado, 1.5 * float(bazin_no_tripe))
        ms_bruta_raw = ((pt_justo_consolidado - cot) / pt_justo_consolidado) * 100.0 if pt_justo_consolidado > 0 else -100.0
        ms_bruta = max(-200.0, ms_bruta_raw)
        ms_consolidada = max(-100.0, min(150.0, ms_bruta_raw))
        # Cíclicas: lucro de pico de ciclo infla o preço justo, então a margem só pontua até +35%
        ms_para_pts = max(-40.0, min(35.0 if eh_ciclica else 60.0, ms_consolidada))
        pts_ms = max(0.0, min(32.0, ((ms_para_pts + 40.0) / 100.0) * 32.0)) * fator_confianca
    else:
        pt_justo_consolidado = None
        ms_consolidada = None
        pts_ms = 0.0

    # === 2) FAIXA DE PREÇO DO MODELO: derivada do MESMO preço justo usado na margem de segurança ===
    # Assim a faixa, a MS e o veredito nunca se contradizem. Cíclicas exigem margem maior.
    mult_teto, mult_sobre = (0.75, 1.05) if eh_ciclica else (0.85, 1.15)
    if pt_justo_consolidado and pt_justo_consolidado > 0:
        preco_teto_modelo = pt_justo_consolidado * mult_teto
        preco_sobrepreco = pt_justo_consolidado * mult_sobre
    else:
        preco_teto_modelo = None
        preco_sobrepreco = None

    # === 2.1) ALERTAS DE QUALIDADE DOS DADOS (impedem veredito de compra e reduzem o Score LP) ===
    alertas_graves = []
    if dy_12m > 25.0:
        alertas_graves.append(f"DY de {fmt_num(dy_12m, 1)}% é extraordinário ou dado distorcido")
    if (not eh_banco_seg) and marg_liq is not None and marg_ebit is not None and (
        (marg_liq > 10.0 and marg_liq > max(marg_ebit, 0.0) * 1.5 and (marg_liq - marg_ebit) > 10.0)
        or (marg_liq > 25.0 and marg_ebit > 0.0 and marg_liq > marg_ebit * 1.20 and (marg_liq - marg_ebit) > 5.0)
    ):
        alertas_graves.append("lucro acima do resultado operacional (possível ganho não recorrente)")
    if eh_real_estate and div_liq_efetiva is not None and div_liq_efetiva > 6.0:
        alertas_graves.append(f"Dív.Líq/EBITDA de {fmt_num(div_liq_efetiva)}x muito alta")
    if (not eh_banco_seg) and div_liq_efetiva is not None and ev_ebitda is not None and ev_ebitda > 0 and div_liq_efetiva > ev_ebitda + 1.0:
        alertas_graves.append(f"Dív.Líq/EBITDA ({fmt_num(div_liq_efetiva)}x) incompatível com EV/EBITDA ({fmt_num(ev_ebitda)}x)")
    if (
        lpa is not None and float(lpa) > 0.0 and dpa_12m_v > float(lpa) * 1.10 and dy_12m > 3.0
        and not (eh_ciclica and dpa_med_5a > 0.0 and dpa_12m_v <= dpa_med_5a * 1.10)
    ):
        alertas_graves.append(
            f"DPA 12m (R$ {fmt_num(dpa_12m_v)}) acima do LPA (R$ {fmt_num(float(lpa))}): provento extraordinário ou dado distorcido"
        )

    split_susp = bool(d.get("split_suspeito"))
    if split_susp:
        alertas_graves.append("cotação divergente entre fontes (provável grupamento/desdobramento): múltiplos não confiáveis")

    # === 3) SCORE LONGO PRAZO: Val(55) + Rent(30) + Saúde(30) + News(5) = 120 brutos, comprimidos acima de 85 para caber em 0-100 ===
    if eh_banco_seg:
        pts_pvp_m = (max(0.0, min(6.0, ((2.2 - pvp) / 1.4) * 6.0)) + (1.5 if pvp <= 1.0 else 0.0)) if (pvp and pvp > 0) else 0.0
        pts_pl_m = max(0.0, min(7.5, ((16.0 - pl) / 12.0) * 7.5)) if (pl and pl > 0) else 0.0
        pts_mult = min(15.0, pts_pvp_m + pts_pl_m)
    elif eh_ciclica:
        pts_ev = max(0.0, min(7.5, ((8.0 - ev_ebitda) / 4.5) * 7.5)) if (ev_ebitda and ev_ebitda > 0) else 0.0
        pts_pl_m = max(0.0, min(4.5, ((15.0 - pl) / 11.0) * 4.5)) if (pl and pl > 0) else 0.0
        pts_pvp_m = max(0.0, min(3.0, ((2.2 - pvp) / 1.4) * 3.0)) if (pvp and pvp > 0) else 0.0
        pts_mult = min(15.0, pts_ev + pts_pl_m + pts_pvp_m)
    else:
        pts_pvp_m = (max(0.0, min(4.5, ((2.5 - pvp) / 1.5) * 4.5)) + (1.5 if pvp < 1.0 else 0.0)) if (pvp and pvp > 0) else 0.0
        pts_pl_m = max(0.0, min(6.0, ((20.0 - pl) / 15.0) * 6.0)) if (pl and pl > 0) else 0.0
        ev_lim = 11.0 if eh_utilities else 12.0
        pts_ev = max(0.0, min(3.0, ((ev_lim - ev_ebitda) / 6.0) * 3.0)) if (ev_ebitda and ev_ebitda > 0) else 0.0
        pts_mult = min(15.0, pts_pvp_m + pts_pl_m + pts_ev)

    if eh_ciclica and fcf_yield is not None:
        pts_div = min(8.0, min(4.8, (max(0.0, dy_rec) / 8.0) * 4.8) + max(0.0, min(3.2, (fcf_yield / 10.0) * 3.2)))
    elif dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        pts_div = 0.0
    else:
        pts_div = min(8.0, min(5.6, (max(0.0, dy_rec) / 8.0) * 5.6) + (min(2.4, (min(anos_hist, 5) / 5.0) * 2.4) if anos_hist > 0 else 0.0))
    # Empresa eficiente que reinveste (DY baixo, ROE alto): bônus com entrada gradual por ROE e DY
    if trilha == "GERAL_VAREJO_TECH_IND" and roe is not None:
        peso_reinv = _interp(roe, ((14.0, 0.0), (18.0, 1.0))) * _interp(dy_12m, ((2.5, 1.0), (3.5, 0.0)))
        if peso_reinv > 0.0:
            pts_reinv = min(8.0, (max(0.0, dy_rec) / 6.0) * 4.0 + (min(anos_hist, 5) / 5.0) * 2.4 + 2.4)
            pts_div += peso_reinv * max(0.0, pts_reinv - pts_div)
    # DY extremo costuma refletir lucro não recorrente ou preço em colapso: não é premiado como renda sustentável
    pts_div = min(pts_div, _interp(dy_12m, ((13.0, 8.0), (15.0, 3.2))))
    # Retorno abaixo do custo de capital: P/VP baixo e margem de segurança alta são menos confiáveis
    roe_ref_val = roe
    if roic is not None and not eh_banco_seg and (roe_ref_val is None or roic > roe_ref_val):
        roe_ref_val = roic
    fator_roe_val = 1.0 if (roe_ref_val is None or roe_ref_val >= 12.0) else max(0.50, roe_ref_val / 12.0)
    # O fator ROE incide só nos múltiplos: o preço justo (Graham e Múltiplo Justo) já é ajustado pelo ROE
    pts_val_lp = min(55.0, pts_ms + pts_mult * fator_roe_val + pts_div)

    # 3.2 Rentabilidade (30 pts) pelas 5 Trilhas
    if eh_banco_seg:
        pts_roe_lp = 0.0 if (roe is None or roe <= 0) else ((roe / 14.0) * 13.0 if roe <= 14.0 else min(20.0, 13.0 + ((roe - 14.0) / 8.0) * 7.0))
        cresc_lpa_ref = cresc_lucro_5a if cresc_lucro_5a is not None else cresc_rec_5a
        if cresc_lpa_ref is not None:
            pts_estab = max(1.0 if (pl and pl > 0) else 0.0, min(10.0, ((cresc_lpa_ref + 10.0) / 25.0) * 10.0))
        elif marg_liq is not None and marg_liq > 0.0:
            pts_estab = min(10.0, (marg_liq / 20.0) * 10.0)
        else:
            pts_estab = 6.5 if (pl and pl > 0 and roe and roe >= 10.0) else (3.5 if (pl and pl > 0) else 0.0)
        pts_rent_lp = min(30.0, pts_roe_lp + pts_estab)
    elif eh_utilities:
        pts_roic_lp = min(12.0, (roic / 15.0) * 12.0) if (roic and roic > 0) else (min(12.0, (roe / 18.0) * 12.0) if (roe and roe > 0) else 0.0)
        pts_roe_lp = min(10.0, (roe / 18.0) * 10.0) if (roe and roe > 0) else 0.0
        pts_me_lp = min(8.0, (marg_ebit / 30.0) * 8.0) if (marg_ebit and marg_ebit > 0) else (min(8.0, (marg_liq / 20.0) * 8.0) if (marg_liq and marg_liq > 0) else 0.0)
        pts_rent_lp = min(30.0, pts_roic_lp + pts_roe_lp + pts_me_lp)
    elif eh_ciclica:
        pts_roic_lp = min(16.0, (roic / 25.0) * 16.0) if (roic and roic > 0) else (min(16.0, (roe / 28.0) * 16.0) if (roe and roe > 0) else 0.0)
        pts_meb_lp = min(8.0, (marg_ebit / 35.0) * 8.0) if (marg_ebit and marg_ebit > 0) else (min(8.0, (marg_liq / 24.0) * 8.0) if (marg_liq and marg_liq > 0) else 0.0)
        pts_roe_lp = min(6.0, (roe / 28.0) * 6.0) if (roe and roe > 0) else 0.0
        pts_rent_lp = min(30.0, pts_roic_lp + pts_meb_lp + pts_roe_lp)
    elif eh_real_estate:
        pts_roe_lp = min(14.0, (roe / 22.0) * 14.0) if (roe and roe > 0) else 0.0
        mb_ref = marg_bruta if marg_bruta is not None else marg_ebit
        pts_mb_lp = min(8.0, (mb_ref / 40.0) * 8.0) if (mb_ref and mb_ref > 0) else 0.0
        if roic is not None and roic > 0:
            pts_roic_re = min(8.0, (roic / 14.0) * 8.0)
        elif marg_liq is not None and marg_liq > 0:
            pts_roic_re = min(8.0, (min(marg_liq, 25.0) / 22.0) * 8.0)
        else:
            pts_roic_re = 0.0
        pts_rent_lp = min(30.0, pts_roe_lp + pts_mb_lp + pts_roic_re)
    else:
        pts_roe_lp = min(12.0, (roe / 24.0) * 12.0) if (roe and roe > 0) else 0.0
        pts_roic_lp = min(10.0, (roic / 20.0) * 10.0) if (roic and roic > 0) else (min(10.0, (roe / 24.0) * 10.0) if (roe and roe > 0) else 0.0)
        pts_ml_lp = min(8.0, (marg_liq / 18.0) * 8.0) if (marg_liq and marg_liq > 0) else 0.0
        pts_rent_lp = min(30.0, pts_roe_lp + pts_roic_lp + pts_ml_lp)

    # 3.3 Saúde & Solvência (30 pts) pelas 5 Trilhas
    if eh_banco_seg:
        pts_prov = min(10.0, (min(anos_divs_consec, 8) / 8.0) * 10.0) if anos_divs_consec > 0 else 0.0
        # Só pontua receita aqui se o lucro já foi usado na estabilidade (a mesma série não conta duas vezes)
        cresc_b = cresc_rec_5a if cresc_lucro_5a is not None else None
        pts_cresc = max(0.0, min(10.0, ((cresc_b + 5.0) / 22.0) * 10.0)) if cresc_b is not None else 4.0
        if lpa is None:
            pts_solv = 5.0
        elif lpa <= 0.0 or (roe is not None and roe <= 0.0):
            pts_solv = 0.0
        elif dpa_12m_v <= 0.0:
            pts_solv = 4.0
        else:
            payout_b = dpa_12m_v / float(lpa)
            if 0.20 <= payout_b <= 0.90:
                pts_solv = 10.0
            elif payout_b < 0.20:
                pts_solv = 7.0
            elif payout_b <= 1.10:
                pts_solv = 5.0
            else:
                pts_solv = 2.0
        f_roe_b = max(0.45, min(1.0, float(roe) / 18.0)) if roe is not None else 0.75
        pts_saude_lp = min(30.0, ((pts_prov * 0.70 + pts_solv * 0.85) * f_roe_b) + (pts_cresc * 1.15))
    elif eh_utilities:
        if div_liq_efetiva is not None:
            pts_divida = 14.0 if div_liq_efetiva <= 1.8 else (14.0 - ((div_liq_efetiva - 1.8) / 1.7) * 5.0 if div_liq_efetiva <= 3.5 else (max(0.0, 9.0 - ((div_liq_efetiva - 3.5) / 1.0) * 9.0)))
        elif div_brut_patrim is not None:
            pts_divida = 14.0 if div_brut_patrim <= 1.2 else (9.0 if div_brut_patrim <= 3.0 else max(0.0, 9.0 - (div_brut_patrim - 3.0) * 4.0))
        else:
            pts_divida = 7.0
        pts_liq = (4.0 if liq_corr >= 1.4 else max(0.0, ((liq_corr - 0.7) / 0.7) * 4.0)) if liq_corr is not None else 2.0
        pts_marg_estab = 0.0
        if marg_ebit is not None and marg_ebit >= 24.0:
            pts_marg_estab += 7.0
        elif marg_ebit is not None and marg_ebit > 0.0:
            pts_marg_estab += (marg_ebit / 24.0) * 7.0
        elif roic is not None and roic >= 9.0:
            pts_marg_estab += 5.5
        pts_cresc_u = max(0.0, min(5.0, ((cresc_rec_5a + 5.0) / 22.0) * 5.0)) if cresc_rec_5a is not None else 2.5
        pts_saude_lp = min(30.0, pts_divida + pts_liq + pts_marg_estab + pts_cresc_u)
    elif eh_ciclica:
        if div_liq_efetiva is not None:
            pts_divida = 16.0 if div_liq_efetiva <= 0.8 else (16.0 - ((div_liq_efetiva - 0.8) / 1.7) * 6.0 if div_liq_efetiva <= 2.5 else max(0.0, 10.0 - ((div_liq_efetiva - 2.5) / 1.5) * 10.0))
        elif div_brut_patrim is not None:
            pts_divida = 16.0 if div_brut_patrim <= 0.6 else max(0.0, 16.0 - ((div_brut_patrim - 0.6) / 2.4) * 16.0)
        else:
            pts_divida = 8.0
        if fcf_yield is not None:
            pts_fcf_c = 10.0 if fcf_yield >= 10.0 else max(0.0, min(10.0, 2.5 + (fcf_yield / 10.0) * 7.5))
        elif roic is not None and roic > 0:
            pts_fcf_c = min(10.0, (roic / 18.0) * 8.0 + (2.0 if dy_12m >= 5.0 else 0.0))
        else:
            pts_fcf_c = 4.0
        pts_liq = (4.0 if liq_corr >= 1.3 else max(0.0, ((liq_corr - 0.60) / 0.70) * 4.0)) if liq_corr is not None else 2.0
        pts_saude_lp = min(30.0, pts_divida + pts_fcf_c + pts_liq)
    elif eh_real_estate:
        if div_brut_patrim is not None:
            pts_div_re = 15.0 if div_brut_patrim <= 0.3 else (15.0 - ((div_brut_patrim - 0.3) / 1.2) * 7.0 if div_brut_patrim <= 1.5 else max(0.0, 8.0 - (div_brut_patrim - 1.5) * 8.0))
        else:
            pts_div_re = 7.5
        if div_liq_efetiva is not None and div_liq_efetiva > 2.5:
            pts_div_re = max(0.0, pts_div_re - min(8.0, (div_liq_efetiva - 2.5) * 2.0))
        pts_liq_re = (8.0 if liq_corr >= 2.0 else max(0.0, ((liq_corr - 0.8) / 1.2) * 8.0)) if liq_corr is not None else 4.0
        pts_giro_re = max(0.0, min(7.0, ((cresc_rec_5a + 5.0) / 25.0) * 7.0)) if cresc_rec_5a is not None else 3.5
        pts_saude_lp = min(30.0, pts_div_re + pts_liq_re + pts_giro_re)
    else:
        if div_liq_efetiva is not None:
            pts_divida = 12.0 if div_liq_efetiva <= 0.8 else (12.0 - ((div_liq_efetiva - 0.8) / 2.2) * 7.0 if div_liq_efetiva <= 3.0 else max(0.0, 5.0 - ((div_liq_efetiva - 3.0) / 1.5) * 5.0))
        elif div_brut_patrim is not None:
            pts_divida = 12.0 if div_brut_patrim <= 0.4 else max(0.0, 12.0 - ((div_brut_patrim - 0.4) / 2.6) * 12.0)
        else:
            pts_divida = 6.0
        pts_liq = (8.0 if liq_corr >= 1.8 else max(0.0, ((liq_corr - 0.8) / 1.0) * 8.0)) if liq_corr is not None else 4.0
        pts_cresc = max(0.0, min(10.0, ((cresc_rec_5a + 5.0) / 25.0) * 10.0)) if cresc_rec_5a is not None else 4.0
        pts_saude_lp = min(30.0, pts_divida + pts_liq + pts_cresc)

    pts_news_lp = max(0.0, min(5.0, ((news_score + 10.0) / 20.0) * 5.0))
    score_lp_bruto = pts_val_lp + pts_rent_lp + pts_saude_lp + pts_news_lp

    # === 4) TRAVA ANTI-ARMADILHA (VALUE TRAP) ===
    armadilha_motivos = []
    if (not eh_banco_seg) and ((marg_liq is not None and marg_liq < 0) or (lpa is not None and lpa <= 0)):
        armadilha_motivos.append("prejuízo operacional (Margem Líq. / LPA ≤ 0)")
    if vpa is not None and float(vpa) <= 0:
        armadilha_motivos.append("patrimônio líquido negativo (VPA ≤ 0)")
    if roe is not None and roe <= 0:
        armadilha_motivos.append(f"destruição de capital (ROE {fmt_num(roe, 1)}%)")
    if div_liq_para_trava is not None and div_liq_para_trava > 4.5 and trilha in ("CONCESSOES_UTILITIES", "GERAL_VAREJO_TECH_IND", "COMMODITIES_CICLICAS"):
        if not (eh_transmissora and div_liq_fco is not None and div_liq_fco <= 4.5):
            armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x > 4,5x)")
    if eh_real_estate and div_liq_para_trava is not None and ((div_liq_para_trava > 6.5 and (roe is None or roe < 8.0)) or div_liq_para_trava > 15.0):
        armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x)")
    if alav_dpl_critica:
        armadilha_motivos.append(f"alavancagem perigosa (Dív/PL {fmt_num(div_brut_patrim)}x > 3,0x)")
    if news_tem_rj:
        armadilha_motivos.append("risco de falência / recuperação judicial")

    eh_value_trap = len(armadilha_motivos) > 0
    # Valuation instável (métodos divergindo > 5x) ou 2+ alertas graves: o LP não pode ocupar o topo do ranking
    teto_lp_instavel = None
    if dispersao > 4.5 and score_lp_bruto > 80.0:
        teto_lp_instavel = _interp(dispersao, ((4.5, score_lp_bruto), (5.5, 80.0)))
    if split_susp:
        teto_lp_instavel = 45.0 if teto_lp_instavel is None else min(teto_lp_instavel, 45.0)
    if len(alertas_graves) >= 2:
        teto_lp_instavel = 70.0 if teto_lp_instavel is None else min(teto_lp_instavel, 70.0)
    # Retorno sobre o patrimônio abaixo de 5% (pior que renda fixa) não sustenta LP no topo do ranking
    if roe is not None and 0.0 < float(roe) < 5.0:
        teto_lp_instavel = 62.0 if teto_lp_instavel is None else min(teto_lp_instavel, 62.0)
    if teto_lp_instavel is not None and score_lp_bruto > teto_lp_instavel:
        score_lp_bruto = teto_lp_instavel
    # Compressão suave acima de 85 (120 bruto -> 100): evita empates/saturação no topo sem alterar quem pontua até 85
    if score_lp_bruto > 85.0:
        score_lp_bruto = 85.0 + (score_lp_bruto - 85.0) * (15.0 / 35.0)
    fator_alerta = 1.0 if not alertas_graves else (0.92 if len(alertas_graves) == 1 else 0.85)
    score_lp = round((min(score_lp_bruto, 50.0) if eh_value_trap else min(100.0, score_lp_bruto)) * fator_alerta, 1)

    # === 5) SCORE CURTO PRAZO (0 a 100): IFR(45) + Médias(20) + Vol(15) + News(15) + IBOV(5) ===
    if mm20 is None and mm50 is None and mm200 is None:
        pts_medias = 10.0
    else:
        if dist_mm200_pct is None:
            pts_mm200 = 2.5
        else:
            pts_mm200 = _interp(dist_mm200_pct, ((-12.0, 0.0), (-8.0, 2.5), (-3.0, 5.0), (1.0, 8.0), (15.0, 8.0), (30.0, 2.0)))

        d50_calc = dist_mm50_pct if dist_mm50_pct is not None else (((cot / mm50) - 1.0) * 100.0 if (mm50 is not None and mm50 > 0 and cot > 0) else None)
        if d50_calc is None:
            pts_mm50_al = 3.0
        else:
            pts_mm50_al = _interp(d50_calc, ((-6.0, 1.5), (-2.0, 6.0), (8.0, 6.0), (19.25, 1.5)))

        if dist_mm20_pct is None:
            pts_mm20_tac = 3.0
        else:
            pts_mm20_tac = _interp(dist_mm20_pct, ((-5.5, 0.0), (-4.5, 3.0), (-3.0, 3.0), (-2.0, 6.0), (3.5, 6.0), (4.5, 3.0), (6.0, 3.0), (7.0, 0.0)))
            if mm20_incl_pos is False:
                pts_mm20_tac = min(3.0, pts_mm20_tac)

        pts_medias = min(20.0, pts_mm200 + pts_mm50_al + pts_mm20_tac)

    trava_ifr_mm200 = False
    if ifr_14 is not None:
        pts_ifr = _interp(ifr_14, (
            (18.5, 14.0), (30.0, 22.5), (38.0, 28.5), (44.0, 30.0), (50.0, 28.5),
            (68.0, 9.15), (72.0, 4.5), (85.0, 0.0),
        ))
        if mm200 is not None and mm200 > 0 and cot > 0 and cot < (mm200 * 0.95):
            ratio_m200 = cot / mm200
            teto_ifr_raw = 12.0 if ratio_m200 <= 0.85 else (12.0 + ((ratio_m200 - 0.85) / 0.10) * 18.0)
            if pts_ifr > teto_ifr_raw:
                pts_ifr = teto_ifr_raw
            if ratio_m200 < 0.90:
                trava_ifr_mm200 = True
        pts_ifr = pts_ifr * (45.0 / 30.0)
    else:
        pts_ifr = 22.5

    tits_news_txt = " ".join(_norm_txt(str(nt.get("titulo") or "")) for nt in (d.get("noticias_itens") or [])[:10])
    tem_follow_on_news = bool(re.search(r"follow-on|oferta (?:publica|subsequente)|block trade", tits_news_txt))

    trava_vol_dist = False
    if razao_volume is not None:
        # Intensidade da distribuição de 0 a 1 (gradual): maior sinal entre as três condições
        sinais = [0.0]
        if ret_5d_pct is not None:
            sinais.append(_interp(razao_volume, ((1.1, 0.0), (1.3, 1.0))) * _interp(-ret_5d_pct, ((1.0, 0.0), (3.0, 1.0))))
        if mm20 is not None and mm20 > 0 and cot > 0:
            abaixo_mm20 = (1.0 - cot / mm20) * 100.0
            if var_dia_pct is not None:
                sinais.append(_interp(-var_dia_pct, ((1.5, 0.0), (2.5, 1.0))) * _interp(abaixo_mm20, ((0.0, 0.0), (1.0, 1.0))))
            sinais.append(_interp(abaixo_mm20, ((2.0, 0.0), (4.0, 1.0))) * _interp(-news_score, ((0.0, 0.0), (1.0, 1.0))))
        intensidade_dist = max(sinais)
        trava_vol_dist = intensidade_dist >= 0.5

        topo_vol = 15.0 if ret_5d_pct is None else _interp(ret_5d_pct, ((-1.0, 9.0), (0.5, 15.0)))
        pts_vol = _interp(razao_volume, ((0.33, 3.0), (1.1, 10.1), (1.3, topo_vol)))
        if razao_volume >= 2.0 and tem_follow_on_news:
            pts_vol = min(pts_vol, 7.5)
        pts_vol = pts_vol * (1.0 - intensidade_dist) + 3.0 * intensidade_dist
    else:
        pts_vol = 7.5

    if forca_rel_ibov is not None:
        if -3.0 <= forca_rel_ibov <= 5.0:
            pts_ibov = 5.0
        elif forca_rel_ibov > 5.0:
            pts_ibov = max(1.5, 5.0 - (forca_rel_ibov - 5.0) * 0.4)
        else:
            pts_ibov = max(1.0, 5.0 - abs(forca_rel_ibov + 3.0) * 0.4)
    else:
        pts_ibov = 2.5

    pts_news_cp = max(0.0, min(15.0, ((news_score + 10.0) / 20.0) * 15.0))

    score_cp = round(min(100.0, pts_medias + pts_ifr + pts_vol + pts_ibov + pts_news_cp), 1)
    # === 5.1) AJUSTE DE CONFIANÇA: cobertura de dados e liquidez (evita topo do ranking com ativo ilíquido ou com dados faltantes) ===
    campos_cobertura = [pl, pvp, roe, lpa, vpa, ifr_14, mm200, razao_volume, pt_justo_consolidado]
    n_cob = sum(1 for v in campos_cobertura if v is not None)
    tem_alavancagem = eh_banco_seg or any(v is not None for v in (div_liq_ebitda, div_brut_patrim, liq_corr))
    n_cob += 1 if tem_alavancagem else 0
    cobertura_dados = n_cob / 10.0
    fator_cobertura = 0.78 + 0.22 * min(1.0, cobertura_dados)
    liq_raw = d.get("liq_2m")
    if liq_raw is None:
        fator_liquidez = 1.0
    else:
        liq_v = float(liq_raw or 0.0)
        if liq_v >= 5_000_000.0:
            fator_liquidez = 1.0
        elif liq_v >= 1_000_000.0:
            fator_liquidez = 0.95 + 0.05 * (math.log10(liq_v / 1_000_000.0) / math.log10(5.0))
        elif liq_v >= 100_000.0:
            fator_liquidez = 0.88 + 0.07 * math.log10(liq_v / 100_000.0)
        elif liq_v >= 10_000.0:
            fator_liquidez = 0.78 + 0.10 * math.log10(liq_v / 10_000.0)
        else:
            fator_liquidez = 0.72
    fator_ajuste = fator_cobertura * fator_liquidez
    # Queda profunda frente à máxima de 52s: o lucro dos últimos 12m ainda não mostra a deterioração que o preço antecipa
    fator_queda = 1.0
    if (not eh_value_trap) and dist_max_52s_pct is not None:
        fator_queda = _interp(dist_max_52s_pct, ((-65.0, 0.85), (-55.0, 0.92), (-50.0, 0.92), (-40.0, 1.0)))
    score_lp = round(score_lp * fator_ajuste * fator_queda, 1)
    score_cp = round(score_cp * fator_ajuste, 1)
    score_geral_bruto = (0.80 * score_lp) + (0.20 * score_cp)
    if mm200 is not None and mm200 > 0 and cot > 0 and ifr_14 is not None:
        score_geral_bruto *= _interp(cot / mm200, ((0.88, 0.95), (0.92, 1.0)))
    # Fundamento fraco limita o Geral; o limite se abre gradualmente entre LP 55 e 60
    score_geral = min(100.0, score_geral_bruto, score_lp + _interp(score_lp, ((55.0, 8.0), (60.0, 20.0))))
    if eh_value_trap:
        score_geral = min(score_geral, score_lp)
    score_geral = round(score_geral, 1)

    # === 6) ÁRVORE DE DECISÃO DOS VEREDITOS (SEQUÊNCIA EXATA) ===
    if (marg_liq is not None and marg_liq < 0) and trilha != "FINANCEIRO":
        veredito = "🔴 Crítico (Prejuízo Operacional)"
    elif (lpa is not None and lpa <= 0) and trilha != "FINANCEIRO":
        veredito = "🔴 Crítico (Prejuízo Operacional)"
    elif vpa is not None and float(vpa) <= 0:
        veredito = "🔴 Crítico (Destruição de Capital)"
    elif roe is not None and roe <= 0:
        veredito = "🔴 Crítico (Destruição de Capital)"
    elif div_liq_para_trava is not None and div_liq_para_trava > 4.5 and trilha in ("CONCESSOES_UTILITIES", "GERAL_VAREJO_TECH_IND", "COMMODITIES_CICLICAS") and not (eh_transmissora and div_liq_fco is not None and div_liq_fco <= 4.5):
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif eh_real_estate and div_liq_para_trava is not None and ((div_liq_para_trava > 6.5 and (roe is None or roe < 8.0)) or div_liq_para_trava > 15.0):
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif alav_dpl_critica:
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif news_tem_rj:
        veredito = "🔴 Crítico (Risco de Falência/RJ)"
    elif split_susp:
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif (ifr_14 is not None and ifr_14 >= 70.0) or (
        preco_sobrepreco is not None and cot > 0.0 and cot > float(preco_sobrepreco)
        and (ifr_14 is None or ifr_14 >= 58.0)
        and not (dist_max_52s_pct is not None and dist_max_52s_pct <= -10.0)
    ):
        veredito = "🟣 Esticado (Alerta Topo/Sobrepreço)"
    elif preco_sobrepreco is not None and cot > 0.0 and cot > float(preco_sobrepreco):
        veredito = "🟡 Regular (Acima do Valor Justo do Modelo)"
    elif score_lp >= 70.0 and (score_cp < 40.0 or (trava_ifr_mm200 and score_cp < 50.0)):
        veredito = "🟠 Indeciso (Aguardar Estabilização Técnica)"
    elif score_lp < 50.0 and score_cp >= 70.0:
        veredito = "🟠 Indeciso (Rali Sem Fundamento)"
    elif news_score <= -4.0:
        veredito = "🟠 Indeciso (Pressão de Notícias Negativas)"
    elif alertas_graves and score_geral >= 50.0 and score_lp >= 50.0:
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif (
        score_geral >= 72.0
        and score_lp >= 70.0
        and score_cp >= 50.0
        and not trava_ifr_mm200
        and n_metodos == 3
        and dispersao <= 5.0
        and roe is not None and roe >= 10.0
        and preco_teto_modelo is not None and cot <= float(preco_teto_modelo)
    ):
        veredito = "🟢 Excelente (Forte Atratividade)"
    elif score_geral >= 60.0 and score_lp >= 60.0:
        if pvp is not None and 0.0 < pvp <= 0.95 and roe is not None and roe >= 10.0 and pvp <= (roe / 14.0):
            veredito = "🔵 Bom (Desconto Patrimonial Real)"
        elif dy_rec >= 7.5:
            veredito = "🔵 Bom (Foco em Renda Passiva)"
        elif roe is not None and roe >= 16.0 and roic is not None and roic >= 12.0:
            veredito = "🔵 Bom (Empresa de Alta Eficiência)"
        else:
            veredito = "🔵 Bom (Retorno Equilibrado)"
    else:
        veredito = "🟡 Regular (Aguardar Melhor Ponto)"

    # O score que ordena o ranking não pode contradizer o selo. Compressão (não corte) preserva a ordem entre os ativos.
    for prefixo, teto_selo in (("🔴 Crítico", 45.0), ("🟣 Esticado", 64.0), ("🟡 Regular (Acima", 66.0), ("🟠 Indeciso", 71.0)):
        if veredito.startswith(prefixo):
            score_geral = _teto_suave(score_geral, teto_selo)
            break
    score_geral = round(score_geral, 1)

    # === 7) MOTIVOS EXPLICATIVOS ===
    motivos = []
    if fator_queda < 1.0:
        motivos.append(
            f"Score LP ×{fmt_num(fator_queda, 2)}: ação {fmt_num(abs(float(dist_max_52s_pct)), 0)}% abaixo da máxima de 52s "
            "(deterioração que os balanços ainda podem não refletir)"
        )
    if fator_ajuste < 0.97:
        motivos.append(f"ajuste de confiança ×{fmt_num(fator_ajuste, 2)} (cobertura de dados {fmt_num(cobertura_dados * 100.0, 0)}% / liquidez)")
    if eh_value_trap:
        motivos.append(f"⚠️ Trava Anti-Armadilha (teto LP 50): {', '.join(armadilha_motivos)}")
    if ms_consolidada is not None:
        if ms_consolidada >= 20:
            motivos.append(f"forte desconto consolidado ({ms_consolidada:+.1f}%)")
        elif ms_consolidada > 0:
            motivos.append(f"margem de segurança consolidada positiva ({ms_consolidada:+.1f}%)")
        else:
            motivos.append(f"negociada acima do preço justo consolidado ({ms_consolidada:+.1f}%)")
    if alertas_graves:
        motivos.append(f"⚠️ verificar antes de decidir: {'; '.join(alertas_graves)}")
    if dispersao > 5.0:
        motivos.append(f"métodos de preço justo divergem {fmt_num(dispersao, 1)}x entre si (baixa confiança)")
    if teto_lp_instavel is not None and teto_lp_instavel > 80.0:
        # Faixa de transição da divergência entre métodos: o valor está na escala bruta (0 a 120), não na do Score LP
        motivos.append(f"Score LP com redução gradual: métodos de preço justo divergem {fmt_num(dispersao, 1)}x")
    elif teto_lp_instavel is not None:
        motivos.append(f"Score LP limitado a {fmt_num(teto_lp_instavel, 0)} pts (valuation instável, ROE < 5% ou múltiplos alertas graves)")
    if graham is not None and graham_no_tripe is None:
        motivos.append("Graham fora do preço justo: lucro deprimido (ROE < 4%)")
    if not historico_div_ok and dy_12m > 0.0:
        motivos.append(f"menos de {MIN_ANOS_DIVIDENDOS} anos de dividendos: Bazin fora do preço justo")
    if n_metodos == 1:
        motivos.append("cobertura limitada (apenas 1 método independente)")
    elif n_metodos == 2:
        motivos.append("cobertura parcial (2 métodos independentes)")
    if dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        motivos.append("sem histórico de dividendos (DY 0%)")
    elif dy_12m > 25.0:
        motivos.append(f"DY extraordinário ({fmt_num(dy_12m, 1)}%)")
    elif dy_12m >= 7.5:
        motivos.append(f"DY atrativo ({fmt_num(dy_12m, 1)}%)")
    if pvp is not None:
        if pvp <= 0.95:
            motivos.append(f"P/VP descontado ({fmt_num(pvp)})")
        elif pvp > 2.5:
            motivos.append(f"P/VP esticado ({fmt_num(pvp)})")
    if roe is not None:
        if roe >= 16:
            motivos.append(f"ROE forte ({fmt_num(roe, 1)}%)")
        elif 0 <= roe < 8:
            motivos.append(f"ROE baixo ({fmt_num(roe, 1)}%)")
    if ifr_14 is not None:
        if trava_ifr_mm200:
            motivos.append(f"IFR {fmt_num(ifr_14, 1)} travado (máx 18 pts) abaixo da MM200")
        elif 38.0 <= ifr_14 <= 50.0:
            motivos.append(f"IFR em ponto técnico atrativo ({fmt_num(ifr_14, 1)})")
        elif ifr_14 >= 70.0:
            motivos.append(f"IFR sobrecomprado ({fmt_num(ifr_14, 1)})")
    if d.get("news_indisponivel"):
        motivos.append("⚠️ notícias não verificadas (falha na consulta): risco de RJ e fatos recentes não avaliados")
    elif news_resumo != "⚪ Neutro":
        motivos.append(f"notícias 30d: {news_resumo}")

    return {
        "score_lp": score_lp,
        "score_cp": score_cp,
        "score_geral": score_geral,
        "avg_ms": ms_consolidada,
        "pt_justo_consolidado": pt_justo_consolidado,
        "motivos": motivos,
        "veredito": veredito,
        "eh_value_trap": eh_value_trap,
        "eh_utilities": eh_utilities,
        "eh_ciclica": eh_ciclica,
        "trilha": trilha,
        "preco_teto_modelo": preco_teto_modelo,
        "preco_sobrepreco": preco_sobrepreco,
        "alertas": alertas_graves,
        "detalhes": {
            "trilha": trilha,
            "pts_val_lp": round(pts_val_lp, 1),
            "pts_rent_lp": round(pts_rent_lp, 1),
            "pts_saude_lp": round(pts_saude_lp, 1),
            "pts_news_lp": round(pts_news_lp, 1),
            "pts_medias_cp": round(pts_medias, 1),
            "pts_ifr_cp": round(pts_ifr, 1),
            "pts_vol_cp": round(pts_vol, 1),
            "pts_ibov_cp": round(pts_ibov, 1),
            "pts_news_cp": round(pts_news_cp, 1),
            "trava_ifr_mm200": trava_ifr_mm200,
            "trava_vol_dist": trava_vol_dist,
            "fator_confianca": round(fator_confianca, 3),
            "fator_cobertura": round(fator_cobertura, 3),
            "fator_liquidez": round(fator_liquidez, 3),
            "n_metodos": n_metodos,
            "dispersao": round(dispersao, 1),
            "dy_recorrente": round(dy_rec, 2),
            "fator_alerta": fator_alerta,
            "pts_ms": round(pts_ms, 1),
            "pts_mult": round(pts_mult, 1),
            "pts_div": round(pts_div, 1),
            "ms_bruta": round(ms_bruta, 1) if ms_bruta is not None else None,
            "graham_fora_tripe": bool(graham is not None and graham_no_tripe is None),
            "teto_lp_instavel": round(teto_lp_instavel, 1) if teto_lp_instavel is not None else None,
            "metodos_precos": {"bazin": bazin_no_tripe, "graham": graham_no_tripe, "mult_justo": pt_mult_justo},
            "payout_12m": (dpa_12m_v / float(lpa)) if (lpa is not None and float(lpa) > 0.0) else None,
            "n_alertas": len(alertas_graves),
            "fator_roe_val": round(fator_roe_val, 2),
        },
    }


def deduplicar_por_empresa(itens: list[dict], mapa_tk_cnpj: dict[str, str]) -> list[dict]:
    """Mantém só a classe mais líquida de cada empresa (PETR3/PETR4, TAEE3/4/11...), preservando a ordem."""
    melhor: dict[str, dict] = {}
    for r in itens:
        emp = mapa_tk_cnpj.get(r["ticker"]) or r["ticker"][:4]
        cur = melhor.get(emp)
        if cur is None or float(r.get("liq_2m") or 0.0) > float(cur.get("liq_2m") or 0.0):
            melhor[emp] = r
    ids = {id(v) for v in melhor.values()}
    return [r for r in itens if id(r) in ids]


def sort_resultados(lista: list[dict], chave: str, reverso: bool) -> list[dict]:
    validos = [x for x in lista if x.get(chave) is not None]
    nulos = [x for x in lista if x.get(chave) is None]
    validos.sort(key=lambda x: x.get(f"_ord_{chave}", x[chave]), reverse=reverso)
    return validos + nulos


def consolidar_carteira_por_ativo(lancamentos: list[dict]) -> dict[str, dict]:
    ordenados = sorted(lancamentos, key=lambda x: x["data"])
    posicoes: dict[str, dict] = {}
    for l in ordenados:
        t = l["ticker"]
        if t not in posicoes:
            posicoes[t] = {"qtd": 0.0, "custo": 0.0, "pm": 0.0, "primeira_data": l["data"], "tipo_ativo": l.get("tipo_ativo", "Ações")}
        p = posicoes[t]
        custos = float(l.get("custos", 0.0) or 0.0)
        if l.get("tipo", "C") == "C":
            p["qtd"] += l["qtd"]
            p["custo"] += (l["qtd"] * l["preco"]) + custos
            p["pm"] = (p["custo"] / p["qtd"]) if p["qtd"] > 0 else 0.0
        else:
            qtd_v = min(p["qtd"], l["qtd"])
            p["qtd"] -= qtd_v
            p["custo"] = p["qtd"] * p["pm"]
    return {t: v for t, v in posicoes.items() if v["qtd"] > 0}


def _calc_ir_cripto_gcap(ganho: float) -> float:
    """Alíquotas progressivas de GCAP sobre ganho líquido em criptoativos."""
    if ganho <= 0.0:
        return 0.0
    faixas = (
        (5_000_000.0, 0.15),
        (5_000_000.0, 0.175),
        (20_000_000.0, 0.20),
        (float("inf"), 0.225),
    )
    restante = float(ganho)
    imposto = 0.0
    for lim, aliq in faixas:
        parcela = min(restante, lim)
        if parcela <= 0.0:
            break
        imposto += parcela * aliq
        restante -= parcela
    return imposto


def _calcular_ir_rv_posicoes(itens_rv: list[dict]) -> dict[str, float]:
    """Estima o IR devido por ativo na liquidação das posições de Renda Variável.

    Regras aplicadas:
    - Ações: 15% sobre o ganho líquido da classe se o total bruto > R$ 20.000,00 (isento <= R$ 20 mil).
    - FIIs: 20% sobre o ganho líquido da classe (sem faixa de isenção).
    - ETFs e BDRs: 15% sobre o ganho líquido do grupo (sem faixa de isenção).
    - Criptomoedas: tabela progressiva (15% a 22,5%) por ativo com lucro se total bruto > R$ 35.000,00.
    """
    ir_map: dict[str, float] = {}
    grupos: dict[str, list[dict]] = {"Ações": [], "FIIs": [], "ETFs_BDRs": [], "Criptomoedas": []}
    for it in itens_rv:
        cl = str(it.get("classe") or "Ações")
        if cl == "FIIs":
            grupos["FIIs"].append(it)
        elif cl in ("ETFs", "BDRs"):
            grupos["ETFs_BDRs"].append(it)
        elif cl == "Criptomoedas":
            grupos["Criptomoedas"].append(it)
        else:
            grupos["Ações"].append(it)

    def _alocar_classe(lista: list[dict], aliq: float, isencao_vendas: float = 0.0):
        if not lista:
            return
        bruto_tot = sum(max(0.0, float(x.get("saldo_bruto") or 0.0)) for x in lista)
        if isencao_vendas > 0.0 and bruto_tot <= isencao_vendas:
            return
        ganho_liq = sum(float(x.get("saldo_bruto") or 0.0) - float(x.get("inv") or 0.0) for x in lista)
        if ganho_liq <= 0.0:
            return
        ir_tot = ganho_liq * aliq
        soma_pos = sum(max(0.0, float(x.get("saldo_bruto") or 0.0) - float(x.get("inv") or 0.0)) for x in lista)
        if soma_pos <= 0.0:
            return
        for x in lista:
            g_i = float(x.get("saldo_bruto") or 0.0) - float(x.get("inv") or 0.0)
            if g_i > 0.0:
                ir_map[x["ticker"]] = ir_tot * (g_i / soma_pos)

    _alocar_classe(grupos["Ações"], 0.15, isencao_vendas=20_000.0)
    _alocar_classe(grupos["FIIs"], 0.20, isencao_vendas=0.0)
    _alocar_classe(grupos["ETFs_BDRs"], 0.15, isencao_vendas=0.0)

    if grupos["Criptomoedas"]:
        bruto_cr = sum(max(0.0, float(x.get("saldo_bruto") or 0.0)) for x in grupos["Criptomoedas"])
        if bruto_cr > 35_000.0:
            for x in grupos["Criptomoedas"]:
                g_c = float(x.get("saldo_bruto") or 0.0) - float(x.get("inv") or 0.0)
                if g_c > 0.0:
                    ir_map[x["ticker"]] = _calc_ir_cripto_gcap(g_c)

    return ir_map


# --- CARTEIRA: PROVENTOS, RENTABILIDADE E COMPONENTES VISUAIS ---
def _extrair_pagamentos_fundamentus(soup) -> list[tuple[date, date | None, float, str]]:
    """Lê a tabela de proventos (Fundamentus ou Investidor10) e devolve (data-com, data de pagamento, valor por ação, tipo)."""
    def _data(txt: str) -> date | None:
        s_dt = txt.strip()[:10]
        for fmt_dt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(s_dt, fmt_dt).date()
            except ValueError:
                pass
        return None

    for tbl in soup.find_all("table"):
        thead = tbl.find("thead")
        hdr_tr = thead.find("tr") if thead else tbl.find("tr")
        ths = [_norm_txt(th.get_text(" ", strip=True)) for th in (hdr_tr.find_all(["th", "td"]) if hdr_tr else tbl.find_all("th"))]
        if not ths:
            continue
        i_pag = next((i for i, h in enumerate(ths) if "pagamento" in h), None)
        i_com = next((i for i, h in enumerate(ths) if "data" in h and "pagamento" not in h), None)
        i_val = next((i for i, h in enumerate(ths) if "valor" in h), None)
        i_tipo = next((i for i, h in enumerate(ths) if "tipo" in h), None)
        i_por = next((i for i, h in enumerate(ths) if "por quantas" in h), None)
        if None in (i_pag, i_com, i_val, i_tipo):
            continue
        min_cols = max(i_pag, i_com, i_val, i_tipo) + 1
        eventos = []
        tbody = tbl.find("tbody") or tbl
        for tr in tbody.find_all("tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) < min_cols:
                continue
            tipo = _norm_txt(tds[i_tipo])
            if any(k in tipo for k in ("rest", "bonific", "desdobr", "grup", "amortiz")):
                continue
            if not any(k in tipo for k in ("jcp", "jscp", "jrs", "jur", "dividendo", "rendimento", "rend.")):
                continue
            dt_com = _data(tds[i_com])
            valor = _parse_i10_num(tds[i_val])
            if dt_com is None or valor is None or valor <= 0:
                continue
            por = parse_br_num(tds[i_por]) if (i_por is not None and i_por < len(tds)) else None
            if por and por > 0:
                valor /= por
            eh_jcp = any(k in tipo for k in ("jcp", "jscp", "jrs", "jur", "juro"))
            eh_rend = any(k in tipo for k in ("rendimento", "rend."))
            tipo_ev = "jcp" if eh_jcp else ("rend" if eh_rend else "div")
            eventos.append((dt_com, _data(tds[i_pag]), float(valor), tipo_ev))
        if eventos:
            return eventos
    return []


def buscar_pagamentos_proventos(tickers_tuple: tuple[str, ...]) -> dict[str, list]:
    """Proventos com data de pagamento (Fundamentus, com fallback Investidor10). Lista vazia = fonte indisponível."""
    def _one(t: str):
        tk_up = str(t or "").strip().upper()
        evs: list[tuple[date, date | None, float, str]] = []
        urls_fund = [f"https://www.fundamentus.com.br/proventos.php?papel={tk_up}&tipo=2"]
        if tk_up.endswith("11"):
            urls_fund.append(f"https://www.fundamentus.com.br/fii_proventos.php?papel={tk_up}&tipo=2")
        for url_f in urls_fund:
            soup = None
            try:
                hdrs = {**HEADERS, "Referer": f"https://www.fundamentus.com.br/detalhes.php?papel={tk_up}"}
                with requests.get(url_f, headers=hdrs, timeout=8) as resp:
                    if resp.status_code == 200:
                        if not resp.encoding or resp.encoding.lower() in ("ascii", "utf-8"):
                            resp.encoding = "ISO-8859-1"
                        soup = BeautifulSoup(resp.text, "lxml")
                        evs = _extrair_pagamentos_fundamentus(soup)
                        if evs:
                            return t, evs
            except Exception:
                pass
            finally:
                if soup is not None:
                    soup.decompose()

        urls_i10 = [f"https://investidor10.com.br/acoes/{tk_up.lower()}/"]
        if tk_up.endswith("11"):
            urls_i10.insert(0, f"https://investidor10.com.br/fiis/{tk_up.lower()}/")
        hdrs_i10 = {
            **HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
            "Referer": "https://investidor10.com.br/",
        }
        for url_i10 in urls_i10:
            soup_i10 = None
            try:
                with requests.get(url_i10, headers=hdrs_i10, timeout=8) as r_i10:
                    if r_i10.status_code == 200 and "cf-browser-verification" not in r_i10.text[:1500]:
                        soup_i10 = BeautifulSoup(r_i10.text, "lxml")
                        evs = _extrair_pagamentos_fundamentus(soup_i10)
                        if evs:
                            return t, evs
            except Exception:
                pass
            finally:
                if soup_i10 is not None:
                    soup_i10.decompose()

        return t, []

    out: dict[str, list] = {}
    faltantes = []
    for t in dict.fromkeys(tickers_tuple):
        cached = _CACHE_DIVS_AT.get(("pagamentos_v3", t))
        if cached is not _CACHE_MISS:
            out[t] = cached
        else:
            faltantes.append(t)
    if faltantes:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for t, res in ex.map(_one, faltantes):
                _CACHE_DIVS_AT.set(("pagamentos_v3", t), res, ttl=6 * 3600 if res else 120)
                out[t] = res
    return out


def _qtd_ate(lancs: list[dict], limite: pd.Timestamp, inclusive: bool) -> float:
    qtd = 0.0
    for l in sorted(lancs, key=lambda x: str(x.get("data") or "")):
        dt_l = pd.to_datetime(l.get("data"), errors="coerce")
        if pd.isna(dt_l):
            continue
        dt_l = dt_l.normalize()
        if dt_l > limite or (dt_l == limite and not inclusive):
            break
        if l.get("tipo", "C") == "C":
            qtd += float(l.get("qtd") or 0.0)
        else:
            qtd = max(0.0, qtd - float(l.get("qtd") or 0.0))
    return qtd


def _descontar_ir_proventos(eventos_brutos: list[tuple[pd.Timestamp, float, str]]) -> list[tuple[pd.Timestamp, float]]:
    """Aplica IRRF sobre JCP (15% até 2025; 17,5% a partir de 2026) e sobre dividendos > R$ 50 mil/mês no ativo (10% a partir de 2026)."""
    if not eventos_brutos:
        return []
    divs_mes: dict[tuple[int, int], float] = {}
    for dt_ref, val_b, tp_ev in eventos_brutos:
        if tp_ev == "div" and dt_ref.year >= 2026:
            chave_m = (dt_ref.year, dt_ref.month)
            divs_mes[chave_m] = divs_mes.get(chave_m, 0.0) + float(val_b)

    liquidos: list[tuple[pd.Timestamp, float]] = []
    for dt_ref, val_b, tp_ev in eventos_brutos:
        vb = float(val_b)
        if tp_ev == "jcp":
            aliq_jcp = 0.175 if dt_ref.year >= 2026 else 0.15
            liquidos.append((dt_ref, vb * (1.0 - aliq_jcp)))
        elif tp_ev == "div" and dt_ref.year >= 2026 and divs_mes.get((dt_ref.year, dt_ref.month), 0.0) > 50_000.0:
            liquidos.append((dt_ref, vb * 0.90))
        else:
            liquidos.append((dt_ref, vb))
    return liquidos


def calcular_proventos_recebidos(
    lancs: list[dict], pagamentos: list, divs_yahoo: pd.Series, hoje: pd.Timestamp, descontar_ir: bool = True
) -> list[tuple[pd.Timestamp, float]]:
    """Devolve [(data do recebimento, valor)] somente do que o investidor tinha direito.

    Com pagamentos (Fundamentus/Investidor10): vale a posição no fim da data-com e conta apenas o que já foi pago.
    Quando descontar_ir=True, desconta IRRF sobre JCP e dividendos > R$ 50 mil/mês.
    Complementa com Yahoo Finance eventos ainda ausentes na tabela de pagamentos.
    """
    hoje = hoje.normalize()
    recebidos_brutos: list[tuple[pd.Timestamp, float, str]] = []
    datas_com_pag = []
    if pagamentos:
        for item_p in pagamentos:
            dt_com, dt_pag, valor = item_p[0], item_p[1], item_p[2]
            tp_ev = item_p[3] if len(item_p) >= 4 else "div"
            dt_com_ts = pd.Timestamp(dt_com)
            datas_com_pag.append(dt_com_ts)
            if dt_pag is None or pd.Timestamp(dt_pag) > hoje:
                continue
            qtd = _qtd_ate(lancs, dt_com_ts, inclusive=True)
            if qtd > 0:
                recebidos_brutos.append((pd.Timestamp(dt_pag), qtd * float(valor), tp_ev))
    if divs_yahoo is not None and not divs_yahoo.empty:
        for dt_ex, valor in divs_yahoo.items():
            dt_ex = pd.Timestamp(dt_ex).normalize()
            if dt_ex > hoje:
                continue
            if datas_com_pag and any(abs((dt_ex - dc).days) <= 7 for dc in datas_com_pag):
                continue
            qtd = _qtd_ate(lancs, dt_ex, inclusive=False)
            if qtd > 0:
                recebidos_brutos.append((dt_ex, qtd * float(valor), "div"))
    if descontar_ir:
        return sorted(_descontar_ir_proventos(recebidos_brutos))
    return sorted((dt_ref, float(val_b)) for dt_ref, val_b, _ in recebidos_brutos)


def calcular_proventos_a_receber(
    lancs: list[dict], pagamentos: list, hoje: pd.Timestamp, descontar_ir: bool = True
) -> float:
    """Soma proventos (líquidos de IRRF se descontar_ir=True) com Data-Com atingida e pagamento futuro (ou sem data definida)."""
    if not pagamentos:
        return 0.0
    hoje = hoje.normalize()
    limite_ant = hoje - timedelta(days=365)
    brutos_rec: list[tuple[pd.Timestamp, float, str]] = []
    for item_p in pagamentos:
        dt_com, dt_pag, valor = item_p[0], item_p[1], item_p[2]
        tp_ev = item_p[3] if len(item_p) >= 4 else "div"
        dt_com_ts = pd.Timestamp(dt_com)
        if dt_com_ts < limite_ant or dt_com_ts > hoje:
            continue
        if dt_pag is not None and pd.Timestamp(dt_pag) <= hoje:
            continue
        qtd = _qtd_ate(lancs, dt_com_ts, inclusive=True)
        if qtd > 0:
            dt_ref = pd.Timestamp(dt_pag) if dt_pag is not None else max(dt_com_ts, hoje)
            brutos_rec.append((dt_ref, qtd * float(valor), tp_ev))
    if descontar_ir:
        return sum(v for _, v in _descontar_ir_proventos(brutos_rec))
    return sum(float(val_b) for _, val_b, _ in brutos_rec)


def calcular_posicao_em(lancs_rv: list[dict], dt_ref: pd.Timestamp) -> dict[str, dict]:
    ate = [l for l in lancs_rv if pd.to_datetime(l["data"]) <= dt_ref]
    return consolidar_carteira_por_ativo(ate)


def calcular_serie_rentabilidade(
    lancamentos: list[dict], proventos: list, valor_em, hoje: pd.Timestamp
) -> pd.Series:
    """Rentabilidade acumulada ponderada pelo tempo (cotas), com proventos.

    Aportes e resgates não contam como ganho ou perda. A carteira é avaliada em cada
    data com movimentação, recebimento de provento ou fim de mês.
    valor_em(lancamentos, data) -> valor de mercado.
    """
    if not lancamentos:
        return pd.Series(dtype=float)
    hoje = hoje.normalize()
    datas_l = [pd.to_datetime(l["data"]).normalize() for l in lancamentos]
    inicio = min(datas_l)
    marcos = {d for d in datas_l if d <= hoje} | {hoje}
    marcos |= {d for d, _ in proventos if inicio <= d <= hoje}
    marcos |= set(pd.date_range(start=inicio, end=hoje, freq="ME"))

    cota, v_ant, d_ant = 1.0, 0.0, None
    serie = {}
    for d in sorted(marcos):
        ate = [l for l, dl in zip(lancamentos, datas_l) if dl <= d]
        antes = [l for l, dl in zip(lancamentos, datas_l) if dl < d]
        do_dia = [l for l, dl in zip(lancamentos, datas_l) if dl == d]
        v = valor_em(ate, d)

        fluxo = 0.0
        pos_antes = consolidar_carteira_por_ativo(
            [l for l in antes if not _eh_renda_fixa(l.get("tipo_ativo", ""))]
        )
        qtd_disp = {t: p["qtd"] for t, p in pos_antes.items()}
        tem_resgate_rf = False
        for l in sorted(do_dia, key=lambda x: x.get("tipo", "C") != "C"):
            compra = l.get("tipo", "C") == "C"
            if _eh_renda_fixa(l.get("tipo_ativo", "")):
                if compra:
                    fluxo += float(l["qtd"]) * float(l["preco"]) + float(l.get("custos", 0.0) or 0.0)
                else:
                    tem_resgate_rf = True
                continue
            t = l["ticker"]
            custos = float(l.get("custos", 0.0) or 0.0)
            if compra:
                qtd_disp[t] = qtd_disp.get(t, 0.0) + l["qtd"]
                fluxo += l["qtd"] * l["preco"] + custos
            else:
                qtd_v = min(qtd_disp.get(t, 0.0), l["qtd"])
                qtd_disp[t] = qtd_disp.get(t, 0.0) - qtd_v
                if qtd_v > 0:
                    fluxo -= qtd_v * l["preco"] - custos
        if tem_resgate_rf:
            sem_resgate = [
                l for l in ate
                if not (
                    pd.to_datetime(l["data"]).normalize() == d
                    and l.get("tipo", "C") != "C"
                    and _eh_renda_fixa(l.get("tipo_ativo", ""))
                )
            ]
            fluxo -= max(0.0, valor_em(sem_resgate, d) - v)

        divs = sum(val for dp, val in proventos if (d_ant is None or dp > d_ant) and dp <= d)
        base = v_ant + max(fluxo, 0.0)
        if base > 0.01:
            cota *= 1.0 + (v + divs - v_ant - fluxo) / base
        serie[d] = (cota - 1.0) * 100.0
        v_ant, d_ant = v, d
    return pd.Series(serie).sort_index()


def rentabilidade_no_periodo(serie: pd.Series, dt_ini: pd.Timestamp) -> float:
    if serie.empty:
        return 0.0
    anterior = serie[serie.index <= dt_ini]
    base = 1.0 + (float(anterior.iloc[-1]) / 100.0 if not anterior.empty else 0.0)
    return ((1.0 + float(serie.iloc[-1]) / 100.0) / base - 1.0) * 100.0 if base else 0.0


CSS_PAINEL_CARTEIRA = (
    "<style>"
    ".pc-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:13px;margin:4px 0;}"
    "@media(max-width:1000px){.pc-cards{grid-template-columns:repeat(2,minmax(0,1fr));}}"
    "@media(max-width:560px){.pc-cards{grid-template-columns:1fr;}}"
    ".pc-card{position:relative;background:#1e1f21;border:1px solid #5c574b;border-radius:7px;padding:10px 14px 12px;min-height:124px;color:#e8e8e8;line-height:1.3;}"
    ".pc-top{display:flex;align-items:center;gap:8px;font-size:12.5px;font-weight:600;margin-bottom:8px;}"
    ".pc-ico{width:25px;height:25px;border-radius:50%;background:#101113;display:inline-flex;align-items:center;justify-content:center;flex:none;}"
    ".pc-info{position:absolute;top:8px;right:10px;font-size:12px;opacity:.55;cursor:help;}"
    ".pc-body{padding-left:33px;}"
    ".pc-val{font-size:17px;font-weight:700;white-space:nowrap;}"
    ".pc-pct{font-size:12px;font-weight:700;margin-left:6px;}"
    ".pc-lbl{font-size:12px;color:#a9a9a9;margin-top:8px;}"
    ".pc-sub{font-size:13px;font-weight:600;white-space:nowrap;}"
    ".pc-duo{display:grid;grid-template-columns:1fr 1fr;gap:8px;}"
    ".pc-pill{display:inline-block;margin-top:3px;padding:1px 9px;border-radius:10px;font-size:12.5px;font-weight:700;white-space:nowrap;}"
    ".pc-titulo{font-size:16px;font-weight:700;padding-top:6px;}"
    ".pc-chart{width:100%;height:auto;display:block;font-family:inherit;}"
    ".pc-chart .pc-tip{opacity:0;pointer-events:none;transition:opacity .1s;}"
    ".pc-chart .pc-col:hover .pc-tip{opacity:1;}"
    ".pc-legenda{display:flex;justify-content:center;gap:16px;font-size:11.5px;color:#b5b5b5;border-top:1px solid rgba(128,128,128,.35);padding-top:12px;}"
    ".pc-legenda i{display:inline-block;width:19px;height:11px;border-radius:3px;margin-right:5px;vertical-align:-1px;}"
    ".pc-rosca{display:flex;align-items:center;justify-content:center;gap:34px;flex-wrap:wrap;border-top:1px solid rgba(128,128,128,.35);padding-top:14px;min-height:272px;}"
    ".pc-rosca-leg{min-width:150px;max-height:230px;overflow-y:auto;font-size:11.5px;}"
    ".pc-rosca-leg div{display:flex;align-items:center;gap:7px;padding:2px 4px;}"
    ".pc-rosca-leg i{width:12px;height:12px;border-radius:2px;flex:none;}"
    ".pc-rosca-leg span{flex:1;}"
    "details.cart-sec{margin:12px 0;}"
    "details.cart-sec>summary{cursor:pointer;list-style:none;font-size:19px;font-weight:700;padding:8px 4px;border-radius:6px;user-select:none;}"
    "details.cart-sec>summary::-webkit-details-marker{display:none;}"
    "details.cart-sec>summary:hover{background:rgba(128,128,128,.10);}"
    "details.cart-sec>summary::after{content:'▸';float:right;opacity:.7;padding-right:6px;}"
    "details.cart-sec[open]>summary::after{content:'▾';}"
    "details.cart-sec .cart-wrap{margin-top:4px;}"
    ".cart-vazio{padding:12px 6px;font-size:13px;opacity:.75;}"
    "</style>"
)

_ICONES_CARD = {
    "patrimonio": "<path d='M19 11c0-3-3-5-7-5S5 8 5 11c0 2 1 3 2 4v4h3v-2h4v2h3v-4c1-1 2-2 2-4z'/><circle cx='15' cy='11' r='.6'/><path d='M10 3.5a2 2 0 0 0 4 0'/>",
    "lucro": "<circle cx='12' cy='10' r='7'/><path d='M12 6v8M14 8h-3a1 1 0 0 0 0 2h2a1 1 0 0 1 0 2h-3M7 21h10'/>",
    "proventos": "<ellipse cx='9' cy='6' rx='5' ry='2.5'/><path d='M4 6v10c0 1.400 2 2.500 5 2.500M4 11c0 1.400 2 2.500 5 2.500'/><rect x='12' y='11' width='8' height='9' rx='2'/>",
    "rentab": "<path d='M5 20v-5M11 20v-8M17 20V9M4 10l6-5 3 3 7-5'/>",
}


def _brl_sinal(v: float) -> str:
    return f"R$ {'-' if v < 0 else ''}{fmt_num(abs(v))}"


def _pct_br(v: float) -> str:
    return f"{fmt_num(v)}%"


def _card_html(icone: str, titulo: str, dica: str, corpo: str) -> str:
    return (
        "<div class='pc-card'><div class='pc-top'><span class='pc-ico'>"
        "<svg width='16' height='16' viewBox='0 0 24 24' fill='none' stroke='#d4d4d4' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'>"
        f"{_ICONES_CARD[icone]}</svg></span>{titulo}</div>"
        f"<span class='pc-info' title='{html.escape(dica, quote=True)}'>ⓘ</span>"
        f"<div class='pc-body'>{corpo}</div></div>"
    )


def _sparkline_html(valores: list[float], cor: str) -> str:
    pts = [0.0] + [float(v) for v in valores]
    lo, hi = min(pts), max(pts)
    amp = (hi - lo) or 1.0
    coords = [(2 + i * 100 / max(1, len(pts) - 1), 22 - (v - lo) / amp * 18) for i, v in enumerate(pts)]
    linha = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    xf, yf_ = coords[-1]
    return (
        "<svg width='100%' height='28' viewBox='0 0 108 28' preserveAspectRatio='xMinYMid meet' style='display:block;max-width:108px;'>"
        f"<polygon points='2,28 {linha} {xf:.1f},28' fill='{cor}' opacity='.12'/>"
        f"<polyline points='{linha}' fill='none' stroke='{cor}' stroke-width='1.5'/>"
        f"<circle cx='{xf:.1f}' cy='{yf_:.1f}' r='3' fill='#1e1f21' stroke='{cor}' stroke-width='1.5'/></svg>"
    )


def html_cards_carteira(
    patrimonio: float, investido: float, var_pct: float, lucro: float, ganho_cap: float,
    divs_12m: float, divs_total: float, rent_12m: float, rent_total: float,
    spark_12m: list[float], spark_total: list[float],
    dica_patrimonio: str = "", dica_proventos: str = "",
    divs_a_receber: float = 0.0, modo_liquido: bool = True,
) -> str:
    verde, vermelho = "#2fe6b5", "#ff6b6b"
    cor = lambda v: verde if v >= 0 else vermelho

    def _col_rent(rotulo, valor, spark):
        c = cor(valor)
        fundo = "rgba(47,230,181,.14)" if valor >= 0 else "rgba(255,107,107,.14)"
        return (
            f"<div><div class='pc-lbl' style='margin-top:0;'>{rotulo}</div>{_sparkline_html(spark, c)}"
            f"<span class='pc-pill' style='color:{c};background:{fundo};'>{_pct_br(valor)} {'↗' if valor >= 0 else '↘'}</span></div>"
        )

    bloco_prov_sub = (
        f"<div class='pc-duo'><div><div class='pc-lbl'>Total</div><div class='pc-sub'>R$ {fmt_num(divs_total)}</div></div>"
        f"<div><div class='pc-lbl'>A receber</div><div class='pc-sub' style='color:#fbbf24;'>R$ {fmt_num(divs_a_receber)}</div></div></div>"
        if divs_a_receber > 0.0
        else f"<div class='pc-lbl'>Total</div><div class='pc-sub'>R$ {fmt_num(divs_total)}</div>"
    )
    dica_lucro = (
        "Ganho de capital líquido (já descontando IR/IOF estimado) da carteira atual somado aos proventos líquidos recebidos."
        if modo_liquido
        else "Ganho de capital bruto (sem desconto de IR/IOF) da carteira atual somado aos proventos brutos recebidos."
    )
    dica_prov_padrao = (
        "Dividendos e JCP (valores líquidos, já descontando IRRF) nos últimos 12 meses."
        if modo_liquido
        else "Dividendos e JCP (valores brutos, sem desconto de IRRF) nos últimos 12 meses."
    )
    dica_rent = (
        "Rentabilidade líquida ponderada pelo tempo, com proventos e impostos devidos estimados já descontados. Aportes e resgates não contam como ganho."
        if modo_liquido
        else "Rentabilidade bruta ponderada pelo tempo, com proventos e sem desconto de impostos. Aportes e resgates não contam como ganho."
    )

    return (
        "<div class='pc-cards'>"
        + _card_html(
            "patrimonio", "Patrimônio total",
            dica_patrimonio or "Valor atual da carteira e variação sobre o valor investido.",
            f"<div><span class='pc-val'>R$ {fmt_num(patrimonio)}</span><span class='pc-pct' style='color:{cor(var_pct)};'>{_pct_br(var_pct)} {'▲' if var_pct >= 0 else '▼'}</span></div>"
            f"<div class='pc-lbl'>Valor investido</div><div class='pc-sub'>R$ {fmt_num(investido)}</div>",
        )
        + _card_html(
            "lucro", "Lucro total", dica_lucro,
            f"<div class='pc-val' style='color:{cor(lucro)};'>{_brl_sinal(lucro)}</div>"
            f"<div class='pc-duo'><div><div class='pc-lbl'>Ganho de Capital</div><div class='pc-sub'>{_brl_sinal(ganho_cap)}</div></div>"
            f"<div><div class='pc-lbl'>Dividendos Recebidos</div><div class='pc-sub'>R$ {fmt_num(divs_total)}</div></div></div>",
        )
        + _card_html(
            "proventos", "Proventos Recebidos (12M)",
            dica_proventos or dica_prov_padrao,
            f"<div class='pc-val'>R$ {fmt_num(divs_12m)}</div>{bloco_prov_sub}",
        )
        + _card_html(
            "rentab", "Rentabilidade", dica_rent,
            "<div class='pc-duo'>"
            + _col_rent("Últimos 12 meses", rent_12m, spark_12m)
            + _col_rent("Total", rent_total, spark_total)
            + "</div>",
        )
        + "</div>"
    )


def _escala_eixo(v_min: float, v_max: float) -> tuple[float, float, float]:
    topo = max(v_max, 0.0) * 1.1 or 100.0
    base = min(v_min, 0.0)
    bruto = (topo - base) / 5.0
    mag = 10 ** math.floor(math.log10(bruto))
    passo = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= bruto)
    return math.floor(base / passo) * passo, math.ceil(topo / passo) * passo, passo


def _rotulo_eixo(v: float) -> str:
    sinal = "-" if v < 0 else ""
    a = abs(v)
    for lim, suf in ((1e6, "M"), (1e3, "K")):
        if a >= lim:
            return f"R$ {sinal}{f'{a / lim:.2f}'.rstrip('0').rstrip('.').replace('.', ',')}{suf}"
    return f"R$ {sinal}{a:.0f}"


def _barra_svg(x: float, larg: float, y0: float, y1: float, cor: str, arred_topo: bool = False, arred_base: bool = False) -> str:
    """Retângulo entre y0 (topo) e y1 (base), com cantos arredondados só na ponta externa."""
    alt = y1 - y0
    if alt <= 0.05:
        return ""
    r = min(5.0, alt, larg / 2)
    rt = r if arred_topo else 0.0
    rb = r if arred_base else 0.0
    return (
        f"<path fill='{cor}' d='M{x:.1f},{y0 + rt:.1f} Q{x:.1f},{y0:.1f} {x + rt:.1f},{y0:.1f} "
        f"H{x + larg - rt:.1f} Q{x + larg:.1f},{y0:.1f} {x + larg:.1f},{y0 + rt:.1f} "
        f"V{y1 - rb:.1f} Q{x + larg:.1f},{y1:.1f} {x + larg - rb:.1f},{y1:.1f} "
        f"H{x + rb:.1f} Q{x:.1f},{y1:.1f} {x:.1f},{y1 - rb:.1f} Z'/>"
    )


def html_grafico_evolucao(labels: list[str], aplicado: list[float], ganho: list[float]) -> str:
    cor_ap, cor_gn = "#2cb978", "#98e9c1"
    W, H, ML, MR, MT, MB = 760, 232, 68, 12, 10, 42
    # ganho positivo empilha sobre o aplicado; negativo fica abaixo do zero
    topos = [a + max(g, 0.0) for a, g in zip(aplicado, ganho)]
    lo, hi, passo = _escala_eixo(min([min(g, 0.0) for g in ganho] or [0.0]), max(topos or [0.0]))
    y = lambda v: MT + (hi - v) / (hi - lo) * (H - MT - MB)
    partes = [f"<svg class='pc-chart' viewBox='0 0 {W} {H}' role='img' aria-label='Evolução do patrimônio'>"]
    for i in range(int(round((hi - lo) / passo)) + 1):
        v = lo + i * passo
        partes.append(
            f"<line x1='{ML}' x2='{W - MR}' y1='{y(v):.1f}' y2='{y(v):.1f}' stroke='{'#8a8a8a' if abs(v) < 1e-6 else '#3d3e41'}' stroke-width='1'/>"
            f"<text x='{ML - 10}' y='{y(v) + 3.5:.1f}' text-anchor='end' font-size='10.5' fill='#a3a3a3'>{_rotulo_eixo(v)}</text>"
        )
    n = max(1, len(labels))
    slot = (W - ML - MR) / n
    larg = min(38.0, slot * 0.7)
    tooltips = []
    for i, (lb, a, g) in enumerate(zip(labels, aplicado, ganho)):
        cx = ML + slot * (i + 0.5)
        x = cx - larg / 2
        barras = _barra_svg(x, larg, y(a), y(0), cor_ap, arred_topo=g <= 0)
        if g > 0:
            barras += _barra_svg(x, larg, y(a + g), y(a), cor_gn, arred_topo=True)
        elif g < 0:
            barras += _barra_svg(x, larg, y(0), y(g), cor_gn, arred_base=True)
        partes.append(barras)
        passo_lb = max(1, math.ceil(n / 18))
        if (n - 1 - i) % passo_lb == 0:
            partes.append(
                f"<text transform='translate({cx + 4:.1f},{H - MB + 15}) rotate(-40)' text-anchor='end' font-size='10.5' fill='#a3a3a3'>{lb}</text>"
            )
        tx = min(max(cx - 82, ML), W - MR - 164)
        tooltips.append(
            f"<g class='pc-col'><rect x='{cx - slot / 2:.1f}' y='{MT}' width='{slot:.1f}' height='{H - MT - MB}' fill='transparent'/>"
            "<g class='pc-tip'>"
            f"<rect x='{tx:.1f}' y='{MT}' width='164' height='64' rx='6' fill='#0f1012' stroke='#5c574b'/>"
            f"<text x='{tx + 10:.1f}' y='{MT + 16}' font-size='11' font-weight='700' fill='#fff'>{lb}</text>"
            f"<text x='{tx + 10:.1f}' y='{MT + 34}' font-size='11' fill='#d4d4d4'>Aplicado: {_brl_sinal(a)}</text>"
            f"<text x='{tx + 10:.1f}' y='{MT + 52}' font-size='11' fill='{cor_gn}'>Ganho: {_brl_sinal(g)}</text></g></g>"
        )
    # áreas de hover por último para o tooltip ficar acima de todas as barras
    partes.extend(tooltips)
    partes.append("</svg>")
    return (
        f"<div class='pc-legenda'><span><i style='background:{cor_ap};'></i>Valor aplicado</span>"
        f"<span><i style='background:{cor_gn};'></i>Ganho de Capital</span></div>" + "".join(partes)
    )


_CORES_ROSCA = (
    "#84c4ff", "#0d6bd1", "#ffabab", "#ff3b3b", "#80eda3", "#2bb19d", "#ffd16a", "#ff8c1a",
    "#7448c4", "#d5dae5", "#f472b6", "#a3e635", "#22d3ee", "#c08457",
)


def html_rosca_carteira(valores: dict[str, float]) -> str:
    itens = sorted(((k, v) for k, v in valores.items() if v > 0), key=lambda kv: kv[1], reverse=True)
    total = sum(v for _, v in itens)
    if total <= 0:
        return "<div class='pc-rosca'><div class='cart-vazio'>Sem posições para exibir.</div></div>"
    arcos, legenda, acumulado = [], [], 0.0
    for i, (nome, valor) in enumerate(itens):
        pct = valor / total * 100.0
        cor = _CORES_ROSCA[i % len(_CORES_ROSCA)]
        dica = f"{html.escape(nome)}: R$ {fmt_num(valor)} ({fmt_num(pct, 1)}%)"
        arcos.append(
            f"<circle cx='100' cy='100' r='70' fill='none' stroke='{cor}' stroke-width='40' pathLength='100' "
            f"stroke-dasharray='{pct:.4f} {100 - pct:.4f}' stroke-dashoffset='{-acumulado:.4f}' transform='rotate(-90 100 100)'><title>{dica}</title></circle>"
        )
        pct_txt = "100" if pct > 99.95 else fmt_num(pct, 1)
        legenda.append(f"<div title='{dica}'><i style='background:{cor};'></i><span>{html.escape(nome)}</span><b>{pct_txt}%</b></div>")
        acumulado += pct
    return (
        "<div class='pc-rosca'><svg width='200' height='200' viewBox='0 0 200 200'>"
        f"{''.join(arcos)}</svg><div class='pc-rosca-leg'>{''.join(legenda)}</div></div>"
    )


def html_secao_recolhivel(chave: str, titulo_html: str, conteudo_html: str) -> str:
    """Seção que minimiza/maximiza ao clicar no título (sem recarregar a página)."""
    return f"<details class='cart-sec' data-sec='{chave}' open><summary>{titulo_html}</summary>{conteudo_html}</details>"


def html_card_secao_carteira(
    icone_html: str,
    estilo_icone: str,
    titulo: str,
    rotulo_qtd: str,
    n_itens: int,
    rotulo_valor: str,
    valor: float,
    var_pct: float | None,
    rent_pct: float,
    pct_cart: float,
    corpo_html: str,
    investido: float = 0.0,
    modo_liquido: bool = True,
) -> str:
    """Card recolhível de uma classe de ativo na carteira. Todas as seções usam este mesmo markup."""
    if round(rent_pct, 2) > 0:
        bg, fg, bd, seta = "rgba(16,185,129,0.18)", "#34d399", "rgba(16,185,129,0.42)", "↗"
    elif round(rent_pct, 2) < 0:
        bg, fg, bd, seta = "rgba(239,68,68,0.18)", "#f87171", "rgba(239,68,68,0.42)", "↘"
    else:
        bg, fg, bd, seta = "rgba(148,163,184,0.14)", "#cbd5e1", "rgba(148,163,184,0.34)", "—"
    dica_var = (
        "Variação líquida sobre o valor investido (já descontando IR estimado)"
        if modo_liquido
        else "Variação bruta de preço sobre o valor investido (sem desconto de IR)"
    )
    lbl_val_esq = "Valor líquido" if modo_liquido else "Valor bruto"
    dica_dif = (
        "Diferença líquida entre o valor atual (já descontando IR/IOF estimado) e o valor investido (em R$ e %)"
        if modo_liquido
        else "Diferença bruta entre o valor atual (sem desconto de IR/IOF) e o valor investido (em R$ e %)"
    )
    dica_rent_sec = (
        "Rentabilidade líquida total (já descontando IR/IOF estimado e incluindo proventos líquidos recebidos)"
        if modo_liquido
        else "Rentabilidade bruta total (sem desconto de IR/IOF e incluindo proventos brutos recebidos)"
    )
    stat_var = ""
    if var_pct is not None:
        v_rnd = round(var_pct, 2)
        cor_v = "#22c55e" if v_rnd > 0 else ("#ef4444" if v_rnd < 0 else "#ffffff")
        seta_v = "▲" if v_rnd > 0 else ("▼" if v_rnd < 0 else "—")
        stat_var = (
            f"<div class='cart-sec-stat' title='{dica_var}'>"
            "<span class='cart-sec-stat-lbl'>Variação ⓘ</span>"
            f"<span class='cart-sec-stat-val' style='color:{cor_v};'>{fmt_num(var_pct, 2)}% {seta_v}</span>"
            "</div>"
        )
    diff_val = float(valor) - float(investido)
    diff_pct = ((float(valor) / float(investido)) - 1.0) * 100.0 if investido > 0 else 0.0
    d_rnd = round(diff_val, 2)
    cor_d = "#22c55e" if d_rnd > 0 else ("#ef4444" if d_rnd < 0 else "#cbd5e1")
    sinal_d = "+" if d_rnd > 0 else ("-" if d_rnd < 0 else "")
    sinal_dp = "+" if round(diff_pct, 2) > 0 else ""
    diff_txt = f"{sinal_d}R$ {fmt_num(abs(diff_val))} ({sinal_dp}{fmt_num(diff_pct, 2)}%)"
    return (
        "<details class='cart-sec-card' open>"
        "<summary class='cart-sec-summary' title='Clique para minimizar ou maximizar'>"
        "<div class='cart-sec-left'>"
        "<span class='cart-sec-grip'>⋮⋮</span>"
        f"<span class='cart-sec-icon' style='{estilo_icone}'>{icone_html}</span>"
        f"<span class='cart-sec-title'>{html.escape(titulo)}</span>"
        "<div class='cart-sec-cmp'>"
        "<div class='cart-sec-stat-l'>"
        "<span class='cart-sec-stat-lbl'>Investido</span>"
        f"<span class='cart-sec-stat-val'>R$ {fmt_num(investido)}</span>"
        "</div>"
        "<div class='cart-sec-stat-l'>"
        f"<span class='cart-sec-stat-lbl'>{lbl_val_esq}</span>"
        f"<span class='cart-sec-stat-val'>R$ {fmt_num(valor)}</span>"
        "</div>"
        f"<div class='cart-sec-stat-l' title='{dica_dif}'>"
        "<span class='cart-sec-stat-lbl'>Diferença ⓘ</span>"
        f"<span class='cart-sec-stat-val' style='color:{cor_d};'>{diff_txt}</span>"
        "</div>"
        "</div>"
        "</div>"
        "<div class='cart-sec-right'>"
        "<div class='cart-sec-stat'>"
        f"<span class='cart-sec-stat-lbl'>{html.escape(rotulo_qtd)}</span>"
        f"<span class='cart-sec-stat-val'>{n_itens}</span>"
        "</div>"
        "<div class='cart-sec-stat'>"
        f"<span class='cart-sec-stat-lbl'>{html.escape(rotulo_valor)}</span>"
        f"<span class='cart-sec-stat-val'>R$ {fmt_num(valor)}</span>"
        "</div>"
        f"{stat_var}"
        f"<div class='cart-sec-stat' title='{dica_rent_sec}'>"
        "<span class='cart-sec-stat-lbl'>Rentabilidade ⓘ</span>"
        f"<span class='cart-sec-pill' style='background:{bg}; color:{fg}; border:1px solid {bd};'>{fmt_num(rent_pct, 2)}% {seta}</span>"
        "</div>"
        "<div class='cart-sec-stat'>"
        "<span class='cart-sec-stat-lbl'>% na carteira</span>"
        f"<span class='cart-sec-stat-val'>◔ {fmt_num(pct_cart, 1)}%</span>"
        "</div>"
        "<span class='cart-sec-chev'>⌃</span>"
        "</div>"
        "</summary>"
        f"{corpo_html}"
        "</details>"
    )


# Mantém a aba ativa (sessionStorage) e o estado das seções recolhíveis (localStorage)
JS_MEMORIA_INTERFACE = """
<script>
(function() {
    const pWin = __USE_PARENT__ ? window.parent : window;
    const pDoc = pWin.document;
    if (pWin.__memoriaUiAtiva) return;
    pWin.__memoriaUiAtiva = true;

    function ler(area, chave) {
        try { return pWin[area].getItem(chave); } catch (e) { return null; }
    }
    function gravar(area, chave, valor) {
        try { pWin[area].setItem(chave, valor); } catch (e) {}
    }
    function abasDe(lista) {
        return Array.from(lista.querySelectorAll('[role="tab"]'));
    }
    function chaveDaLista(abas) {
        const txt = abas.map(function(a) { return a.textContent || ""; }).join("|");
        if (txt.indexOf("Minha Carteira") !== -1 && txt.indexOf("Comparar Ativos") !== -1) return "b3_aba_principal";
        if (abas.length && abas.every(function(a) { return (a.textContent || "").trim().indexOf("📊 ") === 0; })) return "b3_aba_comparar";
        return null;
    }

    function restaurarAbas() {
        pDoc.querySelectorAll('[role="tablist"]').forEach(function(lista) {
            const abas = abasDe(lista);
            const chave = chaveDaLista(abas);
            if (!chave) return;
            const salvo = ler("sessionStorage", chave);
            if (salvo === null) return;
            const alvo = abas[Number(salvo)];
            if (alvo && alvo.getAttribute("aria-selected") !== "true") alvo.click();
        });
    }

    function encontrarScroller(el) {
        let cur = el ? el.parentElement : null;
        while (cur && cur !== pDoc.documentElement) {
            const cs = pWin.getComputedStyle(cur);
            if ((cs.overflowY === "auto" || cs.overflowY === "scroll") && cur.scrollHeight > cur.clientHeight + 2) {
                return cur;
            }
            cur = cur.parentElement;
        }
        return pDoc.querySelector('[data-testid="stMain"], section.main') || pDoc.scrollingElement || pDoc.documentElement;
    }

    // Mantém a barra de abas principal fixa no topo ao rolar a página
    function fixarAbasPrincipais() {
        if (!pDoc.getElementById("b3-abas-fixas-css")) {
            const css = pDoc.createElement("style");
            css.id = "b3-abas-fixas-css";
            css.textContent =
                '[data-testid="stTabs"]:not([role="tabpanel"] *) [data-b3-fixa="1"],' +
                '[data-b3-fixa="1"]{position:sticky!important;top:var(--b3-topo,0px)!important;z-index:998!important;' +
                'background:var(--b3-bg,#0e1117)!important;background-color:var(--b3-bg,#0e1117)!important;' +
                'padding-top:6px!important;padding-bottom:6px!important;}';
            pDoc.head.appendChild(css);
        }
        const hdr = pDoc.querySelector('header[data-testid="stHeader"]');
        const hdrBottom = hdr ? Math.max(0, hdr.getBoundingClientRect().bottom) : 0;
        const refEl = pDoc.querySelector('[data-testid="stMain"], [data-testid="stAppViewContainer"]') || pDoc.body;
        let bg = pWin.getComputedStyle(refEl).backgroundColor;
        if (!bg || bg === "rgba(0, 0, 0, 0)" || bg === "transparent") bg = pWin.getComputedStyle(pDoc.body).backgroundColor;
        if (!bg || bg === "rgba(0, 0, 0, 0)" || bg === "transparent") bg = "#0e1117";
        pDoc.querySelectorAll('[role="tablist"]').forEach(function(lista) {
            if (chaveDaLista(abasDe(lista)) !== "b3_aba_principal") return;
            // sobe até o cabeçalho das abas sem entrar em nenhum container que englobe os tabpanels
            let alvo = lista;
            while (alvo.parentElement
                   && !alvo.parentElement.querySelector('[role="tabpanel"]')
                   && alvo.parentElement.getAttribute("data-baseweb") !== "tabs"
                   && alvo.parentElement.getAttribute("data-testid") !== "stTabs") {
                alvo = alvo.parentElement;
                if (alvo === pDoc.body) { alvo = lista; break; }
            }
            const scroller = encontrarScroller(alvo);
            let anc = alvo.parentElement;
            while (anc && anc !== scroller && anc !== pDoc.body && anc !== pDoc.documentElement) {
                anc.style.setProperty("overflow", "visible", "important");
                anc.style.setProperty("overflow-x", "visible", "important");
                anc.style.setProperty("overflow-y", "visible", "important");
                anc = anc.parentElement;
            }
            const scrollerTop = (scroller && scroller.getBoundingClientRect) ? Math.max(0, scroller.getBoundingClientRect().top) : 0;
            const topo = Math.max(0, Math.round(hdrBottom - scrollerTop));
            alvo.setAttribute("data-b3-fixa", "1");
            alvo.style.setProperty("--b3-topo", topo + "px");
            alvo.style.setProperty("--b3-bg", bg);
            alvo.style.setProperty("position", "sticky", "important");
            alvo.style.setProperty("top", topo + "px", "important");
            alvo.style.setProperty("z-index", "998", "important");
            alvo.style.setProperty("background", bg, "important");
            alvo.style.setProperty("background-color", bg, "important");
        });
    }

    function restaurarSecoes() {
        pDoc.querySelectorAll("details.cart-sec[data-sec]").forEach(function(d) {
            const salvo = ler("localStorage", "b3_sec_" + d.dataset.sec);
            if (salvo === null) return;
            const abrir = salvo === "1";
            if (d.open !== abrir) d.open = abrir;
        });
    }

    // Só cliques reais do usuário mudam a aba memorizada
    pDoc.addEventListener("click", function(e) {
        if (!e.isTrusted || !e.target || !e.target.closest) return;
        const aba = e.target.closest('[role="tab"]');
        if (aba) {
            const lista = aba.closest('[role="tablist"]');
            if (!lista) return;
            const abas = abasDe(lista);
            const chave = chaveDaLista(abas);
            if (chave) gravar("sessionStorage", chave, String(abas.indexOf(aba)));
            return;
        }
        const resumo = e.target.closest("details.cart-sec > summary");
        if (resumo) {
            const d = resumo.parentElement;
            // neste momento o navegador ainda não alternou o estado
            gravar("localStorage", "b3_sec_" + d.dataset.sec, d.open ? "0" : "1");
            return;
        }
        const link = e.target.closest('a[href*="ativo="][href*="#raiox"]');
        if (link) gravar("sessionStorage", "b3_aba_principal", "0");
    }, true);

    // Navegação das abas pelo teclado
    pDoc.addEventListener("keyup", function(e) {
        if (!e.isTrusted || !e.target || !e.target.closest) return;
        if (["ArrowLeft", "ArrowRight", "Home", "End", "Enter", " "].indexOf(e.key) === -1) return;
        const lista = e.target.closest('[role="tablist"]');
        if (!lista) return;
        setTimeout(function() {
            const abas = abasDe(lista);
            const chave = chaveDaLista(abas);
            const idx = abas.findIndex(function(a) { return a.getAttribute("aria-selected") === "true"; });
            if (chave && idx >= 0) gravar("sessionStorage", chave, String(idx));
        }, 0);
    }, true);

    let agendado = false;
    function agendar() {
        if (agendado) return;
        agendado = true;
        setTimeout(function() {
            agendado = false;
            restaurarAbas();
            restaurarSecoes();
            fixarAbasPrincipais();
        }, 30);
    }
    new pWin.MutationObserver(agendar).observe(pDoc.body, {
        childList: true, subtree: true, attributes: true, attributeFilter: ["aria-selected"]
    });
    pWin.addEventListener("resize", agendar);
    agendar();
})();
</script>
"""


def render_tela_login(key_prefix: str = "login", compacto: bool = False):
    if not gist_configurado():
        st.warning(
            "⚙️ Para ativar contas protegidas por senha e salvamento automático na nuvem sem mudar a URL, "
            "configure `GITHUB_TOKEN` e `GIST_ID` nos **Secrets** do Streamlit."
        )
        return

    if compacto:
        st.caption("🔐 Modo visitante. Faça login para salvar sua Carteira e Favoritos na nuvem:")
    else:
        st.markdown("### 🔐 Acesse sua conta para visualizar e salvar sua Carteira e Favoritos")

    if sso_configurado():
        lbl_sso = "🔵 Entrar com Google" if compacto else "🔵 Entrar com Google (SSO)"
        if st.button(lbl_sso, type="primary", use_container_width=True, key=f"{key_prefix}_sso"):
            auth_cfg = get_secret("auth", {})
            if isinstance(auth_cfg, dict) and "google" in auth_cfg:
                st.login("google")
            else:
                st.login()
        if not compacto:
            st.markdown("---")

    tabs_labels = ["Entrar", "Criar Conta"] if compacto else ["Entrar com E-mail e Senha", "Criar Nova Conta"]
    t_entrar, t_criar = st.tabs(tabs_labels)
    with t_entrar:
        with st.form(f"{key_prefix}_form_in"):
            em = st.text_input("E-mail:", placeholder="seu@email.com", key=f"{key_prefix}_in_em").strip().lower()
            sn = st.text_input("Senha:", type="password", key=f"{key_prefix}_in_sn")
            ok = st.form_submit_button("Entrar", type="primary", use_container_width=True)
            if ok:
                if not em or not sn:
                    st.error("Preencha e-mail e senha.")
                else:
                    try:
                        db, _ = ler_db_gist()
                        u = db["usuarios"].get(em)
                        if not u or not verificar_senha(sn, u.get("salt", ""), u.get("senha_hash", "")):
                            st.error("E-mail ou senha incorretos.")
                        else:
                            st.session_state["usuario_email"] = em
                            st.session_state["metodo_auth"] = "senha"
                            carregar_dados_usuario_nuvem(em)
                            st.rerun()
                    except Exception:
                        st.error("Erro ao verificar login. Confira as credenciais do Gist nos Secrets.")

    with t_criar:
        with st.form(f"{key_prefix}_form_up"):
            em_n = st.text_input("Seu e-mail:", placeholder="seu@email.com", key=f"{key_prefix}_up_em").strip().lower()
            sn_n = st.text_input("Crie uma senha (mín. 6 caracteres):", type="password", key=f"{key_prefix}_up_sn")
            sn_c = st.text_input("Confirme a senha:", type="password", key=f"{key_prefix}_up_sc")
            ok_n = st.form_submit_button("Criar Conta", use_container_width=True)
            if ok_n:
                if "@" not in em_n or "." not in em_n:
                    st.error("Digite um e-mail válido.")
                elif len(sn_n) < 6:
                    st.error("A senha deve ter pelo menos 6 caracteres.")
                elif sn_n != sn_c:
                    st.error("As senhas não coincidem.")
                else:
                    try:
                        db, filename = ler_db_gist()
                        if em_n in db["usuarios"] and db["usuarios"][em_n].get("senha_hash"):
                            st.error("Esse e-mail já possui conta cadastrada.")
                        else:
                            salt_h, hash_h = hash_senha(sn_n)
                            u_atual = db["usuarios"].get(em_n, {})
                            u_atual["salt"] = salt_h
                            u_atual["senha_hash"] = hash_h
                            u_atual.setdefault("favoritos", [])
                            u_atual.setdefault("lancamentos", [])
                            db["usuarios"][em_n] = u_atual
                            salvar_db_gist(db, filename)
                            st.session_state["usuario_email"] = em_n
                            st.session_state["metodo_auth"] = "senha"
                            carregar_dados_usuario_nuvem(em_n)
                            st.success("Conta criada com sucesso!")
                            st.rerun()
                    except Exception:
                        st.error("Erro ao criar conta. Confira as credenciais do Gist nos Secrets.")


@st.dialog("Adicionar Lançamento")
def modal_adicionar_lancamento(tickers_acoes: list[str]):
    op_tipo_op = ["🟢 Compra / Aplicação", "🔴 Venda / Resgate"]
    if hasattr(st, "segmented_control"):
        op_sel = st.segmented_control("Operação", op_tipo_op, default="🟢 Compra / Aplicação", label_visibility="collapsed", width="stretch")
        if not op_sel:
            op_sel = "🟢 Compra / Aplicação"
    else:
        op_sel = st.radio("Operação", op_tipo_op, horizontal=True, label_visibility="collapsed")
    eh_compra = "Compra" in op_sel

    tipo_ativo = st.selectbox("Tipo de ativo", ["Ações", "FIIs", "BDRs", "ETFs", "Criptomoedas", "Renda Fixa (CDB / LCI / LCA)"], index=0)

    if tipo_ativo == "Renda Fixa (CDB / LCI / LCA)":
        c_rf1, c_rf2 = st.columns(2)
        with c_rf1:
            inst_opcs = ["PicPay", "Banco BV", "Nubank", "Inter", "Itaú", "Bradesco", "Santander", "BTG Pactual", "XP", "C6 Bank", "Outro"]
            inst_sel = st.selectbox("Instituição / Banco", inst_opcs, index=0)
            if inst_sel == "Outro":
                inst_final = st.text_input("Nome do Banco / Corretora", placeholder="Ex: Sofisa, PagBank").strip()
            else:
                inst_final = inst_sel
        with c_rf2:
            subtipo_rf = st.selectbox(
                "Título / Tributação",
                ["CDB (IR Regressivo)", "LCI / LCA (Isento de IR)", "RDB / LC (IR Regressivo)", "Tesouro Direto (IR Regressivo)"],
                index=0,
            )

        c_rf3, c_rf4 = st.columns(2)
        with c_rf3:
            idx_opcs = ["% do CDI", "CDI + % a.a.", "Prefixado (% a.a.)", "IPCA + % a.a."]
            idx_sel = st.selectbox("Indexador", idx_opcs, index=0)
            idx_map = {"% do CDI": "CDI", "CDI + % a.a.": "CDI+", "Prefixado (% a.a.)": "Prefixado", "IPCA + % a.a.": "IPCA+"}
            idx_code = idx_map[idx_sel]
        with c_rf4:
            taxa_padrao = 102.0 if idx_code == "CDI" else (12.0 if idx_code == "Prefixado" else (6.0 if idx_code == "IPCA+" else 1.5))
            taxa_rf = st.number_input(
                "Taxa contratada (%)",
                min_value=0.0,
                value=taxa_padrao,
                step=0.5,
                format="%.2f",
                help="Para 102% do CDI informe 102,00. Para Prefixado 13,5% a.a. informe 13,50. Para IPCA+6% informe 6,00.",
            )

        c_rf5, c_rf6 = st.columns(2)
        with c_rf5:
            dt_l = st.date_input("Data da aplicação / resgate", value=datetime.now(BRT).date(), format="DD/MM/YYYY")
        with c_rf6:
            valor_rf = st.number_input("Valor aplicado / resgatado (R$)", min_value=0.0, value=0.0, step=100.0, format="%.2f")

        c_rf7, c_rf8 = st.columns([1.5, 1.0])
        taxa_lbl = (
            f"{fmt_num(taxa_rf, 0)}% CDI" if idx_code == "CDI"
            else (f"CDI+{fmt_num(taxa_rf, 1)}%" if idx_code == "CDI+" else (f"IPCA+{fmt_num(taxa_rf, 1)}%" if idx_code == "IPCA+" else f"Pre {fmt_num(taxa_rf, 1)}%"))
        )
        prefix_sub = "LCI/LCA" if "LCI" in subtipo_rf else ("Tesouro" if "Tesouro" in subtipo_rf else ("RDB" if "RDB" in subtipo_rf else "CDB"))
        sugestao_nome = f"{prefix_sub} {inst_final or 'Banco'} {taxa_lbl}".strip()
        with c_rf7:
            rf_existentes = sorted({
                str(lt["ticker"])
                for lt in consolidar_lotes_rf(st.session_state.get("lancamentos", []))
            })
            if not eh_compra and rf_existentes:
                nome_rf = st.selectbox("Título para resgatar", options=rf_existentes)
            else:
                nome_rf = st.text_input("Nome do título na carteira", value=sugestao_nome)
        with c_rf8:
            dt_venc_rf = st.date_input("Vencimento (opcional)", value=None, format="DD/MM/YYYY")

        st.markdown(
            f"<div style='background:rgba(128,128,128,0.16); padding:12px 16px; border-radius:8px; "
            f"display:flex; justify-content:space-between; align-items:center; margin:10px 0 14px 0;'>"
            f"<span style='font-weight:700; font-size:15px;'>Valor da {'aplicação' if eh_compra else 'operação de resgate'}</span>"
            f"<span style='font-weight:700; font-size:17px;'>R$ {fmt_num(valor_rf)}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )

        b1, b2 = st.columns([1, 1.4])
        with b1:
            if st.button("Cancelar", use_container_width=True):
                st.rerun()
        with b2:
            if st.button("➕ Adicionar Lançamento", type="primary", use_container_width=True):
                tem_erro = False
                if not nome_rf or not nome_rf.strip():
                    st.error("⚠️ Nome do título: Campo obrigatório")
                    tem_erro = True
                if valor_rf <= 0:
                    st.error("⚠️ Valor: Informe um valor maior que R$ 0,00")
                    tem_erro = True
                if not tem_erro:
                    isento_ir_rf = "Isento" in subtipo_rf
                    tipo_rf_save = "Renda Fixa (LCI/LCA)" if isento_ir_rf else ("Renda Fixa (Tesouro)" if "Tesouro" in subtipo_rf else "Renda Fixa (CDB)")
                    nova_lista = list(st.session_state["lancamentos"])
                    nova_lista.append({
                        "ticker": nome_rf.strip(),
                        "tipo_ativo": tipo_rf_save,
                        "qtd": float(valor_rf),
                        "preco": 1.0,
                        "custos": 0.0,
                        "data": dt_l.strftime("%Y-%m-%d"),
                        "tipo": "C" if eh_compra else "V",
                        "instituicao": inst_final,
                        "indexador": idx_code,
                        "taxa": float(taxa_rf),
                        "vencimento": dt_venc_rf.strftime("%Y-%m-%d") if dt_venc_rf else "",
                        "isento_ir": isento_ir_rf,
                    })
                    st.session_state["lancamentos"] = nova_lista
                    salvar_dados_usuario_nuvem()
                    st.rerun()
        return

    eh_cripto = (tipo_ativo == "Criptomoedas")
    if tipo_ativo == "Ações":
        ativo_sel = st.selectbox("Ativo", ["Selecionar"] + tickers_acoes, index=0)
    elif eh_cripto:
        cripto_opcs = [
            "Bitcoin (BTC)", "Ethereum (ETH)", "Solana (SOL)", "XRP (XRP)", "BNB (BNB)", "Cardano (ADA)",
            "Dogecoin (DOGE)", "Litecoin (LTC)", "Chainlink (LINK)", "Tether (USDT)", "USD Coin (USDC)", "Outra",
        ]
        cripto_sel = st.selectbox("Criptomoeda", cripto_opcs, index=0)
        if cripto_sel == "Outra":
            sigla_cripto = st.text_input("Sigla da criptomoeda", placeholder="Ex: AVAX, DOT, MATIC").strip().upper()
        else:
            sigla_cripto = cripto_sel.rsplit("(", 1)[-1].rstrip(")").strip()
        ativo_sel = f"{sigla_cripto}-BRL" if sigla_cripto else ""
        st.caption("Cotação em R$ via Yahoo Finance (par SIGLA-BRL).")
    else:
        ativo_sel = st.text_input("Ativo (código B3)", placeholder="Ex: MXRF11, IVVB11, AAPL34").strip().upper().replace(".SA", "")

    c3, c4 = st.columns(2)
    with c3:
        dt_l = st.date_input("Data da transação", value=datetime.now(BRT).date(), format="DD/MM/YYYY")
    with c4:
        if eh_cripto:
            qtd_l = st.number_input("Quantidade", min_value=0.0, value=0.0, step=0.001, format="%.8f")
        else:
            qtd_l = st.number_input("Quantidade", min_value=1.0, value=1.0, step=1.0)

    c5, c6 = st.columns(2)
    with c5:
        if eh_cripto:
            px_l = st.number_input("Preço por unidade (R$)", min_value=0.0, value=0.0, step=1.0, format="%.4f")
        else:
            px_l = st.number_input("Preço (R$)", min_value=0.0, value=0.0, step=0.10, format="%.2f")
    with c6:
        custos_l = st.number_input("Outros custos (Opcional) (R$)", min_value=0.0, value=0.0, step=0.50, format="%.2f")

    if eh_compra:
        valor_total = (qtd_l * px_l) + custos_l
    else:
        valor_total = max(0.0, (qtd_l * px_l) - custos_l)

    st.markdown(
        f"<div style='background:rgba(128,128,128,0.16); padding:12px 16px; border-radius:8px; "
        f"display:flex; justify-content:space-between; align-items:center; margin:10px 0 14px 0;'>"
        f"<span style='font-weight:700; font-size:15px;'>Valor total</span>"
        f"<span style='font-weight:700; font-size:17px;'>R$ {fmt_num(valor_total)}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )

    b1, b2 = st.columns([1, 1.4])
    with b1:
        if st.button("Cancelar", use_container_width=True):
            st.rerun()
    with b2:
        if st.button("➕ Adicionar Lançamento", type="primary", use_container_width=True):
            tem_erro = False
            if not ativo_sel or ativo_sel == "Selecionar":
                st.error("⚠️ Ativo: Campo obrigatório")
                tem_erro = True
            if eh_cripto and qtd_l <= 0:
                st.error("⚠️ Quantidade: informe uma quantidade maior que zero")
                tem_erro = True
            if px_l <= 0:
                st.error("⚠️ Preço: Valor inválido (informe um preço maior que R$ 0,00)")
                tem_erro = True
            if not tem_erro:
                nova_lista = list(st.session_state["lancamentos"])
                nova_lista.append({
                    "ticker": ativo_sel,
                    "tipo_ativo": tipo_ativo,
                    "qtd": float(qtd_l),
                    "preco": float(px_l),
                    "custos": float(custos_l),
                    "data": dt_l.strftime("%Y-%m-%d"),
                    "tipo": "C" if eh_compra else "V",
                })
                st.session_state["lancamentos"] = nova_lista
                salvar_dados_usuario_nuvem()
                st.rerun()


def _rotulo_lancamento(x: dict) -> str:
    """Descrição curta de um lançamento (usada no diálogo de exclusão)."""
    data_txt = str(x.get("data", ""))
    try:
        data_txt = pd.to_datetime(data_txt).strftime("%d/%m/%Y")
    except Exception:
        pass
    try:
        if _eh_renda_fixa(x.get("tipo_ativo", "")):
            acao = "Aplicação" if x.get("tipo", "C") == "C" else "Resgate"
            return f"{data_txt} · {acao} de R$ {fmt_num(float(x['qtd']) * float(x['preco']))}"
        acao = "Compra" if x.get("tipo", "C") == "C" else "Venda"
        qtd_f = float(x["qtd"])
        qtd_txt = f"{int(qtd_f)}" if qtd_f.is_integer() else f"{qtd_f:.8f}".rstrip("0").rstrip(".").replace(".", ",")
        return f"{data_txt} · {acao} de {qtd_txt} @ R$ {fmt_num(float(x['preco']), 2)}"
    except Exception:
        return f"{data_txt} · {x.get('ticker', '')}"


@st.dialog("🗑️ Excluir lançamento")
def modal_excluir_lancamentos(ticker: str, lanc_idx: int | None = None):
    lancs = st.session_state.get("lancamentos", [])
    idxs = [i for i, l in enumerate(lancs) if str(l.get("ticker")) == ticker]
    if lanc_idx is not None and 0 <= lanc_idx < len(lancs) and lanc_idx not in idxs:
        idxs.insert(0, lanc_idx)
    nome_exib = ticker[:-4] if ticker.endswith("-BRL") else ticker
    if not idxs:
        st.info("Nenhum lançamento encontrado para este ativo.")
        if st.button("Fechar", use_container_width=True):
            st.rerun()
        return

    nonce = st.session_state.get("_del_lanc_nonce", 0)
    if len(idxs) == 1:
        st.markdown(f"Deseja realmente excluir o lançamento de **{html.escape(nome_exib)}**?")
    else:
        st.markdown(f"**{html.escape(nome_exib)}** tem **{len(idxs)}** lançamentos. Marque os que deseja excluir:")
    marcados: list[int] = []
    for i in idxs:
        chk_def = (i == lanc_idx) if (lanc_idx is not None and lanc_idx in idxs) else (len(idxs) == 1)
        if st.checkbox(_rotulo_lancamento(lancs[i]), value=chk_def, key=f"del_lanc_{nonce}_{i}"):
            marcados.append(i)
    st.caption("⚠️ Esta ação não pode ser desfeita.")

    b1, b2 = st.columns(2)
    with b1:
        if st.button("Cancelar", use_container_width=True, key=f"del_cancel_{nonce}"):
            st.rerun()
    with b2:
        rotulo_ok = f"🗑️ Excluir {len(marcados)} lançamento(s)" if marcados else "🗑️ Excluir"
        if st.button(rotulo_ok, type="primary", use_container_width=True, disabled=not marcados, key=f"del_ok_{nonce}"):
            set_del = set(marcados)
            st.session_state["lancamentos"] = [l for i, l in enumerate(lancs) if i not in set_del]
            st.session_state["_del_lanc_nonce"] = nonce + 1
            salvar_dados_usuario_nuvem()
            st.rerun()


@st.dialog("🏦 Alterar Banco / Instituição")
def modal_alterar_banco_rf(lanc_idx: int):
    lancs = st.session_state.get("lancamentos", [])
    if not (0 <= lanc_idx < len(lancs)):
        st.info("Lançamento não encontrado.")
        if st.button("Fechar", use_container_width=True):
            st.rerun()
        return
    item = lancs[lanc_idx]
    st.markdown(f"**Título:** {html.escape(str(item.get('ticker') or ''))}")
    novo_banco = st.text_input(
        "Nome do Banco / Instituição:",
        value=str(item.get("instituicao") or ""),
        placeholder="Ex: Sofisa, Mercado Pago, PagBank, PicPay",
        key=f"rf_bank_custom_{lanc_idx}",
    ).strip()
    b1, b2 = st.columns(2)
    with b1:
        if st.button("Cancelar", use_container_width=True, key=f"rf_bank_cancel_{lanc_idx}"):
            st.rerun()
    with b2:
        if st.button("💾 Salvar Banco", type="primary", use_container_width=True, key=f"rf_bank_save_{lanc_idx}"):
            nova_lista = list(st.session_state["lancamentos"])
            nova_lista[lanc_idx] = {**nova_lista[lanc_idx], "instituicao": novo_banco}
            st.session_state["lancamentos"] = nova_lista
            salvar_dados_usuario_nuvem()
            st.rerun()


@st.dialog("✏️ Editar lançamento")
def modal_editar_lancamentos(ticker: str, lanc_idx: int | None = None):
    lancs = st.session_state.get("lancamentos", [])
    if lanc_idx is not None and 0 <= lanc_idx < len(lancs):
        idx_alvo = lanc_idx
    else:
        idxs = [i for i, l in enumerate(lancs) if str(l.get("ticker")) == ticker]
        if not idxs:
            st.info("Nenhum lançamento encontrado para este ativo.")
            if st.button("Fechar", use_container_width=True):
                st.rerun()
            return
        if len(idxs) == 1:
            idx_alvo = idxs[0]
        else:
            idx_alvo = st.selectbox(
                "Escolha o lançamento para editar:",
                options=idxs,
                format_func=lambda i: _rotulo_lancamento(lancs[i]),
                key=f"edit_pick_{ticker}",
            )

    item = lancs[idx_alvo]
    eh_rf_item = _eh_renda_fixa(item.get("tipo_ativo", ""))
    op_tipo_op = ["🟢 Compra / Aplicação", "🔴 Venda / Resgate"]
    op_def = op_tipo_op[0] if item.get("tipo", "C") == "C" else op_tipo_op[1]
    if hasattr(st, "segmented_control"):
        op_sel = st.segmented_control("Operação", op_tipo_op, default=op_def, label_visibility="collapsed", width="stretch", key=f"edit_op_{idx_alvo}")
        if not op_sel:
            op_sel = op_def
    else:
        op_sel = st.radio("Operação", op_tipo_op, index=0 if op_def == op_tipo_op[0] else 1, horizontal=True, label_visibility="collapsed", key=f"edit_op_{idx_alvo}")
    eh_compra = "Compra" in op_sel

    dt_atual = pd.to_datetime(item.get("data"), errors="coerce")
    dt_val = dt_atual.date() if pd.notna(dt_atual) else datetime.now(BRT).date()

    if eh_rf_item:
        c_rf1, c_rf2 = st.columns(2)
        with c_rf1:
            inst_opcs = ["PicPay", "Nubank", "Banco BV", "Inter", "Itaú", "Bradesco", "Santander", "BTG Pactual", "XP", "C6 Bank", "Sofisa", "Mercado Pago", "PagBank", "Outro"]
            inst_cur = str(item.get("instituicao") or "").strip()
            idx_inst = next((i for i, op in enumerate(inst_opcs) if op.lower() == inst_cur.lower()), len(inst_opcs) - 1)
            inst_sel = st.selectbox("Instituição / Banco", inst_opcs, index=idx_inst, key=f"edit_rf_inst_sel_{idx_alvo}")
            if inst_sel == "Outro":
                inst_final = st.text_input("Nome do Banco / Corretora", value=inst_cur, placeholder="Ex: Sofisa, PagBank", key=f"edit_rf_inst_txt_{idx_alvo}").strip()
            else:
                inst_final = inst_sel
        with c_rf2:
            sub_opcs = ["CDB (IR Regressivo)", "LCI / LCA (Isento de IR)", "RDB / LC (IR Regressivo)", "Tesouro Direto (IR Regressivo)"]
            ta_cur = str(item.get("tipo_ativo") or "").lower()
            idx_sub = 1 if (item.get("isento_ir") or "lci" in ta_cur or "lca" in ta_cur) else (3 if "tesouro" in ta_cur else (2 if "rdb" in ta_cur else 0))
            subtipo_rf = st.selectbox("Título / Tributação", sub_opcs, index=idx_sub, key=f"edit_rf_sub_{idx_alvo}")

        c_rf3, c_rf4 = st.columns(2)
        with c_rf3:
            idx_opcs = ["% do CDI", "CDI + % a.a.", "Prefixado (% a.a.)", "IPCA + % a.a."]
            idx_map = {"% do CDI": "CDI", "CDI + % a.a.": "CDI+", "Prefixado (% a.a.)": "Prefixado", "IPCA + % a.a.": "IPCA+"}
            inv_idx_map = {v: i for i, (_, v) in enumerate(idx_map.items())}
            idx_cur = str(item.get("indexador") or "CDI")
            idx_sel = st.selectbox("Indexador", idx_opcs, index=inv_idx_map.get(idx_cur, 0), key=f"edit_rf_idx_{idx_alvo}")
            idx_code = idx_map[idx_sel]
        with c_rf4:
            taxa_rf = st.number_input(
                "Taxa contratada (%)",
                min_value=0.0,
                value=float(item.get("taxa") if item.get("taxa") is not None else 100.0),
                step=0.5,
                format="%.2f",
                key=f"edit_rf_taxa_{idx_alvo}",
            )

        c_rf5, c_rf6 = st.columns(2)
        with c_rf5:
            dt_l = st.date_input("Data da aplicação / resgate", value=dt_val, format="DD/MM/YYYY", key=f"edit_rf_dt_{idx_alvo}")
        with c_rf6:
            val_cur = float(item.get("qtd") or 0.0) * float(item.get("preco") or 1.0)
            valor_rf = st.number_input("Valor aplicado / resgatado (R$)", min_value=0.0, value=val_cur, step=100.0, format="%.2f", key=f"edit_rf_val_{idx_alvo}")

        c_rf7, c_rf8 = st.columns([1.5, 1.0])
        with c_rf7:
            nome_rf = st.text_input("Nome do título na carteira", value=str(item.get("ticker") or ""), key=f"edit_rf_nome_{idx_alvo}")
        with c_rf8:
            venc_atual = pd.to_datetime(item.get("vencimento"), errors="coerce")
            dt_venc_rf = st.date_input("Vencimento (opcional)", value=venc_atual.date() if pd.notna(venc_atual) else None, format="DD/MM/YYYY", key=f"edit_rf_venc_{idx_alvo}")

        b1, b2 = st.columns(2)
        with b1:
            if st.button("Cancelar", use_container_width=True, key=f"edit_rf_cancel_{idx_alvo}"):
                st.rerun()
        with b2:
            if st.button("💾 Salvar Alterações", type="primary", use_container_width=True, key=f"edit_rf_save_{idx_alvo}"):
                if not nome_rf or not nome_rf.strip():
                    st.error("⚠️ Nome do título: Campo obrigatório")
                elif valor_rf <= 0:
                    st.error("⚠️ Valor: Informe um valor maior que R$ 0,00")
                else:
                    isento_ir_rf = "Isento" in subtipo_rf
                    tipo_rf_save = "Renda Fixa (LCI/LCA)" if isento_ir_rf else ("Renda Fixa (Tesouro)" if "Tesouro" in subtipo_rf else "Renda Fixa (CDB)")
                    nova_lista = list(st.session_state["lancamentos"])
                    nova_lista[idx_alvo] = {
                        **nova_lista[idx_alvo],
                        "ticker": nome_rf.strip(),
                        "tipo_ativo": tipo_rf_save,
                        "qtd": float(valor_rf),
                        "preco": 1.0,
                        "custos": 0.0,
                        "data": dt_l.strftime("%Y-%m-%d"),
                        "tipo": "C" if eh_compra else "V",
                        "instituicao": inst_final,
                        "indexador": idx_code,
                        "taxa": float(taxa_rf),
                        "vencimento": dt_venc_rf.strftime("%Y-%m-%d") if dt_venc_rf else "",
                        "isento_ir": isento_ir_rf,
                    }
                    st.session_state["lancamentos"] = nova_lista
                    salvar_dados_usuario_nuvem()
                    st.rerun()
        return

    tipos_rv = ["Ações", "FIIs", "BDRs", "ETFs", "Criptomoedas"]
    ta_rv_cur = str(item.get("tipo_ativo") or "Ações")
    if "cripto" in ta_rv_cur.lower() or str(item.get("ticker") or "").endswith("-BRL"):
        ta_rv_cur = "Criptomoedas"
    idx_ta_rv = tipos_rv.index(ta_rv_cur) if ta_rv_cur in tipos_rv else 0
    tipo_ativo = st.selectbox("Tipo de ativo", tipos_rv, index=idx_ta_rv, key=f"edit_rv_ta_{idx_alvo}")
    eh_cripto = (tipo_ativo == "Criptomoedas")
    tk_cur = str(item.get("ticker") or "")
    if eh_cripto:
        sigla_cur = tk_cur[:-4] if tk_cur.endswith("-BRL") else tk_cur
        sigla_in = st.text_input("Sigla da criptomoeda", value=sigla_cur, placeholder="Ex: BTC, ETH, SOL", key=f"edit_rv_cr_{idx_alvo}").strip().upper()
        ativo_sel = f"{sigla_in}-BRL" if sigla_in else ""
    else:
        ativo_sel = st.text_input("Ativo (código B3)", value=tk_cur, key=f"edit_rv_tk_{idx_alvo}").strip().upper().replace(".SA", "")

    c3, c4 = st.columns(2)
    with c3:
        dt_l = st.date_input("Data da transação", value=dt_val, format="DD/MM/YYYY", key=f"edit_rv_dt_{idx_alvo}")
    with c4:
        if eh_cripto:
            qtd_l = st.number_input("Quantidade", min_value=0.0, value=float(item.get("qtd") or 0.0), step=0.001, format="%.8f", key=f"edit_rv_q_{idx_alvo}")
        else:
            qtd_l = st.number_input("Quantidade", min_value=0.0001, value=max(0.0001, float(item.get("qtd") or 1.0)), step=1.0, key=f"edit_rv_q_{idx_alvo}")

    c5, c6 = st.columns(2)
    with c5:
        if eh_cripto:
            px_l = st.number_input("Preço por unidade (R$)", min_value=0.0, value=float(item.get("preco") or 0.0), step=1.0, format="%.4f", key=f"edit_rv_p_{idx_alvo}")
        else:
            px_l = st.number_input("Preço (R$)", min_value=0.0, value=float(item.get("preco") or 0.0), step=0.10, format="%.2f", key=f"edit_rv_p_{idx_alvo}")
    with c6:
        custos_l = st.number_input("Outros custos (R$)", min_value=0.0, value=float(item.get("custos") or 0.0), step=0.50, format="%.2f", key=f"edit_rv_c_{idx_alvo}")

    b1, b2 = st.columns(2)
    with b1:
        if st.button("Cancelar", use_container_width=True, key=f"edit_rv_cancel_{idx_alvo}"):
            st.rerun()
    with b2:
        if st.button("💾 Salvar Alterações", type="primary", use_container_width=True, key=f"edit_rv_save_{idx_alvo}"):
            if not ativo_sel:
                st.error("⚠️ Ativo: Campo obrigatório")
            elif qtd_l <= 0 or px_l <= 0:
                st.error("⚠️ Quantidade e preço devem ser maiores que zero")
            else:
                nova_lista = list(st.session_state["lancamentos"])
                nova_lista[idx_alvo] = {
                    **nova_lista[idx_alvo],
                    "ticker": ativo_sel,
                    "tipo_ativo": tipo_ativo,
                    "qtd": float(qtd_l),
                    "preco": float(px_l),
                    "custos": float(custos_l),
                    "data": dt_l.strftime("%Y-%m-%d"),
                    "tipo": "C" if eh_compra else "V",
                }
                st.session_state["lancamentos"] = nova_lista
                salvar_dados_usuario_nuvem()
                st.rerun()


_UUID_PLUGGY_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _obter_credenciais_pluggy() -> tuple[str, str]:
    cid = str(get_secret("PLUGGY_CLIENT_ID", "") or "").strip()
    csec = str(get_secret("PLUGGY_CLIENT_SECRET", "") or "").strip()
    if cid and csec:
        return cid, csec
    em = st.session_state.get("usuario_email", "").lower()
    if em and gist_configurado():
        try:
            db, _ = ler_db_gist()
            u_cfg = db.get("usuarios", {}).get(em, {}).get("pluggy", {})
            if u_cfg.get("client_id") and u_cfg.get("client_secret"):
                return str(u_cfg["client_id"]).strip(), str(u_cfg["client_secret"]).strip()
        except Exception:
            pass
    cid_ss = str(st.session_state.get("pluggy_client_id", "") or "").strip()
    csec_ss = str(st.session_state.get("pluggy_client_secret", "") or "").strip()
    return cid_ss, csec_ss


def _salvar_credenciais_pluggy(client_id: str, client_secret: str, salvar_nuvem: bool = True):
    cid = str(client_id or "").strip()
    csec = str(client_secret or "").strip()
    st.session_state["pluggy_client_id"] = cid
    st.session_state["pluggy_client_secret"] = csec
    em = st.session_state.get("usuario_email", "").lower()
    if salvar_nuvem and em and gist_configurado():
        try:
            db, filename = ler_db_gist()
            u = db.setdefault("usuarios", {}).setdefault(em, {})
            pluggy_cur = u.get("pluggy") if isinstance(u.get("pluggy"), dict) else {}
            u["pluggy"] = {**pluggy_cur, "client_id": cid, "client_secret": csec}
            salvar_db_gist(db, filename)
        except Exception:
            pass


def _obter_item_ids_pluggy() -> list[str]:
    itens: list[str] = []
    sec_ids = str(get_secret("PLUGGY_ITEM_IDS", "") or "")
    for uid in _UUID_PLUGGY_RE.findall(sec_ids):
        u_low = uid.lower()
        if u_low not in itens:
            itens.append(u_low)
    for uid in st.session_state.get("pluggy_item_ids", []):
        u_low = str(uid).strip().lower()
        if _UUID_PLUGGY_RE.fullmatch(u_low) and u_low not in itens:
            itens.append(u_low)
    em = st.session_state.get("usuario_email", "").lower()
    if em and gist_configurado() and not st.session_state.get("_pluggy_items_carregados"):
        try:
            db, _ = ler_db_gist()
            u_cfg = db.get("usuarios", {}).get(em, {}).get("pluggy", {})
            for uid in (u_cfg.get("item_ids") or []):
                u_low = str(uid).strip().lower()
                if _UUID_PLUGGY_RE.fullmatch(u_low) and u_low not in itens:
                    itens.append(u_low)
            st.session_state["pluggy_item_ids"] = list(itens)
            st.session_state["_pluggy_items_carregados"] = True
        except Exception:
            pass
    return itens


def _salvar_item_ids_pluggy(item_ids: list[str]):
    limpos: list[str] = []
    for uid in item_ids:
        u_low = str(uid or "").strip().lower()
        if _UUID_PLUGGY_RE.fullmatch(u_low) and u_low not in limpos:
            limpos.append(u_low)
    st.session_state["pluggy_item_ids"] = limpos
    st.session_state["_pluggy_items_carregados"] = True
    em = st.session_state.get("usuario_email", "").lower()
    if em and gist_configurado():
        try:
            db, filename = ler_db_gist()
            u = db.setdefault("usuarios", {}).setdefault(em, {})
            pluggy_cur = u.get("pluggy") if isinstance(u.get("pluggy"), dict) else {}
            u["pluggy"] = {**pluggy_cur, "item_ids": limpos}
            salvar_db_gist(db, filename)
        except Exception:
            pass


def _pluggy_autenticar(client_id: str, client_secret: str) -> tuple[str | None, str | None]:
    try:
        url = "https://api.pluggy.ai/auth"
        payload = {"clientId": client_id, "clientSecret": client_secret}
        resp = requests.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=12)
        if resp.status_code == 200:
            js = resp.json()
            api_key = js.get("apiKey")
            if api_key:
                return api_key, None
        return None, f"HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as exc:
        return None, str(exc)


def _pluggy_gerar_connect_token(api_key: str, client_user_id: str = "") -> tuple[str | None, str | None]:
    try:
        url = "https://api.pluggy.ai/connect_token"
        headers = {"Content-Type": "application/json", "X-API-KEY": api_key}
        payload = {}
        if client_user_id:
            safe_uid = hashlib.sha256(client_user_id.encode("utf-8")).hexdigest()[:24]
            payload["options"] = {"clientUserId": safe_uid}
        resp = requests.post(url, json=payload, headers=headers, timeout=12)
        if resp.status_code in (200, 201):
            js = resp.json()
            tok = js.get("accessToken")
            if tok:
                return tok, None
        return None, f"HTTP {resp.status_code}: {resp.text[:180]}"
    except Exception as exc:
        return None, str(exc)


def _pluggy_listar_items(api_key: str, item_ids: list[str] | None = None) -> tuple[list[dict], list[str]]:
    headers = {"X-API-KEY": api_key}
    items_por_id: dict[str, dict] = {}
    erros: list[str] = []

    # 1) Tenta GET /v2/items (funciona apenas em planos pagos com recurso habilitado; no Free/Meu Pluggy retorna 403)
    try:
        next_qs = ""
        for _ in range(5):
            resp_v2 = requests.get(f"https://api.pluggy.ai/v2/items{next_qs}", headers=headers, timeout=12)
            if resp_v2.status_code != 200:
                break
            js_v2 = resp_v2.json()
            for it in (js_v2.get("results") or []):
                if it.get("id"):
                    items_por_id[str(it["id"]).lower()] = it
            next_val = js_v2.get("next")
            if not next_val:
                break
            next_qs = next_val if str(next_val).startswith("?") else f"?after={next_val}"
    except Exception:
        pass

    # 2) Busca individualmente cada Item ID salvo (compatível com Free / Meu Pluggy)
    for it_id in (item_ids or []):
        it_low = str(it_id or "").strip().lower()
        if not it_low or it_low in items_por_id:
            continue
        try:
            resp = requests.get(f"https://api.pluggy.ai/items/{it_low}", headers=headers, timeout=12)
            if resp.status_code == 200:
                js = resp.json()
                if js.get("id"):
                    items_por_id[str(js["id"]).lower()] = js
            else:
                erros.append(f"Item {it_low[:8]}…: HTTP {resp.status_code} ({resp.text[:120]})")
        except Exception as exc:
            erros.append(f"Item {it_low[:8]}…: {exc}")

    return list(items_por_id.values()), erros


def _pluggy_listar_transacoes_investimento(api_key: str, inv: dict) -> list[dict]:
    """Busca o histórico paginado de transações (BUY/SELL/INTEREST) de um investimento na Pluggy."""
    txs_map: dict[str, dict] = {}

    def _add_tx(tx: dict):
        if not isinstance(tx, dict):
            return
        tx_id = str(tx.get("id") or "")
        chave = tx_id or f"{tx.get('type')}|{tx.get('tradeDate') or tx.get('date')}|{tx.get('amount')}|{tx.get('quantity')}"
        if chave not in txs_map:
            txs_map[chave] = tx

    for tx_inline in (inv.get("transactions") or []):
        _add_tx(tx_inline)

    inv_id = str(inv.get("id") or "").strip()
    if inv_id:
        headers = {"X-API-KEY": api_key}
        page = 1
        while page <= 10:
            try:
                url = f"https://api.pluggy.ai/investments/{inv_id}/transactions?page={page}&pageSize=500"
                resp = requests.get(url, headers=headers, timeout=14)
                if resp.status_code != 200:
                    break
                js = resp.json()
                lote = js.get("results") or []
                for tx in lote:
                    _add_tx(tx)
                total_pages = int(js.get("totalPages") or 1)
                if page >= total_pages or not lote:
                    break
                page += 1
            except Exception:
                break

    return list(txs_map.values())


def _pluggy_listar_investimentos(
    api_key: str,
    item_ids: list[str],
    nomes_por_item: dict[str, str] | None = None,
) -> tuple[list[dict], list[str]]:
    headers = {"X-API-KEY": api_key}
    todos: list[dict] = []
    erros: list[str] = []
    nomes_map = nomes_por_item or {}

    for it_id in item_ids:
        it_low = str(it_id or "").strip().lower()
        if not it_low:
            continue
        page = 1
        while page <= 10:
            try:
                url = f"https://api.pluggy.ai/investments?itemId={it_low}&page={page}&pageSize=500"
                resp = requests.get(url, headers=headers, timeout=16)
                if resp.status_code != 200:
                    erros.append(f"Item {it_low[:8]}…: HTTP {resp.status_code} ({resp.text[:140]})")
                    break
                js = resp.json()
                lote = js.get("results") or []
                for inv in lote:
                    if isinstance(inv, dict) and nomes_map.get(it_low):
                        inv["_item_connector_name"] = nomes_map[it_low]
                todos.extend(lote)
                total_pages = int(js.get("totalPages") or 1)
                if page >= total_pages or not lote:
                    break
                page += 1
            except Exception as exc:
                erros.append(f"Item {it_low[:8]}…: {exc}")
                break

    # Busca histórico de movimentações (BUY/SELL/INTEREST) de cada investimento em paralelo
    alvos_tx = [inv for inv in todos if isinstance(inv, dict) and inv.get("id")]
    if alvos_tx:
        with ThreadPoolExecutor(max_workers=4) as ex_tx:
            for inv_obj, txs in zip(alvos_tx, ex_tx.map(lambda x: _pluggy_listar_transacoes_investimento(api_key, x), alvos_tx)):
                inv_obj["_transactions"] = txs

    return todos, erros


def _converter_investimentos_pluggy(investimentos: list[dict], set_acoes: set[str]) -> tuple[list[dict], list[dict]]:
    hoje_iso = datetime.now(BRT).strftime("%Y-%m-%d")
    convertidos: list[dict] = []
    proventos_of: list[dict] = []
    proventos_vistos: set[tuple[str, str, float]] = set()

    for inv in investimentos:
        status_s = str(inv.get("status") or "").upper()
        name_raw = str(inv.get("name") or "").strip()
        code_raw = str(inv.get("code") or "").strip()
        type_s = str(inv.get("type") or "").upper()
        subtype_s = str(inv.get("subtype") or "").upper()
        balance = float(inv.get("balance") if inv.get("balance") is not None else (inv.get("amount") or 0.0))
        amount_v = float(inv.get("amount") or 0.0)
        txs_raw = inv.get("_transactions") or inv.get("transactions") or []

        eh_rf_pluggy = (
            type_s in ("FIXED_INCOME", "TREASURY")
            or any(k in subtype_s for k in ("CDB", "LCI", "LCA", "RDB", "CRI", "CRA", "DEBENTURE", "TREASURY"))
            or any(k in name_raw.lower() for k in ("cdb", "lci", "lca", "rdb", "caixinha", "cofrinho", "tesouro"))
        )

        # Mesmo em posições já encerradas (TOTAL_WITHDRAWAL), ainda podemos resgatar histórico BUY/SELL/INTEREST
        if not eh_rf_pluggy and txs_raw:
            cand_tk_chk = _extrair_ticker_b3(code_raw) or _extrair_ticker_b3(name_raw)
            if cand_tk_chk:
                for tx in txs_raw:
                    if str(tx.get("type") or "").upper() == "INTEREST":
                        dt_tx = _parse_data_import(tx.get("tradeDate") or tx.get("date"))
                        amt_tx = _parse_num_import(tx.get("netAmount")) or _parse_num_import(tx.get("amount")) or _parse_num_import(tx.get("value"))
                        if dt_tx and amt_tx and amt_tx > 0:
                            ch_p = (cand_tk_chk, dt_tx, round(float(amt_tx), 2))
                            if ch_p not in proventos_vistos:
                                proventos_vistos.add(ch_p)
                                proventos_of.append({"ticker": cand_tk_chk, "data": dt_tx, "valor": float(amt_tx)})

        if status_s == "TOTAL_WITHDRAWAL" or (balance <= 0.0 and amount_v <= 0.0):
            continue

        inst_dict = inv.get("institution") if isinstance(inv.get("institution"), dict) else {}
        inst_nome = str(
            inst_dict.get("name")
            or inv.get("institutionName")
            or inv.get("_item_connector_name")
            or inv.get("issuer")
            or ""
        ).strip()

        if eh_rf_pluggy:
            txt_all = f"{name_raw} {code_raw} {subtype_s}".lower()
            rate_type = str(inv.get("rateType") or "").upper()
            rate_num = _parse_num_import(inv.get("rate"))
            fixed_num = _parse_num_import(inv.get("fixedAnnualRate"))
            annual_num = _parse_num_import(inv.get("annualRate"))

            if rate_type == "IPCA" or "ipca" in txt_all:
                idx_code = "IPCA+"
                taxa_val = fixed_num if fixed_num is not None else (rate_num if rate_num is not None else annual_num)
            elif rate_type in ("CDI", "SELIC"):
                if fixed_num is not None and fixed_num > 0 and (rate_num is None or rate_num == 0 or rate_num == 100):
                    idx_code = "CDI+"
                    taxa_val = fixed_num
                else:
                    idx_code = "CDI"
                    taxa_val = rate_num if rate_num is not None else fixed_num
            elif "pre" in txt_all or (fixed_num is not None and fixed_num > 0 and not rate_type):
                idx_code = "Prefixado"
                taxa_val = fixed_num if fixed_num is not None else (rate_num if rate_num is not None else annual_num)
            elif "+" in txt_all and any(k in txt_all for k in ("cdi", "di", "selic")):
                idx_code = "CDI+"
                taxa_val = fixed_num if fixed_num is not None else rate_num
            else:
                idx_code = "CDI"
                taxa_val = rate_num if rate_num is not None else (fixed_num if fixed_num is not None else annual_num)

            if taxa_val is None:
                m_tx = re.search(r"(\d+(?:[.,]\d+)?)\s*%", name_raw)
                taxa_val = _parse_num_import(m_tx.group(1)) if m_tx else (100.0 if idx_code == "CDI" else 0.0)
            elif idx_code == "CDI" and 0.0 < taxa_val <= 3.0:
                taxa_val *= 100.0

            val_ap = float(inv.get("amountOriginal") or inv.get("amount") or balance)
            if val_ap <= 0.0:
                val_ap = balance
            if val_ap <= 0.0:
                continue

            dts_buy_rf = [
                _parse_data_import(tx.get("tradeDate") or tx.get("date"))
                for tx in txs_raw
                if str(tx.get("type") or "").upper() == "BUY"
            ]
            dts_buy_rf = [d for d in dts_buy_rf if d]
            dt_em = _parse_data_import(inv.get("issueDate")) or (min(dts_buy_rf) if dts_buy_rf else None) or _parse_data_import(inv.get("date")) or hoje_iso
            dt_vc = _parse_data_import(inv.get("dueDate")) or ""
            isento = bool(inv.get("taxExempt")) or any(k in txt_all for k in ("lci", "lca", "cri", "cra"))
            eh_tes = "TREASURY" in type_s or "tesouro" in txt_all
            tipo_at = "Renda Fixa (Tesouro)" if eh_tes else ("Renda Fixa (LCI/LCA)" if isento else "Renda Fixa (CDB)")

            taxa_lbl = (
                f"{fmt_num(taxa_val, 0)}% CDI" if idx_code == "CDI"
                else (f"CDI+{fmt_num(taxa_val, 1)}%" if idx_code == "CDI+" else (f"IPCA+{fmt_num(taxa_val, 1)}%" if idx_code == "IPCA+" else f"Pre {fmt_num(taxa_val, 1)}%"))
            )
            inst_curta = inst_nome.split(" - ")[0][:20] if inst_nome else ""
            prefix_sub = "LCI/LCA" if isento else ("Tesouro" if eh_tes else "CDB")
            rotulo_rf = name_raw if eh_tes else " ".join(p for p in (prefix_sub, inst_curta, taxa_lbl) if p)

            convertidos.append({
                "ticker": rotulo_rf,
                "tipo_ativo": tipo_at,
                "qtd": val_ap,
                "preco": 1.0,
                "custos": 0.0,
                "data": dt_em,
                "tipo": "C",
                "instituicao": inst_nome,
                "indexador": idx_code,
                "taxa": float(taxa_val),
                "vencimento": dt_vc,
                "isento_ir": isento,
                "valor_atual_ref": balance,
            })
        else:
            cand_tk = _extrair_ticker_b3(code_raw) or _extrair_ticker_b3(name_raw)
            if not cand_tk:
                continue
            qtd_v = _parse_num_import(inv.get("quantity")) or _parse_num_import(inv.get("amount"))
            px_v = _parse_num_import(inv.get("value"))
            if (px_v is None or px_v <= 0) and qtd_v and qtd_v > 0 and balance > 0:
                px_v = balance / qtd_v
            if (qtd_v is None or qtd_v <= 0) and px_v and px_v > 0 and balance > 0:
                qtd_v = balance / px_v
            if not qtd_v or qtd_v <= 0 or not px_v or px_v <= 0:
                continue

            tipo_rv = _inferir_tipo_ativo_b3(cand_tk, subtype_s.lower(), name_raw.lower(), set_acoes)
            txs_rv: list[dict] = []
            for tx in txs_raw:
                tx_tp = str(tx.get("type") or "").upper()
                if tx_tp not in ("BUY", "SELL"):
                    continue
                dt_tx = _parse_data_import(tx.get("tradeDate") or tx.get("date"))
                q_tx = _parse_num_import(tx.get("quantity"))
                p_tx = _parse_num_import(tx.get("value"))
                a_tx = _parse_num_import(tx.get("amount"))
                if (p_tx is None or p_tx <= 0) and a_tx and a_tx > 0 and q_tx and q_tx > 0:
                    p_tx = a_tx / q_tx
                if (q_tx is None or q_tx <= 0) and a_tx and a_tx > 0 and p_tx and p_tx > 0:
                    q_tx = a_tx / p_tx
                if not dt_tx or not q_tx or q_tx <= 0 or not p_tx or p_tx <= 0:
                    continue
                exp_d = tx.get("expenses") if isinstance(tx.get("expenses"), dict) else {}
                custos_tx = sum(float(_parse_num_import(v) or 0.0) for v in exp_d.values())
                txs_rv.append({
                    "ticker": cand_tk,
                    "tipo_ativo": tipo_rv,
                    "qtd": float(q_tx),
                    "preco": float(p_tx),
                    "custos": float(custos_tx),
                    "data": dt_tx,
                    "tipo": "C" if tx_tp == "BUY" else "V",
                })

            if txs_rv:
                txs_rv.sort(key=lambda x: x["data"])
                saldo_tx = sum(x["qtd"] if x["tipo"] == "C" else -x["qtd"] for x in txs_rv)
                qtd_rest = float(qtd_v) - max(0.0, saldo_tx)
                if qtd_rest > 0.001:
                    # Ações compradas antes da janela histórica do Open Finance entram como saldo inicial anterior à 1ª transação
                    dt_min_tx = pd.to_datetime(txs_rv[0]["data"], errors="coerce")
                    dt_iss = _parse_data_import(inv.get("issueDate"))
                    if dt_iss and pd.notna(dt_min_tx) and dt_iss < txs_rv[0]["data"]:
                        dt_ini_rest = dt_iss
                    elif pd.notna(dt_min_tx):
                        dt_ini_rest = (dt_min_tx - timedelta(days=1)).strftime("%Y-%m-%d")
                    else:
                        dt_ini_rest = hoje_iso
                    convertidos.append({
                        "ticker": cand_tk,
                        "tipo_ativo": tipo_rv,
                        "qtd": float(qtd_rest),
                        "preco": float(px_v),
                        "custos": 0.0,
                        "data": dt_ini_rest,
                        "tipo": "C",
                    })
                convertidos.extend(txs_rv)
            else:
                dt_cand = _parse_data_import(inv.get("issueDate") or inv.get("date")) or hoje_iso
                convertidos.append({
                    "ticker": cand_tk,
                    "tipo_ativo": tipo_rv,
                    "qtd": float(qtd_v),
                    "preco": float(px_v),
                    "custos": 0.0,
                    "data": dt_cand,
                    "tipo": "C",
                })
    return convertidos, proventos_of


@st.dialog("🔄 Sincronizar via Open Finance (Pluggy)", width="large")
def modal_sincronizar_pluggy(tickers_acoes: list[str]):
    st.caption(
        "Conecte e sincronize automaticamente seus investimentos do **Nubank**, **PicPay**, **Banco BV** e outros bancos "
        "usando o Open Finance oficial via Pluggy (gratuito para uso pessoal)."
    )

    st.markdown(
        "<style>"
        "div[data-testid='stElementContainer']:has(input[aria-label='pluggy_item_bridge_input']),"
        "div.element-container:has(input[aria-label='pluggy_item_bridge_input']){"
        "position:fixed!important;left:-9999px!important;top:0!important;width:1px!important;height:1px!important;"
        "opacity:0!important;pointer-events:none!important;overflow:hidden!important;margin:0!important;padding:0!important;}"
        "</style>",
        unsafe_allow_html=True,
    )

    def _ao_receber_item_pluggy():
        raw_it = st.session_state.get("pluggy_item_bridge", "").strip()
        st.session_state["pluggy_item_bridge"] = ""
        if not raw_it:
            return
        ids_novos = _UUID_PLUGGY_RE.findall(raw_it.split("|", 1)[0])
        if ids_novos:
            atuais_ids = _obter_item_ids_pluggy()
            combinados = list(dict.fromkeys(atuais_ids + [x.lower() for x in ids_novos]))
            _salvar_item_ids_pluggy(combinados)
            st.session_state["_pluggy_widget_ativo"] = False
            st.session_state["_pluggy_msg_item_ok"] = f"Conexão vinculada com sucesso ({ids_novos[0][:8]}…)! Agora clique em ⚡ Puxar Investimentos."

    st.text_input(
        "pluggy_item_bridge_input",
        key="pluggy_item_bridge",
        label_visibility="collapsed",
        on_change=_ao_receber_item_pluggy,
    )

    msg_item_ok = st.session_state.pop("_pluggy_msg_item_ok", None)
    if msg_item_ok:
        st.success(msg_item_ok)

    client_id, client_secret = _obter_credenciais_pluggy()

    if not client_id or not client_secret:
        st.markdown(
            "<div style='background:rgba(59,130,246,0.12); border:1px solid rgba(59,130,246,0.35); border-radius:10px; padding:12px 14px; margin-bottom:12px; font-size:13px; line-height:1.45;'>"
            "<strong>🔑 Como obter suas chaves gratuitas em 2 minutos:</strong><br>"
            "1. Crie uma conta grátis em <a href='https://dashboard.pluggy.ai' target='_blank' style='color:#60a5fa;'>dashboard.pluggy.ai ↗</a>.<br>"
            "2. No menu lateral, clique em <strong>Applications</strong> e copie seu <strong>Client ID</strong> e <strong>Client Secret</strong>.<br>"
            "3. Cole abaixo (elas ficarão salvas com segurança na sua conta)."
            "</div>",
            unsafe_allow_html=True,
        )
        with st.form("form_pluggy_creds"):
            cid_in = st.text_input("Client ID:", value=client_id, placeholder="Ex: 4a2b9c8d-...").strip()
            csec_in = st.text_input("Client Secret:", value=client_secret, type="password", placeholder="Ex: 9f8e7d6c-...").strip()
            salvar_nuvem = st.checkbox("Salvar credenciais na minha conta na nuvem", value=True)
            if st.form_submit_button("💾 Salvar e Conectar", type="primary", use_container_width=True):
                if not cid_in or not csec_in:
                    st.error("Preencha Client ID e Client Secret.")
                else:
                    _salvar_credenciais_pluggy(cid_in, csec_in, salvar_nuvem=salvar_nuvem)
                    st.success("Credenciais salvas!")
                    st.rerun()
        return

    with st.spinner("Autenticando na Pluggy..."):
        api_key, err_auth = _pluggy_autenticar(client_id, client_secret)

    if not api_key:
        st.error(f"Erro ao autenticar na Pluggy: {err_auth}")
        st.caption("Verifique se seu Client ID e Client Secret estão corretos em dashboard.pluggy.ai.")
        if st.button("✏️ Alterar Credenciais da Pluggy", use_container_width=True, key="pluggy_btn_alterar_creds"):
            st.session_state["pluggy_client_id"] = ""
            st.session_state["pluggy_client_secret"] = ""
            st.rerun()
        return

    item_ids_salvos = _obter_item_ids_pluggy()
    items_pluggy, errs_items = _pluggy_listar_items(api_key, item_ids_salvos)
    # Mescla eventuais novos IDs retornados por /v2/items na lista salva
    ids_encontrados = [str(it.get("id") or "").lower() for it in items_pluggy if it.get("id")]
    todos_item_ids = list(dict.fromkeys(item_ids_salvos + ids_encontrados))
    if ids_encontrados and todos_item_ids != item_ids_salvos:
        _salvar_item_ids_pluggy(todos_item_ids)
        item_ids_salvos = todos_item_ids

    st.markdown("##### 🏦 Bancos e Corretoras Conectados")
    if items_pluggy:
        cards_bancos = []
        for it in items_pluggy:
            conn = it.get("connector") or {}
            banco_nm = conn.get("name") or "Instituição"
            banco_status = str(it.get("status") or "").upper()
            it_id_cur = str(it.get("id") or "")
            status_cor = "#22c55e" if banco_status in ("UPDATED", "COMPLETED") else ("#ef4444" if "ERROR" in banco_status else "#f59e0b")
            cards_bancos.append(
                f"<span style='display:inline-flex; align-items:center; gap:6px; padding:4px 10px; border-radius:8px; "
                f"background:rgba(255,255,255,0.04); border:1px solid rgba(255,255,255,0.12); font-size:12.5px;' title='Item ID: {html.escape(it_id_cur)}'>"
                f"<span style='width:8px; height:8px; border-radius:50%; background:{status_cor};'></span>"
                f"<strong>{html.escape(banco_nm)}</strong> ({html.escape(banco_status)}) · <code style='font-size:11px;'>{html.escape(it_id_cur[:8])}…</code>"
                f"</span>"
            )
        st.markdown(
            f"<div style='display:flex; flex-wrap:wrap; gap:8px; margin-bottom:10px;'>{''.join(cards_bancos)}</div>",
            unsafe_allow_html=True,
        )
    else:
        st.info(
            "Nenhuma conexão vinculada ainda. No plano gratuito (Meu Pluggy), conecte pelo botão abaixo escolhendo **MeuPluggy** "
            "ou cole o **Item ID** gerado no painel da Pluggy."
        )

    for err_i in errs_items:
        st.warning(err_i)

    with st.expander("🆔 Gerenciar Item IDs manualmente (Meu Pluggy / Dashboard Pluggy)", expanded=not bool(items_pluggy)):
        st.markdown(
            "<div style='font-size:12.5px; line-height:1.5; opacity:0.9; margin-bottom:8px;'>"
            "<strong>Por que isso é necessário no plano gratuito?</strong> A Pluggy bloqueia a listagem automática de conexões (<code>GET /v2/items</code>) "
            "em contas gratuitas / <em>Meu Pluggy</em>. Para sincronizar:<br>"
            "1. Conecte seus bancos (Nubank, PicPay, Banco BV, etc.) em <a href='https://meu.pluggy.ai' target='_blank' style='color:#60a5fa;'>meu.pluggy.ai ↗</a>.<br>"
            "2. Em <a href='https://dashboard.pluggy.ai' target='_blank' style='color:#60a5fa;'>dashboard.pluggy.ai ↗</a> → <strong>Applications</strong> → sua aplicação → <strong>Demo</strong> → <strong>Connect Account</strong> → escolha <strong>MeuPluggy</strong> e faça login.<br>"
            "3. Em <strong>Connected Items</strong>, copie cada <strong>Item ID</strong> (UUID) e cole abaixo (ou use o botão <em>Conectar Novo Banco / Corretora</em> escolhendo <strong>MeuPluggy</strong>)."
            "</div>",
            unsafe_allow_html=True,
        )
        c_id_in, c_id_btn = st.columns([3.0, 1.1], vertical_alignment="bottom")
        with c_id_in:
            novos_ids_txt = st.text_area(
                "Item IDs conectados (um por linha ou separados por vírgula):",
                value="\n".join(item_ids_salvos),
                height=78,
                placeholder="Ex: e062ab2b-9006-4c3a-9c56-1234567890ab",
                key="pluggy_item_ids_input",
            )
        with c_id_btn:
            if st.button("💾 Salvar IDs", use_container_width=True, key="pluggy_btn_save_ids"):
                extraidos = [x.lower() for x in _UUID_PLUGGY_RE.findall(novos_ids_txt or "")]
                _salvar_item_ids_pluggy(extraidos)
                st.session_state.pop("_pluggy_preview_investimentos", None)
                st.success(f"{len(extraidos)} Item ID(s) salvo(s)!")
                st.rerun()

    c_btn_conn, c_btn_sync = st.columns([1.3, 1.0])
    with c_btn_conn:
        abrir_conector = st.button("🔗 Conectar Novo Banco / Corretora", type="primary", use_container_width=True, key="pluggy_btn_open_conn")
    with c_btn_sync:
        disparar_sync = st.button("⚡ Puxar Investimentos", use_container_width=True, key="pluggy_btn_sync")

    if abrir_conector or st.session_state.get("_pluggy_widget_ativo"):
        st.session_state["_pluggy_widget_ativo"] = True
        em_user = st.session_state.get("usuario_email", "")
        tok_widget, err_tok = _pluggy_gerar_connect_token(api_key, client_user_id=em_user)
        if not tok_widget:
            st.error(f"⚠️ Erro ao gerar token de conexão com a Pluggy: {err_tok}")
        else:
            tok_json = json.dumps(tok_widget)
            html_widget = """
            <!DOCTYPE html>
            <html>
            <head>
              <meta charset="utf-8">
              <meta name="viewport" content="width=device-width, initial-scale=1">
              <style>
                html, body {
                  margin: 0;
                  padding: 0;
                  width: 100%;
                  min-height: 100%;
                  background: #14161d;
                  color: #e4e4e7;
                  font-family: system-ui, -apple-system, sans-serif;
                }
                .pc-box {
                  padding: 16px 18px;
                  display: flex;
                  flex-direction: column;
                  gap: 12px;
                }
                .pc-status {
                  padding: 12px 14px;
                  border-radius: 10px;
                  background: rgba(59,130,246,0.12);
                  border: 1px solid rgba(59,130,246,0.35);
                  font-size: 13px;
                  line-height: 1.45;
                  color: #cbd5e1;
                }
                .pc-actions {
                  display: flex;
                  flex-wrap: wrap;
                  gap: 10px;
                }
                .pc-btn {
                  padding: 9px 14px;
                  border-radius: 8px;
                  border: 1px solid rgba(59,130,246,0.55);
                  background: #2563eb;
                  color: #ffffff;
                  font-size: 13px;
                  font-weight: 600;
                  cursor: pointer;
                }
                .pc-btn:hover { background: #1d4ed8; }
                .pc-btn-sec {
                  background: rgba(255,255,255,0.06);
                  border-color: rgba(255,255,255,0.18);
                  color: #e4e4e7;
                }
                .pc-btn-sec:hover { background: rgba(255,255,255,0.12); }
              </style>
            </head>
            <body>
              <div class="pc-box">
                <div id="pluggy-status" class="pc-status">
                  ⏳ Abrindo Pluggy Connect...<br>
                  <small style="opacity:0.8;">Dica: em conta gratuita, escolha o conector <strong>MeuPluggy</strong> e entre com sua conta do <em>meu.pluggy.ai</em>.</small>
                </div>
                <div class="pc-actions">
                  <button type="button" id="btn-reabrir-pluggy" class="pc-btn">🔄 Abrir Conector Pluggy</button>
                  <button type="button" id="btn-popup-pluggy" class="pc-btn pc-btn-sec">🪟 Abrir em Nova Aba (alternativo)</button>
                </div>
              </div>
              <script>
                (function() {
                  const token = __PLUGGY_TOKEN_JSON__;
                  const stEl = document.getElementById("pluggy-status");

                  function setStatus(htmlTxt) {
                    if (stEl) stEl.innerHTML = htmlTxt;
                  }

                  function sendItemBridge(itemId) {
                    try {
                      const pDoc = window.parent && window.parent.document;
                      if (!pDoc) return false;
                      const inp = pDoc.querySelector('input[aria-label="pluggy_item_bridge_input"]');
                      if (!inp) return false;
                      const setter = Object.getOwnPropertyDescriptor(window.parent.HTMLInputElement.prototype, "value").set;
                      setter.call(inp, itemId + "|" + Date.now());
                      inp.dispatchEvent(new Event("input", { bubbles: true }));
                      inp.dispatchEvent(new Event("change", { bubbles: true }));
                      setTimeout(function() {
                        const evInit = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
                        inp.dispatchEvent(new KeyboardEvent("keydown", evInit));
                        inp.dispatchEvent(new KeyboardEvent("keyup", evInit));
                        inp.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
                      }, 40);
                      return true;
                    } catch (e) {
                      return false;
                    }
                  }

                  function ensurePluggyScript(winTarget, docTarget, cb) {
                    if (winTarget.PluggyConnect) {
                      cb(null);
                      return;
                    }
                    const urls = [
                      "https://cdn.pluggy.ai/pluggy-connect/latest/pluggy-connect.js",
                      "https://cdn.pluggy.ai/pluggy-connect/v2.8.2/pluggy-connect.js"
                    ];
                    let idx = 0;
                    function tryNext() {
                      if (idx >= urls.length) {
                        cb(new Error("Não foi possível carregar o script da Pluggy."));
                        return;
                      }
                      const sc = docTarget.createElement("script");
                      sc.src = urls[idx++];
                      sc.async = true;
                      sc.onload = function() {
                        if (winTarget.PluggyConnect) cb(null);
                        else tryNext();
                      };
                      sc.onerror = tryNext;
                      docTarget.head.appendChild(sc);
                    }
                    tryNext();
                  }

                  function launchPluggy(useParent) {
                    let tWin = window;
                    let tDoc = document;
                    if (useParent) {
                      try {
                        if (window.parent && window.parent.document && window.parent.location && window.parent.location.protocol.indexOf("http") === 0) {
                          tWin = window.parent;
                          tDoc = window.parent.document;
                        }
                      } catch (e) {}
                    }
                    try {
                      if (!tDoc.getElementById("pluggy-zindex-fix")) {
                        const css = tDoc.createElement("style");
                        css.id = "pluggy-zindex-fix";
                        css.textContent = '[id^="zoid-pluggy-connect"],[class*="zoid-outlet"]{z-index:2147483647!important;}';
                        tDoc.head.appendChild(css);
                      }
                    } catch (e) {}

                    setStatus("⏳ Carregando conector seguro da Pluggy...");
                    ensurePluggyScript(tWin, tDoc, function(err) {
                      if (err) {
                        setStatus("<span style='color:#f87171;'>⚠️ " + err.message + " Use o botão <strong>Abrir em Nova Aba</strong> abaixo.</span>");
                        return;
                      }
                      try {
                        const pc = new tWin.PluggyConnect({
                          connectToken: token,
                          includeSandbox: false,
                          onOpen: function() {
                            setStatus("✅ Conector aberto! Conclua a conexão na janela da Pluggy (escolha <strong>MeuPluggy</strong> para conta gratuita).");
                          },
                          onSuccess: function(itemData) {
                            const itemId = (itemData && itemData.item && itemData.item.id)
                              ? itemData.item.id
                              : (itemData && itemData.id ? itemData.id : "");
                            if (itemId) {
                              const okBridge = sendItemBridge(itemId);
                              setStatus(
                                "<span style='color:#4ade80;font-weight:700;'>✓ Banco conectado!</span> Item ID: <code>" + itemId + "</code>" +
                                (okBridge ? " (salvo automaticamente)" : " — copie este ID e cole em <em>Gerenciar Item IDs</em>.")
                              );
                            } else {
                              setStatus("<span style='color:#4ade80;font-weight:700;'>✓ Conexão concluída! Clique em ⚡ Puxar Investimentos.</span>");
                            }
                          },
                          onError: function(errObj) {
                            const msg = (errObj && (errObj.message || errObj.code)) ? (errObj.message || errObj.code) : "Erro ao conectar";
                            const errItemId = errObj && errObj.data && errObj.data.item && errObj.data.item.id ? errObj.data.item.id : "";
                            if (errItemId) sendItemBridge(errItemId);
                            setStatus("<span style='color:#f87171;'>⚠️ " + msg + (errItemId ? " (Item ID: <code>" + errItemId + "</code>)" : "") + "</span>");
                          },
                          onClose: function() {
                            if (stEl && stEl.textContent.indexOf("✓") === -1) {
                              setStatus("Conector fechado. Se já autorizou seu banco, clique em <strong>⚡ Puxar Investimentos</strong>.");
                            }
                          }
                        });
                        pc.init();
                      } catch (e) {
                        setStatus("<span style='color:#f87171;'>⚠️ Erro ao abrir o conector: " + e.message + ". Tente <strong>Abrir em Nova Aba</strong>.</span>");
                      }
                    });
                  }

                  document.getElementById("btn-reabrir-pluggy").addEventListener("click", function() {
                    launchPluggy(true);
                  });

                  document.getElementById("btn-popup-pluggy").addEventListener("click", function() {
                    const popupHtml = "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Pluggy Connect</title>" +
                      "<script src='https://cdn.pluggy.ai/pluggy-connect/latest/pluggy-connect.js'><\\/script></head>" +
                      "<body style='background:#111;color:#fff;font-family:sans-serif;padding:20px;text-align:center;'>" +
                      "<div id='msg'>Abrindo Pluggy Connect...</div>" +
                      "<script>const pc=new PluggyConnect({connectToken:" + JSON.stringify(token) + ",includeSandbox:false," +
                      "onSuccess:function(d){const id=(d&&d.item&&d.item.id)||'';document.getElementById('msg').innerHTML='<h3>Conectado!</h3><p>Copie o Item ID abaixo e cole no painel:</p><code style=\"font-size:15px;background:#222;padding:8px 12px;border-radius:6px;\">'+id+'</code>';}," +
                      "onError:function(e){document.getElementById('msg').textContent='Erro: '+(e&&e.message?e.message:JSON.stringify(e));}" +
                      "});pc.init();<\\/script></body></html>";
                    const blob = new Blob([popupHtml], { type: "text/html" });
                    const url = URL.createObjectURL(blob);
                    window.open(url, "_blank", "noopener");
                  });

                  launchPluggy(true);
                })();
              </script>
            </body>
            </html>
            """.replace("__PLUGGY_TOKEN_JSON__", tok_json)
            components.html(html_widget, height=175)
            if st.button("✖️ Fechar Conector de Bancos", use_container_width=True, key="pluggy_btn_close_conn"):
                st.session_state["_pluggy_widget_ativo"] = False
                st.rerun()

    if disparar_sync or st.session_state.get("_pluggy_preview_investimentos"):
        if disparar_sync and not todos_item_ids:
            st.warning(
                "Nenhum **Item ID** encontrado para consultar. Conecte via **Conectar Novo Banco / Corretora** (escolhendo **MeuPluggy**) "
                "ou cole o **Item ID** em **Gerenciar Item IDs manualmente** acima."
            )
            return

        with st.spinner("Buscando investimentos no Open Finance..."):
            if disparar_sync:
                nomes_por_item = {
                    str(it.get("id") or "").lower(): str((it.get("connector") or {}).get("name") or "")
                    for it in items_pluggy
                    if it.get("id")
                }
                raw_invs, errs_inv = _pluggy_listar_investimentos(api_key, todos_item_ids, nomes_por_item)
                st.session_state["_pluggy_preview_investimentos"] = raw_invs
                st.session_state["_pluggy_preview_erros"] = errs_inv
            else:
                raw_invs = st.session_state.get("_pluggy_preview_investimentos", [])
                errs_inv = st.session_state.get("_pluggy_preview_erros", [])

        for err_v in errs_inv:
            st.error(err_v)

        if not raw_invs:
            st.warning(
                "Nenhum investimento retornado pela Pluggy para os Item IDs informados. "
                "Confirme no Meu Pluggy / banco que o consentimento de **Investimentos** foi autorizado e que o status da conexão está **UPDATED**."
            )
        else:
            set_acoes_b3 = set(tickers_acoes)
            novos_itens, novos_proventos_of = _converter_investimentos_pluggy(raw_invs, set_acoes_b3)
            if not novos_itens and not novos_proventos_of:
                st.warning(
                    f"A Pluggy retornou {len(raw_invs)} registro(s), mas nenhum com saldo ativo de Renda Fixa ou ticker da B3 reconhecido."
                )
            else:
                n_rv = sum(1 for x in novos_itens if not _eh_renda_fixa(x.get("tipo_ativo", "")))
                n_rf = sum(1 for x in novos_itens if _eh_renda_fixa(x.get("tipo_ativo", "")))
                msg_prov_of = f" · 💰 {len(novos_proventos_of)} Provento(s) do histórico" if novos_proventos_of else ""

                st.markdown(f"##### 📋 {len(novos_itens)} Lançamento(s) Encontrado(s) — {n_rv} Renda Variável · {n_rf} Renda Fixa{msg_prov_of}")
                df_prev = pd.DataFrame([
                    {
                        "Data": x["data"],
                        "Op": "Compra/Aplic." if x.get("tipo", "C") == "C" else "Venda",
                        "Ativo": x["ticker"],
                        "Tipo": x["tipo_ativo"],
                        "Instituição": x.get("instituicao") or "—",
                        "Valor/Qtd": f"{x['qtd']:,.2f}",
                        "Preço": f"R$ {x['preco']:,.2f}" if not _eh_renda_fixa(x.get("tipo_ativo", "")) else "—",
                        "Saldo Ref": f"R$ {x['valor_atual_ref']:,.2f}" if x.get("valor_atual_ref") else "—",
                    }
                    for x in novos_itens
                ])
                st.dataframe(df_prev, use_container_width=True, height=210)

                modo_mescla = st.radio(
                    "Como deseja atualizar sua carteira:",
                    [
                        "Adicionar / Atualizar apenas Renda Fixa (CDBs) — preserva Preço Médio histórico das ações da B3",
                        "Mesclar tudo com a carteira atual (evitando duplicatas exatas)",
                        "Substituir todos os lançamentos da carteira",
                    ],
                    index=0,
                    key="pluggy_modo_mescla",
                )

                if st.button("✅ Confirmar e Salvar na Minha Carteira", type="primary", use_container_width=True, key="pluggy_btn_confirm_save"):
                    cart_atual = list(st.session_state.get("lancamentos", []))
                    if modo_mescla.startswith("Adicionar / Atualizar apenas Renda Fixa"):
                        cart_rv = [x for x in cart_atual if not _eh_renda_fixa(x.get("tipo_ativo", ""))]
                        itens_rf = [x for x in novos_itens if _eh_renda_fixa(x.get("tipo_ativo", ""))]
                        cart_rf_ant = [x for x in cart_atual if _eh_renda_fixa(x.get("tipo_ativo", ""))]
                        rf_mesclado, _, _ = _mesclar_lancamentos(cart_rf_ant, itens_rf)
                        st.session_state["lancamentos"] = cart_rv + rf_mesclado
                    elif modo_mescla.startswith("Mesclar tudo"):
                        st.session_state["lancamentos"], _, _ = _mesclar_lancamentos(cart_atual, novos_itens)
                        atuais_p = list(st.session_state.get("proventos_open_finance", []))
                        vistos_p = {(str(p.get("ticker") or ""), str(p.get("data") or ""), round(float(p.get("valor") or 0.0), 2)) for p in atuais_p}
                        for p_nv in novos_proventos_of:
                            ch_p = (p_nv["ticker"], p_nv["data"], round(p_nv["valor"], 2))
                            if ch_p not in vistos_p:
                                atuais_p.append(p_nv)
                                vistos_p.add(ch_p)
                        st.session_state["proventos_open_finance"] = atuais_p
                    else:
                        st.session_state["lancamentos"] = novos_itens
                        st.session_state["proventos_open_finance"] = novos_proventos_of

                    salvar_dados_usuario_nuvem()
                    st.session_state.pop("_pluggy_preview_investimentos", None)
                    st.session_state.pop("_pluggy_preview_erros", None)
                    st.success("Carteira atualizada com sucesso via Open Finance!")
                    st.rerun()

    st.markdown("---")
    c_m_fechar, c_m_reset = st.columns([2.0, 1.0])
    with c_m_fechar:
        if st.button("Fechar", use_container_width=True, key="pluggy_btn_fechar_modal"):
            st.session_state.pop("_pluggy_preview_investimentos", None)
            st.session_state.pop("_pluggy_preview_erros", None)
            st.rerun()
    with c_m_reset:
        if st.button("Trocar Chaves da Pluggy", use_container_width=True, key="pluggy_btn_reset_creds"):
            st.session_state["pluggy_client_id"] = ""
            st.session_state["pluggy_client_secret"] = ""
            st.session_state.pop("_pluggy_preview_investimentos", None)
            st.session_state.pop("_pluggy_preview_erros", None)
            st.rerun()


# --- ESTADO INICIAL & SESSÃO ---
if "lancamentos" not in st.session_state:
    st.session_state["lancamentos"] = []
if "proventos_open_finance" not in st.session_state:
    st.session_state["proventos_open_finance"] = []
if "favoritos" not in st.session_state:
    st.session_state["favoritos"] = []
if "comp_selecionados" not in st.session_state:
    st.session_state["comp_selecionados"] = []
if "raiox_visivel" not in st.session_state:
    st.session_state["raiox_visivel"] = False
if "rankear_tickers" not in st.session_state:
    st.session_state["rankear_tickers"] = set()
if "rankear_sem_news_tickers" not in st.session_state:
    st.session_state["rankear_sem_news_tickers"] = set()

try:
    if getattr(st.user, "is_logged_in", False) and getattr(st.user, "email", None):
        em_sso = st.user.email.lower()
        st.session_state["usuario_email"] = em_sso
        st.session_state["metodo_auth"] = "sso"
        if st.session_state.get("nuvem_carregada_para") != em_sso:
            carregar_dados_usuario_nuvem(em_sso)
except Exception:
    pass

usuario_atual = st.session_state.get("usuario_email")


# --- INTERFACE PRINCIPAL ---
try:
    with st.spinner("Carregando todos os ativos da B3..."):
        todos_ativos = carregar_todos_ativos_b3()
        setores_dict = carregar_setores_fundamentus()
except Exception as exc:
    st.error(f"Erro ao conectar com o Fundamentus: {exc}")
    st.stop()

slot_topo_abas = st.container()
st.markdown(
    "<style>"
    "html,body,[data-testid='stApp'],[data-testid='stAppViewContainer']{"
    "overflow:hidden!important;height:100%!important;max-height:100vh!important;max-height:100dvh!important;}"
    "[data-testid='stMain'],section.main{"
    "overflow-y:auto!important;overflow-x:hidden!important;height:100%!important;max-height:100%!important;"
    "min-height:0!important;overflow-anchor:none!important;overscroll-behavior-y:contain;}"
    "[data-testid='stMainBlockContainer']{"
    "overflow:visible!important;height:auto!important;max-height:none!important;}"
    "div[data-testid='stExpander']{margin-bottom:10px;border-radius:8px;}"
    "div[data-testid='stElementContainer']:has(.rk-filtros-host),"
    "div.element-container:has(.rk-filtros-host){display:none!important;margin:0!important;padding:0!important;height:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host){align-items:flex-end!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stColumn']{margin-bottom:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stCheckbox']{min-height:40px!important;display:flex!important;align-items:center!important;margin-bottom:0!important;padding-bottom:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stCheckbox'] label{min-height:40px!important;display:flex!important;align-items:center!important;margin-bottom:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stMultiSelect'],"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stNumberInput']{margin-bottom:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stMultiSelect'] [data-baseweb='select']>div,"
    "div[data-testid='stHorizontalBlock']:has(.rk-filtros-host) [data-testid='stNumberInput'] div[data-baseweb='input']{min-height:40px!important;}"
    "details.rk-asset-card{border:1px solid rgba(148,163,184,0.34);border-radius:14px;padding:14px;margin:8px 0 16px 0;background:rgba(255,255,255,0.018);box-shadow:0 4px 18px rgba(0,0,0,0.24);box-sizing:border-box;width:100%;}"
    "details.rk-asset-card>summary.rk-asset-summary{list-style:none;cursor:pointer;outline:none;user-select:none;}"
    "details.rk-asset-card>summary.rk-asset-summary::-webkit-details-marker{display:none;}"
    "details.rk-asset-card>summary.rk-asset-summary::marker{display:none;content:'';}"
    "details.rk-asset-card>summary.rk-asset-summary:hover>div{filter:brightness(1.07);}"
    "details.rk-asset-card .rk-chev{transition:transform 0.18s ease;display:inline-block;}"
    "details.rk-asset-card:not([open]) .rk-chev{transform:rotate(-90deg);}"
    "div[data-testid='stElementContainer']:has(.topo-abas-anchor),"
    "div.element-container:has(.topo-abas-anchor){display:none!important;margin:0!important;padding:0!important;height:0!important;}"
    "[data-testid='stVerticalBlock']:has(.topo-abas-anchor),"
    "[data-testid='stLayoutWrapper']:has(.topo-abas-anchor),"
    "[data-testid='stVerticalBlockBorderWrapper']:has(.topo-abas-anchor),"
    "div[data-testid='stElementContainer']:has(> [data-testid='stTabs']:not([role='tabpanel'] *)),"
    "[data-testid='stTabs']:not([role='tabpanel'] *),"
    "[data-testid='stTabs']:not([role='tabpanel'] *) > [data-baseweb='tabs']{"
    "overflow:visible!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *){"
    "gap:10px!important;padding:6px 4px 10px 4px!important;border-bottom:none!important;"
    "box-shadow:none!important;overflow:visible!important;flex-wrap:wrap!important;align-items:center!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [data-baseweb='tab-border']:not([role='tabpanel'] *),"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [data-baseweb='tab-highlight']:not([role='tabpanel'] *){"
    "display:none!important;height:0!important;opacity:0!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab']{"
    "background:linear-gradient(180deg, rgba(255,255,255,0.03) 0%, rgba(255,255,255,0.01) 100%)!important;"
    "background-color:#101218!important;border:1px solid rgba(255,255,255,0.16)!important;"
    "border-radius:11px!important;padding:10px 18px!important;height:auto!important;min-height:44px!important;"
    "color:#f8fafc!important;box-shadow:none!important;outline:none!important;transition:all 0.16s ease!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab']:hover{"
    "background:linear-gradient(180deg, rgba(255,255,255,0.07) 0%, rgba(255,255,255,0.025) 100%)!important;"
    "border-color:rgba(148,163,184,0.42)!important;color:#ffffff!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab'][aria-selected='true']{"
    "background:linear-gradient(180deg, rgba(29,78,216,0.28) 0%, rgba(8,16,34,0.96) 100%)!important;"
    "border:1px solid rgba(59,130,246,0.88)!important;color:#ffffff!important;"
    "box-shadow:0 0 18px rgba(37,99,235,0.32), inset 0 -3px 0 0 #0ea5e9!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab'] p{"
    "margin:0!important;font-size:14.5px!important;font-weight:500!important;color:#f8fafc!important;"
    "display:inline-flex!important;align-items:center!important;gap:8px!important;line-height:1.25!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab'][aria-selected='true'] p{"
    "font-weight:600!important;color:#ffffff!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab']:nth-child(1) p > span{"
    "background:rgba(29,78,216,0.28)!important;background-color:rgba(29,78,216,0.28)!important;"
    "border:1px solid rgba(59,130,246,0.55)!important;color:#eff6ff!important;"
    "border-radius:7px!important;padding:2px 8px!important;font-size:12px!important;font-weight:600!important;line-height:1.25!important;}"
    "[data-testid='stTabs']:not([role='tabpanel'] *) [role='tablist']:not([role='tabpanel'] *) [role='tab']:nth-child(3) p > span{"
    "background:rgba(185,28,28,0.85)!important;background-color:rgba(185,28,28,0.85)!important;"
    "border:1px solid rgba(248,113,113,0.42)!important;color:#ffffff!important;"
    "border-radius:7px!important;padding:2px 8px!important;font-size:12px!important;font-weight:600!important;line-height:1.25!important;}"
    "</style>",
    unsafe_allow_html=True,
)

tickers_b3 = sorted([a["ticker"] for a in todos_ativos])

# --- BARRA LATERAL ---
with st.sidebar:
    st.markdown(
        "<style>"
        "section[data-testid='stSidebar'][aria-expanded='true']{min-width:296px!important;}"
        "section[data-testid='stSidebar'],section[data-testid='stSidebar']>div:first-child,"
        "section[data-testid='stSidebar'] [data-testid='stSidebarContent']{"
        "background:#111113!important;border-right:1px solid rgba(255,255,255,0.07)!important;color:#e4e4e7!important;}"
        "section[data-testid='stSidebar'] [data-testid='stSidebarHeader']{"
        "padding:0.45rem 0.75rem 0.05rem 0.75rem!important;min-height:0!important;height:auto!important;margin-bottom:0!important;}"
        "section[data-testid='stSidebar'] [data-testid='stSidebarUserContent']{"
        "padding:0.15rem 0.6rem 1.25rem 0.6rem!important;}"
        "section[data-testid='stSidebar'] [data-testid='stVerticalBlock']{"
        "gap:0.55rem!important;}"
        "section[data-testid='stSidebar'] [data-stale='true']{display:none!important;}"
        "section[data-testid='stSidebar'] [data-testid='stVerticalBlockBorderWrapper']{"
        "background:#18181b!important;border:1px solid rgba(255,255,255,0.09)!important;"
        "border-radius:12px!important;padding:11px 12px!important;box-shadow:0 2px 10px rgba(0,0,0,0.22)!important;}"
        "section[data-testid='stSidebar'] [data-testid='stButton'] button[kind='primary']{"
        "background:#27272a!important;border:1px solid rgba(255,255,255,0.15)!important;color:#f4f4f5!important;"
        "border-radius:10px!important;font-weight:600!important;min-height:38px!important;"
        "box-shadow:0 1px 4px rgba(0,0,0,0.28)!important;transition:all 0.15s ease!important;}"
        "section[data-testid='stSidebar'] [data-testid='stButton'] button[kind='primary']:hover{"
        "background:#323238!important;border-color:rgba(255,255,255,0.28)!important;color:#ffffff!important;}"
        "section[data-testid='stSidebar'] [data-testid='stButton'] button[kind='secondary']{"
        "background:rgba(255,255,255,0.03)!important;border:1px solid rgba(255,255,255,0.10)!important;color:#d4d4d8!important;"
        "border-radius:10px!important;font-weight:500!important;min-height:36px!important;transition:all 0.15s ease!important;}"
        "section[data-testid='stSidebar'] [data-testid='stButton'] button[kind='secondary']:hover{"
        "background:#242429!important;border-color:rgba(255,255,255,0.22)!important;color:#ffffff!important;}"
        "section[data-testid='stSidebar'] div[data-baseweb='select']>div,"
        "section[data-testid='stSidebar'] div[data-baseweb='input']>div{"
        "background-color:#111114!important;border:1px solid rgba(255,255,255,0.11)!important;"
        "border-radius:8px!important;color:#e4e4e7!important;}"
        "section[data-testid='stSidebar'] div[data-baseweb='select']>div:hover,"
        "section[data-testid='stSidebar'] div[data-baseweb='input']>div:hover{"
        "border-color:rgba(255,255,255,0.22)!important;}"
        "section[data-testid='stSidebar'] div[data-baseweb='select']>div:focus-within,"
        "section[data-testid='stSidebar'] div[data-baseweb='input']>div:focus-within{"
        "border-color:rgba(255,255,255,0.34)!important;box-shadow:none!important;}"
        "section[data-testid='stSidebar'] [data-baseweb='tag'],"
        "section[data-testid='stSidebar'] [data-testid='stMultiSelect'] [data-baseweb='tag'],"
        "section[data-testid='stSidebar'] div[data-baseweb='select'] [data-baseweb='tag']{"
        "background:#27272a!important;background-color:#27272a!important;"
        "border:1px solid rgba(255,255,255,0.16)!important;"
        "color:#f4f4f5!important;border-radius:6px!important;}"
        "section[data-testid='stSidebar'] [data-baseweb='tag'] span{"
        "color:#f4f4f5!important;}"
        "section[data-testid='stSidebar'] [data-baseweb='tag'] svg{"
        "color:#a1a1aa!important;fill:#a1a1aa!important;}"
        "section[data-testid='stSidebar'] [data-baseweb='tag'] svg:hover{"
        "color:#ffffff!important;fill:#ffffff!important;}"
        "section[data-testid='stSidebar'] label p{"
        "color:#a1a1aa!important;font-size:12.5px!important;font-weight:500!important;}"
        ".sb-sec-label{font-size:10px;font-weight:700;letter-spacing:0.09em;text-transform:uppercase;"
        "color:#71717a;margin-bottom:6px;}"
        ".sb-card-head{display:flex;align-items:center;gap:8px;margin-bottom:4px;}"
        ".sb-card-title{font-size:14.5px;font-weight:700;color:#f4f4f5;line-height:1.2;}"
        ".sb-card-sub{font-size:12px;color:#a1a1aa;line-height:1.38;margin-bottom:8px;}"
        "</style>"
        "<div style='display:flex;align-items:center;gap:10px;"
        "padding:0 2px 10px 2px;margin-bottom:4px;border-bottom:1px solid rgba(255,255,255,0.07);'>"
        "<div style='width:34px;height:34px;border-radius:10px;background:#27272a;"
        "border:1px solid rgba(255,255,255,0.14);display:flex;align-items:center;justify-content:center;flex-shrink:0;'>"
        "<svg width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='#f4f4f5' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
        "<path d='M3 3v18h18'/><path d='m19 9-5 5-4-4-3 3'/></svg>"
        "</div>"
        "<div>"
        "<div style='font-size:15px;font-weight:700;color:#f4f4f5;letter-spacing:0.02em;line-height:1.15;'>PAINEL B3</div>"
        "<div style='font-size:11.5px;color:#71717a;line-height:1.2;margin-top:1px;'>Valuation &amp; Análise</div>"
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    with st.container(border=True):
        st.markdown(
            "<div class='sb-sec-label'>Conta</div>"
            "<div class='sb-card-head'>"
            "<svg width='15' height='15' viewBox='0 0 24 24' fill='none' stroke='#a1a1aa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2'/><circle cx='12' cy='7' r='4'/></svg>"
            "<span class='sb-card-title'>Sua Conta</span>"
            "</div>",
            unsafe_allow_html=True,
        )
        if usuario_atual:
            st.markdown(
                "<div style='background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.09);"
                "border-radius:9px;padding:8px 10px;margin:4px 0 8px 0;display:flex;align-items:center;gap:8px;'>"
                "<span style='width:8px;height:8px;border-radius:50%;background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,0.16);flex-shrink:0;'></span>"
                "<div style='min-width:0;'>"
                "<div style='font-size:11px;color:#71717a;line-height:1.15;'>Logado</div>"
                f"<div style='font-size:12.5px;font-weight:600;color:#f4f4f5;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;' title='{html.escape(usuario_atual)}'>{html.escape(usuario_atual)}</div>"
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )
            if st.button("🚪 Sair da Conta", use_container_width=True):
                metodo = st.session_state.get("metodo_auth")
                for k in ("usuario_email", "metodo_auth", "nuvem_carregada_para"):
                    st.session_state.pop(k, None)
                st.session_state["favoritos"] = []
                st.session_state["ms_favs"] = []
                st.session_state["lancamentos"] = []
                st.session_state["proventos_open_finance"] = []
                if metodo == "sso":
                    st.logout()
                st.rerun()
        else:
            render_tela_login(key_prefix="sidebar_login", compacto=True)

    with st.container(border=True):
        st.markdown(
            "<div class='sb-sec-label'>Explorar</div>"
            "<div class='sb-card-head'>"
            "<svg width='15' height='15' viewBox='0 0 24 24' fill='none' stroke='#a1a1aa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<polygon points='22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3'/></svg>"
            "<span class='sb-card-title'>Filtros da Bolsa</span>"
            "</div>"
            "<div class='sb-card-sub'>Combine quantos filtros desejar ao mesmo tempo.</div>",
            unsafe_allow_html=True,
        )

        opcoes_listas = [
            "🌟 BESST (Bancos, Energia, Saneamento, Seguros e Telecom)",
            "⭐ Apenas Meus Favoritos",
            "💼 Apenas Minha Carteira",
        ]
        opcoes_setores_exibir = sorted(
            [SETOR_ALIAS.get(s, s) for s in setores_dict.keys()],
            key=_norm_txt,
        )

        setor_url = st.query_params.get("setor", "")
        listas_url = st.query_params.get_all("listas")
        if not listas_url and setor_url in opcoes_listas:
            listas_url = [setor_url]
        default_listas = [x for x in listas_url if x in opcoes_listas]

        setores_url = st.query_params.get_all("setores")
        if not setores_url and SETOR_ALIAS.get(setor_url, setor_url) in opcoes_setores_exibir:
            setores_url = [SETOR_ALIAS.get(setor_url, setor_url)]
        default_setores = [
            SETOR_ALIAS.get(x, x) for x in setores_url if SETOR_ALIAS.get(x, x) in opcoes_setores_exibir
        ]

        if "sb_filtro_listas" not in st.session_state:
            st.session_state["sb_filtro_listas"] = default_listas
        if "sb_filtro_setores" not in st.session_state:
            st.session_state["sb_filtro_setores"] = default_setores

        filtro_listas = st.multiselect(
            "Listas rápidas:",
            options=opcoes_listas,
            key="sb_filtro_listas",
            placeholder="Todas (ou escolha 1 ou mais)",
            help="Favoritos e Carteira filtram seus ativos (interseção entre si). BESST soma-se aos Setores específicos abaixo.",
        )
        filtro_setores = st.multiselect(
            "Setores específicos:",
            options=opcoes_setores_exibir,
            key="sb_filtro_setores",
            placeholder="Todos os setores",
            help="Soma-se ao BESST (se selecionado) e filtra em conjunto com Favoritos/Carteira.",
        )

        liq_min_opcoes = {
            "R$ 0 (mostrar literalmente todas)": 0,
            "R$ 100 mil/dia (recomendado)": 100_000,
            "R$ 1 milhão/dia (alta liquidez)": 1_000_000,
        }
        liq_keys = list(liq_min_opcoes.keys())
        liq_url = st.query_params.get("liq", liq_keys[1])
        idx_liq = liq_keys.index(liq_url) if liq_url in liq_keys else 1
        if "sb_liq_label" not in st.session_state or st.session_state["sb_liq_label"] not in liq_keys:
            st.session_state["sb_liq_label"] = liq_keys[idx_liq]
        liq_label = st.selectbox("Liquidez mínima (2 meses):", liq_keys, key="sb_liq_label")
        liq_min = liq_min_opcoes[liq_label]

        if "sb_busca_tickers" not in st.session_state:
            st.session_state["sb_busca_tickers"] = st.query_params.get("busca", "")
        busca_tickers = st.text_input(
            "Filtrar códigos na barra (opcional):",
            key="sb_busca_tickers",
            placeholder="Ex: BBAS3, BBDC3, TAEE11",
        )

    with st.container(border=True):
        st.markdown(
            "<div class='sb-sec-label'>Lista</div>"
            "<div class='sb-card-head'>"
            "<svg width='15' height='15' viewBox='0 0 24 24' fill='none' stroke='#a1a1aa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<polygon points='12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2'/></svg>"
            "<span class='sb-card-title'>Ações Favoritas</span>"
            "</div>",
            unsafe_allow_html=True,
        )
        if not tickers_b3:
            st.caption("⚠️ Lista de ativos indisponível no momento; seus favoritos salvos foram preservados.")
        else:
            def _ao_colar_favs_bridge(tickers_validos: list[str]):
                raw_fp = st.session_state.get("favs_paste_bridge", "").strip()
                st.session_state["favs_paste_bridge"] = ""
                if not raw_fp:
                    return
                texto_siglas = raw_fp.rsplit("|", 1)[0] if "|" in raw_fp else raw_fp
                set_b3 = set(tickers_validos)
                encontrados: list[str] = []
                ignorados: list[str] = []
                vistos_f: set[str] = set()
                for raw_tok in re.split(r"[\s,;|\t\r\n/\\]+", texto_siglas.upper()):
                    tok = re.sub(r"^[^A-Z0-9.]+|[^A-Z0-9.]+$", "", raw_tok.strip())
                    tok = re.sub(r"\.SA$", "", tok)
                    tok = re.sub(r"^[^A-Z0-9]+|[^A-Z0-9]+$", "", tok)
                    if not tok or tok in vistos_f:
                        continue
                    vistos_f.add(tok)
                    if tok in set_b3:
                        encontrados.append(tok)
                    else:
                        ignorados.append(tok)

                if not encontrados:
                    st.session_state["_favs_paste_msg"] = (
                        "warning",
                        "Nenhuma sigla válida da B3 encontrada no texto colado.",
                    )
                    return

                nova_lista = list(dict.fromkeys(list(st.session_state.get("favoritos", [])) + encontrados))
                st.session_state["favoritos"] = nova_lista
                st.session_state["ms_favs"] = list(nova_lista)
                aviso_ig = f" | Não encontradas: {', '.join(ignorados)}" if ignorados else ""
                st.session_state["_favs_paste_msg"] = (
                    "success",
                    f"{len(encontrados)} sigla(s) adicionada(s): {', '.join(encontrados)}{aviso_ig}",
                )
                salvar_dados_usuario_nuvem()

            opcoes_favs = sorted(set(tickers_b3) | set(st.session_state["favoritos"]))
            if "ms_favs" not in st.session_state:
                st.session_state["ms_favs"] = list(st.session_state["favoritos"])
            favs_sel = st.multiselect(
                "Selecione suas favoritas:",
                options=opcoes_favs,
                key="ms_favs",
                help="Você pode digitar ou colar várias siglas de uma vez (uma por linha, vírgula ou espaço) direto aqui.",
            )
            if favs_sel != st.session_state["favoritos"]:
                st.session_state["favoritos"] = favs_sel
                salvar_dados_usuario_nuvem()
                st.rerun()

            msg_favs = st.session_state.pop("_favs_paste_msg", None)
            if msg_favs:
                tp_msg, txt_msg = msg_favs
                if tp_msg == "success":
                    st.success(txt_msg)
                else:
                    st.warning(txt_msg)

    if st.button("🔄 Atualizar Dados", type="primary", use_container_width=True):
        prev_job_upd = st.session_state.pop("_bg_job", None)
        if prev_job_upd is not None:
            prev_job_upd.stop()
        try:
            _carregar_todos_ativos_b3_cached.clear()
        except Exception:
            pass
        try:
            buscar_ret_ibov_30d.clear()
        except Exception:
            pass
        try:
            buscar_dados_ibov_google.clear()
        except Exception:
            pass
        tks_atu_filt = list(st.session_state.get("_tab1_exibir_tickers") or [])
        if tks_atu_filt:
            for c_mem in (_CACHE_YF, _CACHE_YF_LEVE, _CACHE_I10, _CACHE_FUND_DET, _CACHE_DIVS_AT, _CACHE_DIVS_CART):
                c_mem.delete_keys(tks_atu_filt)
            for c_p in (_CACHE_OHLCV, _CACHE_I10_CHART):
                c_p.clear()
        else:
            for c_mem in (_CACHE_YF, _CACHE_YF_LEVE, _CACHE_I10, _CACHE_FUND_DET, _CACHE_OHLCV, _CACHE_I10_CHART, _CACHE_DIVS_AT, _CACHE_DIVS_CART):
                c_mem.clear()
        if st.session_state.get("_cob_setor_baixa"):
            _ESTADO["setores"]["proxima_tentativa"] = 0.0
        st.session_state["rankear_tickers"] = set()
        st.session_state["rankear_sem_news_tickers"] = set()
        st.session_state["bg_estado"] = "running"
        st.session_state.pop("bg_paused_sig", None)
        st.session_state.pop("_bg_applied_job_id", None)
        st.session_state["bg_aviso_parado_oculto"] = False
        st.session_state.pop("news_aviso_recente", None)
        for _k_rst in (
            "lote_pausado", "lote_parado", "lote_aviso_parado_oculto",
            "leve_pausado", "leve_parado", "leve_aviso_parado_oculto",
            "news_pausado", "news_parado", "news_aviso_parado_oculto",
        ):
            st.session_state[_k_rst] = False
        gc.collect()
        st.rerun()

    slot_copiar_ia = st.empty()

    with st.container(border=True):
        st.markdown(
            "<div class='sb-sec-label'>Recursos</div>"
            "<div class='sb-card-head'>"
            "<svg width='15' height='15' viewBox='0 0 24 24' fill='none' stroke='#a1a1aa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z'/><path d='M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z'/></svg>"
            "<span class='sb-card-title'>Dicionário de Termos</span>"
            "</div>"
            "<div class='sb-card-sub'>Consulte o significado das siglas e indicadores.</div>",
            unsafe_allow_html=True,
        )
        if st.button("📖 Dicionário de Termos", key="btn_dic_sidebar", type="primary", use_container_width=True):
            modal_dicionario()

    if tickers_b3:
        st.text_input(
            "favs_paste_bridge_input",
            key="favs_paste_bridge",
            label_visibility="collapsed",
            on_change=_ao_colar_favs_bridge,
            args=(tickers_b3,),
        )

        st.markdown(
            "<style>"
            "div[data-testid='stElementContainer']:has(input[aria-label='favs_paste_bridge_input']),"
            "div.element-container:has(input[aria-label='favs_paste_bridge_input']),"
            "div[data-testid='stElementContainer']:has(iframe[height='0']),"
            "div.element-container:has(iframe[height='0']){"
            "position:fixed!important;left:-9999px!important;top:0!important;"
            "width:1px!important;height:1px!important;opacity:0!important;"
            "pointer-events:none!important;overflow:hidden!important;margin:0!important;padding:0!important;}"
            "</style>",
            unsafe_allow_html=True,
        )

        _usa_st_html_fav = hasattr(st, "html") and "unsafe_allow_javascript" in inspect.signature(st.html).parameters
        _js_favs_paste = """
        <script>
        (function() {
            const pWin = __USE_PARENT__ ? window.parent : window;
            const pDoc = pWin.document;

            if (pWin.__favsPasteHandlerAttached) return;
            pWin.__favsPasteHandlerAttached = true;

            pDoc.addEventListener("paste", function(e) {
                const ms = e.target && e.target.closest ? e.target.closest('div[data-testid="stMultiSelect"]') : null;
                if (!ms) return;
                const lbl = ms.querySelector('[data-testid="stWidgetLabel"], label');
                const lblTxt = lbl ? (lbl.innerText || lbl.textContent || "") : "";
                if (lblTxt.indexOf("Selecione suas favoritas") === -1) return;

                const cd = e.clipboardData || pWin.clipboardData;
                const pasted = cd ? (cd.getData("text") || "") : "";
                if (!pasted) return;

                const tokens = pasted.toUpperCase().replace(/\\.SA\\b/g, "").split(/[\\s,;|\\t\\r\\n/\\\\]+/).filter(Boolean);
                const multiOuSep = tokens.length >= 2 || (tokens.length === 1 && /[,;\\r\\n]|\\.SA\\b/i.test(pasted));
                if (!multiOuSep) return;

                e.preventDefault();
                e.stopPropagation();

                if (e.target && e.target.blur) {
                    try { e.target.blur(); } catch (err) {}
                }

                const inp = pDoc.querySelector('input[aria-label="favs_paste_bridge_input"]');
                if (!inp) return;
                const payload = pasted.replace(/[\\r\\n\\t]+/g, " ").trim() + "|" + Date.now();
                const setter = Object.getOwnPropertyDescriptor(pWin.HTMLInputElement.prototype, "value").set;
                try { inp.focus({ preventScroll: true }); } catch (err) {}
                setter.call(inp, payload);
                inp.dispatchEvent(new Event("input", { bubbles: true }));
                inp.dispatchEvent(new Event("change", { bubbles: true }));
                setTimeout(function() {
                    const evInit = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
                    inp.dispatchEvent(new KeyboardEvent("keydown", evInit));
                    inp.dispatchEvent(new KeyboardEvent("keypress", evInit));
                    inp.dispatchEvent(new KeyboardEvent("keyup", evInit));
                    inp.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
                }, 50);
            }, true);
        })();
        </script>
        """.replace("__USE_PARENT__", "false" if _usa_st_html_fav else "true")

        if _usa_st_html_fav:
            st.html(_js_favs_paste, unsafe_allow_javascript=True)
        else:
            components.html(_js_favs_paste, height=0)

st.query_params["liq"] = liq_label
if filtro_listas:
    st.query_params["listas"] = filtro_listas
elif "listas" in st.query_params:
    del st.query_params["listas"]
if filtro_setores:
    st.query_params["setores"] = filtro_setores
elif "setores" in st.query_params:
    del st.query_params["setores"]
if busca_tickers.strip():
    st.query_params["busca"] = busca_tickers.strip()
elif "busca" in st.query_params:
    del st.query_params["busca"]

posicoes_carteira = consolidar_carteira_por_ativo(st.session_state["lancamentos"]) if usuario_atual else {}

mapa_setores_ativos: dict[str, str] = {}
try:
    mapa_setores_ativos.update(carregar_mapa_todos_setores())
except Exception:
    pass

completar_setores_por_empresa(mapa_setores_ativos, [a["ticker"] for a in todos_ativos])

ativos_filtrados = todos_ativos

if "⭐ Apenas Meus Favoritos" in filtro_listas:
    fav_set = set(st.session_state["favoritos"])
    ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in fav_set]
if "💼 Apenas Minha Carteira" in filtro_listas:
    ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in posicoes_carteira]

if busca_tickers.strip():
    lista_busca = {x.strip().upper().replace(".SA", "") for x in busca_tickers.split(",") if x.strip()}
    ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in lista_busca]

if liq_min > 0:
    ativos_filtrados = [a for a in ativos_filtrados if a["liq_2m"] >= liq_min]

setores_alvo: set[str] = set()
if "🌟 BESST (Bancos, Energia, Saneamento, Seguros e Telecom)" in filtro_listas:
    setores_alvo |= BESST_SETORES
if filtro_setores:
    setores_alvo |= {ALIAS_PARA_SETOR.get(s, s) for s in filtro_setores}

if setores_alvo:
    ids_alvo = tuple(sorted({setores_dict[s] for s in setores_alvo if s in setores_dict}))
    if ids_alvo:
        with st.spinner("Carregando setores selecionados..."):
            mapa_setores_ativos.update(carregar_tickers_por_setor(ids_alvo))

    if 0 < len(ativos_filtrados) <= 35:
        falt_setor = [a["ticker"] for a in ativos_filtrados if not mapa_setores_ativos.get(a["ticker"])]
        if falt_setor:
            def _fetch_setor_det(tk_s: str):
                det_s = buscar_detalhes_fundamentus(tk_s)
                return tk_s, " ".join((det_s.get("Setor") or "").split())

            with ThreadPoolExecutor(max_workers=4) as ex_s:
                for tk_s, st_nome in ex_s.map(_fetch_setor_det, falt_setor):
                    if st_nome:
                        mapa_setores_ativos[tk_s] = st_nome

    ativos_filtrados = [a for a in ativos_filtrados if mapa_setores_ativos.get(a["ticker"]) in setores_alvo]

ids_fin_seg = tuple(sorted({setores_dict[s] for s in ("Intermediários Financeiros", "Previdência e Seguros") if s in setores_dict}))
mapa_fin_seg = carregar_tickers_por_setor(ids_fin_seg) if ids_fin_seg else {}

yield_bazin_din = buscar_yield_exigido_bazin()
TRANSMISSORAS_B3 = {"TAEE11", "TAEE3", "TAEE4", "ISAE4", "ISAE3", "TRPL4", "TRPL3", "ALUP11", "ALUP3", "ALUP4"}

preliminares = []
scores_preliminares: dict[str, dict] = {}
for a in ativos_filtrados:
    setor_of_pre = mapa_setores_ativos.get(a["ticker"], "") or mapa_fin_seg.get(a["ticker"], "")
    trilha_pre = mapear_trilha(setor_of_pre, ticker=a["ticker"])
    roe_pre = a.get("roe")
    lpa_pre = a.get("lpa")
    vpa_pre = a.get("vpa")
    cot_pre = float(a.get("cotacao") or 0.0)
    pl_pre = (cot_pre / lpa_pre) if (cot_pre > 0 and lpa_pre is not None and lpa_pre > 0) else None
    pvp_pre = (cot_pre / vpa_pre) if (cot_pre > 0 and vpa_pre is not None and vpa_pre > 0) else None
    a_pre = {
        **a,
        "pl": pl_pre,
        "pvp": pvp_pre,
        "setor_nome": setor_of_pre,
        "setor_oficial": setor_of_pre,
        "trilha": trilha_pre,
        "eh_banco_seg": (trilha_pre == "FINANCEIRO") or (a["ticker"] in mapa_fin_seg),
        "eh_transmissora": a["ticker"] in TRANSMISSORAS_B3,
    }
    pt_bazin = a["dpa_12m"] / yield_bazin_din if a["dpa_12m"] > 0 else None
    graham = calcular_graham(lpa_pre, vpa_pre, roe_pre, trilha_pre == "COMMODITIES_CICLICAS")
    res_pre = calcular_score(a_pre, None, None, pt_bazin, graham)
    preliminares.append((res_pre["score_geral"], a))
    scores_preliminares[a["ticker"]] = res_pre
preliminares.sort(key=lambda x: x[0], reverse=True)

rankear_tickers = set(st.session_state.get("rankear_tickers", set()))
ativo_url = st.query_params.get("ativo", "").strip().upper()
raiox_tk_ativo = st.session_state.get("raiox_ativo_sel", "").strip().upper() if st.session_state.get("raiox_visivel") else ""

tks_cache_ler = list(dict.fromkeys(
    [item[1]["ticker"] for item in preliminares]
    + ([raiox_tk_ativo] if raiox_tk_ativo else [])
    + ([ativo_url] if ativo_url else [])
    + list(st.session_state.get("comp_selecionados", []))
    + [t_pk for t_pk, p_pk in posicoes_carteira.items() if not _eh_renda_fixa(p_pk.get("tipo_ativo", "")) and "-" not in t_pk]
))
def _ler_cache_lote(cache: _BoundedTTLCache, chaves: list[str]) -> dict:
    lidos = ((k, cache.get(k)) for k in chaves)
    return {k: v for k, v in lidos if v is not _CACHE_MISS}


def _reconciliar_roe(roe_i10, roe_fund, roe_yf, lpa, vpa):
    """Escolhe o ROE mais coerente com LPA/VPA quando as fontes divergem.
    Sem conflito, mantém a prioridade Investidor10 > Fundamentus > Yahoo."""
    cands = [float(v) for v in (roe_i10, roe_fund, roe_yf) if v is not None]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    if max(cands) - min(cands) <= 8.0 and (min(cands) > 0) == (max(cands) > 0):
        return cands[0]
    plausiveis = [v for v in cands if abs(v) <= 150.0]
    if plausiveis:
        cands = plausiveis
    if lpa is not None and float(lpa) != 0.0:
        mesmo_sinal = [v for v in cands if (v > 0) == (float(lpa) > 0)]
        if mesmo_sinal:
            cands = mesmo_sinal
    if lpa is not None and vpa is not None and float(lpa) > 0 and float(vpa) > 0:
        roe_calc = float(lpa) / float(vpa) * 100.0
        return min(cands, key=lambda v: abs(v - roe_calc))
    if (min(cands) > 0) != (max(cands) > 0):
        return min(cands)
    return cands[0]


dados_yf = _ler_cache_lote(_CACHE_YF, tks_cache_ler)
dados_i10 = _ler_cache_lote(_CACHE_I10, tks_cache_ler)
dados_news = _ler_sentimento_noticias_cache_lote(tuple(tks_cache_ler))

for tk_rx_dir in (raiox_tk_ativo, ativo_url):
    if tk_rx_dir:
        if tk_rx_dir not in dados_yf:
            dados_yf.update(buscar_yahoo_lote((tk_rx_dir,)))
        if tk_rx_dir not in dados_i10:
            dados_i10.update(buscar_investidor10_lote((tk_rx_dir,)))

ibov_ret_30d_global = buscar_ret_ibov_30d() if dados_yf else None
dados_yf_leve: dict[str, dict] = _ler_cache_lote(_CACHE_YF_LEVE, tks_cache_ler)

nomes_cvm_mapa = carregar_nomes_cvm_tickers()
tks_meta_alvo = [tk_m for tk_m in tks_cache_ler if tk_m in dados_yf or tk_m in dados_yf_leve or tk_m in (raiox_tk_ativo, ativo_url)]
falt_meta_fund = [
    tk_m for tk_m in tks_meta_alvo
    if not mapa_setores_ativos.get(tk_m) or (not nomes_cvm_mapa.get(tk_m) and (not dados_yf.get(tk_m, {}).get("nome") or dados_yf.get(tk_m, {}).get("nome") == tk_m))
]
mapa_nomes_fund_extra: dict[str, str] = {}
if 0 < len(falt_meta_fund) <= 40:
    def _fetch_meta_fund(tk_m: str):
        det_m = buscar_detalhes_fundamentus(tk_m)
        emp_m = formatar_nome_empresa_completo(det_m.get("Empresa", ""))
        set_m = " ".join((det_m.get("Setor") or "").split())
        return tk_m, emp_m, set_m

    with ThreadPoolExecutor(max_workers=6) as ex_m:
        for tk_m, emp_m, set_m in ex_m.map(_fetch_meta_fund, falt_meta_fund):
            if emp_m:
                mapa_nomes_fund_extra[tk_m] = emp_m
            if set_m and not mapa_setores_ativos.get(tk_m):
                mapa_setores_ativos[tk_m] = set_m
                _ESTADO["setores"]["por_ticker"][tk_m] = set_m
    if any(t in _ESTADO["setores"]["por_ticker"] for t in falt_meta_fund):
        _salvar_setores_disco()

_n_sem_setor = sum(
    1 for _, a_s in preliminares
    if not (mapa_setores_ativos.get(a_s["ticker"]) or mapa_fin_seg.get(a_s["ticker"]))
)
st.session_state["_cob_setor_baixa"] = _n_sem_setor > max(3, 0.1 * len(preliminares))
_aviso_cob_setor = (
    f"⚠️ {_n_sem_setor} de {len(preliminares)} ativos deste filtro estão sem setor identificado "
    "e serão pontuados na trilha geral. Clique em **🔄 Atualizar Dados** daqui a alguns minutos para tentar novamente."
) if (st.session_state["_cob_setor_baixa"] and not setores_em_carregamento()) else None

try:
    _mapa_tk_cnpj_div, _ = carregar_mapa_cvm_tickers()
except Exception:
    _mapa_tk_cnpj_div = {}

_best_div_por_emp: dict[str, tuple] = {}
for _a_d in todos_ativos:
    _td = _a_d["ticker"]
    _emp_d = _mapa_tk_cnpj_div.get(_td) or _td[:4]
    _yf_d = dados_yf.get(_td) or dados_yf_leve.get(_td, {})
    _i10_d = dados_i10.get(_td, {})
    _anos_d = int(_yf_d.get("anos_hist") or 0)
    _dy_d = float(_i10_d.get("dy_i10") or _a_d.get("dy_12m") or 0.0)
    _cot_d = float(_yf_d.get("cotacao_yf") or _i10_d.get("cotacao_i10") or _a_d.get("cotacao") or 0.0)
    _dpa6_d = _yf_d.get("dpa_med_6a")
    _rank_d = (1 if _anos_d >= 3 else 0, _anos_d, 1 if _dy_d > 0.0 else 0, float(_a_d.get("liq_2m") or 0.0))
    _cur_d = _best_div_por_emp.get(_emp_d)
    if _dy_d > 0.0 and _cot_d > 0.0 and (_cur_d is None or _rank_d > _cur_d[0]):
        _best_div_por_emp[_emp_d] = (_rank_d, _dy_d, _anos_d, _dpa6_d, _cot_d)


def montar_item_completo(a: dict) -> dict:
    t = a["ticker"]
    yf_info = dados_yf.get(t) or dados_yf_leve.get(t, {})
    news_info = dados_news.get(t, {})
    i10_info = dados_i10.get(t, {})
    cot = yf_info.get("cotacao_yf") or i10_info.get("cotacao_i10") or a.get("cotacao") or 0.0
    nome_yf = yf_info.get("nome")
    nome_cvm = nomes_cvm_mapa.get(t)
    nome_fd = mapa_nomes_fund_extra.get(t)
    if nome_cvm and (not nome_yf or nome_yf == t or len(nome_cvm) > len(nome_yf)):
        nome = nome_cvm
    elif nome_yf and nome_yf != t:
        nome = nome_yf
    elif nome_fd:
        nome = nome_fd
    elif nome_cvm:
        nome = nome_cvm
    else:
        nome = t

    cot_i10 = i10_info.get("cotacao_i10")
    split_suspeito = False
    _cot_f = float(a.get("cotacao") or 0.0)
    if cot > 0 and _cot_f > 0 and not (0.4 <= cot / _cot_f <= 2.5):
        split_suspeito = True
    if cot > 0 and cot_i10 and float(cot_i10) > 0 and not (0.4 <= cot / float(cot_i10) <= 2.5):
        split_suspeito = True
    pl_i10 = i10_info.get("pl_i10")
    pvp_i10 = i10_info.get("pvp_i10")
    lpa_i10 = i10_info.get("lpa_i10")
    vpa_i10 = i10_info.get("vpa_i10")
    roe_i10 = i10_info.get("roe_i10")
    dy_i10 = i10_info.get("dy_i10")
    # LPA/VPA do Investidor10 muito distantes do Fundamentus indicam dado quebrado (unidade/ações): descarta
    _lpa_f = a.get("lpa")
    if lpa_i10 is not None and _lpa_f not in (None, 0) and float(lpa_i10) * float(_lpa_f) > 0:
        _r_lpa = float(lpa_i10) / float(_lpa_f)
        if _r_lpa > 3.0 or _r_lpa < (1.0 / 3.0):
            lpa_i10 = None
    _vpa_f = a.get("vpa")
    if vpa_i10 is not None and _vpa_f not in (None, 0) and float(vpa_i10) * float(_vpa_f) > 0:
        _r_vpa = float(vpa_i10) / float(_vpa_f)
        if _r_vpa > 3.0 or _r_vpa < (1.0 / 3.0):
            vpa_i10 = None

    lpa = lpa_i10 if lpa_i10 is not None else (a.get("lpa") if a.get("lpa") is not None else yf_info.get("lpa_yf"))
    vpa = vpa_i10 if vpa_i10 is not None else (a.get("vpa") if a.get("vpa") is not None else yf_info.get("vpa_yf"))
    roe_yf_val = yf_info.get("roe_yf")
    roe = _reconciliar_roe(roe_i10, a.get("roe"), roe_yf_val, lpa, vpa)
    # Guarda contra duplo negativo (-Lucro / -PL > 0) e ROE explosivo com patrimônio mínimo
    if (vpa is not None and float(vpa) <= 0.0) or (lpa is not None and float(lpa) <= 0.0):
        if roe is not None and float(roe) > 0.0:
            roe = None
    if roe is not None and abs(float(roe)) > 150.0:
        if (
            roe_yf_val is not None
            and abs(float(roe_yf_val)) <= 150.0
            and ((float(roe) < 0.0 and float(roe_yf_val) < 0.0) or (float(roe) > 0.0 and float(roe_yf_val) > 0.0))
        ):
            roe = float(roe_yf_val)
        else:
            roe = max(-150.0, min(150.0, float(roe)))

    # Recálculo ao vivo: P/L = None se LPA <= 0; P/VP = None se VPA <= 0
    if lpa is not None:
        pl = (cot / float(lpa)) if (cot > 0 and float(lpa) > 0.0) else None
    elif pl_i10 is not None and float(pl_i10) > 0 and cot > 0 and cot_i10 and cot_i10 > 0:
        pl = pl_i10 * (cot / cot_i10)
    else:
        pl = a.get("pl") if (a.get("pl") is not None and float(a.get("pl")) > 0) else None

    if vpa is not None:
        pvp = (cot / float(vpa)) if (cot > 0 and float(vpa) > 0.0) else None
    elif pvp_i10 is not None and float(pvp_i10) > 0 and cot > 0 and cot_i10 and cot_i10 > 0:
        pvp = pvp_i10 * (cot / cot_i10)
    else:
        pvp = a.get("pvp") if (a.get("pvp") is not None and float(a.get("pvp")) > 0) else None

    if split_suspeito:
        pl = None
        pvp = None

    dy_fund = float(a.get("dy_12m") or 0.0)
    dpa_confiavel = (cot * (dy_fund / 100.0)) if (cot > 0 and dy_fund > 0) else 0.0

    if dy_i10 is not None and dy_i10 > 0 and cot > 0 and cot_i10 and cot_i10 > 0:
        dpa_12m = float(cot_i10) * (float(dy_i10) / 100.0)
        dy_12m = (dpa_12m / cot) * 100.0
        # Fontes divergentes: prefere o Fundamentus quando o Investidor10 mostra DY muito maior (evento extraordinário ou dado distorcido)
        if dy_fund > 0.0 and dy_12m > dy_fund * 1.40:
            dpa_12m = dpa_confiavel
            dy_12m = dy_fund
    else:
        dpa_12m_yf = yf_info.get("dpa_12m_yf")
        if dpa_12m_yf is not None and cot > 0:
            dy_yf_12m = (float(dpa_12m_yf) / cot) * 100.0
            if dy_fund > 0:
                dpa_12m = dpa_confiavel if (abs(dy_yf_12m - dy_fund) / dy_fund > 0.40) else float(dpa_12m_yf)
            else:
                dpa_12m = 0.0 if dy_yf_12m > 1.0 else float(dpa_12m_yf)
        else:
            dpa_12m = dpa_confiavel if dpa_confiavel > 0 else float(a.get("dpa_12m") or 0.0)
        dy_12m = (dpa_12m / cot) * 100.0 if (dpa_12m and cot > 0) else dy_fund

    dpa_med_6a = yf_info.get("dpa_med_6a")
    anos_hist = yf_info.get("anos_hist", 0)
    # Herança de proventos para classes recém-listadas da mesma empresa (ex.: CYRE4 <- CYRE3)
    emp_div_k = _mapa_tk_cnpj_div.get(t) or t[:4]
    ref_div_emp = _best_div_por_emp.get(emp_div_k)
    if anos_hist == 0 and dy_12m == 0.0 and ref_div_emp is not None and cot > 0.0:
        _, ref_dy, ref_anos, ref_dpa6, ref_cot = ref_div_emp
        if ref_anos >= 3 and ref_dy > 0.0 and ref_cot > 0.0:
            dy_12m = ref_dy
            dpa_12m = cot * (dy_12m / 100.0)
            anos_hist = ref_anos
            if ref_dpa6 and float(ref_dpa6) > 0.0:
                dpa_med_6a = float(ref_dpa6) * (cot / ref_cot)

    dpa_base = min(float(dpa_12m), float(dpa_med_6a) * 1.25) if (dpa_12m and dpa_12m > 0 and dpa_med_6a and dpa_med_6a > 0) else float(dpa_12m or 0.0)
    # Dividendo sustentável não passa do lucro por ação (cíclicas ficam de fora: LPA pode estar deprimido no ciclo)
    if (
        lpa is not None and float(lpa) > 0.0 and dpa_base > float(lpa)
        and mapear_trilha(mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, ""), ticker=t) != "COMMODITIES_CICLICAS"
    ):
        dpa_base = float(lpa)

    dy_ref_proj = dy_12m if dy_12m > 0 else dy_fund
    dpa_ref_proj = dpa_12m if dpa_12m > 0 else dpa_confiavel
    dpa_proj_yf = yf_info.get("dpa_proj")
    if dpa_proj_yf is not None and cot > 0:
        dy_yf_proj = (float(dpa_proj_yf) / cot) * 100.0
        if dy_ref_proj > 0:
            dpa_proj = dpa_ref_proj if (abs(dy_yf_proj - dy_ref_proj) / dy_ref_proj > 0.40) else float(dpa_proj_yf)
        else:
            dpa_proj = 0.0 if (dpa_12m == 0.0 and dy_yf_proj > 1.0) else float(dpa_proj_yf)
    else:
        dpa_proj = dpa_ref_proj if dpa_ref_proj > 0 else None

    # Bazin Dinâmico (Yield exigido entre 6% e 7,5%)
    pt_med = (dpa_med_6a / yield_bazin_din) if (dpa_med_6a and dpa_med_6a > 0) else None
    pt_proj = (dpa_proj / yield_bazin_din) if (dpa_proj and dpa_proj > 0) else None
    pt_bazin = (dpa_base / yield_bazin_din) if dpa_base > 0 else None

    # Graham Modernizado (Ajustado pelo ROE, Ke = 14%)
    _trilha_g = mapear_trilha(mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, ""), ticker=t)
    graham = calcular_graham(lpa, vpa, roe, _trilha_g == "COMMODITIES_CICLICAS")

    setor_oficial_t = mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, "")
    setor_exib_t = SETOR_CURTO.get(setor_oficial_t, setor_oficial_t)
    trilha_t = mapear_trilha(setor_oficial_t, ticker=t)
    if t in mapa_fin_seg:
        trilha_t = "FINANCEIRO"
    eh_banco_seg = (trilha_t == "FINANCEIRO")
    eh_utilities = (trilha_t == "CONCESSOES_UTILITIES")
    eh_ciclica = (trilha_t == "COMMODITIES_CICLICAS")
    eh_transmissora = (t in TRANSMISSORAS_B3) or ("transmiss" in _norm_txt(setor_oficial_t))

    a_merged = dict(a)
    for k_base, k_i10 in (
        ("roic", "roic_i10"),
        ("marg_bruta", "marg_bruta_i10"),
        ("marg_liq", "marg_liq_i10"),
        ("marg_ebit", "marg_ebit_i10"),
        ("ev_ebitda", "ev_ebitda_i10"),
        ("ev_ebit", "ev_ebit_i10"),
        ("liq_corr", "liq_corr_i10"),
        ("div_brut_patrim", "div_brut_patrim_i10"),
        ("cresc_rec_5a", "cresc_rec_5a_i10"),
        ("cresc_lucro_5a", "cresc_lucro_5a_i10"),
        ("div_liq_ebitda", "div_liq_ebitda_i10"),
    ):
        if i10_info.get(k_i10) is not None:
            a_merged[k_base] = i10_info[k_i10]
    if a_merged.get("div_brut_patrim") is not None and float(a_merged["div_brut_patrim"]) < 0.0:
        a_merged["div_brut_patrim"] = 0.0 if (vpa is not None and float(vpa) > 0.0) else None

    if eh_banco_seg:
        for k_nd in ("roic", "marg_bruta", "marg_liq", "marg_ebit", "ev_ebitda", "ev_ebit", "liq_corr", "div_brut_patrim"):
            if a_merged.get(k_nd) in (0, 0.0):
                a_merged[k_nd] = None

    div_liq_ebitda = a_merged.get("div_liq_ebitda") if a_merged.get("div_liq_ebitda") is not None else yf_info.get("div_liq_ebitda_yf")
    div_liq_fco = yf_info.get("div_liq_fco_yf")
    cresc_lucro_5a = a_merged.get("cresc_lucro_5a") if a_merged.get("cresc_lucro_5a") is not None else yf_info.get("cresc_lucro_yf")
    marg_bruta = a_merged.get("marg_bruta") if a_merged.get("marg_bruta") is not None else yf_info.get("marg_bruta_yf")
    ev_eb_val = a_merged.get("ev_ebitda")
    div_liq_mkt_ratio = yf_info.get("div_liq_mktcap_ratio")

    # Método C: Múltiplo Justo Operacional Setorial
    pt_mult_justo = None
    if eh_banco_seg:
        if vpa is not None and float(vpa) > 0:
            pvp_justo_gordon = max(0.40, min(2.00, (float(roe) - 5.0) / 9.0)) if roe is not None else 1.0
            pt_mult_justo = float(vpa) * pvp_justo_gordon
    elif trilha_t in ("CONCESSOES_UTILITIES", "COMMODITIES_CICLICAS"):
        if cot > 0 and ev_eb_val is not None and float(ev_eb_val) > 0:
            mult_alvo = (9.0 if eh_transmissora else 7.0) if eh_utilities else 4.5
            div_liq_acao = None
            if div_liq_mkt_ratio is not None:
                cand_div = cot * float(div_liq_mkt_ratio)
                ev_acao_cand = cot + cand_div
                if ev_acao_cand > 0 and (
                    div_liq_ebitda is None
                    or abs((cand_div / (ev_acao_cand / float(ev_eb_val))) - float(div_liq_ebitda)) <= 3.0
                ):
                    div_liq_acao = cand_div
            if div_liq_acao is None and div_liq_ebitda is not None and (float(ev_eb_val) - float(div_liq_ebitda)) > 0.5:
                ebitda_acao_est = cot / (float(ev_eb_val) - float(div_liq_ebitda))
                div_liq_acao = ebitda_acao_est * float(div_liq_ebitda)
            if div_liq_acao is not None:
                ev_acao_atual = cot + div_liq_acao
                if ev_acao_atual > 0:
                    ebitda_acao = ev_acao_atual / float(ev_eb_val)
                    pt_ev_calc = (mult_alvo * ebitda_acao) - div_liq_acao
                    if pt_ev_calc >= cot * 0.25:
                        pt_mult_justo = float(pt_ev_calc)
            elif div_liq_ebitda is None:
                pt_mult_justo = cot * (mult_alvo / float(ev_eb_val))
        if pt_mult_justo is None and lpa is not None and float(lpa) > 0:
            f_roe_uc = max(0.50, min(1.0, float(roe) / 14.0)) if roe is not None else 1.0
            pl_alvo_uc = (10.0 if eh_utilities else 7.0) * f_roe_uc
            pt_mult_justo = float(lpa) * pl_alvo_uc
    else:
        if lpa is not None and float(lpa) > 0:
            if cresc_lucro_5a is not None:
                cresc_peg = float(cresc_lucro_5a)
            elif a_merged.get("cresc_rec_5a") is not None:
                cresc_peg = float(a_merged["cresc_rec_5a"]) * 0.6  # CAGR nominal de receita: desconta inflação
            else:
                cresc_peg = 5.0
            # Crescimento extremo de lucro (base deprimida) não pode inflar o P/L justo
            cresc_peg = max(-10.0, min(15.0, float(cresc_peg)))
            f_roe_pl = max(0.50, min(1.0, float(roe) / 14.0)) if roe is not None else 1.0
            if trilha_t == "REAL_ESTATE":
                teto_pl_justo = 8.0 if "constru" in _norm_txt(setor_oficial_t) else 12.0
            else:
                teto_pl_justo = 14.0
            pl_justo_peg = max(5.0, min(teto_pl_justo, (8.0 + (0.5 * cresc_peg)) * f_roe_pl))
            pt_mult_justo = float(lpa) * pl_justo_peg

    ret_30d_a = yf_info.get("ret_30d_pct")
    forca_rel_ibov_30d = (
        (ret_30d_a - ibov_ret_30d_global)
        if (ret_30d_a is not None and ibov_ret_30d_global is not None and abs(float(ret_30d_a)) <= 300.0)
        else None
    )

    item = {
        **a_merged,
        "cotacao": cot, "nome": nome, "setor_nome": setor_exib_t, "setor_oficial": setor_oficial_t,
        "trilha": trilha_t, "eh_banco_seg": eh_banco_seg, "eh_utilities": eh_utilities,
        "eh_ciclica": eh_ciclica, "eh_transmissora": eh_transmissora,
        "pl": pl, "pvp": pvp, "lpa": lpa, "vpa": vpa, "roe": roe,
        "split_suspeito": split_suspeito,
        "marg_bruta": marg_bruta,
        "div_liq_ebitda": div_liq_ebitda,
        "div_liq_fco": div_liq_fco,
        "cresc_lucro_5a": cresc_lucro_5a,
        "fcf_yield": yf_info.get("fcf_yield_yf"),
        "dpa_12m": dpa_12m, "dy_12m": dy_12m,
        "dpa_med_6a": dpa_med_6a, "dpa_base": dpa_base, "anos_hist": anos_hist, "dpa_proj": dpa_proj,
        "pt_med": pt_med, "pt_proj": pt_proj, "pt_bazin": pt_bazin, "graham": graham,
        "pt_mult_justo": pt_mult_justo,
        "yield_exigido_bazin": yield_bazin_din * 100.0,
        "logo_i10": i10_info.get("logo_i10", ""),
        "var_dia_pct": i10_info.get("var_dia_i10") if i10_info.get("var_dia_i10") is not None else yf_info.get("var_dia_pct"),
        "var_dia_i10": i10_info.get("var_dia_i10"),
        "cotacao_i10": cot_i10,
        "ret_5d_pct": yf_info.get("ret_5d_pct"),
        "ret_30d_pct": ret_30d_a,
        "forca_rel_ibov_30d": forca_rel_ibov_30d,
        "ifr_14": yf_info.get("ifr_14"),
        "mm20": yf_info.get("mm20"),
        "mm50": yf_info.get("mm50"),
        "mm200": yf_info.get("mm200"),
        "mm20_incl_pos": yf_info.get("mm20_incl_pos"),
        "dist_mm20_pct": yf_info.get("dist_mm20_pct"),
        "dist_mm50_pct": yf_info.get("dist_mm50_pct"),
        "dist_mm200_pct": yf_info.get("dist_mm200_pct"),
        "dist_max_52s_pct": yf_info.get("dist_max_52s_pct"),
        "razao_volume": yf_info.get("razao_volume"),
        "anos_divs_consec": yf_info.get("anos_divs_consec", 0),
        "meses_dividendos": yf_info.get("meses_dividendos", []),
        "news_score": news_info.get("news_score", 0.0),
        "news_resumo": news_info.get("news_resumo", "⚪ Neutro"),
        "news_qtd_30d": news_info.get("qtd_30d", 0),
        "news_qtd_7d": news_info.get("qtd_7d", 0),
        "news_tem_rj": news_info.get("tem_rj", False),
        "news_indisponivel": news_info.get("indisponivel", False),
        "top_noticia_neg": news_info.get("top_noticia_neg"),
        "top_noticia_pos": news_info.get("top_noticia_pos"),
        "noticias_itens": sorted(news_info.get("noticias") or [], key=lambda n_: (0 if float(n_.get("ts") or 0.0) >= (time.time() - 30 * 86400) else 1, -abs(float(n_.get("sentimento_pts") or 0.0)), -float(n_.get("ts") or 0.0))),
        "cot_fund": a.get("cotacao"),
        "cot_yf": yf_info.get("cotacao_yf"),
        "roe_fund": a.get("roe"),
        "roe_i10": roe_i10,
        "roe_yf": yf_info.get("roe_yf"),
        "pl_fund": a.get("pl"),
        "dy_fund": dy_fund,
        "dy_i10": dy_i10,
        "dpa_12m_yf": yf_info.get("dpa_12m_yf"),
        "fonte_yf": "completo" if dados_yf.get(t) else ("leve" if dados_yf_leve.get(t) else "ausente"),
        "tem_i10": bool(i10_info),
        "tem_news": t in dados_news,
    }
    res_score = calcular_score(item, pt_med, pt_proj, pt_bazin, graham)
    item["score_lp"] = res_score["score_lp"]
    item["score_cp"] = res_score["score_cp"]
    item["score_geral"] = res_score["score_geral"]
    item["score"] = res_score["score_geral"]
    item["avg_ms"] = res_score["avg_ms"]
    item["pt_justo_consolidado"] = res_score["pt_justo_consolidado"]
    item["motivos"] = res_score["motivos"]
    item["veredito"] = res_score["veredito"]
    item["eh_value_trap"] = res_score["eh_value_trap"]
    item["preco_teto_modelo"] = res_score["preco_teto_modelo"]
    item["preco_sobrepreco"] = res_score["preco_sobrepreco"]
    item["alertas"] = res_score["alertas"]
    item["detalhes_score"] = res_score["detalhes"]
    _sem_nw_set = st.session_state.get("rankear_sem_news_tickers", set())
    item["_rankeado"] = (t in rankear_tickers) and (t in dados_yf) and ((_CACHE_NEWS.get(t) is not _CACHE_MISS) or (t in _sem_nw_set))
    pre = scores_preliminares.get(t)
    if pre and not item["_rankeado"]:
        for k_sc in ("score_geral", "score_lp", "score_cp"):
            item[f"_ord_{k_sc}"] = pre[k_sc]
    return item


def _score_ordem(x: dict, chave: str):
    return x.get(f"_ord_{chave}", x.get(chave))


resultados = [montar_item_completo(a) for _, a in preliminares]
resultados.sort(key=lambda x: (1 if x.get("_rankeado") else 0, _score_ordem(x, "score_geral"), _score_ordem(x, "score_lp")), reverse=True)
idx_pos_r = 0
for r in resultados:
    if r.get("_rankeado"):
        idx_pos_r += 1
        r["pos_ranking"] = idx_pos_r
    else:
        r["pos_ranking"] = None

MODO_SCORE_OPCOES = {
    "🏆 Geral (Melhor Compra Equilibrada)": "score_geral",
    "🏛️ Longo Prazo (Fundamentos & Dividendos)": "score_lp",
    "⚡ Curto Prazo (Timing & Catalisadores)": "score_cp",
}
VEREDITOS_OPCOES = [
    "🟢 Excelente (Forte Atratividade)",
    "🔵 Bom (Desc. Patr. / Renda / Eficiência / Equil.)",
    "🟣 Esticado (Alerta Topo/Sobrepreço)",
    "🟠 Indeciso (Estabilização / Rali / Notícias)",
    "🟡 Regular (Aguardar Melhor Ponto)",
    "🔴 Crítico (Prejuízo / Capital / Alavancagem / RJ)",
]
_TAB1_ORD_OPCOES = {
    "Atratividade (Score Ativo)": "score_ativo",
    "Score Geral (80% LP + 20% CP)": "score_geral",
    "Score Longo Prazo (LP)": "score_lp",
    "Score Curto Prazo (CP)": "score_cp",
    "Margem de Segurança Consolidada (%)": "avg_ms",
    "IFR (14 dias)": "ifr_14",
    "Notícias 30d (News Score)": "news_score",
    "Cotação (R$)": "cotacao",
    "Dividend Yield 12m (%)": "dy_12m",
    "P/L": "pl",
    "P/VP": "pvp",
    "ROE (%)": "roe",
    "ROIC (%)": "roic",
    "Preço Teto Med. Aparada (5a)": "pt_med",
    "Preço Teto Projetivo": "pt_proj",
    "Preço-Teto Bazin Dinâmico": "pt_bazin",
    "Preço Justo Graham Adj.": "graham",
    "Ticker (A-Z)": "ticker",
}
_TAB1_DIR_OPCOES = ["Decrescente (Maior → Menor)", "Crescente (Menor → Maior)"]

if "tab1_modo_score_val" not in st.session_state:
    modo_url = st.query_params.get("modo", "")
    st.session_state["tab1_modo_score_val"] = modo_url if modo_url in MODO_SCORE_OPCOES else list(MODO_SCORE_OPCOES.keys())[0]
if "tab1_filtro_veredito_val" not in st.session_state:
    ver_url = st.query_params.get_all("ver")
    st.session_state["tab1_filtro_veredito_val"] = [v for v in ver_url if v in VEREDITOS_OPCOES]
_ord_keys_pre = list(_TAB1_ORD_OPCOES.keys())
if "tab1_ord_col" not in st.session_state or st.session_state["tab1_ord_col"] not in _ord_keys_pre:
    ord_url_pre = st.query_params.get("ord", "")
    st.session_state["tab1_ord_col"] = ord_url_pre if ord_url_pre in _ord_keys_pre else _ord_keys_pre[0]
if "tab1_ord_dir" not in st.session_state or st.session_state["tab1_ord_dir"] not in _TAB1_DIR_OPCOES:
    dir_url_pre = st.query_params.get("dir", "")
    if dir_url_pre in _TAB1_DIR_OPCOES:
        st.session_state["tab1_ord_dir"] = dir_url_pre
    else:
        st.session_state["tab1_ord_dir"] = _TAB1_DIR_OPCOES[1 if st.session_state["tab1_ord_col"] in ("P/L", "P/VP", "Ticker (A-Z)") else 0]
if "tab1_max_linhas" not in st.session_state:
    try:
        st.session_state["tab1_max_linhas"] = max(0, min(1000, int(st.query_params.get("maxl", "50"))))
    except Exception:
        st.session_state["tab1_max_linhas"] = 50

_CSS_PAINEL_ANALISE = (
    "<style>"
    "div[data-testid='stVerticalBlockBorderWrapper']:has(.painel-analise-host){"
    "padding:10px 14px!important;}"
    "div[data-testid='stVerticalBlock']:has(> div .painel-analise-host),"
    "div[data-testid='stVerticalBlock']:has(> div > div .painel-analise-host){"
    "gap:8px!important;}"
    "div[data-testid='stElementContainer']:has(.painel-analise-host),"
    "div[data-testid='stElementContainer']:has(.painel-modo-host),"
    "div[data-testid='stElementContainer']:has(.painel-link-host){"
    "display:none!important;margin:0!important;padding:0!important;height:0!important;}"
    "div[data-testid='stHorizontalBlock']:has(.painel-modo-host) button{"
    "border-radius:8px!important;min-height:36px!important;padding:4px 10px!important;font-size:13.5px!important;transition:all 0.15s ease!important;}"
    "div[data-testid='stHorizontalBlock']:has(.painel-modo-host) button[kind='primary']{"
    "background:rgba(16,185,129,0.16)!important;border:1px solid rgba(16,185,129,0.62)!important;"
    "color:#34d399!important;font-weight:600!important;box-shadow:none!important;}"
    "div[data-testid='stHorizontalBlock']:has(.painel-modo-host) button[kind='primary']:hover{"
    "background:rgba(16,185,129,0.24)!important;border-color:rgba(16,185,129,0.82)!important;}"
    "div[data-testid='stHorizontalBlock']:has(.painel-modo-host) button[kind='secondary']{"
    "background:rgba(128,128,129,0.12)!important;border:1px solid rgba(128,128,129,0.25)!important;"
    "color:inherit!important;font-weight:500!important;}"
    "div[data-testid='stHorizontalBlock']:has(.painel-modo-host) button[kind='secondary']:hover{"
    "background:rgba(128,128,129,0.20)!important;border-color:rgba(128,128,129,0.42)!important;}"
    "div[data-testid='stColumn']:has(.painel-link-host){display:flex;justify-content:flex-end;align-items:center;}"
    "div[data-testid='stColumn']:has(.painel-link-host) button{"
    "background:transparent!important;border:none!important;box-shadow:none!important;"
    "color:#60a5fa!important;padding:0px 4px!important;min-height:0!important;width:auto!important;font-size:13px!important;font-weight:500!important;}"
    "div[data-testid='stColumn']:has(.painel-link-host) button:hover{"
    "color:#93c5fd!important;text-decoration:underline!important;background:transparent!important;}"
    "</style>"
)

_CSS_TABELA_RAIOX = (
    "<style>"
    "div[data-testid='stElementContainer']:has(input[aria-label='raiox_bridge_input']),"
    "div.element-container:has(input[aria-label='raiox_bridge_input']),"
    "div[data-testid='stElementContainer']:has(input[aria-label='comp_bridge_input']),"
    "div.element-container:has(input[aria-label='comp_bridge_input']),"
    "div[data-testid='stElementContainer']:has(input[aria-label='rank_bridge_input']),"
    "div.element-container:has(input[aria-label='rank_bridge_input']),"
    "div[data-testid='stElementContainer']:has(input[aria-label='cart_raiox_bridge_input']),"
    "div.element-container:has(input[aria-label='cart_raiox_bridge_input']),"
    "div[data-testid='stElementContainer']:has(input[aria-label='cart_comp_bridge_input']),"
    "div.element-container:has(input[aria-label='cart_comp_bridge_input']),"
    "div[data-testid='stElementContainer']:has(input[aria-label='cart_rank_bridge_input']),"
    "div.element-container:has(input[aria-label='cart_rank_bridge_input']),"
    "div[data-testid='stElementContainer']:has(iframe[height='0']),"
    "div.element-container:has(iframe[height='0']){"
    "position:fixed!important;left:-9999px!important;top:0!important;"
    "width:1px!important;height:1px!important;opacity:0!important;"
    "pointer-events:none!important;overflow:hidden!important;margin:0!important;padding:0!important;}"
    "div[data-testid='stElementContainer']:has(.raiox-table-host),"
    "div.element-container:has(.raiox-table-host),"
    "div[data-testid='stElementContainer']:has(.raiox-current-marker),"
    "div.element-container:has(.raiox-current-marker){"
    "display:none!important;margin:0!important;padding:0!important;height:0!important;}"
    "div[data-testid='stVerticalBlock']:has(> div .raiox-table-host),"
    "div[data-testid='stVerticalBlock']:has(> div > div .raiox-table-host){gap:0!important;}"
    ".val-table-wrap{width:100%;overflow-x:auto;overflow-y:hidden;margin:0;padding:0;}"
    ".val-table-wrap-top{margin-top:12px;}"
    ".val-table-wrap-top:last-child,.val-table-wrap-bot{margin-bottom:12px;}"
    ".val-table{width:100%;border-collapse:collapse;font-size:13px;line-height:1.4;margin:0;}"
    ".val-table th{position:relative;user-select:none;background-color:rgba(128,128,128,0.18);text-align:left;padding:8px 8px;border-bottom:2px solid rgba(128,128,128,0.35);border-right:1px solid rgba(128,128,128,0.22);font-weight:600;font-size:12px;overflow:hidden;text-overflow:ellipsis;}"
    ".val-table td{padding:8px 8px;border-bottom:1px solid rgba(128,128,128,0.22);border-right:1px solid rgba(128,128,128,0.12);vertical-align:middle;overflow-wrap:break-word;}"
    ".val-table tbody tr.raiox-row{cursor:pointer;}"
    ".val-table tr:hover td{background-color:rgba(128,128,128,0.08);}"
    ".val-table tr.raiox-active-row td{background-color:rgba(59,130,246,0.14)!important;border-bottom-color:rgba(59,130,246,0.45)!important;}"
    ".val-table th.col-sticky-0,.val-table td.col-sticky-0,.val-table th.col-sticky-1,.val-table td.col-sticky-1{"
    "position:sticky!important;background-clip:padding-box!important;}"
    ".val-table th.col-sticky-0,.val-table th.col-sticky-1{"
    "z-index:25!important;background-color:var(--val-sticky-bg,var(--background-color,#0e1117))!important;"
    "background-image:linear-gradient(rgba(128,128,128,0.18),rgba(128,128,128,0.18))!important;}"
    ".val-table td.col-sticky-0,.val-table td.col-sticky-1{"
    "z-index:15!important;background-color:var(--val-sticky-bg,var(--background-color,#0e1117))!important;}"
    ".val-table tr:hover td.col-sticky-0,.val-table tr:hover td.col-sticky-1{"
    "background-color:var(--val-sticky-bg,var(--background-color,#0e1117))!important;"
    "background-image:linear-gradient(rgba(128,128,128,0.08),rgba(128,128,128,0.08))!important;}"
    ".val-table tr.raiox-active-row td.col-sticky-0,.val-table tr.raiox-active-row td.col-sticky-1{"
    "background-color:var(--val-sticky-bg,var(--background-color,#0e1117))!important;"
    "background-image:linear-gradient(rgba(59,130,246,0.14),rgba(59,130,246,0.14))!important;}"
    ".val-table th.col-sticky-1,.val-table td.col-sticky-1{"
    "box-shadow:3px 0 8px rgba(0,0,0,0.32)!important;}"
    ".col-resizer{position:absolute;top:0;right:0;width:8px;height:100%;cursor:col-resize;z-index:10;}"
    ".col-resizer:hover,.col-resizer.resizing{background:rgba(96,165,250,0.55);}"
    ".comp-chk-btn{position:relative;display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;min-width:18px;min-height:18px;border-radius:4px!important;border:1.5px solid rgba(148,163,184,0.75);background:transparent;cursor:pointer;user-select:none;outline:none!important;transition:background-color 0.12s ease,border-color 0.12s ease;}"
    ".comp-chk-btn:hover{border-color:#60a5fa;}"
    ".comp-chk-btn.checked{background:#3b82f6!important;border-color:#3b82f6!important;}"
    ".comp-chk-btn.checked::after{content:'';display:block;width:5px;height:9px;border:solid #ffffff;border-width:0 2.2px 2.2px 0;transform:rotate(45deg);margin-bottom:2px;}"
    ".rank-action-btn{display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:6px;font-size:11px;font-weight:700;line-height:1.2;cursor:pointer;white-space:nowrap;flex-shrink:0;border:1px solid rgba(59,130,246,0.55);background:rgba(59,130,246,0.18);color:#93c5fd;transition:all 0.15s ease;}"
    ".rank-action-btn:hover{background:rgba(59,130,246,0.32);border-color:#60a5fa;color:#ffffff;}"
    ".rank-action-btn.active{border-color:rgba(34,197,94,0.55);background:rgba(34,197,94,0.18);color:#4ade80;}"
    ".rank-action-btn.active:hover{background:rgba(34,197,94,0.28);border-color:#4ade80;color:#ffffff;}"
    ".rank-action-btn:disabled{opacity:0.75;cursor:wait;}"
    "</style>"
)

def _executar_rankear(atualizar_noticias: bool, exibir_tks: list[str] | None = None, mesclar: bool = False):
    if exibir_tks is None:
        exibir_tks = list(st.session_state.get("_tab1_exibir_tickers", []))
    estava_interrompido = st.session_state.get("bg_estado") in ("pausado", "parado")
    st.session_state["bg_estado"] = "running"
    st.session_state.pop("bg_paused_sig", None)
    st.session_state["bg_aviso_parado_oculto"] = False
    st.session_state["news_pausado"] = False
    st.session_state["news_parado"] = False
    st.session_state["news_aviso_parado_oculto"] = False
    st.session_state.pop("news_aviso_recente", None)

    meta_nw = _ESTADO["news_meta"]
    sem_news_set = set(st.session_state.get("rankear_sem_news_tickers", set()))
    if atualizar_noticias:
        sem_news_set.difference_update(exibir_tks)
        if exibir_tks:
            _CACHE_NEWS.delete_keys(exibir_tks)
            with meta_nw["lock"]:
                for t_nw in exibir_tks:
                    meta_nw["ts_por_ticker"].pop(t_nw, None)
    else:
        for t_nw in exibir_tks:
            if _CACHE_NEWS.get(t_nw) is _CACHE_MISS:
                sem_news_set.add(t_nw)
            else:
                sem_news_set.discard(t_nw)
    st.session_state["rankear_sem_news_tickers"] = sem_news_set

    if not estava_interrompido and exibir_tks:
        prev_job_rk = st.session_state.pop("_bg_job", None)
        if prev_job_rk is not None:
            prev_job_rk.stop()
        for c_mem in (_CACHE_YF, _CACHE_I10):
            c_mem.delete_keys(exibir_tks)
        try:
            _carregar_todos_ativos_b3_cached.clear()
        except Exception:
            pass
        try:
            buscar_ret_ibov_30d.clear()
        except Exception:
            pass
        gc.collect()

    if mesclar:
        st.session_state["rankear_tickers"] = set(st.session_state.get("rankear_tickers", set())) | set(exibir_tks)
    else:
        st.session_state["rankear_tickers"] = set(exibir_tks)

@st.dialog("📰 Atualizar Notícias ao Rankear?")
def modal_confirmar_rankear(exibir_tks: list[str], mesclar: bool = False):
    meta_nw = _ESTADO["news_meta"]
    with meta_nw["lock"]:
        ts_tks = [
            float(meta_nw["ts_por_ticker"][t])
            for t in exibir_tks
            if t in meta_nw["ts_por_ticker"] and _CACHE_NEWS.get(t) is not _CACHE_MISS
        ]
        ts_global = meta_nw.get("ultima_atualizacao")
    n_tot = len(exibir_tks)
    n_com_cache = len(ts_tks)

    if ts_tks:
        ts_ref = max(ts_tks)
        dt_str = datetime.fromtimestamp(ts_ref, tz=BRT).strftime("%d/%m/%Y às %H:%M:%S")
        idade_min = max(0, int((time.time() - ts_ref) // 60))
        h_id, m_id = divmod(idade_min, 60)
        idade_txt = f"{h_id}h {m_id:02d}min" if h_id else f"{m_id}min"
        msg_status = (
            f"🕒 **Última atualização das notícias:** **{dt_str} BRT** (há **{idade_txt}**).\n\n"
            f"📊 **{n_com_cache} de {n_tot}** ativo(s) desta tabela já possuem notícias em cache."
        )
    elif ts_global:
        dt_str = datetime.fromtimestamp(float(ts_global), tz=BRT).strftime("%d/%m/%Y às %H:%M:%S")
        idade_min = max(0, int((time.time() - float(ts_global)) // 60))
        h_id, m_id = divmod(idade_min, 60)
        idade_txt = f"{h_id}h {m_id:02d}min" if h_id else f"{m_id}min"
        msg_status = (
            f"🕒 **Última atualização das notícias (na sessão):** **{dt_str} BRT** (há **{idade_txt}**).\n\n"
            f"📊 **0 de {n_tot}** ativo(s) desta tabela possuem notícias em cache no momento."
        )
    else:
        msg_status = (
            "🕒 **Última atualização das notícias:** **ainda não realizada** nesta sessão.\n\n"
            f"📊 Nenhum dos **{n_tot}** ativo(s) desta tabela possui notícias carregadas."
        )

    st.info(msg_status)
    st.markdown("Deseja **atualizar as notícias** agora?")

    c_sim, c_nao = st.columns(2)
    with c_sim:
        if st.button("🔄 Sim, atualizar notícias", type="primary", use_container_width=True, key="btn_rk_modal_sim"):
            _executar_rankear(atualizar_noticias=True, exibir_tks=exibir_tks, mesclar=mesclar)
            st.rerun()
    with c_nao:
        if st.button("⏭️ Não atualizar notícias", use_container_width=True, key="btn_rk_modal_nao"):
            _executar_rankear(atualizar_noticias=False, exibir_tks=exibir_tks, mesclar=mesclar)
            st.rerun()
    if st.button("Cancelar", use_container_width=True, key="btn_rk_modal_cancel"):
        st.rerun()

@st.fragment
def render_tabela_e_raiox(
    exibir_rows: list[dict],
    opcoes_rx: list[str],
    mapa_res: dict[str, dict],
    comp_ativos: set[str],
    modo_score_chave: str = "score_geral",
    scope: str = "tab1",
):
    is_cart_sc = (scope != "tab1")
    rx_vis_key = "cart_raiox_visivel" if is_cart_sc else "raiox_visivel"
    rx_sel_key = "cart_raiox_ativo_sel" if is_cart_sc else "raiox_ativo_sel"
    rx_bridge_key = "cart_raiox_bridge" if is_cart_sc else "raiox_bridge"
    rx_bridge_lbl = "cart_raiox_bridge_input" if is_cart_sc else "raiox_bridge_input"
    rx_chart_prefix = "cart_rx_chart_open_" if is_cart_sc else "tab1_chart_open_"
    rx_key_prefix = "cart_rx" if is_cart_sc else "tab1"
    rx_box_prefix = "cart_rx_box_" if is_cart_sc else "rx_box_"

    def _ao_clicar_ticker_tabela():
        raw_rx = st.session_state.get(rx_bridge_key, "").strip().upper()
        st.session_state[rx_bridge_key] = ""
        if not raw_rx:
            return
        tk_clicado = raw_rx.split("|")[0].strip()
        if not tk_clicado:
            return
        for _k_co in [k for k in st.session_state.keys() if k.startswith(rx_chart_prefix)]:
            st.session_state.pop(_k_co, None)
        if st.session_state.get(rx_vis_key, False) and st.session_state.get(rx_sel_key) == tk_clicado:
            st.session_state[rx_vis_key] = False
        else:
            st.session_state[rx_sel_key] = tk_clicado
            st.session_state[rx_vis_key] = True

    st.text_input(
        rx_bridge_lbl,
        key=rx_bridge_key,
        label_visibility="collapsed",
        on_change=_ao_clicar_ticker_tabela,
    )

    url_rx_init = ativo_url if scope == "tab1" else ""
    if rx_sel_key not in st.session_state:
        st.session_state[rx_sel_key] = url_rx_init if url_rx_init in opcoes_rx else opcoes_rx[0]
        if url_rx_init and url_rx_init in opcoes_rx:
            st.session_state[rx_vis_key] = True
    elif st.session_state[rx_sel_key] not in opcoes_rx:
        st.session_state[rx_sel_key] = opcoes_rx[0]

    visivel = st.session_state.get(rx_vis_key, False)
    ativo_escolhido = st.session_state.get(rx_sel_key, opcoes_rx[0])

    fav_set = set(st.session_state["favoritos"])
    linhas_html = []
    idx_split = None
    for i_row, r in enumerate(exibir_rows):
        cot = r["cotacao"]
        sufixo_6a = "*" if 0 < r["anos_hist"] < 6 else ""

        pl_txt = fmt_num(r["pl"]) if r["pl"] is not None else "N/A"
        if r["pvp"] is not None:
            cor_pvp = "#22c55e" if r["pvp"] < 1 else "#ef4444"
            emoji_pvp = "🟢" if r["pvp"] < 1 else "🔴"
            pvp_html = f"<span style='color:{cor_pvp}; font-weight:600;'>{fmt_num(r['pvp'])} {emoji_pvp}</span>"
        else:
            pvp_html = "N/A"
        roe_txt = f"{fmt_num(r['roe'], 1)}%" if r["roe"] is not None else "N/A"

        lpa_txt = f"R$ {fmt_num(r['lpa'])}" if r["lpa"] is not None else "N/A"
        vpa_txt = f"R$ {fmt_num(r['vpa'])}" if r["vpa"] is not None else "N/A"
        dpa6_txt = f"R$ {fmt_num(r['dpa_med_6a'])}" if r["dpa_med_6a"] is not None else "—"
        dpap_txt = f"R$ {fmt_num(r['dpa_proj'])}" if r["dpa_proj"] is not None else "—"

        nome_esc = html.escape(r["nome"])
        setor_exib_r = r.get("setor_nome") or SETOR_CURTO.get(r.get("setor_t", ""), r.get("setor_t", ""))
        setor_badge = f"<br><small style='opacity:0.72;'>{html.escape(setor_exib_r)}</small>" if setor_exib_r else ""
        estrela = " ⭐" if r["ticker"] in fav_set else ""
        chk_cls = "comp-chk-btn checked" if r["ticker"] in comp_ativos else "comp-chk-btn"
        eh_linha_rx = visivel and r["ticker"] == ativo_escolhido
        tr_cls = " class='raiox-row raiox-active-row'" if eh_linha_rx else " class='raiox-row'"
        if eh_linha_rx:
            idx_split = i_row

        score_at = r.get("score_ativo", r.get(modo_score_chave, r.get("score_geral", r["score"])))
        veredito_r = r.get("veredito", "🟡 Regular (Neutro)")
        badge_v = badge_veredito_html(veredito_r)
        ifr_val = r.get("ifr_14")
        if ifr_val is None:
            ifr_ic = "📊 —"
        elif 30.0 <= ifr_val <= 48.0:
            ifr_ic = f"🎯 {fmt_num(ifr_val, 0)}"
        elif ifr_val < 30.0:
            ifr_ic = f"🧊 {fmt_num(ifr_val, 0)}"
        elif ifr_val >= 70.0:
            ifr_ic = f"🔥 {fmt_num(ifr_val, 0)}"
        else:
            ifr_ic = f"📊 {fmt_num(ifr_val, 0)}"
        news_res_r = r.get("news_resumo", "⚪ Neutro")
        news_sc_r = float(r.get("news_score") or 0.0)
        if r.get("news_indisponivel"):
            news_ic = "📰⚠️ s/ dados"
        elif not r.get("tem_news") and r.get("_rankeado"):
            news_ic = "📰— s/ busca"
        elif "🚨" in news_res_r:
            news_ic = f"🚨 {news_sc_r:+.0f}"
        elif "🔴" in news_res_r:
            news_ic = f"📰🔴 {news_sc_r:+.0f}"
        elif "🟢" in news_res_r:
            news_ic = f"📰🟢 {news_sc_r:+.0f}"
        else:
            news_ic = "📰⚪ 0"

        var_d = r.get("var_dia_pct")
        if var_d is not None:
            if var_d > 0.004:
                cor_vd, sinal_vd = "#22c55e", "+"
            elif var_d < -0.004:
                cor_vd, sinal_vd = "#ef4444", ""
            else:
                cor_vd, sinal_vd = "#94a3b8", ""
            var_dia_html = (
                f"<div title='Variação no dia em relação ao fechamento anterior' "
                f"style='flex-shrink:0; font-size:12.5px; font-weight:700; color:{cor_vd}; white-space:nowrap; text-align:left;'>"
                f"{sinal_vd}{fmt_num(var_d, 2)}%</div>"
            )
        else:
            var_dia_html = ""

        if r.get("_rankeado", False):
            pos_rk_ex = f"{r['pos_ranking']}º · " if r.get("pos_ranking") else ""
            _modo_tag = {"score_lp": "LP", "score_cp": "CP"}.get(modo_score_chave, "")
            tag_modo_rk = f" <small style='opacity:0.7; font-weight:600;'>{_modo_tag}</small>" if _modo_tag else ""
            tit_sc_rk = html.escape(
                f"Posição no Ranking e Score Ativo (0 a 100) · Geral {fmt_num(r.get('score_geral') or 0.0, 1)} | LP {fmt_num(r.get('score_lp') or 0.0, 1)} | CP {fmt_num(r.get('score_cp') or 0.0, 1)}. O selo de veredito é sempre calculado sobre o Score Geral.",
                quote=True,
            )
            rank_cell_html = (
                f"<td style='text-align:center; line-height:1.35;'>"
                f"<span style='font-weight:700;' title='{tit_sc_rk}'>{pos_rk_ex}<strong>{fmt_num(score_at, 1)}</strong>{tag_modo_rk}</span>"
                f"<br>{badge_v}"
                f"<br><small style='opacity:0.85; white-space:nowrap;' title='IFR 14 dias (RSI): {ifr_ic} | Notícias 30d: {html.escape(news_res_r)}'>{ifr_ic} | {news_ic}</small>"
                f"</td>"
            )
        else:
            rank_cell_html = (
                "<td style='text-align:center; line-height:1.35;'>"
                "<span style='opacity:0.72; font-size:12px; font-weight:600;' title='Clique em 🏆 Rankear na coluna Rank / Score para calcular o Ranking'>⏳ —</span>"
                "<br><small style='opacity:0.65; white-space:nowrap;'>Não rankeado</small>"
                "</td>"
            )

        logo_td = html_logo_ativo(r["ticker"], r.get("logo_i10", ""), size=36, radius=7)
        linha = (
            f"<tr{tr_cls} data-raiox-ticker='{r['ticker']}'>"
            f"<td class='col-sticky-0' style='text-align:center;'><span class='{chk_cls}' data-comp-ticker='{r['ticker']}' role='checkbox' aria-checked='{'true' if r['ticker'] in comp_ativos else 'false'}' title='Selecionar para Comparar Ativos'></span></td>"
            f"<td class='col-sticky-1'>"
            f"<div style='display:flex; align-items:center; gap:10px;'>"
            f"{logo_td}"
            f"<div style='min-width:0;'><span style='color:#60a5fa; font-weight:700;'>{r['ticker']}</span>{estrela}<br><small style='opacity:0.88;'>{nome_esc}</small>{setor_badge}</div>"
            f"</div>"
            f"</td>"
            f"{rank_cell_html}"
            f"<td>"
            f"<div style='display:flex; justify-content:flex-start; align-items:center; gap:10px;'>"
            f"<div style='min-width:0;'><strong>R$ {fmt_num(cot)}</strong><br><small title='Dividend Yield (12 meses): percentual pago em dividendos/JCP sobre a cotação atual'>DY: {fmt_num(r['dy_12m'])}%</small></div>"
            f"{var_dia_html}"
            f"</div>"
            f"</td>"
            f"<td><span title='Preço sobre Lucro: anos para reaver o investimento via lucro'>P/L:</span> {pl_txt}<br><span title='Preço sobre Valor Patrimonial: abaixo de 1,0 indica desconto contábil'>P/VP:</span> {pvp_html}<br><span title='Retorno sobre Patrimônio Líquido: eficiência na geração de lucro'>ROE:</span> {roe_txt}</td>"
            f"<td><span title='Lucro por Ação (12m)'>LPA:</span> {lpa_txt} | <span title='Valor Patrimonial por Ação'>VPA:</span> {vpa_txt}<br><span title='Dividendo por Ação pago nos últimos 12 meses e média anual de 6 anos'>12m: R$ {fmt_num(r['dpa_12m'])} | 6a: {dpa6_txt}</span><br><span title='Dividendo por Ação projetado'>Proj: {dpap_txt}</span></td>"
            f"<td>{html_preco_ms(r['pt_med'], cot, sufixo_6a)}</td>"
            f"<td>{html_preco_ms(r['pt_proj'], cot)}</td>"
            f"<td>{html_preco_ms(r['pt_bazin'], cot)}</td>"
            f"<td>{html_preco_ms(r['graham'], cot)}</td>"
            "</tr>"
        )
        linhas_html.append(linha)

    exibir_todos_rankeados = bool(exibir_rows) and all(r.get("_rankeado", False) for r in exibir_rows)
    rank_btn_cls = "rank-action-btn active" if exibir_todos_rankeados else "rank-action-btn"
    rank_btn_lbl = "✅ Rankeado" if exibir_todos_rankeados else "🏆 Rankear"
    rank_btn_title = (
        "Ações desta tabela rankeadas (clique para atualizar cotações, indicadores e notícias do ranking)"
        if exibir_todos_rankeados
        else "Calcular Score, IFR, Notícias e Ranking apenas para as ações desta tabela (economiza memória)"
    )

    thead_html = (
        "<thead><tr>"
        "<th class='col-sticky-0' style='text-align:center;' title='Marque os ativos para comparar lado a lado na aba Comparar Ativos'>⚖️</th>"
        "<th class='col-sticky-1' title='Código na B3, nome da empresa e setor de atuação'>Ticker / Empresa</th>"
        "<th style='text-align:center;' title='Posição no Ranking, Score Ativo (0 a 100), Veredito do Modelo, IFR 14 dias e Sentimento de Notícias (30d)'>"
        "<div style='display:flex; flex-direction:column; align-items:center; gap:3px;'>"
        "<div style='display:flex; align-items:center; justify-content:center; gap:6px; flex-wrap:wrap;'>"
        "<span>Rank / Score</span>"
        f"<button type='button' class='{rank_btn_cls}' style='padding:2px 7px; font-size:10.5px;' title='{html.escape(rank_btn_title, quote=True)}'>{rank_btn_lbl}</button>"
        "</div>"
        "<small>Veredito | IFR | News</small>"
        "</div>"
        "</th>"
        f"<th title='Cotação atual da ação, variação diária (%) e DY (Dividend Yield 12 meses)'>Cotação &amp; DY<br><small>({datetime.now(BRT).strftime('%d/%m/%Y %H:%M')})</small></th>"
        "<th title='P/L: Preço/Lucro | P/VP: Preço/Valor Patrimonial | ROE: Retorno sobre Patrimônio Líquido'>Indicadores<br><small>(P/L | P/VP | ROE)</small></th>"
        "<th title='LPA: Lucro por Ação | VPA: Valor Patrimonial por Ação | DPA: Dividendo por Ação (12m, média 6 anos e projetivo)'>Dados Base<br><small>(LPA | VPA | DPAs)</small></th>"
        "<th title='Preço-Teto Médio (6a): teto para 6% de yield usando a média de dividendos de 6 anos | MS: Margem de Segurança'>Preço Teto Médio (6a) & MS</th>"
        "<th title='Preço-Teto Projetivo: teto para 6% de yield considerando o dividendo projetado | MS: Margem de Segurança'>Preço Teto Projetivo & MS</th>"
        "<th title='Preço-Teto Bazin (12m): DPA dos últimos 12 meses dividido por 6% (método Décio Bazin) | MS: Margem de Segurança'>Preço-Teto Bazin (12m) & MS</th>"
        "<th title='Preço Justo de Graham: valor intrínseco pela fórmula √(22,5 × LPA × VPA) | MS: Margem de Segurança'>Preço Justo Graham & MS</th>"
        "</tr></thead>"
    )

    with st.container():
        st.markdown(f"<span class='raiox-table-host' data-vt-scope='{scope}' style='display:none;'></span>", unsafe_allow_html=True)
        if idx_split is None:
            st.markdown(
                f"<div class='val-table-wrap val-table-wrap-top'><table class='val-table val-table-top' data-vt-scope='{scope}'>{thead_html}<tbody>{''.join(linhas_html)}</tbody></table></div>",
                unsafe_allow_html=True,
            )
            st.markdown(
                f"<span class='raiox-current-marker' id='raiox-closed-{scope}' style='display:none;'></span>",
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                f"<div class='val-table-wrap val-table-wrap-top'><table class='val-table val-table-top' data-vt-scope='{scope}'>{thead_html}<tbody>{''.join(linhas_html[:idx_split + 1])}</tbody></table></div>",
                unsafe_allow_html=True,
            )
            _rx_ctx = st.container(key=f"{rx_box_prefix}{ativo_escolhido}") if "key" in inspect.signature(st.container).parameters else st.container()
            with _rx_ctx:
                st.markdown(
                    f"<span class='raiox-current-marker' id='raiox-current-{scope}-{ativo_escolhido}' style='display:none;'></span>"
                    "<span class='raiox-indent-host' style='display:none;'></span>",
                    unsafe_allow_html=True,
                )
                item_raiox = mapa_res[ativo_escolhido]
                render_grafico_e_tabela_ativo(
                    ativo_escolhido,
                    item_raiox["nome"],
                    base_ativo=item_raiox,
                    key_prefix=rx_key_prefix,
                    modo_score_chave=modo_score_chave,
                    mostrar_cabecalho=False,
                    expandir_padrao=False,
                )

            if idx_split + 1 < len(linhas_html):
                st.markdown(
                    f"<div class='val-table-wrap val-table-wrap-bot'><table class='val-table val-table-bot' data-vt-scope='{scope}'><tbody>{''.join(linhas_html[idx_split + 1:])}</tbody></table></div>",
                    unsafe_allow_html=True,
                )

def _emitir_js_tabela_raiox():
    _usa_st_html = hasattr(st, "html") and "unsafe_allow_javascript" in inspect.signature(st.html).parameters
    _js_tabela = """
    <script>
    (function() {
        const pWin = __USE_PARENT__ ? window.parent : window;
        const pDoc = pWin.document;
        const STORAGE_KEY = "painel_b3_val_col_widths_v5";

        function applyStickyBgVars() {
            const refEl = pDoc.querySelector('[data-testid="stAppViewContainer"]') || pDoc.body;
            if (!refEl) return;
            const bg = pWin.getComputedStyle(refEl).backgroundColor;
            if (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent") {
                pDoc.documentElement.style.setProperty("--val-sticky-bg", bg);
            }
        }

        function syncStickyCols(tbl, col0W) {
            if (!tbl) return;
            const w0 = Math.max(36, Math.round(col0W || 42));
            tbl.querySelectorAll(".col-sticky-0").forEach(function(el) { el.style.left = "0px"; });
            tbl.querySelectorAll(".col-sticky-1").forEach(function(el) { el.style.left = w0 + "px"; });
        }

        function sendBridgeInput(ariaLabel, payload) {
            const inp = pDoc.querySelector('input[aria-label="' + ariaLabel + '"]');
            if (!inp) return;
            const setter = Object.getOwnPropertyDescriptor(pWin.HTMLInputElement.prototype, "value").set;
            try { inp.focus({ preventScroll: true }); } catch (e) {}
            setter.call(inp, payload);
            inp.dispatchEvent(new Event("input", { bubbles: true }));
            inp.dispatchEvent(new Event("change", { bubbles: true }));
            setTimeout(function() {
                const evInit = {
                    key: "Enter",
                    code: "Enter",
                    keyCode: 13,
                    which: 13,
                    bubbles: true,
                    cancelable: true
                };
                inp.dispatchEvent(new KeyboardEvent("keydown", evInit));
                inp.dispatchEvent(new KeyboardEvent("keypress", evInit));
                inp.dispatchEvent(new KeyboardEvent("keyup", evInit));
                inp.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
            }, 50);
        }

        pWin.__raioxSyncBridge = function(ticker, scope) {
            const sc = scope || "tab1";
            const host = pDoc.querySelector('.raiox-table-host[data-vt-scope="' + sc + '"]');
            const scopeRoot = host ? host.closest('[data-testid="stVerticalBlock"]') : null;
            const marker = scopeRoot ? scopeRoot.querySelector(".raiox-current-marker") : pDoc.querySelector(".raiox-current-marker");
            const pref = "raiox-current-" + sc + "-";
            const atual = (marker && marker.id && marker.id.startsWith(pref))
                ? marker.id.replace(pref, "").trim().toUpperCase()
                : "";
            const vaiFechar = (atual === ticker);
            pWin.__raioxPendingScroll = vaiFechar ? null : { scope: sc, ticker: ticker };
            if (!vaiFechar) {
                setTimeout(function() {
                    if (pWin.__raioxPendingScroll && pWin.__raioxPendingScroll.scope === sc && pWin.__raioxPendingScroll.ticker === ticker) {
                        pWin.__raioxPendingScroll = null;
                    }
                }, 3000);
            }
            const inputLbl = (sc === "cart") ? "cart_raiox_bridge_input" : "raiox_bridge_input";
            sendBridgeInput(inputLbl, ticker + "|" + Date.now());
        };

        pWin.__compSyncBridge = function(ticker, scope) {
            const inputLbl = (scope === "cart") ? "cart_comp_bridge_input" : "comp_bridge_input";
            sendBridgeInput(inputLbl, ticker + "|" + Date.now());
        };

        pWin.__rankSyncBridge = function(scope) {
            const inputLbl = (scope === "cart") ? "cart_rank_bridge_input" : "rank_bridge_input";
            sendBridgeInput(inputLbl, "RANKEAR|" + Date.now());
        };

        // Lixeira, edição e troca de banco nas tabelas da carteira
        if (!pWin.__cartDelListener) {
            pWin.__cartDelListener = true;
            pDoc.addEventListener("click", function(ev) {
                const alvo = ev.target && ev.target.closest ? ev.target.closest(".cart-del-btn") : null;
                if (!alvo) return;
                ev.preventDefault();
                ev.stopPropagation();
                const tk = alvo.getAttribute("data-tk") || "";
                const idx = alvo.getAttribute("data-idx") || "";
                if (tk) sendBridgeInput("cart_del_bridge_input", tk + "|" + idx + "|" + Date.now());
            }, true);
        }
        if (!pWin.__cartEditListener) {
            pWin.__cartEditListener = true;
            pDoc.addEventListener("click", function(ev) {
                const alvo = ev.target && ev.target.closest ? ev.target.closest(".cart-edit-btn") : null;
                if (!alvo) return;
                ev.preventDefault();
                ev.stopPropagation();
                const tk = alvo.getAttribute("data-tk") || "";
                const idx = alvo.getAttribute("data-idx") || "";
                if (tk || idx !== "") sendBridgeInput("cart_edit_bridge_input", tk + "|" + idx + "|" + Date.now());
            }, true);
        }
        if (!pWin.__rfBankListener) {
            pWin.__rfBankListener = true;
            pDoc.addEventListener("change", function(ev) {
                const sel = ev.target && ev.target.closest ? ev.target.closest(".rf-bank-select") : null;
                if (!sel) return;
                const idx = sel.getAttribute("data-lanc-idx") || "";
                const val = sel.value || "";
                if (idx !== "") sendBridgeInput("cart_rf_bank_bridge_input", idx + "|" + val + "|" + Date.now());
            }, true);
        }

        function calcAutoFitColWidth(topTbl, botTbl, colIdx) {
            const wrap = pDoc.createElement("div");
            wrap.style.cssText = "position:fixed;left:-99999px;top:0;visibility:hidden;pointer-events:none;width:max-content;";
            const tmp = pDoc.createElement("table");
            tmp.className = "val-table";
            tmp.style.tableLayout = "auto";
            tmp.style.width = "auto";
            tmp.style.minWidth = "0";

            const thead = pDoc.createElement("thead");
            const trH = pDoc.createElement("tr");
            const origTh = topTbl.querySelectorAll("thead tr th")[colIdx];
            if (origTh) {
                const clTh = origTh.cloneNode(true);
                clTh.style.width = "";
                clTh.style.left = "";
                const rz = clTh.querySelector(".col-resizer");
                if (rz) rz.remove();
                trH.appendChild(clTh);
            }
            thead.appendChild(trH);
            tmp.appendChild(thead);

            const tbody = pDoc.createElement("tbody");
            [topTbl, botTbl].forEach(function(srcTbl) {
                if (!srcTbl) return;
                srcTbl.querySelectorAll("tbody tr").forEach(function(srcTr) {
                    const origTd = srcTr.children[colIdx];
                    if (!origTd) return;
                    const trC = pDoc.createElement("tr");
                    const clTd = origTd.cloneNode(true);
                    clTd.style.width = "";
                    clTd.style.left = "";
                    trC.appendChild(clTd);
                    tbody.appendChild(trC);
                });
            });
            tmp.appendChild(tbody);
            wrap.appendChild(tmp);
            pDoc.body.appendChild(wrap);
            const measured = Math.ceil(tmp.getBoundingClientRect().width);
            wrap.remove();
            const minW = colIdx === 0 ? 42 : 54;
            return Math.max(minW, measured + 2);
        }

        function applyColgroupToTable(tbl, widthsArr, totW) {
            if (!tbl) return;
            let cg = tbl.querySelector("colgroup");
            if (!cg) {
                cg = pDoc.createElement("colgroup");
                tbl.insertBefore(cg, tbl.firstChild);
            }
            cg.innerHTML = "";
            widthsArr.forEach(function(w) {
                const col = pDoc.createElement("col");
                col.style.width = w + "px";
                cg.appendChild(col);
            });
            tbl.style.tableLayout = "fixed";
            tbl.style.width = totW + "px";
            tbl.style.minWidth = totW + "px";
            if (widthsArr.length >= 2) {
                syncStickyCols(tbl, widthsArr[0]);
            }
        }

        function syncWrapScroll(scopeRoot) {
            if (!scopeRoot) return;
            const wrapTop = scopeRoot.querySelector(".val-table-wrap-top");
            const wrapBot = scopeRoot.querySelector(".val-table-wrap-bot");
            if (!wrapTop || !wrapBot) return;
            if (!wrapTop.dataset.scrollSync) {
                wrapTop.dataset.scrollSync = "1";
                wrapTop.addEventListener("scroll", function() {
                    if (wrapBot && wrapBot.scrollLeft !== wrapTop.scrollLeft) {
                        wrapBot.scrollLeft = wrapTop.scrollLeft;
                    }
                });
            }
            if (!wrapBot.dataset.scrollSync) {
                wrapBot.dataset.scrollSync = "1";
                wrapBot.addEventListener("scroll", function() {
                    if (wrapTop && wrapTop.scrollLeft !== wrapBot.scrollLeft) {
                        wrapTop.scrollLeft = wrapBot.scrollLeft;
                    }
                });
            }
        }

        function initScopeTable(scopeRoot) {
            if (!scopeRoot) return;
            const topTable = scopeRoot.querySelector("table.val-table-top") || scopeRoot.querySelector("table.val-table");
            if (!topTable || topTable.offsetParent === null) return;
            const rectTop = topTable.getBoundingClientRect();
            if (!rectTop || rectTop.width === 0 || rectTop.height === 0) return;
            const botTable = scopeRoot.querySelector("table.val-table-bot");
            const ths = Array.from(topTable.querySelectorAll("thead tr th"));
            if (!ths.length) return;

            syncWrapScroll(scopeRoot);

            if (topTable.dataset.resizeReady === "5" && (!botTable || botTable.dataset.resizeReady === "5")) return;

            let widths = [];
            let totalW = 0;

            if (topTable.dataset.resizeReady === "5") {
                const colsTop = Array.from(topTable.querySelectorAll("colgroup col"));
                widths = colsTop.map(function(c, i) {
                    return Math.max(40, Math.round(parseFloat(c.style.width) || ths[i].getBoundingClientRect().width));
                });
                totalW = widths.reduce(function(a, b) { return a + b; }, 0);
                if (botTable && botTable.dataset.resizeReady !== "5") {
                    applyColgroupToTable(botTable, widths, totalW);
                    botTable.dataset.resizeReady = "5";
                }
                return;
            }

            let saved = {};
            try {
                saved = JSON.parse(pWin.localStorage.getItem(STORAGE_KEY) || "{}") || {};
            } catch (err) {
                saved = {};
            }
            const hasSaved = Object.keys(saved).length === ths.length;

            if (hasSaved) {
                widths = ths.map((_, i) => Math.max(40, Number(saved[i]) || 90));
            } else {
                topTable.style.tableLayout = "auto";
                widths = ths.map((th, i) => Math.max(i === 0 ? 42 : (i === 1 ? 280 : 54), Math.round(th.getBoundingClientRect().width)));
            }

            totalW = widths.reduce((a, b) => a + b, 0);
            applyColgroupToTable(topTable, widths, totalW);
            widths.forEach((w, idx) => { ths[idx].style.width = w + "px"; });

            if (botTable) {
                applyColgroupToTable(botTable, widths, totalW);
                botTable.dataset.resizeReady = "5";
            }

            ths.forEach((th, idx) => {
                if (th.querySelector(".col-resizer")) return;
                const resizer = pDoc.createElement("div");
                resizer.className = "col-resizer";
                resizer.title = "Arraste para redimensionar (duplo clique para ajustar esta coluna)";

                resizer.addEventListener("dblclick", function(ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const bTbl = scopeRoot.querySelector("table.val-table-bot");
                    const cgCols = Array.from(topTable.querySelectorAll("colgroup col"));
                    const widthsNow = ths.map(function(t, i) {
                        return Math.max(40, Math.round((cgCols[i] ? parseFloat(cgCols[i].style.width) : 0) || t.getBoundingClientRect().width));
                    });
                    const fitW = calcAutoFitColWidth(topTable, bTbl, idx);
                    widthsNow[idx] = fitW;
                    const newTotal = widthsNow.reduce(function(a, b) { return a + b; }, 0);
                    applyColgroupToTable(topTable, widthsNow, newTotal);
                    widthsNow.forEach(function(w, i) { ths[i].style.width = w + "px"; });
                    if (bTbl) {
                        applyColgroupToTable(bTbl, widthsNow, newTotal);
                        bTbl.dataset.resizeReady = "5";
                    }
                    if (idx === 0) {
                        syncStickyCols(topTable, fitW);
                        if (bTbl) syncStickyCols(bTbl, fitW);
                    }
                    const obj = {};
                    widthsNow.forEach(function(w, i) { obj[i] = w; });
                    try {
                        pWin.localStorage.setItem(STORAGE_KEY, JSON.stringify(obj));
                    } catch (e) {}
                });

                resizer.addEventListener("mousedown", function(ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const startX = ev.clientX;
                    const cgCols = Array.from(topTable.querySelectorAll("colgroup col"));
                    const startW = cgCols[idx] ? parseFloat(cgCols[idx].style.width) : th.getBoundingClientRect().width;
                    const startTotalW = cgCols.reduce(function(acc, c) {
                        return acc + (parseFloat(c.style.width) || 80);
                    }, 0);
                    resizer.classList.add("resizing");
                    pDoc.body.style.cursor = "col-resize";

                    function onMove(mv) {
                        const delta = mv.clientX - startX;
                        const newW = Math.max(40, Math.round(startW + delta));
                        const diff = newW - startW;
                        const newTotal = Math.max(200, Math.round(startTotalW + diff));
                        if (cgCols[idx]) cgCols[idx].style.width = newW + "px";
                        th.style.width = newW + "px";
                        topTable.style.width = newTotal + "px";
                        topTable.style.minWidth = newTotal + "px";

                        const bTbl = scopeRoot.querySelector("table.val-table-bot");
                        if (bTbl) {
                            const bCols = Array.from(bTbl.querySelectorAll("colgroup col"));
                            if (bCols[idx]) bCols[idx].style.width = newW + "px";
                            bTbl.style.width = newTotal + "px";
                            bTbl.style.minWidth = newTotal + "px";
                        }
                        if (idx === 0) {
                            syncStickyCols(topTable, newW);
                            if (bTbl) syncStickyCols(bTbl, newW);
                        }
                    }

                    function onUp() {
                        resizer.classList.remove("resizing");
                        pDoc.body.style.cursor = "";
                        pDoc.removeEventListener("mousemove", onMove);
                        pDoc.removeEventListener("mouseup", onUp);
                        const obj = {};
                        const colsNow = Array.from(topTable.querySelectorAll("colgroup col"));
                        colsNow.forEach(function(c, i) {
                            obj[i] = Math.max(40, Math.round(parseFloat(c.style.width) || ths[i].getBoundingClientRect().width));
                        });
                        try {
                            pWin.localStorage.setItem(STORAGE_KEY, JSON.stringify(obj));
                        } catch (e) {}
                    }

                    pDoc.addEventListener("mousemove", onMove);
                    pDoc.addEventListener("mouseup", onUp);
                });

                th.appendChild(resizer);
            });

            topTable.dataset.resizeReady = "5";
        }

        function calcAutoFitCartColWidth(tbl, colIdx) {
            const wrap = pDoc.createElement("div");
            wrap.style.cssText = "position:fixed;left:-99999px;top:0;visibility:hidden;pointer-events:none;width:max-content;";
            const tmp = pDoc.createElement("table");
            tmp.className = "cart-table";
            tmp.style.tableLayout = "auto";
            tmp.style.width = "auto";
            tmp.style.minWidth = "0";

            const thead = pDoc.createElement("thead");
            const trH = pDoc.createElement("tr");
            const origTh = tbl.querySelectorAll("thead tr th")[colIdx];
            if (origTh) {
                const clTh = origTh.cloneNode(true);
                clTh.style.width = "";
                const rz = clTh.querySelector(".col-resizer");
                if (rz) rz.remove();
                trH.appendChild(clTh);
            }
            thead.appendChild(trH);
            tmp.appendChild(thead);

            const tbody = pDoc.createElement("tbody");
            tbl.querySelectorAll("tbody tr").forEach(function(srcTr) {
                const origTd = srcTr.children[colIdx];
                if (!origTd) return;
                const trC = pDoc.createElement("tr");
                const clTd = origTd.cloneNode(true);
                clTd.style.width = "";
                trC.appendChild(clTd);
                tbody.appendChild(trC);
            });
            tmp.appendChild(tbody);
            wrap.appendChild(tmp);
            pDoc.body.appendChild(wrap);
            const measured = Math.ceil(tmp.getBoundingClientRect().width);
            wrap.remove();
            return Math.max(60, measured + 2);
        }

        function initCartTable(tbl) {
            if (!tbl || tbl.offsetParent === null) return;
            const rect = tbl.getBoundingClientRect();
            if (!rect || rect.width === 0 || rect.height === 0) return;
            const ths = Array.from(tbl.querySelectorAll("thead tr th"));
            if (!ths.length) return;
            if (tbl.dataset.resizeReady === "2") return;

            const storageKey = tbl.getAttribute("data-cart-resize-key") || "painel_b3_cart_col_widths_v1";
            let saved = {};
            try {
                saved = JSON.parse(pWin.localStorage.getItem(storageKey) || "{}") || {};
            } catch (err) {
                saved = {};
            }
            const hasSaved = Object.keys(saved).length === ths.length;

            let widths = [];
            if (hasSaved) {
                widths = ths.map((_, i) => Math.max(54, Number(saved[i]) || 90));
            } else {
                tbl.style.tableLayout = "auto";
                widths = ths.map((th, i) => Math.max(i === 0 ? 230 : 70, Math.round(th.getBoundingClientRect().width)));
            }

            const totalW = widths.reduce((a, b) => a + b, 0);
            applyColgroupToTable(tbl, widths, totalW);
            widths.forEach((w, idx) => { ths[idx].style.width = w + "px"; });

            ths.forEach((th, idx) => {
                if (th.querySelector(".col-resizer")) return;
                const resizer = pDoc.createElement("div");
                resizer.className = "col-resizer";
                resizer.title = "Arraste para redimensionar (duplo clique para ajustar esta coluna)";

                resizer.addEventListener("dblclick", function(ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const cgCols = Array.from(tbl.querySelectorAll("colgroup col"));
                    const widthsNow = ths.map(function(t, i) {
                        return Math.max(54, Math.round((cgCols[i] ? parseFloat(cgCols[i].style.width) : 0) || t.getBoundingClientRect().width));
                    });
                    widthsNow[idx] = calcAutoFitCartColWidth(tbl, idx);
                    const newTotal = widthsNow.reduce(function(a, b) { return a + b; }, 0);
                    applyColgroupToTable(tbl, widthsNow, newTotal);
                    widthsNow.forEach(function(w, i) { ths[i].style.width = w + "px"; });
                    const obj = {};
                    widthsNow.forEach(function(w, i) { obj[i] = w; });
                    try {
                        pWin.localStorage.setItem(storageKey, JSON.stringify(obj));
                    } catch (e) {}
                });

                resizer.addEventListener("mousedown", function(ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const startX = ev.clientX;
                    const cgCols = Array.from(tbl.querySelectorAll("colgroup col"));
                    const startW = cgCols[idx] ? parseFloat(cgCols[idx].style.width) : th.getBoundingClientRect().width;
                    const startTotalW = cgCols.reduce(function(acc, c) {
                        return acc + (parseFloat(c.style.width) || 80);
                    }, 0);
                    resizer.classList.add("resizing");
                    pDoc.body.style.cursor = "col-resize";

                    function onMove(mv) {
                        const delta = mv.clientX - startX;
                        const newW = Math.max(54, Math.round(startW + delta));
                        const diff = newW - startW;
                        const newTotal = Math.max(200, Math.round(startTotalW + diff));
                        if (cgCols[idx]) cgCols[idx].style.width = newW + "px";
                        th.style.width = newW + "px";
                        tbl.style.width = newTotal + "px";
                        tbl.style.minWidth = newTotal + "px";
                    }

                    function onUp() {
                        resizer.classList.remove("resizing");
                        pDoc.body.style.cursor = "";
                        pDoc.removeEventListener("mousemove", onMove);
                        pDoc.removeEventListener("mouseup", onUp);
                        const obj = {};
                        const colsNow = Array.from(tbl.querySelectorAll("colgroup col"));
                        colsNow.forEach(function(c, i) {
                            obj[i] = Math.max(54, Math.round(parseFloat(c.style.width) || ths[i].getBoundingClientRect().width));
                        });
                        try {
                            pWin.localStorage.setItem(storageKey, JSON.stringify(obj));
                        } catch (e) {}
                    }

                    pDoc.addEventListener("mousemove", onMove);
                    pDoc.addEventListener("mouseup", onUp);
                });

                th.appendChild(resizer);
            });

            tbl.dataset.resizeReady = "2";
        }

        pWin.__initValTableResize = function() {
            applyStickyBgVars();
            pDoc.querySelectorAll(".raiox-table-host").forEach(function(host) {
                const scopeRoot = host.closest('[data-testid="stVerticalBlock"]');
                if (scopeRoot) initScopeTable(scopeRoot);
            });
            pDoc.querySelectorAll("table.cart-table[data-cart-resize-key]").forEach(function(ctbl) {
                initCartTable(ctbl);
            });
        };

        pWin.__initValTableResize();

        pWin.__valTableMutImpl = function() {
            if (pWin.__valTableResizeTimer) {
                clearTimeout(pWin.__valTableResizeTimer);
            }
            pWin.__valTableResizeTimer = setTimeout(function() {
                pWin.__valTableResizeTimer = null;
                pWin.requestAnimationFrame(function() {
                    if (pWin.__initValTableResize) {
                        pWin.__initValTableResize();
                    }
                    if (pWin.__raioxPendingScroll) {
                        const pend = pWin.__raioxPendingScroll;
                        const mk = pDoc.getElementById("raiox-current-" + pend.scope + "-" + pend.ticker);
                        if (mk) {
                            pWin.__raioxPendingScroll = null;
                            const sr = mk.closest('[data-testid="stVerticalBlock"]');
                            const activeRow = sr ? sr.querySelector("tr.raiox-active-row") : pDoc.querySelector("tr.raiox-active-row");
                            if (activeRow) {
                                setTimeout(function() {
                                    activeRow.scrollIntoView({ behavior: "smooth", block: "start" });
                                }, 80);
                            }
                        }
                    }
                });
            }, 60);
        };

        if (!pWin.__valTableObserverV2) {
            pWin.__valTableObserverV2 = true;
            if (pWin.__valTableObserver) {
                try { pWin.__valTableObserver.disconnect(); } catch (e) {}
            }
            pWin.__valTableObserver = new MutationObserver(function() {
                if (pWin.__valTableMutImpl) {
                    pWin.__valTableMutImpl();
                }
            });
            pWin.__valTableObserver.observe(pDoc.body, {
                childList: true,
                subtree: true,
                attributes: true,
                attributeFilter: ["hidden", "aria-selected", "style"]
            });
        }

        pDoc.querySelectorAll(".rank-action-btn").forEach(function(b) {
            b.disabled = false;
            b.textContent = b.classList.contains("active") ? "✅ Rankeado" : "🏆 Rankear";
        });

        pWin.__onRankBtnClick = function(rankBtn) {
            if (!rankBtn) return;
            rankBtn.disabled = true;
            setTimeout(function() {
                if (rankBtn && rankBtn.isConnected) {
                    rankBtn.disabled = false;
                    rankBtn.textContent = rankBtn.classList.contains("active") ? "✅ Rankeado" : "🏆 Rankear";
                }
            }, 1500);
            const tbl = rankBtn.closest("table.val-table");
            const scope = (tbl && tbl.getAttribute("data-vt-scope")) || "tab1";
            if (pWin.__rankSyncBridge) {
                pWin.__rankSyncBridge(scope);
            }
        };

        pWin.__valTableRankClickImpl = function(e) {
            const rankBtn = e.target && e.target.closest ? e.target.closest(".rank-action-btn") : null;
            if (!rankBtn) return;
            e.preventDefault();
            e.stopPropagation();
            if (typeof e.stopImmediatePropagation === "function") {
                e.stopImmediatePropagation();
            }
            if (pWin.__onRankBtnClick) {
                pWin.__onRankBtnClick(rankBtn);
            }
        };

        if (!pWin.__rankActionClickAttached) {
            pWin.__rankActionClickAttached = true;
            pWin.addEventListener("click", function(e) {
                if (pWin.__valTableRankClickImpl) pWin.__valTableRankClickImpl(e);
            }, true);
        }

        pWin.__valTableClickImpl = function(e) {
            const tabBtn = e.target && e.target.closest ? e.target.closest('[role="tab"]') : null;
            if (tabBtn) {
                setTimeout(function() { if (pWin.__initValTableResize) pWin.__initValTableResize(); }, 60);
                setTimeout(function() { if (pWin.__initValTableResize) pWin.__initValTableResize(); }, 220);
            }

            const chk = e.target && e.target.closest ? e.target.closest(".comp-chk-btn") : null;
            if (chk) {
                e.preventDefault();
                e.stopPropagation();
                chk.classList.toggle("checked");
                chk.setAttribute("aria-checked", chk.classList.contains("checked") ? "true" : "false");
                const tkCmp = (chk.getAttribute("data-comp-ticker") || "").trim().toUpperCase();
                const tbl = chk.closest("table.val-table");
                const scope = (tbl && tbl.getAttribute("data-vt-scope")) || "tab1";
                if (tkCmp && pWin.__compSyncBridge) {
                    pWin.__compSyncBridge(tkCmp, scope);
                }
                return;
            }

            const tdCell = e.target && e.target.closest ? e.target.closest("table.val-table tbody tr td") : null;
            if (tdCell && tdCell.cellIndex === 0) {
                const innerChk = tdCell.querySelector(".comp-chk-btn");
                if (innerChk) {
                    e.preventDefault();
                    e.stopPropagation();
                    innerChk.classList.toggle("checked");
                    innerChk.setAttribute("aria-checked", innerChk.classList.contains("checked") ? "true" : "false");
                    const tkCmp = (innerChk.getAttribute("data-comp-ticker") || "").trim().toUpperCase();
                    const tbl = innerChk.closest("table.val-table");
                    const scope = (tbl && tbl.getAttribute("data-vt-scope")) || "tab1";
                    if (tkCmp && pWin.__compSyncBridge) {
                        pWin.__compSyncBridge(tkCmp, scope);
                    }
                }
                return;
            }

            if (e.target && e.target.closest && e.target.closest("a, button, input, select, textarea, .col-resizer, .rank-action-btn, .raiox-blocks-host, .raiox-indent-host")) return;
            const rowRx = e.target && e.target.closest ? e.target.closest("table.val-table tbody tr[data-raiox-ticker]") : null;
            if (rowRx) {
                const selTxt = pWin.getSelection ? pWin.getSelection().toString() : "";
                if (selTxt && selTxt.length > 0) return;
                e.preventDefault();
                e.stopPropagation();
                const tickerRx = (rowRx.getAttribute("data-raiox-ticker") || "").trim().toUpperCase();
                const tbl = rowRx.closest("table.val-table");
                const scope = (tbl && tbl.getAttribute("data-vt-scope")) || "tab1";
                if (tickerRx && pWin.__raioxSyncBridge) {
                    pWin.__raioxSyncBridge(tickerRx, scope);
                }
            }
        };

        if (!pWin.__raioxClickHandlerAttached) {
            pWin.__raioxClickHandlerAttached = true;
            pDoc.addEventListener("click", function(e) {
                if (pWin.__valTableClickImpl) pWin.__valTableClickImpl(e);
            }, true);
        }
    })();
    </script>
    """.replace("__USE_PARENT__", "false" if _usa_st_html else "true")

    if _usa_st_html:
        st.html(_js_tabela, unsafe_allow_javascript=True)
    else:
        components.html(_js_tabela, height=0)
with slot_topo_abas:
    st.markdown("<span class='topo-abas-anchor' style='display:none;'></span>", unsafe_allow_html=True)
    _lbl_carteira_tab = f"{len(posicoes_carteira)}" if usuario_atual else "Login"
    tab1, tab2, tab3 = st.tabs([
        f"📊 Tabela & Raio-X :blue-background[({len(resultados)} ativos)]",
        "⚖️ Comparar Ativos",
        f"🔒 Minha Carteira :red-background[({_lbl_carteira_tab})]",
    ])

# ==================== ABA 1: TABELA, RAIO-X, RANKING E NOTÍCIAS ====================
with tab1:
    _yield_hdr = yield_bazin_din
    _pos_hdr = posicoes_carteira
    _favs_hdr = len(st.session_state.get("favoritos", []))
    _cart_hdr_val = f"{len(_pos_hdr)} ativos" if usuario_atual else "Login / Nuvem"
    _cart_hdr_sub = "Carteira sincronizada" if usuario_atual else "Protegida por Login"

    c_hdr_esq, c_hdr_dir = st.columns([1.0, 1.0], vertical_alignment="top")
    with c_hdr_esq:
        st.markdown(
            "<div style='display:flex; flex-direction:column; gap:14px;'>"
            "<div style='display:flex; align-items:center; gap:14px;'>"
            "<div style='width:54px; height:54px; border-radius:14px; background:linear-gradient(135deg, rgba(37,99,235,0.28) 0%, rgba(16,185,129,0.28) 100%); "
            "border:1px solid rgba(59,130,246,0.45); box-shadow:0 4px 16px rgba(37,99,235,0.18); display:flex; align-items:center; justify-content:center; font-size:26px; flex-shrink:0;'>📈</div>"
            "<div>"
            "<div style='font-size:28px; font-weight:800; color:#f8fafc; line-height:1.12; letter-spacing:-0.3px;'>Painel Completo da B3</div>"
            "<div style='font-size:23px; font-weight:800; color:#e2e8f0; line-height:1.18;'><span style='color:#60a5fa;'>Valuation</span>, Raio-X &amp; Carteira</div>"
            "</div>"
            "</div>"
            "<div style='display:flex; align-items:flex-start; gap:9px; font-size:13px; line-height:1.45; color:rgba(226,232,240,0.82);'>"
            "<span style='font-size:15px; line-height:1.2;'>🎯</span>"
            "<span>Busca ao vivo, Setor BESST, Favoritos por usuário, gráfico interativo, balanço anual CVM, notícias e carteira protegida por login.</span>"
            "</div>"
            "<div style='display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px;'>"
            "<div style='background:linear-gradient(145deg, rgba(37,99,235,0.20) 0%, rgba(11,22,46,0.95) 100%); border:1px solid rgba(59,130,246,0.46); border-radius:12px; padding:13px 15px; display:flex; align-items:center; gap:12px;'>"
            "<div style='width:42px; height:42px; border-radius:10px; background:rgba(59,130,246,0.20); border:1px solid rgba(96,165,250,0.55); display:flex; align-items:center; justify-content:center; font-size:20px; flex-shrink:0;'>📊</div>"
            "<div style='min-width:0;'>"
            "<div style='font-size:11.5px; color:rgba(226,232,240,0.78);'>Ativos B3 Monitorados</div>"
            f"<div style='font-size:20px; font-weight:800; color:#f8fafc; line-height:1.15; margin:2px 0;'>{len(todos_ativos)} ativos</div>"
            "<div style='font-size:11px; color:#60a5fa; font-weight:600;'>Fundamentus · CVM · Yahoo</div>"
            "</div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(16,185,129,0.20) 0%, rgba(10,28,20,0.95) 100%); border:1px solid rgba(34,197,94,0.46); border-radius:12px; padding:13px 15px; display:flex; align-items:center; gap:12px;'>"
            "<div style='width:42px; height:42px; border-radius:10px; background:rgba(34,197,94,0.20); border:1px solid rgba(74,222,128,0.55); display:flex; align-items:center; justify-content:center; font-size:20px; flex-shrink:0;'>🪙</div>"
            "<div style='min-width:0;'>"
            "<div style='font-size:11.5px; color:rgba(226,232,240,0.78);'>Bazin Dinâmico (Yield)</div>"
            f"<div style='font-size:20px; font-weight:800; color:#4ade80; line-height:1.15; margin:2px 0;'>{fmt_num(_yield_hdr * 100.0, 2)}% a.a.</div>"
            "<div style='font-size:11px; color:#86efac; font-weight:600;'>Yield mínimo de renda</div>"
            "</div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(168,85,247,0.20) 0%, rgba(20,14,36,0.95) 100%); border:1px solid rgba(168,85,247,0.46); border-radius:12px; padding:13px 15px; display:flex; align-items:center; gap:12px;'>"
            "<div style='width:42px; height:42px; border-radius:10px; background:rgba(168,85,247,0.20); border:1px solid rgba(192,132,252,0.55); display:flex; align-items:center; justify-content:center; font-size:20px; flex-shrink:0;'>⭐</div>"
            "<div style='min-width:0;'>"
            "<div style='font-size:11.5px; color:rgba(226,232,240,0.78);'>Ações Favoritas</div>"
            f"<div style='font-size:20px; font-weight:800; color:#f8fafc; line-height:1.15; margin:2px 0;'>{_favs_hdr} salvas</div>"
            "<div style='font-size:11px; color:#c084fc; font-weight:600;'>Lista rápida personalizada</div>"
            "</div>"
            "</div>"
            "<div style='background:linear-gradient(145deg, rgba(245,158,11,0.18) 0%, rgba(26,20,10,0.95) 100%); border:1px solid rgba(245,158,11,0.46); border-radius:12px; padding:13px 15px; display:flex; align-items:center; gap:12px;'>"
            "<div style='width:42px; height:42px; border-radius:10px; background:rgba(245,158,11,0.20); border:1px solid rgba(251,191,36,0.55); display:flex; align-items:center; justify-content:center; font-size:20px; flex-shrink:0;'>💼</div>"
            "<div style='min-width:0;'>"
            "<div style='font-size:11.5px; color:rgba(226,232,240,0.78);'>Minha Carteira</div>"
            f"<div style='font-size:20px; font-weight:800; color:#fbbf24; line-height:1.15; margin:2px 0;'>{html.escape(_cart_hdr_val)}</div>"
            f"<div style='font-size:11px; color:#fcd34d; font-weight:600;'>🛡️ {html.escape(_cart_hdr_sub)}</div>"
            "</div>"
            "</div>"
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )
    with c_hdr_dir:
        render_widget_ibov_google()

    if _aviso_cob_setor:
        st.warning(_aviso_cob_setor)

    if resultados:
        _ch_sc_pre = MODO_SCORE_OPCOES.get(st.session_state["tab1_modo_score_val"], "score_geral")
        _res_pre_ord = sorted(
            resultados,
            key=lambda x: (1 if x.get("_rankeado") else 0, _score_ordem(x, _ch_sc_pre), _score_ordem(x, "score_lp"), _score_ordem(x, "score_geral")),
            reverse=True,
        )
        _lista_pre = [
            {**r, "score_ativo": r[_ch_sc_pre], **({"_ord_score_ativo": _score_ordem(r, _ch_sc_pre)} if not r.get("_rankeado") else {})}
            for r in _res_pre_ord
        ]
        _ver_pre = st.session_state["tab1_filtro_veredito_val"]
        if _ver_pre:
            _ver_pref = tuple(" ".join(v.split()[:2]) for v in _ver_pre)
            _lista_pre = [r for r in _lista_pre if str(r.get("veredito", "")).startswith(_ver_pref)]
        _rst_id_pre = st.session_state.get("tab1_busca_reset", 0)
        _q_key_pre = "busca_live" if _rst_id_pre == 0 else f"busca_live_{_rst_id_pre}"
        _q_val_pre = st.session_state.get(_q_key_pre, "" if _rst_id_pre > 0 else st.query_params.get("q", ""))
        if _q_val_pre and str(_q_val_pre).strip():
            _termo_pre = str(_q_val_pre).strip().upper()
            _lista_pre = [r for r in _lista_pre if _termo_pre in r["ticker"] or _termo_pre in r["nome"].upper()]
        _ch_ord_pre = _TAB1_ORD_OPCOES[st.session_state["tab1_ord_col"]]
        _rev_pre = st.session_state["tab1_ord_dir"].startswith("Decrescente")
        _rk_pre_exists = any(r.get("_rankeado") for r in _lista_pre)
        if _ch_ord_pre in ("score_ativo", "score_geral", "score_lp", "score_cp") and _rk_pre_exists:
            _ord_pre = sort_resultados([r for r in _lista_pre if r.get("_rankeado")], _ch_ord_pre, _rev_pre) + sort_resultados([r for r in _lista_pre if not r.get("_rankeado")], _ch_ord_pre, _rev_pre)
        else:
            _ord_pre = sort_resultados(_lista_pre, _ch_ord_pre, _rev_pre)
        _maxl_pre = int(st.session_state["tab1_max_linhas"])
        _exibir_pre = _ord_pre if _maxl_pre == 0 else _ord_pre[:_maxl_pre]

        exibir_tks_bg = list(dict.fromkeys(r["ticker"] for r in _exibir_pre))
        # Sem Rankear: só a carga leve (1 requisição por ativo). Com Rankear: completa + notícias + Investidor10.
        _sem_nw_bg = st.session_state.get("rankear_sem_news_tickers", set())
        tks_rk_bg = [t for t in exibir_tks_bg if t in rankear_tickers]
        tks_nw_bg = [t for t in tks_rk_bg if t not in _sem_nw_bg]
        tks_leve_bg = [t for t in exibir_tks_bg if t not in rankear_tickers]

        n_miss_leve = sum(
            1 for t in tks_leve_bg
            if _CACHE_YF_LEVE.get(t) is _CACHE_MISS and _CACHE_YF.get(t) is _CACHE_MISS
        )
        n_miss_yf = sum(1 for t in tks_rk_bg if _CACHE_YF.get(t) is _CACHE_MISS)
        n_miss_nw = sum(1 for t in tks_nw_bg if _CACHE_NEWS.get(t) is _CACHE_MISS)
        n_miss_i10 = sum(1 for t in tks_rk_bg if _CACHE_I10.get(t) is _CACHE_MISS)
        n_miss_total = n_miss_leve + n_miss_yf + n_miss_nw + n_miss_i10

        req_sig_bg = (tuple(tks_leve_bg), tuple(tks_rk_bg), tuple(tks_nw_bg))
        bg_estado = st.session_state.get("bg_estado", "idle")
        bg_paused_sig = st.session_state.get("bg_paused_sig")
        cur_job_bg = st.session_state.get("_bg_job")

        if n_miss_total == 0:
            if cur_job_bg is not None and not cur_job_bg.done:
                cur_job_bg.stop()
            st.session_state["bg_estado"] = "idle"
            st.session_state.pop("bg_paused_sig", None)
            st.session_state.pop("_bg_job", None)
        elif bg_estado in ("pausado", "parado") and bg_paused_sig == req_sig_bg:
            if cur_job_bg is not None and not cur_job_bg.done:
                cur_job_bg.stop()
            if bg_estado == "pausado":
                total_etp_p = len(tks_leve_bg) + (len(tks_rk_bg) * 2) + len(tks_nw_bg)
                feitos_etp_p = total_etp_p - n_miss_total
                with st.container(border=True):
                    c_ps1, c_ps2, c_ps3 = st.columns([3.0, 1.0, 1.0], vertical_alignment="center")
                    with c_ps1:
                        st.markdown(f"⏸️ **Pesquisa pausada** — **{feitos_etp_p}/{total_etp_p}** etapas em cache.")
                    with c_ps2:
                        if st.button("▶️ Retomar", key="bg_btn_resume", type="primary", use_container_width=True):
                            st.session_state["bg_estado"] = "running"
                            st.session_state.pop("bg_paused_sig", None)
                            st.rerun()
                    with c_ps3:
                        if st.button("⏹️ Parar", key="bg_btn_paused_stop", use_container_width=True):
                            st.session_state["bg_estado"] = "parado"
                            st.session_state["bg_aviso_parado_oculto"] = False
                            if st.session_state.get("rankear_tickers"):
                                _sem_nw_sp = st.session_state.get("rankear_sem_news_tickers", set())
                                st.session_state["rankear_tickers"] = {
                                    t for t in st.session_state["rankear_tickers"]
                                    if _CACHE_YF.get(t) is not _CACHE_MISS
                                    and (_CACHE_NEWS.get(t) is not _CACHE_MISS or t in _sem_nw_sp)
                                }
                            st.rerun()
            elif not st.session_state.get("bg_aviso_parado_oculto"):
                with st.container(border=True):
                    c_sp1, c_sp2, c_sp3 = st.columns([3.0, 1.1, 0.8], vertical_alignment="center")
                    with c_sp1:
                        st.markdown("⏹️ **Pesquisa interrompida.** Você pode navegar normalmente pelos ativos já carregados.")
                    with c_sp2:
                        if st.button("▶️ Retomar restantes", key="bg_btn_stopped_resume", use_container_width=True):
                            st.session_state["bg_estado"] = "running"
                            st.session_state.pop("bg_paused_sig", None)
                            st.session_state["bg_aviso_parado_oculto"] = False
                            st.rerun()
                    with c_sp3:
                        if st.button("✖️ Ocultar", key="bg_btn_stopped_dismiss", use_container_width=True):
                            st.session_state["bg_aviso_parado_oculto"] = True
                            st.rerun()
        else:
            st.session_state["bg_estado"] = "running"
            st.session_state.pop("bg_paused_sig", None)
            precisa_novo = (
                cur_job_bg is None
                or cur_job_bg.sig != req_sig_bg
                or cur_job_bg.cancelled
                or (cur_job_bg.done and st.session_state.get("_bg_applied_job_id") == cur_job_bg.job_id)
            )
            if precisa_novo:
                if cur_job_bg is not None:
                    cur_job_bg.stop()
                cur_job_bg = _BackgroundLoader(req_sig_bg, tks_rk_bg, tks_nw_bg, tks_rk_bg, tks_leve_bg)
                cur_job_bg.start()
                st.session_state["_bg_job"] = cur_job_bg
                st.session_state["_bg_rendered_itens"] = 0
            _frag_progresso_bg()

        _aviso_nw_rec = st.session_state.get("news_aviso_recente")
        if _aviso_nw_rec:
            _tks_av_nw = _aviso_nw_rec.get("tickers") or []
            _ts_av_nw = _aviso_nw_rec.get("ts")
            if _ts_av_nw and (time.time() - float(_ts_av_nw)) < TTL_NOTICIAS:
                _dt_av_str = datetime.fromtimestamp(float(_ts_av_nw), tz=BRT).strftime("%d/%m/%Y às %H:%M:%S")
                _idade_min_av = max(0, int((time.time() - float(_ts_av_nw)) // 60))
                _h_av, _m_av = divmod(_idade_min_av, 60)
                _idade_av_txt = f"{_h_av}h {_m_av:02d}min" if _h_av else f"{_m_av}min"
                with st.container(border=True):
                    c_nw_av1, c_nw_av2 = st.columns([3.0, 1.15], vertical_alignment="center")
                    with c_nw_av1:
                        st.markdown(
                            f"🕒 **Notícias mantidas do cache** — A última atualização das notícias antes deste pedido aconteceu em "
                            f"**{_dt_av_str} BRT** (há **{_idade_av_txt}**, menos de 3 horas atrás)."
                        )
                    with c_nw_av2:
                        if st.button(
                            "🔄 Atualizar Notícias",
                            key="btn_atualizar_noticias_top",
                            use_container_width=True,
                            help="Recarregar as notícias agora mesmo tendo sido atualizadas há menos de 3 horas.",
                        ):
                            _forcar_atualizacao_noticias(_tks_av_nw or None)
                            st.session_state.pop("news_aviso_recente", None)
                            st.rerun()
            else:
                st.session_state.pop("news_aviso_recente", None)
    if not resultados:
        st.info("Nenhum ativo encontrado no filtro atual.")
    else:
        if "tab1_modo_score_tab" not in st.session_state:
            st.session_state["tab1_modo_score_tab"] = st.session_state["tab1_modo_score_val"]
        if "tab1_modo_score_rank" not in st.session_state:
            st.session_state["tab1_modo_score_rank"] = st.session_state["tab1_modo_score_val"]
        if "tab1_filtro_ver_tab" not in st.session_state:
            st.session_state["tab1_filtro_ver_tab"] = list(st.session_state["tab1_filtro_veredito_val"])
        if "tab1_filtro_ver_rank" not in st.session_state:
            st.session_state["tab1_filtro_ver_rank"] = list(st.session_state["tab1_filtro_veredito_val"])

        def _sync_modo_tab():
            val = st.session_state["tab1_modo_score_tab"]
            st.session_state["tab1_modo_score_val"] = val
            st.session_state["tab1_modo_score_rank"] = val
            st.query_params["modo"] = val

        def _sync_modo_rank():
            val = st.session_state["tab1_modo_score_rank"]
            st.session_state["tab1_modo_score_val"] = val
            st.session_state["tab1_modo_score_tab"] = val
            st.query_params["modo"] = val

        def _sync_ver_tab():
            val = list(st.session_state["tab1_filtro_ver_tab"])
            st.session_state["tab1_filtro_veredito_val"] = val
            st.session_state["tab1_filtro_ver_rank"] = val
            if val:
                st.query_params["ver"] = val
            elif "ver" in st.query_params:
                del st.query_params["ver"]

        def _marcar_ranking_ativo():
            st.session_state["_scroll_to_ranking"] = True
            st.session_state["_rank_expanded_once"] = True

        def _sync_ver_rank():
            val = list(st.session_state["tab1_filtro_ver_rank"])
            st.session_state["tab1_filtro_veredito_val"] = val
            st.session_state["tab1_filtro_ver_tab"] = val
            _marcar_ranking_ativo()
            if val:
                st.query_params["ver"] = val
            elif "ver" in st.query_params:
                del st.query_params["ver"]

        modo_score_lbl = st.session_state["tab1_modo_score_val"]
        filtro_vereditos = st.session_state["tab1_filtro_veredito_val"]
        st.query_params["modo"] = modo_score_lbl
        if filtro_vereditos:
            st.query_params["ver"] = filtro_vereditos
        elif "ver" in st.query_params:
            del st.query_params["ver"]
        chave_score_ativo = MODO_SCORE_OPCOES.get(modo_score_lbl, "score_geral")

        resultados_tab_ord = sorted(
            resultados,
            key=lambda x: (1 if x.get("_rankeado") else 0, _score_ordem(x, chave_score_ativo), _score_ordem(x, "score_lp"), _score_ordem(x, "score_geral")),
            reverse=True,
        )
        idx_rk_tab = 0
        resultados_tab = []
        for r in resultados_tab_ord:
            if r.get("_rankeado"):
                idx_rk_tab += 1
                pos_rk_tab = idx_rk_tab
            else:
                pos_rk_tab = None
            item_tab = {**r, "pos_ranking": pos_rk_tab, "score_ativo": r[chave_score_ativo]}
            if not r.get("_rankeado"):
                item_tab["_ord_score_ativo"] = _score_ordem(r, chave_score_ativo)
            resultados_tab.append(item_tab)
        if filtro_vereditos:
            ver_prefixos = tuple(" ".join(v.split()[:2]) for v in filtro_vereditos)
            resultados_tab = [r for r in resultados_tab if str(r.get("veredito", "")).startswith(ver_prefixos)]

        resultados_rankeados_tab = [r for r in resultados_tab if r.get("_rankeado")]
        itens_ia_aud = resultados_rankeados_tab if resultados_rankeados_tab else resultados_tab[:30]
        _job_rel = st.session_state.get("_bg_job")
        relatorio_ia_txt = gerar_relatorio_auditoria_ia_v2(
            itens_ia_aud,
            {
                "modo_ativo": modo_score_lbl,
                "listas": filtro_listas,
                "setores": filtro_setores,
                "liq": liq_label,
                "vereditos": filtro_vereditos,
                "busca": busca_tickers.strip(),
                "universo_total": len(todos_ativos),
                "filtrados_total": len(resultados_tab),
                "rankeados_total": len(resultados_rankeados_tab),
                "bg_estado": st.session_state.get("bg_estado", "idle"),
                "bg_snap": _job_rel.snapshot() if _job_rel is not None else None,
                "yield_bazin": yield_bazin_din * 100.0,
                "ibov_30d": ibov_ret_30d_global,
            },
        )
        pass
        _payload_ia_js = (
            json.dumps(relatorio_ia_txt, ensure_ascii=False)
            .replace("</", "<\\/")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
        _html_bolinha_ia = f"""
        <!DOCTYPE html>
        <html>
        <body style="margin:0;padding:0;background:transparent;overflow:hidden;font-family:system-ui,-apple-system,sans-serif;">
        <div style="display:flex; flex-direction:column; align-items:center; justify-content:center; gap:4px; margin-top:2px;">
          <button id="btn-copiar-ia-b3" type="button"
            title="Copiar análise completa dos {len(itens_ia_aud)} ativos (Geral, LP e CP) para auditar em IA"
            style="width:36px; height:36px; border-radius:50%; border:1.5px solid rgba(255,255,255,0.18);
                   background:#27272a;
                   color:#f4f4f5; font-size:16px; cursor:pointer; display:inline-flex;
                   align-items:center; justify-content:center; box-shadow:0 2px 8px rgba(0,0,0,0.35);
                   transition:transform 0.12s ease, background 0.15s ease, border-color 0.15s ease;">
            🤖
          </button>
          <span id="lbl-copiar-ia-b3" style="font-size:11px; color:#4ade80; font-weight:600; min-height:14px; text-align:center;"></span>
        </div>
        <script>
        (function() {{
          const txt = {_payload_ia_js};
          const btn = document.getElementById("btn-copiar-ia-b3");
          const lbl = document.getElementById("lbl-copiar-ia-b3");
          if (!btn) return;
          btn.addEventListener("click", async function() {{
            let ok = false;
            try {{
              if (navigator && navigator.clipboard && navigator.clipboard.writeText) {{
                await navigator.clipboard.writeText(txt);
                ok = true;
              }}
            }} catch (e1) {{}}
            if (!ok) {{
              try {{
                const ta = document.createElement("textarea");
                ta.value = txt;
                ta.setAttribute("readonly", "");
                ta.style.position = "fixed";
                ta.style.left = "-9999px";
                ta.style.top = "0";
                document.body.appendChild(ta);
                ta.focus();
                ta.select();
                ta.setSelectionRange(0, txt.length);
                ok = document.execCommand("copy");
                document.body.removeChild(ta);
              }} catch (e2) {{}}
            }}
            if (!ok) {{
              try {{
                if (window.parent && window.parent.navigator && window.parent.navigator.clipboard && window.parent.navigator.clipboard.writeText) {{
                  await window.parent.navigator.clipboard.writeText(txt);
                  ok = true;
                }}
              }} catch (e3) {{}}
            }}
            if (!ok) {{
              try {{
                const pDoc = window.parent && window.parent.document;
                if (pDoc) {{
                  const taP = pDoc.createElement("textarea");
                  taP.value = txt;
                  taP.style.position = "fixed";
                  taP.style.left = "-9999px";
                  pDoc.body.appendChild(taP);
                  taP.focus();
                  taP.select();
                  ok = pDoc.execCommand("copy");
                  pDoc.body.removeChild(taP);
                }}
              }} catch (e4) {{}}
            }}
            if (ok) {{
              btn.textContent = "✓";
              btn.style.background = "linear-gradient(135deg, #16a34a, #22c55e)";
              btn.style.borderColor = "#4ade80";
              if (lbl) {{
                lbl.style.color = "#4ade80";
                lbl.textContent = "Copiado ({len(itens_ia_aud)} ativos)!";
              }}
              setTimeout(function() {{
                btn.textContent = "🤖";
                btn.style.background = "#27272a";
                btn.style.borderColor = "rgba(255,255,255,0.18)";
                if (lbl) lbl.textContent = "";
              }}, 2800);
            }} else if (lbl) {{
              lbl.style.color = "#f87171";
              lbl.textContent = "Erro ao copiar";
            }}
          }});
        }})();
        </script>
        </body>
        </html>
        """
        with slot_copiar_ia:
            components.html(_html_bolinha_ia, height=54)

        def _ao_clicar_comparar_tabela():
            raw_c = st.session_state.get("comp_bridge", "").strip().upper()
            st.session_state["comp_bridge"] = ""
            if not raw_c:
                return
            tk_c = raw_c.split("|")[0].strip()
            if not tk_c:
                return
            sel_c = list(st.session_state.get("comp_selecionados", []))
            if tk_c in sel_c:
                sel_c.remove(tk_c)
            else:
                sel_c.append(tk_c)
            st.session_state["comp_selecionados"] = sel_c
            st.session_state["ms_comp"] = sel_c

        def _ao_clicar_rankear_tabela():
            raw_rk = st.session_state.get("rank_bridge", "").strip()
            st.session_state["rank_bridge"] = ""
            if not raw_rk:
                return
            st.session_state["_abrir_modal_rankear"] = True

        st.text_input(
            "comp_bridge_input",
            key="comp_bridge",
            label_visibility="collapsed",
            on_change=_ao_clicar_comparar_tabela,
        )
        st.text_input(
            "rank_bridge_input",
            key="rank_bridge",
            label_visibility="collapsed",
            on_change=_ao_clicar_rankear_tabela,
        )
        if st.session_state.pop("_abrir_modal_rankear", False):
            modal_confirmar_rankear(list(st.session_state.get("_tab1_exibir_tickers", [])))
        st.markdown(_CSS_TABELA_RAIOX, unsafe_allow_html=True)

        if len(resultados_rankeados_tab) >= 2:
            with st.expander("📡 Radar de Destaques Rápidos — clique para minimizar/maximizar", expanded=True):
                # Card 1: Líder de Atratividade
                lider_atr = resultados_rankeados_tab[0]
                logo_c1 = html_logo_ativo(lider_atr["ticker"], lider_atr.get("logo_i10", ""), size=46, radius=9, bg_monogram="rgba(16,185,129,0.22)")
                card_r1 = (
                    "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                    "border:1px solid rgba(16,185,129,0.55); "
                    "background:linear-gradient(145deg, rgba(16,185,129,0.16) 0%, rgba(10,22,18,0.90) 58%, rgba(7,14,11,0.96) 100%); "
                    "display:flex; flex-direction:column; justify-content:space-between; gap:10px;'>"
                    "<div style='min-height:26px; display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:nowrap;'>"
                    "<div style='display:flex; align-items:center; gap:7px; min-width:0;'>"
                    "<span style='font-size:16px; line-height:1;'>🏆</span>"
                    "<span style='background:rgba(16,185,129,0.22); border:1px solid rgba(16,185,129,0.45); color:#34d399; "
                    "border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;'>Líder de Atratividade</span>"
                    "</div>"
                    f"<div style='flex-shrink:0; display:flex; align-items:center;'>{badge_veredito_html(lider_atr.get('veredito', ''))}</div>"
                    "</div>"
                    "<div style='min-height:48px; display:flex; justify-content:space-between; align-items:center; gap:10px;'>"
                    "<div style='min-width:0;'>"
                    f"<div style='font-size:21px; font-weight:800; color:#f8fafc; line-height:1.15;'>{lider_atr['ticker']}</div>"
                    f"<div style='font-size:12px; color:rgba(226,232,240,0.75); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-top:2px;' title='{html.escape(lider_atr['nome'])}'>{html.escape(lider_atr['nome'])}</div>"
                    "</div>"
                    f"{logo_c1}"
                    "</div>"
                    "<div style='min-height:42px; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); padding-top:8px; border-top:1px solid rgba(255,255,255,0.08); align-items:center;'>"
                    "<div style='border-right:1px solid rgba(255,255,255,0.12); padding-right:10px;'>"
                    "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📈 Cotação</div>"
                    f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>R$ {fmt_num(lider_atr['cotacao'])}</div>"
                    "</div>"
                    "<div style='padding-left:12px;'>"
                    "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>⭐ Score Ativo</div>"
                    f"<div style='font-size:14.5px; font-weight:800; color:#34d399; margin-top:2px; white-space:nowrap;'>{fmt_num(lider_atr['score_ativo'], 1)}/100</div>"
                    "</div>"
                    "</div>"
                    "</div>"
                )

                # Card 2: Maior DY Sustentável
                cands_dy = [
                    r for r in resultados_rankeados_tab
                    if float(r.get("dy_12m") or 0.0) > 0.0
                    and not r.get("eh_value_trap")
                    and (r.get("roe") is not None and float(r["roe"]) > 10.0)
                    and (
                        (r.get("marg_liq") is not None and float(r["marg_liq"]) > 0.0)
                        or (r.get("eh_banco_seg") and (r.get("marg_liq") is None or float(r["marg_liq"]) == 0.0) and (r.get("pl") is None or float(r["pl"]) > 0.0))
                    )
                ]
                if cands_dy:
                    top_dy = max(cands_dy, key=lambda x: float(x["dy_12m"]))
                    bz_dy = top_dy.get("pt_bazin")
                    bz_txt = f"R$ {fmt_num(bz_dy)}" if (bz_dy and bz_dy > 0) else "—"
                    logo_c2 = html_logo_ativo(top_dy["ticker"], top_dy.get("logo_i10", ""), size=46, radius=9, bg_monogram="rgba(245,158,11,0.22)")
                    card_r2 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(245,158,11,0.55); "
                        "background:linear-gradient(145deg, rgba(245,158,11,0.16) 0%, rgba(24,18,8,0.90) 58%, rgba(15,11,6,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between; gap:10px;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'>"
                        "<span style='font-size:16px; line-height:1;'>🪙</span>"
                        "<span style='background:rgba(245,158,11,0.22); border:1px solid rgba(245,158,11,0.45); color:#fbbf24; "
                        "border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700; white-space:nowrap;'>Maior DY Sustentável</span>"
                        "</div>"
                        "<div style='min-height:48px; display:flex; justify-content:space-between; align-items:center; gap:10px;'>"
                        "<div style='min-width:0;'>"
                        f"<div style='font-size:21px; font-weight:800; color:#f8fafc; line-height:1.15;'>{top_dy['ticker']}</div>"
                        f"<div style='font-size:12px; color:rgba(226,232,240,0.75); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-top:2px;' title='{html.escape(top_dy['nome'])}'>{html.escape(top_dy['nome'])}</div>"
                        "</div>"
                        f"{logo_c2}"
                        "</div>"
                        "<div style='min-height:42px; display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); padding-top:8px; border-top:1px solid rgba(255,255,255,0.08); align-items:center;'>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding-right:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📈 Cotação</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>R$ {fmt_num(top_dy['cotacao'])}</div>"
                        "</div>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding:0 6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>DY 12 meses</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#fbbf24; margin-top:2px; white-space:nowrap;'>{fmt_num(top_dy['dy_12m'], 2)}%</div>"
                        "</div>"
                        "<div style='padding-left:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>🎯 Teto Bazin</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>{bz_txt}</div>"
                        "</div>"
                        "</div>"
                        "</div>"
                    )
                else:
                    card_r2 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(245,158,11,0.45); "
                        "background:linear-gradient(145deg, rgba(245,158,11,0.12) 0%, rgba(24,18,8,0.90) 60%, rgba(15,11,6,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'><span style='font-size:16px;'>🪙</span>"
                        "<span style='background:rgba(245,158,11,0.22); border:1px solid rgba(245,158,11,0.45); color:#fbbf24; border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700;'>Maior DY Sustentável</span></div>"
                        "<div style='font-size:12px; opacity:0.78;'>Sem ativo elegível com ROE &gt; 10% e DY &gt; 0% neste filtro.</div>"
                        "<div></div></div>"
                    )

                # Card 3: Oportunidade Técnica (Sobrevendida)
                cands_ifr = [
                    r for r in resultados_rankeados_tab
                    if r.get("ifr_14") is not None
                    and not r.get("eh_value_trap")
                    and (r.get("roe") is not None and float(r["roe"]) > 0.0)
                    and (r.get("pl") is None or float(r["pl"]) > 0.0)
                    and float(r.get("score_lp") or 0.0) >= 50.0
                ]
                if not cands_ifr:
                    cands_ifr = [
                        r for r in resultados_rankeados_tab
                        if r.get("ifr_14") is not None
                        and not r.get("eh_value_trap")
                        and (r.get("roe") is None or float(r["roe"]) > 0.0)
                    ]
                if cands_ifr:
                    top_ifr = min(cands_ifr, key=lambda x: float(x["ifr_14"]))
                    d200_i = top_ifr.get("dist_mm200_pct")
                    d200_s = f"{d200_i:+.1f}%" if d200_i is not None else "—"
                    cor_d200 = "#4ade80" if (d200_i is not None and d200_i >= 0) else "#fb923c"
                    logo_c3 = html_logo_ativo(top_ifr["ticker"], top_ifr.get("logo_i10", ""), size=46, radius=9, bg_monogram="rgba(168,85,247,0.22)")
                    card_r3 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(168,85,247,0.58); "
                        "background:linear-gradient(145deg, rgba(168,85,247,0.16) 0%, rgba(20,12,28,0.90) 58%, rgba(13,9,19,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between; gap:10px;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'>"
                        "<span style='font-size:16px; line-height:1;'>⚡</span>"
                        "<span style='background:rgba(168,85,247,0.22); border:1px solid rgba(168,85,247,0.48); color:#c084fc; "
                        "border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700; white-space:nowrap;'>Oportunidade Técnica</span>"
                        "</div>"
                        "<div style='min-height:48px; display:flex; justify-content:space-between; align-items:center; gap:10px;'>"
                        "<div style='min-width:0;'>"
                        f"<div style='font-size:21px; font-weight:800; color:#f8fafc; line-height:1.15;'>{top_ifr['ticker']}</div>"
                        f"<div style='font-size:12px; color:rgba(226,232,240,0.75); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-top:2px;' title='{html.escape(top_ifr['nome'])}'>{html.escape(top_ifr['nome'])}</div>"
                        "</div>"
                        f"{logo_c3}"
                        "</div>"
                        "<div style='min-height:42px; display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); padding-top:8px; border-top:1px solid rgba(255,255,255,0.08); align-items:center;'>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding-right:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📈 Cotação</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>R$ {fmt_num(top_ifr['cotacao'])}</div>"
                        "</div>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding:0 6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📊 IFR (14d)</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>{fmt_num(top_ifr['ifr_14'], 1)}</div>"
                        "</div>"
                        "<div style='padding-left:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📉 Dist. MM200</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:{cor_d200}; margin-top:2px; white-space:nowrap;'>{d200_s}</div>"
                        "</div>"
                        "</div>"
                        "</div>"
                    )
                else:
                    card_r3 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(168,85,247,0.45); "
                        "background:linear-gradient(145deg, rgba(168,85,247,0.12) 0%, rgba(20,12,28,0.90) 60%, rgba(13,9,19,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'><span style='font-size:16px;'>⚡</span>"
                        "<span style='background:rgba(168,85,247,0.22); border:1px solid rgba(168,85,247,0.48); color:#c084fc; border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700;'>Oportunidade Técnica</span></div>"
                        "<div style='font-size:12px; opacity:0.78;'>Indicadores técnicos não carregados para este filtro.</div>"
                        "<div></div></div>"
                    )

                # Card 4: Maior Desconto Graham
                cands_gr = []
                for r_g in resultados_rankeados_tab:
                    if r_g.get("eh_value_trap"):
                        continue
                    ms_g = calc_ms(r_g.get("graham"), r_g["cotacao"])
                    if ms_g is not None and ms_g > 0.0:
                        cands_gr.append((ms_g, r_g))
                if cands_gr:
                    ms_best, top_gr = max(cands_gr, key=lambda pair: pair[0])
                    logo_c4 = html_logo_ativo(top_gr["ticker"], top_gr.get("logo_i10", ""), size=46, radius=9, bg_monogram="rgba(56,189,248,0.22)")
                    card_r4 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(56,189,248,0.58); "
                        "background:linear-gradient(145deg, rgba(56,189,248,0.16) 0%, rgba(10,20,30,0.90) 58%, rgba(7,13,20,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between; gap:10px;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'>"
                        "<span style='font-size:16px; line-height:1;'>💎</span>"
                        "<span style='background:rgba(56,189,248,0.20); border:1px solid rgba(56,189,248,0.45); color:#38bdf8; "
                        "border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700; white-space:nowrap;'>Maior Desconto Graham</span>"
                        "</div>"
                        "<div style='min-height:48px; display:flex; justify-content:space-between; align-items:center; gap:10px;'>"
                        "<div style='min-width:0;'>"
                        f"<div style='font-size:21px; font-weight:800; color:#f8fafc; line-height:1.15;'>{top_gr['ticker']}</div>"
                        f"<div style='font-size:12px; color:rgba(226,232,240,0.75); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-top:2px;' title='{html.escape(top_gr['nome'])}'>{html.escape(top_gr['nome'])}</div>"
                        "</div>"
                        f"{logo_c4}"
                        "</div>"
                        "<div style='min-height:42px; display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); padding-top:8px; border-top:1px solid rgba(255,255,255,0.08); align-items:center;'>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding-right:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>📈 Cotação</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>R$ {fmt_num(top_gr['cotacao'])}</div>"
                        "</div>"
                        "<div style='border-right:1px solid rgba(255,255,255,0.12); padding:0 6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>🏛️ Graham</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#f8fafc; margin-top:2px; white-space:nowrap;'>R$ {fmt_num(top_gr['graham'])}</div>"
                        "</div>"
                        "<div style='padding-left:6px;'>"
                        "<div style='font-size:11px; color:rgba(226,232,240,0.68); white-space:nowrap;'>✳️ Margem</div>"
                        f"<div style='font-size:14.5px; font-weight:800; color:#4ade80; margin-top:2px; white-space:nowrap;'>+{fmt_num(ms_best, 1)}%</div>"
                        "</div>"
                        "</div>"
                        "</div>"
                    )
                else:
                    card_r4 = (
                        "<div style='height:100%; box-sizing:border-box; border-radius:12px; padding:14px 16px; "
                        "border:1px solid rgba(56,189,248,0.45); "
                        "background:linear-gradient(145deg, rgba(56,189,248,0.12) 0%, rgba(10,20,30,0.90) 60%, rgba(7,13,20,0.96) 100%); "
                        "display:flex; flex-direction:column; justify-content:space-between;'>"
                        "<div style='min-height:26px; display:flex; align-items:center; gap:7px;'><span style='font-size:16px;'>💎</span>"
                        "<span style='background:rgba(56,189,248,0.20); border:1px solid rgba(56,189,248,0.45); color:#38bdf8; border-radius:999px; padding:2px 9px; font-size:11px; font-weight:700;'>Maior Desconto Graham</span></div>"
                        "<div style='font-size:12px; opacity:0.78;'>Nenhum ativo abaixo do valor de Graham neste filtro.</div>"
                        "<div></div></div>"
                    )

                st.markdown(
                    "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:14px; align-items:stretch; margin:2px 0 14px 0;'>"
                    f"{card_r1}{card_r2}{card_r3}{card_r4}"
                    "</div>",
                    unsafe_allow_html=True,
                )
            st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

        with st.expander(f"📋 Tabela Comparativa ({len(resultados_tab)} ativos no filtro) — clique para minimizar/maximizar | clique em qualquer linha para abrir/fechar o Raio-X", expanded=True):
            opcoes_ordenacao = {
                "Atratividade (Score Ativo)": "score_ativo",
                "Score Geral (80% LP + 20% CP)": "score_geral",
                "Score Longo Prazo (LP)": "score_lp",
                "Score Curto Prazo (CP)": "score_cp",
                "Margem de Segurança Consolidada (%)": "avg_ms",
                "IFR (14 dias)": "ifr_14",
                "Notícias 30d (News Score)": "news_score",
                "Cotação (R$)": "cotacao",
                "Dividend Yield 12m (%)": "dy_12m",
                "P/L": "pl",
                "P/VP": "pvp",
                "ROE (%)": "roe",
                "ROIC (%)": "roic",
                "Preço Teto Med. Aparada (5a)": "pt_med",
                "Preço Teto Projetivo": "pt_proj",
                "Preço-Teto Bazin Dinâmico": "pt_bazin",
                "Preço Justo Graham Adj.": "graham",
                "Ticker (A-Z)": "ticker",
            }
            ord_keys = list(opcoes_ordenacao.keys())
            if "tab1_ord_col" not in st.session_state or st.session_state["tab1_ord_col"] not in ord_keys:
                ord_url = st.query_params.get("ord", "")
                st.session_state["tab1_ord_col"] = ord_url if ord_url in ord_keys else ord_keys[0]
            dir_opcoes = ["Decrescente (Maior → Menor)", "Crescente (Menor → Maior)"]
            if "tab1_ord_dir" not in st.session_state or st.session_state["tab1_ord_dir"] not in dir_opcoes:
                dir_url = st.query_params.get("dir", "")
                if dir_url in dir_opcoes:
                    st.session_state["tab1_ord_dir"] = dir_url
                else:
                    st.session_state["tab1_ord_dir"] = dir_opcoes[1 if st.session_state["tab1_ord_col"] in ("P/L", "P/VP", "Ticker (A-Z)") else 0]
            if "tab1_max_linhas" not in st.session_state:
                try:
                    maxl_url = int(st.query_params.get("maxl", "50"))
                    st.session_state["tab1_max_linhas"] = max(0, min(1000, maxl_url))
                except Exception:
                    st.session_state["tab1_max_linhas"] = 50

            with st.container(border=True):
                st.markdown(
                    "<span class='painel-analise-host' style='display:none;'></span>"
                    + _CSS_PAINEL_ANALISE,
                    unsafe_allow_html=True,
                )

                c_pa_tit, c_pa_dic = st.columns([3.5, 1.0], vertical_alignment="center")
                with c_pa_tit:
                    st.markdown("<div style='font-size:13.5px; font-weight:700; letter-spacing:0.5px; line-height:1.2;'>MODO DE ANÁLISE</div>", unsafe_allow_html=True)
                with c_pa_dic:
                    st.markdown("<span class='painel-link-host' style='display:none;'></span>", unsafe_allow_html=True)
                    if st.button("📖 Dicionário", key="btn_dic_tab1"):
                        modal_dicionario()

                modos_ui = [
                    ("🏆 Geral", "🏆 Geral (Melhor Compra Equilibrada)"),
                    ("🏛️ Longo Prazo", "🏛️ Longo Prazo (Fundamentos & Dividendos)"),
                    ("⚡ Curto Prazo", "⚡ Curto Prazo (Timing & Catalisadores)"),
                ]
                cols_modo_ui = st.columns(3, gap="small")
                for idx_m, (col_m, (lbl_curto_m, lbl_full_m)) in enumerate(zip(cols_modo_ui, modos_ui)):
                    with col_m:
                        if idx_m == 0:
                            st.markdown("<span class='painel-modo-host' style='display:none;'></span>", unsafe_allow_html=True)
                        eh_modo_sel = (st.session_state["tab1_modo_score_val"] == lbl_full_m)
                        if st.button(
                            lbl_curto_m,
                            key=f"btn_modo_ui_{idx_m}",
                            type="primary" if eh_modo_sel else "secondary",
                            use_container_width=True,
                        ):
                            if not eh_modo_sel:
                                st.session_state["tab1_modo_score_val"] = lbl_full_m
                                st.session_state["tab1_modo_score_tab"] = lbl_full_m
                                st.session_state["tab1_modo_score_rank"] = lbl_full_m
                                st.query_params["modo"] = lbl_full_m
                                st.rerun()

                st.markdown("<div style='margin:2px 0; border-top:1px solid rgba(128,128,128,0.22);'></div>", unsafe_allow_html=True)

                c_busca, c_ver, c_ord1, c_ord2, c_ord3 = st.columns([1.35, 1.35, 1.25, 1.05, 0.8], vertical_alignment="bottom")
                with c_busca:
                    busca_reset_id = st.session_state.get("tab1_busca_reset", 0)
                    q_url = "" if busca_reset_id > 0 else st.query_params.get("q", "")
                    busca_key = "busca_live" if busca_reset_id == 0 else f"busca_live_{busca_reset_id}"
                    if "value" in inspect.signature(st_keyup).parameters:
                        busca_tabela = st_keyup("Buscar ativo", value=q_url, placeholder="🔍 PETR, BBAS...", debounce=200, key=busca_key)
                    else:
                        busca_tabela = st_keyup("Buscar ativo", placeholder="🔍 PETR, BBAS...", debounce=200, key=busca_key)
                with c_ver:
                    st.multiselect(
                        "Veredito",
                        options=VEREDITOS_OPCOES,
                        placeholder="Todos os vereditos",
                        key="tab1_filtro_ver_tab",
                        on_change=_sync_ver_tab,
                    )
                with c_ord1:
                    col_escolhida = st.selectbox(
                        "Ordenar por",
                        ord_keys,
                        key="tab1_ord_col",
                        format_func=lambda x: x.split(" (")[0],
                    )
                with c_ord2:
                    direcao = st.selectbox(
                        "Ordem",
                        dir_opcoes,
                        key="tab1_ord_dir",
                        format_func=lambda x: x.split(" (")[0],
                    )
                with c_ord3:
                    max_linhas = st.number_input("Exibir", min_value=0, max_value=1000, step=10, key="tab1_max_linhas")

                st.query_params["ord"] = col_escolhida
                st.query_params["dir"] = direcao
                st.query_params["maxl"] = str(int(max_linhas))
                if busca_tabela and busca_tabela.strip():
                    st.query_params["q"] = busca_tabela.strip()
                elif "q" in st.query_params:
                    del st.query_params["q"]

                lista_tab = resultados_tab
                if busca_tabela and busca_tabela.strip():
                    termo = busca_tabela.strip().upper()
                    lista_tab = [r for r in resultados_tab if termo in r["ticker"] or termo in r["nome"].upper()]

                chave_ord = opcoes_ordenacao[col_escolhida]
                reverso = direcao.startswith("Decrescente")
                if chave_ord in ("score_ativo", "score_geral", "score_lp", "score_cp") and resultados_rankeados_tab:
                    rk_part = sort_resultados([r for r in lista_tab if r.get("_rankeado")], chave_ord, reverso)
                    un_part = sort_resultados([r for r in lista_tab if not r.get("_rankeado")], chave_ord, reverso)
                    resultados_ordenados = rk_part + un_part
                else:
                    resultados_ordenados = sort_resultados(lista_tab, chave_ord, reverso)
                exibir = resultados_ordenados if max_linhas == 0 else resultados_ordenados[:int(max_linhas)]
                st.session_state["_tab1_exibir_tickers"] = [r["ticker"] for r in exibir]

                c_ft_cnt, c_ft_limp = st.columns([3.0, 1.2], vertical_alignment="center")
                with c_ft_cnt:
                    st.markdown(f"<div style='font-size:13px; opacity:0.75;'>{len(exibir)} de {len(lista_tab)} ativos</div>", unsafe_allow_html=True)
                with c_ft_limp:
                    st.markdown("<span class='painel-link-host' style='display:none;'></span>", unsafe_allow_html=True)
                    if st.button("Limpar filtros ↺", key="btn_limpar_filtros_tab1"):
                        st.session_state["tab1_busca_reset"] = st.session_state.get("tab1_busca_reset", 0) + 1
                        st.session_state["tab1_filtro_ver_tab"] = []
                        st.session_state["tab1_filtro_ver_rank"] = []
                        st.session_state["tab1_filtro_veredito_val"] = []
                        st.session_state["tab1_ord_col"] = ord_keys[0]
                        st.session_state["tab1_ord_dir"] = dir_opcoes[0]
                        st.session_state["tab1_max_linhas"] = 50
                        st.query_params["ord"] = ord_keys[0]
                        st.query_params["dir"] = dir_opcoes[0]
                        st.query_params["maxl"] = "50"
                        for qp_clr in ("q", "ver"):
                            if qp_clr in st.query_params:
                                del st.query_params[qp_clr]
                        st.rerun()

            mapa_res_tab = {r["ticker"]: r for r in resultados_tab}
            pass


            if not exibir:
                st.warning("Nenhum ativo corresponde à busca digitada na tabela.")
            else:
                comp_set = set(st.session_state.get("comp_selecionados", []))
                if comp_set:
                    c_info_cmp, c_btn_cmp = st.columns([4, 1], vertical_alignment="center")
                    with c_info_cmp:
                        st.info(
                            f"⚖️ **{len(comp_set)} ativo(s) selecionado(s) para comparar:** "
                            f"{', '.join(st.session_state['comp_selecionados'])} — "
                            "acesse a aba **⚖️ Comparar Ativos** para visualizar (e adicionar mais se quiser)."
                        )
                    with c_btn_cmp:
                        if st.button("🧹 Limpar seleção", key="btn_limpar_comp", use_container_width=True):
                            st.session_state["comp_selecionados"] = []
                            st.session_state["ms_comp"] = []
                            st.rerun()

                render_tabela_e_raiox(
                    exibir,
                    [r["ticker"] for r in exibir],
                    mapa_res_tab,
                    comp_set,
                    chave_score_ativo,
                    scope="tab1",
                )

        st.markdown("<div id='raiox'></div>", unsafe_allow_html=True)

        _emitir_js_tabela_raiox()

        # --- RANKING DE ATRATIVIDADE (EXPANDER + QUANTIDADE ESCOLHÍVEL) ---
        lista_rank_base = [
            r for r in (lista_tab if (busca_tabela and busca_tabela.strip() and lista_tab) else resultados_tab)
            if r.get("_rankeado")
        ]
        if st.session_state.get("rank_uma_classe", True):
            lista_rank_base = deduplicar_por_empresa(lista_rank_base, _mapa_tk_cnpj_div)
        total_rank = len(lista_rank_base)
        _base_rk_sv = resultados_tab_ord
        if busca_tabela and busca_tabela.strip():
            _termo_rk_sv = busca_tabela.strip().upper()
            _base_rk_sv = [r for r in _base_rk_sv if _termo_rk_sv in r["ticker"] or _termo_rk_sv in r["nome"].upper()]
        _lista_rk_sv = [r for r in _base_rk_sv if r.get("_rankeado")]
        if st.session_state.get("rank_uma_classe", True):
            _lista_rk_sv = deduplicar_por_empresa(_lista_rk_sv, _mapa_tk_cnpj_div)
        total_rank_sem_ver = len(_lista_rk_sv)
        tit_rank_exp = (
            f"🏆 Ranking de Atratividade (Tabela Rankeada — até {total_rank_sem_ver} ativos) — clique para minimizar/maximizar"
            if total_rank_sem_ver > 0
            else "🏆 Ranking de Atratividade (sob demanda) — clique para minimizar/maximizar"
        )
        _rk_exp_default = st.session_state.pop("_rank_expanded_once", False)
        st.markdown("<div id='ranking-atratividade-anchor'></div>", unsafe_allow_html=True)
        with st.expander(tit_rank_exp, expanded=_rk_exp_default):
            with st.container(border=True):
                st.markdown("<span class='painel-analise-host rk-expander-host' style='display:none;'></span>", unsafe_allow_html=True)
                c_rk_tit, c_rk_dic = st.columns([3.5, 1.0], vertical_alignment="center")
                with c_rk_tit:
                    st.markdown("<div style='font-size:13.5px; font-weight:700; letter-spacing:0.5px; line-height:1.2;'>MODO DE ANÁLISE</div>", unsafe_allow_html=True)
                with c_rk_dic:
                    st.markdown("<span class='painel-link-host' style='display:none;'></span>", unsafe_allow_html=True)
                    if st.button("📖 Dicionário", key="btn_dic_rank"):
                        modal_dicionario()

                modos_ui_rk = [
                    ("🏆 Geral", "🏆 Geral (Melhor Compra Equilibrada)"),
                    ("🏛️ Longo Prazo", "🏛️ Longo Prazo (Fundamentos & Dividendos)"),
                    ("⚡ Curto Prazo", "⚡ Curto Prazo (Timing & Catalisadores)"),
                ]
                cols_m_rk = st.columns(3, gap="small")
                for idx_mrk, (col_mrk, (lbl_curto_mrk, lbl_full_mrk)) in enumerate(zip(cols_m_rk, modos_ui_rk)):
                    with col_mrk:
                        if idx_mrk == 0:
                            st.markdown("<span class='painel-modo-host' style='display:none;'></span>", unsafe_allow_html=True)
                        eh_sel_mrk = (st.session_state["tab1_modo_score_val"] == lbl_full_mrk)
                        if st.button(
                            lbl_curto_mrk,
                            key=f"btn_modo_rk_{idx_mrk}",
                            type="primary" if eh_sel_mrk else "secondary",
                            use_container_width=True,
                        ):
                            if not eh_sel_mrk:
                                st.session_state["tab1_modo_score_val"] = lbl_full_mrk
                                st.session_state["tab1_modo_score_tab"] = lbl_full_mrk
                                st.session_state["tab1_modo_score_rank"] = lbl_full_mrk
                                st.query_params["modo"] = lbl_full_mrk
                                _marcar_ranking_ativo()
                                st.rerun()

                st.markdown("<div style='margin:2px 0; border-top:1px solid rgba(128,128,128,0.22);'></div>", unsafe_allow_html=True)

                c_rk_chk, c_rk_ver, c_rk_qtd = st.columns([1.6, 2.0, 0.8], vertical_alignment="bottom")
                with c_rk_chk:
                    st.markdown("<span class='rk-filtros-host' style='display:none;'></span>", unsafe_allow_html=True)
                    st.checkbox(
                        "Mostrar só a classe mais líquida de cada empresa (PETR3/PETR4, TAEE3/4/11...)",
                        value=True,
                        key="rank_uma_classe",
                        on_change=_marcar_ranking_ativo,
                    )
                with c_rk_ver:
                    st.multiselect(
                        "Filtrar por Veredito do Modelo",
                        options=VEREDITOS_OPCOES,
                        placeholder="Todos os vereditos (ex: 🟢 Excelente, 🔵 Bom)",
                        key="tab1_filtro_ver_rank",
                        on_change=_sync_ver_rank,
                    )
                with c_rk_qtd:
                    if total_rank > 0:
                        if st.session_state.get("_last_total_rank_rk") != total_rank or "qtd_ranking_input" not in st.session_state:
                            st.session_state["qtd_ranking_input"] = total_rank
                            st.session_state["_last_total_rank_rk"] = total_rank
                        elif st.session_state["qtd_ranking_input"] > total_rank:
                            st.session_state["qtd_ranking_input"] = total_rank
                    else:
                        st.session_state["qtd_ranking_input"] = 1
                        st.session_state["_last_total_rank_rk"] = 0
                    qtd_ranking = st.number_input(
                        "Exibir",
                        min_value=1,
                        max_value=max(1, total_rank),
                        step=10,
                        key="qtd_ranking_input",
                        on_change=_marcar_ranking_ativo,
                    )

                opcoes_rank_busca = []
                mapa_lbl_para_tk_rank = {}
                for r_op in lista_rank_base:
                    lbl_rk = f"{r_op['ticker']} — {r_op['nome']}" if (r_op.get("nome") and r_op["nome"] != r_op["ticker"]) else r_op["ticker"]
                    opcoes_rank_busca.append(lbl_rk)
                    mapa_lbl_para_tk_rank[lbl_rk] = r_op["ticker"]

                if "rank_filtro_ativos_esp" in st.session_state:
                    set_opc_rk = set(opcoes_rank_busca)
                    st.session_state["rank_filtro_ativos_esp"] = [
                        x for x in st.session_state["rank_filtro_ativos_esp"] if x in set_opc_rk
                    ]

                sel_rank_esp = st.multiselect(
                    "Filtrar / Comparar ativos específicos no Ranking (sigla ou nome)",
                    options=opcoes_rank_busca,
                    placeholder="Digite sigla ou nome (ex: PETR4, Petrobras, TAEE11, Taesa) — vazio mostra os Top N",
                    key="rank_filtro_ativos_esp",
                    on_change=_marcar_ranking_ativo,
                )

            if total_rank == 0:
                if not rankear_tickers:
                    st.info("Para economizar memória, o Ranking completo é gerado sob demanda. Clique em **🏆 Rankear** no cabeçalho da coluna **Rank / Score** da tabela acima.")
                else:
                    st.info("Nenhum ativo rankeado corresponde aos filtros de Veredito ou busca selecionados.")
            else:
                if sel_rank_esp:
                    tks_sel_rk = {mapa_lbl_para_tk_rank[lbl] for lbl in sel_rank_esp if lbl in mapa_lbl_para_tk_rank}
                    itens_exibir_rank = [r for r in lista_rank_base if r["ticker"] in tks_sel_rk]
                else:
                    itens_exibir_rank = lista_rank_base[:int(qtd_ranking)]

                for r in itens_exibir_rank:
                    tk_item = r["ticker"]
                    nome_item = r.get("nome") or tk_item
                    pos_rk_ex = f"{r['pos_ranking']}º Lugar — " if r.get("pos_ranking") else ""
                    cot_item = float(r.get("cotacao") or 0.0)
                    score_at_item = r.get("score_ativo", r.get(chave_score_ativo, r.get("score_geral", 0.0)))
                    score_lp_item = r.get("score_lp", 0.0)
                    score_cp_item = r.get("score_cp", 0.0)
                    news_sc_item = float(r.get("news_score") or 0.0)
                    news_res_item = r.get("news_resumo", "⚪ Neutro")
                    veredito_item = r.get("veredito", "🟡 Regular (Neutro)")

                    ifr_item = r.get("ifr_14")
                    dist_200_item = r.get("dist_mm200_pct")
                    dist_52_item = r.get("dist_max_52s_pct")
                    ifr_txt_item = fmt_num(ifr_item, 1) if ifr_item is not None else "—"
                    d200_txt_item = f"{dist_200_item:+.1f}%" if dist_200_item is not None else "—"
                    d52_txt_item = f"{dist_52_item:+.1f}%" if dist_52_item is not None else "—"

                    pl_item = r.get("pl")
                    pvp_item = r.get("pvp")
                    roe_item = r.get("roe")
                    dy_item = r.get("dy_12m")
                    graham_item = r.get("graham")
                    bazin_item = r.get("pt_bazin")
                    pl_txt_item = fmt_num(pl_item) if pl_item is not None else "—"
                    pvp_txt_item = fmt_num(pvp_item) if pvp_item is not None else "—"
                    roe_txt_item = f"{fmt_num(roe_item, 1)}%" if roe_item is not None else "—"
                    dy_txt_item = f"{fmt_num(dy_item, 1)}%" if dy_item is not None else "—"
                    gr_txt_item = f"R$ {fmt_num(graham_item)}" if (graham_item and graham_item > 0) else "—"
                    bz_txt_item = f"R$ {fmt_num(bazin_item)}" if (bazin_item and bazin_item > 0) else "—"

                    lp_pct_item = max(0.0, min(100.0, float(score_lp_item or 0.0)))
                    cp_pct_item = max(0.0, min(100.0, float(score_cp_item or 0.0)))

                    _ver_estilos_rk = {
                        "🟢": ("rgba(34,197,94,0.18)", "#4ade80", "rgba(34,197,94,0.45)"),
                        "🔵": ("rgba(59,130,246,0.18)", "#60a5fa", "rgba(59,130,246,0.45)"),
                        "🟣": ("rgba(168,85,247,0.18)", "#c084fc", "rgba(168,85,247,0.45)"),
                        "🟠": ("rgba(249,115,22,0.18)", "#fb923c", "rgba(249,115,22,0.45)"),
                        "🟡": ("rgba(234,179,8,0.18)", "#facc15", "rgba(234,179,8,0.45)"),
                        "🔴": ("rgba(239,68,68,0.18)", "#f87171", "rgba(239,68,68,0.45)"),
                    }
                    v_bg_rk, v_fg_rk, v_bd_rk = ("rgba(148,163,184,0.18)", "#cbd5e1", "rgba(148,163,184,0.40)")
                    for _ic_v, _cfg_v in _ver_estilos_rk.items():
                        if veredito_item.startswith(_ic_v):
                            v_bg_rk, v_fg_rk, v_bd_rk = _cfg_v
                            break

                    logo_fb_item = r.get("logo_i10", "")
                    logo_hero_item = html_logo_ativo(tk_item, logo_fb_item, size=48, radius=10)
                    faixa_item_html = fmt_faixa_preco_html(r, margin_css="0")

                    hero_bg_rk, hero_bd_rk = _estilo_linha_veredito(veredito_item)
                    d_fp_item = _dados_faixa_preco(r)
                    if d_fp_item["tem_dados"] and d_fp_item["cor_ver"] == "#22c55e":
                        hero_tag_lbl_rk = "OPORTUNIDADE"
                        hero_tag_bg_rk = "rgba(34,197,94,0.20)"
                        hero_tag_fg_rk = "#4ade80"
                        hero_tag_bd_rk = "rgba(34,197,94,0.46)"
                    elif d_fp_item["tem_dados"] and d_fp_item["cor_ver"] == "#ef4444":
                        hero_tag_lbl_rk = "SOBREPREÇO"
                        hero_tag_bg_rk = "rgba(239,68,68,0.20)"
                        hero_tag_fg_rk = "#f87171"
                        hero_tag_bd_rk = "rgba(239,68,68,0.48)"
                    elif d_fp_item["tem_dados"]:
                        hero_tag_lbl_rk = "ZONA NEUTRA"
                        hero_tag_bg_rk = "rgba(234,179,8,0.20)"
                        hero_tag_fg = "#facc15"
                        hero_tag_fg_rk = "#facc15"
                        hero_tag_bd_rk = "rgba(234,179,8,0.46)"
                    else:
                        hero_tag_lbl_rk = "INDISPONÍVEL"
                        hero_tag_bg_rk = "rgba(148,163,184,0.16)"
                        hero_tag_fg_rk = "#cbd5e1"
                        hero_tag_bd_rk = "rgba(148,163,184,0.38)"

                    just_item = gerar_justificativa_detalhada(r, chave_score_ativo)
                    partes_just_item = just_item.split("\n\n", 1)
                    diag_txt_item = re.sub(r"^📝\s*\*\*Diagnóstico Técnico & Fundamentalista:\*\*\s*", "", partes_just_item[0].strip()).strip()
                    news_html_item = partes_just_item[1].strip() if len(partes_just_item) > 1 else ""

                    bloco_news_rk_html = (
                        "<div style='background:rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.22); "
                        "border-radius:12px; padding:13px 16px; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:8px; font-size:13.5px; font-weight:700; color:#f8fafc; margin-bottom:7px;'>"
                        "<span>🔔</span><span>Notícias</span>"
                        "</div>"
                        f"<div style='font-size:13px; line-height:1.55;'>{news_html_item}</div>"
                        "</div>"
                        if news_html_item
                        else ""
                    )

                    st.markdown(
                        "<details class='rk-asset-card'>"
                        "<summary class='rk-asset-summary' title='Clique para minimizar ou maximizar'>"
                        f"<div style='background:{hero_bg_rk}; border:1px solid {hero_bd_rk}; border-radius:12px; padding:13px 18px; "
                        "display:flex; justify-content:space-between; align-items:center; gap:14px; flex-wrap:wrap; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:14px; min-width:0; flex:1 1 320px;'>"
                        "<div style='width:42px; height:42px; border-radius:10px; background:rgba(250,204,21,0.14); border:1px solid rgba(250,204,21,0.35); "
                        "display:flex; align-items:center; justify-content:center; font-size:21px; flex-shrink:0;'>🏆</div>"
                        "<div style='min-width:0;'>"
                        "<div style='font-size:18px; font-weight:800; color:#f8fafc; line-height:1.2;'>"
                        f"{html.escape(pos_rk_ex)}<span style='color:#facc15;'>{html.escape(tk_item)}</span> "
                        f"<span style='font-weight:500; opacity:0.85;'>({html.escape(nome_item)})</span>"
                        "</div>"
                        "<div style='display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; font-size:12.5px; color:rgba(226,232,240,0.88); margin-top:6px;'>"
                        f"<span>🏷️ Cotação: <strong style='color:#f8fafc;'>R$ {fmt_num(cot_item)}</strong></span>"
                        "<span style='opacity:0.35;'>|</span>"
                        f"<span>⭐ Score Ativo: <strong style='color:#f8fafc;'>{score_at_item}/100</strong></span>"
                        "<span style='opacity:0.35;'>|</span>"
                        f"<span>🏛️ LP: <strong style='color:#60a5fa;'>{score_lp_item}</strong></span>"
                        "<span style='opacity:0.35;'>|</span>"
                        f"<span>⚡ CP: <strong style='color:#c084fc;'>{score_cp_item}</strong></span>"
                        "<span style='opacity:0.35;'>|</span>"
                        f"<span>📰 News: <strong style='color:#f8fafc;'>{news_sc_item:+.1f}</strong></span>"
                        f"<span style='padding:2px 10px; border-radius:999px; font-size:11.5px; font-weight:700; background:{v_bg_rk}; color:{v_fg_rk}; border:1px solid {v_bd_rk}; white-space:nowrap;'>{html.escape(veredito_item)}</span>"
                        "</div>"
                        "</div>"
                        "</div>"
                        "<div style='display:flex; align-items:center; gap:10px; flex-shrink:0;'>"
                        f"<span style='height:48px; box-sizing:border-box; display:inline-flex; align-items:center; justify-content:center; padding:0 16px; border-radius:10px; font-size:12px; font-weight:800; letter-spacing:0.5px; background:{hero_tag_bg_rk}; color:{hero_tag_fg_rk}; border:1px solid {hero_tag_bd_rk}; white-space:nowrap;'>{hero_tag_lbl_rk}</span>"
                        f"{logo_hero_item}"
                        "<span class='rk-chev' style='font-size:14px; opacity:0.65; margin-left:2px;'>▾</span>"
                        "</div>"
                        "</div>"
                        "</summary>"
                        "<div style='display:flex; flex-direction:column; gap:12px; margin-top:12px; width:100%; box-sizing:border-box;'>"
                        "<div style='display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px; align-items:stretch;'>"
                        f"<div title='Score de Longo Prazo (0 a 100): avalia Valuation com trava de confiança, Rentabilidade, Saúde Financeira e Notícias.' "
                        "style='background:linear-gradient(145deg, rgba(59,130,246,0.16) 0%, rgba(13,21,38,0.95) 100%); border:1px solid rgba(59,130,246,0.42); "
                        "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                        "<span>🏛️</span><span>Longo Prazo (LP) ⓘ</span>"
                        "</div>"
                        f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{score_lp_item}<span style='font-size:14px; font-weight:600; opacity:0.65;'>/100</span></div>"
                        "<div style='width:100%; height:6px; border-radius:999px; background:rgba(255,255,255,0.10); overflow:hidden; margin-bottom:6px;'>"
                        f"<div style='width:{lp_pct_item:.1f}%; height:100%; background:linear-gradient(90deg,#2563eb,#60a5fa); border-radius:999px;'></div>"
                        "</div>"
                        "<div style='font-size:11.5px; opacity:0.74;'>Fundamentos &amp; Valuation</div>"
                        "</div>"
                        f"<div title='Score de Curto Prazo (0 a 100): avalia ponto técnico (IFR), Médias Móveis, Volume e Notícias recentes.' "
                        "style='background:linear-gradient(145deg, rgba(168,85,247,0.16) 0%, rgba(20,14,36,0.95) 100%); border:1px solid rgba(168,85,247,0.42); "
                        "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                        "<span>⏱️</span><span>Curto Prazo (CP) ⓘ</span>"
                        "</div>"
                        f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{score_cp_item}<span style='font-size:14px; font-weight:600; opacity:0.65;'>/100</span></div>"
                        "<div style='width:100%; height:6px; border-radius:999px; background:rgba(255,255,255,0.10); overflow:hidden; margin-bottom:6px;'>"
                        f"<div style='width:{cp_pct_item:.1f}%; height:100%; background:linear-gradient(90deg,#7c3aed,#c084fc); border-radius:999px;'></div>"
                        "</div>"
                        "<div style='font-size:11.5px; opacity:0.74;'>Timing &amp; Catalisadores</div>"
                        "</div>"
                        f"<div title='News Score (-10 a +10): sentimento das manchetes dos últimos 30 dias com peso dobrado nos últimos 7 dias.' "
                        "style='background:linear-gradient(145deg, rgba(20,184,166,0.15) 0%, rgba(11,26,28,0.95) 100%); border:1px solid rgba(20,184,166,0.40); "
                        "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                        "<span>📰</span><span>Notícias (30d) ⓘ</span>"
                        "</div>"
                        f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{news_sc_item:+.1f}</div>"
                        "<div style='background:rgba(0,0,0,0.28); border:1px solid rgba(255,255,255,0.10); border-radius:8px; padding:5px 9px; font-size:11.5px; color:rgba(241,245,249,0.90);'>"
                        f"{html.escape(news_res_item)}"
                        "</div>"
                        "</div>"
                        f"<div title='IFR 14 dias (RSI): mede força compradora/vendedora (0 a 100). Entre 30 e 48 indica bom ponto de entrada; acima de 70 indica sobrecompra.' "
                        "style='background:linear-gradient(145deg, rgba(245,158,11,0.13) 0%, rgba(24,20,14,0.95) 100%); border:1px solid rgba(245,158,11,0.38); "
                        "border-radius:12px; padding:13px 15px; cursor:help; display:flex; flex-direction:column; justify-content:space-between; min-height:112px; box-sizing:border-box;'>"
                        "<div style='display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:rgba(226,232,240,0.88);'>"
                        "<span>📊</span><span>IFR (14d) ⓘ</span>"
                        "</div>"
                        f"<div style='font-size:26px; font-weight:800; color:#f8fafc; line-height:1.15; margin:6px 0;'>{ifr_txt_item}</div>"
                        "<div style='background:rgba(0,0,0,0.28); border:1px solid rgba(255,255,255,0.10); border-radius:8px; padding:5px 9px; font-size:11.5px; color:rgba(241,245,249,0.90);'>"
                        f"<span title='Distância da Média Móvel de 200 dias: indica tendência principal de longo prazo.'>MM200: {d200_txt_item}</span> | "
                        f"<span title='Distância da Máxima de 52 semanas: quanto o preço atual está abaixo do topo de 1 ano.'>52s: {d52_txt_item}</span>"
                        "</div>"
                        "</div>"
                        "</div>"
                        "<div style='background:rgba(255,255,255,0.035); border:1px solid rgba(148,163,184,0.22); border-radius:10px; "
                        "padding:10px 18px; display:flex; justify-content:space-around; align-items:center; flex-wrap:wrap; gap:8px 16px; font-size:13.5px; box-sizing:border-box;'>"
                        f"<span title='Preço sobre Lucro: quantos anos o lucro atual levaria para pagar o investimento.' style='cursor:help;'>P/L: <strong style='color:#f8fafc;'>{pl_txt_item}</strong></span>"
                        "<span style='opacity:0.28;'>|</span>"
                        f"<span title='Preço sobre Valor Patrimonial: compara preço de tela com o patrimônio contábil. Abaixo de 1,0 indica desconto.' style='cursor:help;'>P/VP: <strong style='color:#f8fafc;'>{pvp_txt_item}</strong></span>"
                        "<span style='opacity:0.28;'>|</span>"
                        f"<span title='Retorno sobre Patrimônio Líquido: eficiência da empresa em gerar lucro com capital próprio.' style='cursor:help;'>ROE: <strong style='color:#f8fafc;'>{roe_txt_item}</strong></span>"
                        "<span style='opacity:0.28;'>|</span>"
                        f"<span title='Dividend Yield (12m): percentual pago em dividendos e JCP sobre a cotação atual.' style='cursor:help;'>DY 12m: <strong style='color:#f8fafc;'>{dy_txt_item}</strong></span>"
                        "<span style='opacity:0.28;'>|</span>"
                        f"<span title='Preço-Teto Bazin (12m): DPA de 12 meses dividido por 6%, referência para renda passiva.' style='cursor:help;'>Bazin: <strong style='color:#f8fafc;'>{bz_txt_item}</strong></span>"
                        "<span style='opacity:0.28;'>|</span>"
                        f"<span title='Preço Justo de Benjamin Graham: valor intrínseco estimado por √(22,5 × LPA × VPA).' style='cursor:help;'>Graham: <strong style='color:#f8fafc;'>{gr_txt_item}</strong></span>"
                        "</div>"
                        f"{faixa_item_html}"
                        "<div style='background:linear-gradient(135deg, rgba(59,130,246,0.13) 0%, rgba(15,23,42,0.92) 100%); "
                        "border:1px solid rgba(59,130,246,0.36); border-radius:12px; padding:13px 16px; display:flex; align-items:flex-start; gap:13px; box-sizing:border-box;'>"
                        "<div style='width:40px; height:40px; border-radius:10px; background:rgba(59,130,246,0.16); border:1px solid rgba(59,130,246,0.35); "
                        "display:flex; align-items:center; justify-content:center; font-size:18px; flex-shrink:0;'>📈</div>"
                        "<div style='min-width:0;'>"
                        "<div style='font-size:13.5px; font-weight:700; color:#f8fafc; margin-bottom:4px;'>💡 Diagnóstico Técnico &amp; Fundamentalista</div>"
                        f"<div style='font-size:13px; line-height:1.5; color:rgba(226,232,240,0.92);'>{html.escape(diag_txt_item)}</div>"
                        "</div>"
                        "</div>"
                        f"{bloco_news_rk_html}"
                        "</div>"
                        "</details>",
                        unsafe_allow_html=True,
                    )

        if st.session_state.pop("_scroll_to_ranking", False):
            _js_scroll_rk = """
            <script>
            /* scroll-rk-__NONCE__ */
            (function() {
                const pWin = __USE_PARENT__ ? window.parent : window;
                const pDoc = pWin.document;
                const runScroll = function() {
                    const det = pDoc.querySelector('[data-testid="stExpander"]:has(.rk-expander-host) details');
                    if (det && !det.open) {
                        const sum = det.querySelector('summary');
                        if (sum) sum.click(); else det.open = true;
                    }
                    const anc = pDoc.getElementById("ranking-atratividade-anchor");
                    if (anc) {
                        anc.scrollIntoView({ behavior: "instant", block: "start" });
                    }
                };
                setTimeout(function() { pWin.requestAnimationFrame(runScroll); }, 60);
                setTimeout(runScroll, 220);
            })();
            </script>
            """.replace("__NONCE__", str(time.time_ns())).replace("__USE_PARENT__", "false" if _usa_st_html else "true")
            if _usa_st_html:
                st.html(_js_scroll_rk, unsafe_allow_javascript=True)
            else:
                components.html(_js_scroll_rk, height=0)

        # --- SETOR DE ÚLTIMAS NOTÍCIAS E FATOS RELEVANTES (ABAIXO DO RANKING) ---
        ativos_para_news = exibir if exibir else lista_rank_base
        with st.expander("📰 Últimas Informações e Notícias dos Ativos Pesquisados / Filtrados — clique para minimizar/maximizar", expanded=False):
            if not ativos_para_news:
                st.info("Nenhum ativo no filtro atual para exibir notícias.")
            else:
                opcoes_news_lbl = []
                mapa_news_lbl_para_tk = {}
                for r_nw in ativos_para_news:
                    lbl_nw = f"{r_nw['ticker']} — {r_nw['nome']}" if (r_nw.get("nome") and r_nw["nome"] != r_nw["ticker"]) else r_nw["ticker"]
                    opcoes_news_lbl.append(lbl_nw)
                    mapa_news_lbl_para_tk[lbl_nw] = r_nw["ticker"]

                if "ms_news_sel" in st.session_state:
                    set_opc_nw = set(opcoes_news_lbl)
                    st.session_state["ms_news_sel"] = [
                        x for x in st.session_state["ms_news_sel"] if x in set_opc_nw
                    ]

                limite_news = min(50, len(ativos_para_news))
                if limite_news > 1:
                    if st.session_state.get("_last_limite_news") != limite_news:
                        st.session_state["qtd_news_input"] = limite_news
                        st.session_state["_last_limite_news"] = limite_news
                    c_nw1, c_nw2 = st.columns([1.4, 2.6], vertical_alignment="bottom")
                    with c_nw1:
                        qtd_news = st.number_input(
                            f"Buscar notícias para os primeiros N ativos (1 a {limite_news}):",
                            min_value=1,
                            max_value=limite_news,
                            value=limite_news,
                            step=1,
                            key="qtd_news_input",
                        )
                    with c_nw2:
                        tks_news_sel = st.multiselect(
                            "Ou escolha ativos específicos da lista atual (sigla ou nome):",
                            options=opcoes_news_lbl,
                            placeholder="Digite sigla ou nome (ex: BBAS3, Banco do Brasil, CMIG, Cemig)",
                            key="ms_news_sel",
                        )
                    alvo_news = (
                        [mapa_news_lbl_para_tk[x] for x in tks_news_sel if x in mapa_news_lbl_para_tk]
                        if tks_news_sel
                        else ([r["ticker"] for r in ativos_para_news[:int(qtd_news)] if r.get("_rankeado")] if rankear_tickers else [])
                    )
                else:
                    tks_news_sel = []
                    alvo_news = [r["ticker"] for r in ativos_para_news if r.get("_rankeado")] if rankear_tickers else []

                if st.session_state.pop("nw_btn_pause", False):
                    st.session_state["news_pausado"] = True
                    st.session_state["news_parado"] = False
                if st.session_state.pop("nw_btn_stop", False) or st.session_state.pop("nw_paused_stop", False):
                    st.session_state["news_parado"] = True
                    st.session_state["news_pausado"] = False
                    st.session_state["news_aviso_parado_oculto"] = False
                if st.session_state.pop("nw_btn_resume", False) or st.session_state.pop("nw_stopped_resume", False):
                    st.session_state["news_pausado"] = False
                    st.session_state["news_parado"] = False
                    st.session_state["news_aviso_parado_oculto"] = False
                if st.session_state.pop("nw_stopped_dismiss", False):
                    st.session_state["news_aviso_parado_oculto"] = True

                if not alvo_news:
                    st.info("Para economizar memória, a busca em lote de notícias é executada somente após clicar em **🏆 Rankear** na coluna Rank / Score da tabela ou ao selecionar ativos específicos acima.")
                else:
                    n_nw_tab = sum(1 for tk_p in dict.fromkeys(alvo_news) if _CACHE_NEWS.get(tk_p) is _CACHE_MISS)
                    nw_gerido_bg = (not tks_news_sel)
                    nw_pausado_on = bool(st.session_state.get("news_pausado"))
                    nw_parado_on = bool(st.session_state.get("news_parado"))
                    if nw_gerido_bg or n_nw_tab == 0 or (n_nw_tab > 0 and (nw_pausado_on or nw_parado_on)):
                        nw_bloqueado_lote = nw_gerido_bg or (n_nw_tab == 0)
                        noticias_dict = _ler_noticias_cache_lote(tuple(alvo_news))
                        if not nw_bloqueado_lote:
                            if nw_pausado_on:
                                with st.container(border=True):
                                    c_nw_p1, c_nw_p2, c_nw_p3 = st.columns([3.0, 1.0, 1.0], vertical_alignment="center")
                                    with c_nw_p1:
                                        st.markdown(f"⏸️ **Busca de notícias pausada** ({n_nw_tab} restante(s)).")
                                    with c_nw_p2:
                                        st.button("▶️ Retomar", key="nw_btn_resume", type="primary", use_container_width=True)
                                    with c_nw_p3:
                                        st.button("⏹️ Parar", key="nw_paused_stop", use_container_width=True)
                            elif not st.session_state.get("news_aviso_parado_oculto"):
                                with st.container(border=True):
                                    c_nw_s1, c_nw_s2, c_nw_s3 = st.columns([3.0, 1.1, 0.8], vertical_alignment="center")
                                    with c_nw_s1:
                                        st.markdown("⏹️ **Busca de notícias interrompida.** Exibindo notícias já carregadas.")
                                    with c_nw_s2:
                                        st.button("▶️ Retomar", key="nw_stopped_resume", use_container_width=True)
                                    with c_nw_s3:
                                        st.button("✖️ Ocultar", key="nw_stopped_dismiss", use_container_width=True)
                    elif n_nw_tab >= 4:
                        prog_nw = _ProgressoLote(
                            f"Buscando últimas notícias para {n_nw_tab} ativo(s)",
                            float(n_nw_tab),
                            key_prefix="nw",
                        )
                        try:
                            prog_nw.definir_etapa("Google News", n_nw_tab, 1, 1)
                            noticias_dict = buscar_noticias_lote(tuple(alvo_news), on_step=lambda: prog_nw.avancar(1.0))
                        finally:
                            prog_nw.fechar()
                    else:
                        with st.spinner(f"Buscando últimas notícias no Google News para {len(alvo_news)} ativo(s)..."):
                            noticias_dict = buscar_noticias_lote(tuple(alvo_news))

                    mapa_res_nw = {r["ticker"]: r for r in resultados}
                    st.markdown(
                        "<style>"
                        "details.nw-asset-card{border:1px solid rgba(59,130,246,0.34);border-radius:12px;background:linear-gradient(145deg,rgba(16,28,54,0.36) 0%,rgba(10,16,28,0.96) 100%);margin:6px 0 12px 0;overflow:hidden;box-shadow:0 4px 16px rgba(0,0,0,0.22);box-sizing:border-box;width:100%;}"
                        "details.nw-asset-card>summary.nw-asset-summary{list-style:none;cursor:pointer;outline:none;user-select:none;padding:11px 16px;background:linear-gradient(90deg,rgba(30,58,138,0.24) 0%,rgba(15,23,42,0.75) 100%);display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;}"
                        "details.nw-asset-card[open]>summary.nw-asset-summary{border-bottom:1px solid rgba(59,130,246,0.24);}"
                        "details.nw-asset-card>summary.nw-asset-summary:hover{background:linear-gradient(90deg,rgba(30,58,138,0.34) 0%,rgba(15,23,42,0.88) 100%);}"
                        "details.nw-asset-card>summary.nw-asset-summary::-webkit-details-marker{display:none;}"
                        "details.nw-asset-card>summary.nw-asset-summary::marker{display:none;content:'';}"
                        "details.nw-asset-card .nw-chev{transition:transform 0.18s ease;display:inline-block;}"
                        "details.nw-asset-card:not([open]) .nw-chev{transform:rotate(-90deg);}"
                        ".nw-row{display:grid;grid-template-columns:188px minmax(200px,1fr) 200px 160px 22px;align-items:center;gap:12px;padding:10px 16px;border-bottom:1px solid rgba(255,255,255,0.06);font-size:14.5px;line-height:1.45;transition:background 0.14s ease;}"
                        ".nw-row:hover{background:rgba(59,130,246,0.08);}"
                        ".nw-row:last-child{border-bottom:none;}"
                        ".nw-link{color:#60a5fa!important;font-weight:500;text-decoration:none!important;display:block;}"
                        ".nw-link:hover{text-decoration:underline!important;color:#93c5fd!important;}"
                        ".nw-arrow{color:#3b82f6!important;font-size:20px;font-weight:700;text-decoration:none!important;text-align:right;display:block;line-height:1;}"
                        "@media(max-width:900px){.nw-row{grid-template-columns:1fr;gap:6px;padding:11px 14px;}}"
                        "</style>",
                        unsafe_allow_html=True,
                    )
                    for t_n in alvo_news:
                        lista_n = noticias_dict.get(t_n, [])
                        r_nw_info = mapa_res_nw.get(t_n) or {}
                        nome_n = r_nw_info.get("nome", t_n)
                        logo_nw_html = html_logo_ativo(t_n, r_nw_info.get("logo_i10", ""), size=34, radius=7)
                        n_qtd_nw = len(lista_n)
                        if not lista_n and getattr(lista_n, "falhou", False):
                            cnt_badge_nw = "⚠️ Consulta indisponível"
                            cnt_css_nw = "background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.45);color:#fbbf24;"
                        else:
                            cnt_badge_nw = f"📰 {n_qtd_nw} {'Notícia Encontrada' if n_qtd_nw == 1 else 'Notícias Encontradas'}"
                            cnt_css_nw = "background:rgba(37,99,235,0.22);border:1px solid rgba(59,130,246,0.45);color:#e2e8f0;"

                        if not lista_n:
                            msg_vazia_nw = (
                                "⚠️ Não foi possível consultar o Google News para este código. Isso não significa que não há notícias."
                                if getattr(lista_n, "falhou", False)
                                else "Nenhuma notícia recente encontrada no Google News para este código."
                            )
                            corpo_nw_html = f"<div style='padding:14px 16px;font-size:14.5px;color:rgba(203,213,225,0.82);'>{html.escape(msg_vazia_nw)}</div>"
                        else:
                            rows_nw = []
                            for n_it in lista_n:
                                tag_n = str(n_it.get("tag") or "📰 Notícia")
                                if tag_n.startswith(("🚨", "🔴")):
                                    bg_b, bd_b, fg_b = "rgba(239,68,68,0.16)", "rgba(239,68,68,0.45)", "#f87171"
                                elif tag_n.startswith("🟠"):
                                    bg_b, bd_b, fg_b = "rgba(245,158,11,0.16)", "rgba(245,158,11,0.45)", "#fbbf24"
                                elif tag_n.startswith("🟢"):
                                    bg_b, bd_b, fg_b = "rgba(34,197,94,0.16)", "rgba(34,197,94,0.45)", "#4ade80"
                                elif tag_n.startswith("🏛️"):
                                    bg_b, bd_b, fg_b = "rgba(59,130,246,0.16)", "rgba(59,130,246,0.42)", "#60a5fa"
                                else:
                                    bg_b, bd_b, fg_b = "rgba(148,163,184,0.14)", "rgba(148,163,184,0.34)", "#cbd5e1"
                                link_raw = str(n_it.get("link") or "").strip()
                                eh_http = link_raw.startswith(("http://", "https://"))
                                link_esc = html.escape(link_raw, quote=True)
                                tit_esc = html.escape(str(n_it.get("titulo") or ""))
                                fonte_esc = html.escape(str(n_it.get("fonte") or "—"))
                                dt_esc = html.escape(str(n_it.get("data_str") or "—"))
                                tit_cell = (
                                    f"<a href='{link_esc}' target='_blank' rel='noopener noreferrer' class='nw-link'>{tit_esc}</a>"
                                    if eh_http
                                    else f"<span style='color:#e2e8f0;'>{tit_esc}</span>"
                                )
                                arrow_cell = (
                                    f"<a href='{link_esc}' target='_blank' rel='noopener noreferrer' class='nw-arrow' title='Abrir notícia'>›</a>"
                                    if eh_http
                                    else "<span style='opacity:0.35;'>›</span>"
                                )
                                rows_nw.append(
                                    "<div class='nw-row'>"
                                    f"<div><span style='display:inline-flex;align-items:center;padding:4px 11px;border-radius:999px;font-size:12.5px;font-weight:700;background:{bg_b};border:1px solid {bd_b};color:{fg_b};white-space:nowrap;'>{html.escape(tag_n)}</span></div>"
                                    f"<div style='min-width:0;'>{tit_cell}</div>"
                                    f"<div style='border-left:1px solid rgba(255,255,255,0.10);padding-left:12px;color:rgba(226,232,240,0.86);font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' title='{fonte_esc}'>{fonte_esc} <span style='opacity:0.65;font-size:12px;'>↗</span></div>"
                                    f"<div style='border-left:1px solid rgba(255,255,255,0.10);padding-left:12px;color:rgba(148,163,184,0.94);font-size:13px;white-space:nowrap;'>🗓️ {dt_esc}</div>"
                                    f"<div>{arrow_cell}</div>"
                                    "</div>"
                                )
                            corpo_nw_html = "".join(rows_nw)

                        sub_nome_nw = f" <span style='opacity:0.45;margin:0 4px;'>—</span> <span style='font-weight:400;font-style:italic;color:rgba(226,232,240,0.82);'>{html.escape(nome_n)}</span>" if (nome_n and nome_n != t_n) else ""
                        rodape_nome_nw = f" ({html.escape(nome_n)})" if (nome_n and nome_n != t_n) else ""
                        st.markdown(
                            "<details class='nw-asset-card'>"
                            "<summary class='nw-asset-summary' title='Clique para minimizar ou maximizar'>"
                            "<div style='display:flex;align-items:center;gap:12px;min-width:0;flex:1 1 240px;'>"
                            f"{logo_nw_html}"
                            "<span style='width:1px;height:24px;background:rgba(148,163,184,0.28);flex-shrink:0;'></span>"
                            f"<div style='font-size:17.5px;font-weight:800;color:#f8fafc;line-height:1.25;min-width:0;'>{html.escape(t_n)}{sub_nome_nw}</div>"
                            "</div>"
                            "<div style='display:flex;align-items:center;gap:10px;flex-shrink:0;'>"
                            f"<span style='padding:4px 13px;border-radius:999px;font-size:13px;font-weight:700;white-space:nowrap;{cnt_css_nw}'>{cnt_badge_nw}</span>"
                            "<span class='nw-chev' style='font-size:16px;opacity:0.75;'>▾</span>"
                            "</div>"
                            "</summary>"
                            f"<div>{corpo_nw_html}</div>"
                            "<div style='padding:10px 16px;background:rgba(15,23,42,0.55);border-top:1px solid rgba(59,130,246,0.20);display:flex;align-items:center;gap:8px;font-size:13px;color:rgba(203,213,225,0.88);'>"
                            "<span style='width:17px;height:17px;border-radius:50%;background:#2563eb;color:#ffffff;font-size:11px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;'>i</span>"
                            f"<span>Resultados referentes ao ativo: <strong style='color:#93c5fd;'>{html.escape(t_n)}</strong>{rodape_nome_nw}</span>"
                            "</div>"
                            "</details>",
                            unsafe_allow_html=True,
                        )

# ==================== ABA 2: COMPARAR ATIVOS ====================
with tab2:
    st.subheader("⚖️ Comparador Lado a Lado")
    if "ms_comp" not in st.session_state:
        default_comp = [r["ticker"] for r in resultados[:min(3, len(resultados))]] if resultados else tickers_b3[:3]
        st.session_state["ms_comp"] = default_comp
    selecionados = st.multiselect(
        "Escolha 2 ou mais ativos para comparar:",
        options=tickers_b3,
        key="ms_comp",
    )
    if st.session_state.get("comp_selecionados") or len(selecionados) != len(st.session_state.get("comp_selecionados", [])):
        if st.session_state.get("comp_selecionados"):
            st.session_state["comp_selecionados"] = list(selecionados)

    if len(selecionados) < 2:
        st.info("Selecione pelo menos 2 ativos acima para visualizar a comparação.")
    else:
        mapa_todos = {a["ticker"]: a for a in todos_ativos}
        mapa_res = {r["ticker"]: r for r in resultados}
        faltantes = tuple(t for t in selecionados if t not in dados_yf)
        extra_yf = buscar_yahoo_lote(faltantes) if faltantes else {}
        faltantes_nw = tuple(t for t in selecionados if t not in dados_news)
        if faltantes_nw:
            dados_news.update(_ler_sentimento_noticias_cache_lote(faltantes_nw))
        faltantes_i10 = tuple(t for t in selecionados if t not in dados_i10)
        if faltantes_i10:
            dados_i10.update(buscar_investidor10_lote(faltantes_i10))

        itens_comp = []
        for t in selecionados:
            if t in mapa_res and t not in extra_yf and t not in faltantes_nw and t not in faltantes_i10:
                itens_comp.append(mapa_res[t])
            else:
                dados_yf[t] = dados_yf.get(t) or extra_yf.get(t, {})
                it = montar_item_completo(mapa_todos[t])
                it["pos_ranking"] = mapa_res.get(t, {}).get("pos_ranking")
                itens_comp.append(it)

        cols = st.columns(min(4, len(itens_comp)))
        for idx, r in enumerate(itens_comp):
            with cols[idx % len(cols)]:
                with st.container(border=True):
                    pos_c_lbl = f" ({r['pos_ranking']}º)" if r.get("pos_ranking") else ""
                    st.markdown(
                        f"<h3 style='margin:0 0 2px 0;'>{r['ticker']}{pos_c_lbl}</h3>"
                        f"<div style='font-size:12.5px; opacity:0.75; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-bottom:8px;' "
                        f"title='{html.escape(r['nome'])}'>{html.escape(r['nome'])}</div>",
                        unsafe_allow_html=True,
                    )
                    st.metric("Cotação Atual", f"R$ {fmt_num(r['cotacao'])}", f"DY 12m: {fmt_num(r['dy_12m'])}%")
                    st.write(f"**Score:** {r['score']}/100")
                    pvp_txt = f"{fmt_num(r['pvp'])} {'🟢' if r['pvp'] < 1 else '🔴'}" if r["pvp"] is not None else "N/A"
                    pl_txt = fmt_num(r["pl"]) if r["pl"] is not None else "N/A"
                    roe_txt = f"{fmt_num(r['roe'], 1)}%" if r["roe"] is not None else "N/A"
                    st.write(f"**P/L:** {pl_txt} | **P/VP:** {pvp_txt} | **ROE:** {roe_txt}")
                    st.markdown("---")
                    st.markdown(f"**PT Médio (6a):** {html_preco_ms(r['pt_med'], r['cotacao'])}", unsafe_allow_html=True)
                    st.markdown(f"**PT Projetivo:** {html_preco_ms(r['pt_proj'], r['cotacao'])}", unsafe_allow_html=True)
                    st.markdown(f"**PT Bazin (12m):** {html_preco_ms(r['pt_bazin'], r['cotacao'])}", unsafe_allow_html=True)
                    st.markdown(f"**Graham:** {html_preco_ms(r['graham'], r['cotacao'])}", unsafe_allow_html=True)

        st.markdown("### 📈 Comparação de Rentabilidade (%) no Período")
        cp1, cp2 = st.columns([3, 1.2], vertical_alignment="bottom")
        with cp1:
            per_comp = st.radio("Período da comparação:", ["30 D", "6 M", "YTD", "1 A", "5 A", "10 A"], index=3, horizontal=True, key="comp_per")
        with cp2:
            tipo_comp = st.selectbox("Tipo:", ["Cotação ajustada", "Cotação simples"], index=0, key="comp_tipo")

        fig_comp = go.Figure()
        for r in itens_comp:
            s = buscar_historico_preco(r["ticker"], per_comp, tipo_comp == "Cotação ajustada", cot_live=r.get("cotacao"))
            if not s.empty and float(s.iloc[0]) > 0:
                pct = ((s / float(s.iloc[0])) - 1.0) * 100
                fig_comp.add_trace(
                    go.Scatter(
                        x=pct.index, y=pct.values, mode="lines", name=f"{r['ticker']} ({pct.iloc[-1]:+.1f}%)",
                        hovertemplate=f"<b>{r['ticker']}</b><br>%{{x|%d/%m/%Y}}: %{{y:+.2f}}%<extra></extra>",
                    )
                )
        fig_comp.update_layout(
            height=355, margin=dict(l=10, r=60, t=36, b=24),
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            hovermode="x unified",
            dragmode="pan",
            yaxis=dict(
                side="right", showgrid=True, gridcolor="rgba(128,128,128,0.25)", ticksuffix="%",
                showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1,
                spikecolor="rgba(148,163,184,0.55)", spikedash="dash",
            ),
            xaxis=dict(
                showgrid=True, gridcolor="rgba(128,128,128,0.12)",
                showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1,
                spikecolor="rgba(148,163,184,0.55)", spikedash="dash",
            ),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        )
        st.plotly_chart(
            fig_comp,
            use_container_width=True,
            config={"scrollZoom": True, "displaylogo": False, "modeBarButtonsToRemove": ["zoom2d", "zoomIn2d", "zoomOut2d", "lasso2d", "select2d"]},
        )
        st.caption("💡 DEXTools: Segure **Shift + Botão Esquerdo e arraste** (ou clique em **📏 Medir**) para medir a variação (%) · Role o mouse para zoom · Arraste para mover.")

        st.markdown("### 🔍 Gráfico Individual e Histórico Fundamentalista dos Ativos Comparados")
        subtabs = st.tabs([f"📊 {r['ticker']}" for r in itens_comp])
        for st_tab, r in zip(subtabs, itens_comp):
            with st_tab:
                render_grafico_e_tabela_ativo(r["ticker"], r["nome"], base_ativo=r, key_prefix="comp_sub")

# ==================== ABA 3: MINHA CARTEIRA (PROTEGIDA POR LOGIN) ====================
with tab3:
    if not usuario_atual:
        render_tela_login(key_prefix="tab_cart")
    else:
        c_cart_hdr, c_cart_ir = st.columns([2.0, 1.45], vertical_alignment="center")
        with c_cart_hdr:
            st.subheader(f"💼 Minha Carteira — {usuario_atual}")
        with c_cart_ir:
            opcs_ir_cart = ["🧾 Líquido (c/ IR descontado)", "💰 Bruto (s/ desconto de IR)"]
            if hasattr(st, "segmented_control"):
                modo_ir_cart = st.segmented_control(
                    "Exibição de Imposto de Renda:",
                    options=opcs_ir_cart,
                    default=opcs_ir_cart[0],
                    label_visibility="collapsed",
                    key="cart_modo_ir",
                    width="stretch",
                )
                if not modo_ir_cart:
                    modo_ir_cart = opcs_ir_cart[0]
            else:
                modo_ir_cart = st.radio(
                    "Exibição de Imposto de Renda:",
                    options=opcs_ir_cart,
                    index=0,
                    horizontal=True,
                    label_visibility="collapsed",
                    key="cart_modo_ir_rad",
                )
        descontar_ir_cart = modo_ir_cart.startswith("🧾")

        c_l1 = st.container()
        with c_l1:
            with st.expander(f"🧾 Lançamentos ({len(st.session_state['lancamentos'])}), Importar B3 (.xlsx) & Backup CSV", expanded=False):
                if st.session_state["lancamentos"]:
                    df_l = pd.DataFrame(st.session_state["lancamentos"])
                    st.dataframe(df_l, use_container_width=True)
                    c_del, c_limp, c_dl = st.columns([2, 1, 1.2], vertical_alignment="bottom")
                    with c_del:
                        op_del = []
                        for i, x in enumerate(st.session_state["lancamentos"]):
                            if _eh_renda_fixa(x.get("tipo_ativo", "")):
                                acao_lbl = "Aplicação" if x.get("tipo", "C") == "C" else "Resgate"
                                op_del.append(f"{i}: {x['data']} | {acao_lbl} R$ {fmt_num(float(x['qtd']) * float(x['preco']))} {x['ticker']}")
                            else:
                                acao_lbl = "Compra" if x.get("tipo", "C") == "C" else "Venda"
                                op_del.append(f"{i}: {x['data']} | {acao_lbl} {x['qtd']:g} {x['ticker']} @ R$ {x['preco']:.2f}")
                        esc_del = st.selectbox("Excluir lançamento:", ["—"] + op_del)
                        if esc_del != "—" and st.button("🗑️ Excluir"):
                            idx_d = int(esc_del.split(":")[0])
                            st.session_state["lancamentos"].pop(idx_d)
                            salvar_dados_usuario_nuvem()
                            st.rerun()
                    with c_limp:
                        if st.button("🧹 Limpar Tudo"):
                            st.session_state["lancamentos"] = []
                            st.session_state["proventos_open_finance"] = []
                            salvar_dados_usuario_nuvem()
                            st.rerun()
                    with c_dl:
                        st.download_button(
                            "📥 Baixar CSV",
                            data=df_l.to_csv(index=False).encode("utf-8"),
                            file_name="lancamentos_carteira_b3.csv",
                            mime="text/csv",
                            use_container_width=True,
                        )

                st.markdown("##### 📥 Importar Extrato da B3 (.xlsx) ou Backup (.csv)")
                st.caption(
                    "💡 **Como baixar suas ações (Nubank e outras corretoras):** acesse **investidor.b3.com.br** → "
                    "**Extratos** → **Negociação** (recomendado para Preço Médio exato) ou **Posição** (inclui Ações, FIIs, ETFs, BDRs e CDBs registrados na B3) e baixe em **Excel (.xlsx)**."
                )
                modo_imp = st.radio(
                    "Modo de importação:",
                    ["Mesclar com lançamentos atuais (evita duplicatas)", "Substituir toda a carteira"],
                    index=0,
                    horizontal=True,
                    key="cart_modo_import",
                )
                arqs_imp = st.file_uploader(
                    "📤 Enviar arquivo(s) da B3 (.xlsx) ou Backup (.csv):",
                    type=["xlsx", "xls", "csv"],
                    accept_multiple_files=True,
                    key="cart_uploader_arquivos",
                )
                if arqs_imp:
                    if st.button("⚡ Processar e Importar Arquivo(s)", type="primary", key="btn_processar_import"):
                        try:
                            set_acoes_b3 = {a["ticker"] for a in todos_ativos}
                            novos_totais: list[dict] = []
                            avisos_totais: list[str] = []
                            for arq_u in arqs_imp:
                                itens_a, av_a = _importar_arquivo_carteira(arq_u.getvalue(), arq_u.name, set_acoes_b3)
                                novos_totais.extend(itens_a)
                                avisos_totais.extend(f"[{arq_u.name}] {msg}" for msg in av_a)

                            if modo_imp.startswith("Mesclar"):
                                nova_cart, n_add, n_ign = _mesclar_lancamentos(st.session_state["lancamentos"], novos_totais)
                                st.session_state["lancamentos"] = nova_cart
                                resumo_msg = f"Importação concluída: **{n_add}** novo(s) lançamento(s) adicionado(s) e **{n_ign}** duplicata(s) ignorada(s)."
                            else:
                                st.session_state["lancamentos"] = novos_totais
                                st.session_state["proventos_open_finance"] = []
                                resumo_msg = f"Carteira substituída com **{len(novos_totais)}** lançamento(s) importado(s)."

                            salvar_dados_usuario_nuvem()
                            st.session_state["_cart_import_feedback"] = (resumo_msg, avisos_totais)
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Erro ao importar arquivo: {exc}")

                fb_imp = st.session_state.pop("_cart_import_feedback", None)
                if fb_imp:
                    st.success(fb_imp[0])
                    for av_m in fb_imp[1]:
                        st.info(av_m)

        c_btn_sync, c_btn_top = st.columns([1.0, 1.0], vertical_alignment="center")
        with c_btn_sync:
            if st.button("🔄 Sincronizar (Open Finance)", use_container_width=True, key="btn_sync_top", help="Sincronizar investimentos via Open Finance (Pluggy / Nubank, PicPay, Banco BV...)"):
                modal_sincronizar_pluggy(tickers_b3)
        with c_btn_top:
            if st.button("➕ Adicionar Lançamento", type="primary", use_container_width=True, key="btn_add_top"):
                modal_adicionar_lancamento(tickers_b3)

        posicoes_rv = {t: p for t, p in posicoes_carteira.items() if not _eh_renda_fixa(p.get("tipo_ativo", ""))}
        lotes_rf_ativos = consolidar_lotes_rf(st.session_state["lancamentos"])
        if not posicoes_rv and not lotes_rf_ativos:
            st.info(
                "Sua carteira ainda está vazia. Clique em **➕ Adicionar Lançamento** ou abra "
                "**🧾 Lançamentos, Importar B3 (.xlsx) & Backup CSV** abaixo para subir seu extrato da B3!"
            )
        else:
            mapa_todos = {a["ticker"]: a for a in todos_ativos}
            tickers_cart = tuple(posicoes_rv.keys())
            tickers_cart_b3 = tuple(t for t in tickers_cart if "-" not in t)  # cripto (SIGLA-BRL) não tem dados de ações
            if tickers_cart:
                faltantes_c = tuple(t for t in tickers_cart_b3 if t not in dados_yf)
                if faltantes_c:
                    dados_yf.update(buscar_yahoo_lote(faltantes_c))
                faltantes_cn = tuple(t for t in tickers_cart_b3 if t not in dados_news)
                if faltantes_cn:
                    dados_news.update(_ler_sentimento_noticias_cache_lote(faltantes_cn))
                _sem_nw_cart = st.session_state.get("rankear_sem_news_tickers", set())
                faltantes_cn_rk = tuple(
                    t for t in tickers_cart_b3
                    if t in rankear_tickers and t not in _sem_nw_cart and _CACHE_NEWS.get(t) is _CACHE_MISS
                )
                if faltantes_cn_rk:
                    dados_news.update(buscar_sentimento_noticias_lote(faltantes_cn_rk))
                faltantes_ci = tuple(t for t in tickers_cart_b3 if t not in dados_i10)
                if faltantes_ci:
                    dados_i10.update(buscar_investidor10_lote(faltantes_ci))
                hist_cart = buscar_divs_e_precos_carteira(tickers_cart)
                mapa_setores_full = carregar_mapa_todos_setores()
            else:
                hist_cart = {}
                mapa_setores_full = {}

            hoje_dt = pd.Timestamp.now(tz=BRT).tz_localize(None)
            hoje_norm_dt = hoje_dt.normalize()
            inicio_12m_dt = hoje_norm_dt - pd.DateOffset(months=12)

            lanc_ord_rv = sorted(
                [l for l in st.session_state["lancamentos"] if not _eh_renda_fixa(l.get("tipo_ativo", ""))],
                key=lambda x: str(x.get("data") or ""),
            )
            tickers_hist = tuple(dict.fromkeys(l["ticker"] for l in lanc_ord_rv))
            vendidos = tuple(t for t in tickers_hist if t not in posicoes_rv)
            if vendidos:
                hist_cart = {**hist_cart, **buscar_divs_e_precos_carteira(vendidos)}
            pagamentos_cart = buscar_pagamentos_proventos(tuple(t for t in tickers_hist if "-" not in t))
            proventos_por_ativo: dict[str, list] = {}
            proventos_a_receber_tot = 0.0
            sem_data_pagamento = []
            for t in tickers_hist:
                lancs_t = [l for l in lanc_ord_rv if l["ticker"] == t]
                divs_yh = hist_cart.get(t, {}).get("divs", pd.Series(dtype=float))
                pags_t = pagamentos_cart.get(t, [])
                proventos_por_ativo[t] = calcular_proventos_recebidos(
                    lancs_t, pags_t, divs_yh, hoje_norm_dt, descontar_ir=descontar_ir_cart
                )
                proventos_a_receber_tot += calcular_proventos_a_receber(
                    lancs_t, pags_t, hoje_norm_dt, descontar_ir=descontar_ir_cart
                )
                if not pags_t and "-" not in t:
                    sem_data_pagamento.append(t)

            # Complementa com proventos (INTEREST) vindos direto do histórico do Open Finance (sem duplicar eventos já calculados)
            for p_of in st.session_state.get("proventos_open_finance", []):
                tk_of = str(p_of.get("ticker") or "").strip().upper()
                dt_of = pd.to_datetime(p_of.get("data"), errors="coerce")
                val_of = float(p_of.get("valor") or 0.0)
                if not tk_of or pd.isna(dt_of) or val_of <= 0.0:
                    continue
                dt_of_n = dt_of.normalize()
                if dt_of_n > hoje_norm_dt:
                    continue
                lista_at = proventos_por_ativo.setdefault(tk_of, [])
                if not any(abs((dt_ex - dt_of_n).days) <= 5 for dt_ex, _ in lista_at):
                    lista_at.append((dt_of_n, val_of))
                    lista_at.sort(key=lambda x: x[0])

            serie_cdi, cdi_aa = (buscar_historico_cdi_bcb() if lotes_rf_ativos else (pd.Series(dtype=float), None))
            tem_ipca_rf = any(str(lt.get("indexador") or "") == "IPCA+" for lt in lotes_rf_ativos)
            serie_ipca = buscar_historico_ipca_bcb() if tem_ipca_rf else pd.Series(dtype=float)

            total_investido_rv = 0.0
            total_atual_rv = 0.0
            total_imposto_rv = 0.0
            divs_total_recebidos = 0.0
            divs_12m_recebidos = 0.0
            itens_tabela_cart = []
            valor_por_setor: dict[str, float] = {}
            valor_por_ativo_pizza: dict[str, float] = {}

            _NOMES_CRIPTO = {
                "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP", "BNB": "BNB", "ADA": "Cardano",
                "DOGE": "Dogecoin", "LTC": "Litecoin", "LINK": "Chainlink", "USDT": "Tether", "USDC": "USD Coin",
            }
            for t, pos in posicoes_rv.items():
                classe_pos = str(pos.get("tipo_ativo") or "Ações")
                if "cripto" in classe_pos.lower() or t.endswith("-BRL"):
                    classe_pos = "Criptomoedas"
                if classe_pos in ("FIIs", "ETFs", "BDRs", "Criptomoedas"):
                    # Sem Fundamentus/ranking: preço (Yahoo), proventos e retorno
                    px_s_e = hist_cart.get(t, {}).get("px", pd.Series(dtype=float))
                    cot_e = (dados_yf.get(t) or {}).get("cotacao_yf") or (float(px_s_e.iloc[-1]) if not px_s_e.empty else pos["pm"])
                    cot_e = float(cot_e or 0.0)
                    qtd_e, pm_e, inv_e = pos["qtd"], pos["pm"], pos["custo"]
                    saldo_e = qtd_e * cot_e
                    div_tot_e = sum(v for _, v in proventos_por_ativo.get(t, []))
                    divs_s_e = hist_cart.get(t, {}).get("divs", pd.Series(dtype=float))
                    dpa12_e = float(divs_s_e[divs_s_e.index > inicio_12m_dt].sum()) if (divs_s_e is not None and not divs_s_e.empty) else 0.0
                    dy_e = (dpa12_e / cot_e * 100.0) if cot_e > 0 else 0.0
                    sigla_e = t[:-4] if t.endswith("-BRL") else t
                    if classe_pos == "Criptomoedas":
                        nome_e = _NOMES_CRIPTO.get(sigla_e, sigla_e)
                    else:
                        nome_e = (dados_yf.get(t) or {}).get("nome") or sigla_e
                    total_investido_rv += inv_e
                    itens_tabela_cart.append({
                        "ticker": t, "nome": nome_e, "cotacao": cot_e, "classe": classe_pos,
                        "qtd": qtd_e, "pm": pm_e, "inv": inv_e, "saldo_bruto": saldo_e, "saldo": saldo_e,
                        "ganho_cap": saldo_e - inv_e, "ir_est": 0.0, "div_tot": div_tot_e,
                        "var_pct": ((cot_e / pm_e) - 1) * 100 if pm_e > 0 else 0.0,
                        "rent_pct": (((saldo_e + div_tot_e) / inv_e) - 1) * 100 if inv_e > 0 else 0.0,
                        "setor_t": classe_pos, "dpa_12m": dpa12_e, "dy_12m": dy_e,
                    })
                    continue
                base = mapa_todos.get(t)
                if not base:
                    yf_b = dados_yf.get(t, {})
                    cot_fb = yf_b.get("cotacao_yf")
                    if not cot_fb:
                        px_s = hist_cart.get(t, {}).get("px", pd.Series(dtype=float))
                        cot_fb = float(px_s.iloc[-1]) if not px_s.empty else pos["pm"]
                    base = {"ticker": t, "cotacao": cot_fb, "pl": None, "pvp": None, "roe": None, "lpa": None, "vpa": None, "dpa_12m": 0.0, "dy_12m": 0.0}

                item_val = montar_item_completo(base)
                cot = item_val["cotacao"]
                qtd = pos["qtd"]
                pm = pos["pm"]
                inv = pos["custo"]
                saldo = qtd * cot
                ganho_cap = saldo - inv

                prov_t = proventos_por_ativo.get(t, [])
                div_ativo_tot = sum(v for _, v in prov_t)
                div_ativo_12m = sum(v for d, v in prov_t if d > inicio_12m_dt)

                var_pct = ((cot / pm) - 1) * 100 if pm > 0 else 0.0
                rent_pct = (((saldo + div_ativo_tot) / inv) - 1) * 100 if inv > 0 else 0.0

                total_investido_rv += inv
                setor_t = mapa_setores_full.get(t, pos.get("tipo_ativo", "Outros"))

                itens_tabela_cart.append({
                    **item_val,
                    "classe": "Ações",
                    "qtd": qtd, "pm": pm, "inv": inv, "saldo_bruto": saldo, "saldo": saldo,
                    "ganho_cap": ganho_cap, "ir_est": 0.0, "div_tot": div_ativo_tot,
                    "var_pct": var_pct, "rent_pct": rent_pct, "setor_t": setor_t,
                })

            ir_rv_map = _calcular_ir_rv_posicoes(itens_tabela_cart) if descontar_ir_cart else {}
            for it_rv in itens_tabela_cart:
                ir_rv = ir_rv_map.get(it_rv["ticker"], 0.0)
                saldo_liq_rv = max(0.0, it_rv["saldo_bruto"] - ir_rv)
                ganho_liq_rv = saldo_liq_rv - it_rv["inv"]
                it_rv["ir_est"] = ir_rv
                it_rv["saldo"] = saldo_liq_rv
                it_rv["ganho_cap"] = ganho_liq_rv
                it_rv["var_pct"] = ((saldo_liq_rv / it_rv["inv"]) - 1) * 100 if it_rv["inv"] > 0 else 0.0
                it_rv["rent_pct"] = (((saldo_liq_rv + it_rv["div_tot"]) / it_rv["inv"]) - 1) * 100 if it_rv["inv"] > 0 else 0.0
                total_atual_rv += saldo_liq_rv
                total_imposto_rv += ir_rv
                valor_por_setor[it_rv["setor_t"]] = valor_por_setor.get(it_rv["setor_t"], 0.0) + saldo_liq_rv
                valor_por_ativo_pizza[it_rv["ticker"]] = valor_por_ativo_pizza.get(it_rv["ticker"], 0.0) + saldo_liq_rv

            total_investido_rf = 0.0
            total_bruto_rf = 0.0
            total_liquido_rf = 0.0
            total_imposto_rf = 0.0
            itens_tabela_rf = []
            for lt in lotes_rf_ativos:
                val_r = _valorizar_lote_rf(lt, hoje_norm_dt, serie_cdi, cdi_aa, serie_ipca)
                val_rf_exib = val_r["valor_liquido"] if descontar_ir_cart else val_r["valor_bruto"]
                total_investido_rf += val_r["valor_aplicado"]
                total_bruto_rf += val_r["valor_bruto"]
                total_liquido_rf += val_rf_exib
                total_imposto_rf += (val_r["iof"] + val_r["ir"]) if descontar_ir_cart else 0.0
                valor_por_setor["Renda Fixa (CDB/LCI/LCA)"] = valor_por_setor.get("Renda Fixa (CDB/LCI/LCA)", 0.0) + val_rf_exib
                valor_por_ativo_pizza[lt["ticker"]] = valor_por_ativo_pizza.get(lt["ticker"], 0.0) + val_rf_exib
                itens_tabela_rf.append({**lt, **val_r})

            # Totais incluem proventos de ativos que já foram vendidos
            divs_atuais_rv = sum(r["div_tot"] for r in itens_tabela_cart)
            divs_total_recebidos = sum(v for evs in proventos_por_ativo.values() for _, v in evs)
            divs_12m_recebidos = sum(v for evs in proventos_por_ativo.values() for d, v in evs if d > inicio_12m_dt)

            total_investido = total_investido_rv + total_investido_rf
            total_atual = total_atual_rv + total_liquido_rf
            ganho_cap_rv = total_atual_rv - total_investido_rv
            ganho_liq_rf = total_liquido_rf - total_investido_rf
            ganho_cap_tot = total_atual - total_investido
            lucro_total = ganho_cap_tot + divs_total_recebidos
            var_cart_pct = ((total_atual / total_investido) - 1) * 100 if total_investido > 0 else 0.0
            rent_total_pct = ((lucro_total / total_investido) * 100) if total_investido > 0 else 0.0

            lanc_all_rf = [l for l in st.session_state["lancamentos"] if _eh_renda_fixa(l.get("tipo_ativo", ""))]
            precos_atuais = {r["ticker"]: r["cotacao"] for r in itens_tabela_cart}

            def _valor_carteira_em(lancs: list[dict], dt_ref: pd.Timestamp) -> tuple[float, float]:
                """(valor aplicado, valor de mercado líquido de impostos estimados) da carteira na data."""
                eh_hoje = dt_ref.normalize() >= hoje_norm_dt
                aplicado, saldo = 0.0, 0.0
                posicoes = calcular_posicao_em([l for l in lancs if not _eh_renda_fixa(l.get("tipo_ativo", ""))], dt_ref)
                itens_rv_dt = []
                for t, v in posicoes.items():
                    if eh_hoje and t in precos_atuais:
                        px = precos_atuais[t]
                    else:
                        px_ser = hist_cart.get(t, {}).get("px", pd.Series(dtype=float))
                        sub = px_ser[px_ser.index.normalize() <= dt_ref.normalize()] if not px_ser.empty else px_ser
                        px = float(sub.iloc[-1]) if not sub.empty else v["pm"]
                    aplicado += v["custo"]
                    classe_dt = str(v.get("tipo_ativo") or "Ações")
                    if "cripto" in classe_dt.lower() or t.endswith("-BRL"):
                        classe_dt = "Criptomoedas"
                    itens_rv_dt.append({
                        "ticker": t,
                        "classe": classe_dt,
                        "inv": v["custo"],
                        "saldo_bruto": v["qtd"] * px,
                    })
                if itens_rv_dt:
                    ir_dt_map = _calcular_ir_rv_posicoes(itens_rv_dt) if descontar_ir_cart else {}
                    for it_dt in itens_rv_dt:
                        saldo += max(0.0, it_dt["saldo_bruto"] - ir_dt_map.get(it_dt["ticker"], 0.0))
                dt_rf = hoje_norm_dt if eh_hoje else dt_ref.normalize()
                for lt in consolidar_lotes_rf(lancs, dt_limite=dt_rf):
                    aplicado += float(lt["valor"])
                    val_rf_dt = _valorizar_lote_rf(lt, dt_rf, serie_cdi, cdi_aa, serie_ipca)
                    saldo += val_rf_dt["valor_liquido"] if descontar_ir_cart else val_rf_dt["valor_bruto"]
                return aplicado, saldo

            todos_proventos = sorted(ev for evs in proventos_por_ativo.values() for ev in evs)
            serie_rent = calcular_serie_rentabilidade(
                sorted(st.session_state["lancamentos"], key=lambda x: x["data"]),
                todos_proventos,
                lambda lancs, d: _valor_carteira_em(lancs, d)[1],
                hoje_norm_dt,
            )
            rent_12m = rentabilidade_no_periodo(serie_rent, inicio_12m_dt)
            rent_desde_inicio = float(serie_rent.iloc[-1]) if not serie_rent.empty else 0.0
            ult_12m = serie_rent[serie_rent.index > inicio_12m_dt]
            base_12m = (1.0 + rent_desde_inicio / 100.0) / (1.0 + rent_12m / 100.0) if rent_12m > -100 else 1.0
            spark_12m = [((1.0 + v / 100.0) / base_12m - 1.0) * 100.0 for v in ult_12m]

            if descontar_ir_cart:
                dica_pat = "Valor líquido estimado da carteira (já descontando impostos devidos) e variação sobre o valor investido."
                if total_imposto_rv > 0.0:
                    dica_pat += f" IR estimado em Renda Variável: R$ {fmt_num(total_imposto_rv)}."
                if lotes_rf_ativos:
                    dica_pat += (
                        f" Renda Fixa líquida: R$ {fmt_num(total_liquido_rf)} "
                        f"(rendimento {_brl_sinal(ganho_liq_rf)}; IR/IOF estimado R$ {fmt_num(total_imposto_rf)})."
                    )
                dica_prov = "Dividendos e JCP (valores líquidos, já descontando IRRF sobre JCP) pagos até hoje, conforme a data de pagamento do Fundamentus."
                if sem_data_pagamento:
                    dica_prov = (
                        "Dividendos e JCP (valores líquidos após IRRF). Sem data de pagamento para "
                        f"{', '.join(sem_data_pagamento)}: nesses ativos vale a data ex do Yahoo Finance, "
                        "que pode incluir valores ainda não pagos."
                    )
            else:
                dica_pat = "Valor bruto da carteira (sem desconto de impostos) e variação sobre o valor investido."
                if lotes_rf_ativos:
                    dica_pat += f" Renda Fixa bruta: R$ {fmt_num(total_liquido_rf)} (rendimento bruto {_brl_sinal(ganho_liq_rf)})."
                dica_prov = "Dividendos e JCP (valores brutos, sem desconto de IRRF sobre JCP) pagos até hoje, conforme a data de pagamento do Fundamentus."
                if sem_data_pagamento:
                    dica_prov = (
                        "Dividendos e JCP (valores brutos). Sem data de pagamento para "
                        f"{', '.join(sem_data_pagamento)}: nesses ativos vale a data ex do Yahoo Finance, "
                        "que pode incluir valores ainda não pagos."
                    )

            st.markdown(CSS_PAINEL_CARTEIRA, unsafe_allow_html=True)
            st.markdown(
                html_cards_carteira(
                    total_atual, total_investido, var_cart_pct, lucro_total, ganho_cap_tot,
                    divs_12m_recebidos, divs_total_recebidos, rent_12m, rent_desde_inicio,
                    spark_12m, serie_rent.tolist(), dica_pat, dica_prov,
                    divs_a_receber=proventos_a_receber_tot, modo_liquido=descontar_ir_cart,
                ),
                unsafe_allow_html=True,
            )
            if descontar_ir_cart:
                if total_imposto_rv > 0.0 or total_imposto_rf > 0.0:
                    partes_imp = []
                    if total_imposto_rv > 0.0:
                        partes_imp.append(f"IR Renda Variável: R$ {fmt_num(total_imposto_rv)}")
                    if total_imposto_rf > 0.0:
                        partes_imp.append(f"IR/IOF Renda Fixa: R$ {fmt_num(total_imposto_rf)}")
                    st.caption(
                        f"🧾 Valores da carteira exibidos já líquidos dos impostos devidos estimados ({' · '.join(partes_imp)} · IRRF sobre proventos já descontado)."
                    )
            else:
                st.caption("💰 Valores da carteira exibidos no modo bruto (sem desconto de IR/IOF estimado e sem IRRF sobre proventos).")
            if sem_data_pagamento:
                st.caption(f"⚠️ Proventos de {', '.join(sem_data_pagamento)} sem data de pagamento disponível: estimados pela data ex.")
            if divs_total_recebidos == 0.0 and lanc_ord_rv:
                dts_rv_v = [pd.to_datetime(l.get("data"), errors="coerce") for l in lanc_ord_rv]
                dts_rv_v = [d for d in dts_rv_v if pd.notna(d)]
                dt_min_rv_s = min(dts_rv_v).strftime("%d/%m/%Y") if dts_rv_v else "—"
                st.caption(
                    f"ℹ️ Proventos recebidos somam apenas pagamentos com Data-Com e Data de Pagamento após a data de compra "
                    f"(compra mais antiga registrada em Renda Variável: **{dt_min_rv_s}**). Se importou via *Extrato de Posição*, "
                    f"as datas ficam como o dia da importação — importe o *Extrato de Negociação* ou edite as datas em **🧾 Lançamentos**."
                )

            def _classe_ativo(l: dict) -> str:
                tipo = l.get("tipo_ativo", "Ações")
                return "Renda Fixa" if _eh_renda_fixa(tipo) else tipo

            tipos_presentes = list(dict.fromkeys(
                [_classe_ativo(pos) for pos in posicoes_rv.values()] + (["Renda Fixa"] if lotes_rf_ativos else [])
            ))
            tipos_historico = list(dict.fromkeys(_classe_ativo(l) for l in st.session_state["lancamentos"]))

            g_esq, g_dir = st.columns([1.5, 1])
            with g_esq:
                with st.container(border=True):
                    c_tit, c_per, c_tipo = st.columns([1.7, 1.1, 1.0], vertical_alignment="center")
                    with c_tit:
                        st.markdown("<div class='pc-titulo'>Evolução do Patrimônio</div>", unsafe_allow_html=True)
                    with c_per:
                        periodo_ev = st.selectbox(
                            "Período:", ["Últimos 12 Meses", "Últimos 6 Meses", "Ano Atual", "Desde o Início"],
                            label_visibility="collapsed", key="cart_ev_periodo",
                        )
                    with c_tipo:
                        tipo_ev = st.selectbox(
                            "Tipo:", ["Todos os tipos"] + tipos_historico, label_visibility="collapsed", key="cart_ev_tipo",
                        )

                    lancs_ev = [
                        l for l in st.session_state["lancamentos"]
                        if tipo_ev == "Todos os tipos" or _classe_ativo(l) == tipo_ev
                    ]
                    mes_atual = hoje_norm_dt.to_period("M")
                    if periodo_ev == "Últimos 12 Meses":
                        mes_ini = mes_atual - 12
                    elif periodo_ev == "Últimos 6 Meses":
                        mes_ini = mes_atual - 6
                    elif periodo_ev == "Ano Atual":
                        mes_ini = pd.Period(year=hoje_norm_dt.year, month=1, freq="M")
                    else:
                        datas_ev = [pd.to_datetime(l["data"]) for l in lancs_ev]
                        mes_ini = min(min(datas_ev).to_period("M"), mes_atual) if datas_ev else mes_atual

                    labels_mes, vals_aplicado, vals_ganho = [], [], []
                    for mes in pd.period_range(mes_ini, mes_atual, freq="M"):
                        dt_m = hoje_norm_dt if mes == mes_atual else mes.end_time.normalize()
                        ap_m, sal_m = _valor_carteira_em(lancs_ev, dt_m)
                        labels_mes.append(mes.strftime("%m/%y"))
                        vals_aplicado.append(ap_m)
                        vals_ganho.append(sal_m - ap_m)
                    st.markdown(html_grafico_evolucao(labels_mes, vals_aplicado, vals_ganho), unsafe_allow_html=True)

            with g_dir:
                with st.container(border=True):
                    c_tit_r, c_modo_r = st.columns([1.4, 1.0], vertical_alignment="center")
                    with c_tit_r:
                        st.markdown("<div class='pc-titulo'>Ativos na Carteira</div>", unsafe_allow_html=True)
                    with c_modo_r:
                        modo_pizza = st.selectbox(
                            "Ativos na Carteira:", ["Todos os tipos"] + tipos_presentes + ["Por Ativo", "Por Setor"],
                            label_visibility="collapsed", key="cart_rosca_modo",
                        )
                    classe_por_ticker = {t: _classe_ativo(pos) for t, pos in posicoes_rv.items()}
                    classe_por_ticker.update({lt["ticker"]: "Renda Fixa" for lt in lotes_rf_ativos})
                    if modo_pizza == "Por Ativo":
                        dados_rosca = valor_por_ativo_pizza
                    elif modo_pizza == "Por Setor":
                        dados_rosca = valor_por_setor
                    elif modo_pizza == "Todos os tipos":
                        dados_rosca = {}
                        for t, v in valor_por_ativo_pizza.items():
                            classe = classe_por_ticker.get(t, "Outros")
                            dados_rosca[classe] = dados_rosca.get(classe, 0.0) + v
                    else:
                        dados_rosca = {t: v for t, v in valor_por_ativo_pizza.items() if classe_por_ticker.get(t) == modo_pizza}
                    st.markdown(html_rosca_carteira(dados_rosca), unsafe_allow_html=True)

            css_c = (
                "<style>"
                "div[data-testid='stAppViewContainer'] div[role='tabpanel']:has(.cart-sec-card) div[data-testid='stElementContainer']:has([data-testid='stMarkdownContainer']>style:only-child){"
                "display:none!important;margin:0!important;padding:0!important;height:0!important;}"
                "div[data-testid='stAppViewContainer'] div[role='tabpanel']:has(.cart-sec-card) div[data-testid='stVerticalBlock']:not([data-testid='stColumn'] *):not([data-testid='stExpander'] *){"
                "gap:26px!important;row-gap:26px!important;}"
                "div[data-testid='stAppViewContainer'] div[role='tabpanel']:has(.cart-sec-card) div[data-testid='stHorizontalBlock']:not([data-testid='stColumn'] *):not([data-testid='stExpander'] *){"
                "gap:26px!important;column-gap:26px!important;row-gap:26px!important;margin-bottom:0!important;}"
                "div[data-testid='stAppViewContainer'] div[role='tabpanel']:has(.cart-sec-card) div[data-testid='stMarkdownContainer']>div[style*='grid-template-columns']{"
                "gap:26px!important;column-gap:26px!important;row-gap:26px!important;}"
                "details.cart-sec-card{border:1px solid rgba(148,163,184,0.26);border-radius:14px;background:rgba(255,255,255,0.02);margin:0;overflow:hidden;box-shadow:0 4px 16px rgba(0,0,0,0.22);box-sizing:border-box;width:100%;}"
                "details.cart-sec-card>summary.cart-sec-summary{list-style:none;cursor:pointer;outline:none;user-select:none;padding:13px 18px;background:linear-gradient(90deg,rgba(255,255,255,0.04) 0%,rgba(15,23,42,0.50) 100%);display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;transition:background 0.15s ease;}"
                "details.cart-sec-card>summary.cart-sec-summary:hover{background:linear-gradient(90deg,rgba(255,255,255,0.065) 0%,rgba(30,41,59,0.58) 100%);}"
                "details.cart-sec-card[open]>summary.cart-sec-summary{border-bottom:1px solid rgba(148,163,184,0.22);}"
                "details.cart-sec-card>summary.cart-sec-summary::-webkit-details-marker{display:none;}"
                "details.cart-sec-card>summary.cart-sec-summary::marker{display:none;content:'';}"
                ".cart-sec-left{display:flex;align-items:center;gap:12px;min-width:0;flex-wrap:wrap;}"
                ".cart-sec-grip{opacity:0.38;font-size:14px;letter-spacing:-2px;user-select:none;}"
                ".cart-sec-icon{width:34px;height:34px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:15px;font-weight:800;flex-shrink:0;}"
                ".cart-sec-title{font-size:16px;font-weight:700;color:#f8fafc;line-height:1.2;}"
                ".cart-sec-cmp{display:flex;align-items:center;gap:16px;flex-wrap:wrap;border-left:1px solid rgba(148,163,184,0.22);padding-left:14px;margin-left:4px;}"
                ".cart-sec-stat-l{display:flex;flex-direction:column;align-items:flex-start;gap:2px;min-width:64px;}"
                ".cart-sec-right{display:flex;align-items:center;gap:22px;flex-wrap:wrap;margin-left:auto;}"
                ".cart-sec-stat{display:flex;flex-direction:column;align-items:flex-end;gap:2px;min-width:64px;}"
                ".cart-sec-stat-lbl{font-size:11px;color:rgba(203,213,225,0.68);line-height:1.15;white-space:nowrap;}"
                ".cart-sec-stat-val{font-size:14.5px;font-weight:700;color:#f8fafc;line-height:1.2;white-space:nowrap;}"
                ".cart-sec-pill{display:inline-flex;align-items:center;gap:4px;padding:2px 10px;border-radius:999px;font-size:13px;font-weight:700;line-height:1.3;white-space:nowrap;}"
                ".cart-sec-chev{width:30px;height:30px;border-radius:50%;background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.14);color:#cbd5e1;display:inline-flex;align-items:center;justify-content:center;font-size:14px;transition:transform 0.18s ease,background 0.15s ease;flex-shrink:0;}"
                "details.cart-sec-card:not([open]) .cart-sec-chev{transform:rotate(180deg);}"
                ".cart-wrap{width:100%;overflow-x:auto;overflow-y:hidden;margin:0;}"
                ".cart-table{width:100%;border-collapse:collapse;font-size:13px;line-height:1.4;margin:0;}"
                ".cart-table th{position:relative;user-select:none;background-color:rgba(128,128,128,0.15);text-align:left;padding:9px 10px;border-bottom:1px solid rgba(148,163,184,0.28);border-right:1px solid rgba(128,128,128,0.22);font-weight:600;font-size:12px;overflow:hidden;text-overflow:ellipsis;}"
                ".cart-table td{padding:9px 10px;border-bottom:1px solid rgba(128,128,128,0.18);border-right:1px solid rgba(128,128,128,0.12);vertical-align:middle;overflow-wrap:break-word;}"
                ".cart-table tbody tr:last-child td{border-bottom:none;}"
                ".cart-table tr:hover td{background-color:rgba(128,128,128,0.08);}"
                ".col-resizer{position:absolute;top:0;right:0;width:8px;height:100%;cursor:col-resize;z-index:10;}"
                ".col-resizer:hover,.col-resizer.resizing{background:rgba(96,165,250,0.55);}"
                ".cart-table .cv{display:inline!important;visibility:visible!important;opacity:1!important;}"
                ".cart-table th.cart-col-del,.cart-table td.cart-col-del{width:96px;min-width:96px;text-align:center;}"
                ".cart-act-wrap{display:inline-flex;align-items:center;justify-content:center;gap:6px;}"
                ".cart-edit-btn{display:inline-flex;align-items:center;justify-content:center;width:34px;height:34px;border-radius:8px;"
                "cursor:pointer;user-select:none;font-size:14px;line-height:1;border:1px solid rgba(59,130,246,0.42);"
                "background:rgba(59,130,246,0.12);transition:background 0.15s ease,border-color 0.15s ease,transform 0.1s ease;}"
                ".cart-edit-btn:hover{background:rgba(59,130,246,0.30);border-color:#60a5fa;}"
                ".cart-edit-btn:active{transform:scale(0.94);}"
                ".cart-del-btn{display:inline-flex;align-items:center;justify-content:center;width:34px;height:34px;border-radius:8px;"
                "cursor:pointer;user-select:none;font-size:15px;line-height:1;border:1px solid rgba(239,68,68,0.38);"
                "background:rgba(239,68,68,0.10);transition:background 0.15s ease,border-color 0.15s ease,transform 0.1s ease;}"
                ".cart-del-btn:hover{background:rgba(239,68,68,0.28);border-color:#ef4444;}"
                ".cart-del-btn:active{transform:scale(0.94);}"
                ".rf-bank-row{display:inline-flex;align-items:center;gap:5px;margin-top:4px;}"
                ".rf-bank-select{background:#151922;color:#e2e8f0;border:1px solid rgba(148,163,184,0.30);"
                "border-radius:6px;padding:2px 6px;font-size:11.5px;line-height:1.3;cursor:pointer;max-width:170px;outline:none;}"
                ".rf-bank-select:hover,.rf-bank-select:focus{border-color:#60a5fa;}"
                "div[data-testid='stElementContainer']:has(input[aria-label='cart_del_bridge_input']),"
                "div.element-container:has(input[aria-label='cart_del_bridge_input']),"
                "div[data-testid='stElementContainer']:has(input[aria-label='cart_edit_bridge_input']),"
                "div.element-container:has(input[aria-label='cart_edit_bridge_input']),"
                "div[data-testid='stElementContainer']:has(input[aria-label='cart_rf_bank_bridge_input']),"
                "div.element-container:has(input[aria-label='cart_rf_bank_bridge_input']){"
                "position:fixed!important;left:-9999px!important;top:0!important;width:1px!important;height:1px!important;"
                "opacity:0!important;pointer-events:none!important;overflow:hidden!important;margin:0!important;padding:0!important;}"
                "div[data-testid='stVerticalBlockBorderWrapper']:has(> div[data-testid='stVerticalBlock'] > div[data-testid='stElementContainer']:only-child details.cart-sec-card){"
                "border:none!important;padding:0!important;background:transparent!important;box-shadow:none!important;}"
                "div[data-testid='stMarkdownContainer']:has(> details.cart-sec-card){margin:0!important;padding:0!important;}"
                "details.cart-sec-card>summary.cart-sec-summary{margin:0!important;}"
                "</style>"
            )
            st.markdown(css_c, unsafe_allow_html=True)

            def _ao_clicar_excluir_cart():
                raw_del = st.session_state.get("cart_del_bridge", "").strip()
                st.session_state["cart_del_bridge"] = ""
                if not raw_del:
                    return
                partes = raw_del.rsplit("|", 2)
                tk_del_ev = partes[0].strip()
                idx_del_ev = int(partes[1]) if len(partes) >= 3 and partes[1].strip().isdigit() else None
                if tk_del_ev:
                    st.session_state["_cart_del_req"] = (tk_del_ev, idx_del_ev)

            def _ao_clicar_editar_cart():
                raw_ed = st.session_state.get("cart_edit_bridge", "").strip()
                st.session_state["cart_edit_bridge"] = ""
                if not raw_ed:
                    return
                partes = raw_ed.rsplit("|", 2)
                tk_ed_ev = partes[0].strip()
                idx_ed_ev = int(partes[1]) if len(partes) >= 3 and partes[1].strip().isdigit() else None
                if tk_ed_ev or idx_ed_ev is not None:
                    st.session_state["_cart_edit_req"] = (tk_ed_ev, idx_ed_ev)

            def _ao_mudar_banco_rf():
                raw_bk = st.session_state.get("cart_rf_bank_bridge", "").strip()
                st.session_state["cart_rf_bank_bridge"] = ""
                if not raw_bk or "|" not in raw_bk:
                    return
                idx_s, resto = raw_bk.split("|", 1)
                if not idx_s.strip().isdigit():
                    return
                idx_bk = int(idx_s.strip())
                novo_bk = resto.rsplit("|", 1)[0].strip()
                lancs_cur = st.session_state.get("lancamentos", [])
                if not (0 <= idx_bk < len(lancs_cur)):
                    return
                if novo_bk == "__OUTRO__":
                    st.session_state["_cart_rf_bank_custom_idx"] = idx_bk
                else:
                    nova_lista = list(lancs_cur)
                    nova_lista[idx_bk] = {**nova_lista[idx_bk], "instituicao": novo_bk}
                    st.session_state["lancamentos"] = nova_lista
                    salvar_dados_usuario_nuvem()

            st.text_input(
                "cart_del_bridge_input",
                key="cart_del_bridge",
                label_visibility="collapsed",
                on_change=_ao_clicar_excluir_cart,
            )
            st.text_input(
                "cart_edit_bridge_input",
                key="cart_edit_bridge",
                label_visibility="collapsed",
                on_change=_ao_clicar_editar_cart,
            )
            st.text_input(
                "cart_rf_bank_bridge_input",
                key="cart_rf_bank_bridge",
                label_visibility="collapsed",
                on_change=_ao_mudar_banco_rf,
            )
            _req_excluir = st.session_state.pop("_cart_del_req", None)
            _req_editar = st.session_state.pop("_cart_edit_req", None)
            _req_rf_bank_idx = st.session_state.pop("_cart_rf_bank_custom_idx", None)
            if _req_excluir:
                modal_excluir_lancamentos(_req_excluir[0], _req_excluir[1])
            elif _req_editar:
                modal_editar_lancamentos(_req_editar[0], _req_editar[1])
            elif _req_rf_bank_idx is not None:
                modal_alterar_banco_rf(_req_rf_bank_idx)

            def _cor_sinal_cart(val: float | None, casas: int = 2) -> str:
                if val is None:
                    return "#94a3b8"
                v_rnd = round(float(val), casas)
                if v_rnd > 0:
                    return "#22c55e"
                if v_rnd < 0:
                    return "#ef4444"
                return "#ffffff"

            def _fmt_pct_sinal_cart(val: float, casas: int = 2) -> str:
                v_rnd = round(float(val), casas)
                cor_s = _cor_sinal_cart(val, casas)
                txt_s = f"{val:+.{casas}f}%" if v_rnd != 0 else f"{0.0:.{casas}f}%"
                return f"<span style='color:{cor_s}; font-weight:600;'>{txt_s}</span>"

            def _ok(v) -> bool:
                return v is not None and not (isinstance(v, float) and v != v)

            def _first(*vals):
                for v in vals:
                    if _ok(v):
                        return v
                return None

            def _cel_num(v, casas: int = 2, prefixo: str = "", sufixo: str = "", vazio: str = "—", colorir: bool = True) -> str:
                if not _ok(v):
                    return f"<span class='cv'>{vazio}</span>"
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    return f"<span class='cv'>{vazio}</span>"
                cor_c = _cor_sinal_cart(fv, casas) if colorir else "#ffffff"
                return f"<span class='cv' style='color:{cor_c}; font-weight:600;'>{prefixo}{fmt_num(fv, casas)}{sufixo}</span>"

            def _td_excluir(ticker: str, lanc_idx: int | None = None) -> str:
                tk_attr = html.escape(ticker, quote=True)
                idx_attr = str(lanc_idx) if lanc_idx is not None else ""
                return (
                    "<td class='cart-col-del'>"
                    "<div class='cart-act-wrap'>"
                    f"<span class='cart-edit-btn' role='button' tabindex='0' data-tk='{tk_attr}' data-idx='{idx_attr}' title='Editar lançamento'>✏️</span>"
                    f"<span class='cart-del-btn' role='button' tabindex='0' data-tk='{tk_attr}' data-idx='{idx_attr}' title='Excluir lançamento'>🗑️</span>"
                    "</div>"
                    "</td>"
                )

            def _fmt_qtd_cart(q: float) -> str:
                q = float(q)
                if q.is_integer():
                    return f"{int(q):,}".replace(",", ".")
                return f"{q:.8f}".rstrip("0").rstrip(".").replace(".", ",")

            def _html_pm(pm_v: float, cot_v: float) -> str:
                pm_rnd, cot_rnd = round(float(pm_v), 2), round(float(cot_v), 2)
                cor_pm = "#22c55e" if pm_rnd < cot_rnd else ("#ef4444" if pm_rnd > cot_rnd else "#ffffff")
                return f"<span style='color:{cor_pm}; font-weight:600;'>R$ {fmt_num(pm_v)}</span>"

            def _brl_dif_cart(v: float) -> str:
                rnd = round(float(v), 2)
                sinal = "+" if rnd > 0 else ("-" if rnd < 0 else "")
                return f"{sinal}R$ {fmt_num(abs(v))}"

            def _resumo_secao(itens: list[dict]) -> dict:
                inv_s = sum(x["inv"] for x in itens)
                sal_s = sum(x["saldo"] for x in itens)
                div_s = sum(x["div_tot"] for x in itens)
                return {
                    "n": len(itens),
                    "inv": inv_s,
                    "saldo": sal_s,
                    "var": ((sal_s / inv_s) - 1) * 100 if inv_s > 0 else 0.0,
                    "rent": (((sal_s + div_s - inv_s) / inv_s) * 100) if inv_s > 0 else 0.0,
                    "pct": (sal_s / total_atual * 100) if total_atual > 0 else 0.0,
                }

            def _aviso_vazio(msg_html: str) -> str:
                return f"<div style='padding:14px 18px; font-size:13px; color:rgba(203,213,225,0.78);'>{msg_html}</div>"

            itens_acoes = sorted([r for r in itens_tabela_cart if r.get("classe", "Ações") == "Ações"], key=lambda x: x["saldo"], reverse=True)
            itens_fiis = sorted([r for r in itens_tabela_cart if r.get("classe") in ("FIIs", "ETFs", "BDRs")], key=lambda x: x["saldo"], reverse=True)
            itens_cripto = sorted([r for r in itens_tabela_cart if r.get("classe") == "Criptomoedas"], key=lambda x: x["saldo"], reverse=True)

            # ------------------------- AÇÕES -------------------------
            if itens_acoes:
                rows_c = []
                fav_set_c = set(st.session_state.get("favoritos", []))
                for r in itens_acoes:
                    cot = r["cotacao"]
                    pct_cart = (r["saldo"] / total_atual * 100) if total_atual > 0 else 0.0
                    _i10r = dados_i10.get(r["ticker"]) or {}
                    _yfr = dados_yf.get(r["ticker"]) or dados_yf_leve.get(r["ticker"]) or {}

                    lpa_v = _first(r.get("lpa"), _i10r.get("lpa_i10"), _yfr.get("lpa_yf"))
                    vpa_v = _first(r.get("vpa"), _i10r.get("vpa_i10"), _yfr.get("vpa_yf"))
                    pl_v = _first(r.get("pl"), _i10r.get("pl_i10") if (lpa_v is None or float(lpa_v) > 0) else None)
                    pvp_v = _first(r.get("pvp"), _i10r.get("pvp_i10") if (vpa_v is None or float(vpa_v) > 0) else None)
                    roe_v = _first(r.get("roe"), _i10r.get("roe_i10"), _yfr.get("roe_yf"))
                    dy_v = r.get("dy_12m") if (_ok(r.get("dy_12m")) and float(r.get("dy_12m")) > 0) else _first(_i10r.get("dy_i10"), r.get("dy_12m"))
                    dpa12_v = r.get("dpa_12m") if (_ok(r.get("dpa_12m")) and float(r.get("dpa_12m")) > 0) else _first(
                        _yfr.get("dpa_12m_yf"),
                        (float(cot) * float(dy_v) / 100.0) if (_ok(dy_v) and float(dy_v) > 0 and cot) else None,
                        r.get("dpa_12m"),
                    )

                    if _ok(pvp_v):
                        cor_pvp = "#22c55e" if float(pvp_v) < 1 else "#ef4444"
                        pvp_html = f"<span class='cv' style='color:{cor_pvp}; font-weight:600;'>{fmt_num(float(pvp_v))} {'🟢' if float(pvp_v) < 1 else '🔴'}</span>"
                    else:
                        pvp_html = "<span class='cv'>—</span>"

                    sufixo_6a = "*" if 0 < r.get("anos_hist", 0) < 6 else ""
                    nome_esc_c = html.escape(r["nome"])
                    setor_exib_c = r.get("setor_nome") or SETOR_CURTO.get(r["setor_t"], r["setor_t"])
                    setor_badge_c = f"<br><small style='opacity:0.72;'>{html.escape(setor_exib_c)}</small>" if setor_exib_c else ""
                    estrela_c = " ⭐" if r["ticker"] in fav_set_c else ""
                    logo_c = html_logo_ativo(r["ticker"], r.get("logo_i10", ""), size=36, radius=7)

                    ir_badge_c = f" <small style='opacity:0.74;'>(IR est. -R$ {fmt_num(r['ir_est'])})</small>" if (descontar_ir_cart and float(r.get("ir_est") or 0.0) > 0.005) else ""
                    lbl_saldo_c = "Líquido" if descontar_ir_cart else "Atual"
                    rows_c.append(
                        "<tr>"
                        f"<td><div style='display:flex; align-items:center; gap:10px;'>{logo_c}<div style='min-width:0;'><span style='color:#60a5fa; font-weight:700;'>{html.escape(r['ticker'])}</span>{estrela_c}<br><small style='opacity:0.88;'>{nome_esc_c}</small>{setor_badge_c}</div></div></td>"
                        f"<td>Qtd: <strong>{_fmt_qtd_cart(r['qtd'])}</strong><br>PM: {_html_pm(r['pm'], cot)}<br>Atual: <strong>R$ {fmt_num(cot)}</strong></td>"
                        f"<td>Investido: <strong>R$ {fmt_num(r['inv'])}</strong><br>{lbl_saldo_c}: <strong>R$ {fmt_num(r['saldo'])}</strong>{ir_badge_c}<br>Dif: <span style='color:{_cor_sinal_cart(r['ganho_cap'])}; font-weight:600;'>{_brl_dif_cart(r['ganho_cap'])}</span> ({_fmt_pct_sinal_cart(r['var_pct'], 2)})<br><small>Peso: {fmt_num(pct_cart, 1)}% | Rent: {_fmt_pct_sinal_cart(r['rent_pct'], 2)}</small></td>"
                        f"<td>P/L: {_cel_num(pl_v, colorir=False)}<br>P/VP: {pvp_html}<br>ROE: {_cel_num(roe_v, 1, sufixo='%', colorir=False)} | DY: {_cel_num(dy_v, 2, sufixo='%', colorir=False)}</td>"
                        f"<td>LPA: {_cel_num(lpa_v, 2, 'R$ ', colorir=False)} | VPA: {_cel_num(vpa_v, 2, 'R$ ', colorir=False)}<br>12m: {_cel_num(dpa12_v, 2, 'R$ ', colorir=False)} | 6a: {_cel_num(r.get('dpa_med_6a'), 2, 'R$ ', colorir=False)}<br>Proj: {_cel_num(r.get('dpa_proj'), 2, 'R$ ', colorir=False)}</td>"
                        f"<td>{html_preco_ms(r['pt_med'], cot, sufixo_6a)}</td>"
                        f"<td>{html_preco_ms(r['pt_proj'], cot)}</td>"
                        f"<td>{html_preco_ms(r['pt_bazin'], cot)}</td>"
                        f"<td>{html_preco_ms(r['graham'], cot)}</td>"
                        f"{_td_excluir(r['ticker'])}"
                        "</tr>"
                    )
                hdr_inv_vs = "Investido vs Líquido" if descontar_ir_cart else "Investido vs Bruto"
                corpo_rv_html = (
                    "<div class='cart-wrap'><table class='cart-table' data-cart-resize-key='painel_b3_cart_rv_col_widths_v2'><thead><tr>"
                    "<th>Ativo / Setor</th><th>Posição<br><small>(Qtd | PM | Atual)</small></th>"
                    f"<th>{hdr_inv_vs}<br><small>(Dif. R$/% | Peso | Rent.)</small></th>"
                    "<th>Indicadores<br><small>(P/L | P/VP | ROE | DY)</small></th>"
                    "<th>Dados Base<br><small>(LPA | VPA | DPAs)</small></th>"
                    "<th>PT Médio (6a) & MS</th><th>PT Projetivo & MS</th>"
                    "<th>PT Bazin (12m) & MS</th><th>Graham & MS</th>"
                    "<th class='cart-col-del'>Editar / Excluir</th>"
                    f"</tr></thead><tbody>{''.join(rows_c)}</tbody></table></div>"
                )
            else:
                corpo_rv_html = _aviso_vazio("Nenhuma ação na carteira. Use <b>➕ Adicionar Lançamento</b> e escolha <b>Ações</b>.")

            rs_ac = _resumo_secao(itens_acoes)
            st.markdown(
                html_card_secao_carteira(
                    "S", "background:rgba(245,158,11,0.14); border:1.5px solid rgba(245,158,11,0.55); color:#fbbf24;",
                    "Ações", "Ativos", rs_ac["n"], "Valor total", rs_ac["saldo"], rs_ac["var"], rs_ac["rent"], rs_ac["pct"], corpo_rv_html,
                    investido=rs_ac["inv"], modo_liquido=descontar_ir_cart,
                ),
                unsafe_allow_html=True,
            )

            # --------------- FIIs, ETFs e BDRs / CRIPTOMOEDAS (tabela leve) ---------------
            _BADGE_CLASSE = {
                "FIIs": ("🏢", "#38bdf8"), "ETFs": ("📊", "#a78bfa"), "BDRs": ("🌎", "#34d399"), "Criptomoedas": ("₿", "#fb923c"),
            }

            def _linha_ativo_leve(r: dict, com_prov: bool) -> str:
                t = r["ticker"]
                t_exib = t[:-4] if t.endswith("-BRL") else t
                emoji_c, cor_c = _BADGE_CLASSE.get(r["classe"], ("•", "#94a3b8"))
                cot = r["cotacao"]
                pct_l = (r["saldo"] / total_atual * 100) if total_atual > 0 else 0.0
                logo_l = html_logo_ativo(t_exib, "", size=36, radius=7)
                nome_l = html.escape(str(r.get("nome") or t_exib))
                nome_sub = f"<br><small style='opacity:0.88;'>{nome_l}</small>" if nome_l and nome_l != html.escape(t_exib) else ""
                cel_prov = ""
                if com_prov:
                    cel_prov = (
                        f"<td>DY 12m: {_cel_num(r.get('dy_12m'), 2, sufixo='%')}<br>DPA 12m: {_cel_num(r.get('dpa_12m'), 2, 'R$ ')}"
                        f"<br>Recebido: <strong>R$ {fmt_num(r['div_tot'])}</strong></td>"
                    )
                ir_badge_l = f" <small style='opacity:0.74;'>(IR est. -R$ {fmt_num(r['ir_est'])})</small>" if (descontar_ir_cart and float(r.get("ir_est") or 0.0) > 0.005) else ""
                lbl_saldo_l = "Líquido" if descontar_ir_cart else "Atual"
                return (
                    "<tr>"
                    f"<td><div style='display:flex; align-items:center; gap:10px;'>{logo_l}<div style='min-width:0;'>"
                    f"<span style='color:{cor_c}; font-weight:700;'>{html.escape(t_exib)}</span>{nome_sub}"
                    f"<br><small style='opacity:0.72;'>{emoji_c} {html.escape(r['classe'])}</small></div></div></td>"
                    f"<td>Qtd: <strong>{_fmt_qtd_cart(r['qtd'])}</strong><br>PM: {_html_pm(r['pm'], cot)}<br>Atual: <strong>R$ {fmt_num(cot)}</strong></td>"
                    f"<td>Investido: <strong>R$ {fmt_num(r['inv'])}</strong><br>{lbl_saldo_l}: <strong>R$ {fmt_num(r['saldo'])}</strong>{ir_badge_l}<br>Dif: <span style='color:{_cor_sinal_cart(r['ganho_cap'])}; font-weight:600;'>{_brl_dif_cart(r['ganho_cap'])}</span> ({_fmt_pct_sinal_cart(r['var_pct'], 2)})<br><small>Peso: {fmt_num(pct_l, 1)}% | Rent: {_fmt_pct_sinal_cart(r['rent_pct'], 2)}</small></td>"
                    f"{cel_prov}"
                    f"{_td_excluir(t)}"
                    "</tr>"
                )

            def _tabela_ativos_leve(itens: list[dict], chave_resize: str, com_prov: bool) -> str:
                cab_prov = "<th>Proventos<br><small>(DY 12m | DPA 12m | Recebido)</small></th>" if com_prov else ""
                hdr_inv_vs_l = "Investido vs Líquido" if descontar_ir_cart else "Investido vs Bruto"
                return (
                    f"<div class='cart-wrap'><table class='cart-table' data-cart-resize-key='{chave_resize}'><thead><tr>"
                    "<th>Ativo / Tipo</th><th>Posição<br><small>(Qtd | PM | Atual)</small></th>"
                    f"<th>{hdr_inv_vs_l}<br><small>(Dif. R$/% | Peso | Rent.)</small></th>"
                    f"{cab_prov}"
                    "<th class='cart-col-del'>Editar / Excluir</th>"
                    f"</tr></thead><tbody>{''.join(_linha_ativo_leve(r, com_prov) for r in itens)}</tbody></table></div>"
                )

            # ------------------------- RENDA FIXA -------------------------
            itens_tabela_rf.sort(key=lambda x: x["valor_liquido"] if descontar_ir_cart else x["valor_bruto"], reverse=True)
            rent_rf_tot_pct = ((total_liquido_rf / total_investido_rf) - 1) * 100 if total_investido_rf > 0 else 0.0
            pct_rf_cart = (total_liquido_rf / total_atual * 100) if total_atual > 0 else 0.0

            if itens_tabela_rf:
                _bancos_rf_opcs = [
                    "PicPay", "Nubank", "Banco BV", "Inter", "Itaú", "Bradesco",
                    "Santander", "BTG Pactual", "XP", "C6 Bank", "Sofisa",
                    "Mercado Pago", "PagBank", "Caixa", "Banco do Brasil",
                ]
                rows_rf = []
                for rf in itens_tabela_rf:
                    val_rf_row = rf["valor_liquido"] if descontar_ir_cart else rf["valor_bruto"]
                    ganho_rf_row = rf["ganho_liquido"] if descontar_ir_cart else rf["ganho_bruto"]
                    rent_rf_row = rf["rent_liq_pct"] if descontar_ir_cart else (((rf["valor_bruto"] / rf["valor_aplicado"]) - 1.0) * 100.0 if rf["valor_aplicado"] > 0 else 0.0)
                    pct_cart_rf = (val_rf_row / total_atual * 100) if total_atual > 0 else 0.0
                    idx_r = rf.get("indexador", "CDI")
                    tx_r = float(rf.get("taxa") or 0.0)
                    tx_str = (
                        f"{fmt_num(tx_r, 1)}% do CDI" if idx_r == "CDI"
                        else (f"CDI + {fmt_num(tx_r, 2)}% a.a." if idx_r == "CDI+" else (f"IPCA + {fmt_num(tx_r, 2)}% a.a." if idx_r == "IPCA+" else f"Prefixado {fmt_num(tx_r, 2)}% a.a."))
                    )
                    venc_str = pd.to_datetime(rf["vencimento"]).strftime("%d/%m/%Y") if rf.get("vencimento") else "Liquidez / N/D"
                    dt_ap_str = rf["data"].strftime("%d/%m/%Y")
                    ir_str = "Isento IR" if rf.get("isento_ir") else f"IR {fmt_num(rf['aliq_ir'], 1)}%" + (f" + IOF {fmt_num(rf['aliq_iof'], 0)}%" if rf["aliq_iof"] > 0 else "")
                    lanc_idx_rf = rf.get("lanc_idx")
                    inst_cur_rf = str(rf.get("instituicao") or "").strip()
                    if lanc_idx_rf is not None:
                        opts_bk = []
                        if not inst_cur_rf:
                            opts_bk.append("<option value='' selected>Selecionar banco...</option>")
                        elif inst_cur_rf not in _bancos_rf_opcs:
                            opts_bk.append(f"<option value='{html.escape(inst_cur_rf, quote=True)}' selected>{html.escape(inst_cur_rf)}</option>")
                        for b_op in _bancos_rf_opcs:
                            sel_b = " selected" if inst_cur_rf == b_op else ""
                            opts_bk.append(f"<option value='{html.escape(b_op, quote=True)}'{sel_b}>{html.escape(b_op)}</option>")
                        opts_bk.append("<option value='__OUTRO__'>✏️ Outro (digitar)...</option>")
                        inst_badge = (
                            f"<br><span class='rf-bank-row'><span>🏦</span>"
                            f"<select class='rf-bank-select' data-lanc-idx='{lanc_idx_rf}' title='Alterar banco deste lançamento'>{''.join(opts_bk)}</select>"
                            "</span>"
                        )
                    else:
                        inst_badge = f"<br><small style='opacity:0.78;'>🏦 {html.escape(inst_cur_rf)}</small>" if inst_cur_rf else ""
                    imp_rf = rf["iof"] + rf["ir"]
                    imp_rf_cel = (
                        f"<span style='opacity:0.62;'>R$ {fmt_num(imp_rf)}</span><br><small style='opacity:0.62;'>não descontado</small>"
                        if (not descontar_ir_cart and imp_rf > 0.0)
                        else f"R$ {fmt_num(imp_rf)}"
                    )
                    rows_rf.append(
                        "<tr>"
                        f"<td><strong style='color:#fbbf24;'>{html.escape(rf['ticker'])}</strong>{inst_badge}<br><small style='opacity:0.72;'>{html.escape(rf['tipo_ativo'])}</small></td>"
                        f"<td><strong>{html.escape(tx_str)}</strong><br><small>Venc.: {venc_str}</small></td>"
                        f"<td>Aplic.: {dt_ap_str}<br><small>{rf['dias_corridos']} dias · {ir_str}</small></td>"
                        f"<td><strong>R$ {fmt_num(rf['valor_aplicado'])}</strong></td>"
                        f"<td><strong>R$ {fmt_num(rf['valor_bruto'])}</strong><br><small style='color:#22c55e;'>+R$ {fmt_num(rf['ganho_bruto'])}</small></td>"
                        f"<td>{imp_rf_cel}</td>"
                        f"<td><strong style='color:#22c55e;'>R$ {fmt_num(val_rf_row)}</strong><br><small style='color:{_cor_sinal_cart(ganho_rf_row)}; font-weight:600;'>{_brl_dif_cart(ganho_rf_row)} ({rent_rf_row:+.2f}%)</small><br><small>Peso {fmt_num(pct_cart_rf, 1)}%</small></td>"
                        f"{_td_excluir(rf['ticker'], lanc_idx_rf)}"
                        "</tr>"
                    )
                cdi_rodape_rf = (
                    f"<div style='padding:8px 14px; font-size:11.5px; opacity:0.72; border-top:1px solid rgba(148,163,184,0.16);'>CDI atual (BCB): <strong>{fmt_num(cdi_aa, 2)}% a.a.</strong></div>"
                    if cdi_aa
                    else ""
                )
                hdr_rf_final = "Valor Líquido & Rentab." if descontar_ir_cart else "Valor Bruto & Rentab."
                corpo_rf_html = (
                    "<div class='cart-wrap'><table class='cart-table' data-cart-resize-key='painel_b3_cart_rf_col_widths_v2'><thead><tr>"
                    "<th>Título / Instituição</th><th>Rentabilidade & Vencimento</th>"
                    "<th>Aplicação & Faixa IR</th><th>Valor Aplicado</th>"
                    "<th>Valor Bruto & Rend.</th><th>IR / IOF Est.</th>"
                    f"<th>{hdr_rf_final}</th>"
                    "<th class='cart-col-del'>Editar / Excluir</th>"
                    f"</tr></thead><tbody>{''.join(rows_rf)}</tbody></table></div>{cdi_rodape_rf}"
                )
            else:
                corpo_rf_html = _aviso_vazio("Nenhum título de Renda Fixa. Use <b>➕ Adicionar Lançamento</b> e escolha <b>Renda Fixa (CDB / LCI / LCA)</b>.")

            st.markdown(
                html_card_secao_carteira(
                    "🏦", "background:rgba(59,130,246,0.15); border:1.5px solid rgba(59,130,246,0.55); color:#60a5fa;",
                    "Renda Fixa", "Títulos", len(itens_tabela_rf), "Valor líquido" if descontar_ir_cart else "Valor bruto", total_liquido_rf, None, rent_rf_tot_pct, pct_rf_cart, corpo_rf_html,
                    investido=total_investido_rf, modo_liquido=descontar_ir_cart,
                ),
                unsafe_allow_html=True,
            )

            if itens_cripto:
                corpo_cr_html = _tabela_ativos_leve(itens_cripto, "painel_b3_cart_cripto_col_widths_v1", False)
            else:
                corpo_cr_html = _aviso_vazio("Nenhuma criptomoeda na carteira. Use <b>➕ Adicionar Lançamento</b> e escolha <b>Criptomoedas</b>.")
            rs_cr = _resumo_secao(itens_cripto)
            st.markdown(
                html_card_secao_carteira(
                    "₿", "background:rgba(251,146,60,0.14); border:1.5px solid rgba(251,146,60,0.55); color:#fb923c;",
                    "Criptomoedas", "Ativos", rs_cr["n"], "Valor total", rs_cr["saldo"], rs_cr["var"], rs_cr["rent"], rs_cr["pct"], corpo_cr_html,
                    investido=rs_cr["inv"], modo_liquido=descontar_ir_cart,
                ),
                unsafe_allow_html=True,
            )

            if itens_fiis:
                corpo_fii_html = _tabela_ativos_leve(itens_fiis, "painel_b3_cart_fii_col_widths_v1", True)
            else:
                corpo_fii_html = _aviso_vazio("Nenhum FII, ETF ou BDR na carteira. Use <b>➕ Adicionar Lançamento</b> e escolha <b>FIIs</b>, <b>ETFs</b> ou <b>BDRs</b>.")
            rs_fi = _resumo_secao(itens_fiis)
            st.markdown(
                html_card_secao_carteira(
                    "🏢", "background:rgba(56,189,248,0.14); border:1.5px solid rgba(56,189,248,0.55); color:#38bdf8;",
                    "FIIs, ETFs e BDRs", "Ativos", rs_fi["n"], "Valor total", rs_fi["saldo"], rs_fi["var"], rs_fi["rent"], rs_fi["pct"], corpo_fii_html,
                    investido=rs_fi["inv"], modo_liquido=descontar_ir_cart,
                ),
                unsafe_allow_html=True,
            )

            with st.expander("🧭 Assistente de Aporte Inteligente — Sugestão de Onde Aportar este Mês", expanded=False):
                st.markdown(
                    "<span class='ap-ctrl-anchor' style='display:none;'></span>"
                    "<style>"
                    "div[data-testid='stElementContainer']:has(.ap-ctrl-anchor),"
                    "div.element-container:has(.ap-ctrl-anchor),"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stElementContainer']:has(> div[data-testid='stMarkdownContainer'] > style),"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div.element-container:has(style:only-child){"
                    "display:none!important;margin:0!important;padding:0!important;height:0!important;}"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stExpanderDetails']{"
                    "padding:16px 16px 22px 16px!important;}"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stExpanderDetails'] > div[data-testid='stVerticalBlock']{"
                    "gap:16px!important;row-gap:16px!important;margin:0!important;padding:0!important;}"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stExpanderDetails'] > div[data-testid='stVerticalBlock'] > div[data-testid='stElementContainer'],"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stExpanderDetails'] > div[data-testid='stVerticalBlock'] > div[data-testid='stHorizontalBlock']{"
                    "margin-top:0!important;margin-bottom:0!important;}"
                    "div[data-testid='stExpander']:has(.ap-ctrl-anchor) div[data-testid='stMarkdownContainer']{"
                    "margin-bottom:0!important;}"
                    "div[data-testid='stHorizontalBlock']:has(.ap-ctrl-card){align-items:stretch!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card){"
                    "background:linear-gradient(155deg, rgba(22,36,68,0.48) 0%, rgba(10,14,24,0.96) 100%)!important;"
                    "border:1px solid rgba(59,130,246,0.28)!important;border-radius:13px!important;"
                    "padding:12px 16px!important;min-height:96px!important;height:100%!important;"
                    "box-shadow:0 4px 16px rgba(0,0,0,0.26)!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) [data-testid='stVerticalBlock']{gap:6px!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) [data-testid='stNumberInput'] label p{"
                    "color:#f1f5f9!important;font-size:13.5px!important;font-weight:600!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[data-baseweb='input']{"
                    "background:rgba(9,15,28,0.88)!important;border:1px solid rgba(59,130,246,0.32)!important;"
                    "border-radius:9px!important;color:#f8fafc!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[data-baseweb='input'] input{"
                    "color:#f8fafc!important;font-weight:600!important;font-size:14.5px!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) button[data-testid='stNumberInputStepDown'],"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) button[data-testid='stNumberInputStepUp']{"
                    "background:rgba(30,58,138,0.32)!important;color:#93c5fd!important;border-left:1px solid rgba(59,130,246,0.22)!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) button[data-testid='stNumberInputStepDown']:hover,"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) button[data-testid='stNumberInputStepUp']:hover{"
                    "background:rgba(37,99,235,0.45)!important;color:#ffffff!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[role='radiogroup']{gap:10px 14px!important;padding-top:4px!important;flex-wrap:wrap!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[role='radiogroup'] label p{"
                    "color:#e2e8f0!important;font-size:13px!important;font-weight:500!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[role='radiogroup'] label:has(input:checked) > div:first-child{"
                    "border-color:#3b82f6!important;background:rgba(37,99,235,0.25)!important;box-shadow:0 0 10px rgba(59,130,246,0.65)!important;}"
                    "div[data-testid='stVerticalBlockBorderWrapper']:has(.ap-ctrl-card) div[role='radiogroup'] label:has(input:checked) > div:first-child > div{"
                    "background-color:#60a5fa!important;}"
                    "</style>",
                    unsafe_allow_html=True,
                )
                ca1, ca2 = st.columns([1.0, 1.35], vertical_alignment="top")
                with ca1:
                    with st.container(border=True):
                        st.markdown("<span class='ap-ctrl-anchor ap-ctrl-card' style='display:none;'></span>", unsafe_allow_html=True)
                        c_ap_ico, c_ap_inp = st.columns([0.16, 0.84], vertical_alignment="center")
                        with c_ap_ico:
                            st.markdown(
                                "<div style='width:46px;height:46px;border-radius:11px;"
                                "background:linear-gradient(135deg, rgba(37,99,235,0.34) 0%, rgba(15,23,42,0.95) 100%);"
                                "border:1px solid rgba(59,130,246,0.52);box-shadow:0 0 14px rgba(37,99,235,0.22);"
                                "display:flex;align-items:center;justify-content:center;'>"
                                "<svg width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='#60a5fa' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'>"
                                "<path d='M3 3v18h18'/><path d='m7 14 4-4 4 3 5-6'/><path d='M16 7h4v4'/></svg></div>",
                                unsafe_allow_html=True,
                            )
                        with c_ap_inp:
                            valor_aporte = st.number_input(
                                "Valor Disponível para aporte este mês (R$):",
                                min_value=50.0,
                                value=1500.0,
                                step=100.0,
                                format="%.2f",
                                key="cart_aporte_valor",
                            )
                with ca2:
                    with st.container(border=True):
                        st.markdown(
                            "<span class='ap-ctrl-card' style='display:none;'></span>"
                            "<div style='display:flex;align-items:center;gap:8px;margin-bottom:2px;'>"
                            "<svg width='16' height='16' viewBox='0 0 24 24' fill='none' stroke='#60a5fa' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
                            "<circle cx='12' cy='12' r='3'/><path d='M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z'/>"
                            "</svg>"
                            "<span style='font-size:13.5px;font-weight:600;color:#f1f5f9;'>Universo de sugestões:</span>"
                            "</div>",
                            unsafe_allow_html=True,
                        )
                        op_origem_ap = [
                            "Aportar apenas em ativos já presentes na carteira",
                            "Permitir sugestões incluindo minhas Ações Favoritas",
                            "Permitir sugestões incluindo Setor BESST",
                        ]
                        origem_ap = st.radio(
                            "Universo de sugestões:",
                            options=op_origem_ap,
                            index=0,
                            horizontal=True,
                            key="cart_aporte_origem",
                            label_visibility="collapsed",
                        )

                chave_sc_ap = {
                    "🏆 Geral (Melhor Compra Equilibrada)": "score_geral",
                    "🏛️ Longo Prazo (Fundamentos & Dividendos)": "score_lp",
                    "⚡ Curto Prazo (Timing & Catalisadores)": "score_cp",
                }.get(st.session_state.get("tab1_modo_score_val", ""), "score_geral")

                incluir_favs_ap = (origem_ap == op_origem_ap[1])
                incluir_besst_ap = (origem_ap == op_origem_ap[2])
                pool_bruto = [dict(x) for x in itens_acoes]
                tks_no_pool = {x["ticker"] for x in pool_bruto}

                if incluir_favs_ap:
                    favs_extras = [tf for tf in st.session_state.get("favoritos", []) if tf not in tks_no_pool and tf in mapa_todos]
                    if favs_extras:
                        falt_fy = tuple(t for t in favs_extras if t not in dados_yf)
                        if falt_fy:
                            dados_yf.update(buscar_yahoo_lote(falt_fy))
                        falt_fn = tuple(t for t in favs_extras if t not in dados_news)
                        if falt_fn:
                            dados_news.update(_ler_sentimento_noticias_cache_lote(falt_fn))
                        falt_fi = tuple(t for t in favs_extras if t not in dados_i10)
                        if falt_fi:
                            dados_i10.update(buscar_investidor10_lote(falt_fi))
                        for tf in favs_extras:
                            it_fav_ap = montar_item_completo(mapa_todos[tf])
                            it_fav_ap["saldo"] = 0.0
                            it_fav_ap["_origem_extra"] = "Favoritas"
                            pool_bruto.append(it_fav_ap)

                if incluir_besst_ap:
                    ids_besst_ap = tuple(sorted({setores_dict[s] for s in BESST_SETORES if s in setores_dict}))
                    mapa_besst_ap = carregar_tickers_por_setor(ids_besst_ap) if ids_besst_ap else {}
                    for tk_b_map, st_b_map in mapa_besst_ap.items():
                        if st_b_map and not mapa_setores_ativos.get(tk_b_map):
                            mapa_setores_ativos[tk_b_map] = st_b_map
                    cands_besst_pre = []
                    for a_b in todos_ativos:
                        tk_b = a_b["ticker"]
                        if tk_b in tks_no_pool:
                            continue
                        setor_b = mapa_besst_ap.get(tk_b) or mapa_setores_full.get(tk_b) or mapa_setores_ativos.get(tk_b, "")
                        if setor_b not in BESST_SETORES:
                            continue
                        if tk_b not in dados_yf and float(a_b.get("liq_2m") or 0.0) < max(100_000.0, float(liq_min or 0.0)):
                            continue
                        cot_b = float(a_b.get("cotacao") or 0.0)
                        if cot_b <= 0.0:
                            continue
                        trilha_b = mapear_trilha(setor_b, ticker=tk_b)
                        lpa_b = a_b.get("lpa")
                        vpa_b = a_b.get("vpa")
                        roe_b = a_b.get("roe")
                        pl_b = (cot_b / lpa_b) if (lpa_b is not None and lpa_b > 0) else None
                        pvp_b = (cot_b / vpa_b) if (vpa_b is not None and vpa_b > 0) else None
                        a_b_pre = {
                            **a_b,
                            "pl": pl_b,
                            "pvp": pvp_b,
                            "setor_nome": setor_b,
                            "setor_oficial": setor_b,
                            "trilha": trilha_b,
                            "eh_banco_seg": (trilha_b == "FINANCEIRO") or (tk_b in mapa_fin_seg),
                            "eh_transmissora": tk_b in TRANSMISSORAS_B3,
                        }
                        pt_bz_b = (a_b["dpa_12m"] / yield_bazin_din) if a_b["dpa_12m"] > 0 else None
                        gr_b = calcular_graham(lpa_b, vpa_b, roe_b, trilha_b == "COMMODITIES_CICLICAS")
                        res_b_pre = calcular_score(a_b_pre, None, None, pt_bz_b, gr_b)
                        if res_b_pre.get("eh_value_trap"):
                            continue
                        cands_besst_pre.append((res_b_pre[chave_sc_ap], tk_b))

                    cands_besst_pre.sort(key=lambda pair: pair[0], reverse=True)
                    besst_extras = []
                    emps_besst_vistas = set()
                    for _, tk_b in cands_besst_pre:
                        emp_b = _mapa_tk_cnpj_div.get(tk_b) or tk_b[:4]
                        if emp_b in emps_besst_vistas and tk_b not in dados_yf:
                            continue
                        emps_besst_vistas.add(emp_b)
                        besst_extras.append(tk_b)
                        if len(besst_extras) >= 15:
                            break
                    if besst_extras:
                        falt_by = tuple(t for t in besst_extras if t not in dados_yf)
                        if falt_by:
                            dados_yf.update(buscar_yahoo_lote(falt_by))
                        falt_bn = tuple(t for t in besst_extras if t not in dados_news)
                        if falt_bn:
                            dados_news.update(_ler_sentimento_noticias_cache_lote(falt_bn))
                        falt_bi = tuple(t for t in besst_extras if t not in dados_i10)
                        if falt_bi:
                            dados_i10.update(buscar_investidor10_lote(falt_bi))
                        for tb in besst_extras:
                            if tb in mapa_todos:
                                it_b_ap = montar_item_completo(mapa_todos[tb])
                                it_b_ap["saldo"] = 0.0
                                it_b_ap["_origem_extra"] = "Setor BESST"
                                pool_bruto.append(it_b_ap)

                elegiveis_ap = [
                    x for x in pool_bruto
                    if float(x.get("cotacao") or 0.0) > 0.0
                    and not x.get("eh_value_trap")
                    and not str(x.get("veredito", "")).startswith(("🔴 Crítico", "🟣 Esticado", "🟡 Regular (Acima"))
                ]

                if not pool_bruto:
                    st.info("Adicione ações/FIIs à sua carteira ou marque **Permitir sugestões incluindo minhas Ações Favoritas** ou **Permitir sugestões incluindo Setor BESST** para receber sugestões de aporte em Renda Variável.")
                elif not elegiveis_ap:
                    st.warning(
                        "⚠️ Nenhum ativo elegível para aporte seguro no momento: os ativos avaliados estão "
                        "classificados como **🔴 Crítico** ou **🟣 Esticado**. Considere aguardar melhores pontos de entrada."
                    )
                else:
                    n_base_peso = max(1, len(pool_bruto))
                    peso_alvo_eq = 100.0 / n_base_peso

                    cands_ranqueados = []
                    for c_ap in elegiveis_ap:
                        cot_ap = float(c_ap["cotacao"])
                        sc_ap = float(c_ap.get(chave_sc_ap, c_ap.get("score_geral") or 0.0))
                        teto_ap = c_ap.get("preco_teto_modelo")
                        if teto_ap and float(teto_ap) > 0.0:
                            desc_teto_pct = ((float(teto_ap) - cot_ap) / float(teto_ap)) * 100.0
                            pts_desc = max(0.0, min(100.0, ((desc_teto_pct + 20.0) / 70.0) * 100.0))
                        else:
                            desc_teto_pct = c_ap.get("avg_ms")
                            pts_desc = max(0.0, min(100.0, (((desc_teto_pct or 0.0) + 20.0) / 70.0) * 100.0))

                        saldo_ap = float(c_ap.get("saldo") or 0.0)
                        peso_atual_ap = (saldo_ap / total_atual_rv * 100.0) if total_atual_rv > 0.0 else 0.0
                        gap_peso = max(0.0, peso_alvo_eq - peso_atual_ap)
                        pts_rebal = min(100.0, (gap_peso / max(5.0, peso_alvo_eq)) * 100.0)

                        prioridade = (0.50 * sc_ap) + (0.30 * pts_desc) + (0.20 * pts_rebal)
                        cands_ranqueados.append({
                            **c_ap,
                            "_prioridade": prioridade,
                            "_sc_ativo": sc_ap,
                            "_desc_teto_pct": desc_teto_pct,
                            "_peso_atual": peso_atual_ap,
                            "_eh_novo_fav": (saldo_ap == 0.0),
                        })

                    cands_ranqueados.sort(key=lambda x: x["_prioridade"], reverse=True)
                    compraveis = [c for c in cands_ranqueados if float(c["cotacao"]) <= valor_aporte]

                    if not compraveis:
                        menor_px = min(float(c["cotacao"]) for c in cands_ranqueados)
                        st.info(
                            f"O valor disponível (R$ {fmt_num(valor_aporte)}) é inferior à cotação do ativo elegível "
                            f"mais acessível (R$ {fmt_num(menor_px)})."
                        )
                    else:
                        top_ap = compraveis[:3]
                        pesos_dist = {1: [1.0], 2: [0.60, 0.40], 3: [0.45, 0.35, 0.20]}[len(top_ap)]

                        qtds_ap = [0] * len(top_ap)
                        saldo_restante = float(valor_aporte)

                        # Pass 1: distribuição proporcional inicial
                        for idx_a, (cand_a, w_a) in enumerate(zip(top_ap, pesos_dist)):
                            fatia = valor_aporte * w_a
                            px_a = float(cand_a["cotacao"])
                            q_a = int(min(fatia, saldo_restante) // px_a)
                            if q_a > 0:
                                qtds_ap[idx_a] += q_a
                                saldo_restante -= q_a * px_a

                        # Pass 2: aproveitamento do troco priorizando os melhores ranqueados
                        comprou_extra = True
                        while comprou_extra:
                            comprou_extra = False
                            for idx_a, cand_a in enumerate(top_ap):
                                px_a = float(cand_a["cotacao"])
                                if saldo_restante >= px_a:
                                    qtds_ap[idx_a] += 1
                                    saldo_restante -= px_a
                                    comprou_extra = True

                        sugestoes_finais = []
                        total_alocado = 0.0
                        for idx_a, cand_a in enumerate(top_ap):
                            q_f = qtds_ap[idx_a]
                            if q_f <= 0:
                                continue
                            px_a = float(cand_a["cotacao"])
                            custo_lote = q_f * px_a
                            total_alocado += custo_lote

                            motivos_ap = []
                            dt_pct = cand_a["_desc_teto_pct"]
                            if dt_pct is not None:
                                if dt_pct >= 0:
                                    motivos_ap.append(f"desconto de {fmt_num(dt_pct, 1)}% frente ao teto")
                                else:
                                    motivos_ap.append(f"{fmt_num(abs(dt_pct), 1)}% acima do teto conservador")
                            if cand_a["_eh_novo_fav"]:
                                origem_extra_lbl = cand_a.get("_origem_extra") or "Favoritas"
                                motivos_ap.append(f"nova entrada via {origem_extra_lbl}")
                            elif cand_a["_peso_atual"] < peso_alvo_eq:
                                motivos_ap.append(f"rebalanceamento (peso atual {fmt_num(cand_a['_peso_atual'], 1)}%)")
                            ifr_a = cand_a.get("ifr_14")
                            if ifr_a is not None and 30.0 <= float(ifr_a) <= 48.0:
                                motivos_ap.append(f"IFR favorável ({fmt_num(ifr_a, 1)})")
                            motivos_ap.append(f"Score {fmt_num(cand_a['_sc_ativo'], 1)}/100")

                            teto_a = cand_a.get("preco_teto_modelo")
                            teto_a_txt = f"R$ {fmt_num(teto_a)}" if (teto_a and float(teto_a) > 0) else "—"
                            sugestoes_finais.append({
                                "cand": cand_a,
                                "qtd": q_f,
                                "custo": custo_lote,
                                "teto_txt": teto_a_txt,
                                "motivo": "; ".join(motivos_ap).capitalize() + ".",
                            })

                        pct_alocado = (total_alocado / valor_aporte * 100.0) if valor_aporte > 0 else 0.0
                        kpis_ap_html = (
                            "<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:2px 0 6px 0;align-items:stretch;'>"
                            "<div style='background:linear-gradient(160deg, rgba(16,185,129,0.16) 0%, rgba(10,16,26,0.96) 58%, rgba(6,78,59,0.42) 100%);"
                            "border:1px solid rgba(16,185,129,0.48);border-radius:14px;padding:15px 18px;"
                            "box-shadow:0 4px 18px rgba(0,0,0,0.30), inset 0 -3px 0 0 #10b981;display:flex;align-items:center;gap:16px;'>"
                            "<div style='flex-shrink:0;display:flex;align-items:center;justify-content:center;width:44px;height:44px;'>"
                            "<svg width='40' height='40' viewBox='0 0 24 24' fill='none' stroke='#22c55e' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'>"
                            "<path d='M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1'/>"
                            "<path d='M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4'/></svg></div>"
                            "<div style='min-width:0;'>"
                            "<div style='font-size:13px;font-weight:600;color:#34d399;margin-bottom:2px;'>Valor Disponível</div>"
                            f"<div style='font-size:26px;font-weight:800;color:#f8fafc;line-height:1.15;'>R$ {fmt_num(valor_aporte)}</div>"
                            "</div></div>"
                            "<div style='background:linear-gradient(160deg, rgba(37,99,235,0.18) 0%, rgba(10,16,28,0.96) 58%, rgba(30,58,138,0.46) 100%);"
                            "border:1px solid rgba(59,130,246,0.52);border-radius:14px;padding:15px 18px;"
                            "box-shadow:0 4px 18px rgba(0,0,0,0.30), inset 0 -3px 0 0 #3b82f6;display:flex;align-items:center;gap:16px;'>"
                            "<div style='flex-shrink:0;display:flex;align-items:center;justify-content:center;width:44px;height:44px;'>"
                            "<svg width='40' height='40' viewBox='0 0 24 24' fill='none' stroke='#3b82f6' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
                            "<path d='M4 20v-5'/><path d='M9 20v-9'/><path d='M14 20v-7'/><path d='M19 20v-11'/>"
                            "<path d='m4 11 5-4 4 3 7-6' stroke='#60a5fa'/><path d='M16 4h4v4' stroke='#60a5fa'/></svg></div>"
                            "<div style='min-width:0;'>"
                            "<div style='font-size:13px;font-weight:600;color:#60a5fa;margin-bottom:2px;'>Total Alocado</div>"
                            f"<div style='font-size:26px;font-weight:800;color:#f8fafc;line-height:1.15;'>R$ {fmt_num(total_alocado)}</div>"
                            f"<div style='display:inline-flex;align-items:center;gap:4px;margin-top:6px;padding:3px 10px;border-radius:999px;"
                            f"background:linear-gradient(90deg,#15803d,#22c55e);color:#ffffff;font-size:11.5px;font-weight:700;'>↑ {fmt_num(pct_alocado, 1)}% do aporte</div>"
                            "</div></div>"
                            "<div style='background:linear-gradient(160deg, rgba(245,158,11,0.16) 0%, rgba(18,16,14,0.96) 58%, rgba(120,53,15,0.42) 100%);"
                            "border:1px solid rgba(245,158,11,0.48);border-radius:14px;padding:15px 18px;"
                            "box-shadow:0 4px 18px rgba(0,0,0,0.30), inset 0 -3px 0 0 #f59e0b;display:flex;align-items:center;gap:16px;'>"
                            "<div style='flex-shrink:0;display:flex;align-items:center;justify-content:center;width:44px;height:44px;'>"
                            "<svg width='40' height='40' viewBox='0 0 24 24' fill='none' stroke='#fbbf24' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'>"
                            "<ellipse cx='9' cy='6' rx='6' ry='2.5'/><path d='M3 6v5c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5V6'/>"
                            "<path d='M3 11v5c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5v-5'/>"
                            "<ellipse cx='16' cy='11' rx='5' ry='2' fill='rgba(18,16,14,0.9)'/><path d='M11 11v7c0 1.1 2.2 2 5 2s5-.9 5-2v-7'/></svg></div>"
                            "<div style='min-width:0;'>"
                            "<div style='font-size:13px;font-weight:600;color:#fbbf24;margin-bottom:2px;'>Troco em Caixa</div>"
                            f"<div style='font-size:26px;font-weight:800;color:#f8fafc;line-height:1.15;'>R$ {fmt_num(saldo_restante)}</div>"
                            "</div></div>"
                            "</div>"
                        )
                        st.markdown(kpis_ap_html, unsafe_allow_html=True)

                        def _pill_veredito_ap(ver_txt: str) -> str:
                            v = str(ver_txt or "")
                            mapa_v = [
                                ("🟢 Excelente", "rgba(16,185,129,0.16)", "#4ade80", "rgba(34,197,94,0.55)", "Excelente", "check"),
                                ("🔵 Bom (Desconto", "rgba(37,99,235,0.20)", "#93c5fd", "rgba(59,130,246,0.58)", "Desc. Patr.", "star"),
                                ("🔵 Bom (Foco", "rgba(37,99,235,0.20)", "#93c5fd", "rgba(59,130,246,0.58)", "Renda Passiva", "star"),
                                ("🔵 Bom (Empresa", "rgba(37,99,235,0.20)", "#93c5fd", "rgba(59,130,246,0.58)", "Alta Eficiência", "star"),
                                ("🔵 Bom (Retorno", "rgba(37,99,235,0.20)", "#93c5fd", "rgba(59,130,246,0.58)", "Ret. Equilibrado", "star"),
                                ("🔵 Bom", "rgba(37,99,235,0.20)", "#93c5fd", "rgba(59,130,246,0.58)", "Bom (LP)", "star"),
                                ("🟣 Esticado", "rgba(168,85,247,0.18)", "#d8b4fe", "rgba(168,85,247,0.52)", "Esticado", "dot"),
                                ("🟠 Indeciso", "rgba(249,115,22,0.18)", "#fdba74", "rgba(249,115,22,0.52)", "Indeciso", "dot"),
                                ("🟡 Regular (Yield", "rgba(234,179,8,0.18)", "#fde047", "rgba(234,179,8,0.52)", "Yield Baixo", "dot"),
                                ("🟡 Regular", "rgba(234,179,8,0.18)", "#fde047", "rgba(234,179,8,0.52)", "Regular", "dot"),
                                ("🔴 Crítico", "rgba(239,68,68,0.18)", "#fca5a5", "rgba(239,68,68,0.52)", "Crítico", "dot"),
                            ]
                            bg_v, fg_v, bd_v, lbl_v, ico_t = ("rgba(148,163,184,0.16)", "#cbd5e1", "rgba(148,163,184,0.42)", v or "—", "dot")
                            for pref_v, b1, f1, d1, l1, ic1 in mapa_v:
                                if v.startswith(pref_v):
                                    bg_v, fg_v, bd_v, lbl_v, ico_t = b1, f1, d1, l1, ic1
                                    break
                            if ico_t == "check":
                                svg_v = f"<svg width='13' height='13' viewBox='0 0 24 24' fill='none' stroke='{fg_v}' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'><circle cx='12' cy='12' r='10'/><path d='m9 12 2 2 4-4'/></svg>"
                            elif ico_t == "star":
                                svg_v = "<svg width='13' height='13' viewBox='0 0 24 24' fill='#fbbf24' stroke='#fbbf24' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'><polygon points='12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2'/></svg>"
                            else:
                                svg_v = f"<span style='width:8px;height:8px;border-radius:50%;background:{fg_v};display:inline-block;'></span>"
                            return (
                                f"<span title='{html.escape(v)}' style='display:inline-flex;align-items:center;gap:6px;padding:4px 11px;"
                                f"border-radius:999px;font-size:12px;font-weight:700;background:{bg_v};color:{fg_v};"
                                f"border:1px solid {bd_v};white-space:nowrap;flex-shrink:0;'>{svg_v}{html.escape(lbl_v)}</span>"
                            )

                        cards_sug_html = []
                        for sug in sugestoes_finais:
                            ca = sug["cand"]
                            logo_ap = html_logo_ativo(ca["ticker"], ca.get("logo_i10", ""), size=42, radius=9)
                            acao_lbl_q = "ação" if sug["qtd"] == 1 else "ações"
                            cards_sug_html.append(
                                "<div style='background:linear-gradient(165deg, rgba(16,28,52,0.72) 0%, rgba(10,14,24,0.97) 100%);"
                                "border:1px solid rgba(59,130,246,0.34);border-radius:14px;padding:16px;"
                                "box-shadow:0 6px 20px rgba(0,0,0,0.32);display:flex;flex-direction:column;justify-content:space-between;gap:12px;min-width:0;'>"
                                "<div style='display:flex;align-items:center;justify-content:space-between;gap:10px;padding-bottom:12px;border-bottom:1px solid rgba(148,163,184,0.14);'>"
                                "<div style='display:flex;align-items:center;gap:11px;min-width:0;'>"
                                f"{logo_ap}"
                                "<div style='min-width:0;'>"
                                f"<div style='font-size:18px;font-weight:800;color:#f8fafc;line-height:1.15;'>{html.escape(ca['ticker'])}</div>"
                                f"<div style='font-size:12px;color:rgba(148,163,184,0.90);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' title='{html.escape(ca['nome'])}'>{html.escape(ca['nome'])}</div>"
                                "</div></div>"
                                f"{_pill_veredito_ap(ca.get('veredito', ''))}"
                                "</div>"
                                "<div style='display:flex;flex-direction:column;gap:8px;'>"
                                "<div style='display:flex;align-items:center;gap:9px;'>"
                                "<svg width='17' height='17' viewBox='0 0 24 24' fill='none' stroke='#4ade80' stroke-width='2.1' stroke-linecap='round' stroke-linejoin='round' style='flex-shrink:0;'>"
                                "<circle cx='8' cy='21' r='1'/><circle cx='19' cy='21' r='1'/><path d='M2.05 2.05h2l2.66 12.42a2 2 0 0 0 2 1.58h9.78a2 2 0 0 0 1.95-1.57l1.65-7.43H5.12'/></svg>"
                                f"<span style='font-size:15.5px;font-weight:700;color:#4ade80;'>Comprar: {sug['qtd']} {acao_lbl_q}</span>"
                                "</div>"
                                "<div style='display:flex;align-items:center;gap:9px;'>"
                                "<svg width='17' height='17' viewBox='0 0 24 24' fill='none' stroke='#fbbf24' stroke-width='2' stroke-linecap='round' stroke-linejoin='round' style='flex-shrink:0;'>"
                                "<ellipse cx='12' cy='6' rx='7' ry='2.5'/><path d='M5 6v6c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5V6'/>"
                                "<path d='M5 12v6c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-6'/></svg>"
                                f"<span style='font-size:14px;color:#cbd5e1;'>Custo do lote: <strong style='color:#f8fafc;'>R$ {fmt_num(sug['custo'])}</strong></span>"
                                "</div>"
                                "<div style='display:flex;align-items:center;gap:9px;'>"
                                "<svg width='17' height='17' viewBox='0 0 24 24' fill='none' stroke='#60a5fa' stroke-width='2.1' stroke-linecap='round' stroke-linejoin='round' style='flex-shrink:0;'>"
                                "<path d='M3 3v18h18'/><path d='m7 15 4-4 3 3 6-6'/></svg>"
                                f"<span style='font-size:13.5px;color:#cbd5e1;'>Cotação: <strong style='color:#f8fafc;'>R$ {fmt_num(ca['cotacao'])}</strong> vs. teto: <strong style='color:#f8fafc;'>{sug['teto_txt']}</strong></span>"
                                "</div>"
                                "</div>"
                                "<div style='background:rgba(30,58,138,0.22);border:1px solid rgba(59,130,246,0.28);border-radius:10px;padding:10px 12px;display:flex;align-items:flex-start;gap:9px;min-height:64px;box-sizing:border-box;'>"
                                "<svg width='16' height='16' viewBox='0 0 24 24' fill='#38bdf8' style='flex-shrink:0;margin-top:2px;'>"
                                "<path d='M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z'/>"
                                "<circle cx='7.5' cy='7.5' r='1.5' fill='#0a0e18'/></svg>"
                                f"<span style='font-size:12px;line-height:1.42;color:#cbd5e1;'>{html.escape(sug['motivo'])}</span>"
                                "</div>"
                                "</div>"
                            )
                        st.markdown(
                            "<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px;margin:0 0 8px 0;align-items:stretch;'>"
                            f"{''.join(cards_sug_html)}"
                            "</div>",
                            unsafe_allow_html=True,
                        )


            _emitir_js_tabela_raiox()


st.markdown(
    "<style>"
    ".js-plotly-plot .plotly .modebar{top:-2px!important;right:4px!important;background:transparent!important;}"
    ".tv-measure-overlay{position:absolute;inset:0;pointer-events:none;z-index:60;overflow:visible;}"
    ".tv-measure-svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible;pointer-events:none;}"
    ".tv-measure-pill-btn{position:absolute;bottom:2px;right:6px;z-index:66;pointer-events:auto;"
    "padding:2px 8px;border-radius:6px;font-size:10.5px;font-weight:600;cursor:pointer;user-select:none;"
    "background:rgba(30,41,59,0.78);color:#cbd5e1;border:1px solid rgba(148,163,184,0.35);"
    "backdrop-filter:blur(4px);transition:all 0.15s ease;}"
    ".tv-measure-pill-btn:hover{border-color:#60a5fa;color:#ffffff;}"
    ".tv-measure-pill-btn.armed{background:#2563eb;color:#ffffff;border-color:#60a5fa;}"
    ".tv-measure-card{position:absolute;pointer-events:auto;padding:7px 11px;border-radius:7px;"
    "color:#ffffff;font-family:system-ui,-apple-system,sans-serif;font-size:12px;line-height:1.38;"
    "font-weight:600;box-shadow:0 6px 18px rgba(0,0,0,0.45);white-space:nowrap;z-index:68;user-select:none;}"
    ".tv-measure-card-head{display:flex;align-items:center;justify-content:space-between;gap:10px;}"
    ".tv-measure-close{cursor:pointer;font-size:13px;line-height:1;opacity:0.85;padding:0 2px;}"
    ".tv-measure-close:hover{opacity:1;}"
    ".tv-measure-tag{position:absolute;pointer-events:none;padding:1px 6px;border-radius:4px;"
    "font-size:10.5px;font-weight:700;color:#ffffff;white-space:nowrap;box-shadow:0 2px 6px rgba(0,0,0,0.35);z-index:62;}"
    "</style>",
    unsafe_allow_html=True,
)

_usa_st_html_m = hasattr(st, "html") and "unsafe_allow_javascript" in inspect.signature(st.html).parameters
_js_chart_measure = """
<script>
(function() {
    const pWin = __USE_PARENT__ ? window.parent : window;
    const pDoc = pWin.document;
    const SVG_NS = "http://www.w3.org/2000/svg";

    function fmtNumBr(v, dec) {
        if (!Number.isFinite(v)) return "—";
        return v.toLocaleString("pt-BR", { minimumFractionDigits: dec, maximumFractionDigits: dec });
    }

    function isCartesianPlot(gd) {
        if (!gd || !gd._fullLayout) return false;
        const xa = gd._fullLayout.xaxis;
        const ya = gd._fullLayout.yaxis;
        return !!(xa && ya && (typeof xa.c2p === "function" || Array.isArray(xa.range)));
    }

    function getDragEl(gd) {
        return gd.querySelector(".nsewdrag") || gd.querySelector("rect.drag") || gd;
    }

    function axisD2C(ax, d) {
        if (typeof ax.d2c === "function") return ax.d2c(d);
        if (ax.type === "log") return Math.log10(Number(d));
        if (ax.type === "date") return new Date(d).getTime();
        return Number(d);
    }

    function axisC2D(ax, c) {
        if (ax.type === "log") return Math.pow(10, c);
        if (typeof ax.c2d === "function") return ax.c2d(c);
        return c;
    }

    function toPxX(ax, c, width) {
        if (typeof ax.c2p === "function") return ax.c2p(c);
        const r0 = axisD2C(ax, ax.range[0]);
        const r1 = axisD2C(ax, ax.range[1]);
        const len = ax._length || width || 1;
        return ((c - r0) / (r1 - r0 || 1)) * len;
    }

    function toPxY(ax, c, height) {
        if (typeof ax.c2p === "function") return ax.c2p(c);
        const r0 = axisD2C(ax, ax.range[0]);
        const r1 = axisD2C(ax, ax.range[1]);
        const len = ax._length || height || 1;
        return len - ((c - r0) / (r1 - r0 || 1)) * len;
    }

    function toCoordX(ax, px, width) {
        if (typeof ax.p2c === "function") return ax.p2c(px);
        const r0 = axisD2C(ax, ax.range[0]);
        const r1 = axisD2C(ax, ax.range[1]);
        const len = ax._length || width || 1;
        return r0 + (px / len) * (r1 - r0);
    }

    function toCoordY(ax, py, height) {
        if (typeof ax.p2c === "function") return ax.p2c(py);
        const r0 = axisD2C(ax, ax.range[0]);
        const r1 = axisD2C(ax, ax.range[1]);
        const len = ax._length || height || 1;
        return r1 - (py / len) * (r1 - r0);
    }

    function formatXDisplay(ax, pt) {
        if (pt.rawLabel !== undefined) return String(pt.rawLabel);
        if (ax.type === "category") {
            const cats = ax._categories || [];
            const idx = Math.max(0, Math.min(cats.length - 1, Math.round(pt.cx)));
            return cats[idx] !== undefined ? String(cats[idx]) : "";
        }
        if (ax.type === "date") {
            const raw = pt.rawX !== undefined ? String(pt.rawX) : String(axisC2D(ax, pt.cx) || "");
            const m = raw.match(/^(\\d{4})-(\\d{2})-(\\d{2})(?:[T\\s](\\d{2}):(\\d{2}))?/);
            if (m) {
                const base = m[3] + "/" + m[2] + "/" + m[1];
                return (m[4] && m[5] && !(m[4] === "00" && m[5] === "00")) ? (base + " " + m[4] + ":" + m[5]) : base;
            }
            return raw;
        }
        return fmtNumBr(Number(axisC2D(ax, pt.cx)), 2);
    }

    function pointFromEvent(gd, e) {
        const dragEl = getDragEl(gd);
        const rect = dragEl.getBoundingClientRect();
        const px = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
        const py = Math.max(0, Math.min(rect.height, e.clientY - rect.top));
        const xa = gd._fullLayout.xaxis;
        const ya = gd._fullLayout.yaxis;

        let bestPt = null;
        let bestDist = Infinity;
        const calcArr = gd.calcdata || [];
        const dataArr = gd.data || [];
        const visibleCnt = dataArr.filter(function(t) { return t && t.visible !== false && t.visible !== "legendonly" && t.hoverinfo !== "skip"; }).length;
        const maxDy = visibleCnt <= 1 ? 36 : 22;

        for (let ti = 0; ti < calcArr.length; ti++) {
            const tr = dataArr[ti];
            const pts = calcArr[ti];
            if (!tr || !pts || !pts.length) continue;
            if (tr.visible === false || tr.visible === "legendonly" || tr.type === "pie" || tr.hoverinfo === "skip") continue;
            const rawXs = Array.isArray(tr.x) ? tr.x : null;
            const rawCd = Array.isArray(tr.customdata) ? tr.customdata : null;
            const rawTxts = Array.isArray(tr.text) ? tr.text : null;

            for (let i = 0; i < pts.length; i++) {
                const cpt = pts[i];
                if (!cpt) continue;
                const ptCx = cpt.x;
                const ptCy = Number.isFinite(cpt.close) ? cpt.close : (Number.isFinite(cpt.c) ? cpt.c : cpt.y);
                if (!Number.isFinite(ptCx) || !Number.isFinite(ptCy)) continue;

                const ptPx = toPxX(xa, ptCx, rect.width);
                const ptPy = toPxY(ya, ptCy, rect.height);
                const dx = ptPx - px;
                const dy = ptPy - py;
                if (Math.abs(dy) <= maxDy && Math.abs(dx) <= 24) {
                    const dist = Math.hypot(dx, dy);
                    if (dist < bestDist) {
                        bestDist = dist;
                        const valYNum = Number(axisC2D(ya, ptCy));
                        let rawLabel = undefined;
                        let rawTs = undefined;
                        if (rawCd && Array.isArray(rawCd[i]) && typeof rawCd[i][0] === "string") {
                            rawLabel = rawCd[i][0];
                            if (rawCd[i].length >= 3 && Number.isFinite(Number(rawCd[i][2]))) {
                                rawTs = Number(rawCd[i][2]);
                            }
                        } else if (rawTxts && typeof rawTxts[i] === "string") {
                            rawLabel = rawTxts[i];
                        }
                        bestPt = {
                            cx: ptCx,
                            cy: ptCy,
                            valY: Number.isFinite(valYNum) ? valYNum : ptCy,
                            rawX: rawXs ? rawXs[i] : undefined,
                            rawLabel: rawLabel,
                            rawTs: rawTs,
                            idx: i,
                            traceIdx: ti,
                            snapped: true
                        };
                    }
                }
            }
        }

        if (bestPt) return bestPt;

        const cx = toCoordX(xa, px, rect.width);
        const cy = toCoordY(ya, py, rect.height);
        const valY = Number(axisC2D(ya, cy));
        let fbLabel = undefined;
        let fbTs = undefined;
        const tr0 = dataArr[0];
        if (tr0 && Array.isArray(tr0.customdata) && tr0.customdata.length) {
            const idxF = Math.max(0, Math.min(tr0.customdata.length - 1, Math.round(cx)));
            const rowCd = tr0.customdata[idxF];
            if (Array.isArray(rowCd) && typeof rowCd[0] === "string") {
                fbLabel = rowCd[0];
                if (rowCd.length >= 3 && Number.isFinite(Number(rowCd[2]))) fbTs = Number(rowCd[2]);
            }
        }
        return {
            cx: cx,
            cy: cy,
            valY: Number.isFinite(valY) ? valY : cy,
            rawX: undefined,
            rawLabel: fbLabel,
            rawTs: fbTs,
            idx: null,
            traceIdx: null,
            snapped: false
        };
    }

    function svgEl(tag, attrs) {
        const el = pDoc.createElementNS(SVG_NS, tag);
        if (attrs) {
            Object.keys(attrs).forEach(function(k) {
                el.setAttribute(k, String(attrs[k]));
            });
        }
        return el;
    }

    function updateToolbarBtn(gd) {
        if (!gd) return;
        const btn = gd.querySelector(".tv-measure-pill-btn");
        if (!btn) return;
        const armed = !!gd.__measureArmed;
        const active = !!(gd.__measureState && gd.__measureState.state === "measuring");
        if (armed || active) {
            btn.classList.add("armed");
            btn.textContent = "📏 Medindo... (arraste ou clique 2 pts)";
        } else {
            btn.classList.remove("armed");
            btn.textContent = "📏 Medir (Shift+Arrastar)";
        }
    }

    function clearMeasure(gd) {
        if (!gd) return;
        gd.__measureState = null;
        gd.__measureArmed = false;
        const ov = gd.querySelector(".tv-measure-overlay");
        if (ov) ov.replaceChildren();
        if (pWin.__activeMeasuringGd === gd) {
            pWin.__activeMeasuringGd = null;
        }
        updateToolbarBtn(gd);
    }

    function renderMeasure(gd) {
        if (!gd || !isCartesianPlot(gd)) return;
        updateToolbarBtn(gd);
        const stM = gd.__measureState;
        let ov = gd.querySelector(".tv-measure-overlay");
        if (!stM || !stM.p1 || !stM.p2) {
            if (ov) ov.replaceChildren();
            return;
        }
        if (!ov) {
            if (getComputedStyle(gd).position === "static") {
                gd.style.position = "relative";
            }
            ov = pDoc.createElement("div");
            ov.className = "tv-measure-overlay";
            gd.appendChild(ov);
        }

        const dragEl = getDragEl(gd);
        const gdRect = gd.getBoundingClientRect();
        const dragRect = dragEl.getBoundingClientRect();
        if (!dragRect.width || !dragRect.height) return;

        const offL = dragRect.left - gdRect.left;
        const offT = dragRect.top - gdRect.top;
        const xa = gd._fullLayout.xaxis;
        const ya = gd._fullLayout.yaxis;

        const px1 = Math.max(0, Math.min(dragRect.width, toPxX(xa, stM.p1.cx, dragRect.width)));
        const py1 = Math.max(0, Math.min(dragRect.height, toPxY(ya, stM.p1.cy, dragRect.height)));
        const px2 = Math.max(0, Math.min(dragRect.width, toPxX(xa, stM.p2.cx, dragRect.width)));
        const py2 = Math.max(0, Math.min(dragRect.height, toPxY(ya, stM.p2.cy, dragRect.height)));

        const x1 = offL + px1;
        const y1 = offT + py1;
        const x2 = offL + px2;
        const y2 = offT + py2;

        const rx = Math.min(x1, x2);
        const ry = Math.min(y1, y2);
        const rw = Math.max(1, Math.abs(x2 - x1));
        const rh = Math.max(1, Math.abs(y2 - y1));

        const v1 = stM.p1.valY;
        const v2 = stM.p2.valY;
        const diff = v2 - v1;
        const pref = ya.tickprefix || "";
        const suf = ya.ticksuffix || "";

        let pct = 0;
        if (suf === "%") {
            const base1 = 1 + (v1 / 100);
            pct = base1 > 0.0001 ? (((1 + (v2 / 100)) / base1) - 1) * 100 : diff;
        } else {
            pct = Math.abs(v1) > 1e-9 ? (diff / Math.abs(v1)) * 100 : 0;
        }

        const ehAlta = diff >= 0;
        const corMain = ehAlta ? "#16a34a" : "#e11d48";
        const corStroke = ehAlta ? "rgba(34, 197, 94, 0.90)" : "rgba(244, 63, 94, 0.90)";
        const corFill = ehAlta ? "rgba(34, 197, 94, 0.18)" : "rgba(244, 63, 94, 0.18)";
        const sinalD = diff > 0 ? "+" : "";
        const sinalP = pct > 0 ? "+" : "";

        const v1Fmt = pref + fmtNumBr(v1, 2) + suf;
        const v2Fmt = pref + fmtNumBr(v2, 2) + suf;
        const diffFmt = (suf === "%")
            ? (sinalD + fmtNumBr(diff, 2) + " p.p. (" + sinalP + fmtNumBr(pct, 2) + "%)")
            : (sinalD + pref + fmtNumBr(diff, 2) + suf + " (" + sinalP + fmtNumBr(pct, 2) + "%)");

        const xLbl1 = formatXDisplay(xa, stM.p1);
        const xLbl2 = formatXDisplay(xa, stM.p2);
        let spanTxt = "";
        const temRawTs = Number.isFinite(stM.p1.rawTs) && Number.isFinite(stM.p2.rawTs);
        if (xa.type === "date" || temRawTs) {
            const msDiff = temRawTs ? Math.abs(stM.p2.rawTs - stM.p1.rawTs) : Math.abs(stM.p2.cx - stM.p1.cx);
            const dias = Math.round(msDiff / 86400000);
            const hrs = Math.round(msDiff / 3600000);
            const dur = dias >= 1 ? (dias + "d") : (hrs >= 1 ? (hrs + "h") : (Math.round(msDiff / 60000) + "min"));
            if (stM.p1.snapped && stM.p2.snapped && stM.p1.traceIdx === stM.p2.traceIdx && stM.p1.idx !== null && stM.p2.idx !== null) {
                const pts = Math.abs(stM.p2.idx - stM.p1.idx);
                spanTxt = pts + " pts · " + dur;
            } else {
                spanTxt = dur;
            }
            if (xLbl1 && xLbl2) spanTxt = xLbl1 + " → " + xLbl2 + " (" + spanTxt + ")";
        } else if (xLbl1 && xLbl2) {
            spanTxt = xLbl1 + " → " + xLbl2;
        }

        const svg = svgEl("svg", { class: "tv-measure-svg" });
        svg.appendChild(svgEl("rect", {
            x: rx, y: ry, width: rw, height: rh,
            fill: corFill, stroke: corStroke, "stroke-width": "1.2", "stroke-dasharray": "4 3"
        }));
        svg.appendChild(svgEl("line", {
            x1: offL, y1: y1, x2: offL + dragRect.width, y2: y1,
            stroke: "rgba(148,163,184,0.45)", "stroke-width": "1", "stroke-dasharray": "3 3"
        }));
        svg.appendChild(svgEl("line", {
            x1: offL, y1: y2, x2: offL + dragRect.width, y2: y2,
            stroke: corStroke, "stroke-width": "1", "stroke-dasharray": "3 3"
        }));

        const midX = rx + rw / 2;
        const midY = ry + rh / 2;
        if (rh > 14) {
            svg.appendChild(svgEl("line", {
                x1: midX, y1: y1, x2: midX, y2: y2,
                stroke: corStroke, "stroke-width": "1.6"
            }));
            const dirV = y2 >= y1 ? 1 : -1;
            svg.appendChild(svgEl("polygon", {
                points: midX + "," + y2 + " " + (midX - 5) + "," + (y2 - 7 * dirV) + " " + (midX + 5) + "," + (y2 - 7 * dirV),
                fill: corStroke
            }));
        }
        if (rw > 14) {
            svg.appendChild(svgEl("line", {
                x1: x1, y1: midY, x2: x2, y2: midY,
                stroke: corStroke, "stroke-width": "1.6"
            }));
            const dirH = x2 >= x1 ? 1 : -1;
            svg.appendChild(svgEl("polygon", {
                points: x2 + "," + midY + " " + (x2 - 7 * dirH) + "," + (midY - 5) + " " + (x2 - 7 * dirH) + "," + (midY + 5),
                fill: corStroke
            }));
        }

        svg.appendChild(svgEl("circle", {
            cx: x1, cy: y1, r: "4.5", fill: "#3b82f6", stroke: "#ffffff", "stroke-width": "1.5"
        }));
        svg.appendChild(svgEl("circle", {
            cx: x2, cy: y2, r: "4.8", fill: corMain, stroke: "#ffffff", "stroke-width": "1.5"
        }));

        const tagSideX = ya.side === "right" ? (offL + dragRect.width + 4) : Math.max(2, offL - 66);
        const tag1 = pDoc.createElement("div");
        tag1.className = "tv-measure-tag";
        tag1.style.left = tagSideX + "px";
        tag1.style.top = Math.max(0, y1 - 10) + "px";
        tag1.style.background = "#2563eb";
        tag1.textContent = v1Fmt;

        const tag2 = pDoc.createElement("div");
        tag2.className = "tv-measure-tag";
        tag2.style.left = tagSideX + "px";
        tag2.style.top = Math.max(0, y2 - 10) + "px";
        tag2.style.background = corMain;
        tag2.textContent = v2Fmt;

        const cardWEst = 240;
        const cardLeft = Math.max(offL + 4, Math.min(offL + dragRect.width - cardWEst, midX - 110));
        const abaixo = (ry + rh + 64 <= offT + dragRect.height + 10);
        const cardTop = abaixo ? (ry + rh + 8) : Math.max(offT + 4, ry - 64);

        const card = pDoc.createElement("div");
        card.className = "tv-measure-card";
        card.style.left = cardLeft + "px";
        card.style.top = cardTop + "px";
        card.style.background = corMain;

        const head = pDoc.createElement("div");
        head.className = "tv-measure-card-head";
        const spanDiff = pDoc.createElement("span");
        spanDiff.textContent = diffFmt;
        const closeBtn = pDoc.createElement("span");
        closeBtn.className = "tv-measure-close";
        closeBtn.title = "Fechar medição (Esc)";
        closeBtn.textContent = "✕";
        head.appendChild(spanDiff);
        head.appendChild(closeBtn);

        const valsDiv = pDoc.createElement("div");
        valsDiv.style.fontSize = "11px";
        valsDiv.style.opacity = "0.95";
        valsDiv.style.fontWeight = "500";
        valsDiv.textContent = v1Fmt + " → " + v2Fmt;

        const subDiv = pDoc.createElement("div");
        subDiv.style.fontSize = "10.5px";
        subDiv.style.opacity = "0.9";
        subDiv.textContent = stM.state === "measuring"
            ? "Solte o arraste ou clique no ponto final"
            : spanTxt;

        card.appendChild(head);
        card.appendChild(valsDiv);
        if (subDiv.textContent) card.appendChild(subDiv);

        ov.replaceChildren(svg, tag1, tag2, card);
    }

    function attachPlot(gd) {
        if (!gd || !isCartesianPlot(gd)) return;
        if (getComputedStyle(gd).position === "static") {
            gd.style.position = "relative";
        }
        if (!gd.querySelector(".tv-measure-pill-btn")) {
            const btn = pDoc.createElement("div");
            btn.className = "tv-measure-pill-btn";
            btn.title = "Ativar régua de variação (%) — ou segure Shift + Botão Esquerdo e arraste no gráfico";
            btn.textContent = "📏 Medir (Shift+Arrastar)";
            gd.appendChild(btn);
        }
        if (gd.dataset.measureReady === "1") return;
        gd.dataset.measureReady = "1";
        if (typeof gd.on === "function") {
            gd.on("plotly_relayout", function() { renderMeasure(gd); });
            gd.on("plotly_afterplot", function() {
                attachPlot(gd);
                renderMeasure(gd);
            });
        }
    }

    function scanPlots() {
        pDoc.querySelectorAll(".js-plotly-plot").forEach(attachPlot);
    }

    scanPlots();

    if (!pWin.__chartMeasureObserver) {
        let tm = null;
        pWin.__chartMeasureObserver = new MutationObserver(function() {
            if (tm) clearTimeout(tm);
            tm = setTimeout(function() {
                tm = null;
                scanPlots();
            }, 80);
        });
        pWin.__chartMeasureObserver.observe(pDoc.body, { childList: true, subtree: true });
    }

    if (!pWin.__chartMeasureAttachedV2) {
        pWin.__chartMeasureAttachedV2 = true;

        function blockEvent(e) {
            e.preventDefault();
            e.stopPropagation();
            if (typeof e.stopImmediatePropagation === "function") {
                e.stopImmediatePropagation();
            }
        }

        function onDownEvent(e) {
            if (e.button !== 0) return;

            const pillBtn = e.target && e.target.closest ? e.target.closest(".tv-measure-pill-btn") : null;
            if (pillBtn) {
                blockEvent(e);
                if (e.type === "pointerdown") {
                    const gdP = pillBtn.closest(".js-plotly-plot");
                    if (gdP) {
                        if (gdP.__measureArmed || (gdP.__measureState && gdP.__measureState.state === "measuring")) {
                            clearMeasure(gdP);
                        } else {
                            clearMeasure(gdP);
                            gdP.__measureArmed = true;
                            updateToolbarBtn(gdP);
                        }
                    }
                }
                return;
            }

            const closeBtn = e.target && e.target.closest ? e.target.closest(".tv-measure-close") : null;
            if (closeBtn) {
                blockEvent(e);
                if (e.type === "pointerdown") {
                    clearMeasure(closeBtn.closest(".js-plotly-plot"));
                }
                return;
            }

            const gd = e.target && e.target.closest ? e.target.closest(".js-plotly-plot") : null;
            if (!gd) return;

            if (e.shiftKey) {
                blockEvent(e);
            }
            if (!isCartesianPlot(gd)) return;
            attachPlot(gd);

            const dragEl = getDragEl(gd);
            const rect = dragEl.getBoundingClientRect();
            const dentro = e.clientX >= rect.left - 6 && e.clientX <= rect.right + 6 && e.clientY >= rect.top - 6 && e.clientY <= rect.bottom + 6;
            if (!dentro) return;

            if (pWin.__activeMeasuringGd && pWin.__activeMeasuringGd === gd && gd.__measureState && gd.__measureState.state === "measuring") {
                blockEvent(e);
                if (e.type === "pointerdown") {
                    pWin.__suppressPlotClickUntil = Date.now() + 400;
                    gd.__measureState.p2 = pointFromEvent(gd, e);
                    gd.__measureState.state = "locked";
                    pWin.__activeMeasuringGd = null;
                    renderMeasure(gd);
                }
                return;
            }

            if (e.shiftKey || gd.__measureArmed) {
                blockEvent(e);
                if (e.type === "pointerdown") {
                    gd.__measureArmed = false;
                    pWin.__suppressPlotClickUntil = Date.now() + 400;
                    if (pWin.__activeMeasuringGd && pWin.__activeMeasuringGd !== gd) {
                        clearMeasure(pWin.__activeMeasuringGd);
                    }
                    const p1 = pointFromEvent(gd, e);
                    gd.__measureState = {
                        state: "measuring",
                        p1: p1,
                        p2: p1,
                        startX: e.clientX,
                        startY: e.clientY
                    };
                    pWin.__activeMeasuringGd = gd;
                    renderMeasure(gd);
                }
                return;
            }

            if (e.type === "pointerdown" && gd.__measureState && gd.__measureState.state === "locked") {
                const insideCard = e.target && e.target.closest ? e.target.closest(".tv-measure-card") : null;
                if (!insideCard) {
                    gd.__pendingClearStart = { x: e.clientX, y: e.clientY };
                }
            }
        }

        pWin.addEventListener("pointerdown", onDownEvent, true);
        pWin.addEventListener("mousedown", onDownEvent, true);

        pWin.addEventListener("pointermove", function(e) {
            const gd = pWin.__activeMeasuringGd;
            if (!gd || !gd.__measureState || gd.__measureState.state !== "measuring") return;
            blockEvent(e);
            gd.__measureState.p2 = pointFromEvent(gd, e);
            renderMeasure(gd);
        }, true);

        pWin.addEventListener("mousemove", function(e) {
            const gd = pWin.__activeMeasuringGd;
            if (gd && gd.__measureState && gd.__measureState.state === "measuring") {
                blockEvent(e);
            }
        }, true);

        pWin.addEventListener("pointerup", function(e) {
            if (e.button !== 0) return;
            const gd = pWin.__activeMeasuringGd;
            if (gd && gd.__measureState && gd.__measureState.state === "measuring") {
                const dist = Math.hypot(e.clientX - gd.__measureState.startX, e.clientY - gd.__measureState.startY);
                if (dist >= 6) {
                    blockEvent(e);
                    pWin.__suppressPlotClickUntil = Date.now() + 400;
                    gd.__measureState.p2 = pointFromEvent(gd, e);
                    gd.__measureState.state = "locked";
                    pWin.__activeMeasuringGd = null;
                    renderMeasure(gd);
                }
                return;
            }
            pDoc.querySelectorAll(".js-plotly-plot").forEach(function(plotEl) {
                if (plotEl.__pendingClearStart) {
                    const infoC = plotEl.__pendingClearStart;
                    plotEl.__pendingClearStart = null;
                    if (Math.hypot(e.clientX - infoC.x, e.clientY - infoC.y) < 6) {
                        clearMeasure(plotEl);
                    }
                }
            });
        }, true);

        pWin.addEventListener("mouseup", function(e) {
            if (e.shiftKey || pWin.__activeMeasuringGd) {
                const gd = e.target && e.target.closest ? e.target.closest(".js-plotly-plot") : null;
                if (gd || pWin.__activeMeasuringGd) {
                    blockEvent(e);
                }
            }
        }, true);

        pWin.addEventListener("click", function(e) {
            if (pWin.__suppressPlotClickUntil && Date.now() < pWin.__suppressPlotClickUntil) {
                const gd = e.target && e.target.closest ? e.target.closest(".js-plotly-plot") : null;
                if (gd) {
                    blockEvent(e);
                }
            }
        }, true);

        pWin.addEventListener("keydown", function(e) {
            if (e.key === "Escape") {
                pDoc.querySelectorAll(".js-plotly-plot").forEach(function(gd) {
                    if (gd.__measureState || gd.__measureArmed) clearMeasure(gd);
                });
            }
        }, true);
    }
})();
</script>
""".replace("__USE_PARENT__", "false" if _usa_st_html_m else "true")

if _usa_st_html_m:
    st.html(_js_chart_measure, unsafe_allow_javascript=True)
else:
    components.html(_js_chart_measure, height=0)

_usa_st_html_mem = hasattr(st, "html") and "unsafe_allow_javascript" in inspect.signature(st.html).parameters
_js_memoria = JS_MEMORIA_INTERFACE.replace("__USE_PARENT__", "false" if _usa_st_html_mem else "true")
if _usa_st_html_mem:
    st.html(_js_memoria, unsafe_allow_javascript=True)
else:
    components.html(_js_memoria, height=0)

st.divider()
st.caption("Aviso: Estudo quantitativo e educacional com dados obtidos via Fundamentus, CVM Dados Abertos e Yahoo Finance. Não constitui recomendação oficial de compra ou venda.")
