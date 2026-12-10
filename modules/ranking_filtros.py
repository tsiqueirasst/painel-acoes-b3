import math
import re
import time
import unicodedata

import pandas as pd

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

MIN_ANOS_DIVIDENDOS = 3

TRANSMISSORAS_B3 = {"TAEE11", "TAEE3", "TAEE4", "ISAE4", "ISAE3", "TRPL4", "TRPL3", "ALUP11", "ALUP3", "ALUP4"}

_CONCESSOES_TRANSP_RAIZ = {"ECOR", "RAIL", "MOTV", "CCRO", "STBP", "TPIS", "HBSA"}
_DISTRIB_COMBUSTIVEIS_RAIZ = {"UGPA", "VBBR", "CSAN"}
_REAL_ESTATE_CONSTR_RAIZ = {
    "TRIS", "EZTC", "MELK", "LPSB", "PDGR", "CYRE", "MRVE", "DIRR", "CURY", "PLPL",
    "MDNE", "LAVV", "MTRE", "TEND", "EVEN", "HBOR", "GFSA", "TCSA", "VIVR",
}
_PROPERTIES_SHOPPINGS_RAIZ = {"MULT", "IGTI", "ALOS", "JHSF", "LOGG", "SCAR", "SYNE", "HBRE"}
_FINANCEIRO_ASSET_LIGHT_RAIZ = {"BBSE", "CXSE", "PSSA", "WIZC", "B3SA"}

_HOLDINGS_PURAS_CTRL = {
    "GOAU4": ("GGBR4", 0.82),
    "GOAU3": ("GGBR4", 0.82),
    "ITSA4": ("ITUB4", 0.85),
    "ITSA3": ("ITUB4", 0.85),
    "BRAP4": ("VALE3", 0.82),
    "BRAP3": ("VALE3", 0.82),
}


def _norm_txt(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()


def fmt_num(val: float, casas: int = 2) -> str:
    s = f"{val:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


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


def _var_i10_valida(v_i10: float | None, v_yf: float | None) -> float | None:
    """Antes da abertura o Investidor10 zera a variação (0,00%): nesse caso vale a do último pregão (Yahoo)."""
    if v_i10 is not None and abs(float(v_i10)) <= 0.004 and v_yf is not None and abs(float(v_yf)) > 0.004:
        return None
    return v_i10


def calcular_graham(lpa, vpa, roe, eh_ciclica: bool = False) -> float | None:
    """Graham ajustado pelo ROE (Ke 14%). ROE baixo penaliza até 0,40; compounders não cíclicos com ROE > 16% têm prêmio moderado até 1,65."""
    if lpa is None or vpa is None or float(lpa) <= 0 or float(vpa) <= 0:
        return None
    if roe is None:
        f = 1.0
    elif eh_ciclica:
        f = max(0.40, min(1.0, float(roe) / 14.0))
    elif float(roe) <= 16.0:
        f = max(0.40, min(1.15, float(roe) / 14.0))
    else:
        f = min(1.65, 1.15 + ((float(roe) - 16.0) / 30.0) * 0.50)
    return math.sqrt(22.5 * float(lpa) * float(vpa) * f)


def calc_ms(preco_calc: float | None, cotacao: float) -> float | None:
    if preco_calc is None or preco_calc <= 0:
        return None
    return ((preco_calc - cotacao) / preco_calc) * 100


def mapear_trilha(setor: str, subsetor: str = "", segmento: str = "", ticker: str = "") -> str:
    s = _norm_txt(f"{setor} {subsetor} {segmento}")
    tk4 = str(ticker or "").strip().upper()[:4]
    if tk4 in _CONCESSOES_TRANSP_RAIZ:
        return "CONCESSOES_UTILITIES"
    if tk4 in _DISTRIB_COMBUSTIVEIS_RAIZ:
        return "GERAL_VAREJO_TECH_IND"
    if tk4 in _REAL_ESTATE_CONSTR_RAIZ or tk4 in _PROPERTIES_SHOPPINGS_RAIZ:
        return "REAL_ESTATE"
    if any(b in s for b in ("banco", "intermediarios financeiros", "previdencia", "seguro", "servicos financeiros")):
        return "FINANCEIRO"
    if any(u in s for u in ("utilidade publica", "energia", "eletric", "saneamento", "agua", "transmiss", "rodovia", "porto", "ferrovia", "concess")) or (re.search(r"\bgas\b", s) and "petroleo" not in s):
        return "CONCESSOES_UTILITIES"
    if "transporte" in s:
        return "GERAL_VAREJO_TECH_IND"
    if any(c in s for c in ("petroleo", "biocombustiveis", "mineracao", "siderurgia", "metalurgia", "madeira e papel", "papel e celulose", "celulose", "agropecuaria", "commodit")):
        return "COMMODITIES_CICLICAS"
    if any(r in s for r in ("construcao civil", "const. civil", "incorporac", "exploracao de imoveis", "imobiliari", "shopping")):
        return "REAL_ESTATE"
    return "GERAL_VAREJO_TECH_IND"


def _interp(x, pontos) -> float:
    """Interpolação linear por pontos (x, y) com x crescente. Substitui degraus: evita que o ranking salte por centavos."""
    x = float(x)
    if x <= pontos[0][0]:
        return float(pontos[0][1])
    for (x0, y0), (x1, y1) in zip(pontos, pontos[1:]):
        if x <= x1:
            return float(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
    return float(pontos[-1][1])


def _concava(val: float, ref: float, max_pts: float, k: float = 2.1) -> float:
    """Curva côncava assintótica [0, max_pts]: evita saturação no topo mantendo discriminação acima da referência."""
    if val <= 0.0 or ref <= 0.0:
        return 0.0
    ratio = float(val) / float(ref)
    num = 1.0 - math.exp(-k * ratio)
    den = 1.0 - math.exp(-k * 1.5)
    return max(0.0, min(max_pts, max_pts * (num / den)))


def _teto_suave(score: float, teto: float, faixa: float = 8.0, topo_in: float = 100.0) -> float:
    """Limita o score ao teto do selo sem criar empates: comprime [teto-faixa, topo_in] em [teto-faixa, teto]."""
    piso = teto - faixa
    if score <= piso or topo_in <= piso:
        return min(score, teto)
    return min(teto, piso + (score - piso) * faixa / (topo_in - piso))


def deduplicar_por_empresa(itens: list[dict], mapa_tk_cnpj: dict[str, str]) -> list[dict]:
    """Mantém só a classe mais líquida/atrativa de cada empresa (PETR3/PETR4, TAEE3/4/11...), anotando os demais tickers."""
    grupos: dict[str, list[dict]] = {}
    for r in itens:
        emp = mapa_tk_cnpj.get(r["ticker"]) or r["ticker"][:4]
        grupos.setdefault(emp, []).append(r)

    vencedores: dict[int, list[str]] = {}
    for lista_e in grupos.values():
        if len(lista_e) == 1:
            vencedores[id(lista_e[0])] = []
            continue

        def _chave_cls(x: dict) -> tuple:
            liq_v = float(x.get("liq_2m") or 0.0)
            sc_v = float(x.get("_ord_score_geral", x.get("score_geral") or 0.0))
            return (
                1 if liq_v >= 500_000.0 else 0,
                sc_v + min(6.0, math.log10(max(1.0, liq_v)) * 0.6),
                liq_v,
            )

        best_r = max(lista_e, key=_chave_cls)
        outros = [x["ticker"] for x in lista_e if x["ticker"] != best_r["ticker"]]
        vencedores[id(best_r)] = outros

    out = []
    for r in itens:
        if id(r) in vencedores:
            outros = vencedores[id(r)]
            out.append({**r, "_outros_tickers": outros} if outros else r)
    return out


def sort_resultados(lista: list[dict], chave: str, reverso: bool) -> list[dict]:
    validos = [x for x in lista if x.get(chave) is not None]
    nulos = [x for x in lista if x.get(chave) is None]
    validos.sort(key=lambda x: x.get(f"_ord_{chave}", x[chave]), reverse=reverso)
    return validos + nulos


def _score_ordem(x: dict, chave: str):
    return x.get(f"_ord_{chave}", x.get(chave))


def _reconciliar_roe(roe_i10, roe_fund, roe_yf, lpa, vpa):
    """Escolhe o ROE mais coerente com LPA/VPA quando as fontes divergem e rejeita valores extremos (>100%) do I10 se outra fonte estiver normal."""
    if roe_i10 is not None and abs(float(roe_i10)) > 100.0 and any(x is not None and abs(float(x)) <= 65.0 for x in (roe_fund, roe_yf)):
        roe_i10 = None
    cands = [float(v) for v in (roe_i10, roe_fund, roe_yf) if v is not None]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    if max(cands) - min(cands) <= 8.0 and (min(cands) > 0) == (max(cands) > 0):
        return cands[0]
    plausiveis = [v for v in cands if abs(v) <= 100.0]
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


def _escolher_cotacao(yf_p, i10_p, fund_p) -> tuple[float | None, bool]:
    """Consenso por maioria: Yahoo isolado e divergente não vence duas fontes BR concordantes (ex.: RAIZ4).
    Retorna (cotação, consenso_br_substituiu_yahoo)."""
    def _v(x):
        try:
            x = float(x)
            return x if x > 0 else None
        except (TypeError, ValueError):
            return None

    yf_p, i10_p, fund_p = _v(yf_p), _v(i10_p), _v(fund_p)
    if i10_p and fund_p and 0.90 <= (i10_p / fund_p) <= 1.10:
        if not yf_p or not (0.65 <= yf_p / i10_p <= 1.50):
            return i10_p, bool(yf_p)
    return (yf_p or i10_p or fund_p), False


def montar_indice_melhor_div_empresa(
    todos_ativos: list[dict],
    mapa_tk_cnpj_div: dict[str, str],
    dados_yf: dict,
    dados_yf_leve: dict,
    dados_i10: dict,
) -> dict[str, tuple]:
    best_div_por_emp: dict[str, tuple] = {}
    for a_d in todos_ativos:
        td = a_d["ticker"]
        emp_d = mapa_tk_cnpj_div.get(td) or td[:4]
        yf_d = dados_yf.get(td) or dados_yf_leve.get(td, {})
        i10_d = dados_i10.get(td, {})
        anos_d = int(yf_d.get("anos_hist") or 0)
        dy_d = float(i10_d.get("dy_i10") or a_d.get("dy_12m") or 0.0)
        cot_d = float(yf_d.get("cotacao_yf") or i10_d.get("cotacao_i10") or a_d.get("cotacao") or 0.0)
        dpa6_d = yf_d.get("dpa_med_6a")
        rank_d = (1 if anos_d >= 3 else 0, anos_d, 1 if dy_d > 0.0 else 0, float(a_d.get("liq_2m") or 0.0))
        cur_d = best_div_por_emp.get(emp_d)
        if dy_d > 0.0 and cot_d > 0.0 and (cur_d is None or rank_d > cur_d[0]):
            best_div_por_emp[emp_d] = (rank_d, dy_d, anos_d, dpa6_d, cot_d)
    return best_div_por_emp


def ordenar_e_rankear_resultados(resultados: list[dict]) -> list[dict]:
    resultados_ord = sorted(
        resultados,
        key=lambda x: (1 if x.get("_rankeado") else 0, _score_ordem(x, "score_geral"), _score_ordem(x, "score_lp")),
        reverse=True,
    )
    idx_pos_r = 0
    for r in resultados_ord:
        if r.get("_rankeado"):
            idx_pos_r += 1
            r["pos_ranking"] = idx_pos_r
        else:
            r["pos_ranking"] = None
    return resultados_ord