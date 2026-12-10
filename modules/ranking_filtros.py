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


def filtrar_ativos_base(
    todos_ativos: list[dict],
    filtro_listas: list[str],
    filtro_setores: list[str],
    favoritos: list[str] | set[str],
    posicoes_carteira: dict,
    busca_tickers: str,
    liq_min: float,
) -> tuple[list[dict], set[str]]:
    ativos_filtrados = todos_ativos

    if "⭐ Apenas Meus Favoritos" in filtro_listas:
        fav_set = set(favoritos)
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in fav_set]
    if "💼 Apenas Minha Carteira" in filtro_listas:
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in posicoes_carteira]

    if busca_tickers and busca_tickers.strip():
        lista_busca = {x.strip().upper().replace(".SA", "") for x in busca_tickers.split(",") if x.strip()}
        ativos_filtrados = [a for a in ativos_filtrados if a["ticker"] in lista_busca]

    if liq_min > 0:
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
        "eh_compounder": eh_compounder,
        "pl": d.get("pl"), "pvp": d.get("pvp"), "lpa": d.get("lpa"), "vpa": d.get("vpa"),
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
        "razao_volume": d.get("razao_volume"), "ret_5d_pct": d.get("ret_5d_pct"),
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
        div_liq_efetiva = max(0.0, float(div_liq_efetiva) - 1.5)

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
    if historico_div_ok and s["dpa_med_5a"] > 0 and s["cot"] > 0:
        dy_rec = min(s["dy_12m"], (s["dpa_base"] / s["cot"]) * 100.0)
    else:
        f_hist_curto = 0.45 + 0.15 * min(anos_hist, 2)
        dy_rec = min(s["dy_12m"], 14.0) * f_hist_curto

    return {
        "div_liq_efetiva": div_liq_efetiva,
        "div_liq_para_trava": div_liq_para_trava,
        "ebitda_distorcido": ebitda_distorcido,
        "alav_dpl_critica": alav_dpl_critica,
        "historico_div_ok": historico_div_ok,
        "dy_rec": dy_rec,
    }