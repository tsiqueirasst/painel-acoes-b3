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
_FINANCEIRO_ASSET_LIGHT_RAIZ = {"BBSE", "CXSE", "PSSA", "WIZC", "B3SA", "BRBI", "IRBR"}
_NAO_COMPOUNDER_RAIZ = {"LEVE", "TGMA", "MILS", "VAMO", "RENT", "MOVI", "RAPT", "MYPK", "FRAS", "TUPY"}
_EDUCACAO_RAIZ = {"SEER", "VTRU", "YDUQ", "ANIM", "COGN", "CSED", "BAHI"}
_LOCACAO_RAIZ = {"MILS", "RENT", "MOVI", "VAMO", "ARML"}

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
    if preco_calc >= cotacao or cotacao <= 0:
        return ((preco_calc - cotacao) / preco_calc) * 100
    return ((preco_calc - cotacao) / cotacao) * 100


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


def _concava(val: float, ref: float, max_pts: float, k: float = 1.65) -> float:
    """Curva côncava assintótica [0, max_pts]: só o topo extremo encosta no teto, preservando discriminação."""
    if val <= 0.0 or ref <= 0.0:
        return 0.0
    ratio = float(val) / float(ref)
    return max(0.0, min(max_pts, max_pts * (1.0 - math.exp(-k * ratio))))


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
            rk_v = 1 if x.get("_rankeado") else 0
            sc_v = float(x.get("_ord_score_geral", x.get("score_geral") or 0.0))
            return (
                1 if liq_v >= 500_000.0 else 0,
                rk_v,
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
    """Escolhe o ROE por consenso (2 de 3 fontes dentro de 4 p.p.) ou coerência com LPA/VPA."""
    if roe_i10 is not None and abs(float(roe_i10)) > 100.0 and any(x is not None and abs(float(x)) <= 65.0 for x in (roe_fund, roe_yf)):
        roe_i10 = None
    cands = [float(v) for v in (roe_i10, roe_fund, roe_yf) if v is not None]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    if len(cands) == 3:
        pares = ((cands[0], cands[1]), (cands[0], cands[2]), (cands[1], cands[2]))
        pares_ok = [(abs(a - b), (a + b) / 2.0) for a, b in pares if abs(a - b) <= 4.0]
        if pares_ok:
            return min(pares_ok, key=lambda x: x[0])[1]
    if max(cands) - min(cands) <= 8.0 and (min(cands) > 0) == (max(cands) > 0):
        return sum(cands) / len(cands)
    plausiveis = [v for v in cands if abs(v) <= 100.0]
    if plausiveis:
        cands = plausiveis
    if lpa is not None and float(lpa) != 0.0:
        mesmo_sinal = [v for v in cands if (v > 0) == (float(lpa) > 0)]
        if mesmo_sinal:
            cands = mesmo_sinal
    if lpa is not None and vpa is not None and float(lpa) != 0 and float(vpa) > 0:
        roe_calc = float(lpa) / float(vpa) * 100.0
        return min(cands, key=lambda v: abs(v - roe_calc))
    if (min(cands) > 0) != (max(cands) > 0):
        return min(cands)
    return cands[0]


def _escolher_cotacao(
    yf_p,
    i10_p,
    fund_p,
    gf_p=None,
    i10_ts=None,
    gf_ts=None,
    yf_ts=None,
    tv_p=None,
    gf_stale: bool = False,
    gs_p=None,
) -> tuple[float | None, bool]:
    """Prioridade de cotação oficial B3:
    1. Google Sheets CSV (=GOOGLEFINANCE("BVMF:TICKER";"price")) — fonte oficial da sua planilha
    2. Google Finance (BVMF, se disponível e não pré-fechamento stale)
    3. TradingView Scanner (BMFBOVESPA — fechamento/pregão oficial via API JSON em lote)
    4. Yahoo Finance (v8/finance/chart)
    5. Fundamentus (fechamento oficial B3)
    6. Investidor10 (último fallback — pode congelar em preço intraday antigo)
    Retorna (cotação, consenso_br_substituiu_yahoo)."""
    def _v(x):
        try:
            x = float(x)
            return x if x > 0 else None
        except (TypeError, ValueError):
            return None

    yf_p, i10_p, fund_p, gf_p, tv_p, gs_p = _v(yf_p), _v(i10_p), _v(fund_p), _v(gf_p), _v(tv_p), _v(gs_p)

    # 1) Planilha Google Sheets (=GOOGLEFINANCE) com trava leve contra outlier extremo (ex.: split recente/erro de célula)
    if gs_p:
        outros_gs = [x for x in ((gf_p if not gf_stale else None), tv_p, yf_p, fund_p) if x]
        if len(outros_gs) >= 2 and all(not (0.60 <= (gs_p / x) <= 1.40) for x in outros_gs):
            if max(outros_gs) / min(outros_gs) <= 1.20:
                alt_gs = (gf_p if not gf_stale else None) or tv_p or yf_p or fund_p
                consenso_br = bool(yf_p and alt_gs and not (0.85 <= (alt_gs / yf_p) <= 1.15))
                return alt_gs, consenso_br
        consenso_br = bool(yf_p and not (0.85 <= (gs_p / yf_p) <= 1.15))
        return gs_p, consenso_br

    # 2) Google Finance (BVMF) fresco
    if gf_p and not gf_stale:
        outros = [x for x in (tv_p, yf_p, fund_p) if x]
        if len(outros) >= 2 and all(not (0.65 <= (gf_p / x) <= 1.35) for x in outros):
            if max(outros) / min(outros) <= 1.20:
                alt_p = tv_p or yf_p or fund_p
                consenso_br = bool(yf_p and alt_p and not (0.85 <= (alt_p / yf_p) <= 1.15))
                return alt_p, consenso_br
        consenso_br = bool(yf_p and not (0.85 <= (gf_p / yf_p) <= 1.15))
        return gf_p, consenso_br

    # 3) TradingView Scanner (BMFBOVESPA oficial)
    if tv_p:
        consenso_br = bool(yf_p and not (0.85 <= (tv_p / yf_p) <= 1.15))
        return tv_p, consenso_br

    # 4) Yahoo Finance
    if yf_p:
        return yf_p, False

    # 5) Fundamentus (fechamento oficial B3)
    if fund_p:
        return fund_p, False

    # 6) Se Google Finance existia mas estava marcado pré-fechamento e não houve TV/YF/Fundamentus
    if gf_p:
        return gf_p, False

    # 7) Investidor10 (último fallback)
    if i10_p:
        return i10_p, False

    return None, False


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


def filtrar_ativos_base(
    todos_ativos: list[dict],
    filtro_listas: list[str],
    filtro_setores: list[str],
    favoritos: list[str] | set[str],
    posicoes_carteira: dict,
    busca_tickers: str,
    liq_min: float,
    top10_set: set[str] | None = None,
) -> tuple[list[dict], set[str]]:
    ativos_filtrados = todos_ativos

    if "🔥 Top 10 Principais da B3" in filtro_listas and top10_set:
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in top10_set]
    if "⭐ Apenas Meus Favoritos" in filtro_listas:
        fav_set = set(favoritos)
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in fav_set]
    if "💼 Apenas Minha Carteira" in filtro_listas:
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in posicoes_carteira]

    if busca_tickers and busca_tickers.strip():
        lista_busca = {x.strip().upper().replace(".SA", "") for x in busca_tickers.split(",") if x.strip()}
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in lista_busca]

    if liq_min > 0 and "💼 Apenas Minha Carteira" not in filtro_listas:
        ativos_filtrados = [a for a in ativos_filtrados if a["liq_2m"] >= liq_min]

    setores_alvo: set[str] = set()
    if "🌟 BESST (Bancos, Energia, Saneamento, Seguros e Telecom)" in filtro_listas:
        setores_alvo |= BESST_SETORES
    if filtro_setores:
        setores_alvo |= {ALIAS_PARA_SETOR.get(s, s) for s in filtro_setores}

    return ativos_filtrados, setores_alvo


def filtrar_ativos_por_setor(
    ativos_filtrados: list[dict],
    mapa_setores_ativos: dict[str, str],
    setores_alvo: set[str],
) -> list[dict]:
    if not setores_alvo:
        return ativos_filtrados
    return [a for a in ativos_filtrados if mapa_setores_ativos.get(a["ticker"]) in setores_alvo]


def calcular_preliminares(
    ativos_filtrados: list[dict],
    mapa_setores_ativos: dict[str, str],
    mapa_fin_seg: dict[str, str],
    yield_bazin_din: float,
    transmissoras_b3: set[str] | None = None,
) -> tuple[list[tuple[float, dict]], dict[str, dict]]:
    transm = TRANSMISSORAS_B3 if transmissoras_b3 is None else transmissoras_b3
    preliminares: list[tuple[float, dict]] = []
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
            "eh_transmissora": a["ticker"] in transm,
        }
        pt_bazin = a["dpa_12m"] / yield_bazin_din if a["dpa_12m"] > 0 else None
        graham = calcular_graham(lpa_pre, vpa_pre, roe_pre, trilha_pre == "COMMODITIES_CICLICAS")
        res_pre = calcular_score(a_pre, None, None, pt_bazin, graham)
        preliminares.append((res_pre["score_geral"], a))
        scores_preliminares[a["ticker"]] = res_pre
    preliminares.sort(key=lambda x: x[0], reverse=True)
    return preliminares, scores_preliminares


def preparar_resultados_tab(
    resultados: list[dict],
    chave_score_ativo: str,
    uma_classe: bool,
    busca_live: str,
    busca_tickers: str,
    filtro_vereditos: list[str],
    mapa_tk_cnpj: dict[str, str],
) -> tuple[list[dict], list[dict], int, dict[str, tuple]]:
    q_clean = str(busca_live or "").strip().upper()
    busca_exata_tk = bool(q_clean) and any(r["ticker"] == q_clean for r in resultados)
    base_tab_dedup = (
        deduplicar_por_empresa(resultados, mapa_tk_cnpj)
        if (uma_classe and not busca_exata_tk and not str(busca_tickers or "").strip())
        else resultados
    )
    resultados_tab_ord = sorted(
        base_tab_dedup,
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
    total_rk_tab_analisados = idx_rk_tab
    mapa_rk_tab_pos = {
        r["ticker"]: (r["pos_ranking"], total_rk_tab_analisados, float(r.get("score_ativo") or 0.0), str(r.get("veredito") or ""))
        for r in resultados_tab
        if r.get("_rankeado") and r.get("pos_ranking")
    }
    if filtro_vereditos:
        ver_prefixos = tuple(" ".join(v.split()[:2]) for v in filtro_vereditos)
        resultados_tab = [r for r in resultados_tab if str(r.get("veredito", "")).startswith(ver_prefixos)]
    return resultados_tab_ord, resultados_tab, total_rk_tab_analisados, mapa_rk_tab_pos


def filtrar_e_ordenar_exibicao_tab(
    resultados_base: list[dict],
    busca_tabela: str | None,
    chave_ord: str,
    reverso: bool,
    max_linhas: int,
    filtro_vereditos: list[str] | None = None,
    chave_score_ativo: str | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    lista_tab = resultados_base
    if chave_score_ativo is not None:
        res_ord = sorted(
            resultados_base,
            key=lambda x: (1 if x.get("_rankeado") else 0, _score_ordem(x, chave_score_ativo), _score_ordem(x, "score_lp"), _score_ordem(x, "score_geral")),
            reverse=True,
        )
        lista_tab = [
            {**r, "score_ativo": r[chave_score_ativo], **({"_ord_score_ativo": _score_ordem(r, chave_score_ativo)} if not r.get("_rankeado") else {})}
            for r in res_ord
        ]
    if filtro_vereditos:
        ver_pref = tuple(" ".join(v.split()[:2]) for v in filtro_vereditos)
        lista_tab = [r for r in lista_tab if str(r.get("veredito", "")).startswith(ver_pref)]
    if busca_tabela and str(busca_tabela).strip():
        termo = str(busca_tabela).strip().upper()
        lista_tab = [r for r in lista_tab if termo in r["ticker"] or termo in r["nome"].upper()]

    rk_exists = any(r.get("_rankeado") for r in lista_tab)
    if chave_ord in ("score_ativo", "score_geral", "score_lp", "score_cp") and rk_exists:
        rk_part = sort_resultados([r for r in lista_tab if r.get("_rankeado")], chave_ord, reverso)
        un_part = sort_resultados([r for r in lista_tab if not r.get("_rankeado")], chave_ord, reverso)
        resultados_ordenados = rk_part + un_part
    else:
        resultados_ordenados = sort_resultados(lista_tab, chave_ord, reverso)
    exibir = resultados_ordenados if int(max_linhas) == 0 else resultados_ordenados[:int(max_linhas)]
    return lista_tab, resultados_ordenados, exibir


def preparar_lista_ranking(
    lista_tab: list[dict],
    resultados_tab: list[dict],
    resultados_tab_ord: list[dict],
    busca_tabela: str | None,
    rank_uma_classe: bool,
    mapa_tk_cnpj: dict[str, str],
) -> tuple[list[dict], int]:
    tem_busca = bool(busca_tabela and str(busca_tabela).strip())
    lista_rank_base = [
        r for r in (lista_tab if (tem_busca and lista_tab) else resultados_tab)
        if r.get("_rankeado")
    ]
    if rank_uma_classe:
        lista_rank_base = deduplicar_por_empresa(lista_rank_base, mapa_tk_cnpj)

    base_rk_sv = resultados_tab_ord
    if tem_busca:
        termo_rk_sv = str(busca_tabela).strip().upper()
        base_rk_sv = [r for r in base_rk_sv if termo_rk_sv in r["ticker"] or termo_rk_sv in r["nome"].upper()]
    lista_rk_sv = [r for r in base_rk_sv if r.get("_rankeado")]
    if rank_uma_classe:
        lista_rk_sv = deduplicar_por_empresa(lista_rk_sv, mapa_tk_cnpj)
    return lista_rank_base, len(lista_rk_sv)


def _extrair_contexto_score(d: dict) -> dict:
    cot = float(d.get("cotacao") or 0.0)
    setor_str = str(d.get("setor_oficial") or d.get("setor_nome") or d.get("setor") or "")
    trilha = d.get("trilha") or mapear_trilha(setor_str, str(d.get("subsetor") or ""), str(d.get("segmento") or ""), ticker=str(d.get("ticker") or ""))
    tk4_sc = str(d.get("ticker") or "").strip().upper()[:4]
    eh_banco_seg = (trilha == "FINANCEIRO") or bool(d.get("eh_banco_seg", False))
    eh_utilities = (trilha == "CONCESSOES_UTILITIES")
    eh_ciclica = (trilha == "COMMODITIES_CICLICAS")
    eh_real_estate = (trilha == "REAL_ESTATE")
    eh_transmissora = bool(d.get("eh_transmissora", False))
    eh_properties_shopping = bool(d.get("eh_properties_shopping", False)) or (tk4_sc in _PROPERTIES_SHOPPINGS_RAIZ) or ("exploracao de imoveis" in _norm_txt(setor_str))
    eh_fin_asset_light = bool(d.get("eh_fin_asset_light", False)) or (tk4_sc in _FINANCEIRO_ASSET_LIGHT_RAIZ)
    eh_compounder = bool(d.get("eh_compounder", False))

    dy_12m = float(d.get("dy_12m") or 0.0)
    dpa_12m_v = float(d.get("dpa_12m") or 0.0)
    dpa_med_5a = float(d.get("dpa_med_6a") or 0.0)
    dpa_base = float(d.get("dpa_base") or (min(dpa_12m_v, dpa_med_5a * 1.25) if (dpa_12m_v > 0 and dpa_med_5a > 0) else dpa_12m_v))
    anos_hist = int(d.get("anos_hist") or 0)
    anos_divs_consec = int(d.get("anos_divs_consec") or anos_hist or 0)

    news_score = float(d.get("news_score") or 0.0)
    news_resumo = str(d.get("news_resumo") or "⚪ Neutro")
    news_tem_rj = bool(d.get("news_tem_rj", False)) or ("/ RJ" in news_resumo)
    news_tem_opa = bool(d.get("news_tem_opa", False))

    return {
        "cot": cot, "setor_str": setor_str, "trilha": trilha,
        "eh_banco_seg": eh_banco_seg, "eh_utilities": eh_utilities, "eh_ciclica": eh_ciclica,
        "eh_real_estate": eh_real_estate, "eh_transmissora": eh_transmissora,
        "eh_properties_shopping": eh_properties_shopping, "eh_fin_asset_light": eh_fin_asset_light,
        "eh_compounder": eh_compounder, "eh_holding_pura": bool(d.get("eh_holding_pura", False)),
        "pl": d.get("pl"), "pl_para_score": d.get("pl_para_score"), "pvp": d.get("pvp"),
        "lpa": d.get("lpa"), "lpa_val": d.get("lpa_val"), "vpa": d.get("vpa"),
        "roe": d.get("roe"), "roic": d.get("roic"), "marg_liq": d.get("marg_liq"),
        "marg_ebit": d.get("marg_ebit"), "marg_bruta": d.get("marg_bruta"),
        "ev_ebitda": d.get("ev_ebitda"), "liq_corr": d.get("liq_corr"),
        "div_brut_patrim": d.get("div_brut_patrim"), "div_liq_ebitda": d.get("div_liq_ebitda"),
        "div_liq_fco": d.get("div_liq_fco"), "cresc_rec_5a": d.get("cresc_rec_5a"),
        "cresc_lucro_5a": d.get("cresc_lucro_5a"), "fcf_yield": d.get("fcf_yield"),
        "dy_12m": dy_12m, "dpa_12m_v": dpa_12m_v, "dpa_med_5a": dpa_med_5a,
        "dpa_base": dpa_base, "anos_hist": anos_hist, "anos_divs_consec": anos_divs_consec,
        "pt_mult_justo": d.get("pt_mult_justo"),
        "ifr_14": d.get("ifr_14"), "mm20": d.get("mm20"), "mm50": d.get("mm50"), "mm200": d.get("mm200"),
        "mm20_incl_pos": d.get("mm20_incl_pos"),
        "dist_mm20_pct": d.get("dist_mm20_pct"), "dist_mm50_pct": d.get("dist_mm50_pct"),
        "dist_mm200_pct": d.get("dist_mm200_pct"), "dist_max_52s_pct": d.get("dist_max_52s_pct"),
        "dist_max_52s_adj_pct": d.get("dist_max_52s_adj_pct"),
        "razao_volume": d.get("razao_volume"), "ret_5d_pct": d.get("ret_5d_pct"),
        "ret_30d_pct": d.get("ret_30d_pct"),
        "var_dia_pct": d.get("var_dia_pct"), "forca_rel_ibov": d.get("forca_rel_ibov_30d"),
        "news_score": news_score, "news_resumo": news_resumo,
        "news_tem_rj": news_tem_rj, "news_tem_opa": news_tem_opa,
    }


def _calc_alavancagem_e_div_rec(s: dict) -> dict:
    eh_banco_seg = s["eh_banco_seg"]
    eh_utilities = s["eh_utilities"]
    eh_transmissora = s["eh_transmissora"]
    div_liq_ebitda = s["div_liq_ebitda"]
    div_liq_fco = s["div_liq_fco"]
    ev_ebitda = s["ev_ebitda"]
    pvp = s["pvp"]
    div_brut_patrim = s["div_brut_patrim"]
    liq_corr = s["liq_corr"]
    roe = s["roe"]

    div_liq_efetiva = div_liq_ebitda
    if eh_transmissora and div_liq_fco is not None and div_liq_fco >= 0:
        div_liq_efetiva = min(div_liq_ebitda, div_liq_fco) if div_liq_ebitda is not None else div_liq_fco
    if eh_transmissora and div_liq_efetiva is not None:
        alivio_transm = 0.6 if (div_liq_fco is not None and float(div_liq_fco) <= 4.5) else 0.0
        div_liq_efetiva = max(0.0, float(div_liq_efetiva) - alivio_transm)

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

    ebitda_distorcido = False
    if (not eh_banco_seg) and div_liq_para_trava is not None and float(div_liq_para_trava) > 4.5 and div_brut_patrim is not None:
        sem_estresse_caixa = (liq_corr is None or float(liq_corr) >= 1.0) and not (div_liq_fco is not None and float(div_liq_fco) < 0.0)
        if float(div_brut_patrim) <= 1.2 and sem_estresse_caixa:
            if float(div_liq_para_trava) > 6.0 and float(div_brut_patrim) <= 0.8:
                ebitda_distorcido = True
            div_liq_para_trava = None
    if eh_transmissora and div_liq_para_trava is not None and float(div_liq_para_trava) > 4.5 and (div_liq_fco is None or float(div_liq_fco) <= 6.5) and (div_brut_patrim is None or float(div_brut_patrim) <= 3.0):
        div_liq_para_trava = None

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

    anos_hist = s["anos_hist"]
    historico_div_ok = anos_hist >= MIN_ANOS_DIVIDENDOS
    lpa_s = s["lpa"]
    roe_s = s["roe"]
    cot_s = s["cot"]
    if (lpa_s is not None and float(lpa_s) <= 0.0) or (roe_s is not None and float(roe_s) <= 0.0):
        dy_rec = 0.0
    else:
        dy_cap_lucro = ((float(lpa_s) / cot_s) * 100.0 * 0.85) if (lpa_s is not None and float(lpa_s) > 0.0 and cot_s > 0.0) else 14.0
        if historico_div_ok and s["dpa_med_5a"] > 0 and cot_s > 0:
            dy_rec = min(s["dy_12m"], (s["dpa_base"] / cot_s) * 100.0, dy_cap_lucro)
        else:
            f_hist_curto = 0.35 if anos_hist <= 1 else 0.55
            dy_rec = f_hist_curto * min(s["dy_12m"], dy_cap_lucro, 10.0)

    return {
        "div_liq_efetiva": div_liq_efetiva,
        "div_liq_para_trava": div_liq_para_trava,
        "ebitda_distorcido": ebitda_distorcido,
        "alav_dpl_critica": alav_dpl_critica,
        "historico_div_ok": historico_div_ok,
        "dy_rec": dy_rec,
    }


def _calc_valuation_e_alertas_lp(d: dict, s: dict, al: dict, pt_bazin: float | None, graham: float | None) -> dict:
    cot = s["cot"]
    eh_banco_seg = s["eh_banco_seg"]
    eh_ciclica = s["eh_ciclica"]
    eh_real_estate = s["eh_real_estate"]
    eh_fin_asset_light = s["eh_fin_asset_light"]
    eh_compounder = s["eh_compounder"]
    lpa = s["lpa"]
    vpa = s["vpa"]
    roe = s["roe"]
    marg_liq = s["marg_liq"]
    marg_ebit = s["marg_ebit"]
    ev_ebitda = s["ev_ebitda"]
    div_brut_patrim = s["div_brut_patrim"]
    cresc_lucro_5a = s["cresc_lucro_5a"]
    fcf_yield = s["fcf_yield"]
    dy_12m = s["dy_12m"]
    dpa_12m_v = s["dpa_12m_v"]
    dpa_med_5a = s["dpa_med_5a"]
    pt_mult_justo = s["pt_mult_justo"]
    news_tem_rj = s["news_tem_rj"]
    news_tem_opa = s["news_tem_opa"]
    div_liq_efetiva = al["div_liq_efetiva"]
    ebitda_distorcido = al["ebitda_distorcido"]
    historico_div_ok = al["historico_div_ok"]

    lpa_ref_bz = s.get("lpa_val") if s.get("lpa_val") is not None else lpa
    payout_12m_chk = (dpa_12m_v / float(lpa)) if (lpa is not None and float(lpa) > 0.0) else None
    payout_med_5a = (dpa_med_5a / float(lpa)) if (dpa_med_5a > 0.0 and lpa is not None and float(lpa) > 0.0) else payout_12m_chk
    dy_rec_pct = float(al["dy_rec"])
    payout_rec = (float(s["dpa_base"]) / float(lpa_ref_bz)) if (s["dpa_base"] > 0 and lpa_ref_bz is not None and float(lpa_ref_bz) > 0.0) else 0.0
    vale_lucro_payout_extremo = bool(
        eh_ciclica
        and lpa is not None and float(lpa) > 0.0 and cot > 0.0
        and (cot / float(lpa)) > 35.0
        and (roe is not None and float(roe) < 4.0)
        and payout_12m_chk is not None and payout_12m_chk > 1.50
        and (fcf_yield is None or float(fcf_yield) < dy_12m)
    )
    # Elegibilidade estrita do Bazin pelo DY recorrente e payout recorrente (evita contaminação por BAZIN_PICO ou reinvestidoras)
    roic_sc = s.get("roic")
    bazin_baixa_renda_rec = bool(dy_rec_pct < 4.5 and payout_rec < 0.35)
    bazin_destroi_compounder = bool(
        pt_bazin is not None and float(pt_bazin) > 0.0
        and graham is not None and float(graham) > 0.0
        and pt_mult_justo is not None and float(pt_mult_justo) > 0.0
        and payout_rec < 0.50
        and (roe is not None and float(roe) >= 15.0)
        and float(pt_bazin) < 0.40 * min(float(graham), float(pt_mult_justo))
    )
    baixo_yield_reinv = (dy_rec_pct < 4.5) and (payout_rec < 0.35)
    turnaround_ou_growth_bazin = bool(
        bazin_baixa_renda_rec
        or bazin_destroi_compounder
        or (baixo_yield_reinv and dpa_12m_v > 2.0 * dpa_med_5a and dpa_med_5a > 0.0 and lpa is not None and float(lpa) > 0.0 and dpa_med_5a < 0.15 * float(lpa))
        or (baixo_yield_reinv and payout_med_5a is not None and payout_med_5a < 0.30 and cresc_lucro_5a is not None and float(cresc_lucro_5a) >= 12.0)
        or (dy_rec_pct < 4.0 and roic_sc is not None and float(roic_sc) >= 12.0 and pt_mult_justo is not None and graham is not None and pt_bazin is not None and float(pt_bazin) < 0.45 * min(float(graham), float(pt_mult_justo)))
    )
    bazin_yield_minimo_off = bool(cot > 0.0 and pt_bazin is not None and float(pt_bazin) < cot * 0.15 and dy_rec_pct < 1.5)
    bazin_no_tripe = (
        pt_bazin
        if (
            historico_div_ok
            and pt_bazin is not None
            and (roe is None or roe > 0.0)
            and not vale_lucro_payout_extremo
            and not bazin_yield_minimo_off
            and not turnaround_ou_growth_bazin
        )
        else None
    )
    motivo_bazin_excl = None
    if historico_div_ok and pt_bazin is not None and bazin_no_tripe is None:
        if vale_lucro_payout_extremo:
            motivo_bazin_excl = "payout extremo em cíclica com lucro comprimido"
        elif bazin_yield_minimo_off:
            motivo_bazin_excl = "dividend yield recorrente muito baixo (< 1,5%)"
        elif turnaround_ou_growth_bazin:
            motivo_bazin_excl = "empresa de crescimento/reinvestimento (DY recorrente baixo ou histórico 5a defasado)"

    pt_compounder = d.get("pt_compounder")
    pt_pvp_ciclico = d.get("pt_pvp_ciclico")
    pt_epv_asset_light = d.get("pt_epv_asset_light")
    rotulo_slot_graham = "Graham Adj"
    motivo_graham_excl = None
    if eh_compounder and pt_compounder is not None and float(pt_compounder) > 0:
        graham_no_tripe = float(pt_compounder)
        rotulo_slot_graham = "P/L Justo (Compounder)"
        if graham is not None:
            motivo_graham_excl = "perfil Compounder (Graham substituído por P/L Justo)"
    elif pt_epv_asset_light is not None and float(pt_epv_asset_light) > 0:
        graham_no_tripe = float(pt_epv_asset_light)
        rotulo_slot_graham = "EPV / P/L Justo (Asset-Light)"
        if graham is not None:
            motivo_graham_excl = "perfil Asset-Light de alto ROE (Graham VPA substituído por EPV/P/L)"
    elif eh_ciclica:
        graham_no_tripe = float(pt_pvp_ciclico) if (pt_pvp_ciclico is not None and float(pt_pvp_ciclico) > 0) else None
        rotulo_slot_graham = "P/VP Cíclico"
        if graham is not None:
            motivo_graham_excl = "perfil Commodities Cíclicas (Graham substituído por P/VP cíclico)"
    elif eh_fin_asset_light and roe is not None and float(roe) >= 16.0:
        graham_no_tripe = None
        motivo_graham_excl = "perfil Financeiro Asset-Light (VPA não representa ativos geradores)"
    elif roe is not None and roe < 4.0:
        graham_no_tripe = None
        motivo_graham_excl = "lucro deprimido (ROE < 4%)"
    elif s["eh_banco_seg"] and (not eh_fin_asset_light) and graham is not None and vpa is not None and float(vpa) > 0.0 and roe is not None:
        # Em bancos tradicionais, Graham puro (22,5×LPA×VPA×f) explode acima de 3x P/VP quando ROE > 25%; limita ao teto patrimonial coerente
        pvp_cap_bco = max(0.65, min(2.10, (float(roe) - 3.0) / 11.0))
        graham_no_tripe = min(float(graham), float(vpa) * pvp_cap_bco)
    elif eh_real_estate and graham is not None and vpa is not None and float(vpa) > 0.0:
        if not s["eh_properties_shopping"]:
            _teto_vpa_re = 1.25 if (fcf_yield is not None and float(fcf_yield) < 0.0) else 1.40
            graham_no_tripe = min(float(graham), max(float(vpa) * _teto_vpa_re, float(graham) * 0.72))
        elif marg_liq is not None and (float(marg_liq) > 35.0 or (marg_ebit is not None and float(marg_liq) > float(marg_ebit))):
            graham_no_tripe = min(float(graham), max(float(vpa) * 1.65, float(graham) * 0.80))
        else:
            graham_no_tripe = graham
    elif roe is not None and float(roe) < 8.0 and graham is not None and vpa is not None and float(vpa) > 0.0:
        graham_no_tripe = min(float(graham), float(vpa) * 1.15)
    else:
        graham_no_tripe = graham

    prej_conflito = bool(d.get("roe_fontes_corrigido")) and (marg_ebit is None or float(marg_ebit) > 0.0)
    prejuizo_sem_valuation = bool(
        (roe is not None and float(roe) <= 0.0)
        or ((not prej_conflito) and (not eh_banco_seg) and (
            (lpa is not None and float(lpa) <= 0.0) or (marg_liq is not None and float(marg_liq) < 0.0)
        ))
    )

    vpa_invalido = (vpa is not None and float(vpa) <= 0.0)
    if vpa_invalido or news_tem_rj or prejuizo_sem_valuation:
        bazin_no_tripe = None
        graham_no_tripe = None
        pt_mult_no_tripe = None
        pts_tripe = []
    else:
        pt_mult_no_tripe = pt_mult_justo
        pts_tripe = [float(x) for x in (bazin_no_tripe, graham_no_tripe, pt_mult_no_tripe) if x is not None and float(x) > 0]

    ms_bruta = None
    n_metodos = len(pts_tripe)
    fator_confianca = 0.65 if n_metodos == 1 else (0.85 if n_metodos == 2 else 1.0)
    dispersao_bruta = (max(pts_tripe) / min(pts_tripe)) if n_metodos >= 2 else 1.0
    dispersao = dispersao_bruta
    if n_metodos == 3:
        _p_ord_d = sorted(pts_tripe)
        _r_lo = _p_ord_d[1] / _p_ord_d[0]
        _r_hi = _p_ord_d[2] / _p_ord_d[1]
        _r_min_par = min(_r_lo, _r_hi)
        if _r_min_par <= 1.60:
            dispersao = _r_min_par
    fator_confianca = min(
        fator_confianca,
        _interp(dispersao, ((2.2, 1.0), (3.5, 0.78), (4.5, 0.66), (5.5, 0.56), (7.5, 0.45), (8.5, 0.35))),
    )
    if d.get("conf_fonte") is not None:
        fator_confianca *= float(d["conf_fonte"])

    if pts_tripe and cot > 0:
        pts_ord = sorted(pts_tripe)
        if len(pts_ord) == 3:
            _r_lo_c = pts_ord[1] / pts_ord[0]
            _r_hi_c = pts_ord[2] / pts_ord[1]
            if min(_r_lo_c, _r_hi_c) <= 1.60:
                if _r_lo_c <= _r_hi_c and (pts_ord[2] / pts_ord[1]) > 2.2:
                    pt_justo_consolidado = 0.50 * (pts_ord[0] + pts_ord[1])
                elif _r_hi_c < _r_lo_c and (pts_ord[1] / pts_ord[0]) > 2.2:
                    pt_justo_consolidado = 0.50 * (pts_ord[1] + pts_ord[2])
                else:
                    med_t = pts_ord[1]
                    pesos_h = [(1.0 / (1.0 + (abs(x - med_t) / max(med_t, 0.01)) * (2.5 if abs(x - med_t) / max(med_t, 0.01) > 1.2 else 1.0))) for x in pts_ord]
                    media_rob = sum(w * x for w, x in zip(pesos_h, pts_ord)) / sum(pesos_h)
                    pt_justo_consolidado = (0.65 * med_t) + (0.35 * media_rob)
            else:
                geom_3 = (pts_ord[0] * pts_ord[1] * pts_ord[2]) ** (1.0 / 3.0)
                pt_justo_consolidado = 0.50 * pts_ord[1] + 0.50 * geom_3
        elif len(pts_ord) == 2:
            m_lo, m_hi = pts_ord[0], pts_ord[1]
            geo_2 = math.sqrt(m_lo * m_hi)
            pt_justo_consolidado = min(geo_2, 1.35 * m_lo) if (m_hi / m_lo) > 2.0 else geo_2
        else:
            pt_justo_consolidado = pts_ord[0]
        if eh_ciclica and bazin_no_tripe and (roe is not None and float(roe) >= 14.0) and (payout_12m_chk is None or payout_12m_chk >= 0.25) and dy_rec_pct > 0.5:
            pt_justo_consolidado = min(pt_justo_consolidado, 1.5 * float(bazin_no_tripe))
        if pt_justo_consolidado > 0:
            ms_bruta_raw = ((pt_justo_consolidado - cot) / pt_justo_consolidado) * 100.0 if pt_justo_consolidado >= cot else ((pt_justo_consolidado - cot) / cot) * 100.0
        else:
            ms_bruta_raw = -100.0
        ms_bruta = max(-100.0, min(100.0, ms_bruta_raw))
        ms_consolidada = ms_bruta
        if ms_bruta > 0.0:
            escala_ms = 0.22 if eh_ciclica else 0.25
            pts_ms = (10.4 + 15.6 * (1.0 - math.exp(-(ms_bruta / 100.0) / escala_ms))) * fator_confianca
        else:
            pts_ms = max(0.0, 10.4 * max(0.0, (ms_bruta + 40.0) / 40.0)) * fator_confianca
    else:
        pt_justo_consolidado = None
        ms_consolidada = None
        pts_ms = 0.0

    cic_saud_fp = eh_ciclica and (div_liq_efetiva is None or float(div_liq_efetiva) <= 1.5) and (fcf_yield is None or float(fcf_yield) >= 0.0)
    mult_teto, mult_sobre = ((0.85, 1.15) if cic_saud_fp else (0.80, 1.10)) if eh_ciclica else (0.85, 1.15)
    if pt_justo_consolidado and pt_justo_consolidado > 0:
        preco_teto_modelo = pt_justo_consolidado * mult_teto
        preco_sobrepreco = pt_justo_consolidado * mult_sobre
    else:
        preco_teto_modelo = None
        preco_sobrepreco = None

    ebitda_inconsistente = bool(d.get("ebitda_inconsistente", False))
    alertas_graves = []
    if dy_12m > 25.0:
        alertas_graves.append(f"DY de {fmt_num(dy_12m, 1)}% é extraordinário ou dado distorcido")
    eh_caixa_liq_rec = bool(
        div_brut_patrim is not None and float(div_brut_patrim) <= 0.25
        and marg_liq is not None and float(marg_liq) <= 35.0
        and div_liq_efetiva is not None and float(div_liq_efetiva) <= 0.0
        and (fcf_yield is None or float(fcf_yield) > 0.0)
    )
    ey_nr_chk = (float(lpa) / cot * 100.0) if (lpa is not None and float(lpa) > 0.0 and cot > 0.0) else 0.0
    lucro_acima_op = bool(
        (not eh_banco_seg)
        and marg_liq is not None
        and (
            marg_liq > 60.0
            or (
                (not eh_caixa_liq_rec)
                and marg_ebit is not None
                and (
                    (marg_liq > 10.0 and marg_liq > max(marg_ebit, 0.0) * 1.40 and (marg_liq - marg_ebit) > 4.0)
                    or (marg_liq > 25.0 and marg_ebit > 0.0 and marg_liq > marg_ebit * 1.20 and (marg_liq - marg_ebit) > 5.0)
                )
            )
        )
    )
    baixa_conv_caixa = bool(
        (not eh_banco_seg)
        and (not s.get("eh_holding_pura"))
        and (not lucro_acima_op)
        and fcf_yield is not None
        and (
            float(fcf_yield) < -8.0
            or (float(fcf_yield) < 4.0 and ey_nr_chk > 25.0 and ey_nr_chk > 2.5 * max(float(fcf_yield), 0.0))
        )
    )
    if lucro_acima_op:
        alertas_graves.append("lucro acima do resultado operacional (possível ganho não recorrente)")
    elif baixa_conv_caixa:
        alertas_graves.append(f"baixa conversão do lucro em caixa livre (FCF Yield {fmt_num(float(fcf_yield), 1)}%)")
    if eh_real_estate and (not ebitda_distorcido) and (not ebitda_inconsistente) and div_liq_efetiva is not None and div_liq_efetiva > 6.0:
        alertas_graves.append(f"Dív.Líq/EBITDA de {fmt_num(div_liq_efetiva)}x muito alta")
    if (not eh_banco_seg) and (not ebitda_distorcido) and (not ebitda_inconsistente) and div_liq_efetiva is not None and ev_ebitda is not None and ev_ebitda > 0 and div_liq_efetiva > ev_ebitda + 1.0:
        alertas_graves.append(f"Dív.Líq/EBITDA ({fmt_num(div_liq_efetiva)}x) incompatível com EV/EBITDA ({fmt_num(ev_ebitda)}x)")
    if (
        lpa is not None and float(lpa) > 0.0
        and ((dpa_12m_v > float(lpa) * 1.35 and dy_12m > 6.0) or (dpa_12m_v > float(lpa) * 1.10 and dy_12m > 15.0))
        and not (eh_ciclica and dpa_med_5a > 0.0 and dpa_12m_v <= dpa_med_5a * 1.10)
    ):
        alertas_graves.append(
            f"DPA 12m (R$ {fmt_num(dpa_12m_v)}) acima do LPA (R$ {fmt_num(float(lpa))}): provento extraordinário ou dado distorcido"
        )
    if dispersao > 6.0:
        alertas_graves.append(f"métodos de preço justo divergem {fmt_num(dispersao, 1)}x entre si")

    split_susp = bool(d.get("split_suspeito"))
    if split_susp:
        _cyf_al, _cfd_al = d.get("cot_yf"), d.get("cot_fund")
        _so_salto_yf = bool(d.get("evento_serie_nao_ajustada")) and bool(
            _cyf_al and _cfd_al and float(_cfd_al) > 0 and 0.90 <= (float(_cyf_al) / float(_cfd_al)) <= 1.10
        )
        if _so_salto_yf:
            alertas_graves.append("salto >45% na série histórica do Yahoo: apenas indicadores técnicos (CP/IFR/MM) suspensos")
        else:
            alertas_graves.append("cotação divergente entre fontes (provável grupamento/desdobramento): múltiplos não confiáveis")
    if news_tem_opa:
        alertas_graves.append("possível troca de controle / OPA nas notícias recentes")
    if d.get("fonte_divergente_alerta"):
        alertas_graves.append(str(d["fonte_divergente_alerta"]))
    if (
        ms_bruta is not None
        and ms_bruta > 30.0
        and len(alertas_graves) >= 2
        and (dy_12m > 25.0 or (payout_12m_chk is not None and payout_12m_chk > 1.10))
    ):
        pts_ms = min(pts_ms, 18.5 * fator_confianca)

    return {
        "payout_12m_chk": payout_12m_chk,
        "bazin_no_tripe": bazin_no_tripe,
        "motivo_bazin_excl": motivo_bazin_excl,
        "graham_no_tripe": graham_no_tripe,
        "pt_mult_no_tripe": pt_mult_no_tripe,
        "rotulo_slot_graham": rotulo_slot_graham,
        "motivo_graham_excl": motivo_graham_excl,
        "prej_conflito": prej_conflito,
        "prejuizo_sem_valuation": prejuizo_sem_valuation,
        "vpa_invalido": vpa_invalido,
        "lucro_acima_op": lucro_acima_op,
        "baixa_conv_caixa": baixa_conv_caixa,
        "ms_bruta": ms_bruta,
        "n_metodos": n_metodos,
        "fator_confianca": fator_confianca,
        "dispersao": dispersao,
        "pt_justo_consolidado": pt_justo_consolidado,
        "ms_consolidada": ms_consolidada,
        "pts_ms": pts_ms,
        "preco_teto_modelo": preco_teto_modelo,
        "preco_sobrepreco": preco_sobrepreco,
        "ebitda_inconsistente": ebitda_inconsistente,
        "alertas_graves": alertas_graves,
        "split_susp": split_susp,
    }


def _calc_val_e_rent_lp(s: dict, al: dict, vr: dict) -> dict:
    trilha = s["trilha"]
    eh_banco_seg = s["eh_banco_seg"]
    eh_utilities = s["eh_utilities"]
    eh_ciclica = s["eh_ciclica"]
    eh_real_estate = s["eh_real_estate"]
    eh_properties_shopping = s["eh_properties_shopping"]
    eh_fin_asset_light = s["eh_fin_asset_light"]
    eh_compounder = s["eh_compounder"]
    pl_raw, pvp = s["pl"], s["pvp"]
    pl = s.get("pl_para_score") if s.get("pl_para_score") is not None else pl_raw
    roe, roic = s["roe"], s["roic"]
    marg_liq, marg_ebit, marg_bruta = s["marg_liq"], s["marg_ebit"], s["marg_bruta"]
    ev_ebitda = s["ev_ebitda"]
    cresc_rec_5a, cresc_lucro_5a = s["cresc_rec_5a"], s["cresc_lucro_5a"]
    fcf_yield = s["fcf_yield"]
    dy_12m, dpa_med_5a, anos_hist = s["dy_12m"], s["dpa_med_5a"], s["anos_hist"]
    dy_rec = al["dy_rec"]
    div_liq_efetiva = al["div_liq_efetiva"]
    ebitda_distorcido = al["ebitda_distorcido"]

    if eh_banco_seg:
        if eh_fin_asset_light:
            pts_pl_m = _concava(max(0.0, 22.0 - pl), 12.0, 9.5) if (pl and pl > 0) else 0.0
            pts_pvp_m = _concava(max(0.0, 6.5 - pvp), 4.5, 2.5) if (pvp and pvp > 0) else 0.0
        else:
            pts_pvp_m = (_concava(max(0.0, 2.4 - pvp), 1.4, 5.0) + (1.0 if pvp <= 1.0 else 0.0)) if (pvp and pvp > 0) else 0.0
            pts_pl_m = _concava(max(0.0, 16.0 - pl), 10.0, 6.0) if (pl and pl > 0) else 0.0
        pts_mult = min(12.0, pts_pvp_m + pts_pl_m)
    elif eh_ciclica:
        if (pl is None or float(pl) > 40.0) and ev_ebitda and float(ev_ebitda) > 0:
            pts_ev = _concava(max(0.0, 8.5 - ev_ebitda), 4.5, 8.0)
            pts_pvp_m = _concava(max(0.0, 2.2 - pvp), 1.3, 4.0) if (pvp and pvp > 0) else 0.0
            pts_mult = min(12.0, pts_ev + pts_pvp_m)
        else:
            pts_ev = _concava(max(0.0, 8.5 - ev_ebitda), 4.5, 6.0) if (ev_ebitda and ev_ebitda > 0) else 0.0
            pts_pl_m = _concava(max(0.0, 16.0 - pl), 10.0, 3.5) if (pl and pl > 0) else 0.0
            pts_pvp_m = _concava(max(0.0, 2.2 - pvp), 1.3, 2.5) if (pvp and pvp > 0) else 0.0
            pts_mult = min(12.0, pts_ev + pts_pl_m + pts_pvp_m)
    elif eh_properties_shopping:
        if ebitda_distorcido:
            pts_pvp_sd = _concava(max(0.0, 2.0 - pvp), 1.3, 9.0) if (pvp and pvp > 0) else 0.0
            pts_mult = min(4.5, pts_pvp_sd) if (marg_liq is not None and float(marg_liq) > 60.0) else pts_pvp_sd
        else:
            pts_ev = _concava(max(0.0, 15.0 - ev_ebitda), 7.0, 6.0) if (ev_ebitda and ev_ebitda > 0) else 0.0
            pts_pvp_m = _concava(max(0.0, 2.2 - pvp), 1.3, 6.0) if (pvp and pvp > 0) else 0.0
            pts_mult = min(12.0, pts_ev + pts_pvp_m)
    else:
        eh_al_geral = (trilha == "GERAL_VAREJO_TECH_IND") and (pvp is not None and float(pvp) >= 2.8) and (roe is not None and float(roe) >= 16.0)
        pl_teto_g = 28.0 if (eh_compounder or eh_al_geral) else 20.0
        ev_lim = 11.0 if eh_utilities else (16.0 if (eh_compounder or eh_al_geral) else 12.0)
        if eh_al_geral:
            pts_pl_m = _concava(max(0.0, pl_teto_g - pl), 13.0, 7.5) if (pl and pl > 0) else 0.0
            pts_ev = _concava(max(0.0, ev_lim - ev_ebitda), 6.0, 4.5) if (ev_ebitda and ev_ebitda > 0) else 0.0
            pts_mult = min(12.0, pts_pl_m + pts_ev)
        else:
            pts_pvp_m = (_concava(max(0.0, 2.6 - pvp), 1.4, 3.6) + (1.0 if pvp < 1.0 else 0.0)) if (pvp and pvp > 0) else 0.0
            pts_pl_m = _concava(max(0.0, pl_teto_g - pl), 13.0, 5.0) if (pl and pl > 0) else 0.0
            pts_ev = _concava(max(0.0, ev_lim - ev_ebitda), 5.5, 2.4) if (ev_ebitda and ev_ebitda > 0) else 0.0
            pts_mult = min(12.0, pts_pvp_m + pts_pl_m + pts_ev)

    if eh_ciclica and fcf_yield is not None:
        pts_div = min(7.0, _concava(max(0.0, dy_rec), 7.0, 4.2) + _concava(max(0.0, fcf_yield), 9.0, 2.8))
    elif dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        pts_div = 0.0
    else:
        pts_div = min(7.0, _concava(max(0.0, dy_rec), 7.5, 4.9) + (min(2.1, (min(anos_hist, 5) / 5.0) * 2.1) if anos_hist > 0 else 0.0))
    if trilha == "GERAL_VAREJO_TECH_IND" and roe is not None:
        peso_reinv = _interp(roe, ((14.0, 0.0), (18.0, 1.0))) * _interp(dy_12m, ((2.5, 1.0), (4.0, 0.0)))
        if peso_reinv > 0.0:
            pts_reinv = min(7.0, _concava(max(0.0, dy_rec), 5.0, 3.0) + (min(anos_hist, 5) / 5.0) * 1.5 + (3.2 if eh_compounder else 2.2))
            pts_div += peso_reinv * max(0.0, pts_reinv - pts_div)
    pts_div = min(pts_div, _interp(dy_12m, ((13.0, 7.0), (15.0, 2.8))))

    roe_ref_val = roe
    if roic is not None and not eh_banco_seg and (roe_ref_val is None or roic > roe_ref_val):
        roe_ref_val = roic
    fator_roe_val = 1.0 if (roe_ref_val is None or roe_ref_val >= 12.0) else max(0.50, roe_ref_val / 12.0)
    isenta_ciclica_vale = bool(
        eh_ciclica
        and ev_ebitda is not None and 0.0 < float(ev_ebitda) <= 5.5
        and (div_liq_efetiva is None or float(div_liq_efetiva) <= 1.5)
        and (
            (fcf_yield is not None and float(fcf_yield) > 0.0)
            or (roic is not None and float(roic) >= 8.0)
        )
    )
    if isenta_ciclica_vale:
        fator_roe_val = max(fator_roe_val, 0.90 if (roe_ref_val is not None and roe_ref_val < 8.0) else 1.0)
    pts_val_lp = min(45.0, vr["pts_ms"] + pts_mult * fator_roe_val + pts_div)

    if eh_banco_seg:
        pts_roe_lp = 0.0 if (roe is None or roe <= 0) else _concava(roe, 18.0, 18.5)
        cresc_lpa_ref = cresc_lucro_5a if cresc_lucro_5a is not None else cresc_rec_5a
        if cresc_lpa_ref is not None:
            pts_estab = max(1.0 if (pl and pl > 0) else 0.0, min(9.5, _concava(max(0.0, cresc_lpa_ref + 5.0), 18.0, 9.5)))
        elif marg_liq is not None and marg_liq > 0.0:
            pts_estab = _concava(marg_liq, 18.0, 9.5)
        else:
            pts_estab = 6.0 if (pl and pl > 0 and roe and roe >= 10.0) else (3.0 if (pl and pl > 0) else 0.0)
        pts_rent_lp = min(28.0, pts_roe_lp + pts_estab)
    elif eh_utilities:
        pts_roic_lp = _concava(roic, 13.0, 11.0) if (roic and roic > 0) else (_concava(roe, 16.0, 11.0) if (roe and roe > 0) else 0.0)
        pts_roe_lp = _concava(roe, 16.0, 9.5) if (roe and roe > 0) else 0.0
        pts_me_lp = _concava(marg_ebit, 26.0, 7.5) if (marg_ebit and marg_ebit > 0) else (_concava(marg_liq, 18.0, 7.5) if (marg_liq and marg_liq > 0) else 0.0)
        pts_rent_lp = min(28.0, pts_roic_lp + pts_roe_lp + pts_me_lp)
    elif eh_ciclica:
        pts_roic_lp = _concava(roic, 18.0, 10.0) if (roic and roic > 0) else (_concava(roe, 20.0, 10.0) if (roe and roe > 0) else 0.0)
        pts_meb_lp = _concava(marg_ebit, 26.0, 7.0) if (marg_ebit and marg_ebit > 0) else (_concava(marg_liq, 18.0, 7.0) if (marg_liq and marg_liq > 0) else 0.0)
        roe_ciclo = roe
        if roic is not None and float(roic) > 0.0:
            roe_ciclo = max(float(roe or 0.0), min(float(roic) * 0.90, 15.0))
        pts_roe_lp = _concava(roe_ciclo, 18.0, 11.0) if (roe_ciclo and roe_ciclo > 0) else 0.0
        pts_rent_lp = min(28.0, pts_roic_lp + pts_meb_lp + pts_roe_lp)
    elif eh_real_estate:
        roe_re_ref = roe
        if (
            eh_properties_shopping
            and roe is not None and float(roe) > 0.0
            and roic is not None and float(roic) > 0.0
            and marg_liq is not None and float(marg_liq) > 35.0
            and (float(roe) - float(roic)) > 10.0
        ):
            roe_re_ref = min(float(roe), float(roic) * 1.45)
        pts_roe_lp = _concava(roe_re_ref, 18.0, 13.0) if (roe_re_ref and roe_re_ref > 0) else 0.0
        mb_ref = marg_bruta if marg_bruta is not None else marg_ebit
        pts_mb_lp = _concava(mb_ref, 36.0, 7.5) if (mb_ref and mb_ref > 0) else 0.0
        if roic is not None and roic > 0:
            pts_roic_re = _concava(roic, 12.0, 7.5)
        elif marg_liq is not None and marg_liq > 0:
            pts_roic_re = _concava(min(marg_liq, 25.0), 18.0, 7.5)
        else:
            pts_roic_re = 0.0
        pts_rent_lp = min(28.0, pts_roe_lp + pts_mb_lp + pts_roic_re)
    else:
        pts_roe_lp = _concava(roe, 20.0, 11.5) if (roe and roe > 0) else 0.0
        pts_roic_lp = _concava(roic, 17.0, 9.5) if (roic and roic > 0) else (_concava(roe, 20.0, 9.5) if (roe and roe > 0) else 0.0)
        if (marg_ebit is not None and float(marg_ebit) <= 0.0) or (roe is not None and float(roe) <= 0.0):
            ml_score_ref = 0.0
        elif marg_liq is not None and float(marg_liq) > 0.0:
            ml_v = float(marg_liq)
            if (not eh_real_estate) and marg_ebit is not None and float(marg_ebit) > 0.0 and ml_v > max(50.0, 1.35 * float(marg_ebit)):
                ml_score_ref = min(ml_v, float(marg_ebit) * 0.75)
            else:
                ml_score_ref = min(ml_v, 60.0) if (ml_v <= 100.0 or eh_real_estate) else 0.0
        else:
            ml_score_ref = 0.0
        pts_ml_lp = _concava(ml_score_ref, 15.0, 7.0) if ml_score_ref > 0.0 else 0.0
        pts_rent_lp = min(28.0, pts_roe_lp + pts_roic_lp + pts_ml_lp)
    if (not eh_banco_seg) and ((marg_ebit is not None and float(marg_ebit) <= 0.0) or (roe is not None and float(roe) <= 0.0)):
        pts_rent_lp = min(pts_rent_lp, 6.0)
    elif (not eh_banco_seg) and marg_liq is not None and float(marg_liq) > 60.0:
        pts_rent_lp = min(pts_rent_lp, 18.0 if float(marg_liq) <= 100.0 else 13.0)

    return {
        "pts_mult": pts_mult,
        "pts_div": pts_div,
        "fator_roe_val": fator_roe_val,
        "isenta_ciclica_vale": isenta_ciclica_vale,
        "pts_val_lp": pts_val_lp,
        "pts_rent_lp": pts_rent_lp,
    }


def _calc_saude_e_trava_lp(s: dict, al: dict, vr: dict, val_r: dict) -> dict:
    trilha = s["trilha"]
    eh_banco_seg = s["eh_banco_seg"]
    eh_utilities = s["eh_utilities"]
    eh_ciclica = s["eh_ciclica"]
    eh_real_estate = s["eh_real_estate"]
    eh_transmissora = s["eh_transmissora"]
    eh_properties_shopping = s["eh_properties_shopping"]
    lpa, vpa, roe, roic = s["lpa"], s["vpa"], s["roe"], s["roic"]
    marg_liq = s["marg_liq"]
    marg_ebit = s["marg_ebit"]
    liq_corr = s["liq_corr"]
    div_brut_patrim = s["div_brut_patrim"]
    div_liq_fco = s["div_liq_fco"]
    cresc_rec_5a, cresc_lucro_5a = s["cresc_rec_5a"], s["cresc_lucro_5a"]
    fcf_yield = s["fcf_yield"]
    dy_12m, dpa_12m_v, anos_divs_consec = s["dy_12m"], s["dpa_12m_v"], s["anos_divs_consec"]
    news_tem_rj = s["news_tem_rj"]

    div_liq_efetiva = al["div_liq_efetiva"]
    div_liq_para_trava = al["div_liq_para_trava"]
    ebitda_distorcido = al["ebitda_distorcido"]
    alav_dpl_critica = al["alav_dpl_critica"]

    prej_conflito = vr["prej_conflito"]
    ebitda_inconsistente = vr["ebitda_inconsistente"]
    dispersao = vr["dispersao"]
    split_susp = vr["split_susp"]
    alertas_graves = vr["alertas_graves"]

    if eh_banco_seg:
        pts_prov = _concava(float(anos_divs_consec), 6.5, 9.0) if anos_divs_consec > 0 else 0.0
        cresc_b = cresc_lucro_5a if cresc_lucro_5a is not None else (min(float(cresc_rec_5a), 25.0) if cresc_rec_5a is not None else None)
        _teto_cresc_b = 9.0 if cresc_lucro_5a is not None else 6.0
        pts_cresc = min(_teto_cresc_b, _concava(max(0.0, cresc_b + 5.0), 16.0, 9.0)) if cresc_b is not None else 3.5
        if lpa is None:
            pts_solv = 4.5
        elif lpa <= 0.0 or (roe is not None and roe <= 0.0):
            pts_solv = 0.0
        elif dpa_12m_v <= 0.0:
            pts_solv = 3.5
        else:
            payout_b = dpa_12m_v / float(lpa)
            if 0.20 <= payout_b <= 0.90:
                pts_solv = 9.0
            elif payout_b < 0.20:
                pts_solv = 6.3
            elif payout_b <= 1.10:
                pts_solv = 4.5
            else:
                pts_solv = 1.8
        f_roe_b = max(0.40, min(1.0, float(roe) / 21.0)) if roe is not None else 0.70
        pts_saude_lp = min(27.0, ((pts_prov * 0.70 + pts_solv * 0.85) * f_roe_b) + pts_cresc)
    elif eh_utilities:
        dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if eh_transmissora and dl_s is not None and dl_s > 4.5 and (div_brut_patrim is None or float(div_brut_patrim) <= 2.5):
            dl_s = None
        if dl_s is not None:
            pts_divida = _interp(dl_s, ((1.0, 10.5), (1.8, 9.2), (2.8, 6.8), (3.5, 4.8), (4.5, 1.5), (5.5, 0.0)))
        elif eh_transmissora and div_brut_patrim is not None:
            pts_divida = 8.5 if float(div_brut_patrim) <= 1.5 else (6.5 if float(div_brut_patrim) <= 2.5 else max(0.0, 4.5 - (float(div_brut_patrim) - 2.5) * 2.2))
        elif div_brut_patrim is not None:
            pts_divida = 6.5 if div_brut_patrim <= 1.2 else (4.2 if div_brut_patrim <= 3.0 else max(0.0, 4.2 - (div_brut_patrim - 3.0) * 2.0))
        else:
            pts_divida = 5.0
        pts_liq = _concava(max(0.0, liq_corr - 0.5), 1.0, 3.5) if liq_corr is not None else 1.7
        pts_marg_estab = 0.0
        if marg_ebit is not None and marg_ebit > 0.0:
            pts_marg_estab = _concava(marg_ebit, 24.0, 5.0)
        elif roic is not None and roic >= 9.0:
            pts_marg_estab = 3.8
        pts_cresc_u = _concava(max(0.0, cresc_rec_5a + 5.0), 18.0, 3.5) if cresc_rec_5a is not None else 1.7
        if fcf_yield is not None:
            pts_fcf_u = _interp(float(fcf_yield), ((-2.0, 0.0), (0.0, 1.2), (3.0, 2.8), (6.0, 4.5)))
        elif div_liq_fco is not None and float(div_liq_fco) > 0.0:
            pts_fcf_u = 3.2 if float(div_liq_fco) <= 3.0 else max(0.0, 3.2 - (float(div_liq_fco) - 3.0) * 0.8)
        else:
            pts_fcf_u = 2.0
        pts_saude_lp = min(27.0, pts_divida + pts_liq + pts_marg_estab + pts_cresc_u + pts_fcf_u)
        if fcf_yield is not None and float(fcf_yield) < -2.0:
            pts_saude_lp = max(0.0, min(17.0, pts_saude_lp - 4.0))
        if eh_transmissora and ((div_liq_fco is not None and float(div_liq_fco) > 6.5) or (fcf_yield is not None and float(fcf_yield) < -2.0)):
            pts_saude_lp = min(pts_saude_lp, 16.5)
        if dl_s is None and not eh_transmissora:
            pts_saude_lp = min(pts_saude_lp, 19.5)
    elif eh_ciclica:
        dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if dl_s is not None:
            pts_divida = 14.4 if dl_s <= 0.8 else (14.4 - ((dl_s - 0.8) / 1.7) * 5.4 if dl_s <= 2.5 else max(0.0, 9.0 - ((dl_s - 2.5) / 1.5) * 9.0))
        elif div_brut_patrim is not None:
            pts_divida = 7.6 if div_brut_patrim <= 0.6 else max(0.0, 7.6 - ((div_brut_patrim - 0.6) / 2.4) * 7.6)
        else:
            pts_divida = 5.4
        if fcf_yield is not None:
            pts_fcf_c = max(0.0, min(9.0, 2.0 + _concava(max(0.0, fcf_yield), 8.5, 7.0)))
        elif roic is not None and roic > 0:
            pts_fcf_c = min(4.5, _concava(roic, 16.0, 3.6) + (0.9 if dy_12m >= 5.0 else 0.0))
        else:
            pts_fcf_c = 2.7
        pts_liq = _concava(max(0.0, liq_corr - 0.4), 0.9, 3.6) if liq_corr is not None else 1.8
        pts_saude_lp = min(27.0, pts_divida + pts_fcf_c + pts_liq)
        if dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)
    elif eh_real_estate:
        dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if eh_properties_shopping:
            if dl_s is not None:
                pts_div_re = _interp(dl_s, ((1.0, 10.5), (2.0, 7.6), (3.5, 5.2), (4.5, 2.0), (5.5, 0.0)))
            elif div_brut_patrim is not None:
                pts_div_re = 7.0 if div_brut_patrim <= 0.8 else max(0.0, 7.0 - (div_brut_patrim - 0.8) * 3.5)
            else:
                pts_div_re = 5.5
        else:
            if div_brut_patrim is not None:
                pts_div_re = _interp(div_brut_patrim, ((0.2, 10.5), (0.6, 8.2), (1.2, 5.5), (2.0, 2.0), (2.8, 0.0)))
            else:
                pts_div_re = 5.2
            if dl_s is not None and dl_s > 2.0:
                pts_div_re = max(0.0, pts_div_re - min(5.5, (dl_s - 2.0) * 1.5))
        pts_liq_re = _concava(max(0.0, liq_corr - 0.6), 1.4, 5.5) if liq_corr is not None else 2.7
        pts_giro_re = _concava(max(0.0, cresc_rec_5a + 5.0), 19.0, 5.0) if cresc_rec_5a is not None else 2.4
        pts_fcf_re = 0.0
        if fcf_yield is not None:
            if float(fcf_yield) >= 6.0:
                pts_fcf_re = 6.0
            elif float(fcf_yield) >= 0.0:
                pts_fcf_re = 2.0 + (float(fcf_yield) / 6.0) * 4.0
            elif float(fcf_yield) >= -8.0:
                pts_fcf_re = max(0.0, 2.0 + (float(fcf_yield) / 8.0) * 2.0)
        elif div_liq_fco is not None and float(div_liq_fco) > 0.0:
            pts_fcf_re = 4.0 if float(div_liq_fco) <= 3.0 else max(0.0, 4.0 - (float(div_liq_fco) - 3.0) * 0.8)
        else:
            pts_fcf_re = 1.8
        pts_saude_lp = min(27.0, pts_div_re + pts_liq_re + pts_giro_re + pts_fcf_re)
        if fcf_yield is not None and float(fcf_yield) < -10.0:
            teto_fcf_re = 12.0 if (dl_s is not None and float(dl_s) > 2.5) else 16.0
            pts_saude_lp = min(pts_saude_lp, teto_fcf_re)
        elif (not eh_properties_shopping) and ((fcf_yield is not None and float(fcf_yield) < -5.0) or (div_liq_fco is not None and float(div_liq_fco) > 5.0)):
            pts_saude_lp = min(pts_saude_lp, 18.0)
        if dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)
    else:
        dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if dl_s is not None:
            pts_divida = 10.8 if dl_s <= 0.8 else (10.8 - ((dl_s - 0.8) / 2.2) * 6.3 if dl_s <= 3.0 else max(0.0, 4.5 - ((dl_s - 3.0) / 1.5) * 4.5))
        elif div_brut_patrim is not None:
            pts_divida = 6.5 if div_brut_patrim <= 0.4 else max(0.0, 6.5 - ((div_brut_patrim - 0.4) / 2.6) * 6.5)
        else:
            pts_divida = 4.5
        pts_liq = _concava(max(0.0, liq_corr - 0.6), 1.1, 7.2) if liq_corr is not None else 3.6
        pts_cresc = _concava(max(0.0, cresc_rec_5a + 5.0), 18.0, 9.0) if cresc_rec_5a is not None else 3.6
        pts_saude_lp = min(27.0, pts_divida + pts_liq + pts_cresc)
        if dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)

    pts_news_lp = 0.0
    score_lp_bruto = val_r["pts_val_lp"] + val_r["pts_rent_lp"] + pts_saude_lp

    armadilha_motivos = []
    if (not eh_banco_seg) and (not prej_conflito) and ((marg_liq is not None and marg_liq < 0) or (lpa is not None and lpa <= 0)):
        armadilha_motivos.append("prejuízo operacional (Margem Líq. / LPA ≤ 0)")
    if vpa is not None and float(vpa) <= 0:
        armadilha_motivos.append("patrimônio líquido negativo (VPA ≤ 0)")
    if roe is not None and roe <= 0:
        armadilha_motivos.append(f"destruição de capital (ROE {fmt_num(roe, 1)}%)")
    eh_ifrs16_saudavel = bool(
        trilha == "GERAL_VAREJO_TECH_IND"
        and div_liq_para_trava is not None
        and 4.5 < div_liq_para_trava <= 7.0
        and roe is not None and float(roe) >= 10.0
        and (marg_liq is None or float(marg_liq) >= 4.0)
        and (liq_corr is None or float(liq_corr) >= 1.0)
        and div_brut_patrim is not None and float(div_brut_patrim) <= 2.2
    )
    alav_transmissora_critica = bool(
        eh_transmissora
        and (
            (div_liq_fco is not None and float(div_liq_fco) > 6.5)
            or (div_brut_patrim is not None and float(div_brut_patrim) > 3.0)
        )
    )
    lim_alav_util = 5.5 if (eh_utilities and roe is not None and float(roe) >= 10.0 and (liq_corr is None or float(liq_corr) >= 0.85)) else 4.5
    alav_ebitda_critica = bool(
        (not eh_transmissora)
        and (not ebitda_distorcido)
        and (not ebitda_inconsistente)
        and div_liq_para_trava is not None
        and div_liq_para_trava > lim_alav_util
        and trilha in ("CONCESSOES_UTILITIES", "GERAL_VAREJO_TECH_IND", "COMMODITIES_CICLICAS")
        and not eh_ifrs16_saudavel
    )
    if alav_transmissora_critica:
        armadilha_motivos.append("alavancagem elevada em transmissora (Dív.Líq/FCO > 6,5x ou Dív/PL > 3,0x)")
    if alav_ebitda_critica:
        armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x > {fmt_num(lim_alav_util, 1)}x)")
    if eh_real_estate and (not ebitda_distorcido) and (not ebitda_inconsistente) and div_liq_para_trava is not None and ((div_liq_para_trava > 6.5 and (roe is None or roe < 8.0)) or div_liq_para_trava > 15.0):
        armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x)")
    if alav_dpl_critica:
        armadilha_motivos.append(f"alavancagem perigosa (Dív/PL {fmt_num(div_brut_patrim)}x > 3,0x)")
    if news_tem_rj:
        armadilha_motivos.append("risco de falência / recuperação judicial")

    eh_value_trap = len(armadilha_motivos) > 0
    lp_soma_raw = score_lp_bruto
    fator_alerta = 1.0 if not alertas_graves else (0.92 if len(alertas_graves) == 1 else 0.85)
    dist_52s_adj = s.get("dist_max_52s_adj_pct")
    dist_52s_ref = float(dist_52s_adj) if dist_52s_adj is not None else s["dist_max_52s_pct"]
    fator_queda = 1.0
    if (not eh_value_trap) and (not split_susp) and dist_52s_ref is not None:
        fator_queda = _interp(dist_52s_ref, ((-65.0, 0.85), (-55.0, 0.92), (-50.0, 0.92), (-40.0, 1.0)))

    score_lp_pos_fat = score_lp_bruto * fator_alerta * fator_queda
    teto_lp_instavel = None
    if dispersao > 4.5 and score_lp_pos_fat > 80.0:
        teto_lp_instavel = _interp(dispersao, ((4.5, score_lp_pos_fat), (5.5, 80.0)))
    if split_susp:
        teto_lp_instavel = 45.0 if teto_lp_instavel is None else min(teto_lp_instavel, 45.0)
    if len(alertas_graves) >= 2:
        teto_lp_instavel = 70.0 if teto_lp_instavel is None else min(teto_lp_instavel, 70.0)
    if (not eh_banco_seg) and (not eh_properties_shopping) and roic is not None and float(roic) <= 0.0:
        teto_lp_instavel = 68.0 if teto_lp_instavel is None else min(teto_lp_instavel, 68.0)
    ms_cons_lp = vr.get("ms_consolidada")
    if roe is not None and 0.0 <= float(roe) < 3.0 and ms_cons_lp is not None and float(ms_cons_lp) < 0.0:
        teto_lp_instavel = 48.0 if teto_lp_instavel is None else min(teto_lp_instavel, 48.0)
    elif roe is not None and 0.0 < float(roe) < 5.0 and not val_r["isenta_ciclica_vale"]:
        teto_roe_bx = 54.0 if float(roe) < 3.0 else 59.0
        teto_lp_instavel = teto_roe_bx if teto_lp_instavel is None else min(teto_lp_instavel, teto_roe_bx)
    if ms_cons_lp is not None and float(ms_cons_lp) < -20.0:
        teto_ms_neg = _interp(float(ms_cons_lp), ((-80.0, 44.0), (-50.0, 50.0), (-20.0, 62.0)))
        teto_lp_instavel = teto_ms_neg if teto_lp_instavel is None else min(teto_lp_instavel, teto_ms_neg)
    if teto_lp_instavel is not None and score_lp_pos_fat > teto_lp_instavel - 8.0:
        score_lp_pos_fat = _teto_suave(score_lp_pos_fat, teto_lp_instavel, faixa=8.0, topo_in=100.0)
    lp_pos_teto = min(score_lp_pos_fat, 50.0) if eh_value_trap else min(100.0, score_lp_pos_fat)
    score_lp = round(lp_pos_teto, 1)

    return {
        "pts_saude_lp": pts_saude_lp,
        "pts_news_lp": pts_news_lp,
        "armadilha_motivos": armadilha_motivos,
        "alav_ebitda_critica": alav_ebitda_critica,
        "eh_value_trap": eh_value_trap,
        "lp_soma_raw": lp_soma_raw,
        "teto_lp_instavel": teto_lp_instavel,
        "lp_pos_teto": lp_pos_teto,
        "fator_alerta": fator_alerta,
        "fator_queda": fator_queda,
        "score_lp": score_lp,
    }


def _calc_cp_tecnico(d: dict, s: dict) -> dict:
    cot = s["cot"]
    mm20, mm50, mm200 = s["mm20"], s["mm50"], s["mm200"]
    mm20_incl_pos = s["mm20_incl_pos"]
    dist_mm20_pct, dist_mm50_pct, dist_mm200_pct = s["dist_mm20_pct"], s["dist_mm50_pct"], s["dist_mm200_pct"]
    ifr_14 = s["ifr_14"]
    razao_volume = s["razao_volume"]
    ret_5d_pct, var_dia_pct = s["ret_5d_pct"], s["var_dia_pct"]
    forca_rel_ibov = s["forca_rel_ibov"]
    news_score = s["news_score"]

    if mm20 is None and mm50 is None and mm200 is None:
        pts_medias = 0.0
    else:
        if dist_mm200_pct is None:
            pts_mm200 = 3.3
        else:
            pts_mm200 = _interp(dist_mm200_pct, ((-12.0, 0.0), (-8.0, 3.2), (-3.0, 6.2), (1.0, 10.0), (15.0, 10.0), (30.0, 2.5)))

        d50_calc = dist_mm50_pct if dist_mm50_pct is not None else (((cot / mm50) - 1.0) * 100.0 if (mm50 is not None and mm50 > 0 and cot > 0) else None)
        if d50_calc is None:
            pts_mm50_al = 3.7
        else:
            pts_mm50_al = _interp(d50_calc, ((-6.0, 1.8), (-2.0, 7.5), (8.0, 7.5), (19.25, 1.8)))

        if dist_mm20_pct is None:
            pts_mm20_tac = 3.7
        else:
            pts_mm20_tac = _interp(dist_mm20_pct, ((-5.5, 0.0), (-4.5, 3.75), (-3.0, 3.75), (-2.0, 7.5), (3.5, 7.5), (4.5, 3.75), (6.0, 3.75), (7.0, 0.0)))
            if mm20_incl_pos is False:
                pts_mm20_tac = min(3.75, pts_mm20_tac)

        pts_estrut = 0.0
        if mm20 is not None and mm50 is not None and mm200 is not None and mm20 > 0 and mm50 > 0 and mm200 > 0:
            if mm20 > mm50 and mm50 > mm200:
                pts_estrut = 5.0
            elif mm20 > mm50:
                pts_estrut = 2.5

        pts_medias = min(30.0, pts_mm200 + pts_mm50_al + pts_mm20_tac + pts_estrut)
        # Sem MM20 inclinada positivamente E preço acima da MM50, Médias+Estrutura não ultrapassa 21.5/30
        acima_mm50_ok = (d50_calc is not None and d50_calc > 0.0)
        if (not mm20_incl_pos) and (not acima_mm50_ok):
            pts_medias = min(pts_medias, 19.5)
        elif (not mm20_incl_pos) or (not acima_mm50_ok):
            pts_medias = min(pts_medias, 21.5)

    rompimento_mm20_forte = bool(
        mm20 is not None and mm20 > 0 and cot > mm20 and mm20_incl_pos
        and razao_volume is not None and float(razao_volume) >= 1.5
        and ret_5d_pct is not None and float(ret_5d_pct) >= 3.0
    )
    dist_200_v = float(dist_mm200_pct) if dist_mm200_pct is not None else (((cot / mm200) - 1.0) * 100.0 if (mm200 and mm200 > 0 and cot > 0) else 0.0)
    dist_50_v = float(dist_mm50_pct) if dist_mm50_pct is not None else (((cot / mm50) - 1.0) * 100.0 if (mm50 and mm50 > 0 and cot > 0) else 0.0)
    ret5_val = float(ret_5d_pct) if ret_5d_pct is not None else 0.0

    abaixo_mm200_severo = bool(mm200 and mm200 > 0 and dist_200_v <= -10.0)
    abaixo_mm50_severo = bool(mm50 and mm50 > 0 and dist_50_v <= -10.0 and not mm20_incl_pos and ret5_val < 0.0)
    queda_5d_severa = bool(ret_5d_pct is not None and ret5_val <= -7.0)
    em_reversao_alta = bool((dist_200_v >= -2.5 and mm20_incl_pos and ret5_val > 0.0) or (dist_200_v >= 0.0 and mm20_incl_pos and ret5_val >= 0.0))

    trava_tendencia_cp = bool(
        (not em_reversao_alta)
        and (abaixo_mm200_severo or abaixo_mm50_severo or queda_5d_severa)
    )
    trava_ifr_mm200 = False
    teto_ifr_aplicado = 25.0
    if ifr_14 is not None:
        # Curva unimodal contínua com pico único em IFR = 48.5 (evita saturação em platô 25/25)
        ifr_v = float(ifr_14)
        if 45.0 <= ifr_v <= 52.0:
            pts_ifr_base = 25.0 - abs(ifr_v - 48.5) * 0.4
        elif 35.0 <= ifr_v < 45.0:
            pts_ifr_base = 17.0 + (ifr_v - 35.0) * 0.66
        elif 52.0 < ifr_v <= 65.0:
            pts_ifr_base = 23.6 - (ifr_v - 52.0) * 0.65
        elif ifr_v > 65.0:
            pts_ifr_base = max(0.0, 15.15 - (ifr_v - 65.0) * 1.1)
        else:
            pts_ifr_base = max(4.0, 17.0 - (35.0 - ifr_v) * 0.6)
        pts_ifr = pts_ifr_base
        if (not mm20_incl_pos) and (mm50 is not None and mm50 > 0 and cot > 0 and cot < mm50) and pts_ifr > 22.5:
            pts_ifr = 22.5
        if mm200 is not None and mm200 > 0 and cot > 0 and dist_200_v < -7.5 and not em_reversao_alta:
            ratio_m200 = cot / mm200
            if mm50 is not None and mm50 > 0 and cot < mm50 and dist_50_v < -7.5:
                ratio_m200 = min(ratio_m200, (cot / mm50) + 0.04)
            teto_ifr_raw = 11.5 if ratio_m200 <= 0.85 else (11.5 + ((ratio_m200 - 0.85) / 0.12) * 13.5)
            if rompimento_mm20_forte:
                alivio_romp = 15.0 if dist_200_v < -10.0 else 19.0
                teto_ifr_raw = max(teto_ifr_raw, alivio_romp)
            if pts_ifr > teto_ifr_raw:
                pts_ifr = teto_ifr_raw
                teto_ifr_aplicado = min(teto_ifr_aplicado, teto_ifr_raw)
            if ratio_m200 < 0.90 and not rompimento_mm20_forte:
                trava_ifr_mm200 = True
        if ret_5d_pct is not None and -5.0 <= ret5_val < -3.0 and mm20 is not None and mm20 > 0 and cot > 0 and cot < mm20:
            pts_ifr *= 0.85
    else:
        pts_ifr = 0.0

    tits_news_txt = " ".join(_norm_txt(str(nt.get("titulo") or "")) for nt in (d.get("noticias_itens") or [])[:10])
    tem_follow_on_news = bool(re.search(r"follow-on|oferta (?:publica|subsequente)|block trade", tits_news_txt))

    trava_vol_dist = False
    intensidade_dist = 0.0
    if razao_volume is not None and ret_5d_pct is not None and ifr_14 is not None:
        f_vol_conf = _interp(float(razao_volume), ((0.95, 0.0), (1.15, 1.0)))
        sinais = [0.0]
        sinais.append(_interp(razao_volume, ((1.1, 0.0), (1.3, 1.0))) * _interp(-ret_5d_pct, ((1.0, 0.0), (3.0, 1.0))))
        if mm20 is not None and mm20 > 0 and cot > 0 and f_vol_conf > 0.0:
            abaixo_mm20 = (1.0 - cot / mm20) * 100.0
            if var_dia_pct is not None:
                sinais.append(f_vol_conf * _interp(-var_dia_pct, ((1.5, 0.0), (2.5, 1.0))) * _interp(abaixo_mm20, ((0.0, 0.0), (1.0, 1.0))))
            sinais.append(f_vol_conf * _interp(abaixo_mm20, ((2.0, 0.0), (4.0, 1.0))) * _interp(-news_score, ((0.0, 0.0), (1.0, 1.0))))
        intensidade_dist = max(sinais)
        trava_vol_dist = intensidade_dist >= 0.5

        vol_r = float(razao_volume)
        ret5_v = float(ret_5d_pct)
        if ret5_v > 0.0 and vol_r >= 1.10:
            base_v = 7.5 + 7.5 * math.tanh((vol_r - 1.0) * 1.5)
            f_ret_p = _interp(ret5_v, ((0.0, 0.72), (1.0, 1.0)))
            pts_vol = 7.5 + (base_v - 7.5) * f_ret_p
        elif ret5_v >= 0.0:
            pts_vol = _interp(vol_r, ((0.33, 3.5), (1.0, 6.5), (1.5, 7.5)))
        elif vol_r >= 1.0:
            pts_vol = max(2.0, min(6.0, 6.0 - max(0.0, vol_r - 1.0) * 4.0 - max(0.0, -ret5_v - 1.0) * 0.4))
        else:
            pts_vol = max(3.5, min(6.8, 6.8 - max(0.0, -ret5_v - 1.5) * 0.45))

        if vol_r >= 2.0 and tem_follow_on_news:
            pts_vol = min(pts_vol, 7.5)
        pts_vol = pts_vol * (1.0 - intensidade_dist) + 3.0 * intensidade_dist
    else:
        pts_vol = 0.0
    if intensidade_dist > 0.0 and pts_ifr > 12.0:
        pts_ifr = 12.0 + (pts_ifr - 12.0) * (1.0 - 0.35 * intensidade_dist)

    if forca_rel_ibov is not None:
        rs_v = float(forca_rel_ibov)
        rs_comp = (0.60 * rs_v + 0.40 * float(ret_5d_pct)) if ret_5d_pct is not None else rs_v
        if rs_comp <= -10.0:
            pts_ibov = 1.5
        elif rs_comp < 0.0:
            pts_ibov = 1.5 + ((rs_comp + 10.0) / 10.0) * 6.0
        elif rs_comp <= 8.0:
            pts_ibov = 7.5 + (rs_comp / 8.0) * 7.5
        elif rs_comp <= 18.0:
            pts_ibov = 15.0
        else:
            pts_ibov = max(10.5, 15.0 - (rs_comp - 18.0) * 0.45)
        if ret_5d_pct is not None:
            if float(ret_5d_pct) <= -5.0:
                pts_ibov = min(pts_ibov, 4.5)
            elif float(ret_5d_pct) <= -3.0:
                pts_ibov = min(pts_ibov, 9.0)
    else:
        pts_ibov = 0.0

    trava_momento_cp = False
    if (not em_reversao_alta) and dist_200_v < -7.5:
        teto_200_med = 20.0 if rompimento_mm20_forte else 16.0
        teto_200_ifr = 17.0 if (rompimento_mm20_forte and dist_200_v >= -11.0) else 13.0
        if pts_medias > teto_200_med:
            pts_medias = teto_200_med
            trava_momento_cp = True
        if pts_ifr > teto_200_ifr:
            pts_ifr = teto_200_ifr
            teto_ifr_aplicado = min(teto_ifr_aplicado, teto_200_ifr)
            trava_momento_cp = True
    elif (not em_reversao_alta) and ((dist_50_v < -10.0 and ret5_val < 0.0) or ret5_val <= -4.5):
        teto_m_ifr = 21.0 if rompimento_mm20_forte else 19.0
        if pts_ifr > teto_m_ifr:
            pts_ifr = teto_m_ifr
            teto_ifr_aplicado = min(teto_ifr_aplicado, teto_m_ifr)
            trava_momento_cp = True

    trava_ifr_mm200 = bool(
        trava_ifr_mm200
        or ((teto_ifr_aplicado < 25.0) and (abaixo_mm200_severo or queda_5d_severa))
    )

    return {
        "pts_medias": pts_medias,
        "pts_ifr": pts_ifr,
        "pts_vol": pts_vol,
        "pts_ibov": pts_ibov,
        "trava_ifr_mm200": trava_ifr_mm200,
        "trava_tendencia_cp": trava_tendencia_cp,
        "teto_ifr_aplicado": teto_ifr_aplicado,
        "trava_vol_dist": trava_vol_dist,
        "trava_momento_cp": trava_momento_cp,
    }


def _calc_cp_final_e_ajustes(d: dict, s: dict, vr: dict, lp_r: dict, cp_t: dict) -> dict:
    cot = s["cot"]
    trilha = s["trilha"]
    eh_banco_seg = s["eh_banco_seg"]
    pl, pvp, lpa, vpa, roe = s["pl"], s["pvp"], s["lpa"], s["vpa"], s["roe"]
    marg_liq = s["marg_liq"]
    div_liq_ebitda, div_brut_patrim, liq_corr = s["div_liq_ebitda"], s["div_brut_patrim"], s["liq_corr"]
    ifr_14, mm200, razao_volume = s["ifr_14"], s["mm200"], s["razao_volume"]
    ret_5d_pct, dist_max_52s_pct = s["ret_5d_pct"], s["dist_max_52s_pct"]
    news_score = s["news_score"]

    eh_value_trap = lp_r["eh_value_trap"]
    score_lp = lp_r["score_lp"]
    pt_justo_consolidado = vr["pt_justo_consolidado"]
    preco_sobrepreco = vr["preco_sobrepreco"]
    prejuizo_sem_valuation = vr["prejuizo_sem_valuation"]
    vpa_invalido = vr["vpa_invalido"]
    split_susp = vr["split_susp"]

    news_disponivel = bool(d.get("tem_news", True)) and not bool(d.get("news_indisponivel"))
    soma_tecnica_cp = cp_t["pts_medias"] + cp_t["pts_ifr"] + cp_t["pts_vol"] + cp_t["pts_ibov"]
    fator_queda_5d_cp = 0.80 if (ret_5d_pct is not None and float(ret_5d_pct) < -5.0) else 1.0
    if ifr_14 is None:
        pts_news_cp = 0.0
        score_cp_raw = 0.0
        score_cp = None
    else:
        if news_disponivel:
            pts_news_cp = max(0.0, min(15.0, ((news_score + 10.0) / 20.0) * 15.0))
            score_cp_raw = soma_tecnica_cp + pts_news_cp
        else:
            pts_news_cp = 0.0
            score_cp_raw = soma_tecnica_cp / 0.85
        score_cp_raw *= fator_queda_5d_cp
        score_cp = round(min(100.0, score_cp_raw), 1)

    pl_cob_ok = (pl is not None) or (lpa is not None and float(lpa) <= 0.0) or (marg_liq is not None and float(marg_liq) < 0.0)
    pvp_cob_ok = (pvp is not None) or (vpa is not None and float(vpa) <= 0.0)
    pj_cob_ok = (pt_justo_consolidado is not None) or prejuizo_sem_valuation or vpa_invalido
    campos_cobertura = [
        True if pl_cob_ok else None,
        True if pvp_cob_ok else None,
        roe, lpa, vpa, ifr_14, mm200, razao_volume,
        True if pj_cob_ok else None,
    ]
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
            fator_liquidez = 0.82 + 0.18 * (math.log10(liq_v / 1_000_000.0) / math.log10(5.0))
        elif liq_v >= 100_000.0:
            fator_liquidez = 0.72 + 0.10 * math.log10(liq_v / 100_000.0)
        elif liq_v >= 10_000.0:
            fator_liquidez = 0.64 + 0.08 * math.log10(liq_v / 10_000.0)
        else:
            fator_liquidez = 0.60

    fator_ajuste = fator_cobertura * fator_liquidez
    fator_queda = float(lp_r.get("fator_queda", 1.0))

    # Sem MM20 (>=20 pregões válidos) não gera CP/IFR parcial espúrio (ex.: SEQL3/GFSA3)
    cp_indisponivel = (ifr_14 is None) or (s["mm20"] is None) or (float(s["mm20"] or 0.0) <= 0.0)
    if cp_indisponivel:
        score_cp = None
    # Cobertura incide sobre LP (fundamento); Liquidez atua no Geral/CP para não criar disparidade de LP entre classes ON/PN da mesma empresa
    score_lp = round(score_lp * fator_cobertura, 1)
    dist_mm200_pct = s["dist_mm200_pct"]
    trava_vol_fraco_cp = False
    fator_vol_fraco_cp = 1.0
    fator_cp_fund = 1.0
    teto_cp_critico = False
    if score_cp is not None:
        score_cp = round(score_cp * fator_ajuste, 1)
        if ret_5d_pct is not None and float(ret_5d_pct) <= -3.0:
            score_cp = min(score_cp, 69.5)
        if razao_volume is not None and float(razao_volume) < 0.75:
            fator_vol_fraco_cp = 0.86 + 0.14 * (max(0.0, float(razao_volume)) / 0.75)
            score_cp = round(score_cp * fator_vol_fraco_cp, 1)
            trava_vol_fraco_cp = True
        eh_esticado_cp = (ifr_14 is not None and ifr_14 >= 70.0) or (
            ifr_14 is not None
            and ifr_14 >= 66.0
            and dist_mm200_pct is not None and float(dist_mm200_pct) >= 20.0
            and not (dist_max_52s_pct is not None and dist_max_52s_pct <= -10.0)
        )
        if eh_esticado_cp:
            score_cp = min(score_cp, 62.0)
        if eh_value_trap or (marg_liq is not None and marg_liq < 0 and trilha != "FINANCEIRO"):
            fator_cp_fund = 0.72
            score_cp = round(score_cp * fator_cp_fund, 1)
            if score_cp > 42.0:
                score_cp = 42.0
                teto_cp_critico = True
        elif score_lp < 40.0:
            fator_cp_fund = 0.85
            score_cp = round(score_cp * fator_cp_fund, 1)
        gap_lp_cp = max(0.0, score_lp - score_cp)
        pen_gap = min(14.0, (gap_lp_cp - 20.0) * 0.30) if gap_lp_cp > 20.0 else 0.0
        score_geral_bruto = max(0.0, ((0.72 * score_lp * fator_liquidez) + (0.28 * score_cp)) - pen_gap)
    else:
        eh_esticado_cp = False
        score_geral_bruto = min((0.80 * score_lp * fator_liquidez) + 4.0, (score_lp * fator_liquidez) * 0.85, 58.0)
    score_geral = min(100.0, score_geral_bruto, score_lp + _interp(score_lp, ((55.0, 8.0), (60.0, 20.0))))
    if eh_value_trap:
        score_geral = min(score_geral, score_lp)
    if cp_indisponivel:
        score_geral = min(score_geral, score_lp * 0.85, 58.0)
    score_geral = round(score_geral, 2)

    return {
        "news_disponivel": news_disponivel,
        "pts_news_cp": pts_news_cp,
        "fator_queda_5d_cp": fator_queda_5d_cp,
        "cobertura_dados": cobertura_dados,
        "fator_cobertura": fator_cobertura,
        "liq_raw": liq_raw,
        "fator_liquidez": fator_liquidez,
        "fator_ajuste": fator_ajuste,
        "fator_queda": fator_queda,
        "cp_indisponivel": cp_indisponivel,
        "eh_esticado_cp": eh_esticado_cp,
        "trava_vol_fraco_cp": trava_vol_fraco_cp,
        "fator_vol_fraco_cp": round(fator_vol_fraco_cp, 3),
        "fator_cp_fund": round(fator_cp_fund, 2),
        "teto_cp_critico": teto_cp_critico,
        "score_lp": score_lp,
        "score_cp": score_cp,
        "score_geral": score_geral,
    }


def _calc_veredito_e_motivos(
    d: dict, s: dict, al: dict, vr: dict, lp_r: dict, cp_t: dict, cp_f: dict, graham: float | None
) -> tuple[str, float, float, list[str]]:
    cot = s["cot"]
    trilha = s["trilha"]
    eh_utilities = s["eh_utilities"]
    eh_real_estate = s["eh_real_estate"]
    eh_fin_asset_light = s["eh_fin_asset_light"]
    eh_compounder = s["eh_compounder"]
    pvp, lpa, vpa, roe, roic = s["pvp"], s["lpa"], s["vpa"], s["roe"], s["roic"]
    marg_liq = s["marg_liq"]
    div_brut_patrim = s["div_brut_patrim"]
    cresc_rec_5a = s["cresc_rec_5a"]
    fcf_yield = s["fcf_yield"]
    dy_12m, dpa_med_5a, anos_hist = s["dy_12m"], s["dpa_med_5a"], s["anos_hist"]
    ifr_14, dist_mm200_pct, dist_max_52s_pct = s["ifr_14"], s["dist_mm200_pct"], s["dist_max_52s_pct"]
    ret_5d_pct = s["ret_5d_pct"]
    news_score, news_resumo = s["news_score"], s["news_resumo"]
    news_tem_rj, news_tem_opa = s["news_tem_rj"], s["news_tem_opa"]

    div_liq_para_trava = al["div_liq_para_trava"]
    ebitda_distorcido = al["ebitda_distorcido"]
    alav_dpl_critica = al["alav_dpl_critica"]
    historico_div_ok = al["historico_div_ok"]
    dy_rec = al["dy_rec"]

    prej_conflito = vr["prej_conflito"]
    ebitda_inconsistente = vr["ebitda_inconsistente"]
    split_susp = vr["split_susp"]
    alertas_graves = vr["alertas_graves"]
    bazin_no_tripe = vr["bazin_no_tripe"]
    graham_no_tripe = vr["graham_no_tripe"]
    motivo_graham_excl = vr["motivo_graham_excl"]
    n_metodos = vr["n_metodos"]
    dispersao = vr["dispersao"]
    ms_bruta = vr["ms_bruta"]
    ms_consolidada = vr["ms_consolidada"]
    pt_justo_consolidado = vr["pt_justo_consolidado"]
    preco_teto_modelo = vr["preco_teto_modelo"]
    preco_sobrepreco = vr["preco_sobrepreco"]

    alav_ebitda_critica = lp_r["alav_ebitda_critica"]
    eh_value_trap = lp_r["eh_value_trap"]
    armadilha_motivos = lp_r["armadilha_motivos"]
    teto_lp_instavel = lp_r["teto_lp_instavel"]

    trava_ifr_mm200 = cp_t["trava_ifr_mm200"]
    trava_tendencia_cp = cp_t["trava_tendencia_cp"]
    teto_ifr_aplicado = cp_t["teto_ifr_aplicado"]
    trava_vol_dist = cp_t["trava_vol_dist"]
    trava_momento_cp = cp_t["trava_momento_cp"]

    cp_indisponivel = cp_f["cp_indisponivel"]
    eh_esticado_cp = cp_f["eh_esticado_cp"]
    score_lp = cp_f["score_lp"]
    score_cp = cp_f["score_cp"]
    score_geral = cp_f["score_geral"]
    liq_raw = cp_f["liq_raw"]
    fator_queda = cp_f["fator_queda"]
    fator_ajuste = cp_f["fator_ajuste"]
    cobertura_dados = cp_f["cobertura_dados"]
    fator_queda_5d_cp = cp_f["fator_queda_5d_cp"]

    if news_tem_rj:
        veredito = "🔴 Crítico (Risco de Falência/RJ)"
    elif (marg_liq is not None and marg_liq < 0) and trilha != "FINANCEIRO" and not prej_conflito:
        veredito = "🔴 Crítico (Prejuízo Operacional)"
    elif (lpa is not None and lpa <= 0) and trilha != "FINANCEIRO" and not prej_conflito:
        veredito = "🔴 Crítico (Prejuízo Operacional)"
    elif vpa is not None and float(vpa) <= 0:
        veredito = "🔴 Crítico (Destruição de Capital)"
    elif roe is not None and roe <= 0:
        veredito = "🔴 Crítico (Destruição de Capital)"
    elif alav_ebitda_critica:
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif eh_real_estate and (not ebitda_distorcido) and (not ebitda_inconsistente) and div_liq_para_trava is not None and ((div_liq_para_trava > 6.5 and (roe is None or roe < 8.0)) or div_liq_para_trava > 15.0):
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif alav_dpl_critica:
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif eh_esticado_cp:
        veredito = "🟣 Esticado (Alerta Topo/Sobrepreço)"
    elif split_susp:
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif news_tem_opa:
        veredito = "🟠 Indeciso (Troca de Controle / OPA)"
    elif news_score <= -5.5 or (news_score <= -4.5 and news_resumo.startswith("🔴")):
        veredito = "🟠 Indeciso (Pressão de Notícias Negativas)"
    elif (
        dispersao > 5.0
        or (ebitda_distorcido and marg_liq is not None and float(marg_liq) > 60.0 and not s["eh_banco_seg"])
        or (dy_12m > 25.0)
        or (marg_liq is not None and float(marg_liq) > 100.0 and not s["eh_banco_seg"])
        or (vr.get("lucro_acima_op") and ((ms_bruta is not None and float(ms_bruta) > 30.0) or len(alertas_graves) >= 2))
        or bool(d.get("fonte_divergente_alerta"))
    ):
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif (not cp_indisponivel) and (
        (score_lp >= 65.0 and dist_mm200_pct is not None and float(dist_mm200_pct) <= -12.0 and score_cp < 48.0)
        or (score_lp >= 70.0 and (score_cp < 32.0 or (trava_tendencia_cp and score_cp < 42.0) or (ret_5d_pct is not None and float(ret_5d_pct) <= -8.0)))
    ):
        veredito = "🟠 Indeciso (Aguardar Estabilização Técnica)"
    elif (
        score_lp < 50.0
        and (not cp_indisponivel)
        and score_cp >= 70.0
        and ifr_14 is not None and float(ifr_14) >= 60.0
        and s.get("ret_30d_pct") is not None and float(s["ret_30d_pct"]) > 12.0
        and (ms_bruta is None or float(ms_bruta) < -25.0)
    ):
        veredito = "🟠 Indeciso (Rali Sem Fundamento)"
    elif cp_indisponivel:
        veredito = "🟡 Regular (Sem Cobertura Técnica)"
    elif (
        score_geral >= 72.0
        and score_lp >= 72.0
        and (score_cp is not None and score_cp >= 50.0)
        and not trava_tendencia_cp
        and not trava_momento_cp
        and teto_ifr_aplicado >= 25.0
        and not trava_ifr_mm200
        and not trava_vol_dist
        and not news_tem_opa
        and not alertas_graves
        and (fcf_yield is None or float(fcf_yield) >= 0.0 or s["eh_banco_seg"] or eh_compounder)
        and news_score > -1.5
        and not news_resumo.startswith("🔴")
        and (
            n_metodos == 3
            or (
                n_metodos == 2
                and dispersao <= 2.2
                and (
                    ((eh_compounder or eh_fin_asset_light) and anos_hist >= MIN_ANOS_DIVIDENDOS)
                    or (bazin_no_tripe is None and ((fcf_yield is not None and float(fcf_yield) >= 4.0) or (roic is not None and float(roic) >= 11.0) or (roe is not None and float(roe) >= 15.0)))
                )
            )
        )
        and dispersao <= 3.8
        and ((roe is not None and roe >= 12.0) or (eh_utilities and roic is not None and roic >= 10.0))
        and (cresc_rec_5a is None or float(cresc_rec_5a) >= -5.0)
        and ms_consolidada is not None and ms_consolidada >= 10.0
        and pt_justo_consolidado is not None and (
            (preco_teto_modelo is not None and cot <= float(preco_teto_modelo))
            or cot <= 0.90 * float(pt_justo_consolidado)
        )
    ):
        veredito = "🟢 Excelente (Forte Atratividade)"
    elif preco_sobrepreco is not None and cot > 0.0 and cot > float(preco_sobrepreco):
        veredito = "🟡 Regular (Acima do Valor Justo do Modelo)"
    elif (
        score_geral >= 60.0
        and score_lp >= 60.0
        and (ms_consolidada is None or ms_consolidada >= 0.0)
        and (roe is None or roe >= 8.0 or (eh_utilities and roic is not None and roic >= 8.0))
        and news_score > -1.0
        and not (div_liq_para_trava is not None and float(div_liq_para_trava) >= 3.5 and fcf_yield is not None and float(fcf_yield) < 0.0)
        and (
            preco_teto_modelo is None
            or cot <= float(preco_teto_modelo)
            or (dy_rec >= 8.5 and ms_consolidada is not None and ms_consolidada >= 5.0)
        )
    ):
        acima_teto_bom = (preco_teto_modelo is not None and cot > float(preco_teto_modelo))
        if (
            (score_cp is not None and score_cp < 50.0 and score_lp >= 72.0)
            or (trava_vol_dist and score_lp >= 72.0)
            or trava_ifr_mm200
            or trava_tendencia_cp
        ):
            veredito = "🔵 Bom (Aguardar Gatilho Técnico)"
        elif acima_teto_bom:
            veredito = "🔵 Bom (Foco em Renda Passiva)"
        elif (
            pvp is not None and 0.0 < pvp <= 0.95 and roe is not None and roe >= 10.0 and pvp <= (roe / 14.0)
            and (s["eh_banco_seg"] or fcf_yield is None or float(fcf_yield) >= 0.0)
        ):
            veredito = "🔵 Bom (Desconto Patrimonial Real)"
        elif dy_rec >= 7.5:
            veredito = "🔵 Bom (Foco em Renda Passiva)"
        elif roe is not None and roe >= 16.0 and roic is not None and roic >= 12.0:
            veredito = "🔵 Bom (Empresa de Alta Eficiência)"
        else:
            veredito = "🔵 Bom (Retorno Equilibrado)"
    else:
        veredito = "🟡 Regular (Aguardar Melhor Ponto)"

    liquidez_insuficiente_selo = False
    if (veredito.startswith("🟢 Excelente") or veredito.startswith("🔵 Bom")) and liq_raw is not None and float(liq_raw) < 2_000_000.0:
        veredito = "🟡 Regular (Liquidez Insuficiente para Selo)"
        liquidez_insuficiente_selo = True

    eh_empresa_lucrativa = bool(
        (lpa is not None and float(lpa) > 0.0)
        and (vpa is not None and float(vpa) > 0.0)
        and (roe is not None and float(roe) > 0.0)
        and (not eh_value_trap)
    )
    if veredito.startswith("🔴 Crítico"):
        prej_ou_pl_neg = (
            ((lpa is not None and float(lpa) <= 0.0) and (not s["eh_banco_seg"]) and (not prej_conflito))
            or (vpa is not None and float(vpa) <= 0.0)
            or (roe is not None and float(roe) <= 0.0)
        )
        if news_tem_rj:
            score_lp = round(min(score_lp * 0.30, 9.0 if prej_ou_pl_neg else 12.0), 1)
            score_geral = min(score_geral * 0.30, 7.5 if prej_ou_pl_neg else 10.0)
        else:
            penal_trap = 0.45 if prej_ou_pl_neg else 0.65
            score_lp = round(min(score_lp * penal_trap, 24.0 if prej_ou_pl_neg else 30.0), 1)
            score_geral = min(score_geral, score_lp, 20.0 if prej_ou_pl_neg else 26.0)
    else:
        if eh_empresa_lucrativa:
            score_geral = max(score_geral, 14.5)
            score_lp = max(score_lp, 16.0)
        if veredito.startswith("🟡 Regular (Liquidez"):
            score_geral = _teto_suave(score_geral, 59.95, faixa=8.0, topo_in=88.0)
        elif veredito.startswith("🟣 Esticado"):
            score_geral = _teto_suave(score_geral, 64.0)
        elif "Dados Atípicos" in veredito or "Troca de Controle" in veredito or "OPA" in veredito:
            score_geral = _teto_suave(score_geral, 62.0, faixa=8.0, topo_in=92.0)
        elif "Pressão de Notícias" in veredito or "Rali Sem Fundamento" in veredito:
            score_geral = _teto_suave(score_geral, 64.0, faixa=8.0, topo_in=92.0)
        elif veredito.startswith("🟠 Indeciso"):
            teto_ind = 58.0 + max(0.0, min(10.0, (float(score_cp or 0.0) - 30.0) * 0.5))
            score_geral = _teto_suave(score_geral, teto_ind, faixa=8.0, topo_in=92.0)
        elif veredito.startswith("🟡 Regular (Acima"):
            ms_ref_sp = ms_bruta if ms_bruta is not None else -20.0
            teto_sp = _interp(ms_ref_sp, ((-30.0, 64.0), (-15.0, 69.5)))
            score_geral = _teto_suave(score_geral, min(69.5, teto_sp), faixa=8.0, topo_in=92.0)
        elif veredito.startswith("🟡 Regular (Sem Cobertura"):
            score_geral = _teto_suave(score_geral, 58.0, faixa=8.0, topo_in=88.0)
        elif veredito.startswith("🟡 Regular"):
            score_geral = _teto_suave(score_geral, 69.0, faixa=8.0, topo_in=90.0)
        elif veredito.startswith("🔵 Bom"):
            score_geral = _teto_suave(score_geral, 79.8, faixa=8.0, topo_in=95.0)
    score_geral_pre_teto = round(cp_f["score_geral"], 2)
    score_geral = round(score_geral, 2)
    teto_geral_aplicado = (score_geral < score_geral_pre_teto - 0.05)

    motivos = []
    if liquidez_insuficiente_selo:
        motivos.append("liquidez < R$ 2 MI/dia: selo Bom/Excelente não concedido")
    if teto_geral_aplicado and not veredito.startswith("🔴"):
        motivos.append(f"Score Geral ajustado ({fmt_num(score_geral_pre_teto, 2)} → {fmt_num(score_geral, 2)}) pelo teto do veredito")
    if ebitda_distorcido:
        motivos.append("EBITDA_DISTORCIDO: Dív.Líq/EBITDA incompatível com Dív.Bruta/PL; trava e múltiplos de EBITDA ignorados")
    if fator_queda <= 0.96:
        motivos.append(
            f"Score LP ×{fmt_num(fator_queda, 2)}: ação {fmt_num(abs(float(dist_max_52s_pct)), 0)}% abaixo da máxima de 52s "
            "(deterioração que os balanços ainda podem não refletir)"
        )
    if fator_ajuste <= 0.96:
        motivos.append(f"ajuste de confiança ×{fmt_num(fator_ajuste, 2)} (cobertura {fmt_num(cobertura_dados * 100.0, 0)}% / liquidez)")
    if news_tem_rj:
        motivos.append("⚠️ Trava Anti-Armadilha RJ/Falência (teto LP 12 / Geral 10): risco crítico nas notícias")
    elif eh_value_trap:
        motivos.append(f"⚠️ Trava Anti-Armadilha (teto LP 30 / Geral 26): {', '.join(armadilha_motivos)}")
    if ms_consolidada is not None:
        if ms_consolidada >= 20:
            motivos.append(f"forte desconto consolidado (+{fmt_num(ms_consolidada, 1)}%)")
        elif ms_consolidada > 0:
            motivos.append(f"margem de segurança consolidada positiva (+{fmt_num(ms_consolidada, 1)}%)")
        elif pt_justo_consolidado and pt_justo_consolidado > 0 and cot > 0:
            premio_justo_pct = ((cot / float(pt_justo_consolidado)) - 1.0) * 100.0
            motivos.append(f"negociada {fmt_num(premio_justo_pct, 1)}% acima do preço justo consolidado")
        else:
            motivos.append(f"negociada acima do preço justo consolidado ({fmt_num(ms_consolidada, 1)}%)")
    if alertas_graves:
        motivos.append(f"⚠️ verificar antes de decidir: {'; '.join(alertas_graves)}")
    if 5.0 < dispersao <= 6.0:
        motivos.append(f"métodos de preço justo divergem {fmt_num(dispersao, 1)}x entre si (baixa confiança)")
    if teto_lp_instavel is not None and teto_lp_instavel > 80.0:
        motivos.append(f"Score LP com redução gradual: métodos de preço justo divergem {fmt_num(dispersao, 1)}x")
    elif teto_lp_instavel is not None:
        motivos.append(f"Score LP limitado a {fmt_num(teto_lp_instavel, 0)} pts (valuation instável, ROE < 5%, sobrepreço forte ou múltiplos alertas)")
    if graham is not None and graham_no_tripe is None and motivo_graham_excl:
        motivos.append(f"Graham fora do preço justo: {motivo_graham_excl}")
    if not historico_div_ok and dy_12m > 0.0:
        motivos.append(f"menos de {MIN_ANOS_DIVIDENDOS} anos de dividendos: Bazin fora do preço justo")
    elif vr.get("motivo_bazin_excl"):
        motivos.append(f"Bazin fora do preço justo: {vr['motivo_bazin_excl']}")
    if n_metodos == 1:
        motivos.append("cobertura limitada (apenas 1 método independente)")
    elif n_metodos == 2:
        motivos.append("cobertura parcial (2 métodos independentes)")
    if dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        motivos.append("sem histórico de dividendos (DY 0%)")
    elif dy_12m > 25.0:
        motivos.append(f"DY extraordinário ({fmt_num(dy_12m, 1)}%)")
    elif dy_rec >= 6.0:
        motivos.append(f"DY recorrente atrativo ({fmt_num(dy_rec, 1)}%)")
    elif historico_div_ok and 0.0 < dy_rec < 2.5:
        motivos.append(f"DY recorrente baixo ({fmt_num(dy_rec, 1)}%, perfil de crescimento/reinvestimento)")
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
            motivos.append(f"IFR {fmt_num(ifr_14, 1)} travado (máx {fmt_num(teto_ifr_aplicado, 0)}/25 pts) abaixo da MM200")
        elif 38.0 <= ifr_14 <= 52.0 and (not cp_indisponivel) and not trava_momento_cp and not trava_tendencia_cp:
            motivos.append(f"IFR em ponto técnico atrativo ({fmt_num(ifr_14, 1)})")
        elif ifr_14 >= 70.0:
            motivos.append(f"IFR sobrecomprado ({fmt_num(ifr_14, 1)})")
    if fator_queda_5d_cp < 1.0 and ret_5d_pct is not None:
        motivos.append(f"CP ×0,80 por queda aguda em 5d ({fmt_num(float(ret_5d_pct), 1)}%)")
    if cp_f.get("trava_vol_fraco_cp") and float(cp_f.get("fator_vol_fraco_cp", 1.0)) <= 0.96:
        motivos.append(f"CP ×{fmt_num(float(cp_f.get('fator_vol_fraco_cp', 1.0)), 2)} por volume abaixo da média (< 0,75x)")
    if float(cp_f.get("fator_cp_fund", 1.0)) < 1.0:
        motivos.append(f"CP ×{fmt_num(float(cp_f['fator_cp_fund']), 2)} por ajuste de risco fundamentalista/LP")
    if cp_f.get("teto_cp_critico"):
        motivos.append("CP limitado a 42,0 pts por risco crítico / armadilha")
    atr_pct = d.get("atr_pct")
    if atr_pct is not None and float(atr_pct) > 6.0:
        motivos.append(f"volatilidade elevada (ATR 14d de {fmt_num(float(atr_pct), 1)}%)")
    if dist_mm200_pct is not None and float(dist_mm200_pct) > 25.0:
        motivos.append(f"Trava Esticamento no CP: preço {fmt_num(float(dist_mm200_pct), 1)}% acima da MM200 reduz os pontos de Médias")
    if trava_momento_cp:
        motivos.append("Trava de momento no CP: papel abaixo da MM50/MM200 ou em queda de 5d limita IFR/Médias")
    if d.get("news_indisponivel") or not d.get("tem_news", True):
        motivos.append("⚠️ notícias não verificadas (coleta indisponível): risco de RJ e fatos recentes não avaliados; CP calculado só com indicadores técnicos")
    elif news_resumo != "⚪ Neutro":
        motivos.append(f"notícias 30d: {news_resumo}")

    motivos = list(dict.fromkeys(motivos))
    return veredito, score_lp, score_geral, motivos


def calcular_score(d: dict, pt_med: float | None, pt_proj: float | None, pt_bazin: float | None, graham: float | None) -> dict:
    s = _extrair_contexto_score(d)
    al = _calc_alavancagem_e_div_rec(s)
    vr = _calc_valuation_e_alertas_lp(d, s, al, pt_bazin, graham)
    val_r = _calc_val_e_rent_lp(s, al, vr)
    lp_r = _calc_saude_e_trava_lp(s, al, vr, val_r)
    cp_t = _calc_cp_tecnico(d, s)
    cp_f = _calc_cp_final_e_ajustes(d, s, vr, lp_r, cp_t)
    veredito, score_lp_final, score_geral, motivos = _calc_veredito_e_motivos(d, s, al, vr, lp_r, cp_t, cp_f, graham)

    lpa = s["lpa"]
    dpa_12m_v = s["dpa_12m_v"]
    return {
        "score_lp": score_lp_final,
        "score_cp": cp_f["score_cp"],
        "score_geral": score_geral,
        "avg_ms": vr["ms_consolidada"],
        "pt_justo_consolidado": vr["pt_justo_consolidado"],
        "motivos": motivos,
        "veredito": veredito,
        "eh_value_trap": lp_r["eh_value_trap"],
        "eh_utilities": s["eh_utilities"],
        "eh_ciclica": s["eh_ciclica"],
        "trilha": s["trilha"],
        "preco_teto_modelo": vr["preco_teto_modelo"],
        "preco_sobrepreco": vr["preco_sobrepreco"],
        "alertas": vr["alertas_graves"],
        "detalhes": {
            "trilha": s["trilha"],
            "pts_val_lp": round(val_r["pts_val_lp"], 1),
            "pts_rent_lp": round(val_r["pts_rent_lp"], 1),
            "pts_saude_lp": round(lp_r["pts_saude_lp"], 1),
            "pts_news_lp": round(lp_r["pts_news_lp"], 1),
            "pts_medias_cp": round(cp_t["pts_medias"], 1),
            "pts_ifr_cp": round(cp_t["pts_ifr"], 1),
            "pts_vol_cp": round(cp_t["pts_vol"], 1),
            "pts_ibov_cp": round(cp_t["pts_ibov"], 1),
            "pts_news_cp": round(cp_f["pts_news_cp"], 1),
            "trava_ifr_mm200": cp_t["trava_ifr_mm200"],
            "trava_tendencia_cp": cp_t["trava_tendencia_cp"],
            "teto_ifr_aplicado": round(cp_t["teto_ifr_aplicado"], 1),
            "fator_queda_5d_cp": cp_f["fator_queda_5d_cp"],
            "ebitda_distorcido": al["ebitda_distorcido"],
            "trava_vol_dist": cp_t["trava_vol_dist"],
            "fator_confianca": round(vr["fator_confianca"], 3),
            "fator_cobertura": round(cp_f["fator_cobertura"], 3),
            "fator_liquidez": round(cp_f["fator_liquidez"], 3),
            "fator_queda": round(cp_f["fator_queda"], 3),
            "n_metodos": vr["n_metodos"],
            "dispersao": round(vr["dispersao"], 1),
            "dy_recorrente": round(al["dy_rec"], 2),
            "fator_alerta": lp_r["fator_alerta"],
            "pts_ms": round(vr["pts_ms"], 1),
            "pts_mult": round(val_r["pts_mult"], 1),
            "pts_div": round(val_r["pts_div"], 1),
            "ms_bruta": round(vr["ms_bruta"], 1) if vr["ms_bruta"] is not None else None,
            "graham_fora_tripe": bool(graham is not None and vr["graham_no_tripe"] is None),
            "motivo_graham_excl": vr["motivo_graham_excl"],
            "rotulo_slot_graham": vr["rotulo_slot_graham"],
            "motivo_bazin_excl": vr.get("motivo_bazin_excl"),
            "prejuizo_sem_valuation": vr["prejuizo_sem_valuation"],
            "trava_momento_cp": cp_t["trava_momento_cp"],
            "trava_vol_fraco_cp": cp_f.get("trava_vol_fraco_cp", False),
            "fator_vol_fraco_cp": cp_f.get("fator_vol_fraco_cp", 1.0),
            "fator_cp_fund": cp_f.get("fator_cp_fund", 1.0),
            "news_disponivel": cp_f["news_disponivel"],
            "teto_lp_instavel": round(lp_r["teto_lp_instavel"], 1) if lp_r["teto_lp_instavel"] is not None else None,
            "metodos_precos": {"bazin": vr["bazin_no_tripe"], "graham": vr["graham_no_tripe"], "mult_justo": vr["pt_mult_no_tripe"]},
            "payout_12m": (dpa_12m_v / float(lpa)) if (lpa is not None and float(lpa) > 0.0) else None,
            "n_alertas": len(vr["alertas_graves"]),
            "fator_roe_val": round(val_r["fator_roe_val"], 2),
            "lp_bruto": round(lp_r["lp_soma_raw"], 1),
            "lp_pos_teto": round(lp_r["lp_pos_teto"], 1),
            "cp_indisponivel": cp_f["cp_indisponivel"],
        },
    }


def montar_item_completo(a: dict, ctx: dict) -> dict:
    dados_yf = ctx["dados_yf"]
    dados_yf_leve = ctx["dados_yf_leve"]
    dados_news = ctx["dados_news"]
    dados_i10 = ctx["dados_i10"]
    dados_gf = ctx.get("dados_gf") or {}
    nomes_cvm_mapa = ctx["nomes_cvm_mapa"]
    mapa_nomes_fund_extra = ctx["mapa_nomes_fund_extra"]
    mapa_setores_ativos = ctx["mapa_setores_ativos"]
    mapa_fin_seg = ctx["mapa_fin_seg"]
    mapa_tk_cnpj_div = ctx["mapa_tk_cnpj_div"]
    best_div_por_emp = ctx["best_div_por_emp"]
    yield_bazin_din = ctx["yield_bazin_din"]
    cache_fund_det = ctx.get("cache_fund_det")
    todos_ativos_mapa = ctx.get("todos_ativos_mapa", {})
    scores_preliminares = ctx.get("scores_preliminares", {})
    rankear_tickers = ctx.get("rankear_tickers", set())
    rankear_sem_news_tickers = ctx.get("rankear_sem_news_tickers", set())
    ibov_ret_30d_global = ctx.get("ibov_ret_30d_global")
    transmissoras_b3 = ctx.get("transmissoras_b3", TRANSMISSORAS_B3)
    miss_obj = ctx.get("miss_obj")

    t = a["ticker"]
    yf_info = dados_yf.get(t) or dados_yf_leve.get(t, {})
    news_info = dados_news.get(t, {})
    i10_raw_info = dados_i10.get(t, {})
    gf_info = dados_gf.get(t, {})
    # Homogeneidade no ranking: só usa I10 no cálculo do score se cobertura no lote >= 90% (ou lista pequena <= 10)
    usar_i10_no_score = bool(ctx.get("usar_i10_no_score", False))
    if (not ctx.get("usar_i10_no_score")) and rankear_tickers:
        if len(rankear_tickers) <= 10:
            usar_i10_no_score = True
        else:
            cob_i10_rk = sum(1 for tk_rk in rankear_tickers if dados_i10.get(tk_rk)) / max(1, len(rankear_tickers))
            usar_i10_no_score = cob_i10_rk >= 0.90
    elif not rankear_tickers:
        usar_i10_no_score = True
    i10_info = i10_raw_info if usar_i10_no_score else {}

    _gs_p_raw = gf_info.get("cotacao_gs")
    _gf_p_raw = gf_info.get("cotacao_gf") or yf_info.get("cotacao_gf")
    _tv_p_raw = gf_info.get("cotacao_tv")
    _gf_stale_f = bool(gf_info.get("_gf_stale", False))
    cot, consenso_br_cot = _escolher_cotacao(
        yf_info.get("cotacao_yf"),
        i10_raw_info.get("cotacao_i10"),
        a.get("cotacao"),
        gf_p=_gf_p_raw,
        i10_ts=i10_raw_info.get("_cot_ts"),
        gf_ts=gf_info.get("_cot_ts") or yf_info.get("_cot_ts"),
        yf_ts=yf_info.get("_cot_ts"),
        tv_p=_tv_p_raw,
        gf_stale=_gf_stale_f,
        gs_p=_gs_p_raw,
    )
    cot = cot or 0.0
    if cot > 0:
        if _gs_p_raw and abs(float(_gs_p_raw) - cot) < 1e-6:
            _fonte_cot_lbl = "Google Sheets (=GOOGLEFINANCE)"
        elif _gf_p_raw and not _gf_stale_f and abs(float(_gf_p_raw) - cot) < 1e-6:
            _fonte_cot_lbl = "Google Finance (BVMF)"
        elif _tv_p_raw and abs(float(_tv_p_raw) - cot) < 1e-6:
            _fonte_cot_lbl = "TradingView (BMFBOVESPA)"
        elif yf_info.get("cotacao_yf") and abs(float(yf_info["cotacao_yf"]) - cot) < 1e-6:
            _fonte_cot_lbl = "Yahoo Finance"
        elif a.get("cotacao") and abs(float(a["cotacao"]) - cot) < 1e-6:
            _fonte_cot_lbl = "Fundamentus"
        elif i10_raw_info.get("cotacao_i10") and abs(float(i10_raw_info["cotacao_i10"]) - cot) < 1e-6:
            _fonte_cot_lbl = "Investidor10"
        else:
            _fonte_cot_lbl = "Outra"
    else:
        _fonte_cot_lbl = "Indisponível"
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
    split_suspeito = bool(consenso_br_cot) or bool(yf_info.get("evento_serie_nao_ajustada", False))
    cot_f = float(a.get("cotacao") or 0.0)
    if cot > 0 and cot_f > 0 and not (0.4 <= cot / cot_f <= 2.5):
        split_suspeito = True
    if cot > 0 and cot_i10 and float(cot_i10) > 0 and not (0.4 <= cot / float(cot_i10) <= 2.5):
        split_suspeito = True

    pl_i10 = i10_info.get("pl_i10")
    pvp_i10 = i10_info.get("pvp_i10")
    lpa_i10 = i10_info.get("lpa_i10")
    vpa_i10 = i10_info.get("vpa_i10")
    roe_i10 = i10_info.get("roe_i10")
    dy_i10 = i10_info.get("dy_i10")

    eh_bdr_t = t.endswith(("32", "33", "34", "35"))
    lpa_f = a.get("lpa")
    vpa_f = a.get("vpa")
    if lpa_i10 is not None and lpa_f not in (None, 0):
        r_lpa = abs(float(lpa_i10) / float(lpa_f))
        if (float(lpa_i10) * float(lpa_f) <= 0) or r_lpa > 1.6 or r_lpa < (1.0 / 1.6):
            lpa_i10 = None
    if vpa_i10 is not None and vpa_f not in (None, 0):
        r_vpa = abs(float(vpa_i10) / float(vpa_f))
        if (float(vpa_i10) * float(vpa_f) <= 0) or r_vpa > 1.6 or r_vpa < (1.0 / 1.6):
            vpa_i10 = None
    if eh_bdr_t and cot > 0 and vpa_f not in (None, 0) and vpa_i10 not in (None, 0):
        if (cot / float(vpa_i10)) > 10.0 and (cot / float(vpa_f)) <= 8.0:
            vpa_i10 = None
            lpa_i10 = None

    lpa = lpa_i10 if lpa_i10 is not None else (lpa_f if lpa_f is not None else yf_info.get("lpa_yf"))
    vpa = vpa_i10 if vpa_i10 is not None else (vpa_f if vpa_f is not None else yf_info.get("vpa_yf"))
    roe_yf_val = yf_info.get("roe_yf")
    _eh_fin_san = (t in mapa_fin_seg) or (
        mapear_trilha(mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, ""), ticker=t) == "FINANCEIRO"
    )
    ml_raw_san = i10_info.get("marg_liq_i10") if i10_info.get("marg_liq_i10") is not None else a.get("marg_liq")
    if _eh_fin_san and ml_raw_san in (0, 0.0):
        ml_raw_san = None
    pl_neg_ou_prej = (
        (vpa is not None and float(vpa) <= 0.0)
        or (lpa is not None and float(lpa) <= 0.0)
        or (ml_raw_san is not None and float(ml_raw_san) < 0.0)
    )
    roe_fund_san = None if (pl_neg_ou_prej and a.get("roe") is not None and float(a["roe"]) > 0.0) else a.get("roe")
    roe_i10_san = None if (pl_neg_ou_prej and roe_i10 is not None and float(roe_i10) > 0.0) else roe_i10
    roe_yf_san = None if (pl_neg_ou_prej and roe_yf_val is not None and float(roe_yf_val) > 0.0) else roe_yf_val
    if roe_i10_san is not None and abs(float(roe_i10_san)) > 100.0 and any(x is not None and abs(float(x)) <= 65.0 for x in (roe_fund_san, roe_yf_san)):
        roe_i10_san = None
    roe = _reconciliar_roe(roe_i10_san, roe_fund_san, roe_yf_san, lpa, vpa)
    _roes_disp = [float(x) for x in (roe_i10_san, roe_fund_san, roe_yf_san) if x is not None]
    roe_divergente_fontes = bool(
        len(_roes_disp) >= 2
        and ((max(_roes_disp) - min(_roes_disp)) > 8.0 or (min(_roes_disp) * max(_roes_disp) < 0))
    )

    roe_fontes_corrigido = False
    roes_pos = [
        float(x) for x in (roe_i10_san, roe_yf_san)
        if x is not None and 5.0 < float(x) <= 150.0
    ]
    dy_chk = float(a.get("dy_12m") or 0.0)
    pvp_f = a.get("pvp")
    if (
        roes_pos
        and (vpa is None or float(vpa) > 0.0)
        and ((roe is not None and float(roe) <= 0.0) or (lpa is not None and float(lpa) <= 0.0))
        and dy_chk > 2.0
        and pvp_f is not None and float(pvp_f) > 0.5
    ):
        roe = min(roes_pos)
        lpa_yf_chk = yf_info.get("lpa_yf")
        if lpa is not None and float(lpa) <= 0.0 and lpa_yf_chk is not None and float(lpa_yf_chk) > 0.0:
            lpa = float(lpa_yf_chk)
        roe_fontes_corrigido = True
        roe_divergente_fontes = True

    if (vpa is not None and float(vpa) <= 0.0) or (lpa is not None and float(lpa) <= 0.0) or (ml_raw_san is not None and float(ml_raw_san) < 0.0):
        if roe is not None and float(roe) > 0.0:
            roe = None
    roe_lv_bdr = (float(lpa) / float(vpa) * 100.0) if (lpa is not None and vpa is not None and float(vpa) > 0.0) else None
    if eh_bdr_t and roe is not None and float(roe) > 60.0 and cot > 0 and vpa not in (None, 0) and (cot / float(vpa)) > 8.0:
        if roe_lv_bdr is None or float(roe) > 100.0 or abs(float(roe) - roe_lv_bdr) > 20.0:
            roe = None
            roe_divergente_fontes = True
    if eh_bdr_t and roe is None and roe_lv_bdr is not None and 0.0 < roe_lv_bdr <= 100.0:
        pl_bdr_c = (cot / float(lpa)) if (cot > 0 and lpa and float(lpa) > 0) else a.get("pl")
        pvp_bdr_c = (cot / float(vpa)) if (cot > 0 and vpa and float(vpa) > 0) else a.get("pvp")
        if pl_bdr_c and pvp_bdr_c and float(pl_bdr_c) > 0 and float(pvp_bdr_c) > 0:
            roe_mult_bdr = (float(pvp_bdr_c) / float(pl_bdr_c)) * 100.0
            if abs(roe_lv_bdr - roe_mult_bdr) <= max(5.0, abs(roe_lv_bdr) * 0.25):
                roe = roe_lv_bdr
    if roe is not None and abs(float(roe)) > 150.0:
        if (
            roe_yf_val is not None
            and abs(float(roe_yf_val)) <= 150.0
            and ((float(roe) < 0.0 and float(roe_yf_val) < 0.0) or (float(roe) > 0.0 and float(roe_yf_val) > 0.0))
        ):
            roe = float(roe_yf_val)
        else:
            roe = max(-150.0, min(150.0, float(roe)))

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

    pl_residual = False
    if pvp is not None and vpa is not None and cot > 0 and 0.0 < float(vpa) < 0.05 * cot and (
        roe is None or float(roe) <= 0.0 or float(pvp) > 50.0
    ):
        pvp = None
        pl_residual = True

    _cot_div_real = bool(consenso_br_cot) or (
        cot > 0 and cot_f > 0 and not (0.4 <= cot / cot_f <= 2.5)
    ) or (
        cot > 0 and cot_i10 and float(cot_i10) > 0 and not (0.4 <= cot / float(cot_i10) <= 2.5)
    )
    if _cot_div_real:
        pl = None
        pvp = None

    dy_fund = float(a.get("dy_12m") or 0.0)
    dpa_confiavel = (cot * (dy_fund / 100.0)) if (cot > 0 and dy_fund > 0) else 0.0

    dpa_12m_yf_chk = yf_info.get("dpa_12m_yf")
    dy_yf_12m_val = (float(dpa_12m_yf_chk) / cot * 100.0) if (dpa_12m_yf_chk is not None and float(dpa_12m_yf_chk) >= 0 and cot > 0) else None
    i10_valido_dy = bool(dy_i10 is not None and dy_i10 > 0 and cot > 0 and cot_i10 and cot_i10 > 0)
    if i10_valido_dy:
        dpa_i10_cand = float(cot_i10) * (float(dy_i10) / 100.0)
        dy_i10_cand = (dpa_i10_cand / cot) * 100.0
        # Consenso simétrico: se I10 diverge > 35% (para cima OU para baixo) de Fundamentus/Yahoo concordantes, descartar I10
        if dy_fund > 0.0 and dy_yf_12m_val is not None and dy_yf_12m_val > 0.0:
            med_fy = (dy_fund + dy_yf_12m_val) / 2.0
            if med_fy > 0.0 and abs(dy_fund - dy_yf_12m_val) / med_fy <= 0.25 and not (0.65 <= (dy_i10_cand / med_fy) <= 1.35):
                i10_valido_dy = False
        if i10_valido_dy and dy_fund > 0.0 and (dy_i10_cand > dy_fund * 1.40 or dy_i10_cand < dy_fund * 0.65):
            i10_valido_dy = False

    if i10_valido_dy:
        dpa_12m = float(cot_i10) * (float(dy_i10) / 100.0)
        dy_12m = (dpa_12m / cot) * 100.0
        if dy_fund <= 0.0 and dy_12m > 5.0:
            dy_yf_chk = dy_yf_12m_val or 0.0
            if dy_yf_chk > 0.0 and abs(dy_yf_chk - dy_12m) / dy_12m <= 0.35:
                pass
            elif 0.0 < dy_yf_chk <= 25.0:
                dpa_12m = float(dpa_12m_yf_chk)
                dy_12m = dy_yf_chk
            else:
                dpa_12m = 0.0
                dy_12m = 0.0
    else:
        if dpa_12m_yf_chk is not None and cot > 0:
            dy_yf_12m = float(dy_yf_12m_val or 0.0)
            if dy_fund > 0:
                dpa_12m = dpa_confiavel if (abs(dy_yf_12m - dy_fund) / dy_fund > 0.40) else float(dpa_12m_yf_chk)
            else:
                dpa_12m = 0.0 if dy_yf_12m > 1.0 else float(dpa_12m_yf_chk)
        else:
            dpa_12m = dpa_confiavel if dpa_confiavel > 0 else float(a.get("dpa_12m") or 0.0)
        dy_12m = (dpa_12m / cot) * 100.0 if (dpa_12m and cot > 0) else dy_fund

    dpa_med_6a = yf_info.get("dpa_med_6a")
    anos_hist = yf_info.get("anos_hist", 0)
    emp_div_k = mapa_tk_cnpj_div.get(t) or t[:4]
    ref_div_emp = best_div_por_emp.get(emp_div_k)
    if anos_hist < MIN_ANOS_DIVIDENDOS and ref_div_emp is not None and cot > 0.0:
        _, ref_dy, ref_anos, ref_dpa6, ref_cot = ref_div_emp
        if ref_anos >= MIN_ANOS_DIVIDENDOS and ref_dy > 0.0 and ref_cot > 0.0:
            if dy_12m == 0.0:
                dy_12m = ref_dy
                dpa_12m = cot * (dy_12m / 100.0)
            anos_hist = max(anos_hist, ref_anos)
            if ref_dpa6 and float(ref_dpa6) > 0.0:
                dpa6_escala = float(ref_dpa6) * (cot / ref_cot)
                if dpa_med_6a is None or float(dpa_med_6a) < 0.40 * dpa6_escala:
                    dpa_med_6a = dpa6_escala

    trilha_div_chk = mapear_trilha(mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, ""), ticker=t)
    dpa_base = min(float(dpa_12m), float(dpa_med_6a) * 1.15) if (dpa_12m and dpa_12m > 0 and dpa_med_6a and dpa_med_6a > 0) else float(dpa_12m or 0.0)
    bazin_pico = bool(dpa_12m and dpa_med_6a and float(dpa_med_6a) > 0.0 and float(dpa_12m) > 2.0 * float(dpa_med_6a))
    if bazin_pico:
        dpa_base = float(dpa_med_6a)
        if lpa is not None and float(lpa) > 0.0:
            dpa_base = min(dpa_base, float(lpa) * 0.75)

    ml_div_chk = i10_info.get("marg_liq_i10") if i10_info.get("marg_liq_i10") is not None else a.get("marg_liq")
    meb_div_chk = i10_info.get("marg_ebit_i10") if i10_info.get("marg_ebit_i10") is not None else a.get("marg_ebit")
    roic_div_chk = i10_info.get("roic_i10") if i10_info.get("roic_i10") is not None else a.get("roic")
    dbp_div_chk = i10_info.get("div_brut_patrim_i10") if i10_info.get("div_brut_patrim_i10") is not None else a.get("div_brut_patrim")
    cx_liq_div_chk = (dbp_div_chk is not None and float(dbp_div_chk) <= 0.25 and ml_div_chk is not None and float(ml_div_chk) <= 35.0)
    if lpa is not None and float(lpa) > 0.0 and trilha_div_chk != "FINANCEIRO":
        if ml_div_chk is not None and float(ml_div_chk) > 80.0:
            lpa_sust = float(lpa) * min(1.0, 60.0 / float(ml_div_chk))
        elif (
            not cx_liq_div_chk
            and ml_div_chk is not None and float(ml_div_chk) > 0.0
            and meb_div_chk is not None and float(meb_div_chk) > 0.0
            and float(ml_div_chk) > float(meb_div_chk) * 1.15
        ):
            lpa_sust = min(float(lpa), max(float(lpa) * (float(meb_div_chk) / float(ml_div_chk)) * 0.85, 0.01))
        elif roic_div_chk is not None and float(roic_div_chk) <= 2.0 and roe is not None and float(roe) > 15.0:
            lpa_sust = float(lpa) * 0.40
        else:
            lpa_sust = lpa
    else:
        lpa_sust = lpa
    if lpa_sust is not None and float(lpa_sust) > 0.0 and trilha_div_chk != "COMMODITIES_CICLICAS":
        if (dpa_12m and float(dpa_12m) > float(lpa_sust)) or (ml_div_chk is not None and float(ml_div_chk) > 80.0):
            dpa_base = min(dpa_base, float(lpa_sust) * 0.85)
        elif dpa_base > float(lpa_sust):
            dpa_base = float(lpa_sust)

    hold_cfg = _HOLDINGS_PURAS_CTRL.get(t)
    eh_holding_pura = hold_cfg is not None
    ctrl_tk_h, desc_hold_h = hold_cfg if hold_cfg else ("", 1.0)
    setor_oficial_t = mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, "")
    if eh_holding_pura:
        set_ctrl = mapa_setores_ativos.get(ctrl_tk_h, "") or mapa_fin_seg.get(ctrl_tk_h, "")
        if set_ctrl:
            setor_oficial_t = set_ctrl
    _tk4_set = t[:4].upper()
    if setor_oficial_t and ".." in setor_oficial_t:
        setor_oficial_t = re.sub(r"\.{2,}", ". ", setor_oficial_t).strip()
    if _tk4_set == "NATU":
        setor_oficial_t = "Comércio"
    if (not setor_oficial_t) or (_norm_txt(setor_oficial_t) == "diversos"):
        if _tk4_set in _EDUCACAO_RAIZ:
            setor_oficial_t = "Educação"
        elif _tk4_set in _LOCACAO_RAIZ:
            setor_oficial_t = "Locação e Logística"
    setor_exib_t = SETOR_CURTO.get(setor_oficial_t, setor_oficial_t)
    trilha_t = mapear_trilha(setor_oficial_t, ticker=t)
    if (not eh_holding_pura and t in mapa_fin_seg) or (eh_holding_pura and ctrl_tk_h in mapa_fin_seg):
        trilha_t = "FINANCEIRO"
    eh_banco_seg = (trilha_t == "FINANCEIRO")
    eh_utilities = (trilha_t == "CONCESSOES_UTILITIES")
    eh_ciclica = (trilha_t == "COMMODITIES_CICLICAS")
    eh_transmissora = (t in transmissoras_b3) or ("transmiss" in _norm_txt(setor_oficial_t))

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
        val_i10_k = i10_info.get(k_i10)
        if val_i10_k is not None:
            if k_base == "roic" and abs(float(val_i10_k)) > 80.0 and a.get("roic") is not None and abs(float(a["roic"])) <= 55.0:
                continue
            if k_base in ("marg_bruta", "marg_ebit", "marg_liq") and abs(float(val_i10_k)) > 100.0:
                continue
            a_merged[k_base] = val_i10_k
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
    fcf_yield_v = yf_info.get("fcf_yield_yf")

    if eh_holding_pura and ctrl_tk_h in todos_ativos_mapa:
        ctrl_a = todos_ativos_mapa[ctrl_tk_h]
        ctrl_i10 = dados_i10.get(ctrl_tk_h) or {}
        ctrl_yf = dados_yf.get(ctrl_tk_h) or dados_yf_leve.get(ctrl_tk_h) or {}
        for kc, ki in (("ev_ebitda", "ev_ebitda_i10"), ("ev_ebit", "ev_ebit_i10"), ("roic", "roic_i10"), ("marg_ebit", "marg_ebit_i10"), ("marg_bruta", "marg_bruta_i10")):
            vc = ctrl_i10.get(ki) if ctrl_i10.get(ki) is not None else ctrl_a.get(kc)
            if vc is not None:
                a_merged[kc] = vc
        ev_eb_val = a_merged.get("ev_ebitda")
        marg_bruta = a_merged.get("marg_bruta") if a_merged.get("marg_bruta") is not None else ctrl_yf.get("marg_bruta_yf")
        if ctrl_yf.get("fcf_yield_yf") is not None:
            fcf_yield_v = ctrl_yf.get("fcf_yield_yf")
        if ctrl_i10.get("div_liq_ebitda_i10") is not None or ctrl_yf.get("div_liq_ebitda_yf") is not None:
            div_liq_ebitda = ctrl_i10.get("div_liq_ebitda_i10") if ctrl_i10.get("div_liq_ebitda_i10") is not None else ctrl_yf.get("div_liq_ebitda_yf")
        if ctrl_yf.get("div_liq_mktcap_ratio") is not None:
            div_liq_mkt_ratio = ctrl_yf.get("div_liq_mktcap_ratio")
        if ctrl_a.get("roe") is not None and (roe is None or abs(float(roe) - float(ctrl_i10.get("roe_i10") or ctrl_a["roe"])) > 4.0):
            roe_ctrl = ctrl_i10.get("roe_i10") if ctrl_i10.get("roe_i10") is not None else ctrl_a.get("roe")
            if roe_ctrl is not None:
                roe = float(roe_ctrl)

    if (not eh_banco_seg) and (not eh_holding_pura) and (div_liq_ebitda is None or div_liq_mkt_ratio is None):
        det_fd_c = cache_fund_det.get(t) if cache_fund_det else None
        if det_fd_c is not None and det_fd_c is not miss_obj and det_fd_c:
            vm_c = parse_br_num(det_fd_c.get("Valor de mercado"))
            vf_c = parse_br_num(det_fd_c.get("Valor da firma"))
            ev_eb_c = parse_br_num(det_fd_c.get("EV / EBITDA")) or ev_eb_val
            dl_c = parse_br_num(det_fd_c.get("Dív. Líquida"))
            if dl_c is None and vf_c is not None and vm_c is not None:
                dl_c = vf_c - vm_c
            if div_liq_ebitda is None and dl_c is not None and ev_eb_c and ev_eb_c > 0 and vf_c and vf_c > 0:
                ebitda_c = vf_c / ev_eb_c
                if ebitda_c > 0:
                    div_liq_ebitda = dl_c / ebitda_c
            if div_liq_mkt_ratio is None and dl_c is not None and vm_c and vm_c > 0:
                div_liq_mkt_ratio = dl_c / vm_c

    ebitda_inconsistente = False
    if (not eh_banco_seg) and div_liq_ebitda is not None and ev_eb_val is not None and float(ev_eb_val) > 0.0 and float(div_liq_ebitda) > 0.0:
        if float(ev_eb_val) < float(div_liq_ebitda) * 0.98:
            reconc_ok = False
            if div_liq_mkt_ratio is not None and (1.0 + float(div_liq_mkt_ratio)) > 0.05:
                dl_eb_rec = float(ev_eb_val) * (float(div_liq_mkt_ratio) / (1.0 + float(div_liq_mkt_ratio)))
                if dl_eb_rec < float(ev_eb_val) * 0.99:
                    div_liq_ebitda = dl_eb_rec
                    reconc_ok = True
            if not reconc_ok:
                div_liq_ebitda = None
                ebitda_inconsistente = True

    if (
        eh_ciclica
        and dpa_med_6a is not None and float(dpa_med_6a) > 0.0
        and dy_12m < 6.0
        and float(dpa_12m or 0.0) < 0.70 * float(dpa_med_6a)
        and (fcf_yield_v is None or float(fcf_yield_v) > 0.0)
        and (div_liq_ebitda is None or float(div_liq_ebitda) <= 1.5)
    ):
        dpa_blend_cic = 0.50 * float(dpa_12m or 0.0) + 0.50 * float(dpa_med_6a)
        if lpa is not None and float(lpa) > 0.0:
            dpa_blend_cic = min(dpa_blend_cic, float(lpa) * 0.65)
        dpa_base = max(float(dpa_base or 0.0), dpa_blend_cic)

    dy_ref_proj = dy_12m if dy_12m > 0 else dy_fund
    dpa_ref_proj = dpa_base if dpa_base > 0 else (dpa_12m if dpa_12m > 0 else dpa_confiavel)
    if (lpa is not None and float(lpa) <= 0.0) or (roe is not None and float(roe) <= 0.0):
        dpa_proj = None
    else:
        if lpa is not None and float(lpa) > 0.0 and dpa_ref_proj > float(lpa) and trilha_t != "COMMODITIES_CICLICAS":
            dpa_ref_proj = float(lpa)
        dpa_proj_yf = yf_info.get("dpa_proj")
        if dpa_proj_yf is not None and cot > 0:
            dy_yf_proj = (float(dpa_proj_yf) / cot) * 100.0
            if dy_ref_proj > 0:
                dpa_proj = dpa_ref_proj if (dy_yf_proj > dy_ref_proj * 1.40 or (dy_ref_proj <= 20.0 and dy_yf_proj < dy_ref_proj * 0.40)) else float(dpa_proj_yf)
            else:
                dpa_proj = 0.0 if (dpa_12m == 0.0 and dy_yf_proj > 1.0) else float(dpa_proj_yf)
        else:
            dpa_proj = dpa_ref_proj if dpa_ref_proj > 0 else None
        if dpa_proj is not None and dpa_base > 0.0 and float(dpa_proj) > dpa_base * 1.15:
            dpa_proj = dpa_base * 1.15
        if dpa_proj is not None and lpa is not None and float(lpa) > 0.0 and float(dpa_proj) > float(lpa) and trilha_t != "COMMODITIES_CICLICAS":
            dpa_proj = float(lpa)

    if eh_transmissora:
        yield_bazin_eff = max(0.075, min(0.082, yield_bazin_din * 0.85))
    elif trilha_t in ("FINANCEIRO", "CONCESSOES_UTILITIES") or ("telecom" in _norm_txt(setor_oficial_t)):
        yield_bazin_eff = max(0.078, min(0.088, yield_bazin_din * 0.90))
    elif eh_ciclica or ("constru" in _norm_txt(setor_oficial_t)):
        yield_bazin_eff = max(0.095, min(0.108, yield_bazin_din * 1.08))
    else:
        yield_bazin_eff = max(0.088, min(0.102, yield_bazin_din))
    pt_med = (dpa_med_6a / yield_bazin_eff) if (dpa_med_6a and dpa_med_6a > 0) else None
    pt_proj = (dpa_proj / yield_bazin_eff) if (dpa_proj and dpa_proj > 0) else None
    pt_bazin = (dpa_base / yield_bazin_eff) if dpa_base > 0 else None

    tk4_mt = t[:4].upper()
    eh_properties_shopping = (tk4_mt in _PROPERTIES_SHOPPINGS_RAIZ) or ("exploracao de imoveis" in _norm_txt(setor_oficial_t))
    eh_fin_asset_light = (tk4_mt in _FINANCEIRO_ASSET_LIGHT_RAIZ) or any(
        k_fal in _norm_txt(setor_oficial_t) for k_fal in ("segur", "previd", "servicos financeiros")
    )
    ml_val_chk = a_merged.get("marg_liq")
    meb_val_chk = a_merged.get("marg_ebit")
    dbp_mt = a_merged.get("div_brut_patrim")
    roic_mt = a_merged.get("roic")
    cx_liq_lv = bool(
        dbp_mt is not None and float(dbp_mt) <= 0.25
        and ml_val_chk is not None and float(ml_val_chk) <= 35.0
        and div_liq_ebitda is not None and float(div_liq_ebitda) <= 0.0
        and (fcf_yield_v is None or float(fcf_yield_v) > 0.0)
    )
    if lpa is not None and float(lpa) > 0.0 and not eh_banco_seg:
        ey_pct_chk = (float(lpa) / cot * 100.0) if cot > 0.0 else 0.0
        fatores_q_lpa = [1.0]
        if ml_val_chk is not None and float(ml_val_chk) > 80.0:
            fatores_q_lpa.append(max(0.35, min(1.0, 60.0 / float(ml_val_chk))))
        if (
            not cx_liq_lv
            and ml_val_chk is not None and float(ml_val_chk) > 0.0
            and meb_val_chk is not None and float(meb_val_chk) > 0.0
            and float(ml_val_chk) > float(meb_val_chk) * 1.15
        ):
            fatores_q_lpa.append(max(0.35, min(0.85, (float(meb_val_chk) / float(ml_val_chk)) * 0.85)))
        if (not eh_holding_pura) and ey_pct_chk > 0.0 and fcf_yield_v is not None and ey_pct_chk > 2.5 * max(float(fcf_yield_v), 0.5):
            fcf_pos_r = max(0.0, float(fcf_yield_v))
            fatores_q_lpa.append(max(0.35, min(0.85, 0.50 + 0.50 * (fcf_pos_r / ey_pct_chk))))
        if eh_properties_shopping:
            fcf_pos_p = max(0.0, float(fcf_yield_v or 0.0))
            if roe is not None and roic_mt is not None and (float(roe) - float(roic_mt)) > 10.0 and meb_val_chk is not None and float(meb_val_chk) > 35.0:
                fatores_q_lpa.append(0.70)
            elif (
                (ml_val_chk is not None and meb_val_chk is not None and float(meb_val_chk) > 0.0 and float(ml_val_chk) > 0.90 * float(meb_val_chk))
                or (fcf_yield_v is not None and ey_pct_chk > 0.0 and float(fcf_yield_v) < 0.50 * ey_pct_chk)
            ):
                fatores_q_lpa.append(max(0.45, min(0.80, 0.55 + 0.30 * (fcf_pos_p / max(ey_pct_chk, 1.0)))))
        if roic_mt is not None and float(roic_mt) <= 2.0 and roe is not None and float(roe) > 15.0:
            fatores_q_lpa.append(0.40)
        if fcf_yield_v is not None and float(fcf_yield_v) <= 0.0 and ml_val_chk is not None and meb_val_chk is not None and float(ml_val_chk) > float(meb_val_chk) * 1.15:
            fatores_q_lpa.append(0.50)
        fator_q_final = min(fatores_q_lpa)
        lpa_val = max(0.01, float(lpa) * fator_q_final) if fator_q_final < 1.0 else lpa
    else:
        lpa_val = lpa
    if lpa_val is not None and float(lpa_val) > 0.0 and fcf_yield_v is not None and float(fcf_yield_v) >= 20.0:
        tits_desinv = " ".join(_norm_txt(str(nt.get("titulo") or "")) for nt in (news_info.get("noticias") or [])[:10])
        if re.search(r"venda\s+de\s+participacao|vende\s+fatia|alienacao\s+de\s+ativos", tits_desinv):
            lpa_val = min(float(lpa_val), float(lpa_val) * 0.78)
    if eh_ciclica and lpa_val is not None and float(lpa_val) > 0.0 and vpa is not None and float(vpa) > 0.0 and cot > 0.0:
        if (cot / float(lpa_val)) > 35.0 and ((fcf_yield_v is not None and float(fcf_yield_v) >= 6.0) or (ev_eb_val is not None and 0.0 < float(ev_eb_val) <= 6.0)):
            lpa_val = max(float(lpa_val), float(vpa) * 0.10)

    cr_mt = a_merged.get("cresc_rec_5a")
    set_norm_cmp = _norm_txt(setor_oficial_t)
    eh_compounder = bool(
        trilha_t == "GERAL_VAREJO_TECH_IND"
        and tk4_mt not in _NAO_COMPOUNDER_RAIZ
        and not any(k_nc in set_norm_cmp for k_nc in ("transporte", "autopeca", "material rodoviario", "locacao"))
        and roe is not None and float(roe) >= 18.0
        and (roic_mt is not None and float(roic_mt) >= 15.0)
        and (cr_mt is not None and float(cr_mt) >= 12.0)
        and (cresc_lucro_5a is not None and float(cresc_lucro_5a) >= 10.0)
        and (ml_val_chk is not None and float(ml_val_chk) >= 8.0)
        and (fcf_yield_v is None or float(fcf_yield_v) >= 4.0)
        and (pvp is None or float(pvp) >= 2.0)
        and (dbp_mt is not None and float(dbp_mt) <= 1.0)
        and (div_liq_ebitda is None or float(div_liq_ebitda) <= 2.0)
    )
    ebit_com_equivalencia = bool(
        (not eh_utilities) and (not eh_holding_pura)
        and a_merged.get("marg_ebit") is not None and marg_bruta is not None
        and float(a_merged["marg_ebit"]) > float(marg_bruta) * 1.02
    )

    graham = calcular_graham(lpa_val, vpa, roe, eh_ciclica)
    pt_compounder = None
    if eh_compounder and lpa_val is not None and float(lpa_val) > 0.0:
        roe_mod_cp = min(float(roe), 28.0)
        g_mod_cp = min(max(0.0, float(cresc_lucro_5a)), 14.0)
        pl_comp = max(10.0, min(16.0, 8.5 + 0.16 * roe_mod_cp + 0.20 * g_mod_cp))
        pt_compounder = float(lpa_val) * pl_comp
        if graham is not None and float(graham) > 0 and cot > 0:
            pt_compounder = min(pt_compounder, 1.75 * max(float(graham), cot))
    pt_epv_asset_light = None
    if (
        (not eh_compounder)
        and trilha_t == "GERAL_VAREJO_TECH_IND"
        and lpa_val is not None and float(lpa_val) > 0.0
        and pvp is not None and float(pvp) > 3.0
        and roe is not None and float(roe) >= 20.0
        and roic_mt is not None and float(roic_mt) >= 14.0
        and (div_liq_ebitda is None or float(div_liq_ebitda) <= 2.2)
    ):
        g_epv = min(max(0.0, float(cresc_lucro_5a if cresc_lucro_5a is not None else (cr_mt or 6.0))), 14.0)
        pl_epv = max(10.0, min(19.0, 9.0 + 0.18 * min(float(roe), 35.0) + 0.18 * g_epv))
        pt_epv_asset_light = float(lpa_val) * pl_epv
    pt_pvp_ciclico = None
    if eh_ciclica and vpa is not None and float(vpa) > 0.0:
        if roe is not None and roic_mt is not None:
            roe_cic_ref = 0.5 * float(roe) + 0.5 * float(roic_mt)
        else:
            roe_cic_ref = float(roe if roe is not None else (roic_mt or 0.0))
        piso_cic_roe = 10.0 if (ev_eb_val is not None and 0.0 < float(ev_eb_val) <= 5.5 and (div_liq_ebitda is None or float(div_liq_ebitda) <= 1.5)) else 6.0
        teto_pvp_cic = 1.60 if eh_bdr_t else 2.20
        pvp_cic = max(0.80, min(teto_pvp_cic, max(piso_cic_roe, roe_cic_ref) / 11.0))
        pt_pvp_ciclico = float(vpa) * pvp_cic

    def _calc_pt_ev_ebitda(mult_alvo_ev: float) -> float | None:
        if cot <= 0 or ev_eb_val is None or float(ev_eb_val) <= 0:
            return None
        mult_alvo_eff = float(mult_alvo_ev)
        if div_liq_ebitda is not None and float(div_liq_ebitda) > 3.8:
            mult_alvo_eff = max(4.2, mult_alvo_eff - 0.35 * (float(div_liq_ebitda) - 3.5))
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
                pt_ev_calc = (mult_alvo_eff * ebitda_acao) - div_liq_acao
                if div_liq_ebitda is not None and float(div_liq_ebitda) > 3.5:
                    pt_ev_calc = min(pt_ev_calc, cot * 1.65)
                if pt_ev_calc >= cot * 0.25:
                    return float(pt_ev_calc)
        elif div_liq_ebitda is None:
            return cot * (mult_alvo_eff / float(ev_eb_val))
        return None

    ebitda_distorcido_pre = bool(
        (not eh_banco_seg)
        and (
            ebitda_inconsistente
            or (div_liq_ebitda is not None and float(div_liq_ebitda) > 4.5 and dbp_mt is not None and float(dbp_mt) <= 1.2)
        )
    )
    pt_mult_justo = None
    if eh_banco_seg:
        if eh_fin_asset_light and lpa_val is not None and float(lpa_val) > 0:
            cresc_fal = float(cresc_lucro_5a) if cresc_lucro_5a is not None else float(cr_mt or 5.0)
            pl_fal = max(8.5, min(16.0, 7.5 + 0.14 * min(float(roe or 15.0), 35.0) + 0.22 * max(-5.0, min(15.0, cresc_fal))))
            pt_mult_justo = float(lpa_val) * pl_fal
        elif (not eh_fin_asset_light) and vpa is not None and float(vpa) > 0:
            pvp_justo_gordon = max(0.40, min(2.00, (float(roe) - 5.0) / 10.0)) if roe is not None else 1.0
            pt_mult_justo = float(vpa) * pvp_justo_gordon
    elif eh_holding_pura and vpa is not None and float(vpa) > 0:
        ctrl_a_h = todos_ativos_mapa.get(ctrl_tk_h) or {}
        ctrl_cot_h = float(ctrl_a_h.get("cotacao") or 0.0)
        ctrl_vpa_h = ctrl_a_h.get("vpa")
        ctrl_pvp_h = (ctrl_cot_h / float(ctrl_vpa_h)) if (ctrl_cot_h > 0.0 and ctrl_vpa_h is not None and float(ctrl_vpa_h) > 0.0) else None
        pt_ctrl_ev = _calc_pt_ev_ebitda(4.5) if (not eh_banco_seg and ev_eb_val is not None and float(ev_eb_val) > 0.0) else None
        if pt_ctrl_ev is not None and cot > 0.0 and ctrl_pvp_h is not None:
            pvp_hold_base = max(0.65, min(1.80, (pt_ctrl_ev / cot) * ctrl_pvp_h))
        else:
            pvp_hold_base = max(0.75, min(1.60, (float(roe or 10.0) / 11.0)))
        pt_mult_justo = float(vpa) * pvp_hold_base * desc_hold_h
    elif trilha_t in ("CONCESSOES_UTILITIES", "COMMODITIES_CICLICAS"):
        mult_alvo = (9.0 if eh_transmissora else 7.0) if eh_utilities else 4.5
        pt_mult_justo = _calc_pt_ev_ebitda(mult_alvo)
        if pt_mult_justo is None and lpa_val is not None and float(lpa_val) > 0:
            f_roe_uc = max(0.50, min(1.0, float(roe) / 14.0)) if roe is not None else 1.0
            pl_alvo_uc = (10.0 if eh_utilities else 7.0) * f_roe_uc
            pt_mult_justo = float(lpa_val) * pl_alvo_uc
    elif eh_properties_shopping:
        roe_shop_eff = min(float(roe or 10.0), 10.0) if (ml_val_chk is not None and float(ml_val_chk) > 60.0) else float(roe or 10.0)
        piso_pvp_shop = max(0.20, roe_shop_eff / 12.0) if roe_shop_eff < 8.0 else 0.55
        pt_pvp_shop = float(vpa) * max(piso_pvp_shop, min(1.50, roe_shop_eff / 12.0)) if (vpa is not None and float(vpa) > 0) else None
        if ebitda_distorcido_pre or (ml_val_chk is not None and float(ml_val_chk) > 80.0):
            f_est_shop = min(0.85, max(piso_pvp_shop, roe_shop_eff / 12.0))
            pt_mult_justo = float(vpa) * f_est_shop if (vpa is not None and float(vpa) > 0) else None
        else:
            pt_ev_shop = _calc_pt_ev_ebitda(9.0)
            if pt_ev_shop is not None and pt_pvp_shop is not None:
                if (roe is not None and float(roe) < 8.0) or (div_liq_fco is not None and float(div_liq_fco) > 6.0):
                    pt_mult_justo = min((0.50 * pt_ev_shop) + (0.50 * pt_pvp_shop), pt_pvp_shop)
                else:
                    pt_mult_justo = min((0.50 * pt_ev_shop) + (0.50 * pt_pvp_shop), 1.45 * pt_pvp_shop)
            else:
                pt_mult_justo = pt_ev_shop if pt_ev_shop is not None else pt_pvp_shop
    elif eh_compounder:
        mult_comp_ev = min(10.5, 7.5 + 0.12 * min(float(roic_mt), 25.0))
        pt_mult_justo = _calc_pt_ev_ebitda(mult_comp_ev)
        if pt_mult_justo is not None and lpa_val is not None and float(lpa_val) > 0.0:
            pt_mult_justo = min(pt_mult_justo, 18.0 * float(lpa_val))
        if pt_mult_justo is None and pt_compounder is not None:
            pt_mult_justo = float(pt_compounder) * 0.92
    elif tk4_mt in _LOCACAO_RAIZ:
        pt_ev_loc = _calc_pt_ev_ebitda(7.5)
        if pt_ev_loc is not None:
            pt_mult_justo = pt_ev_loc
        elif lpa_val is not None and float(lpa_val) > 0:
            pt_mult_justo = float(lpa_val) * 10.0
    else:
        if lpa_val is not None and float(lpa_val) > 0:
            if cresc_lucro_5a is not None:
                cresc_peg = float(cresc_lucro_5a)
            elif a_merged.get("cresc_rec_5a") is not None:
                cresc_peg = float(a_merged["cresc_rec_5a"]) * 0.6
            else:
                cresc_peg = 5.0
            if trilha_t == "REAL_ESTATE" and (roic_mt is None or float(roic_mt) < 10.0):
                cresc_peg = min(float(cresc_peg), 10.0)
            cresc_peg = max(-10.0, min(15.0, float(cresc_peg)))
            f_roe_pl = max(0.50, min(1.0, float(roe) / 14.0)) if roe is not None else 1.0
            fator_qual_g = 1.0
            if roic_mt is not None and float(roic_mt) >= 15.0 and (div_liq_ebitda is None or float(div_liq_ebitda) <= 2.0):
                fator_qual_g += min(0.40, (float(roic_mt) - 15.0) * 0.02)
            if cr_mt is not None and float(cr_mt) >= 10.0 and ml_val_chk is not None and float(ml_val_chk) >= 8.0:
                fator_qual_g += 0.15
            teto_pl_justo = 8.0 if "constru" in _norm_txt(setor_oficial_t) else (14.0 * fator_qual_g)
            pl_justo_peg = max(5.0, min(teto_pl_justo, ((8.5 + (0.45 * cresc_peg)) * f_roe_pl) * fator_qual_g))
            pt_pl_calc = float(lpa_val) * pl_justo_peg
            if trilha_t == "REAL_ESTATE" and vpa is not None and float(vpa) > 0:
                pt_pvp_re = float(vpa) * max(0.55, min(1.45, float(roe or 10.0) / 12.0))
                pt_mult_justo = (0.50 * pt_pl_calc) + (0.50 * pt_pvp_re)
            else:
                pt_mult_justo = pt_pl_calc

    ret_30d_a = yf_info.get("ret_30d_pct")
    forca_rel_ibov_30d = (
        (ret_30d_a - ibov_ret_30d_global)
        if (ret_30d_a is not None and ibov_ret_30d_global is not None and abs(float(ret_30d_a)) <= 300.0)
        else None
    )

    pl_para_score = (cot / float(lpa_val)) if (cot > 0.0 and lpa_val is not None and float(lpa_val) > 0.0 and lpa is not None and float(lpa_val) < float(lpa) * 0.99) else pl
    _ev_nao_adj = bool(yf_info.get("evento_serie_nao_ajustada", False))
    _hist_corrompido_yf = bool(split_suspeito or _ev_nao_adj or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0))
    _tem_yf_full = bool(dados_yf.get(t)) and (yf_info.get("ifr_14") is not None)
    _fonte_yf_lbl = "completo" if _tem_yf_full else ("parcial_sem_historico" if dados_yf.get(t) else ("leve" if dados_yf_leve.get(t) else "ausente"))

    item = {
        **a_merged,
        "cotacao": cot, "nome": nome, "setor_nome": setor_exib_t, "setor_oficial": setor_oficial_t,
        "trilha": trilha_t, "eh_banco_seg": eh_banco_seg, "eh_utilities": eh_utilities,
        "eh_ciclica": eh_ciclica, "eh_transmissora": eh_transmissora,
        "eh_properties_shopping": eh_properties_shopping, "eh_fin_asset_light": eh_fin_asset_light,
        "eh_compounder": eh_compounder, "pt_compounder": pt_compounder,
        "pt_epv_asset_light": pt_epv_asset_light, "pt_pvp_ciclico": pt_pvp_ciclico,
        "pl": pl, "pl_para_score": pl_para_score, "pvp": pvp, "lpa": lpa, "lpa_val": lpa_val, "vpa": vpa, "roe": roe,
        "split_suspeito": split_suspeito,
        "evento_serie_nao_ajustada": _ev_nao_adj,
        "marg_bruta": marg_bruta,
        "div_liq_ebitda": div_liq_ebitda,
        "div_liq_fco": div_liq_fco,
        "cresc_lucro_5a": cresc_lucro_5a,
        "fcf_yield": fcf_yield_v,
        "ebitda_inconsistente": ebitda_inconsistente,
        "eh_holding_pura": eh_holding_pura,
        "dpa_12m": dpa_12m, "dy_12m": dy_12m,
        "dpa_med_6a": dpa_med_6a, "dpa_base": dpa_base, "anos_hist": anos_hist, "dpa_proj": dpa_proj,
        "pt_med": pt_med, "pt_proj": pt_proj, "pt_bazin": pt_bazin, "graham": graham,
        "pt_mult_justo": pt_mult_justo,
        "yield_exigido_bazin": yield_bazin_eff * 100.0,
        "logo_i10": i10_raw_info.get("logo_i10", ""),
        "var_dia_pct": (
            gf_info.get("var_dia_gs")
            if (gf_info.get("var_dia_gs") is not None and gf_info.get("cotacao_gs") and abs(float(gf_info["cotacao_gs"]) - cot) <= 0.02)
            else (
                gf_info.get("var_dia_gf")
                if (not _gf_stale_f and gf_info.get("var_dia_gf") is not None and gf_info.get("cotacao_gf") and abs(float(gf_info["cotacao_gf"]) - cot) <= 0.02)
                else (
                    gf_info.get("var_dia_tv")
                    if (gf_info.get("var_dia_tv") is not None and gf_info.get("cotacao_tv") and abs(float(gf_info["cotacao_tv"]) - cot) <= 0.02)
                    else (
                        yf_info.get("var_dia_pct")
                        if (yf_info.get("var_dia_pct") is not None and yf_info.get("cotacao_yf") and abs(float(yf_info["cotacao_yf"]) - cot) <= 0.02)
                        else (
                            gf_info.get("var_dia_gs")
                            if gf_info.get("var_dia_gs") is not None
                            else (
                                gf_info.get("var_dia_tv")
                                if gf_info.get("var_dia_tv") is not None
                                else (
                                    gf_info.get("var_dia_gf")
                                    if gf_info.get("var_dia_gf") is not None
                                    else (
                                        yf_info.get("var_dia_pct")
                                        if yf_info.get("var_dia_pct") is not None
                                        else _var_i10_valida(i10_raw_info.get("var_dia_i10"), yf_info.get("var_dia_pct"))
                                    )
                                )
                            )
                        )
                    )
                )
            )
        ),
        "var_dia_i10": _var_i10_valida(i10_raw_info.get("var_dia_i10"), yf_info.get("var_dia_pct")),
        "cotacao_gs": gf_info.get("cotacao_gs"),
        "cotacao_i10": i10_raw_info.get("cotacao_i10"),
        "cotacao_gf": gf_info.get("cotacao_gf"),
        "cotacao_tv": gf_info.get("cotacao_tv"),
        "fonte_cot": _fonte_cot_lbl,
        "ret_5d_pct": None if _hist_corrompido_yf else yf_info.get("ret_5d_pct"),
        "ret_30d_pct": None if _hist_corrompido_yf else ret_30d_a,
        "forca_rel_ibov_30d": None if _hist_corrompido_yf else forca_rel_ibov_30d,
        "ifr_14": None if split_suspeito else yf_info.get("ifr_14"),
        "mm20": None if _hist_corrompido_yf else yf_info.get("mm20"),
        "mm50": None if _hist_corrompido_yf else yf_info.get("mm50"),
        "mm200": None if _hist_corrompido_yf else yf_info.get("mm200"),
        "mm20_incl_pos": None if _hist_corrompido_yf else yf_info.get("mm20_incl_pos"),
        "dist_mm20_pct": None if _hist_corrompido_yf else yf_info.get("dist_mm20_pct"),
        "dist_mm50_pct": None if _hist_corrompido_yf else yf_info.get("dist_mm50_pct"),
        "dist_mm200_pct": None if _hist_corrompido_yf else yf_info.get("dist_mm200_pct"),
        "dist_max_52s_pct": None if _hist_corrompido_yf else yf_info.get("dist_max_52s_pct"),
        "dist_max_52s_adj_pct": None if _hist_corrompido_yf else yf_info.get("dist_max_52s_adj_pct"),
        "atr_pct": None if _hist_corrompido_yf else yf_info.get("atr_pct"),
        "roe_divergente_fontes": roe_divergente_fontes,
        "roe_fontes_corrigido": roe_fontes_corrigido,
        "pl_residual": pl_residual,
        "bazin_pico": bazin_pico,
        "ebit_com_equivalencia": ebit_com_equivalencia,
        "razao_volume": None if _hist_corrompido_yf else yf_info.get("razao_volume"),
        "anos_divs_consec": yf_info.get("anos_divs_consec", 0),
        "meses_dividendos": yf_info.get("meses_dividendos", []),
        "news_score": news_info.get("news_score", 0.0),
        "news_resumo": news_info.get("news_resumo", "⚪ Neutro") if (t in dados_news) else "⚠️ Notícias indisponíveis (não coletadas)",
        "news_qtd_30d": news_info.get("qtd_30d", 0),
        "news_qtd_7d": news_info.get("qtd_7d", 0),
        "news_tem_rj": news_info.get("tem_rj", False),
        "news_tem_opa": news_info.get("tem_opa_controle", False),
        "news_indisponivel": news_info.get("indisponivel", False),
        "top_noticia_neg": news_info.get("top_noticia_neg"),
        "top_noticia_pos": news_info.get("top_noticia_pos"),
        "noticias_itens": sorted(news_info.get("noticias") or [], key=lambda n_: (0 if float(n_.get("ts") or 0.0) >= (time.time() - 30 * 86400) else 1, -abs(float(n_.get("sentimento_pts") or 0.0)), -float(n_.get("ts") or 0.0))),
        "cot_fund": a.get("cotacao"),
        "cot_yf": yf_info.get("cotacao_yf"),
        "roe_fund": a.get("roe"),
        "roe_i10": i10_raw_info.get("roe_i10"),
        "roe_yf": yf_info.get("roe_yf"),
        "pl_fund": a.get("pl"),
        "dy_fund": dy_fund,
        "dy_i10": i10_raw_info.get("dy_i10"),
        "dpa_12m_yf": yf_info.get("dpa_12m_yf"),
        "fonte_yf": _fonte_yf_lbl,
        "tem_i10": bool(i10_raw_info),
        "i10_usado_score": bool(i10_info),
        "tem_news": t in dados_news,
    }
    dy_div_fy_sem_i10 = bool(
        (not i10_info) and dy_fund > 0.0 and dy_yf_12m_val is not None and dy_yf_12m_val > 0.0
        and abs(dy_fund - dy_yf_12m_val) / max(dy_fund, dy_yf_12m_val, 0.01) > 0.30
    )
    if (not i10_info) and (roe_divergente_fontes or dy_div_fy_sem_i10):
        item["conf_fonte"] = 0.90
        roe_impl_chk = (float(lpa) / float(vpa) * 100.0) if (lpa is not None and vpa is not None and float(vpa) > 0.0) else None
        if roe_divergente_fontes and (roe_impl_chk is None or roe is None or abs(float(roe) - roe_impl_chk) > 5.0):
            item["fonte_divergente_alerta"] = "divergência de ROE entre fontes sem 3ª fonte (I10/StatusInvest) para desempate"
    res_score = calcular_score(item, pt_med, pt_proj, pt_bazin, graham)
    if eh_holding_pura and (not ctx.get("_em_holding_ctrl")) and ctrl_tk_h in todos_ativos_mapa:
        ctrl_item = montar_item_completo(todos_ativos_mapa[ctrl_tk_h], {**ctx, "_em_holding_ctrl": True})
        ctrl_lp_v = float(ctrl_item.get("score_lp") or 0.0)
        dbp_h_val = item.get("div_brut_patrim")
        adj_hold_lp = 1.5 if (pvp is not None and 0.0 < float(pvp) <= 0.95 and (dbp_h_val is None or float(dbp_h_val) <= 0.25)) else (-3.0 if (dbp_h_val is not None and float(dbp_h_val) > 0.50) else 0.0)
        lp_anc_hold = round(max(0.0, min(100.0, ctrl_lp_v + adj_hold_lp)), 1)
        if res_score["score_lp"] > lp_anc_hold:
            res_score["score_lp"] = lp_anc_hold
            cp_ref_h = float(res_score["score_cp"]) if res_score["score_cp"] is not None else (lp_anc_hold * 0.85)
            gap_h = max(0.0, lp_anc_hold - cp_ref_h)
            pen_h = min(14.0, (gap_h - 20.0) * 0.30) if gap_h > 20.0 else 0.0
            geral_anc_h = max(0.0, (0.72 * lp_anc_hold) + (0.28 * cp_ref_h) - pen_h)
            res_score["score_geral"] = round(min(res_score["score_geral"], geral_anc_h), 2)
            res_score["motivos"].append(f"Score LP ancorado na controlada {ctrl_tk_h} (LP {fmt_num(ctrl_lp_v, 1)}) com ajuste estrutural de holding")
            if res_score["score_geral"] < 60.0 or res_score["score_lp"] < 60.0:
                if res_score["veredito"].startswith("🔵 Bom"):
                    res_score["veredito"] = "🟡 Regular (Aguardar Melhor Ponto)"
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
    sem_nw_set = rankear_sem_news_tickers
    item["_rankeado"] = (t in rankear_tickers) and (t in dados_yf) and ((miss_obj is not None and ctx.get("cache_news") and ctx["cache_news"].get(t) is not miss_obj) or (t in sem_nw_set))
    pre = scores_preliminares.get(t)
    if pre and not item["_rankeado"]:
        for k_sc in ("score_geral", "score_lp", "score_cp"):
            item[f"_ord_{k_sc}"] = pre[k_sc]
    return item

